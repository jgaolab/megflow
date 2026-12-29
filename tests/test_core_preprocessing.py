"""Small, deterministic public API checks; no research recordings or models."""
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import mne
import numpy as np
from osl_ephys.preprocessing import osl_wrappers as osl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "megflow"))
import meg_detect_artifacts as app
import run_ica
import run_ica_label


def synthetic(kinds, n=4096, first=0, seed=165):
    info = mne.create_info([f"C{i}" for i in range(len(kinds))], 100, kinds)
    data = np.random.default_rng(seed).normal(size=(len(kinds), n))
    data *= np.array([{"mag": 1e-13, "grad": 1e-11}.get(k, 1e-5) for k in kinds])[:, None]
    return mne.io.RawArray(data, info, first_samp=first, verbose=False)


class Channels(unittest.TestCase):
    def test_lof_return_contract(self):
        raw = synthetic(["mag"] * 64)
        raw._data[-1] *= 30
        for scores in [False, True]:
            with self.subTest(scores=scores):
                cfg = dict(picks="mag", threshold=1.5, n_neighbors=20, return_scores=scores)
                expected = mne.preprocessing.find_bad_channels_lof(raw, **cfg)
                actual, sources = app.find_bad_channels(
                    raw, {"mne": {"find_bad_channels_lof": cfg}}, return_sources=True)
                self.assertEqual(expected[0] if scores else expected, ["C63"])
                self.assertEqual(actual, ["C63"])
                self.assertIn("MNE LOF bad-channel detector", sources["C63"])
                self.assertEqual(raw.info["bads"], [])

    def test_psd_invariance_and_edge_groups(self):
        for extra in ([], ["grad"] * 64, ["eeg"] * 32, ["eeg", "grad", "grad"]):
            with self.subTest(extra=extra[:2]):
                raw = synthetic(["stim"] + ["mag"] * 64 + extra)
                raw._data[1] *= 1000
                raw.info["bads"] = ["C1"]
                raw._data[64] *= 30
                if len(extra) == 3:
                    raw._data[-1] = raw._data[-2]
                result = app.find_bad_channels(raw, {"psd": {"std_multiplier": 6}})
                self.assertEqual(result, ["C64"])
        for kind in ("mag", "grad", "eeg"):
            raw = synthetic([kind] * 41)
            raw._data[2] *= 100
            self.assertEqual(app.find_bad_channels(raw, {"psd": {"std_multiplier": 6}}), ["C2"])


class Segments(unittest.TestCase):
    def test_randomized_full_and_compressed_masks_are_independent(self):
        rng = np.random.default_rng(2025)
        for sfreq in (250, 600.61, 1000):
            for _ in range(12):
                raw = mne.io.RawArray(np.ones((1, 193)), mne.create_info(["M"], sfreq, "mag"),
                                      first_samp=23456, verbose=False)
                raw.set_annotations(mne.Annotations([10 / sfreq], [24 / sfreq], ["BAD_prior"]))
                keep = np.r_[0:10, 34:193]
                full = rng.random(raw.n_times) < .2
                expected = rng.random(raw.n_times) < .3
                expected[10:34] = False
                with patch.object(osl, "detect_artefacts", return_value=expected[keep]), \
                     patch.object(osl, "detect_maxfilt_zeros", return_value=full):
                    osl.detect_badsegments(raw, "mag")
                excluded = full | expected
                excluded[10:34] = True
                self.assertEqual(raw.get_data(reject_by_annotation="omit").shape[1], (~excluded).sum())
                for label, mask in [("bad_segment_mag", expected), ("bad_maxfilter_segment_mag", full)]:
                    starts, ends = mne.annotations._annotations_starts_stops(raw, [label])
                    actual = np.zeros(raw.n_times, bool)
                    for start, stop in zip(starts, ends):
                        actual[start:stop] = True
                    np.testing.assert_array_equal(actual, mask)

    def test_exact_mask(self):
        for hits, gap, mode in [
            ([4, 5, 6], [], None), ([0], [], None), ([19], [], None),
            ([0, 1, 2, 17, 18, 19], [], None), (range(20), [], None), ([], [], None),
            ([4, 5, 9, 10], [6, 7, 8], None), ([2, 3, 19], [5, 6], "diff"),
            ([0, 7, 17, 18, 19], [6, 7, 8], "maxfilter"),
        ]:
            with self.subTest(hits=hits, mode=mode):
                raw = synthetic(["mag"], 20, 123)
                if gap:
                    raw.set_annotations(mne.Annotations([gap[0]/100], [len(gap)/100], ["BAD_prior"]))
                active = np.delete(np.arange(20), gap)
                if mode == "diff":
                    active = active[1:]
                expected = np.isin(np.arange(20), hits)
                with patch.object(osl, "detect_artefacts", return_value=expected[active]), \
                     patch.object(osl, "detect_maxfilt_zeros", return_value=expected):
                    osl.detect_badsegments(raw, "mag", mode=mode, detect_zeros=mode == "maxfilter")
                actual = np.zeros(20, bool)
                for ann in raw.annotations:
                    if ann["description"] != "BAD_prior":
                        start = round((ann["onset"] - raw.first_time) * 100)
                        length = round(ann["duration"] * 100)
                        self.assertGreater(length, 0)
                        actual[start:start + length] = True
                np.testing.assert_array_equal(actual, expected)


