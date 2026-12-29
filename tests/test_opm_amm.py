import unittest

import mne
import numpy as np

from opm_data import recording


class AMMTests(unittest.TestCase):
    def test_auto_uses_highest_supported_order_and_matches_explicit(self):
        from tools.opm.amm import spatial_model
        from test_opm_geometry import array_geometry
        for n, le, expected in ((80, 2, 7), (71, 2, 6), (72, 2, 7), (80, 3, 7), (136, 2, 9)):
            with self.subTest(n=n, le=le):
                xyz, ori = array_geometry(size=n, partial=False)
                auto = spatial_model(xyz, ori, "auto", le)
                fixed = spatial_model(xyz, ori, expected, le)
                self.assertEqual(auto["li"], expected)
                self.assertEqual(auto["rank"], expected * (expected + 2))
                np.testing.assert_allclose(auto["Pin"], fixed["Pin"], atol=1e-12)
        with self.assertRaisesRegex(ValueError, "no residual space"):
            spatial_model(xyz[:80], ori[:80], 9, 2)
        with self.assertRaisesRegex(ValueError, "auto.*11"):
            spatial_model(xyz[:11], ori[:11], "auto", 2)
        with self.assertRaisesRegex(ValueError, "positions"):
            spatial_model(xyz * 1000, ori, "auto", 2)

    def test_auto_rejects_deficient_and_ill_conditioned_bases(self):
        from tools.opm.amm import spatial_model
        from test_opm_geometry import array_geometry
        # 80 channels but only 60 distinct locations and directions.
        xyz, ori = array_geometry(size=60, partial=False)
        xyz, ori = np.vstack((xyz, xyz[:20])), np.vstack((ori, ori[:20]))
        with self.assertRaisesRegex(ValueError, "Rank-deficient"):
            spatial_model(xyz, ori, 7, 2)
        model = spatial_model(xyz, ori, "auto", 2)
        self.assertEqual(model["li"], 6)
        self.assertEqual(model["rank"], 48)
        self.assertIn("Rank-deficient", model["rejected_orders"][-1]["reason"])
        # Near-duplicates restore nominal rank, but not numerical stability.
        xyz[-20:] += np.random.default_rng(90).normal(scale=1e-10, size=(20, 3))
        almost = spatial_model(xyz, ori, "auto", 2)
        self.assertEqual(almost["li"], 6)
        self.assertEqual(almost["rejected_orders"][0]["li"], 7)
        self.assertIn("Ill-conditioned", almost["rejected_orders"][0]["reason"])

    def test_auto_uses_good_channels_and_preserves_requested_order(self):
        from tools.opm.stage import make_stage, check_recipe
        raw = recording(80)
        raw.info["bads"] = list(raw.ch_names[:9])
        result = {}
        make_stage(result)({"raw": raw}, {"method": "amm", "li": "auto"})
        qc = result["qc"]
        self.assertLessEqual(qc["good_channel_count"], 71)
        self.assertEqual(qc["parameters"]["li"], 6)
        self.assertEqual(qc["parameters"]["le"], 2)
        self.assertEqual(qc["requested_li"], "auto")
        self.assertEqual(qc["rank"], 48)
        for option in ({"le": "auto"}, {"li": "7"}, {"li": True}, {"li": 0},
                       {"li": 3.0}, {"li": "AUTO"}, {"window": "auto"}):
            with self.assertRaises(ValueError):
                check_recipe([{"opm_denoise": {"method": "amm", **option}}])
        with self.assertRaisesRegex(ValueError, "li=9, le=2"):
            make_stage({})({"raw": recording(80)}, {"method": "amm"})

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
