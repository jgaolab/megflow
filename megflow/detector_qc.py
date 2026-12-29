"""Per-recording detector outcomes and durable QC sidecars."""
import hashlib
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2, allow_nan=False)
        tmp.write("\n")
    os.replace(tmp.name, path)


def read_json(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


class DetectorFailure(RuntimeError):
    """A detector failed under a strict policy."""


class DetectorQC:
    """One outcome per detector/sensor. Skipped detectors never count as clean."""

    def __init__(self, policy="warn", path=None):
        self.strict = self._strict(policy)
        self.path = path
        self.rows = {}
        self.metadata = {}

    @staticmethod
    def _strict(policy):
        if policy not in ("strict", "raise", "error", "fail", "warn"):
            raise ValueError(f"Invalid detector on_error: {policy!r}; use strict or warn")
        return policy != "warn"

    def skipped(self, key, reason="disabled"):
        self.rows[key] = {"status": "skipped", "reason": reason}

    def result(self, key, count):
        self.rows[key] = {"status": "detected" if count else "clean", "count": int(count)}

    def failure(self, key, exc, *, policy="warn"):
        self.rows[key] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        logging.error("Detector %s failed: %s", key, exc)
        if self.strict or self._strict(policy):
            self.save(aborted=True)
            raise DetectorFailure(f"Detector {key} failed: {exc}") from exc

    def run(self, key, function, *, count=len, policy="warn"):
        self._strict(policy)
        try:
            value = function()
            self.result(key, count(value))
            return value
        except Exception as exc:
            self.failure(key, exc, policy=policy)
            return None

    def save(self, **extra):
        states = {row["status"] for row in self.rows.values()}
        successful = bool(states & {"clean", "detected"})
        if "failed" in states:
            status = "partial_failure" if successful else "failed"
        elif successful:
            status = "detected" if "detected" in states else "clean"
        else:
            status = "skipped"
        payload = dict(self.metadata, **extra, status=status, detectors=self.rows,
                       policy="strict" if self.strict else "warn")
        if self.path:
            write_json(self.path, payload)
        return payload


def check_fit(ica_path, channels=None, segments=None):
    """Legacy external fits have no metadata. Never use a known failed/stale fit."""
    path = Path(ica_path)
    fit = read_json(path.parent / "ica_fit.json")
    if fit and (fit.get("status") != "converged" or fit.get("model_sha256") != file_digest(path)):
        raise RuntimeError("ICA model is failed, incomplete or stale. Refit ICA before classification or cleaning.")
    if fit and channels and segments:
        if (file_digest(channels) != fit["bad_channels_sha256"] or
                file_digest(segments) != fit["bad_segments_sha256"]):
            raise RuntimeError("ICA sidecars changed. Refit with --refit before classification or cleaning.")
    return fit
