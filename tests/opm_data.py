"""Small, deterministic, point-OPM recordings for real MNE tests."""
import numpy as np
import mne
import json
import subprocess
import sys
from pathlib import Path
from mne.io.constants import FIFF

from test_opm_geometry import array_geometry


def recording(size=40, axes=1, axis=0, samples=9500, sfreq=250., seed=41):
    points, normals = array_geometry(axis, size, partial=False, seed=seed)
    names = [f"OPM{k:03d}" for k in range(size * axes)] + ["EEG", "STI", "EOG"]
    info = mne.create_info(names, sfreq, ["mag"] * (size * axes) + ["eeg", "stim", "eog"])
    for k, (pos, ez) in enumerate(zip(points, normals)):
        ex = np.cross(ez, [0., 1., 0.])
        ex /= np.linalg.norm(ex)
        directions = np.array([ex, np.cross(ez, ex), ez])
        for j in range(axes):
            info["chs"][k * axes + j]["coil_type"] = FIFF.FIFFV_COIL_POINT_MAGNETOMETER
            info["chs"][k * axes + j]["loc"] = np.r_[pos, np.roll(directions, -j, axis=0).ravel()]
    data = np.random.default_rng(seed).normal(size=(len(names), samples)) * 1.e-12
    data[-2] = 0
    data[-2, 50::500] = 1
    return mne.io.RawArray(data, info, first_samp=42, verbose=False)


def run_osl(source, outdir, config):
    """Use the production CLI, isolating OSL's process-wide logging configuration."""
    script = Path(__file__).resolve().parents[1] / "megflow" / "meg_preproc_osl.py"
    return subprocess.run([sys.executable, str(script), "--file", str(source),
                           "--preproc_dir", str(outdir), "--config", json.dumps(config)],
                          text=True, capture_output=True, timeout=150)
