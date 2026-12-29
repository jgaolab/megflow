"""Generate synthetic OPM recordings, or compare them to actual SPM25 outputs.

See README.md for the three commands. No SPM installation is needed in MEGFlow.
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.io import loadmat, savemat


def inputs(folder, demo):
    from test_opm_geometry import array_geometry

    folder.mkdir(exist_ok=False)
    cases = {}
    for axis in range(3):
        pos, ori = array_geometry(axis)
        cases["XYZ"[axis]] = (pos, ori, np.array([3., 16.]), 9., False)
    # Independent, explicit SPM orders on either side of the 72-channel
    # boundary. Do not use the Python selector to generate its own oracle.
    pos, ori = array_geometry(size=80, partial=False)
    cases["auto80"] = (pos, ori, np.empty(0), 7., True)
    cases["auto71"] = (pos, ori, np.arange(72., 81.), 6., True)
    if demo:
        import mne
        for path in sorted(demo.glob("sub-*/amm_spatial_model.npz")):
            info = mne.io.read_info(next(path.parent.glob("*_filtered_raw.fif")), verbose=False)
            with np.load(path, allow_pickle=False) as ref:
                good = ref["good_indices"]
                assert np.array_equal(np.asarray(info["ch_names"])[good], ref["good_ch_names"])
                loc = np.array([info["chs"][i]["loc"] for i in good])
            cases[path.parent.name] = (loc[:, :3], loc[:, 9:12], np.empty(0), 9., False)
    for name, (pos, ori, bad, li, auto) in cases.items():
        # Single precision matches the actual storage of spm_eeg_ft2spm.
        rng = np.random.default_rng(100)
        sfreq = 250.
        count = 2500 + (0 if name == "X" else 1250)
        data = rng.normal(size=(len(pos), count + 1))
        # Include a strong shared source: exercise removal, not only no-op CCA.
        data += 10 * rng.normal(size=(len(pos), 1)) @ rng.normal(size=(1, count + 1))
        for method, threshold in [("space", 1.), ("cca", .98)]:
            savemat(folder / f"{name}_{method}_input.mat",
                    dict(pos_m=pos, ori=ori, data=data.astype("f"), bad=bad,
                         sfreq=sfreq, li=li, auto_li=auto, le=2., window=10., corr_lim=threshold))


def relative(x, ref):
    return float(np.linalg.norm(x - ref) / np.linalg.norm(ref))


def compare(folder):
    import mne
    from mne.io.constants import FIFF
    from tools.opm.amm import apply_amm

    reports = []
    for path in sorted(folder.glob("*_input.mat")):
        prefix = path.name.removesuffix("_input.mat")
        src = loadmat(path, squeeze_me=True)
        ref = loadmat(folder / f"{prefix}_reference.mat", simplify_cells=True)
        picks = ref["good"].astype(int) - 1
        data = src["data"][:, :-1].astype(float)
        names = [f"OPM{i + 1:03d}" for i in range(len(data))]
        info = mne.create_info(names, src["sfreq"], "mag")
        for c, p, n in zip(info["chs"], src["pos_m"], src["ori"]):
            c["coil_type"] = FIFF.FIFFV_COIL_POINT_MAGNETOMETER
            c["loc"][:3], c["loc"][9:] = p, n
        raw = mne.io.RawArray(data.copy(), info, verbose=False)
        raw.info["bads"] = [names[int(i) - 1] for i in np.atleast_1d(src["bad"])]
        np.testing.assert_array_equal(picks, mne.pick_types(raw.info, meg=True))
        requested = "auto" if src.get("auto_li", False) else int(src["li"])
        out, model = apply_amm(raw, picks, li=requested, le=int(src["le"]),
                               window=src["window"], corr_lim=src["corr_lim"])
        assert model["li"] == int(src["li"])
        y = ref["Y"][:, :-1]
        assert np.linalg.norm(ref["Y"][:, -1]) == 0, "SPM final boundary has changed"
        trace = ref["trace"]
        assert model["axis"] + 1 == trace["axis"]
        np.testing.assert_allclose(src["pos_m"][picks] @ model["R"].T, trace["v"] / 1000,
                                   rtol=0, atol=1e-12)
        np.testing.assert_allclose(src["ori"][picks] @ model["R"].T, trace["n"],
                                   rtol=0, atol=1e-12)
        np.testing.assert_allclose(model["center"], trace["o"] / 1000, rtol=0, atol=1e-9)
        np.testing.assert_allclose(model["radii"], trace["r"] / 1000, rtol=0, atol=1e-9)
        np.testing.assert_array_equal([0] + [w["stop"] for w in model["windows"]],
                                      trace["edges"] - 1)
        # SPM's persisted balance encodes the rotated fit to six significant figures.
        params = np.fromstring(ref["balance"].split("[")[1].split("]")[0], sep=" ")
        geometry = 1000 * np.r_[model["center"], max(model["radii"]), min(model["radii"])]
        np.testing.assert_allclose(geometry, params[2:], rtol=6e-6, atol=1e-7)
        ref_rank = int(np.linalg.matrix_rank(ref["P"]))
        assert model["rank"] == ref_rank
        err_p = relative(model["Pin"], ref["P"])
        err_outer = relative(model["Pout"], trace["Pout"])
        err_y = relative(out.get_data(picks), y)
        counts = []
        for w in model["windows"]:
            ix = slice(w["start"], w["stop"])
            # The rank removed from Pin @ X is measured from real SPM output.
            delta = ref["P"] @ data[picks, ix] - y[:, ix]
            s = np.linalg.svd(delta, compute_uv=False)
            counts.append(int((s > 1e-6 * np.linalg.norm(y[:, ix])).sum()))
        np.testing.assert_array_equal(counts, np.atleast_1d(trace["removed"]))
        row = dict(case=prefix, input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                   axis="XYZ"[model["axis"]], good=len(picks), rank=ref_rank,
                   requested_li=requested, li=model["li"], external_error=err_outer,
                   projection_error=err_p, waveform_error=err_y, spm_removed=counts,
                   python_removed=[w["removed"] for w in model["windows"]],
                   spm_last_sample_norm=float(np.linalg.norm(ref["Y"][:, -1])))
        print(json.dumps(row), flush=True)
        reports.append(row)
    assert reports
    for row in reports:
        assert max(row["projection_error"], row["external_error"]) <= 1e-6, row
        assert row["waveform_error"] <= 1e-5, row
        assert row["spm_removed"] == row["python_removed"], row
        if row["case"].endswith("_cca"):
            assert sum(row["spm_removed"]) > 0, row
        else:
            assert sum(row["spm_removed"]) == 0, row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inputs", "compare"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--demo", type=Path, help="Optional directory of original demo models")
    args = parser.parse_args()
    if args.action == "inputs":
        inputs(args.folder, args.demo)
    else:
        compare(args.folder)


if __name__ == "__main__":
    main()
