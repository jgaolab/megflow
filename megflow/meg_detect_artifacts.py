"""
识别MEG数据集的坏道、坏段、Jump等伪迹
运动伪迹识别：眼动、心跳、头动伪迹、哈欠等（有数据集）；

Step1：使用已有的伪迹检测算法
- autoreject
- osl
- mne
- preprep

Step2：基于MEG预训练模型做下游任务的伪迹检测、运动伪迹识别；
"""
import os
import mne
import argparse
import yaml
import logging
import numpy as np
import matplotlib as mpl
import json
import sys
import shutil
import tempfile

mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
from pathlib import Path

MEGFLOW_DIR = Path(__file__).resolve().parent
if str(MEGFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(MEGFLOW_DIR))

from osl_ephys.preprocessing.osl_wrappers import detect_badchannels, detect_badsegments
# from tools.osl.osl_wrappers import detect_badchannels, detect_badsegments
from mne.preprocessing import annotate_break,annotate_amplitude,annotate_muscle_zscore
from mne.preprocessing import find_bad_channels_lof
from tools.pyprep.find_noisy_channels import NoisyChannels
from annotation_timing import save_bad_segments, sidecar_offset, standalone_annotations
from detector_qc import DetectorFailure, DetectorQC, file_digest, read_json
from utils import infer_artifact_vendor, set_random_seed, plot_snippets

try:
    from tools.deepreject.preprocessing import apply_deepreject_preproc
except ImportError:  # pragma: no cover - optional dependency path
    apply_deepreject_preproc = None

try:
    from tools.deepreject.runtime import DeepRejectPredictor
except ImportError:  # pragma: no cover - optional dependency path
    DeepRejectPredictor = None

set_random_seed(2025)

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def _is_bad_annotation(description):
    return "bad" in str(description).lower()


def _annotation_to_sample_bounds(raw, onset, duration):
    raw_first_time = float(getattr(raw, "first_time", 0.0) or 0.0)
    raw_duration = float(raw.n_times / (raw.info.get("sfreq", 1.0) or 1.0))
    onset = float(onset)
    duration = float(duration)
    if raw_first_time and onset >= raw_first_time:
        shifted_onset = onset - raw_first_time
        if -1e-6 <= shifted_onset <= raw_duration + 1e-6:
            onset = shifted_onset
    try:
        start_sample, stop_sample = raw.time_as_index(
            [onset, onset + duration],
            use_rounding=True,
        )
    except Exception:
        sfreq = float(raw.info.get("sfreq", 1.0) or 1.0)
        start_sample = int(round(onset * sfreq))
        stop_sample = int(round((onset + duration) * sfreq))

    start_sample = max(0, min(int(start_sample), raw.n_times))
    stop_sample = max(0, min(int(stop_sample), raw.n_times))
    if stop_sample <= start_sample and duration > 0:
        stop_sample = min(raw.n_times, start_sample + 1)
    return start_sample, stop_sample


