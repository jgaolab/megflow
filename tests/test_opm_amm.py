import unittest

import mne
import numpy as np

from opm_data import recording


class AMMTests(unittest.TestCase):
    def test_space_and_last_sample(self):
        from tools.opm.amm import apply_amm
        raw = recording(60, samples=1001)
        raw.info["bads"] = ["OPM003"]
        picks = mne.pick_types(raw.info, meg="mag")
        before = raw.get_data()
        out, model = apply_amm(raw, picks, li=4, le=2, window=2., corr_lim=1.)
        p = model["Pin"]
        self.assertEqual(model["rank"], 24)
        np.testing.assert_allclose(p @ p, p, atol=1e-12)
        np.testing.assert_allclose(p, p.T, atol=1e-12)
        np.testing.assert_allclose(p @ model["external"], 0., atol=1e-11)
        np.testing.assert_allclose(out.get_data(picks), p @ before[picks], atol=1e-25)
        np.testing.assert_array_equal(out.get_data()[[3, -3, -2, -1]], before[[3, -3, -2, -1]])
        self.assertTrue(all(pr["active"] for pr in out.info["projs"]))
        self.assertEqual(len(out.info["projs"]), 8)
        self.assertEqual(out.first_samp, 42)
        self.assertEqual(model["windows"][-1]["stop"], 1001)

    def test_cca_interference_and_short_tail(self):
        from tools.opm.amm import apply_amm
        raw = recording(60, samples=1001)
        rng = np.random.default_rng(40)
        raw._data[:60] += 1e-11 * rng.normal(size=(60, 1)) @ rng.normal(size=(1, 1001))
        x = raw.get_data()[:60]
        out, model = apply_amm(raw, np.arange(60), li=4, le=2, window=2., corr_lim=.98)
        self.assertEqual([w["removed"] for w in model["windows"]], [1, 1, 0])
        self.assertEqual(model["windows"][-1]["status"], "short")
        np.testing.assert_allclose(out.get_data()[:60, -1], model["Pin"] @ x[:, -1], atol=1e-25)
        self.assertLess(np.linalg.norm(out.get_data()[:60, :-1]), .25 * np.linalg.norm(x[:, :-1]))

    def test_no_crossing_acquisition_edges(self):
        from tools.opm.amm import apply_amm
        raw = recording(60, samples=1000)
        raw.set_annotations(mne.Annotations([1.0], [0.2], ["BAD_ACQ_SKIP"]))
        before = raw.get_data()
        _, model = apply_amm(raw, np.arange(60), li=4, le=2, window=2., corr_lim=.98)
        self.assertEqual([(w["start"], w["stop"]) for w in model["windows"]],
                         [(0, 250), (300, 800), (800, 1000)])
        np.testing.assert_array_equal(raw.get_data()[:, 250:300], before[:, 250:300])

    def test_ill_posed(self):
        from tools.opm.amm import apply_amm
        for li, le, window in ((9, 2, 10), (2, 5, 1), (2, 1, .01)):
            with self.assertRaises(ValueError):
                apply_amm(recording(30, samples=2000), np.arange(30),
                          li=li, le=le, window=window, corr_lim=.98)

    def test_reject_roundoff_when_cca_removes_entire_signal(self):
        from tools.opm.amm import apply_amm
        raw = recording(40, samples=2000)
        x = np.random.default_rng(11).normal(size=(40, 5)) @ raw._data[:5]
        raw._data[:40] = x.astype(np.float32)
        with self.assertRaisesRegex(ValueError, "numerical precision"):
            apply_amm(raw, np.arange(40), li=3, le=2, window=2., corr_lim=.98)
