"""Convert between MNE Raw annotations and standalone bad-segment files."""

from pathlib import Path


def sidecar_offset(first_time, orig_time):
    """Offset from recording-relative seconds to standalone MNE onsets."""
    return float(first_time) if orig_time is not None else 0.0


def standalone_annotations(raw):
    """Return a copy suitable for merging, saving or passing to set_annotations."""
    annotations = raw.annotations.copy()
    # MNE adds first_time on attachment only when orig_time is absent.
    if annotations.orig_time is None:
        annotations.onset -= raw.first_time
    return annotations


def save_bad_segments(annotations, path):
    """Write standalone annotations with a round-trippable MNE TXT timestamp."""
    annotations.save(path, overwrite=True)
    origin = annotations.orig_time
    if origin is not None and origin.microsecond == 0:
        # MNE 1.8 omits zero microseconds on write but requires them on read.
        path = Path(path)
        header = f"# orig_time : {origin.replace(tzinfo=None)}"
        text = path.read_text(encoding="utf-8")
        if header + "\n" in text:
            path.write_text(text.replace(header + "\n", header + ".000000\n", 1), encoding="utf-8")
