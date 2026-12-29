"""OPM source invariants on real, small MNE sensor arrays."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

import mne
import numpy as np

# The lightweight validation environment does not install optional AutoReject.
if "autoreject" not in sys.modules:
    try:
        import autoreject
    except ModuleNotFoundError as error:
        if error.name != "autoreject":
            raise
        autoreject = types.ModuleType("autoreject")
        autoreject.AutoReject = None
        autoreject.get_rejection_threshold = None
        sys.modules["autoreject"] = autoreject

import forward_solution
from opm_data import recording
from tools.opm.model import publish_model, load_opm_model
from tools.opm.stage import make_stage


class OPMSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "trial_preproc-raw.fif"
        self.forward = self.folder / "trial-fwd.fif"
        self.clean = self.folder / "trial-clean-raw.fif"
        self.epochs = self.folder / "trial-epo.fif"

    def prepare(self, method, **params):
        raw = recording()
        raw.info["bads"] = ["OPM001"]
        result = {}
        options = dict(method=method)
        if method == "amm":
            options.update(li=3, le=2, corr_lim=1.)
        options.update(params)
        make_stage(result)({"raw": raw}, options)
        raw.save(self.path, overwrite=True, verbose=False)
        publish_model(self.path, result)
        # Post-QC: remove a physical input and change the output order.
        raw.info["bads"] += ["OPM008"]
        raw.save(self.clean, overwrite=True, verbose=False)
        picks = mne.pick_types(raw.info, meg="mag")[::-1]
        from epochs import prepare_epoching_raw_and_events
        raw, events, _ = prepare_epoching_raw_and_events(
            raw, {"find_events": {"stim_channel": "STI", "shortest_event": 1}})
        epochs = mne.Epochs(raw, events, tmin=-.1, tmax=.25, baseline=None, picks=picks,
                            proj=False, preload=True, verbose=False)
        epochs.save(self.epochs, overwrite=True, verbose=False)
        return mne.read_epochs(self.epochs, proj=False, preload=True, verbose=False)

    def test_marked_forward_requires_matching_model(self):
        self.prepare("hfc")
        with self.assertRaisesRegex(ValueError, "OPM"):
            forward_solution.read_measurement_info(self.epochs, "epochs")

    def test_forward_reordering_exclusions_and_fif_round_trip(self):
        for method in ("amm", "hfc"):
            with self.subTest(method=method):
                epochs = self.prepare(method)
                basis = forward_solution.load_source_model(epochs.info, self.path)
                center = (.011, -.013, .022)
                bem = mne.make_sphere_model(r0=center, head_radius=None, verbose=False)
                src = mne.setup_volume_source_space(
                    pos=35., sphere=(*center, .055), exclude=5., verbose=False)
                physical = mne.make_forward_solution(
                    basis.info, trans=None, src=src, bem=bem, eeg=False, verbose=False)
                model = load_opm_model(self.path)
                names = model["good_ch_names"].tolist()
                self.assertEqual(physical.ch_names, names)
                self.assertIn("OPM008", names)
                self.assertNotIn("OPM008", epochs.ch_names)
                self.assertNotIn("OPM001", names)
                rows = [names.index(ch) for ch in epochs.ch_names]
                expected = model["Pin"][rows] @ physical["sol"]["data"]
                fwd = forward_solution.compute_forward_solution(
                    epochs.info, None, src, bem, self.forward, opm=basis)
                self.assertEqual(fwd.ch_names, epochs.ch_names)
                self.assertEqual(fwd["info"]["projs"], [])
                np.testing.assert_allclose(fwd["sol"]["data"], expected, atol=1e-18)
                stored = mne.read_forward_solution(self.forward, verbose=False)
                np.testing.assert_allclose(stored["sol"]["data"], expected, rtol=1e-6)
                self.assertTrue(mne.io.read_info(self.clean, verbose=False)["projs"])

    def test_epoching_does_not_reapply_ssp_on_a_subset(self):
        for method in ("hfc", "amm"):
            with self.subTest(method=method):
                epochs = self.prepare(method)
                raw = mne.io.read_raw_fif(self.clean, preload=True, verbose=False)
                picks = [raw.ch_names.index(name) for name in epochs.ch_names]
                expected = np.stack([
                    raw.get_data(picks, start=s - raw.first_samp - 25, stop=s - raw.first_samp + 63)
                    for s in epochs.events[:, 0]])
                np.testing.assert_allclose(epochs.get_data(), expected, atol=1e-19, rtol=1e-6)
                self.assertFalse(epochs.info["projs"])

    def test_ica_does_not_refit_the_projection_after_post_qc(self):
        from run_ica import prepare_ica_input, fit_checked_ica

        channels = self.folder / "bad_channels.txt"
        channels.write_text("OPM001\nOPM008\n")
        segments = self.folder / "test-annot.fif"
        mne.Annotations([], [], []).save(segments)
        for method in ("amm", "hfc"):
            with self.subTest(method=method):
                self.prepare(method)
                raw, _ = prepare_ica_input(self.path, 3, "meg", channels, segments)
                ica, _ = fit_checked_ica(raw.load_data(), 3, "meg", 7, self.folder / "fit.json")
                fn = self.folder / "test-ica.fif"
                ica.save(fn, overwrite=True)
                saved = mne.preprocessing.read_ica(fn, verbose=False)
                # Applying no exclusions must leave S @ P @ X unchanged, even
                # with fresh active-projector metadata on the re-opened Raw.
                original = mne.io.read_raw_fif(self.clean, preload=True, verbose=False)
                applied = saved.apply(original.copy(), exclude=[], verbose=False)
                np.testing.assert_allclose(applied.get_data(saved.ch_names),
                                           original.get_data(saved.ch_names),
                                           rtol=1e-10, atol=1e-24)
                self.assertTrue(original.info["projs"])

    def test_mismatched_geometry_and_projector_rejected(self):
        epochs = self.prepare("amm")
        for change in ("geometry", "projector", "id", "transform"):
            info = mne.io.read_info(self.clean, verbose=False) if change == "projector" else epochs.info.copy()
            if change == "geometry":
                info["chs"][2]["loc"][0] += .001
            if change == "projector":
                info["projs"][0]["desc"] = "other SSP"
            if change == "id":
                info["description"] = ""
            if change == "transform":
                info["dev_head_t"]["trans"][0, 3] += .001
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "OPM"):
                forward_solution.load_source_model(info, self.path)

    def test_mixed_raw_only_imaged_using_explicit_magnetometer_selection(self):
        from tools.opm.source import analysis_model
        self.prepare("hfc")
        raw = mne.io.read_raw_fif(self.clean, preload=True, verbose=False)
        info = mne.create_info(["GRAD"], raw.info["sfreq"], ["grad"])
        extra = mne.io.RawArray(np.zeros((1, raw.n_times)), info,
                                first_samp=raw.first_samp, verbose=False)
        raw.add_channels([extra], force_update_info=True)
        # Forward reads full Raw Info, while source.data_type selects the
        # analysis channels. Extra channels must never enter the operator.
        forward = forward_solution.load_source_model(raw.info, self.path)
        with self.assertRaisesRegex(ValueError, "OPM"):
            analysis_model(raw.copy().pick("meg", exclude="bads"), self.path)
        analysis = analysis_model(raw.pick("mag", exclude="bads"), self.path)
        self.assertEqual(forward.channels, analysis.channels)
        np.testing.assert_array_equal(forward.operator, analysis.operator)
        self.assertNotIn("GRAD", forward.info.ch_names)

    def covariance(self, source=None, noise=None, mode="epochs", config=None, **options):
        from compute_covariance import compute_covariances
        settings = dict(
            task_type="task", find_events=dict(stim_channel="STI", shortest_event=1),
            epochs=dict(event_id=1, tmin=-.1, tmax=.25, baseline=None,
                        picks="mag", preload=True),
            covariance=dict(tmin=-.1, tmax=0., method="empirical"))
        if config:
            settings.update(config)
        return compute_covariances(
            noise or (self.clean if mode == "epochs" else None),
            source or self.epochs, "raw" if source else "epochs",
            "", self.folder, mode, settings,
            dict(source_methods=options.pop("source_methods", ["dSPM", "LCMV"]), LCMV=dict(
                data_covariance=dict(method="empirical", tmin=.01,
                                     tmax=2. if source else .2)), **options),
            visualize=False, opm_preproc_file=self.path)

    def test_bound_and_no_double_projection(self):
        # Reference: src_tra gated_kneedle on this deterministic fixture.
        for method, bound, effective in (("amm", 15, 15), ("hfc", 36, 35)):
            with self.subTest(method=method):
                epochs = self.prepare(method)
                noise, data, rank = self.covariance()
                payload = json.loads((self.folder / "resolved-rank.json").read_text())
                self.assertEqual(payload["opm"]["spatial_rank"], bound)
                self.assertEqual(payload["rank"], rank)
                self.assertEqual(payload["channels"], epochs.ch_names)
                self.assertEqual(rank, {"mag": effective})
                for file, lo, hi in ((noise, -.1, 0.), (data, .01, .2)):
                    actual = mne.read_cov(file, verbose=False)
                    self.assertEqual(actual.ch_names, epochs.ch_names)
                    self.assertFalse(actual["projs"])
                    expected = mne.compute_covariance(
                        epochs, tmin=lo, tmax=hi, rank=rank, method="empirical", verbose=False)
                    np.testing.assert_allclose(actual.data, expected.data, atol=1e-30, rtol=3e-6)
                self.assertTrue(mne.io.read_info(self.clean, verbose=False)["projs"])

    def test_wrong_rank_unmatched_noise_and_raw_target(self):
        self.prepare("amm")
        for mode in ("raw", "none"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "OPM"):
                self.covariance(mode=mode)
        with self.assertRaisesRegex(ValueError, "rank"):
            self.covariance(rank_policy={"mag": 16})
        with self.assertRaisesRegex(ValueError, "rank"):
            self.covariance(config={"covariance": {"rank": "full"}})
        _, _, rank = self.covariance(source=self.clean, rank_policy={"mag": 10})
        self.assertEqual(rank, {"mag": 10})
        other = self.folder / "other-raw.fif"
        recording().save(other, verbose=False)
        with self.assertRaisesRegex(ValueError, "OPM"):
            self.covariance(noise=other)

    def room(self):
        room = recording()
        room._data[:40] = np.random.default_rng(132).normal(
            scale=1e-12, size=(40, room.n_times))
        room.info["bads"] = ["OPM001"]
        room.set_annotations(mne.Annotations([4.], [2.], ["BAD_noise"]))
        room.info["dev_head_t"]["trans"][0, 3] = .014
        return room.reorder_channels(room.ch_names[::-1])

    def test_room_needs_its_own_opm_evidence_and_matches_point_model(self):
        from tools.opm.noise import prepare_empty_room
        epochs = self.prepare("hfc")
        basis = forward_solution.load_source_model(epochs.info, self.path)
        path = self.folder / "task-room_meg.fif"
        room = self.room()
        for idx in mne.pick_types(room.info, meg="mag", exclude=[]):
            room.info["chs"][idx]["coil_type"] = 3024
        room.save(path, verbose=False)
        with self.assertRaisesRegex(ValueError, "3024"):
            prepare_empty_room(path, basis, epochs, {})
        path.with_suffix(".json").write_text('{"Manufacturer": "Quanmag Healthcare"}')
        with self.assertWarnsRegex(RuntimeWarning, "3024.*2000"):
            aligned, stats = prepare_empty_room(path, basis, epochs, {})
        self.assertTrue(stats["coil_model"]["corrected"])
        self.assertEqual({ch["coil_type"] for ch in aligned.info["chs"]}, {2000})

    def test_empty_room_dominant_noise_mode_is_not_a_rank_cutoff(self):
        # After post-QC row selection the output basis has full row rank.
        # One large interference direction does not erase the other sensors.
        epochs = self.prepare("hfc")
        epochs.drop_channels(epochs.ch_names[-5:])
        epochs.save(self.epochs, overwrite=True, verbose=False)
        room = self.room()
        room._data[room.ch_names.index("OPM005")] *= 30.
        path = self.folder / "loud-room-raw.fif"
        room.save(path, verbose=False)
        _, _, rank = self.covariance(
            mode="raw", noise=path, config={"compute_raw_covariance": {"method": "empirical"}})
        stats = json.loads((self.folder / "resolved-rank.json").read_text())["opm"]
        self.assertEqual(stats["noise_rank"], len(epochs.ch_names))
        self.assertEqual(rank["mag"], min(stats["spatial_rank"], stats["data_rank"]))

    def test_empty_room_retains_true_rank_loss_before_regularization(self):
        self.prepare("hfc")
        room = self.room()
        picks = mne.pick_types(room.info, meg="mag", exclude=[])
        rng = np.random.default_rng(19)
        room._data[picks] = rng.normal(size=(len(picks), 5)) @ rng.normal(
            scale=1e-12, size=(5, room.n_times))
        path = self.folder / "low-rank-room-raw.fif"
        room.save(path, verbose=False)
        _, _, rank = self.covariance(
            mode="raw", noise=path, config={"compute_raw_covariance": {"method": "shrunk"}})
        stats = json.loads((self.folder / "resolved-rank.json").read_text())["opm"]
        self.assertEqual(stats["noise_rank"], 5)
        self.assertEqual(rank, {"mag": 5})

    def test_projected_ad_hoc_keeps_physical_inputs_and_shared_rank(self):
        for method in ("amm", "hfc"):
            with self.subTest(method=method):
                epochs = self.prepare(method)
                basis = forward_solution.load_source_model(epochs.info, self.path)
                std = 7.e-14
                path, _, rank = self.covariance(
                    mode="ad_hoc", config={"make_ad_hoc_cov": {"std": {"mag": std}}})
                actual = mne.read_cov(path, verbose=False)
                self.assertEqual(actual.ch_names, epochs.ch_names)
                self.assertFalse(actual["diag"])
                self.assertFalse(actual["projs"])
                self.assertEqual(path.name, "noise-cov.fif")
                expected = basis.operator @ (np.eye(len(basis.info.ch_names)) * std**2)
                expected = expected @ basis.operator.T
                np.testing.assert_allclose(actual.data, expected, atol=1e-33, rtol=1e-6)
                meta = json.loads((self.folder / "resolved-rank.json").read_text())["opm"]
                self.assertEqual(meta["noise_covariance_mode"], "ad_hoc")
                self.assertEqual(meta["noise_rank"], meta["spatial_rank"])
                self.assertLessEqual(rank["mag"], meta["noise_rank"])
                self.assertIn("noise_sha256", meta)
        for value in (0., -1., float("nan")):
            with self.assertRaisesRegex(ValueError, "std"):
                self.covariance(mode="ad_hoc", config={"make_ad_hoc_cov": {"std": {"mag": value}}})

    def test_raw_empty_room_fixed_operator_bad_annotations_and_channel_order(self):
        from tools.opm.stage import _filter
        room_file = self.folder / "room-raw.fif"
        self.room().save(room_file, verbose=False)
        for method in ("amm", "hfc"):
            with self.subTest(method=method):
                epochs = self.prepare(method)
                basis = forward_solution.load_source_model(epochs.info, self.path)
                room = mne.io.read_raw_fif(room_file, preload=True, verbose=False)
                room.pick(basis.info.ch_names)
                picks = np.arange(len(room.ch_names))
                _filter(room, picks, .1, None)
                _filter(room, picks, None, 100.)
                expected = basis.operator @ room.get_data()
                room.pick(basis.channels)
                room._data[:] = expected
                opts = dict(tmin=1., tmax=24., method="empirical", tstep=.5)
                noise, _, rank = self.covariance(
                    mode="raw", noise=room_file, config={"compute_raw_covariance": opts})
                ref = mne.compute_raw_covariance(room, rank=rank, verbose=False, **opts)
                actual = mne.read_cov(noise, verbose=False)
                self.assertEqual(actual.ch_names, epochs.ch_names)
                self.assertEqual(actual["nfree"], ref["nfree"])
                self.assertFalse(actual["projs"])
                np.testing.assert_allclose(actual.data, ref.data, atol=1.e-31, rtol=1.e-6)
                meta = json.loads((self.folder / "resolved-rank.json").read_text())["opm"]
                self.assertEqual(meta["noise_covariance_mode"], "raw")
                self.assertLessEqual(rank["mag"], min(meta["noise_rank"], meta["data_rank"]))

    def test_raw_empty_room_rejects_bad_missing_moved_or_projected_input(self):
        self.prepare("hfc")
        room_path = self.folder / "room-raw.fif"
        # Even a channel excluded at post-QC is required on the input side.
        for problem in ("missing", "bad", "moved", "projected"):
            with self.subTest(problem=problem):
                room = self.room()
                if problem == "missing":
                    room.drop_channels(["OPM008"])
                if problem == "bad":
                    room.info["bads"].append("OPM008")
                if problem == "moved":
                    room.info["chs"][room.ch_names.index("OPM008")]["loc"][0] += .01
                if problem == "projected":
                    room = mne.io.read_raw_fif(self.clean, verbose=False)
                room.save(room_path, overwrite=True, verbose=False)
                with self.assertRaisesRegex(ValueError, "OPM"):
                    self.covariance(mode="raw", noise=room_path)
                self.assertFalse((self.folder / "resolved-rank.json").exists())

    def test_room_replays_ica_and_uses_its_own_amm_temporal_correlations(self):
        from tools.opm.noise import prepare_empty_room
        from tools.opm.stage import _filter
        from tools.opm.amm import apply_amm
        from run_ica import fit_checked_ica, prepare_ica_input
        epochs = self.prepare("amm", corr_lim=.13)
        basis = forward_solution.load_source_model(epochs.info, self.path)
        room_file = self.folder / "empty-raw.fif"
        self.room().save(room_file, verbose=False)
        channels = self.folder / "bads.txt"
        channels.write_text("OPM001\nOPM008\n")
        segments = self.folder / "test-annot.fif"
        mne.Annotations([], [], []).save(segments)
        raw, _ = prepare_ica_input(self.path, 3, "meg", channels, segments)
        ica, _ = fit_checked_ica(raw.load_data(), 3, "meg", 7, self.folder / "fit.json")
        ica_file, exclude_file = self.folder / "test-ica.fif", self.folder / "exclude.txt"
        ica.save(ica_file)
        exclude_file.write_text("1\n")
        config = {"opm_empty_room": {"ica_file": ica_file, "exclude_file": exclude_file}}
        result, stats = prepare_empty_room(room_file, basis, epochs, config)
        self.assertEqual(stats["ica_exclude"], [1])
        self.assertGreater(stats["amm_removed"], 0)
        # An independent AMM fit on identical geometry, but the room's own
        # samples. Geometry is read at FIF precision on both sides here.
        expected = mne.io.read_raw_fif(room_file, preload=True, verbose=False)
        expected.pick(basis.info.ch_names)
        picks = np.arange(len(expected.ch_names))
        _filter(expected, picks, .1, None)
        _filter(expected, picks, None, 100.)
        expected, reference = apply_amm(expected, picks, li=3, le=2, corr_lim=.13)
        self.assertEqual(stats["amm_removed"], sum(w["removed"] for w in reference["windows"]))
        before = expected.get_data(picks=basis.channels)
        mne.preprocessing.read_ica(ica_file).apply(expected, exclude=[1])
        self.assertGreater(np.linalg.norm(result.get_data() - before), 1.e-12)
        np.testing.assert_allclose(result.get_data(), expected.get_data(picks=basis.channels),
                                   rtol=2.e-5, atol=1.e-17)

    def test_opm_noise_tags_and_contract_do_not_cross_modes(self):
        from tools.opm.source import verify_source_inputs
        epochs = self.prepare("hfc")
        basis = forward_solution.load_source_model(epochs.info, self.path)
        self.forward.write_bytes(b"forward")
        basis.record_forward(self.forward)
        noise, data, rank = self.covariance(mode="ad_hoc")
        for mode in ("epochs", "raw"):
            with self.assertRaisesRegex(ValueError, "mismatch"):
                verify_source_inputs(epochs, self.path, mode, self.forward,
                                     self.folder / "resolved-rank.json", rank, noise, data)
        noise, data, rank = self.covariance()
        rank_file = self.folder / "resolved-rank.json"
        old = json.loads(rank_file.read_text())
        del old["opm"]["noise_covariance_mode"]
        rank_file.write_text(json.dumps(old))
        self.assertTrue(verify_source_inputs(epochs, self.path, "epochs", self.forward,
                                             rank_file, rank, noise, data))
        with self.assertRaisesRegex(ValueError, "mismatch"):
            verify_source_inputs(epochs, self.path, "raw", self.forward,
                                 rank_file, rank, noise, data)

    def test_room_rejects_incompatible_sampling_bandwidth_and_temporal_recipe(self):
        self.prepare("amm")
        room = self.room()
        room_file = self.folder / "invalid-raw.fif"
        for key, value, message in (("sfreq", 200., "sampling rate"),
                                    ("highpass", 3., "bandwidth"),
                                    ("lowpass", 80., "bandwidth")):
            item = room.copy()
            with item.info._unlock():
                item.info[key] = value
            item.save(room_file, overwrite=True, verbose=False)
            with self.assertRaisesRegex(ValueError, message):
                self.covariance(mode="raw", noise=room_file)
        room.save(room_file, overwrite=True, verbose=False)
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            self.covariance(mode="raw", noise=room_file,
                            config={"opm_empty_room": {"steps": [{"maxwell_filter": {}}]}})
        with self.assertRaisesRegex(ValueError, "sampling rate"):
            self.covariance(mode="raw", noise=room_file,
                            config={"analysis_preproc": [{"resample": {"sfreq": 125.}}]})

    def test_default_minimum_norm_uses_only_noise_and_keeps_rank_bound(self):
        self.prepare("amm")
        for source in (None, self.clean):
            with self.subTest(source=source):
                noise, data, rank = self.covariance(source=source, source_methods=["dSPM"])
                self.assertEqual(rank, {"mag": 15})
                self.assertTrue(noise.is_file())
                self.assertIsNone(data)
                self.assertFalse((self.folder / "lcmv-data-cov.fif").exists())
                meta = json.loads((self.folder / "covariance-metadata.json").read_text())
                self.assertEqual(meta["opm"]["noise_rank"], 15)

    def test_source_contract_and_real_solvers(self):
        import source_localization as source
        epochs = self.prepare("amm")
        methods = ["dSPM", "MNE", "sLORETA", "eLORETA", "LCMV"]
        for mode in ("raw", "epochs"):
            with self.subTest(mode=mode):
                target = self.clean if mode == "raw" else self.epochs
                inst = mne.io.read_raw_fif(target, verbose=False) if mode == "raw" else epochs
                opm = forward_solution.load_source_model(inst.info, self.path)
                center = (.011, -.013, .022)
                src = mne.setup_volume_source_space(
                    pos=35., sphere=(*center, .055), exclude=5., verbose=False)
                bem = mne.make_sphere_model(r0=center, head_radius=None, verbose=False)
                forward_solution.compute_forward_solution(
                    inst.info, None, src, bem, self.forward, opm=opm)
                noise, data, _ = self.covariance(source=target if mode == "raw" else None)
                run = source.process_raw if mode == "raw" else source.process_subject
                # In a sphere the radial component is silent (MNE's LCMV reduce_rank).
                config = dict(spacing="vol", source_methods=methods, epoch_label="test",
                              LCMV={"make_lcmv": {"reduce_rank": True}})
                kwargs = dict(noise_covariance_file=noise, forward_file=self.forward,
                              data_covariance_file=data, resolved_rank_file=self.folder / "resolved-rank.json")
                args = (target, None, None, None, self.folder, config, False)
                with self.assertRaisesRegex(ValueError, "OPM"):
                    run(*args, **kwargs)
                kwargs["opm_preproc_file"] = self.path
                run(*args, **kwargs)
                for method in methods:
                    label = "raw" if mode == "raw" else "evoked"
                    file = self.folder / f"test_{label}_{method}-vol-vl.stc"
                    estimate = mne.read_source_estimate(file)
                    self.assertTrue(np.isfinite(estimate.data).all())
                    self.assertGreater(np.linalg.norm(estimate.data), 0.)
                config["LCMV"]["make_lcmv"]["rank"] = "full"
                with self.assertRaisesRegex(ValueError, "rank"):
                    run(*args, **kwargs)
                del config["LCMV"]["make_lcmv"]["rank"]
                for field in ("noise_covariance_file", "data_covariance_file"):
                    with self.assertRaisesRegex(ValueError, "OPM"):
                        run(*args, **dict(kwargs, **{field: data if field.startswith("noise") else noise}))
                self.forward.with_suffix(".opm.json").unlink()
                with self.assertRaisesRegex(ValueError, "OPM"):
                    run(*args, **kwargs)

    def test_unmarked_recording_ignores_stale_sidecars_and_keeps_ssp(self):
        from tools.opm.analysis import detach_applied_opm
        from tools.opm.source import analysis_model
        self.prepare("hfc")
        raw = mne.io.read_raw_fif(self.clean, preload=True, verbose=False)
        raw.info["description"] = "non-OPM recording"
        self.assertIsNone(analysis_model(raw, None, "raw"))
        detach_applied_opm(raw)
        self.assertEqual(len(raw.info["projs"]), 3)
        self.assertIsNone(forward_solution.load_source_model(raw.info))
        with self.assertRaisesRegex(ValueError, "OPM"):
            forward_solution.load_source_model(raw.info, self.path)

    def test_reject_stale_epochs_and_unknown_spatial_projection(self):
        from tools.opm.source import analysis_model
        self.prepare("amm")
        raw = mne.io.read_raw_fif(self.clean, preload=True, verbose=False)
        old = mne.make_fixed_length_epochs(raw, duration=1., preload=True, verbose=False)
        old.pick("mag", exclude="bads")
        with self.assertRaisesRegex(ValueError, "regenerate"):
            analysis_model(old, self.path)
        raw.info["projs"][0]["desc"] = "HFC: unexpected projection on AMM data"
        with self.assertRaisesRegex(ValueError, "OPM"):
            from epochs import prepare_epoching_raw_and_events
            prepare_epoching_raw_and_events(raw, {"task_type": "resting"})