def plot_artifact_mask_heatmap(raw, bad_channels, output_path, max_time_bins=2400):
    """Plot a report-friendly mask of bad channels and bad time spans."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    picks = mne.pick_types(raw.info, meg=True, ref_meg=False, eeg=False, eog=False, stim=False, exclude=[])
    if len(picks) == 0:
        picks = mne.pick_types(raw.info, meg=False, eeg=True, eog=False, stim=False, exclude=[])
    if len(picks) == 0:
        excluded_types = {"stim", "eog", "ecg", "emg", "misc", "resp", "chpi", "ias", "syst", "exci"}
        picks = np.array(
            [
                idx
                for idx, channel_type in enumerate(raw.get_channel_types())
                if channel_type not in excluded_types
            ],
            dtype=int,
        )
    if len(picks) == 0 or raw.n_times <= 0:
        logger.warning("Skipping artifact mask heatmap because no plottable data channels were found.")
        return

    channel_names = [raw.ch_names[pick] for pick in picks]
    bad_channel_set = set(bad_channels or [])
    bad_channel_rows = np.array([name in bad_channel_set for name in channel_names], dtype=bool)
    n_channels = len(channel_names)
    n_bins = int(min(max_time_bins, max(240, min(raw.n_times, n_channels * 10))))
    n_bins = max(1, n_bins)
    mask = np.zeros((n_channels, n_bins), dtype=np.uint8)

    bad_segment_count = 0
    bad_segment_duration = 0.0
    for annotation in raw.annotations:
        if not _is_bad_annotation(annotation["description"]):
            continue
        start_sample, stop_sample = _annotation_to_sample_bounds(raw, annotation["onset"], annotation["duration"])
        if stop_sample <= start_sample:
            continue
        start_bin = int(np.floor(start_sample / raw.n_times * n_bins))
        stop_bin = int(np.ceil(stop_sample / raw.n_times * n_bins))
        start_bin = max(0, min(start_bin, n_bins - 1))
        stop_bin = max(start_bin + 1, min(stop_bin, n_bins))
        mask[:, start_bin:stop_bin] = np.maximum(mask[:, start_bin:stop_bin], 1)
        bad_segment_count += 1
        bad_segment_duration += float(annotation["duration"])

    if bad_channel_rows.any():
        mask[bad_channel_rows, :] = np.where(mask[bad_channel_rows, :] == 1, 3, 2)

    duration_sec = float(raw.n_times / (raw.info.get("sfreq", 1.0) or 1.0))
    raw_first_time = float(getattr(raw, "first_time", 0.0) or 0.0)
    raw_stop_time = raw_first_time + duration_sec
    time_scale = 60.0 if duration_sec >= 120 else 1.0
    time_label = "Time (min)" if time_scale == 60.0 else "Time (s)"
    extent = [raw_first_time / time_scale, raw_stop_time / time_scale, -0.5, n_channels - 0.5]

    cmap = ListedColormap(["#f8fafc", "#e11d48", "#2563eb", "#7c3aed"])
    norm = BoundaryNorm([-0.5, 0.5, 1.5, 2.5, 3.5], cmap.N)
    figure_height = max(4.6, min(10.0, 2.3 + n_channels * 0.032))
    fig, ax = plt.subplots(figsize=(12.5, figure_height), dpi=180)

    ax.imshow(mask, aspect="auto", interpolation="nearest", origin="lower", cmap=cmap, norm=norm, extent=extent)
    ax.set_xlabel(time_label, fontsize=10, color="#334155")
    ax.set_ylabel(f"Channels (n={n_channels})", fontsize=10, color="#334155")
    max_y_ticks = 18
    if n_channels <= max_y_ticks:
        tick_idx = np.arange(n_channels)
    else:
        tick_idx = np.unique(np.linspace(0, n_channels - 1, max_y_ticks).astype(int))
    ax.set_yticks(tick_idx)
    ax.set_yticklabels([channel_names[idx] for idx in tick_idx], fontsize=7, color="#475569")
    ax.tick_params(axis="x", labelsize=8, colors="#475569")
    ax.tick_params(axis="y", labelsize=7, colors="#475569")
    ax.grid(False)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color("#cbd5e1")

    title = "Bad Channels and Bad Time Segments"
    subtitle = (
        f"{int(bad_channel_rows.sum())} bad channels | {bad_segment_count} bad segments | "
        f"{bad_segment_duration:.1f}s marked bad | raw.first_time={raw_first_time:.3f}s"
    )
    ax.set_title(title, loc="left", fontsize=13, fontweight="bold", color="#111827", pad=22)
    ax.text(
        0,
        1.015,
        subtitle,
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.5,
        color="#64748b",
    )

    swatches = [
        ("#e11d48", "bad segment"),
        ("#2563eb", "bad channel"),
        ("#7c3aed", "both"),
    ]
    x0 = 0.995
    y0 = 1.035
    swatch_offsets = [0.16, 0.22, 0.0]
    for idx, (color, label) in enumerate(reversed(swatches)):
        ax.text(
            x0,
            y0,
            f"■ {label}",
            transform=ax.transAxes,
            ha="right",
            va="bottom",
            fontsize=9.5,
            color=color,
        )
        x0 -= swatch_offsets[idx]

    fig.subplots_adjust(left=0.085, right=0.985, top=0.88, bottom=0.16)
    fig.patch.set_facecolor("white")
    save_kwargs = {"bbox_inches": "tight", "facecolor": "white"}
    if output_path.suffix.lower() in {".jpg", ".jpeg"}:
        save_kwargs["pil_kwargs"] = {"quality": 92, "optimize": True}
    fig.savefig(output_path, **save_kwargs)
    plt.close(fig)
    logger.info(f"Artifact mask heatmap saved to {output_path}")


def read_bad_channels_file(bad_channels_file):
    bad_channels_file = Path(bad_channels_file)
    if not bad_channels_file.is_file():
        return []
    with open(bad_channels_file, "r", encoding="utf-8", errors="replace") as f:
        return [line.strip() for line in f if line.strip()]


def _record_bad_channel_sources(source_map, channels, source):
    for ch_name in channels or []:
        ch_name = str(ch_name).strip()
        if not ch_name:
            continue
        source_map.setdefault(ch_name, [])
        if source not in source_map[ch_name]:
            source_map[ch_name].append(source)


def _bad_channel_description_payload(bad_channels, source_map):
    rows = []
    for ch_name in bad_channels or []:
        sources = list(source_map.get(ch_name, []))
        if not sources:
            sources = ["Manual or pre-existing"]
        rows.append(
            {
                "channel": ch_name,
                "sources": sources,
                "description": "; ".join(sources),
            }
        )
    return {
        "schema_version": 1,
        "bad_channels": rows,
    }


def generate_artifact_mask_heatmap_from_saved_outputs(input_file, bad_channels_file, bad_segments_file, heatmap_output):
    """Generate the artifact mask heatmap from saved bad-channel and bad-segment outputs."""
    bad_channels = read_bad_channels_file(bad_channels_file)
    raw = mne.io.read_raw(input_file, preload=False)
    if Path(bad_segments_file).is_file():
        raw.set_annotations(mne.read_annotations(str(bad_segments_file)))
    raw.info["bads"] = list(dict.fromkeys(list(raw.info.get("bads", [])) + bad_channels))
    plot_artifact_mask_heatmap(raw=raw, bad_channels=bad_channels, output_path=heatmap_output)


def ensure_artifact_mask_heatmap(input_file, bad_channels_file, bad_segments_file, heatmap_output, force=False):
    heatmap_output = Path(heatmap_output)
    if heatmap_output.is_file() and not force:
        logger.info(f"Artifact mask heatmap already exists: {heatmap_output}")
        return
    try:
        logger.info("Generating artifact mask heatmap...")
        generate_artifact_mask_heatmap_from_saved_outputs(
            input_file=input_file,
            bad_channels_file=bad_channels_file,
            bad_segments_file=bad_segments_file,
            heatmap_output=heatmap_output,
        )
    except Exception as e:
        logger.error(f"Error generating artifact mask heatmap: {e}")


def _psd_outliers(raw, options, qc):
    multiplier = float(options.get("std_multiplier", 6))
    if not np.isfinite(multiplier) or multiplier < 0:
        raise ValueError("std_multiplier must be finite and non-negative")
    # Use the same order for names, channel types and the actual PSD rows.
    if not len(mne.pick_types(raw.info, meg=True, eeg=True, ref_meg=False,
                              seeg=True, ecog=True, dbs=True, fnirs=True, csd=True)):
        qc.skipped("channels.psd", "no usable data channels")
        return []
    spectrum = raw.compute_psd(exclude="bads")
    data = spectrum.get_data(exclude=())
    types = np.asarray(spectrum.get_channel_types())
    if data.shape[0] != len(types):
        raise ValueError("PSD channel metadata does not match the data rows")
    outliers = []
    for kind in sorted(set(types)):
        key = f"channels.psd.{kind}"
        indices = np.flatnonzero(types == kind)
        if len(indices) < 2:
            qc.skipped(key, "fewer than two usable channels")
            continue
        power = data[indices].mean(axis=1)
        if not np.isfinite(power).all():
            qc.failure(key, ValueError("Non-finite channel power"))
            continue
        spread = power.std()
        if spread == 0:
            qc.skipped(key, "zero variance")
            continue
        if multiplier >= np.sqrt(len(indices) - 1):
            qc.skipped(key, "group too small to exceed configured population z-score")
            continue
        hits = indices[power > power.mean() + multiplier * spread]
        outliers.extend(spectrum.ch_names[i] for i in hits)
        qc.result(key, len(hits))
    return outliers


def _pyprep_channels(raw, settings, qc, sources):
    detected = []
    noisy = None
    # Attribute names are the vendored PyPREP API, not the method names.
    methods = {
        "deviation": ("deviation", {"deviation": "deviation"}),
        "snr": ("SNR", {"SNR": "SNR"}),
        "nan_flat": ("nan_flat", {"nan": "NaN", "flat": "flat"}),
        "hfnoise": ("hfnoise", {"hf_noise": "high-frequency noise"}),
        "ransac": ("ransac", {"ransac": "RANSAC"}),
        "correlation": ("correlation", {"correlation": "correlation", "dropout": "dropout"}),
    }
    for name, (method, fields) in methods.items():
        key = "channels.pyprep." + name
        if not settings.get(name):
            qc.skipped(key)
            continue
        try:
            if noisy is None:
                noisy = NoisyChannels(raw, random_state=2025)
            options = settings[name] if isinstance(settings[name], dict) else {}
            getattr(noisy, "find_bad_by_" + method)(**options)
            hits = []
            for attr, label in fields.items():
                names = list(getattr(noisy, "bad_by_" + attr))
                hits.extend(names)
                _record_bad_channel_sources(sources, names, "PyPREP " + label)
            qc.result(key, len(set(hits)))
            detected.extend(noisy.get_bads())
        except Exception as exc:
            noisy = None
            qc.failure(key, exc)
    return detected


def find_bad_channels(raw, config, *, return_sources=False, source_map=None, qc=None):
    """Detect bad channels without relying on MNE mutating raw.info."""
    config = config or {}
    qc = qc or DetectorQC(config.get("on_error", "warn"))
    bad_channels = []
    source_map = source_map if source_map is not None else {}
    bad_channels.extend(_pyprep_channels(raw, config.get("pyprep") or {}, qc, source_map))

    def record(names, source):
        if names:
            bad_channels.extend(names)
            _record_bad_channel_sources(source_map, names, source)

    if isinstance(config.get("psd"), dict) or config.get("psd") is True:
        try:
            options = {} if config["psd"] is True else config["psd"]
            record(_psd_outliers(raw, options, qc), "PSD outlier")
        except DetectorFailure:
            raise
        except Exception as exc:
            qc.failure("channels.psd", exc)
    else:
        qc.skipped("channels.psd")

    for kind in ("mag", "grad"):
        key = f"channels.osl.{kind}"
        if not config.get("osl"):
            qc.skipped(key)
            continue
        if not len(mne.pick_types(raw.info, meg=kind, ref_meg=False, exclude="bads")):
            qc.skipped(key, "no usable channels")
            continue

        def osl_channels():
            # The wrapper mutates only info["bads"]; avoid copying the full recording.
            before = list(raw.info["bads"])
            try:
                detect_badchannels(raw, picks=kind, **config["osl"])
                return [ch for ch in raw.info["bads"] if ch not in before]
            finally:
                raw.info["bads"] = before

        record(qc.run(key, osl_channels), f"OSL bad-channel detector ({kind})")

    lof = (config.get("mne") or {}).get("find_bad_channels_lof")
    if lof is True:
        lof = {}
    if lof is None or lof is False:
        qc.skipped("channels.lof")
    elif isinstance(lof, dict) and lof.get("picks") in ("mag", "grad", "eeg") and not len(
            mne.pick_types(raw.info, meg=lof["picks"] if lof["picks"] != "eeg" else False,
                           eeg=lof["picks"] == "eeg", ref_meg=False, exclude="bads")):
        qc.skipped("channels.lof", "requested channel type absent")
    else:
        def lof_channels():
            result = find_bad_channels_lof(raw, **lof)
            return list(result[0] if isinstance(result, tuple) else result)

        record(qc.run("channels.lof", lof_channels), "MNE LOF bad-channel detector")
    bad_channels = list(dict.fromkeys(bad_channels))
    return (bad_channels, source_map) if return_sources else bad_channels


def find_bad_segments(raw, config, *, qc=None):
    """Only merge successful detector outputs, on one annotation time axis."""
    config = config or {}
    qc = qc or DetectorQC(config.get("on_error", "warn"))
    if not _config_bool(config.get("keep_existing_annotations"), False):
        raw.set_annotations(None)
    for kind in ("grad", "mag"):
        key = f"segments.osl.{kind}"
        if not config.get("osl"):
            qc.skipped(key)
            continue
        if not len(mne.pick_types(raw.info, meg=kind, ref_meg=False, exclude="bads")):
            qc.skipped(key, "no usable channels")
            continue
        before = standalone_annotations(raw)
        try:
            opts = dict(config["osl"])
            opts.setdefault("ref_meg", False)
            detect_badsegments(raw, picks=kind, **opts)
            qc.result(key, len(raw.annotations) - len(before))
        except Exception as exc:
            raw.set_annotations(before)
            qc.failure(key, exc)

    mne_config = config.get("mne") or {}
    for name, detector in (
        ("annotate_muscle_zscore", annotate_muscle_zscore),
        ("annotate_break", mne.preprocessing.annotate_break),
        ("annotate_amplitude", annotate_amplitude),
    ):
        key = "segments.mne." + name
        if not mne_config.get(name):
            qc.skipped(key)
            continue
        try:
            result = detector(raw, **mne_config[name])
            extra = result[0] if isinstance(result, tuple) else result
            if len(extra):
                raw.set_annotations(_merge_annotations(standalone_annotations(raw), extra))
            qc.result(key, len(extra))
        except Exception as exc:
            qc.failure(key, exc)
    return raw



def _infer_deepreject_category(raw_path, requested):
    requested = str(requested or "auto").strip().lower()
    if requested and requested != "auto":
        return requested
    text = Path(raw_path).name.lower()
    if "rest" in text or "closedeye" in text or "openeye" in text:
        return "rest"
    return "task"


def _optional_float(value):
    if value is None:
        return None
    text = str(value).strip()
    if text == "" or text.lower() in {"none", "null"}:
        return None
    return float(value)


def _optional_int(value):
    if value is None:
        return None
    text = str(value).strip()
    if text == "" or text.lower() in {"none", "null"}:
        return None
    return int(value)


def _positive_int_preference(value, field_name):
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"", "auto", "none", "null"}:
        return None
    parsed = int(value)
    if parsed < 1:
        raise ValueError(f"{field_name} must be a positive integer or 'auto'")
    return parsed


def _runtime_cpu_budget(value):
    parsed = _positive_int_preference(value, "runtime_cpus")
    return parsed if parsed is not None else max(1, int(os.cpu_count() or 1))


def _resolve_deepreject_parallelism(
    *,
    runtime_cpus,
    fold_workers="auto",
    cpu_threads="auto",
    folds=None,
):
    """Resolve fold workers and Torch threads within one task CPU budget."""
    budget = _runtime_cpu_budget(runtime_cpus)
    fold_count = len(folds) if folds else 5
    fold_count = max(1, int(fold_count))
    preferred_workers = _positive_int_preference(fold_workers, "fold_workers")
    preferred_threads = _positive_int_preference(cpu_threads, "cpu_threads")

    if (
        preferred_workers is not None
        and preferred_threads is not None
        and preferred_workers <= fold_count
        and preferred_workers * preferred_threads <= budget
    ):
        return preferred_workers, preferred_threads

    max_workers = min(fold_count, preferred_workers or fold_count, budget)
    max_threads = min(preferred_threads or budget, budget)
    target_threads = preferred_threads or 4
    target_workers = preferred_workers or fold_count
    candidates = [
        (workers, threads)
        for workers in range(1, max_workers + 1)
        for threads in range(1, max_threads + 1)
        if workers * threads <= budget
    ]
    return max(
        candidates,
        key=lambda pair: (
            pair[0] * pair[1],
            -abs(pair[1] - target_threads),
            -abs(pair[0] - target_workers),
            pair[0],
        ),
    )


def _resolve_artifact_image_n_jobs(*, requested, runtime_cpus):
    """Resolve detailed-image workers without exceeding task CPUs."""
    budget = _runtime_cpu_budget(runtime_cpus)
    preferred = _positive_int_preference(requested, "artifact_image_n_jobs")
    return min(preferred or budget, budget)


def _config_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off", "none", "null", ""}:
        return False
    return bool(value)


def _parse_deepreject_folds(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [int(item) for item in value]
    text = str(value).strip()
    if not text or text.lower() in {"none", "null"}:
        return None
    return [int(item.strip()) for item in text.split(",") if item.strip()]


DEEPREJECT_MODE_PRESETS = {
    "default": {},
    "strict": {
        "badsegnet_hysteresis_high": 0.85,
        "badsegnet_hysteresis_low": 0.15,
        "badsegnet_merge_gap_sec": 10.0,
        "badsegnet_min_duration_sec": 0.0,
        "badsegnet_short_keep_threshold": 0.95,
    },
    "lenient": {
        "badsegnet_hysteresis_high": 0.99,
        "badsegnet_hysteresis_low": 0.95,
        "badsegnet_merge_gap_sec": 0.0,
        "badsegnet_min_duration_sec": 0.0,
        "badsegnet_short_keep_threshold": 1.0,
    },
}

def _resolve_deepreject_mode_config(deep_config):
    mode_value = deep_config.get("mode", deep_config.get("profile", "default"))
    mode = "default" if mode_value is None else str(mode_value).strip().lower()
    if mode in {"", "none", "null"}:
        mode = "default"
    if mode not in DEEPREJECT_MODE_PRESETS:
        supported = ", ".join(sorted(DEEPREJECT_MODE_PRESETS))
        raise ValueError(f"Unsupported DeepReject mode '{mode_value}'. Supported modes: {supported}")

    resolved = dict(DEEPREJECT_MODE_PRESETS[mode])
    resolved.update(deep_config)
    resolved["mode"] = mode
    return mode, resolved, dict(DEEPREJECT_MODE_PRESETS[mode])


def _select_deepreject_channels(raw, *, exclude_marked_bads=False):
    exclude = "bads" if exclude_marked_bads else []
    picks = mne.pick_types(
        raw.info,
        meg=True,
        ref_meg=False,
        eeg=False,
        eog=False,
        ecg=False,
        emg=False,
        stim=False,
        misc=False,
        exclude=exclude,
    )
    if len(picks) == 0:
        raise RuntimeError("DeepReject requested data-MEG-only input, but no usable MEG channels were found.")
    return [raw.ch_names[pick] for pick in picks]


DEEPREJECT_TEMP_DIR_PREFIX = ".megflow-deepreject-"


def _cleanup_deepreject_temporary_input(temporary_input_path):
    if temporary_input_path is None:
        return
    temporary_input_path = Path(temporary_input_path)
    temporary_dir = temporary_input_path.parent
    if not temporary_dir.name.startswith(DEEPREJECT_TEMP_DIR_PREFIX):
        logger.warning(
            "Refusing to recursively clean unexpected DeepReject temporary directory %s",
            temporary_dir,
        )
        return
    try:
        shutil.rmtree(temporary_dir)
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.warning(
            "Could not remove temporary DeepReject model-input directory %s: %s",
            temporary_dir,
            exc,
        )


def _prepare_deepreject_input(raw, input_path, output_dir, deep_config):
    pick_meg_only = _config_bool(deep_config.get("pick_meg_only"), True)
    if apply_deepreject_preproc is None:
        raise RuntimeError("DeepReject preprocessing is not importable")
    model_raw, preprocessing_summary = apply_deepreject_preproc(
        raw,
        deep_config.get("preproc"),
    )
    preprocessing_summary["model_duration_sec"] = model_raw.n_times / float(model_raw.info["sfreq"])
    preprocessing_enabled = preprocessing_summary["recipe_source"] != "disabled"
    if not pick_meg_only and not preprocessing_enabled:
        return Path(input_path), None, {
            "pick_meg_only": False,
            "input_path": str(input_path),
            "prediction_input_path": str(input_path),
            "input_channel_count": len(raw.ch_names),
            "prediction_channel_count": len(raw.ch_names),
            "input_preprocessing": preprocessing_summary,
        }

    exclude_marked_bads = _config_bool(
        deep_config.get("pick_exclude_marked_bads"), False
    )
    if pick_meg_only:
        channel_names = _select_deepreject_channels(
            model_raw,
            exclude_marked_bads=exclude_marked_bads,
        )
        model_raw.pick(channel_names)
    else:
        channel_names = list(model_raw.ch_names)
    temporary_dir = Path(
        tempfile.mkdtemp(
            prefix=DEEPREJECT_TEMP_DIR_PREFIX,
            dir=output_dir,
        )
    )
    tmp_path = temporary_dir / f"{Path(input_path).stem}_deepreject_model_input_raw.fif"
    try:
        model_raw.save(tmp_path, overwrite=True)
    except BaseException:
        if not _config_bool(deep_config.get("keep_meg_only_input"), False):
            _cleanup_deepreject_temporary_input(tmp_path)
        raise
    return tmp_path, tmp_path, {
        "pick_meg_only": pick_meg_only,
        "pick_exclude_marked_bads": exclude_marked_bads,
        "input_path": str(input_path),
        "prediction_input_path": str(tmp_path),
        "input_channel_count": len(raw.ch_names),
        "prediction_channel_count": len(channel_names),
        "prediction_channels": channel_names,
        "input_preprocessing": preprocessing_summary,
    }


def _merge_annotations(base_annotations, extra_annotations):
    if len(extra_annotations) == 0:
        return base_annotations
    if len(base_annotations) == 0:
        return extra_annotations
    return base_annotations + extra_annotations


def run_deepreject_detection(raw, input_path, config, output_dir):
    """Run optional DeepReject detection and return bad channels plus annotations."""
    deep_config = config.get("deepreject") or {}
    if not deep_config or not deep_config.get("enabled", False):
        return [], mne.Annotations([], [], []), None
    deepreject_mode, deep_config, deepreject_mode_preset = _resolve_deepreject_mode_config(deep_config)

    if DeepRejectPredictor is None:
        raise RuntimeError("DeepReject runtime is not importable. Install its dependencies or disable artifacts.deepreject.enabled.")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    category = _infer_deepreject_category(input_path, deep_config.get("category", "auto"))
    dataset = deep_config.get("dataset") or Path(input_path).parent.name

    predictor_kwargs = {
        "device": deep_config.get("device", "cpu"),
    }
    folds = _parse_deepreject_folds(deep_config.get("folds"))
    if folds:
        predictor_kwargs["folds"] = folds
    runtime_cpus = _runtime_cpu_budget(config.get("runtime_cpus"))
    fold_workers, cpu_threads = _resolve_deepreject_parallelism(
        runtime_cpus=runtime_cpus,
        fold_workers=deep_config.get("fold_workers", "auto"),
        cpu_threads=deep_config.get("cpu_threads", "auto"),
        folds=folds,
    )
    predictor_kwargs.update(
        fold_workers=fold_workers,
        cpu_threads=cpu_threads,
        cpu_interop_threads=1,
    )
    for key in (
        "badsegnet_batch_size",
        "badsegnet_encoder_chunk_size",
        "badsegnet_edge_k",
        "badchnnet_chunk_windows",
        "badchnnet_chunk_stride",
        "badchnnet_min_chunk_windows",
    ):
        value = _optional_int(deep_config.get(key))
        if value is not None:
            predictor_kwargs[key] = value

    for key in (
        "badsegnet_hysteresis_high",
        "badsegnet_hysteresis_low",
        "badsegnet_merge_gap_sec",
        "badsegnet_min_duration_sec",
        "badsegnet_short_keep_threshold",
        "badchnnet_lambda_lcb",
        "badchnnet_floor",
        "badchnnet_z",
    ):
        value = _optional_float(deep_config.get(key))
        if value is not None:
            predictor_kwargs[key] = value
    min_type_channels = _optional_int(deep_config.get("badchnnet_min_type_channels"))
    if min_type_channels is not None:
        predictor_kwargs["badchnnet_min_type_channels"] = min_type_channels

    if deep_config.get("badchnnet_chunk_prob_aggregation") is not None:
        predictor_kwargs["badchnnet_chunk_prob_aggregation"] = str(deep_config.get("badchnnet_chunk_prob_aggregation"))

    if deep_config.get("cache_models") is not None:
        predictor_kwargs["cache_models"] = _config_bool(deep_config.get("cache_models"), True)

    prediction_input_path, temporary_input_path, input_summary = _prepare_deepreject_input(
        raw=raw,
        input_path=input_path,
        output_dir=output_dir,
        deep_config=deep_config,
    )

    try:
        predictor = DeepRejectPredictor(**predictor_kwargs)
        run_bad_segments = _config_bool(deep_config.get("run_bad_segments"), True)
        pred = predictor.predict_fif(
            Path(prediction_input_path),
            category=category,
            dataset=dataset,
            pick_exclude_marked_bads=_config_bool(
                deep_config.get("pick_exclude_marked_bads"), False
            ),
            run_bad_segments=run_bad_segments,
            run_bad_channels=_config_bool(
                deep_config.get("run_bad_channels"), True
            ),
        )

        bad_channels = [
            ch_name
            for ch_name, is_bad in zip(
                pred.ch_names,
                np.asarray(pred.bad_channel_pred).reshape(-1),
            )
            if int(is_bad) == 1
        ]

        annotation_offset_sec = sidecar_offset(raw.first_time, raw.annotations.orig_time)
        annots = mne.Annotations(
            onset=[
                float(start) + annotation_offset_sec
                for start, _ in pred.bad_intervals
            ],
            duration=[
                max(0.0, float(stop) - float(start))
                for start, stop in pred.bad_intervals
            ],
            description=["BAD_deepreject"] * len(pred.bad_intervals),
            orig_time=raw.annotations.orig_time,
        )

        # The channel-only runtime returns zero placeholders, not segment scores.
        probs = np.asarray(pred.artifact_probs).reshape(-1).tolist() if run_bad_segments else []
        window_sec = float(pred.window_duration_sec)
        duration_sec = input_summary["input_preprocessing"]["model_duration_sec"]
        scored_until = min(len(probs) * window_sec, duration_sec)
        summary = {
            "enabled": True,
            "backend": pred.backend,
            "badsegnet_weights_dir": str(
                getattr(predictor, "badsegnet_weights_dir", "")
            ),
            "badchnnet_weights_dir": str(
                getattr(predictor, "badchnnet_weights_dir", "")
            ),
            "artifact_folds": np.asarray(pred.artifact_folds).astype(int).tolist(),
            "bad_channel_folds": np.asarray(pred.bad_channel_folds)
            .astype(int)
            .tolist(),
            "fold_workers": getattr(predictor, "fold_workers", None),
            "cache_models": getattr(predictor, "cache_models", None),
            "cpu_threads": getattr(predictor, "cpu_threads", None),
            "cpu_interop_threads": getattr(
                predictor, "cpu_interop_threads", None
            ),
            "runtime_cpus": runtime_cpus,
            "mode": deepreject_mode,
            "mode_preset_parameters": deepreject_mode_preset,
            "category": category,
            "dataset": dataset,
            "input_preprocessing": input_summary["input_preprocessing"],
            "run_bad_segments": run_bad_segments,
            "artifact_window_count": len(probs),
            "artifact_window_duration_sec": window_sec,
            "artifact_scored_until_sec": scored_until,
            "artifact_unscored_tail_sec": duration_sec - scored_until,
            "artifact_probs": probs,
            "badsegnet_hysteresis_high": getattr(
                predictor, "badsegnet_hysteresis_high", None
            ),
            "badsegnet_hysteresis_low": getattr(
                predictor, "badsegnet_hysteresis_low", None
            ),
            "badsegnet_merge_gap_sec": getattr(
                predictor, "badsegnet_merge_gap_sec", None
            ),
            "badsegnet_min_duration_sec": getattr(
                predictor, "badsegnet_min_duration_sec", None
            ),
            "badsegnet_short_keep_threshold": getattr(
                predictor, "badsegnet_short_keep_threshold", None
            ),
            "badchnnet_lambda_lcb": getattr(
                predictor, "badchnnet_lambda_lcb", None
            ),
            "badchnnet_floor": getattr(predictor, "badchnnet_floor", None),
            "badchnnet_z": getattr(predictor, "badchnnet_z", None),
            "badchnnet_min_type_channels": getattr(
                predictor, "badchnnet_min_type_channels", None
            ),
            "bad_interval_count": len(pred.bad_intervals),
            "annotation_onset_offset_sec": annotation_offset_sec,
            "bad_intervals": [
                {
                    "onset_sec": float(start),
                    "stop_sec": float(stop),
                    "duration_sec": float(stop - start),
                }
                for start, stop in pred.bad_intervals
            ],
            "bad_channel_count": len(bad_channels),
            "bad_channels": bad_channels,
        }
        summary.update(input_summary)
        if pred.bad_channel_probs is not None and pred.ch_names:
            summary["bad_channel_probs"] = {
                ch_name: float(prob)
                for ch_name, prob in zip(
                    pred.ch_names,
                    np.asarray(pred.bad_channel_probs).reshape(-1),
                )
            }
        with open(
            output_dir / "deepreject_summary.json", "w", encoding="utf-8"
        ) as summary_file:
            json.dump(summary, summary_file, ensure_ascii=False, indent=2)

        logger.info(
            "DeepReject detected %d bad channels and %d bad intervals using backend=%s",
            len(bad_channels),
            len(pred.bad_intervals),
            pred.backend,
        )
        return bad_channels, annots, summary
    finally:
        if temporary_input_path is not None and not _config_bool(
            deep_config.get("keep_meg_only_input"), False
        ):
            _cleanup_deepreject_temporary_input(temporary_input_path)
    
def main(args):
    logger.info("args.input: %s", args.input)

    # Parse YAML configuration
    config = yaml.safe_load(args.config) or {}

    base_name = Path(args.input).stem
    output_bad_segments_file = f"{args.output}/{base_name}_bad_segments.txt"
    output_bad_channels_file = f"{args.output}/{base_name}_bad_channels.txt"
    output_bad_channel_description_file = f"{args.output}/{base_name}_bad_channels_description.json"
    check_imgs_output_dir = Path(output_bad_channels_file).parent / "check_imgs"
    heatmap_img_out = check_imgs_output_dir / "artifact_mask_heatmap.jpg"
    artifact_images_enabled = _config_bool(config.get('artifact_images_enabled'), False)
    runtime_cpus = _runtime_cpu_budget(config.get("runtime_cpus"))
    artifact_image_n_jobs = _resolve_artifact_image_n_jobs(
        requested=config.get("artifact_image_n_jobs", "auto"),
        runtime_cpus=runtime_cpus,
    )

    files = {"bad_channels": Path(output_bad_channels_file), "bad_segments": Path(output_bad_segments_file)}
    qc_path = Path(args.output) / "artifact_qc.json"
    qc = DetectorQC(config.get("on_error", "warn"), qc_path)
    previous = read_json(qc_path)
    generated = previous.get("generated_sha256", {})
    # Unknown provenance (including pre-upgrade sidecars) is never permission to overwrite.
    manual = [key for key, path in files.items()
              if path.is_file() and file_digest(path) != generated.get(key)]
    qc.metadata.update(generated_sha256=generated, preserved_manual=manual)
    reuse = not getattr(args, "refresh_existing", False) and all(p.is_file() for p in files.values())
    raw = mne.io.read_raw(args.input, preload=not reuse)
    opm = None
    if "MEGFlow-OPM-v1:" in (raw.info.get("description") or ""):
        from tools.opm.model import check_exclusions, load_opm_model
        opm = load_opm_model(args.input, raw)
        if reuse or "bad_channels" in manual:
            check_exclusions(raw, read_bad_channels_file(output_bad_channels_file))
    if opm is not None:
        if config.get("interpolate_bads"):
            raise ValueError("OPM projection requires retaining bad channels. "
                             "Set artifacts.interpolate_bads=false.")
        qc.metadata["opm"] = {key: opm["qc"][key] for key in ("id", "method", "rank", "bad_channels")}
    if reuse:
        logger.info(f"The file {output_bad_segments_file}/{output_bad_channels_file} already exists, and the data will not be overwritten.")
        ensure_artifact_mask_heatmap(
            input_file=args.input,
            bad_channels_file=output_bad_channels_file,
            bad_segments_file=output_bad_segments_file,
            heatmap_output=heatmap_img_out,
            force=True,
        )
    else:
        artifact_vendor = infer_artifact_vendor(raw, config.get('meg_vendor', 'auto'))
        if artifact_vendor:
            logger.info("Resolved MEG artifact vendor for plots: %s", artifact_vendor)
        else:
            logger.warning("Could not infer MEG artifact vendor; using generic MNE scaling for plots.")

        bad_channel_sources = {}
        if opm is not None:
            pre = opm["qc"]["bad_channels"]
            for key, source in (("existing", "Input FIF"), ("known", "OPM known"),
                                ("flat", "OPM flat"), ("gesd", "OPM G-ESD")):
                _record_bad_channel_sources(bad_channel_sources, pre[key], source)
        else:
            _record_bad_channel_sources(bad_channel_sources, raw.info.get("bads", []), "Pre-existing raw.info['bads']")

        # Detect bad channels
        bad_channels, bad_channel_sources = find_bad_channels(
            raw,
            config.get('find_bad_channels', {}),
            return_sources=True,
            source_map=bad_channel_sources,
            qc=qc,
        )
        raw.info['bads'].extend(bad_channels)
        current_bad_channels = set(raw.info['bads'])
        raw.info['bads'] = sorted(current_bad_channels)
        logger.info(f"raw.info['bads']:{raw.info['bads']}")

        # Detect bad segments
        if "bad_channels" in manual:
            raw.info["bads"] = read_bad_channels_file(output_bad_channels_file)
        raw = find_bad_segments(raw, config.get('find_bad_segments', {}), qc=qc)

        deep_config = config.get("deepreject") or {}
        if opm is not None and opm["qc"]["bad_channels"]["excluded"]:
            deep_config = dict(deep_config, pick_meg_only=True, pick_exclude_marked_bads=True)
            config = dict(config, deepreject=deep_config)
        if deep_config.get("enabled", False):
            deep_policy = deep_config.get("on_error", "warn")
            qc._strict(deep_policy)
            try:
                deep_bad_channels, deep_annots, _ = run_deepreject_detection(
                    raw=raw,
                    input_path=args.input,
                    config=config,
                    output_dir=args.output,
                )
                _record_bad_channel_sources(bad_channel_sources, deep_bad_channels, "DeepReject BadChnNet")
                if len(deep_annots):
                    raw.set_annotations(_merge_annotations(standalone_annotations(raw), deep_annots))
                if "bad_channels" not in manual:
                    raw.info["bads"] = sorted(set(raw.info["bads"]) | set(deep_bad_channels))
                qc.result("deepreject", len(deep_bad_channels) + len(deep_annots))
            except Exception as exc:
                qc.failure("deepreject", exc, policy=deep_policy)
        else:
            qc.skipped("deepreject")

        if not os.path.exists(f"{args.output}"):
            os.makedirs(f"{args.output}")

        # Save results
        if "bad_segments" in manual:
            raw.set_annotations(mne.read_annotations(output_bad_segments_file))
        else:
            save_bad_segments(standalone_annotations(raw), output_bad_segments_file)
        logger.info(f"raw.annotations[bad segments]:{raw.annotations}")

        interpolated_bads = False
        if config.get('interpolate_bads', False) and raw.info['bads']:
            logger.info(f"Interpolating bad channels: {raw.info['bads']}")
            raw.interpolate_bads(reset_bads=True)
            interpolated_bads = True
            logger.info("Bad channels were interpolated and reset in raw.info['bads'].")

        bad_channels = list(raw.info['bads'])
        if "bad_channels" not in manual:
            with open(output_bad_channels_file, 'w') as f:
                for bad_channel in bad_channels:
                    f.write(f"{bad_channel}\n")
        else:
            bad_channels = read_bad_channels_file(output_bad_channels_file)
            _record_bad_channel_sources(bad_channel_sources, bad_channels, "Preserved manual or legacy list")
        for key, path in files.items():
            if key not in manual:
                generated[key] = file_digest(path)
        qc.save()
        with open(output_bad_channel_description_file, "w", encoding="utf-8") as f:
            json.dump(
                _bad_channel_description_payload(bad_channels, bad_channel_sources),
                f,
                ensure_ascii=False,
                indent=2,
            )

        if (args.annot and (raw.info['bads'] or raw.annotations)) or interpolated_bads:
            logger.info(f"Adding artifact information into {args.input}")
            raw.save(f"{args.input}", overwrite=True)

        ensure_artifact_mask_heatmap(
            input_file=args.input,
            bad_channels_file=output_bad_channels_file,
            bad_segments_file=output_bad_segments_file,
            heatmap_output=heatmap_img_out,
            force=True,
        )

        if artifact_images_enabled:
            # Generate detailed artifacts check images.
            device_type = artifact_vendor
            seg_fname_img_out = Path(f"{check_imgs_output_dir}/waveform/chn.#/seg_$.jpg")
            seg_fname_chn_out = Path(f"{check_imgs_output_dir}/waveform/channels.jl")
            summary_fname_img_out = Path(f"{check_imgs_output_dir}/overview/chn.#/seg_$.jpg")
            summary_fname_chn_out = Path(f"{check_imgs_output_dir}/overview/channels.jl")

            try:
                logger.info("Generating summary anv waveform...")
                # plot segments
                plot_snippets(
                    fname_fif=args.input,
                    fname_bad_chn=output_bad_channels_file,
                    fname_bad_seg=output_bad_segments_file,
                    fname_img_out=seg_fname_img_out,
                    fname_chn_out=seg_fname_chn_out,
                    device_type=device_type,
                    segment_type="segment",
                    n_chans=30,
                    duration=60,
                    n_jobs=artifact_image_n_jobs,
                )

                # plot summary
                plot_snippets(
                    fname_fif=args.input,
                    fname_bad_chn=output_bad_channels_file,
                    fname_bad_seg=output_bad_segments_file,
                    fname_img_out=summary_fname_img_out,
                    fname_chn_out=summary_fname_chn_out,
                    device_type=device_type,
                    segment_type="summary",
                    duration=200,
                    n_jobs=artifact_image_n_jobs,
                )
            except Exception as e:
                logger.error(e)



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Artifact Detection for MEG Data")
    parser.add_argument("--input", required=True, help="Path to input MEG data file")
    parser.add_argument("--output", required=True, default='.', help="Output directory for results")
    parser.add_argument("--annot", action="store_true", help="Enable annotation saving with MEG raw data")
    parser.add_argument("--refresh-existing", action="store_true",
                        help="Refresh generated outputs only; preserve edited or untracked sidecars.")
    parser.add_argument('--config', type=str, default="{}", help='Path to the YAML configuration file')

    args = parser.parse_args()

    # debug
    # args.config =  """
    #     find_bad_channels:
    #         pyprep:
    #             deviation:
    #                 deviation_threshold: 5.0
    #             snr: {}
    #             nan_flat: {}
    #         psd:
    #             std_multiplier: 6
    #         osl:
    #             ref_meg: auto
    #             significance_level: 0.05
    #
    #     find_bad_segments:
    #         osl:
    #             segment_len: 1000 # detect_badsegments
    #         mne:
    #             annotate_muscle_zscore:
    #                 ch_type: mag
    #                 threshold: 12
    #
    #     artifact_images_enabled: true
    #     meg_vendor: auto # auto, 'ctf', 'elekta', '4d', 'kit', 'opm', ''
    # """

    main(args)
