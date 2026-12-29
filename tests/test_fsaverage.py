"""Host-portable FreeSurfer templates, without running a reconstruction."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PREPARE = ROOT / "megflow" / "prepare_fsaverage.py"
FILES = ("surf/lh.white", "surf/rh.white", "mri/T1.mgz",
         "label/lh.entorhinal_exvivo.thresh.label")


class FsaverageTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        base = Path(work.name)
        self.source = base / "installation" / "subjects" / "fsaverage"
        self.output = base / "subjects with spaces"
        self.output.mkdir()
        self.template = self.output / "fsaverage"
        self.env = dict(os.environ, FREESURFER_HOME=str(self.source.parent.parent))
        self.command = [sys.executable, str(PREPARE), str(self.output)]
        for name in FILES:
            target = self.source / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(name)

    def prepare(self, success=True):
        result = subprocess.run(self.command, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stderr

    def test_recon_all_link_remains_readable_outside_container(self):
        self.template.symlink_to(self.source, target_is_directory=True)
        subject = self.output / "sub-01"
        subject.mkdir()
        self.prepare()
        self.source.rename(self.source.with_name("unmounted"))
        self.assertFalse(self.template.is_symlink())
        for name in FILES:
            self.assertEqual((self.template / name).read_text(), name)
        self.assertTrue(subject.is_dir())

    def test_dangling_docker_link_and_repeated_use(self):
        self.template.symlink_to("/opt/freesurfer/subjects/fsaverage")
        self.prepare()
        self.assertFalse(self.template.is_symlink())
        saved = self.template / "surf/lh.white"
        saved.write_text("local edit")
        self.prepare()
        self.assertEqual(saved.read_text(), "local edit")

    def test_failed_copy_preserves_original_link(self):
        self.template.symlink_to(self.source)
        (self.source / "unreadable").symlink_to("missing")
        self.prepare(success=False)
        self.assertEqual(os.readlink(self.template), str(self.source))
        self.assertFalse(list(self.output.glob(".fsaverage-*")))

    def test_preserve_custom_template_or_conflict(self):
        custom = self.output / "custom"
        for name in FILES:
            target = custom / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        self.template.symlink_to("custom", target_is_directory=True)
        self.prepare()
        self.assertEqual(os.readlink(self.template), "custom")
        self.template.unlink()
        self.template.write_text("do not overwrite")
        self.assertIn("fsaverage", self.prepare(success=False))
        self.assertEqual(self.template.read_text(), "do not overwrite")

    def test_concurrent_subjects_share_one_copy(self):
        jobs = [subprocess.Popen(self.command, env=self.env) for _ in range(4)]
        self.assertEqual([p.wait(timeout=30) for p in jobs], [0] * 4)
        self.assertFalse(self.template.is_symlink())
        self.assertTrue(all((self.template / f).is_file() for f in FILES))
        self.assertFalse(list(self.output.glob(".fsaverage-*")))

    def test_deepprep_source_and_existing_directory(self):
        self.env["FREESURFER_HOME"] = str(self.output / "not-installed")
        self.command.extend(["--source", str(self.source)])
        self.prepare()
        self.assertEqual((self.template / "mri/T1.mgz").read_text(), "mri/T1.mgz")
        (self.template / "local").touch()
        self.prepare()
        self.assertTrue((self.template / "local").is_file())

    def test_pipeline_prepares_template_for_both_export_paths(self):
        pipeline = (ROOT / "nextflow" / "megflow.nf").read_text()
        for name in ("run_freesurfer", "run_deepprep"):
            body = pipeline.split("process " + name + " {")[1].split("stub:")[0]
            self.assertIn("prepare_fsaverage.py", body)
            self.assertIn("fs_subjects_dir", body)
            if name == "run_freesurfer":
                self.assertLess(body.index("prepare_fsaverage.py"), body.index("recon-all -sd"))
            else:
                self.assertNotIn('cp -rf "${output_dir}/Recon/"*', body)
