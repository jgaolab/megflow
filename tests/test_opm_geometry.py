"""Regression: the largest sensor span need not be the fitted long axis."""
import unittest

import numpy as np


def array_geometry(axis=1, size=156, partial=True, seed=2026):
    rng = np.random.default_rng(seed)
    normals = rng.normal(size=(size * 4, 3))
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    if partial:
        normals = normals[np.abs(normals[:, axis]) < 0.6]
    normals = normals[:size]
    pos = normals * 0.09
    pos[:, axis] *= 1.23
    pos += rng.normal(scale=0.00035, size=pos.shape)
    ori = normals + rng.normal(scale=0.35, size=pos.shape)
    ori /= np.linalg.norm(ori, axis=1, keepdims=True)
    return pos + [0.011, -0.013, 0.022], ori


class GeometryTests(unittest.TestCase):
    def test_partial_and_full_helmets(self):
        from tools.opm.geometry import fit_spm_geometry
        for k, expected in enumerate(([0, 1, 0], [0, 1, 0], [0, -1, 0])):
            for partial in (True, False):
                with self.subTest(axis=k, partial=partial):
                    pos, ori = array_geometry(k, partial=partial)
                    if partial:
                        self.assertNotEqual(np.ptp(pos, axis=0).argmax(), k)
                    x, n = pos.copy(), ori.copy()
                    fit = fit_spm_geometry(x, n)
                    np.testing.assert_array_equal(x, pos)
                    np.testing.assert_array_equal(n, ori)
                    self.assertEqual(fit["axis"], k)
                    rot = fit["R"]
                    np.testing.assert_equal(rot[:, k], expected)
                    self.assertAlmostEqual(np.linalg.det(rot), 1.)
                    np.testing.assert_allclose(fit["ori"], ori @ rot.T)
                    v = pos @ rot.T - fit["center"]
                    self.assertTrue(np.all(np.sum((v / fit["radii"]) ** 2, axis=1) > 1))
                    self.assertGreater(fit["radii"][1], fit["radii"][0])
                    other = fit_spm_geometry(pos[::-1], ori[::-1])
                    np.testing.assert_allclose(other["center"], fit["center"], atol=1e-10)
                    np.testing.assert_allclose(other["radii"], fit["radii"], atol=1e-10)

    def test_no_geometric_fallback(self):
        from tools.opm.geometry import fit_spm_geometry
        x, n = array_geometry()
        for invalid in (np.zeros_like(x), x * [1, 0, 1], x * 1000, x * np.nan):
            with self.assertRaises(ValueError):
                fit_spm_geometry(invalid, n)
        with self.assertRaises(ValueError):
            fit_spm_geometry(x, 0 * n)
        with self.assertRaises(ValueError):
            fit_spm_geometry(n * 0.09, n)
