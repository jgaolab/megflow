import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import mne
import numpy as np

from opm_data import recording, run_osl


class OPMPipelineTests(unittest.TestCase):
    def test_point_approximation_round_trip_does_not_touch_input(self):
        from tools.opm.model import load_opm_model
        from tools.opm.source import load_source_model
        raw = recording()
        for ch in raw.info["chs"][:40]:
            ch["coil_type"] = 3024
        raw.save(self.source, verbose=False)
        before = self.source.read_bytes()
        self.source.with_suffix(".json").write_text('{"Manufacturer": "QuSpin"}')
        result = run_osl(self.source, self.folder, {
            "preproc": [{"opm_denoise": {"method": "hfc"}}], "digitization": {"enabled": False}})
        self.assertEqual(result.returncode, 0, result.stderr[-900:])
        self.assertEqual(self.source.read_bytes(), before)
        output = mne.io.read_raw_fif(self.path, verbose=False)
        basis = load_source_model(output.info, self.path)
        self.assertEqual({ch["coil_type"] for ch in basis.info["chs"]}, {2000})
        qc = basis.fitted["qc"]
        self.assertEqual(qc["good_channel_count"], len(basis.info.ch_names))
        self.assertEqual(qc["coil_model"]["original"], [3024])
        self.assertEqual(qc["coil_model"]["effective"], [2000])
        self.assertTrue(qc["coil_model"]["corrected"])
        output.info["chs"][basis.fitted["good_indices"][0]]["coil_type"] = 3024
        with self.assertRaisesRegex(ValueError, "coil"):
            load_opm_model(self.path, output)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "sub-01_task-rest_meg.fif"
        self.result = self.folder / self.source.stem
        self.path = self.result / f"{self.source.stem}_preproc-raw.fif"
        self.qc = self.result / f"{self.source.stem}_opm_qc.json"
        self.model = self.result / f"{self.source.stem}_opm_model.npz"

    def preprocess(self, method="amm", low_rank=False):
        raw = recording()
        if low_rank:
            raw._data[:40] = np.random.default_rng(11).normal(size=(40, 5)) @ raw._data[:5]
        raw.info["bads"] = ["OPM000"]
        raw._data[1] = 0
        raw.set_annotations(mne.Annotations([1.0], [0.5], ["BAD_manual"]))
        raw.save(self.source, verbose=False)
        options = dict(method=method, bad_channels={"known": ["OPM002"]})
        if method == "amm":
            options.update(li=3, le=2)
            if low_rank:
                # Only project: CCA would remove all five shared time courses.
                options["corr_lim"] = 1.
        recipe = [{"opm_denoise": options}, {"filter": {"l_freq": 1., "h_freq": 80., "method": "iir"}}]
        result = run_osl(self.source, self.folder,
                         {"preproc": recipe, "digitization": {"enabled": False}})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.path.is_file())
        return mne.io.read_raw_fif(self.path, preload=True, verbose=False)

    def test_hfc_fif_and_stale_model(self):
        raw = self.preprocess(method="hfc")
        from tools.opm.model import load_opm_model
        self.assertEqual(raw.first_samp, 42)
        self.assertEqual(raw.annotations.description.tolist(), ["BAD_manual"])
        self.assertEqual(len(raw.info["projs"]), 3)
        self.assertTrue(all(p["active"] for p in raw.info["projs"]))
        np.testing.assert_array_equal(raw.get_data(), raw.copy().apply_proj().get_data())
        self.assertEqual(load_opm_model(self.path)["rank"], 34)
        with np.load(self.model, allow_pickle=False) as saved:
            self.assertEqual(str(saved["method"]), "hfc")
            self.assertEqual(json.loads(str(saved["parameters"]))["order"], 1)
            self.assertEqual(len(str(saved["geometry_sha256"])), 64)
        self.assertIsNone(load_opm_model(self.source))
        self.model.write_bytes(b"stale")
        with self.assertRaisesRegex(ValueError, "OPM model"):
            load_opm_model(self.path)
        from run_ica import prepare_ica_input, ICAInputValidationError
        channels, segments = self.folder / "bads.txt", self.folder / "raw-annot.fif"
        channels.write_text("\n".join(raw.info["bads"]) + "\n")
        raw.annotations.save(segments)
        with self.assertRaisesRegex(ICAInputValidationError, "ICA_OPM_MODEL"):
            prepare_ica_input(self.path, 5, "meg", channels, segments)

    def test_input_ending_raw_keeps_full_stem(self):
        from tools.opm.model import load_opm_model
        source = self.folder / "trial_raw.fif"
        recording().save(source, verbose=False)
        result = run_osl(source, self.folder, {
            "preproc": [{"opm_denoise": {"method": "hfc"}}],
            "digitization": {"enabled": False}})
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-950:])
        output = self.folder / "trial_raw" / "trial_raw_preproc-raw.fif"
        model = load_opm_model(output)
        self.assertEqual(model["rank"], len(model["good_ch_names"]) - 3)

    def test_rank_and_bad_channels(self):
        from meg_detect_artifacts import main
        from run_ica import prepare_ica_input, ICAInputValidationError
        raw = self.preprocess()
        self.assertEqual(raw.info["bads"], ["OPM000", "OPM001", "OPM002"])
        qc = json.loads(self.qc.read_text())
        self.assertEqual(qc["rank"], 15)
        self.assertEqual(qc["axis"], 0)
        with np.load(self.model, allow_pickle=False) as saved:
            self.assertEqual(saved["Pin"].shape, (37, 37))
            self.assertEqual(saved["good_ch_names"].tolist(), raw.ch_names[3:40])
        args = SimpleNamespace(input=str(self.path), output=str(self.result),
                               config="{}", annot=False, refresh_existing=True)
        main(args)
        ch = next(self.result.glob("*_bad_channels.txt"))
        seg = next(self.result.glob("*_bad_segments.txt"))
        self.assertEqual(set(ch.read_text().splitlines()), set(raw.info["bads"]))
        desc = next(self.result.glob("*_bad_channels_description.json")).read_text()
        self.assertIn("OPM flat", desc)
        self.assertIn("OPM known", desc)
        ch.write_text(ch.read_text() + "OPM011\n")
        _, tested = prepare_ica_input(self.path, .9999, "meg", ch, seg)
        self.assertEqual(tested["opm_rank"], 15)
        with self.assertRaisesRegex(ICAInputValidationError, "OPM_RANK"):
            prepare_ica_input(self.path, 16, "meg", ch, seg)
        ch.write_text("OPM011\n")
        with self.assertRaisesRegex(ICAInputValidationError, "OPM"):
            prepare_ica_input(self.path, 5, "meg", ch, seg)
        with self.assertRaisesRegex(ValueError, "OPM"):
            main(args)
        self.assertEqual(ch.read_text(), "OPM011\n")

    def test_rank_of_signal_below_projector(self):
        from run_ica import prepare_ica_input, ICAInputValidationError
        raw = self.preprocess(low_rank=True)
        ch, seg = self.folder / "bads.txt", self.folder / "raw-annot.fif"
        ch.write_text("\n".join(raw.info["bads"]) + "\n")
        raw.annotations.save(seg)
        with self.assertRaisesRegex(ICAInputValidationError, "OPM_RANK"):
            prepare_ica_input(self.path, 6, "meg", ch, seg)
        _, tested = prepare_ica_input(self.path, 5, "meg", ch, seg)
        self.assertEqual(tested["opm_rank"], 5)
