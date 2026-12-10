"""El layout de Binaural: repos de producto como submódulos, bases 19.0 / maintenance-19.0 y docker-odoo."""
import tempfile
import unittest
from pathlib import Path

from tests.helpers import MANIFEST, git, guardian

import ws as W  # noqa: E402


class BinauralLayout:
    """src/custom/general-19/binaural (repo ensamblador) con odoo-venezuela como submódulo.

    odoo-venezuela tiene 19.0, maintenance-19.0 (divergida) y 20.0 (por delante)."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "binaural"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "19.0")
        self.sub = self.root / "odoo-venezuela"
        (self.root / ".git/modules").mkdir(parents=True)
        git(self.root, "init", "-q", "-b", "19.0", f"--separate-git-dir={self.root / '.git/modules/odoo-venezuela'}",
            str(self.sub))
        self.write("l10n_ve_x/__manifest__.py", MANIFEST % ("l10n_ve_x", "[]"))
        self.write("l10n_ve_x/models/m.py", "from odoo import models\n")
        self.commit("base 19.0")
        git(self.sub, "branch", "maintenance-19.0")
        git(self.sub, "checkout", "-q", "maintenance-19.0")
        self.write("l10n_ve_x/models/fix.py", "x = 1\n")
        self.commit("fix en mantenimiento")
        git(self.sub, "checkout", "-q", "19.0")
        git(self.sub, "checkout", "-q", "-b", "20.0")
        for i in range(3):
            self.write(f"l10n_ve_x/models/v20_{i}.py", "x = 2\n")
            self.commit(f"20.0 {i}")
        git(self.sub, "checkout", "-q", "19.0")

    def write(self, rel, text):
        p = self.sub / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, msg):
        git(self.sub, "add", "-A")
        git(self.sub, "commit", "-q", "-m", msg)

    def cleanup(self):
        self._tmp.cleanup()


class SubmoduleTests(unittest.TestCase):
    def setUp(self):
        self.b = BinauralLayout()
        self.addCleanup(self.b.cleanup)

    def test_submodule_is_a_clone_not_a_worktree(self):
        ws = W.Workspace(self.b.root)
        self.assertEqual([p.name for p in ws.clones()], ["odoo-venezuela"])
        self.assertEqual(ws.worktrees(), [])
        self.assertEqual(ws.clone_of(self.b.sub), self.b.sub)
        self.assertTrue(ws.is_protected(self.b.sub))

    def test_task_branch_from_19_compares_against_19_not_20_nor_maintenance(self):
        git(self.b.sub, "checkout", "-q", "-b", "19.0_feat-ta_80001_x")
        self.b.write("l10n_ve_x/models/feat.py", "y = 1\n")
        self.b.commit("feat")
        self.assertEqual(W.Workspace(self.b.root).base_branch(self.b.sub), "19.0")

    def test_ticket_branch_from_maintenance_compares_against_maintenance(self):
        git(self.b.sub, "checkout", "-q", "maintenance-19.0")
        git(self.b.sub, "checkout", "-q", "-b", "maint_19.0.1-ti_16001_x")
        self.b.write("l10n_ve_x/models/fix2.py", "z = 1\n")
        self.b.commit("fix")
        self.assertEqual(W.Workspace(self.b.root).base_branch(self.b.sub), "maintenance-19.0")

    def test_report_runs_on_a_submodule(self):
        git(self.b.sub, "checkout", "-q", "-b", "19.0_fix-ti_16002_x")
        self.b.write("l10n_ve_x/models/m.py", "from odoo import models\n# cambio\n")
        self.b.commit("[FIX] x #16002")
        out = guardian(self.b.root, "--no-container").stdout
        self.assertIn("Expediente: `odoo-venezuela`", out)

    def test_hooks_go_to_the_submodule_git_dir(self):
        guardian(self.b.root, "hooks")
        hook = self.b.root / ".git/modules/odoo-venezuela/hooks/post-merge"
        self.assertTrue(hook.exists())
        self.assertIn("guardian.py", hook.read_text())


    def test_explicit_range_measures_from_its_head_not_from_the_submodule_head(self):
        # el submódulo sigue en 19.0 (anclado); el PR sale de maintenance-19.0 y solo existe como ref
        git(self.b.sub, "checkout", "-q", "maintenance-19.0")
        git(self.b.sub, "checkout", "-q", "-b", "pr")
        self.b.write("l10n_ve_x/models/fix3.py", "w = 1\n")
        self.b.commit("[FIX] y #16003")
        git(self.b.sub, "update-ref", "refs/guardian/pr", "HEAD")
        git(self.b.sub, "checkout", "-q", "19.0")
        mb = git(self.b.sub, "merge-base", "maintenance-19.0", "refs/guardian/pr").stdout.strip()
        out = guardian(self.b.sub, "report", f"{mb}..refs/guardian/pr", "--no-container").stdout
        self.assertIn("Expediente: `odoo-venezuela`", out)
        meta = (self.b.root / ".guardian/meta.json").read_text()
        self.assertIn('"rama": "maintenance-19.0"', meta)

    def test_base_flag_wins(self):
        guardian(self.b.sub, "sync", "--base", "origin/20.0")
        self.assertIn('"rama": "20.0"', (self.b.root / ".guardian/meta.json").read_text())

class ContainerPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.src = Path(self._tmp.name) / "docker-odoo" / "src"
        self.root = self.src / "custom" / "general-19" / "binaural"
        self.root.mkdir(parents=True)
        self.ws = W.Workspace(self.root)
        self.ws.container = "odoo-general19"
        self.ws._inspect_cache = {"odoo-general19": {
            "mounts": [{"Source": "/var/lib/docker/volumes/x/_data", "Destination": "/usr/lib"},
                       {"Source": str(self.src), "Destination": "/home/odoo/src"}],
            "wd": "/home/odoo",
            "env": {"INSTANCE_ADDONS": "src/enterprise-19,src/custom/general-19/binaural/odoo-venezuela,"
                                       "src/custom/general-19/binaural"}}}

    def test_root_is_mapped_through_the_mount(self):
        self.assertEqual(self.ws.container_src(), "/home/odoo/src/custom/general-19/binaural")

    def test_enterprise_comes_from_instance_addons(self):
        self.assertEqual(self.ws.extra_addons(), ["/home/odoo/src/enterprise-19"])

    def test_conf_wins(self):
        self.ws.store.mkdir()
        (self.ws.store / "conf.json").write_text('{"container_src": "/x", "extra_addons": []}')
        self.assertEqual(self.ws.container_src(), "/x")
        self.assertEqual(self.ws.extra_addons(), [])

    def test_without_container_keeps_the_old_default(self):
        ws = W.Workspace(self.root)
        self.assertEqual(ws.container_src(), "/home/odoo/src")
        self.assertEqual(ws.extra_addons(), [])


if __name__ == "__main__":
    unittest.main()
