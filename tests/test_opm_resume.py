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

    def test_source_guard(self):
        self.configure('method:"amm"', "meg_all")
        _, log = self.runner.run_pipeline(self.config, self.out, expect_success=False)
        self.assertIn("opm_denoise", log)
        self.assertIn("meg_epochs", log)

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
                               ("bad_channels.py", "COMPLETED")):
            script = self.code / "tools/opm" / file
            script.write_text(script.read_text() + "\n# test fingerprint\n")
            self.assertEqual(self.pipeline(file, stub=True)["meg_basic_preproc"], expected)
        self.configure('method:"hfc", bad_channels:[known:["OPM001"]]', "meg_artifacts")
        self.assertEqual(self.pipeline("known", stub=True)["meg_basic_preproc"], "COMPLETED")
        self.configure('method:"hfc", order:2', "meg_artifacts")
        self.assertEqual(self.pipeline("order", stub=True)["meg_basic_preproc"], "COMPLETED")

    def test_reverting_method_does_not_reuse_overwritten_output(self):
        for name in ("off", "hfc", "amm", "hfc", "off"):
            self.configure(f'method:"{name}"', "meg_artifacts")
            if name == "off":
                self.config.write_text(self.config.read_text().replace(
                    '[opm_denoise:[method:"off"]],', ''))
            state = self.pipeline(name, resume=self.out.is_dir(), stub=True)
            self.assertEqual(state["meg_basic_preproc"], "COMPLETED")
        self.assertEqual(self.pipeline("repeat", stub=True)["meg_basic_preproc"], "CACHED")
