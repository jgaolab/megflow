import json
import tempfile
import unittest
import os
import subprocess
import sys
from copy import deepcopy
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import mne
import numpy as np
from mne.io import RawArray

MEGFLOW_DIR = Path(__file__).resolve().parents[1] / "megflow"
if str(MEGFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(MEGFLOW_DIR))

import meg_detect_artifacts as detect_artifacts_module
from meg_detect_artifacts import main as detect_artifacts_main
import tools.deepreject.preprocessing as deepreject_preprocessing
from tools.deepreject.config import BADSEGNET_POSTPROCESS
from tools.deepreject.postprocess import artifact_probs_to_bad_intervals


DEFAULT_DEEPREJECT_PREPROC = [
    {
        "filter": {
            "l_freq": 1.0,
            "h_freq": 100.0,
            "method": "iir",
            "iir_params": {"order": 5, "ftype": "butter"},
        }
    },
    {"notch_filter": {"freqs": 50}},
    {"resample": {"sfreq": 250}},
]


class DeepRejectOptionalDependencyImportTests(unittest.TestCase):
    def test_preprocessing_import_does_not_require_torch(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            [
                str(MEGFLOW_DIR),
                env.get("PYTHONPATH", ""),
            ]
        ).rstrip(os.pathsep)
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys\n"
                    "sys.modules['torch'] = None\n"
                    "import tools.deepreject.preprocessing\n"
                ),
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class BadSegNetIntervalTests(unittest.TestCase):
    def test_threshold_equality_matches_float32_window_predictions(self):
        high = np.float32(BADSEGNET_POSTPROCESS["hysteresis_high"])
        below = np.nextafter(high, np.float32(0))
        self.assertEqual(artifact_probs_to_bad_intervals(
            [0.18, high, 0.18], duration_sec=2, **BADSEGNET_POSTPROCESS
        ), [(0.0, 6.0)])
        self.assertEqual(artifact_probs_to_bad_intervals(
            [0.2, below, 0.2], duration_sec=2, **BADSEGNET_POSTPROCESS
        ), [])

    def test_low_threshold_extension_and_inclusive_ten_second_gap(self):
        for gap, expected in [(5, [(0, 18)]), (6, [(0, 6), (18, 20)])]:
            with self.subTest(gap_windows=gap):
                probs = [0.2, 0.91, 0.22] + [0.05] * gap + [0.94]
                self.assertEqual(artifact_probs_to_bad_intervals(
                    probs, duration_sec=2, **BADSEGNET_POSTPROCESS
                ), expected)


