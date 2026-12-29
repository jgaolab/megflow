import tempfile
import unittest
from pathlib import Path

import mne
import numpy as np

from opm_data import recording, run_osl


class OPMStageTests(unittest.TestCase):
    def test_filter_order_and_inheritance(self):
        from tools.opm.stage import prepare
        raw = recording()
        raw.info["bads"] = ["OPM002"]
        raw._data[3] = 0.
        raw._data[4] *= 500
        # Outlier mainly above 100 Hz, which must be found BEFORE the low pass.
        raw._data[5] += np.cos(2*np.pi*115*raw.times) * 1e-9
        original = raw.copy()
        picks, qc = prepare(raw, dict(method="hfc", bad_channels=dict(known=["OPM001"])))
        self.assertEqual(set(raw.info["bads"]), {f"OPM{i:03d}" for i in range(1, 6)})
        self.assertEqual(qc["bad_channels"]["flat"], ["OPM003"])
        self.assertEqual(set(qc["bad_channels"]["gesd"]), {"OPM004", "OPM005"})
        self.assertEqual(len(picks), 35)
        ref = original.filter(.1, None, picks="mag").filter(None, 100., picks="mag")
        np.testing.assert_allclose(raw.get_data(picks), ref.get_data(picks), atol=1e-25)
        np.testing.assert_allclose(raw.get_data()[-3:], original.get_data()[-3:], atol=1e-25)
        self.assertEqual(raw.first_samp, 42)
        self.assertEqual(raw.info["sfreq"], 250.)

    def test_axis_assignment_before_exclusion(self):
        from tools.opm.stage import prepare
        for axes in (2, 3):
            raw = recording(16, axes)
            raw.info["bads"] = ["OPM000"]
            raw._data[1::axes][:16] *= 100
            raw._data[axes * 4 + 1] *= 100
            good, qc = prepare(raw, dict(method="amm", pre_filter={"h_freq": None},
                                         bad_channels={"group_by": "axis", "axis_count": axes}))
            self.assertEqual(set(raw.info["bads"]), {"OPM000", f"OPM{axes*4+1:03d}"})
            self.assertEqual(len(qc["bad_channels"]["groups"]), axes)
            self.assertEqual(len(good), axes * 16 - 2)

    def test_explicit_groups_and_small_group(self):
        from tools.opm.stage import prepare
        raw = recording(7, 2)
        groups = [raw.ch_names[1:14:2], raw.ch_names[:14:2]]
        raw.reorder_channels(groups[1] + groups[0] + raw.ch_names[-3:])
        with self.assertRaisesRegex(ValueError, "interleaved"):
            prepare(raw, dict(method="hfc", bad_channels=dict(group_by="axis", axis_count=2)))
        _, qc = prepare(raw, dict(method="hfc", bad_channels=dict(group_by="axis", axis_groups=groups)))
        self.assertEqual([g["status"] for g in qc["bad_channels"]["groups"]], ["too_small"] * 2)

    def test_reject_invalid_recipe_before_processing(self):
        from tools.opm.stage import check_recipe, prepare
        hfc = {"opm_denoise": {"method": "hfc"}}
        self.assertFalse(check_recipe([{"filter": {}}]))
        for recipe in ([hfc, hfc], [hfc, {"maxwell_filter": {}}], [{"resample": {}}, hfc]):
            with self.assertRaises(ValueError):
                check_recipe(recipe)
        for kw in ({}, {"method": "both"}, {"method": "hfc", "li": 1},
                   {"method": "amm", "corr_lim": -1}, {"method": "amm", "order": 1},
                   {"method": "hfc", "bad_channels": {"known": ["misnamed"]}},
                   {"method": "hfc", "picks": ["EEG"]}):
            with self.assertRaises(ValueError):
                prepare(recording(), kw)
        with self.assertRaisesRegex(ValueError, "Nyquist"):
            prepare(recording(sfreq=200), {"method": "hfc"})
        with self.assertRaisesRegex(ValueError, "short"):
            prepare(recording(samples=50), {"method": "hfc"})
        raw = recording()
        raw.info["chs"][1]["coord_frame"] = 4
        with self.assertRaisesRegex(ValueError, "frame"):
            prepare(raw, {"method": "hfc"})

    def test_existing_narrower_band_and_explicit_picks(self):
        from tools.opm.stage import prepare
        raw = recording().filter(1., 40.)
        first = raw.get_data()
        good, qc = prepare(raw, dict(method="hfc", picks=raw.ch_names[:12]))
        self.assertEqual(len(good), 12)
        np.testing.assert_array_equal(first, raw.get_data())
        self.assertEqual(qc["effective_band_hz"], [1., 40.])

    def test_osl_failure_not_stale_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "test_raw.fif"
            recording(4).save(file, verbose=False)
            old = Path(tmp) / file.stem / "test_raw_preproc-raw.fif"
            old.parent.mkdir()
            old.write_bytes(b"previous result")
            config = {"preproc": [{"opm_denoise": {"method": "hfc", "order": 2}}]}
            result = run_osl(file, tmp, config)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("HFC order 2 requires", result.stderr)
            self.assertEqual(old.read_bytes(), b"previous result")

    def test_mixed_array_only_processes_selected_channels(self):
        from tools.opm.stage import make_stage
        from mne.io.constants import FIFF
        raw = recording(40)
        raw.info["chs"][39]["coil_type"] = FIFF.FIFFV_COIL_VV_MAG_T3
        before = raw.get_data()
        with self.assertRaisesRegex(ValueError, "picks"):
            make_stage({})({"raw": raw}, {"method": "hfc"})
        result = {}
        make_stage(result)({"raw": raw}, {"method": "hfc", "picks": raw.ch_names[:39]})
        np.testing.assert_array_equal(raw.get_data()[39:], before[39:])
        self.assertEqual(raw.info["highpass"], 0.)
        self.assertEqual(raw.info["lowpass"], 125.)
        self.assertNotIn("OPM039", result["qc"]["good_ch_names"])
