"""Opt-in Nextflow coverage using real point-sensor FIFs and no model weights."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import mne
import numpy as np

import test_nextflow_profile_integration as nf
from opm_data import recording


@unittest.skipUnless(nf.NEXTFLOW, "Nextflow required")
class OPMResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src, self.out = self.root / "input", self.root / "output"
        self.config = self.root / "opm.config"
        self.runner = nf.NextflowProfileIntegrationTests()
        name = "sub-01_task-rest_run-01_meg.fif"
        self.meg = self.src / "sub-01" / "meg"
        self.meg.mkdir(parents=True)
        raw = recording(36, samples=10000, seed=12)
        raw.drop_channels(["EEG"])
        # Independent non-Gaussian sources for reliable 2-component FastICA.
        rng = np.random.default_rng(481)
        raw._data[:36] *= .15
        signal = rng.laplace(size=(2, raw.n_times))
        raw._data[:36] += 1e-12 * rng.normal(size=(36, 2)) @ signal
        raw._data[-1] = signal[0] * 1e-5
        raw.info["bads"] = ["OPM001"]
        raw.save(self.meg / name, verbose=False)
        self.code = self.root / "code"
        self.code.mkdir()
        for f in (nf.REPO_ROOT / "megflow").iterdir():
            if f.name == "tools":
                tools = self.code / f.name
                tools.mkdir()
                for child in f.iterdir():
                    if child.name == "opm":
                        shutil.copytree(child, tools / child.name)
                    else:
                        (tools / child.name).symlink_to(child)
            elif f.is_file():
                shutil.copy2(f, self.code / f.name)
            else:
                (self.code / f.name).symlink_to(f)

    def configure(self, options, steps="meg_epochs"):
        nf.write_config(self.config, self.out, nf.dataset_block("opms", self.src, steps=steps),
                        defaults_override="""[
            megqc:[enabled:false],
            preproc:[steps:[[opm_denoise:[%s]],
                            [filter:[l_freq:1, h_freq:80, method:"iir"]],
                            [resample:[sfreq:200]]]],
            artifacts:[find_bad_channels:[psd:[std_multiplier:8]]],
            ic_label:[mne_icalabel:false, rules_algorithm:false, ic_ecg:false, ic_eog:true,
                      find_bads_eog:[ch_name:"EOG", threshold:0.7, measure:"correlation"]],
            epochs:[preproc:[], task_type:"resting", resting:[fixed_length_duration:2.0],
                    epochs:[event_id:1, tmin:0.0, tmax:1.995, baseline:null,
                            picks:"meg", reject_by_annotation:true, preload:true]]
        ]""" % options)
        self.config.write_text(self.config.read_text().replace(
            str(nf.REPO_ROOT / "megflow"), str(self.code)))

    def pipeline(self, label, resume=True, stub=False):
        try:
            self.runner.run_pipeline(self.config, self.out, stub=stub, resume=resume)
        except AssertionError as err:
            self.fail(str(err).split("--- Nextflow driver.log")[0][-4300:])
        states = {row["name"].split()[0]: row["status"] for row in self.runner.trace_rows(self.out)}
        print(label, states, flush=True)
        return states

    def test_source_rejects_none(self):
        self.configure('method:"amm"', "meg_all")
        self.config.write_text(self.config.read_text().replace(
            'noise_covariance_mode: "epochs"', 'noise_covariance_mode: "none"'
        ).replace('source_methods: []', 'source_methods: ["LCMV"]'))
        _, log = self.runner.run_pipeline(self.config, self.out, expect_success=False)
        self.assertIn("opm_denoise", log)
        self.assertIn("noise_covariance_mode", log)

    def test_opm_room_cannot_be_missing_or_be_the_target_itself(self):
        for task, message in (("emptr", "OPM empty room not imported"),
                              ("rest", "OPM raw covariance requires a distinct empty room")):
            self.configure('method:"hfc"', "meg_all")
            self.config.write_text(self.config.read_text().replace(
                'noise_covariance_mode: "epochs"',
                f'noise_covariance_mode: "raw", raw_covariance_task_id: "{task}"'))
            _, log = self.runner.run_pipeline(self.config, self.out, expect_success=False)
            self.assertIn(message, log)

    def test_physical_reference_is_not_a_pseudomri_input(self):
        shutil.copyfile(next(self.meg.glob("*rest*")), self.meg / "sub-01_task-emptr_run-01_meg.fif")
        self.configure('method:"hfc"', "all")
        self.config.write_text(self.config.read_text().replace(
            'noise_covariance_mode: "epochs"', 'noise_covariance_mode: "raw"'
        ).replace('method: "freesurfer", is_bids: true', 'method: "pseudomri", is_bids: false'))
        self.pipeline("pseudo-room", resume=False, stub=True)
        scripts = [p.read_text() for p in self.out.rglob(".command.sh")]
        pseudo, = [script for script in scripts if "pseudomri-output.guard" in script]
        self.assertIn("task-rest", pseudo)
        self.assertNotIn("task-emptr", pseudo)

    def test_source_and_resume(self):
        self.configure('method:"hfc"', "meg_all")
        self.config.write_text(self.config.read_text().replace(
            'source_methods: []', 'source_methods: ["dSPM", "LCMV"]'))
        stages = ("compute_covariance", "forward_solution", "source_imaging")
        for label, expected in (("first", "COMPLETED"), ("repeat", "CACHED"),
                                ("model", "COMPLETED"), ("code", "COMPLETED")):
            if label == "model":
                next(self.out.rglob("*_opm_model.npz")).write_bytes(b"new stub model")
            if label == "code":
                script = self.code / "tools/opm/source.py"
                script.write_text(script.read_text() + "\n# test fingerprint\n")
            states = self.pipeline(label, resume=label != "first", stub=True)
            for stage in stages:
                self.assertEqual(states[stage], expected, stage)
            if label == "code":
                self.assertEqual(states["meg_basic_preproc"], "CACHED")
                self.assertEqual(states["epochs"], "CACHED")
        manifest = next(self.out.rglob("*-fwd.opm.json"))
        manifest.unlink()
        recovered = self.pipeline("missing_manifest", stub=True)
        self.assertTrue(manifest.is_file())
        self.assertEqual(recovered["forward_solution"], "COMPLETED")
        self.assertEqual(recovered["compute_covariance"], "CACHED")
        self.assertEqual(recovered["source_imaging"], "COMPLETED")
        self.assertEqual(recovered["run_ica"], "CACHED")

    def test_published_example_on_synthetic_bids(self):
        # Only substitute the two user paths and resolve the relative include.
        base = nf.REPO_ROOT / "nextflow"
        example = (base / "nextflow_opm_denoise_example.config").read_text()
        self.config.write_text(example.replace("/path/to/bids", str(self.src))
                               .replace("/path/to/derivatives/megflow-hfc", str(self.out))
                               .replace('"nextflow.config"', f'"{base / "nextflow.config"}"'))
        cmd = [nf.NEXTFLOW, "-log", str(self.root / "driver.log"), "-C", str(self.config),
               "run", str(base / "megflow.nf"), "-profile", "local,strict"]
        (self.root / "megflow").symlink_to(nf.REPO_ROOT / "megflow")
        result = subprocess.run(cmd, text=True, capture_output=True, cwd=self.root,
                                timeout=240)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-2400:])
        qc = json.loads(next(self.out.rglob("*_opm_qc.json")).read_text())
        self.assertEqual((qc["method"], qc["parameters"]["order"]), ("hfc", 2))
        self.assertTrue(list(self.out.rglob("*_bad_channels.txt")))

    def conductor(self):
        """Small non-spherical conductor, real MNE solvers, no participant MRI."""
        from mne.io.constants import FIFF
        center = np.array([.011, -.013, .022])
        folder = self.out / "smri" / "opms" / "sub-01" / "bem"
        folder.mkdir(parents=True)
        trans = self.root / "subject-trans.fif"
        mne.write_trans(trans, mne.transforms.Transform("head", "mri"))
        surface = mne.surface._get_ico_surface(2)
        surface["rr"] = surface["rr"] * [.078, .069, .070] + center
        surface["coord_frame"] = FIFF.FIFFV_COORD_MRI
        for key in ("tri_area", "tri_cent", "tri_nn", "neighbor_tri"):
            surface.pop(key, None)
        conductor = mne.bem._surfaces_to_bem(
            [surface], [FIFF.FIFFV_BEM_SURF_ID_BRAIN], [.3], rescale=False)
        mne.write_bem_solution(folder / "sub-01_ico4_watershed_bem-sol.fif",
                               mne.make_bem_solution(conductor))
        src = mne.setup_volume_source_space(pos=31., sphere=(*center, .052), exclude=4.)
        mne.write_source_spaces(folder / "sub-01_ico4_bem_white_surface-src.fif", src)
        return trans

    def test_real_opm_source_and_resume(self):
        trans = self.conductor()
        for method, kind, label in (("amm", "epochs", "evoked"), ("hfc", "raw", "raw")):
            options = 'method:"amm", li:3, le:2' if method == "amm" else 'method:"hfc"'
            self.configure(options, "meg_all")
            self.config.write_text(self.config.read_text().replace(
                'coreg: [visualize: false]', f'coreg: [visualize:false, supplied_trans_file:"{trans}"]'
            ).replace('covariance: [noise_covariance_mode: "epochs", visualize: false]',
                '''covariance: [noise_covariance_mode:"epochs", visualize:false,task_type:"resting",
                   resting:[fixed_length_duration:2.0],
                   epochs:[tmin:0, tmax:1.995, baseline:null, preload:true, picks:"mag"],
                   covariance:[tmin:0, tmax:0.4, method:"empirical"]]'''
            ).replace('source: [type: "epochs", visualize: false, source_methods: []',
                f'source: [type:"{kind}", visualize:false,source_methods:["dSPM","LCMV"],'
                'LCMV:[data_covariance:[method:"empirical"]]'))
            states = self.pipeline(method + "-" + kind, False)
            self.assertEqual(states["source_imaging"], "COMPLETED")
            for solver in ("dSPM", "LCMV"):
                stc = next(self.out.rglob(f"event_{label}_{solver}-ico4-vl.stc"))
                estimate = mne.read_source_estimate(stc)
                self.assertTrue(np.isfinite(estimate.data).all())
                self.assertGreater(np.linalg.norm(estimate.data), 0.)
            meta = json.loads(next(self.out.rglob("resolved-rank.json")).read_text())
            self.assertEqual(meta["opm"]["method"], method)
            self.assertLessEqual(meta["rank"]["mag"], meta["opm"]["spatial_rank"])
            self.assertEqual(self.pipeline(method + "-resume")["source_imaging"], "CACHED")

    def test_independent_room_and_ad_hoc_source(self):
        trans = self.conductor()
        room = mne.io.read_raw_fif(next(self.meg.glob("*rest*")), preload=True, verbose=False)
        room._data[:36] = np.random.default_rng(733).normal(
            scale=1.e-12, size=(36, room.n_times))
        path = self.meg / "sub-01_task-emptr_run-01_meg.fif"
        for mode, method in (("ad_hoc", "hfc"), ("raw", "amm")):
            if mode == "raw":
                room.reorder_channels(room.ch_names[::-1]).save(path, verbose=False)
            self.configure('method:"amm", li:3, le:2' if method == "amm" else 'method:"hfc"', "meg_all")
            self.config.write_text(self.config.read_text().replace(
                'coreg: [visualize: false]', f'coreg: [visualize:false, supplied_trans_file:"{trans}"]'
            ).replace('noise_covariance_mode: "epochs"', f'noise_covariance_mode: "{mode}"'
            ).replace('source_methods: []', 'source_methods:["dSPM","LCMV"],'
                      'LCMV:[data_covariance:[method:"empirical"]]'))
            self.assertEqual(self.pipeline(mode, False)["source_imaging"], "COMPLETED")
            meta_path, = self.out.rglob("resolved-rank.json")
            meta = json.loads(meta_path.read_text())["opm"]
            self.assertEqual(meta["noise_covariance_mode"], mode)
            for solver in ("dSPM", "LCMV"):
                stc = next(self.out.rglob(f"event_evoked_{solver}-ico4-vl.stc"))
                estimate = mne.read_source_estimate(stc)
                self.assertTrue(np.isfinite(estimate.data).all())
                self.assertGreater(np.linalg.norm(estimate.data), 0.)
            if mode == "raw":
                self.assertIn("task-emptr", meta["empty_room"]["recording"])
                self.assertEqual(meta["empty_room"]["sfreq"], 200.)
                self.assertIn("ica_exclude", meta["empty_room"])
                self.assertEqual(len(list(self.out.rglob("*_opm_model.npz"))), 1)
            self.assertEqual(self.pipeline(mode + "-resume")["source_imaging"], "CACHED")
        path.with_suffix(".json").write_text('{"Manufacturer": "QuSpin"}')
        states = self.pipeline("new-room-sidecar")
        self.assertEqual(states["compute_covariance"], "COMPLETED")
        self.assertEqual(states["run_ica"], "CACHED")
        self.assertEqual(states["forward_solution"], "CACHED")
        room._data[:36] *= 2.
        room.save(path, overwrite=True, verbose=False)
        states = self.pipeline("new-room")
        self.assertEqual(states["compute_covariance"], "COMPLETED")
        self.assertEqual(states["source_imaging"], "COMPLETED")
        self.assertEqual(states["run_ica"], "CACHED")
        self.assertEqual(states["forward_solution"], "CACHED")
        updated = json.loads(meta_path.read_text())["opm"]
        self.assertNotEqual(updated["noise_sha256"], meta["noise_sha256"])
        self.assertEqual(updated["model_sha256"], meta["model_sha256"])

    def test_full_pipeline_and_resume(self):
        for method, options in (("hfc", 'method:"hfc", order:2'),
                                ("amm", 'method:"amm", li:3, le:2')):
            self.configure(options)
            states = self.pipeline(method, resume=method != "hfc")
            for process in ("meg_basic_preproc", "detect_artifacts", "run_ica",
                            "run_ic_label", "apply_ica", "epochs"):
                self.assertEqual(states[process], "COMPLETED")
            qc = json.loads(next(self.out.rglob("*_opm_qc.json")).read_text())
            self.assertEqual(qc["method"], method)
            self.assertEqual(qc["output_sfreq"], 200.)
            if method == "amm":
                self.assertEqual(qc["parameters"]["corr_lim"], .98)
                self.assertTrue(any(w["status"] == "cca" for w in qc["windows"]))
            validation = json.loads(next(self.out.rglob("ica_input_validation.json")).read_text())
            self.assertEqual(validation["opm_id"], qc["id"])
            self.assertLessEqual(validation["opm_rank"], qc["rank"])
            epochs = mne.read_epochs(next(self.out.rglob("*-epo.fif")), preload=False, verbose=False)
            self.assertGreater(len(epochs.events), 1)
            self.assertTrue("OPM001" not in epochs.ch_names or "OPM001" in epochs.info["bads"])
            self.assertEqual(self.pipeline("unchanged")["epochs"], "CACHED")

        bads = next(self.out.rglob("*_bad_channels.txt"))
        bads.write_text(bads.read_text() + "OPM011\n")
        edited = self.pipeline("post_qc")
        self.assertEqual(edited["meg_basic_preproc"], "CACHED")
        self.assertEqual(edited["run_ica"], "COMPLETED")
        model = next(self.out.rglob("*_opm_model.npz"))
        model.unlink()
        self.assertEqual(self.pipeline("missing_model")["meg_basic_preproc"], "COMPLETED")
        self.assertTrue(model.is_file())
        self.assertIn("OPM011", bads.read_text())

    def test_code_and_config_fingerprints(self):
        self.configure('method:"hfc"', "meg_artifacts")
        self.pipeline("first", False, True)
        for file, expected in (("amm.py", "CACHED"), ("hfc.py", "COMPLETED"),
                               ("sensors.py", "COMPLETED"),
                               ("bad_channels.py", "COMPLETED")):
            script = self.code / "tools/opm" / file
            script.write_text(script.read_text() + "\n# test fingerprint\n")
            self.assertEqual(self.pipeline(file, stub=True)["meg_basic_preproc"], expected)
        self.configure('method:"hfc", bad_channels:[known:["OPM001"]]', "meg_artifacts")
        self.assertEqual(self.pipeline("known", stub=True)["meg_basic_preproc"], "COMPLETED")
        self.configure('method:"hfc", order:2', "meg_artifacts")
        self.assertEqual(self.pipeline("order", stub=True)["meg_basic_preproc"], "COMPLETED")

    def test_opm_sidecar_is_an_input_only_where_it_is_used(self):
        self.configure('method:"amm", li:"auto"', "meg_artifacts")
        meta = next(self.meg.glob("*rest*.fif")).with_suffix(".json")
        self.pipeline("no metadata", False, True)
        meta.write_text('{"Manufacturer":"Quanmag"}')
        self.assertEqual(self.pipeline("add metadata", stub=True)["meg_basic_preproc"], "COMPLETED")
        self.assertEqual(self.pipeline("same metadata", stub=True)["meg_basic_preproc"], "CACHED")
        meta.write_text('{"Manufacturer":"Neuromag"}')
        self.assertEqual(self.pipeline("edit metadata", stub=True)["meg_basic_preproc"], "COMPLETED")
        meta.unlink()
        self.assertEqual(self.pipeline("remove metadata", stub=True)["meg_basic_preproc"], "COMPLETED")
        self.config.write_text(self.config.read_text().replace(
            '[opm_denoise:[method:"amm", li:"auto"]],', ''))
        self.assertEqual(self.pipeline("ordinary", stub=True)["meg_basic_preproc"], "COMPLETED")
        meta.write_text('{"Manufacturer":"Quanmag"}')
        self.assertEqual(self.pipeline("ordinary metadata", stub=True)["meg_basic_preproc"], "CACHED")

    def test_reverting_method_does_not_reuse_overwritten_output(self):
        for name in ("off", "hfc", "amm", "hfc", "off"):
            self.configure(f'method:"{name}"', "meg_artifacts")
            if name == "off":
                self.config.write_text(self.config.read_text().replace(
                    '[opm_denoise:[method:"off"]],', ''))
            state = self.pipeline(name, resume=self.out.is_dir(), stub=True)
            self.assertEqual(state["meg_basic_preproc"], "COMPLETED")
        self.assertEqual(self.pipeline("repeat", stub=True)["meg_basic_preproc"], "CACHED")
