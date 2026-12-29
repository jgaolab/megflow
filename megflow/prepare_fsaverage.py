"""Publish one portable fsaverage template per FreeSurfer subjects directory."""
import argparse
import fcntl
import os
from pathlib import Path
import shutil
import tempfile


def prepare_fsaverage(subjects_dir, source=None):
    subjects_dir = Path(subjects_dir).absolute()
    subjects_dir.mkdir(parents=True, exist_ok=True)
    dest = subjects_dir / "fsaverage"
    home = os.environ.get("FREESURFER_HOME")
    if not home:
        recon = shutil.which("recon-all")
        home = Path(recon).resolve().parents[1] if recon else Path("/opt/freesurfer")
    installed = Path(home) / "subjects/fsaverage"
    source = Path(source) if source else installed
    # recon-all may delete an existing template if this marker is missing.
    marker = "label/lh.entorhinal_exvivo.thresh.label"
    managed = {installed, Path("/opt/freesurfer/subjects/fsaverage"), source}

    # Lock the shared output directory, not a subject-specific work directory.
    with (subjects_dir / ".megflow-fsaverage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        replace_link = dest.is_symlink() and Path(os.readlink(dest)) in managed
        if not replace_link and (dest.exists() or dest.is_symlink()):
            if not dest.is_dir() or ((installed / marker).is_file() and not (dest / marker).is_file()):
                raise RuntimeError(f"Refusing to replace an incomplete or custom fsaverage: {dest}")
            return
        if not source.is_dir():
            raise FileNotFoundError(f"Missing fsaverage template: {source}. Check FREESURFER_HOME.")
        if source.resolve() in subjects_dir.resolve().parents or source.resolve() == subjects_dir.resolve():
            raise ValueError("Cannot copy fsaverage inside itself")

        # Stage on the destination filesystem. Never expose a partially copied tree.
        with tempfile.TemporaryDirectory(prefix=".fsaverage-", dir=subjects_dir) as tmp:
            ready = Path(tmp) / "ready"
            shutil.copytree(source, ready, symlinks=False)
            required = ["surf/lh.white", "surf/rh.white", "mri/T1.mgz"]
            if (installed / marker).is_file():
                required.append(marker)
            for name in required:
                if not (ready / name).is_file():
                    raise RuntimeError(f"Incomplete fsaverage template: missing {source / name}")
            old_link = Path(tmp) / "previous"
            if replace_link:
                dest.rename(old_link)
            try:
                ready.rename(dest)
            except OSError:
                if replace_link:
                    old_link.rename(dest)
                raise
            print(f"Installed portable fsaverage: {dest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("subjects_dir", type=Path)
    parser.add_argument("--source", type=Path, help="DeepPrep Recon/fsaverage directory")
    args = parser.parse_args()
    prepare_fsaverage(args.subjects_dir, args.source)
