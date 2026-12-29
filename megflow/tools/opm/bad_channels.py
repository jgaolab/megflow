"""Pre-projection, per-axis OPM screening. See OSL-Dynamics meeg.preproc."""
import numpy as np
from scipy.stats import t


def _gesd(values, alpha):
    """Rosner two-sided ESD, with the demo's floor(n/10) and ddof=0."""
    remaining = np.arange(len(values))
    removed = []
    count = 0
    for _ in range(len(values) // 10):
        x = values[remaining]
        sigma = x.std()
        if not sigma:
            break
        delta = np.abs(x - x.mean())
        j = delta.argmax()
        m = len(x)
        crit = t.ppf(1 - alpha / (2 * m), m - 2)
        removed.append(remaining[j])
        remaining = np.delete(remaining, j)
        if delta[j] / sigma > (m - 1) * crit / np.sqrt(m * (m - 2 + crit**2)):
            count = len(removed)
    return removed[:count]


def _groups(raw, picks, options):
    mode = options.get("group_by", "all")
    explicit = options.get("axis_groups")
    count = options.get("axis_count")
    if mode == "all" and explicit is None and count is None:
        return [picks]
    if mode != "axis":
        raise ValueError("Set group_by to 'all' or 'axis'; axis options require 'axis'.")
    if explicit is not None:
        if (count is not None or not isinstance(explicit, list) or len(explicit) not in (2, 3)
                or not all(isinstance(g, list) and g for g in explicit)):
            raise ValueError("Provide two or three axis_groups instead of axis_count.")
        lookup = {raw.ch_names[i]: i for i in picks}
        if sorted(name for g in explicit for name in g) != sorted(lookup):
            raise ValueError("axis_groups must cover every picked OPM channel exactly once.")
        return [[lookup[name] for name in g] for g in explicit]
    if type(count) is not int or count not in (2, 3) or len(picks) % count:
        raise ValueError("Interleaved OPM grouping requires complete sets of axis_count=2 or 3.")
    loc = np.array([raw.info["chs"][i]["loc"] for i in picks]).reshape(-1, count, 12)
    axis_vectors = loc[:, :, 9:]
    if (not np.allclose(loc[:, :, :3], loc[:, :1, :3], rtol=0, atol=1e-6)
            or not np.allclose(axis_vectors @ axis_vectors.transpose(0, 2, 1),
                               np.eye(count), atol=1e-3)):
        raise ValueError("Expected interleaved, co-located, orthogonal OPM axes; "
                         "supply axis_groups by name for other layouts.")
    return [picks[j::count] for j in range(count)]


def detect_pre_bads(raw, picks, options):
    """Merge existing, known, flat and log-standard-deviation outliers by name."""
    names = raw.ch_names
    groups = _groups(raw, picks, options)
    alpha = options.get("significance_level", .05)
    threshold = options.get("flat_threshold_ft", 0.)
    known = options.get("known", [])
    if not isinstance(known, list) or not set(known) <= {names[i] for i in picks}:
        raise ValueError("known must be a list of picked OPM channel names.")
    before = list(raw.info["bads"])
    excluded = set(before) | set(known)
    flat, gesd, reports = [], [], []
    for group in groups:
        usable, metrics = [], []
        for i in group:
            if names[i] in excluded:
                continue
            samples = raw._data[i]
            if not np.isfinite(samples).all():
                raise ValueError(f"Non-finite samples in OPM channel {names[i]}.")
            std = float(np.std(samples))
            if std <= threshold * 1e-15:
                flat.append(names[i])
            else:
                usable.append(names[i])
                metrics.append(np.log10(std))
        hits = []
        if len(metrics) < 10:
            status = "too_small"
        elif np.ptp(metrics) == 0:
            status = "zero_variance"
        else:
            hits = [usable[i] for i in _gesd(np.asarray(metrics), alpha)]
            status = "detected" if hits else "clean"
        gesd.extend(hits)
        reports.append(dict(status=status, tested_channels=usable, outliers=hits))
    excluded.update(flat + gesd)
    raw.info["bads"] = [name for name in names if name in excluded]
    return dict(existing=before, known=known, flat=flat, gesd=gesd, groups=reports,
                excluded=[names[i] for i in picks if names[i] in excluded],
                group_by=options.get("group_by", "all"), significance_level=alpha,
                flat_threshold_ft=threshold)
