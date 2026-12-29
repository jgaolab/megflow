"""Real Nextflow + Python integration; no subject data, network or model weights."""
import json
import tempfile
import unittest
from pathlib import Path

import mne
import numpy as np
import test_nextflow_profile_integration as nf


@unittest.skipUnless(nf.NEXTFLOW, "Nextflow required")
class CoreResumeTests(unittest.TestCase):
    def test_decisions_and_refits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "output"
            src = root / "input"
            recording = "sub-01_task-main_run-01_meg"
            meg = src / "sub-01" / "meg"
            meg.mkdir(parents=True)
            rng = np.random.default_rng(154)
            names = [f"MEG {i:03d}" for i in range(24)] + ["VEOG", "ECG"]
            info = mne.create_info(names, 250, ["mag"] * 24 + ["eog", "ecg"])
            for ch in info["chs"]:
                xyz = rng.normal(size=3)
                ch["loc"][:3] = .09 * xyz / np.linalg.norm(xyz)
            data = rng.laplace(size=(26, 6000)) * 1e-12
            data[1] *= 11
            data[0] *= 10
            data[-2:] *= 1e6
            raw = mne.io.RawArray(data, info, first_samp=250, verbose=False)
            raw.save(meg / (recording + ".fif"), verbose=False)
            code = root / "code"
            code.mkdir()
            detector = code / "meg_detect_artifacts.py"
            for path in (nf.REPO_ROOT / "megflow").iterdir():
                if path.name == detector.name:
                    detector.write_bytes(path.read_bytes())
                else:
                    (code / path.name).symlink_to(path)
            config = root / "run.config"
            nf.write_config(config, out, nf.dataset_block("fixture", src, steps="meg_ica"),
                            defaults_override="""[
                megqc: [enabled: false],
                preproc: [steps: [[filter: [l_freq: 1, h_freq: 80, method: "iir"]]]],
                artifacts: [find_bad_channels: [psd: [std_multiplier: 5]]],
                ic_label: [mne_icalabel:false, rules_algorithm:false, ic_ecg:true, ic_eog:true,
                           find_bads_ecg:[ch_name:"ECG", method:"correlation", threshold:0.8, measure:"correlation"],
                           find_bads_eog:[ch_name:"VEOG", threshold:0.8, measure:"correlation"]]
            ]""")
            config.write_text(config.read_text().replace(str(nf.REPO_ROOT / "megflow"), str(code)))
            runner = nf.NextflowProfileIntegrationTests()
            def run(change):
                try:
                    runner.run_pipeline(config, out, stub=False, resume=change != "initial")
                except AssertionError as exc:
                    self.fail(str(exc).split("--- Nextflow driver.log")[0][-4800:])
                states = {r["name"].split()[0]: r["status"] for r in runner.trace_rows(out)}
                print(change, states, flush=True)
                return states

            run("initial")
            proc = next(out.rglob(recording + "_preproc-raw.fif")).parent.parent
            report = proc / "ica_report" / recording
            model = next(report.glob("*_ica.fif"))
            marked = report / "marked_components.txt"
            channels = next(proc.rglob("*_bad_channels.txt"))
            segments = next(proc.rglob("*_bad_segments.txt"))
            self.assertEqual(channels.read_text(), "")
            self.assertEqual(run("unchanged")["run_ica"], "CACHED")
            original = detector.read_text()
            # Inject a new detector decision in the temporary code tree only.
            anchor = "    source_map = source_map if source_map is not None else {}"
            self.assertIn(anchor, original)
            detector.write_text(original.replace(anchor, anchor + '\n    bad_channels.append("MEG 002")'))
            state = run("new_detector")
            self.assertEqual(state["detect_artifacts"], "COMPLETED")
            with self.subTest(change="new_detector"):
                self.assertEqual(channels.read_text(), "MEG 002\n")
            mne.Annotations([3.0], [2.0], ["BAD_manual"]).save(segments, overwrite=True)
            state = run("bad_segments")
            self.assertEqual(state["detect_artifacts"], "CACHED")
            fitted = mne.preprocessing.read_ica(model, verbose=False)
            print("after segment edit:", fitted.n_samples_, flush=True)
            with self.subTest(change="segments"):
                self.assertEqual(fitted.n_samples_, 5500)
            channels.write_text("MEG 001\n")
            state = run("bad_channels")
            self.assertEqual(state["detect_artifacts"], "CACHED")
            for step in ("run_ica", "run_ic_label", "apply_ica"):
                self.assertEqual(state[step], "COMPLETED")
            fitted = mne.preprocessing.read_ica(model, verbose=False)
            with self.subTest(change="channels"):
                self.assertNotIn("MEG 001", fitted.ch_names)
            marked.write_text("1\n")
            state = run("manual_ic")
            self.assertEqual(state["run_ica"], "CACHED")
            self.assertEqual(state["apply_ica"], "COMPLETED")
            # Exercise the code fingerprint, without touching the original source.
            detector.write_text(original + "\n# changed detector version\n")
            state = run("detector_code")
            self.assertEqual(state["detect_artifacts"], "COMPLETED")
            self.assertEqual(marked.read_text(), "1\n")
            self.assertEqual(channels.read_text(), "MEG 001\n")
            np.testing.assert_allclose(mne.read_annotations(segments).onset, [3])
            qc = json.loads((channels.parent / "artifact_qc.json").read_text())
            self.assertEqual(set(qc["preserved_manual"]), {"bad_channels", "bad_segments"})
            labels = json.loads((report / "ecg_eog_scores.json").read_text())
            self.assertEqual(labels["marked_components"]["mode"], "preserved_manual")
            self.assertEqual(labels["input"]["bad_channels"], ["MEG 001"])
            self.assertEqual(labels["input"]["bad_samples"], 500)
