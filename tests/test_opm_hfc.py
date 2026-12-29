import unittest

import mne
import numpy as np

from opm_data import recording


class HFCTests(unittest.TestCase):
    def test_mne_parity_and_subspace(self):
        from tools.opm.hfc import apply_hfc
        raw = recording(24, axes=2, samples=700)
        raw.info["bads"] = ["OPM002"]
        picks = mne.pick_types(raw.info, meg="mag")
        before = raw.get_data()
        for order in (1, 2):
            ref = raw.copy().pick(picks)
            ref.add_proj(mne.preprocessing.compute_proj_hfc(
                ref.info, order=order, accuracy="point", picks="mag")).apply_proj()
            out, model = apply_hfc(raw.copy(), picks, order=order)
            np.testing.assert_allclose(out.get_data(picks), ref.get_data(), atol=1e-25)
            np.testing.assert_array_equal(before[[2, -3, -2, -1]], out.get_data()[[2, -3, -2, -1]])
            np.testing.assert_allclose(model["Pin"] @ before[picks], ref.get_data(), atol=1e-25)
            self.assertEqual(model["rank"], len(picks) - order * (order + 2))
            self.assertTrue(all(p["active"] for p in out.info["projs"]))
            self.assertEqual(len(out.info["projs"]), order * (order + 2))
            np.testing.assert_array_equal(out.get_data(), out.copy().apply_proj().get_data())
            directions = np.array([raw.info["chs"][i]["loc"][9:] for i in picks])
            np.testing.assert_allclose(model["Pin"] @ directions, 0, atol=1e-10)

    def test_insufficient_channels(self):
        from tools.opm.hfc import apply_hfc
        with self.assertRaisesRegex(ValueError, "channels"):
            apply_hfc(recording(5), np.arange(5), order=2)
