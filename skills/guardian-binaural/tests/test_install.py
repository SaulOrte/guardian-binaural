"""El instalador no toca el HOME real: se prueba con un HOME temporal."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import helpers

INSTALL = helpers.SCRIPTS.parent.parent.parent / "install.sh"


def sh(*args, home, cwd=None):
    env = {**os.environ, "HOME": home}
    return subprocess.run([str(INSTALL), *args], capture_output=True, text=True, env=env, cwd=cwd)


class InstallTests(unittest.TestCase):
    def test_symlink_install_then_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as home:
            r = sh(home=home)
            self.assertEqual(r.returncode, 0, r.stderr)
            target = Path(home) / ".claude/skills/guardian-binaural"
            self.assertTrue(target.is_symlink())
            self.assertTrue((target / "SKILL.md").exists())
            again = sh(home=home)
            self.assertEqual(again.returncode, 1)
            self.assertIn("no se sobrescribe", again.stderr)

    def test_project_copy_install(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as proj:
            r = sh("--project", proj, "--copy", home=home)
            self.assertEqual(r.returncode, 0, r.stderr)
            target = Path(proj) / ".claude/skills/guardian-binaural"
            self.assertTrue(target.is_dir() and not target.is_symlink())
            self.assertTrue((target / "scripts/guardian.py").exists())
            self.assertFalse((Path(home) / ".claude").exists())  # el HOME no se toca

    def test_unknown_option_fails(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(sh("--nope", home=home).returncode, 1)


if __name__ == "__main__":
    unittest.main()
