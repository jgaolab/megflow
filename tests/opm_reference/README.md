# Reproduce AMM vs. MATLAB/SPM

This is an **external numerical test**, not a runtime dependency. Use a
licensed MATLAB installation, a local checkout of
[SPM 65aff394](https://github.com/spm/spm/tree/65aff39407a0bab573afef801550b3d70da244fd)
with the platform MEX files, and the MEGFlow Python environment. MATLAB
R2022a, SPM25, Python 3.10, MNE 1.8, NumPy 1.26.4 and SciPy 1.15.1 were
tested. Do not use the SPM12 release without `spm_opm_amm`.

From the MEGFlow repository root, set `SPM_DIR` to the SPM checkout and
choose a new directory outside the repository:

```bash
export SPM_DIR=/path/to/spm
export PYTHONPATH="$PWD/megflow:$PWD/tests${PYTHONPATH:+:$PYTHONPATH}"
export OPM_CASES="$(mktemp -d)/cases"
python tests/opm_reference/compare.py inputs "$OPM_CASES"
matlab -nodisplay -singleCompThread -batch "addpath(getenv('SPM_DIR')); addpath('tests/opm_reference'); export_spm(getenv('OPM_CASES'))"
python tests/opm_reference/compare.py compare "$OPM_CASES"
```

Use Python without `-O` so assertions are checked. The input generator
synthesizes partially covered X-, Y- and Z-major arrays, two excluded
sensors and a strong shared temporal component. It uses float32 samples
to match the SPM M/EEG storage format. Optional `--demo /path/to/derivatives`
on the **inputs** command adds geometries from
`sub-*/amm_spatial_model.npz` and matching `*_filtered_raw.fif` headers; no
subject time series are read. Keep the generated inputs, references and
printed JSON lines together. No participant data or SPM sources are bundled.

For every geometry the test runs both `corrLim=1` (spatial) and `0.98`
(spatial + CCA), with `li=9`, `le=2`, 10 s windows, 250 Hz and no rank
reduction on the original X/Y/Z and optional demo cases. Two additional
synthetic cases use the same 80-channel geometry before and after excluding
nine sensors. Python uses `li="auto"`; MATLAB independently uses fixed
`li=7` (80 good channels) and `li=6` (71 good channels), both with `le=2`.
The comparison checks the selected order as well as the numerical results.
The MATLAB harness runs the **unmodified** function on an SPM
M/EEG object. It then uses a temporary instrumented copy of that same
function to capture the chosen axis, rotated positions and directions,
center, radii, external projector, window bounds and number of removed
directions. The copy must give exactly the original good indices, stored
projection and waveforms. The original checkout is not edited. The copy is
specific to the pinned version; recheck the hooks before changing SPM.

The pinned SPM code uses a final boundary of N and a last index of
`boundary - 1`. The MATLAB input therefore includes **one extra sample**.
The test verifies that it remains unwritten and compares exactly N-1
processed samples with N-1 Python input samples. This aligns the *entire*
last CCA window, not just its displayed output. MEGFlow itself processes
the final sample. Very short tails, acquisition breaks, degenerate inputs
and rank safeguards are covered separately by the Python tests.

Acceptance: same axis, transformed geometry, good-channel order, internal
rank, window edges and removed counts; relative Frobenius error ≤ 1e-6 for
both projectors and ≤ 1e-5 for the waveform. These tolerances apply to the
well-conditioned fixtures, not arbitrary ill-conditioned arrays or
correlations at the decision threshold.

For regular regression without MATLAB, run
`bash scripts/validation/run_validation.sh scientific`. With Nextflow
24.10.3 in the same environment, run `python -m unittest test_opm_resume`
with the PYTHONPATH above. The real synthetic FIF runs cover the published
example, OSL, detection, ICA, EOG scoring, cleaning, epochs and resume;
cache routing tests also use Nextflow's stub mode.