class DetectorStatus(unittest.TestCase):
    def test_failure_is_not_clean(self):
        def detect(raw, picks, **kwargs):
            if picks == "grad":
                raise RuntimeError("synthetic failure")
            raw.info["bads"].append("C0")
            return raw

        for policy in ("strict", "warn"):
            with self.subTest(policy=policy), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "sample_raw.fif"
                synthetic(["mag"] * 5 + ["grad"] * 5).save(path, verbose=False)
                cfg = {"on_error": policy, "find_bad_channels": {"osl": {"significance_level": .05}}}
                args = Namespace(input=str(path), output=tmp, config=json.dumps(cfg), annot=False)
                with patch.object(app, "detect_badchannels", detect):
                    if policy == "strict":
                        with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
                            app.main(args)
                        self.assertFalse((root / "sample_raw_bad_channels.txt").exists())
                    else:
                        app.main(args)
                        self.assertEqual((root / "sample_raw_bad_channels.txt").read_text(), "C0\n")
                self.assertTrue((root / "artifact_qc.json").exists())
                qc = json.loads((root / "artifact_qc.json").read_text())
                self.assertEqual(qc["status"], "partial_failure")
                self.assertIn("synthetic failure", qc["detectors"]["channels.osl.grad"]["error"])
                self.assertEqual(qc["detectors"]["channels.osl.mag"]["status"], "detected")

    def test_absent_type_and_failed_segments(self):
        raw = synthetic(["mag"] * 6)
        with patch.object(app, "detect_badsegments", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                app.find_bad_segments(raw, {"osl": {"segment_len": 100}, "on_error": "strict"})
        with patch.object(app, "detect_badsegments", return_value=raw) as detector:
            app.find_bad_segments(raw, {"osl": {"segment_len": 100}})
            self.assertEqual([c.kwargs["picks"] for c in detector.call_args_list], ["mag"])


class IcaSafety(unittest.TestCase):
    def test_rule_ecg_uses_only_usable_samples_and_reports_internal_failure(self):
        from tools.ica_classify import ICs_classification as rules
        raw = synthetic(["mag", "mag"], 4000)
        raw.set_annotations(mne.Annotations([10], [2], ["BAD_manual"]))
        lengths = []

        def fail_after_read(data, **kwargs):
            lengths.append(len(data))
            raise RuntimeError("ECG fixture failure")

        with tempfile.TemporaryDirectory() as tmp, patch.object(rules, "replace_outliers", fail_after_read):
            source = Path(tmp) / "sources_raw.fif"
            raw.save(source, verbose=False)
            with self.assertRaisesRegex(RuntimeError, "ECG fixture failure"):
                rules.classify_ics(source, "unused", config={
                    "collect_eog_rules": False, "collect_outlier_rules": False, "on_error": "strict"})
            self.assertEqual(lengths, [3800])

    def test_source_annotations_survive_fif(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = synthetic(["mag"] * 8, 3000, 200)
            raw._data[:] = np.random.default_rng(42).laplace(size=raw._data.shape) * 1e-12
            raw.save(root / "test_raw.fif", verbose=False)
            (root / "channels.txt").touch()
            mne.Annotations([3], [2], ["BAD_manual"]).save(root / "segments.txt")
            run_ica.run_ica("sample", root, root / "plots", root / "test_raw.fif",
                            "sample-ica.fif", 3, "meg", root / "channels.txt",
                            root / "segments.txt", 2025)
            result = mne.io.read_raw_fif(root / "ica_sources.fif", verbose=False)
            self.assertEqual(result.first_samp, raw.first_samp)
            self.assertEqual(result.get_data(reject_by_annotation="omit").shape[1], 2800)

    def test_flat_ratio_uses_samples_not_channel_count(self):
        self.assertGreater(run_ica_label.calculate_flat_ratio(np.ones((1, 250))), .9)

    def test_fallback_is_opt_in_and_uses_the_same_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = synthetic(["mag"] * 6, 2500)
            raw._data[:] = np.random.default_rng(44).laplace(size=raw._data.shape) * 1e-12
            raw.set_annotations(mne.Annotations([2], [2], ["BAD_manual"]))
            model, attempts = run_ica.fit_checked_ica(
                raw, 4, "meg", 2025, Path(tmp) / "ica_fit.json",
                max_iter=1, fallback_method="picard")
            self.assertEqual([a["converged"] for a in attempts], [False, True])
            self.assertEqual(model.method, "picard")
            self.assertEqual(model.n_samples_, 2300)

    def test_fastica_warning_blocks_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = synthetic(["mag"] * 8, 2400, seed=1)
            raw.save(root / "test_raw.fif", verbose=False)
            (root / "channels.txt").touch()
            mne.Annotations([], [], []).save(root / "segments.txt")
            with self.assertRaisesRegex(RuntimeError, "converg"):
                run_ica.run_ica("test", root, root / "plots", root / "test_raw.fif",
                                "test-ica.fif", 8, "meg", root / "channels.txt",
                                root / "segments.txt", 2025)
            self.assertFalse((root / "test-ica.fif").exists())
            fit = json.loads((root / "ica_fit.json").read_text())
            self.assertEqual(fit["status"], "failed")
            self.assertEqual(fit["attempts"][0]["algorithm"], "fastica")
            self.assertEqual(fit["attempts"][0]["n_iter"], 1000)
            self.assertFalse(fit["attempts"][0]["converged"])
            from detector_qc import check_fit
            with self.assertRaisesRegex(RuntimeError, "failed"):
                check_fit(root / "test-ica.fif")

    def test_classifier_uses_fitting_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "record"
            sample.mkdir()
            raw = synthetic(["mag"] * 4 + ["ecg", "eog"], 4000, 123)
            raw._data[:4] = np.random.default_rng(5).laplace(size=(4, 4000)) * 1e-12
            raw.save(sample / "test_raw.fif", verbose=False)
            channels = root / "bad_channels.txt"
            segments = root / "bad_segments.txt"
            channels.write_text("C3\n")
            mne.Annotations([3], [2], ["BAD_manual"]).save(segments)
            prepared, _ = run_ica.prepare_ica_input(sample / "test_raw.fif", 2, "meg",
                                                     channels, segments)
            model = mne.preprocessing.ICA(n_components=2, random_state=42).fit(prepared.load_data())
            self.assertNotIn("C3", model.ch_names)
            self.assertEqual(model.n_samples_, 3800)
            model.save(sample / "test-ica.fif")
            seen = []
            def score(self, raw, **kwargs):
                seen.append((list(raw.info["bads"]), raw.get_data(reject_by_annotation="omit").shape[1]))
                return [], np.zeros(2)
            args = Namespace(raw_data_path=str(sample / "test_raw.fif"), ica_file=str(sample / "test-ica.fif"),
                             fname_bad_channels=str(channels), fname_bad_segments=str(segments),
                             ica_sources_file=None, output_dir=str(root / "report"), overwrite_existing=True,
                             refresh_existing=False, config=json.dumps({"mne_icalabel": False,
                             "rules_algorithm": False, "find_bads_ecg": {"ch_name": None}}))
            with patch.object(run_ica_label, "parse_arguments", return_value=args), \
                 patch.object(mne.preprocessing.ICA, "find_bads_ecg", score), \
                 patch.object(mne.preprocessing.ICA, "find_bads_eog", score):
                run_ica_label.main()
            self.assertEqual(seen, [(["C3"], 3800)] * 2)

            seen.clear()
            args.config = json.dumps({"mne_icalabel": True, "megnet_retrained": True,
                                      "mne_algorithm": False, "rules_algorithm": False})
            args.ica_sources_file = str(sample / "test_raw.fif")
            def model_inputs(config, raw, ica, ica_sources_file):
                seen.append((raw.n_times, ica_sources_file))
                return {}

            with patch.object(run_ica_label, "parse_arguments", return_value=args), \
                 patch.object(run_ica_label, "run_configured_megnet_detectors", model_inputs):
                run_ica_label.main()
            self.assertEqual(seen, [(3800, None), (3800, None)])

            args.config = json.dumps({"mne_icalabel": False, "rules_algorithm": False,
                                      "ic_ecg": False, "find_bads_eog": {"ch_name": ["C3", "C5"]}})
            seen.clear()
            with patch.object(run_ica_label, "parse_arguments", return_value=args), \
                 patch.object(mne.preprocessing.ICA, "find_bads_eog", score):
                run_ica_label.main()
            self.assertEqual(seen, [(["C3"], 3800)])
            qc = json.loads((root / "report/record/ica_label_qc.json").read_text())
            self.assertEqual(qc["status"], "partial_failure")
            self.assertEqual(qc["detectors"]["mne.eog.C3"]["status"], "failed")
            self.assertEqual(qc["detectors"]["mne.eog.C5"]["status"], "clean")

    def test_stale_manual_labels_are_not_applied(self):
        import apply_ica
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marked = root / "marked_components.txt"
            marked.write_text("1\n")
            (root / "ecg_eog_scores.json").write_text(json.dumps({
                "marked_components": {"review_required": True}}))
            with self.assertRaisesRegex(RuntimeError, "review"):
                apply_ica.apply_ica("unused", root / "test-ica.fif", marked, "unused", root, None, None)
            self.assertEqual(marked.read_text(), "1\n")