class DeepRejectModelInputPreprocessingTests(unittest.TestCase):
    @staticmethod
    def _raw(sfreq=1000.0, duration=2.0, lowpass=None):
        rng = np.random.default_rng(2025)
        n_times = int(round(sfreq * duration))
        info = mne.create_info(
            ["MEG 001", "MEG 002", "EOG 001"],
            sfreq=sfreq,
            ch_types=["mag", "grad", "eog"],
        )
        raw = RawArray(rng.standard_normal((3, n_times)) * 1e-12, info, verbose=False)
        if lowpass is not None:
            raw.filter(
                l_freq=None,
                h_freq=float(lowpass),
                method="iir",
                iir_params={"order": 2, "ftype": "butter"},
                verbose=False,
            )
        return raw

    def _resolver(self):
        resolver = getattr(deepreject_preprocessing, "resolve_deepreject_preproc", None)
        self.assertIsNotNone(resolver, "DeepReject preprocessing resolver is required")
        return resolver

    def _applier(self):
        applier = getattr(deepreject_preprocessing, "apply_deepreject_preproc", None)
        self.assertIsNotNone(applier, "DeepReject model-input preprocessing applier is required")
        return applier

    def test_missing_null_and_empty_preproc_use_isolated_defaults(self):
        resolver = self._resolver()
        for value in (None, []):
            with self.subTest(value=value):
                resolved = resolver(value)
                self.assertEqual(resolved, DEFAULT_DEEPREJECT_PREPROC)
                self.assertIsNot(resolved, DEFAULT_DEEPREJECT_PREPROC)
                resolved[0]["filter"]["l_freq"] = 9.0
                self.assertEqual(resolver(None)[0]["filter"]["l_freq"], 1.0)

    def test_false_and_off_disable_internal_preprocessing(self):
        resolver = self._resolver()
        for value in (False, "false", "off"):
            with self.subTest(value=value):
                self.assertEqual(resolver(value), [])

    def test_nonempty_user_recipe_fully_replaces_default(self):
        custom = [{"resample": {"sfreq": 300}}]
        resolved = self._resolver()(custom)
        self.assertEqual(resolved, custom)
        self.assertIsNot(resolved, custom)
        self.assertNotIn("filter", resolved[0])

    def test_malformed_recipe_is_an_error(self):
        resolver = self._resolver()
        for value in (
            "filter",
            [{"filter": {}, "resample": {"sfreq": 250}}],
            [{"unknown": {}}],
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    resolver(value)

    def test_default_recipe_upsamples_200_hz_before_frequency_steps(self):
        raw = self._raw(sfreq=200.0, duration=4.0)
        before = raw.get_data().copy()

        with self.assertLogs(level="INFO") as captured:
            model_raw, provenance = self._applier()(raw, None)

        self.assertEqual(raw.info["sfreq"], 200.0)
        np.testing.assert_array_equal(raw.get_data(), before)
        self.assertEqual(model_raw.info["sfreq"], 250.0)
        self.assertEqual(provenance["recipe_source"], "default")
        self.assertEqual(provenance["resolved_recipe"], DEFAULT_DEEPREJECT_PREPROC)
        self.assertTrue(provenance["default_recipe_match"])
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["resample", "filter", "notch_filter"],
        )
        self.assertTrue(
            any(step["step"] == "notch_filter" for step in provenance["applied_steps"])
        )
        self.assertIn("source sampling rate is below 250 Hz", provenance["source_limitations"])
        self.assertIn(
            "DeepReject model input resampled from 200.0 Hz to 250.0 Hz "
            "(model-only; main FIF unchanged).",
            "\n".join(captured.output),
        )

    def test_narrow_source_bandwidth_continues_and_records_limitation(self):
        raw = self._raw(sfreq=500.0, duration=4.0, lowpass=30.0)

        model_raw, provenance = self._applier()(raw, None)

        self.assertEqual(model_raw.info["sfreq"], 250.0)
        self.assertIn("source low-pass is below 100 Hz", provenance["source_limitations"])
        self.assertEqual(provenance["source_before"]["lowpass_hz"], 30.0)
        self.assertEqual(provenance["model_input_after"]["sfreq_hz"], 250.0)

    def test_filter_skips_only_inadmissible_frequency_part_with_reason(self):
        raw = self._raw(sfreq=100.0, duration=4.0)
        recipe = [{"filter": {"l_freq": 1.0, "h_freq": 100.0, "method": "iir"}}]

        model_raw, provenance = self._applier()(raw, recipe)

        self.assertEqual(raw.info["highpass"], 0.0)
        self.assertEqual(model_raw.info["highpass"], 1.0)
        step = provenance["applied_steps"][0]
        self.assertEqual(step["status"], "applied")
        self.assertEqual(step["l_freq"], 1.0)
        self.assertIsNone(step["h_freq"])
        self.assertIn("h_freq=100 Hz", step.get("reason", ""))

    def test_notch_uses_mne_design_domain_to_resample_before_filtering(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {"notch_filter": {"freqs": 50}},
            {"resample": {"sfreq": 250}},
        ]

        try:
            model_raw, provenance = self._applier()(raw, recipe)
        except ValueError as exc:
            self.fail(f"future resample should make the MNE notch design valid: {exc}")

        self.assertEqual(model_raw.info["sfreq"], 250.0)
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["resample", "notch_filter"],
        )
        self.assertEqual(provenance["applied_steps"][1]["status"], "applied")

    def test_notch_without_admissible_future_resample_is_skipped(self):
        raw = self._raw(sfreq=101.0, duration=10.0)

        try:
            model_raw, provenance = self._applier()(
                raw,
                [{"notch_filter": {"freqs": 50}}],
            )
        except ValueError as exc:
            self.fail(f"inadmissible MNE notch design should be skipped: {exc}")

        self.assertEqual(model_raw.info["sfreq"], 101.0)
        step = provenance["applied_steps"][0]
        self.assertEqual(step["step"], "notch_filter")
        self.assertEqual(step["status"], "skipped")
        self.assertIn("MNE notch design", step.get("reason", ""))

    def test_notch_preserves_per_frequency_widths_when_partially_skipping(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {
                "notch_filter": {
                    "freqs": [10, 50],
                    "notch_widths": [0.1, 0.25],
                }
            }
        ]

        try:
            _, provenance = self._applier()(raw, recipe)
        except ValueError as exc:
            self.fail(f"valid per-frequency notch widths must remain aligned: {exc}")

        step = provenance["applied_steps"][0]
        self.assertEqual(step["status"], "applied")
        self.assertEqual(step["freqs"], [10.0])
        self.assertIn("50 Hz", step.get("reason", ""))

    def test_notch_resamples_when_future_target_improves_admissible_subset(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {
                "notch_filter": {
                    "freqs": [50, 100],
                    "notch_widths": [0.2, 0.4],
                }
            },
            {"resample": {"sfreq": 180}},
        ]

        model_raw, provenance = self._applier()(raw, recipe)

        self.assertEqual(model_raw.info["sfreq"], 180.0)
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["resample", "notch_filter"],
        )
        notch_step = provenance["applied_steps"][1]
        self.assertEqual(notch_step["status"], "applied")
        self.assertEqual(notch_step["freqs"], [50.0])
        self.assertEqual(notch_step["notch_widths"], [0.2])
        self.assertIn("100 Hz", notch_step.get("reason", ""))

    def test_notch_does_not_resample_when_future_target_has_no_improvement(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {"notch_filter": {"freqs": [50, 100]}},
            {"resample": {"sfreq": 80}},
        ]

        model_raw, provenance = self._applier()(raw, recipe)

        self.assertEqual(model_raw.info["sfreq"], 80.0)
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["notch_filter", "resample"],
        )
        self.assertEqual(provenance["applied_steps"][0]["status"], "skipped")

    def test_notch_reordering_preserves_multiple_resample_order_and_final_target(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {"notch_filter": {"freqs": 50}},
            {"resample": {"sfreq": 80}},
            {"resample": {"sfreq": 250}},
        ]

        model_raw, provenance = self._applier()(raw, recipe)

        self.assertEqual(model_raw.info["sfreq"], 250.0)
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["resample", "resample", "notch_filter"],
        )
        self.assertEqual(
            [
                (step["sfreq_before"], step["sfreq_after"])
                for step in provenance["applied_steps"][:2]
            ],
            [(101.0, 80.0), (80.0, 250.0)],
        )
        self.assertEqual(provenance["applied_steps"][2]["status"], "applied")
        self.assertEqual(provenance["applied_steps"][2]["freqs"], [50.0])

    def test_notch_moves_after_first_partial_improvement_without_reversing_resamples(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {"notch_filter": {"freqs": [50, 100]}},
            {"resample": {"sfreq": 80}},
            {"resample": {"sfreq": 180}},
        ]

        model_raw, provenance = self._applier()(raw, recipe)

        self.assertEqual(model_raw.info["sfreq"], 180.0)
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["resample", "resample", "notch_filter"],
        )
        resamples = [
            step for step in provenance["applied_steps"] if step["step"] == "resample"
        ]
        self.assertEqual(
            [(step["sfreq_before"], step["sfreq_after"]) for step in resamples],
            [(101.0, 80.0), (80.0, 180.0)],
        )
        notch_step = provenance["applied_steps"][2]
        self.assertEqual(notch_step["status"], "applied")
        self.assertEqual(notch_step["freqs"], [50.0])
        self.assertIn("100 Hz", notch_step.get("reason", ""))

    def test_notch_with_no_improving_resample_keeps_all_resamples_in_order(self):
        raw = self._raw(sfreq=101.0, duration=10.0)
        recipe = [
            {"notch_filter": {"freqs": [50, 100]}},
            {"resample": {"sfreq": 80}},
            {"resample": {"sfreq": 90}},
        ]

        model_raw, provenance = self._applier()(raw, recipe)

        self.assertEqual(model_raw.info["sfreq"], 90.0)
        self.assertEqual(
            [step["step"] for step in provenance["applied_steps"]],
            ["notch_filter", "resample", "resample"],
        )
        self.assertEqual(provenance["applied_steps"][0]["status"], "skipped")
        self.assertEqual(
            [step["sfreq_after"] for step in provenance["applied_steps"][1:]],
            [80.0, 90.0],
        )

    def test_enabled_preprocessing_writes_model_only_fif_even_without_meg_pick(self):
        raw = self._raw(sfreq=200.0, duration=4.0)
        with tempfile.TemporaryDirectory() as tmpdir:
            source_path = Path(tmpdir) / "source_raw.fif"
            raw.save(source_path, overwrite=True, verbose=False)

            prediction_path, temporary_path, summary = (
                detect_artifacts_module._prepare_deepreject_input(
                    raw,
                    source_path,
                    tmpdir,
                    {"pick_meg_only": False},
                )
            )

            self.assertNotEqual(prediction_path, source_path)
            self.assertEqual(prediction_path, temporary_path)
            self.assertEqual(raw.info["sfreq"], 200.0)
            model_raw = mne.io.read_raw_fif(prediction_path, preload=False, verbose=False)
            self.assertEqual(model_raw.info["sfreq"], 250.0)
            self.assertEqual(model_raw.ch_names, raw.ch_names)
            self.assertEqual(summary["input_preprocessing"]["recipe_source"], "default")

    def test_legacy_scalar_fields_are_ignored_and_not_forwarded_to_predictor(self):
        raw = self._raw(sfreq=200.0, duration=4.0)
        prediction_call = {}

        class FakePredictor:
            def __init__(self, **kwargs):
                self.fold_workers = kwargs["fold_workers"]
                self.cpu_threads = kwargs["cpu_threads"]
                self.cpu_interop_threads = kwargs["cpu_interop_threads"]
                self.cache_models = True

            def predict_fif(self, path, **kwargs):
                prediction_call["kwargs"] = deepcopy(kwargs)
                prediction_call["sfreq"] = mne.io.read_raw_fif(
                    path, preload=False, verbose=False
                ).info["sfreq"]
                return SimpleNamespace(
                    backend="fake",
                    window_duration_sec=2.0,
                    artifact_folds=np.array([], dtype=int),
                    bad_channel_folds=np.array([], dtype=int),
                    artifact_probs=np.array([]),
                    bad_intervals=[],
                    ch_names=[],
                    bad_channel_pred=np.array([], dtype=int),
                    bad_channel_probs=None,
                )

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            detect_artifacts_module, "DeepRejectPredictor", FakePredictor
        ):
            source_path = Path(tmpdir) / "source_raw.fif"
            raw.save(source_path, overwrite=True, verbose=False)
            _, _, summary = detect_artifacts_module.run_deepreject_detection(
                raw,
                source_path,
                {
                    "runtime_cpus": 4,
                    "deepreject": {
                        "enabled": True,
                        "pick_meg_only": False,
                        "filter_l_freq": 9,
                        "filter_h_freq": 20,
                        "resample_sfreq": 50,
                    },
                },
                tmpdir,
            )

        self.assertEqual(prediction_call["sfreq"], 250.0)
        for legacy_field in ("filter_l_freq", "filter_h_freq", "resample_sfreq"):
            self.assertNotIn(legacy_field, prediction_call["kwargs"])
        self.assertEqual(summary["input_preprocessing"]["recipe_source"], "default")

    def test_temporary_model_input_is_removed_after_successful_prediction(self):
        raw = self._raw(sfreq=200.0, duration=4.0)

        class SuccessfulPredictor:
            def __init__(self, **kwargs):
                self.fold_workers = kwargs["fold_workers"]
                self.cpu_threads = kwargs["cpu_threads"]
                self.cpu_interop_threads = kwargs["cpu_interop_threads"]
                self.cache_models = True

            def predict_fif(self, path, **kwargs):
                return SimpleNamespace(
                    backend="fake",
                    window_duration_sec=2.0,
                    artifact_folds=np.array([], dtype=int),
                    bad_channel_folds=np.array([], dtype=int),
                    artifact_probs=np.array([]),
                    bad_intervals=[],
                    ch_names=[],
                    bad_channel_pred=np.array([], dtype=int),
                    bad_channel_probs=None,
                )

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            detect_artifacts_module, "DeepRejectPredictor", SuccessfulPredictor
        ):
            source_path = Path(tmpdir) / "source_raw.fif"
            raw.save(source_path, overwrite=True, verbose=False)
            detect_artifacts_module.run_deepreject_detection(
                raw,
                source_path,
                {
                    "runtime_cpus": 4,
                    "deepreject": {"enabled": True, "pick_meg_only": False},
                },
                tmpdir,
            )
            self.assertEqual(
                list(Path(tmpdir).glob("*_deepreject_model_input_raw.fif")),
                [],
            )

    def test_temporary_model_input_is_removed_when_prediction_fails(self):
        raw = self._raw(sfreq=200.0, duration=4.0)
        prediction_state = {}

        class FailingPredictor:
            def __init__(self, **kwargs):
                pass

            def predict_fif(self, path, **kwargs):
                prediction_state["created"] = Path(path).is_file()
                raise RuntimeError("synthetic prediction failure")

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            detect_artifacts_module, "DeepRejectPredictor", FailingPredictor
        ):
            source_path = Path(tmpdir) / "source_raw.fif"
            raw.save(source_path, overwrite=True, verbose=False)
            with self.assertRaisesRegex(RuntimeError, "synthetic prediction failure"):
                detect_artifacts_module.run_deepreject_detection(
                    raw,
                    source_path,
                    {
                        "runtime_cpus": 4,
                        "deepreject": {"enabled": True, "pick_meg_only": False},
                    },
                    tmpdir,
                )
            self.assertTrue(prediction_state["created"])
            self.assertEqual(
                list(Path(tmpdir).glob("*_deepreject_model_input_raw.fif")),
                [],
            )

    def test_partial_model_input_is_removed_when_save_fails(self):
        raw = self._raw(sfreq=250.0, duration=4.0)

        def partial_save_then_fail(instance, path, **kwargs):
            Path(path).write_bytes(b"partial-fif")
            raise RuntimeError("synthetic save failure")

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            mne.io.BaseRaw,
            "save",
            partial_save_then_fail,
        ):
            with self.assertRaisesRegex(RuntimeError, "synthetic save failure"):
                detect_artifacts_module._prepare_deepreject_input(
                    raw,
                    Path(tmpdir) / "source_raw.fif",
                    tmpdir,
                    {"pick_meg_only": False},
                )
            self.assertEqual(
                list(Path(tmpdir).rglob("*deepreject_model_input*")),
                [],
            )

    def test_partial_model_input_is_retained_when_save_fails_with_keep(self):
        raw = self._raw(sfreq=250.0, duration=4.0)

        def partial_save_then_fail(instance, path, **kwargs):
            Path(path).write_bytes(b"partial-fif")
            raise RuntimeError("synthetic kept save failure")

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            mne.io.BaseRaw,
            "save",
            partial_save_then_fail,
        ):
            with self.assertRaisesRegex(RuntimeError, "synthetic kept save failure"):
                detect_artifacts_module._prepare_deepreject_input(
                    raw,
                    Path(tmpdir) / "source_raw.fif",
                    tmpdir,
                    {
                        "pick_meg_only": False,
                        "keep_meg_only_input": True,
                    },
                )
            retained = list(Path(tmpdir).rglob("*deepreject_model_input*"))
            self.assertEqual(len(retained), 1)
            self.assertEqual(retained[0].read_bytes(), b"partial-fif")

    @staticmethod
    def _simulated_split_save(instance, path, **kwargs):
        path = Path(path)
        path.write_bytes(b"base-fif")
        path.with_name(f"{path.stem}-1{path.suffix}").write_bytes(b"split-1")
        path.with_name(f"{path.stem}-2{path.suffix}").write_bytes(b"split-2")

    @staticmethod
    def _empty_prediction():
        return SimpleNamespace(
            backend="fake",
            window_duration_sec=2.0,
            artifact_folds=np.array([], dtype=int),
            bad_channel_folds=np.array([], dtype=int),
            artifact_probs=np.array([]),
            bad_intervals=[],
            ch_names=[],
            bad_channel_pred=np.array([], dtype=int),
            bad_channel_probs=None,
        )

    def test_bad_segments_round_trip_through_fif_txt_and_ica(self):
        from run_ica import prepare_ica_input

        cases = [(0, None), (200, None), (3000, None), (200, 0), (200, 123456)]
        for first_samp, microsecond in cases:
            with self.subTest(first_samp=first_samp, microsecond=microsecond), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "test_raw.fif"
                info = mne.create_info(["MEG 001", "MEG 002", "MEG 003"], 100.0, "mag")
                raw = RawArray(np.zeros((3, 2100)), info, first_samp=first_samp, verbose=False)
                if microsecond is not None:
                    raw.set_meas_date(datetime(2020, 1, 1, microsecond=microsecond, tzinfo=timezone.utc))
                raw.set_annotations(mne.Annotations([1, 20.25], [0.01, 0.25], ["stim", "BAD_manual"]))
                raw.save(path, verbose=False)
                prediction = self._empty_prediction()
                prediction.artifact_probs = np.ones(10)
                prediction.artifact_folds = np.array([0])
                prediction.bad_intervals = [(0.0, 20.0)]
                config = {
                    "find_bad_segments": {"keep_existing_annotations": True},
                    "deepreject": {"enabled": True, "preproc": False, "on_error": "raise"},
                }
                with mock.patch.object(detect_artifacts_module, "DeepRejectPredictor") as predictor:
                    predictor.return_value = SimpleNamespace(predict_fif=mock.Mock(return_value=prediction))
                    detect_artifacts_main(Namespace(
                        input=str(path), output=tmp, annot=True, config=json.dumps(config),
                    ))

                sidecar = root / "test_raw_bad_segments.txt"
                annotations = mne.read_annotations(sidecar)
                relative = np.array([0.0, 1.0, 20.25])
                offset = raw.first_time if microsecond is not None else 0.0
                self.assertEqual(annotations.orig_time, raw.info["meas_date"])
                np.testing.assert_allclose(annotations.onset, relative + offset, atol=1e-5)
                np.testing.assert_allclose(annotations.duration, [20, 0.01, 0.25], atol=1e-5)
                summary = json.loads((root / "deepreject_summary.json").read_text())
                self.assertEqual(summary["annotation_onset_offset_sec"], offset)
                self.assertEqual(summary["bad_intervals"][0]["onset_sec"], 0.0)
                prepared, validation = prepare_ica_input(
                    path, 2, "meg", root / "test_raw_bad_channels.txt", sidecar,
                )
                for result in (mne.io.read_raw_fif(path, verbose=False), prepared):
                    np.testing.assert_allclose(result.annotations.onset, relative + raw.first_time)
                    np.testing.assert_allclose(result.annotations.duration, [20, 0.01, 0.25], atol=1e-5)
                self.assertEqual(validation["bad_samples"], 2025)
                self.assertEqual(validation["usable_samples"], 75)

    def test_osl_attached_annotations_keep_their_samples(self):
        raw = RawArray(np.zeros((1, 1000)), mne.create_info(["MEG 001"], 100, "mag"),
                       first_samp=200, verbose=False)

        def append_osl_segment(raw, picks, **kwargs):
            if picks == "mag":
                raw.annotations.append(raw.first_time + 1.0, 0.5, "BAD_osl")
            return raw

        with mock.patch.object(detect_artifacts_module, "detect_badsegments", append_osl_segment):
            detect_artifacts_module.find_bad_segments(raw, {"osl": {"segment_len": 100}})
        np.testing.assert_allclose(raw.annotations.onset, [raw.first_time + 1.0])

    def test_window_scores_distinguish_unscored_tail_and_disabled_badsegnet(self):
        raw = self._raw(sfreq=250.0, duration=5.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test_raw.fif"
            raw.save(path, verbose=False)
            record = deepreject_preprocessing.load_single_fif_record(
                path, None, None, None, 1.0, 1.0, window_duration_sec=2.0
            )
            self.assertEqual(record["window_array"].shape, (2, 2, 500))
            for enabled in (True, False):
                with self.subTest(enabled=enabled), mock.patch.object(
                    detect_artifacts_module, "DeepRejectPredictor"
                ) as predictor:
                    prediction = self._empty_prediction()
                    # The runtime allocates zeros even when BadSegNet is disabled.
                    prediction.artifact_probs = np.array([0.0, 0.25]) if enabled else np.zeros(2)
                    if enabled:
                        prediction.artifact_folds = np.array([0])
                    predictor.return_value = SimpleNamespace(
                        predict_fif=mock.Mock(return_value=prediction)
                    )
                    cfg = {"enabled": True, "run_bad_segments": enabled, "preproc": False}
                    detect_artifacts_module.run_deepreject_detection(
                        raw, path, {"deepreject": cfg}, tmp
                    )
                    summary = json.loads((Path(tmp) / "deepreject_summary.json").read_text())
                    self.assertEqual(summary["bad_intervals"], [])
                    self.assertEqual(summary["run_bad_segments"], enabled)
                    self.assertEqual(summary["artifact_window_duration_sec"], 2.0)
                    self.assertEqual(summary["artifact_window_count"], 2 if enabled else 0)
                    self.assertEqual(summary["artifact_probs"], [0.0, 0.25] if enabled else [])
                    self.assertEqual(summary["artifact_scored_until_sec"], 4.0 if enabled else 0.0)
                    self.assertEqual(summary["artifact_unscored_tail_sec"], 1.0 if enabled else 5.0)

    def _run_with_simulated_split(self, tmpdir, *, fail_prediction=False, keep=False):
        raw = self._raw(sfreq=250.0, duration=4.0)

        prediction = self._empty_prediction()

        class SplitPredictor:
            def __init__(self, **kwargs):
                self.fold_workers = kwargs["fold_workers"]
                self.cpu_threads = kwargs["cpu_threads"]
                self.cpu_interop_threads = kwargs["cpu_interop_threads"]
                self.cache_models = True

            def predict_fif(self, path, **kwargs):
                if fail_prediction:
                    raise RuntimeError("synthetic split prediction failure")
                return prediction

        source_path = Path(tmpdir) / "source_raw.fif"
        with mock.patch.object(
            detect_artifacts_module,
            "DeepRejectPredictor",
            SplitPredictor,
        ), mock.patch.object(
            mne.io.BaseRaw,
            "save",
            self._simulated_split_save,
        ):
            config = {
                "runtime_cpus": 4,
                "deepreject": {
                    "enabled": True,
                    "pick_meg_only": False,
                    "keep_meg_only_input": keep,
                },
            }
            if fail_prediction:
                with self.assertRaisesRegex(
                    RuntimeError,
                    "synthetic split prediction failure",
                ):
                    detect_artifacts_module.run_deepreject_detection(
                        raw,
                        source_path,
                        config,
                        tmpdir,
                    )
            else:
                detect_artifacts_module.run_deepreject_detection(
                    raw,
                    source_path,
                    config,
                    tmpdir,
                )
        return sorted(Path(tmpdir).rglob("*deepreject_model_input*"))

    def test_all_split_model_input_files_are_removed_after_success(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(self._run_with_simulated_split(tmpdir), [])

    def test_all_split_model_input_files_are_removed_after_prediction_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(
                self._run_with_simulated_split(tmpdir, fail_prediction=True),
                [],
            )

    def test_explicit_keep_preserves_all_split_model_input_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            retained = self._run_with_simulated_split(tmpdir, keep=True)
            self.assertEqual(len(retained), 3)

    def test_explicit_keep_preserves_split_files_after_prediction_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            retained = self._run_with_simulated_split(
                tmpdir,
                fail_prediction=True,
                keep=True,
            )
            self.assertEqual(len(retained), 3)


class DeepRejectRuntimeParallelismTests(unittest.TestCase):
    def _resolve_parallelism(self, runtime_cpus, fold_workers="auto", cpu_threads="auto", folds=None):
        resolver = getattr(detect_artifacts_module, "_resolve_deepreject_parallelism", None)
        self.assertIsNotNone(resolver, "DeepReject runtime parallelism resolver is required")
        return resolver(
            runtime_cpus=runtime_cpus,
            fold_workers=fold_workers,
            cpu_threads=cpu_threads,
            folds=folds,
        )

    def _resolve_image_jobs(self, requested, runtime_cpus):
        resolver = getattr(detect_artifacts_module, "_resolve_artifact_image_n_jobs", None)
        self.assertIsNotNone(resolver, "Artifact image worker resolver is required")
        return resolver(requested=requested, runtime_cpus=runtime_cpus)

    def test_auto_parallelism_uses_representative_cpu_budgets(self):
        expected = {
            4: (1, 4),
            8: (2, 4),
            16: (4, 4),
            20: (5, 4),
            24: (4, 6),
        }
        for runtime_cpus, pair in expected.items():
            with self.subTest(runtime_cpus=runtime_cpus):
                self.assertEqual(self._resolve_parallelism(runtime_cpus), pair)

    def test_explicit_preferences_are_preserved_or_scaled_under_budget(self):
        cases = (
            (16, 2, 3, (2, 3)),
            (8, 5, 4, (2, 4)),
            (4, 5, 4, (1, 4)),
            (8, "auto", 4, (2, 4)),
            (8, 2, "auto", (2, 4)),
        )
        for runtime_cpus, workers, threads, expected in cases:
            with self.subTest(
                runtime_cpus=runtime_cpus,
                fold_workers=workers,
                cpu_threads=threads,
            ):
                resolved = self._resolve_parallelism(
                    runtime_cpus,
                    fold_workers=workers,
                    cpu_threads=threads,
                )
                self.assertEqual(resolved, expected)
                self.assertLessEqual(resolved[0] * resolved[1], runtime_cpus)

    def test_fold_workers_never_exceed_selected_folds(self):
        workers, threads = self._resolve_parallelism(
            16,
            fold_workers="auto",
            cpu_threads="auto",
            folds=[0, 1, 2],
        )
        self.assertEqual((workers, threads), (2, 8))
        self.assertLessEqual(workers, 3)
        self.assertLessEqual(workers * threads, 16)

    def test_artifact_image_workers_are_capped_by_runtime_cpus(self):
        cases = (
            ("auto", 4, 4),
            (8, 4, 4),
            (2, 4, 2),
            (None, 3, 3),
        )
        for requested, runtime_cpus, expected in cases:
            with self.subTest(requested=requested, runtime_cpus=runtime_cpus):
                self.assertEqual(
                    self._resolve_image_jobs(requested, runtime_cpus),
                    expected,
                )


class PsdChannelMappingTests(unittest.TestCase):
    def test_psd_names_and_provenance_ignore_auxiliary_and_preexisting_bad_rows(self):
        names = ["STI 014"] + [f"MEG {i:03d}" for i in range(1, 42)]
        info = mne.create_info(names, 100.0, ["stim"] + ["mag"] * 41)
        data = np.random.default_rng(42).standard_normal((len(names), 1000)) * 1e-12
        data[1] *= 1000  # A pre-existing bad channel must stay out of the PSD statistics.
        data[-1] *= 100
        raw = RawArray(data, info, verbose=False)
        raw.info["bads"] = ["MEG 001"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "test_raw.fif"
            raw.save(path, verbose=False)
            detect_artifacts_main(Namespace(
                input=str(path), output=tmp, annot=False,
                config="find_bad_channels: {psd: {std_multiplier: 6}}",
            ))
            self.assertEqual(
                (root / "test_raw_bad_channels.txt").read_text().splitlines(),
                ["MEG 001", "MEG 041"],
            )
            payload = json.loads((root / "test_raw_bad_channels_description.json").read_text())
            sources = {row["channel"]: row["sources"] for row in payload["bad_channels"]}
            self.assertEqual(sources["MEG 041"], ["PSD outlier"])
            self.assertNotIn("PSD outlier", sources["MEG 001"])


class ArtifactMaskGenerationTests(unittest.TestCase):
    def test_mask_is_generated_when_detailed_artifact_images_are_disabled(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            output_dir = tmpdir / "artifact_report"
            output_dir.mkdir()
            raw_file = tmpdir / "synthetic_raw.fif"
            info = mne.create_info(["MEG 001", "MEG 002"], 100.0, ch_types=["mag", "mag"])
            raw = RawArray(np.zeros((2, 1000)), info, verbose=False)
            raw.save(raw_file, overwrite=True, verbose=False)

            (output_dir / "synthetic_raw_bad_channels.txt").write_text("MEG 002\n")
            annotations = mne.Annotations(
                onset=[2.0],
                duration=[1.0],
                description=["BAD_test"],
            )
            annotations.save(output_dir / "synthetic_raw_bad_segments.txt", overwrite=True)

            detect_artifacts_main(
                Namespace(
                    input=str(raw_file),
                    output=str(output_dir),
                    config="artifact_images_enabled: false",
                )
            )

            mask_file = output_dir / "check_imgs" / "artifact_mask_heatmap.jpg"
            self.assertTrue(mask_file.is_file())
            self.assertGreater(mask_file.stat().st_size, 1000)


if __name__ == "__main__":
    unittest.main()
