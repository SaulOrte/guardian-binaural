"""Extremo a extremo: la herramienta sobre un espacio de trabajo sintético con varios repos."""
import json
import os
import sys
import unittest

from tests import helpers
from tests.helpers import BASE, FakeWorkspace, git, guardian

import guardian as G  # noqa: E402
import ws as W  # noqa: E402


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)

    def test_root_is_parent_of_repo_or_cwd(self):
        self.assertEqual(W.find_root(start=self.w.core), self.w.root.resolve())
        self.assertEqual(W.find_root(start=self.w.core / "base_mod"), self.w.root.resolve())
        self.assertEqual(W.find_root(start=self.w.root), self.w.root.resolve())

    def test_root_found_even_when_src_is_inside_an_outer_git_repo(self):
        git(self.w.root.parent, "init", "-q")  # el proyecto completo es otro repo que contiene src/
        self.assertEqual(W.find_root(start=self.w.root), self.w.root.resolve())
        self.assertEqual(W.find_root(start=self.w.core / "base_mod"), self.w.root.resolve())
        ws = W.Workspace(self.w.root)
        self.assertEqual(ws.focus(self.w.root), None)
        self.assertEqual(ws.focus(self.w.ext / "child_mod"), self.w.ext.resolve())
        self.w.branch(self.w.ext, "fix-ti_30001-x")
        self.w.write(self.w.ext, "child_mod/models/move.py", helpers.CHILD_MODEL.replace("return 2", "return 3"))
        self.w.commit(self.w.ext, "[FIX] x #30001")
        out = guardian(self.w.root, "--no-container").stdout  # desde la raíz, con repo exterior
        self.assertIn("Expediente: `ext_repo`", out)

    def test_clones_worktrees_bases_and_protection(self):
        wt = self.w.worktree(self.w.ext, "wt-x", "feat")
        ws = W.Workspace(self.w.root)
        self.assertEqual([p.name for p in ws.clones()], ["core_repo", "ext_repo", "vendor_repo"])
        self.assertEqual([p.name for p in ws.worktrees()], ["wt-x"])
        self.assertEqual(ws.clone_of(wt).name, "ext_repo")
        self.assertEqual(ws.base_branch(self.w.core), BASE)
        self.assertEqual(ws.base_branch(self.w.vendor), "19.0")
        self.assertTrue(ws.is_protected(self.w.core))
        self.assertFalse(ws.is_protected(self.w.vendor))

    def test_highest_maintenance_branch_wins(self):
        git(self.w.core, "branch", "maintenance-20.0")
        git(self.w.core, "branch", "maintenance-18.0")
        self.assertEqual(W.Workspace(self.w.root).base_branch(self.w.core), "maintenance-20.0")

    def test_config_overrides_base(self):
        ws = W.Workspace(self.w.root)
        ws.store.mkdir()
        (ws.store / "conf.json").write_text(json.dumps({"bases": {"core_repo": "foo"}}))
        self.assertEqual(ws.base_branch(self.w.core), "foo")

    def test_read_many_handles_missing_and_utf8(self):
        self.w.write(self.w.core, "u.txt", "ñandú ✓\n")
        self.w.commit(self.w.core, "u")
        res = W.read_many(self.w.core, "HEAD", ["u.txt", "no/existe.txt"])
        self.assertEqual(res["u.txt"], "ñandú ✓\n")
        self.assertIsNone(res["no/existe.txt"])


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)
        self.store = self.w.root / ".guardian"

    def sync(self, *a):
        return guardian(self.w.root, "sync", *a).stdout

    def test_store_lives_at_root_outside_every_repo(self):
        self.sync("--force")
        self.assertTrue((self.store / "meta.json").exists())
        for repo in (self.w.core, self.w.ext, self.w.vendor):
            self.assertEqual(git(repo, "status", "--porcelain").stdout, "")
            self.assertFalse((repo / ".guardian").exists())

    def test_invariants_cross_repos_and_external_repo_only_for_inheritance(self):
        self.sync("--force")
        invs = json.loads((self.store / "invariants.json").read_text())
        base = json.loads((self.store / "baseline.json").read_text())
        self.assertEqual({i["origen"] for i in invs}, {"codigo", "spec"})
        ids = {i["id"] for i in invs}
        self.assertIn("CODE:base_mod:x.move:constrains:_check_positive", ids)
        self.assertIn("CODE:x.move._do_thing:cadena", ids)  # cadena entre repos distintos
        self.assertEqual(base["modulos"]["ent_mod"]["repo"], "vendor_repo")  # solo manifest
        self.assertEqual(base["modulos"]["child_mod"]["repo"], "ext_repo")
        self.assertFalse(any(i["id"].startswith("CODE:ent_mod") for i in invs))

    def test_baseline_has_purpose_graph_and_defaults(self):
        self.sync("--force")
        b = json.loads((self.store / "baseline.json").read_text())
        self.assertEqual(b["campos"]["x.move.field:tolerance"]["default"], 0.03)
        self.assertIn("Total del documento", b["intencion"]["x.move._compute_total"]["base_mod"]["doc"])
        self.assertIn("x.move.field:foreign_total", b["grafo"]["x.move.field:amount_total"])

    def test_regenerates_only_when_a_base_advances(self):
        self.assertIn("línea base", self.sync())
        self.assertEqual(self.sync().strip(), "")
        self.w.write(self.w.ext, "child_mod/models/x.py", "from odoo import models\n")
        self.w.commit(self.w.ext, "avanza la base de ext")
        self.assertIn("línea base", self.sync())

    def test_baseline_is_base_branch_not_working_tree(self):
        self.w.branch(self.w.core, "fix-ti_16743-x")
        self.w.write(self.w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("def _prepare", "def _otro"))
        self.w.commit(self.w.core, "[FIX] x #16743")
        self.sync("--force")
        b = json.loads((self.store / "baseline.json").read_text())
        self.assertIn("x.move._prepare", b["miembros"])
        self.assertNotIn("x.move._otro", b["miembros"])

    def test_worktrees_are_not_indexed_as_duplicates(self):
        self.w.worktree(self.w.ext, "wt-x", "feat")
        self.sync("--force")
        base = json.loads((self.store / "baseline.json").read_text())
        self.assertEqual(set(base["repos"]), {"core_repo", "ext_repo", "vendor_repo"})

    def test_origin_fetch_and_offline_fallback(self):
        w = FakeWorkspace(with_origin=True)
        self.addCleanup(w.cleanup)
        out = guardian(w.root, "sync", "--force").stdout
        self.assertNotIn("SIN RED: core_repo", out)
        git(w.core, "remote", "set-url", "origin", "/no/existe")
        out2 = guardian(w.root, "sync", "--force").stdout
        self.assertIn("SIN RED", out2)
        self.assertIn("core_repo", out2)

    def test_hooks_skip_git_folders_that_are_not_odoo_repos(self):
        other = self.w.root / "tools_repo"
        other.mkdir()
        git(other, "init", "-q")
        out = guardian(self.w.root, "hooks").stdout
        self.assertIn("omitido (no tiene módulos Odoo): tools_repo", out)
        self.assertFalse((other / ".git/hooks/post-merge").exists())
        self.assertTrue((self.w.core / ".git/hooks/post-merge").exists())

    def test_hooks_in_every_clone_with_absolute_paths_keep_foreign(self):
        hooks = self.w.ext / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "post-checkout").write_text("#!/bin/sh\necho ajeno\n")
        out = guardian(self.w.root, "hooks").stdout
        for repo in (self.w.core, self.w.ext, self.w.vendor):
            self.assertIn(str(helpers.SCRIPTS / "guardian.py"), (repo / ".git/hooks/post-merge").read_text())
        self.assertIn(str(self.w.root.resolve()), (self.w.core / ".git/hooks/post-merge").read_text())
        self.assertEqual((hooks / "post-checkout").read_text(), "#!/bin/sh\necho ajeno\n")
        self.assertIn("ya existe", out)


class ReportTests(unittest.TestCase):
    """PR en ext_repo que rompe super(), añade override nuevo sin super y toca invariants/."""

    @classmethod
    def setUpClass(cls):
        cls.w = FakeWorkspace()
        w = cls.w
        w.branch(w.ext, "fix-ti_16743-demo")
        w.write(w.ext, "child_mod/models/move.py",
                helpers.CHILD_MODEL.replace("        super()._compute_total()", "        pass"))
        w.write(w.ext, "new_mod/__manifest__.py", helpers.MANIFEST % ("new_mod", '["child_mod"]'))
        w.write(w.ext, "new_mod/models/move.py",
                "from odoo import models\n\n\nclass N(models.Model):\n    _inherit = 'x.move'\n\n"
                "    def _prepare(self):\n        return {'a': 1}\n\n    def _propio(self):\n        return 1\n")
        w.write(w.ext, "invariants/mia.yml", "invariantes: []\n")
        w.commit(w.ext, "[FIX] child_mod: #16743 demo")
        cls.report = guardian(w.root, "--no-container").stdout  # desde la raíz: detecta ext_repo solo

    @classmethod
    def tearDownClass(cls):
        cls.w.cleanup()

    def test_only_repos_with_changes_are_reported(self):
        self.assertIn("Expediente: `ext_repo`", self.report)
        self.assertNotIn("Expediente: `core_repo`", self.report)

    def test_ticket_is_proposal_and_pr_numbers_ignored(self):
        self.assertIn("PROPUESTA", self.report)
        self.assertIn("**16743**", self.report)
        self.assertEqual(G.find_ticket([("c", "Merge pull request #1688 from x/ti_16743")])[0], "16743")
        self.assertEqual(G.find_ticket([("rama", "feature/ta-80539")])[0], "80539")
        self.assertIsNone(G.find_ticket([("rama", "main")])[0])

    def test_removed_super_is_alert(self):
        self.assertIn("**ALERTA** `x.move._compute_total`", self.report)

    def test_new_override_without_super_is_flagged_new_across_repos(self):
        # _prepare se define en base_mod (core_repo) y se sobrescribe en new_mod (ext_repo)
        self.assertIn("**SIN-SUPER** `x.move._prepare`: NUEVO: sobrescribe a base_mod", self.report)

    def test_unverifiable_core_override_says_so(self):
        self.assertIn("**SIN-SUPER?** `x.move._propio`", self.report)
        self.assertIn("pasa --container", self.report)

    def test_chain_shows_repos(self):
        self.assertIn("base_mod [core_repo]", self.report)

    def test_cone_purpose_and_unguarded(self):
        self.assertIn("x.move.field:foreign_total", self.report)
        self.assertIn("Total del documento", self.report)
        self.assertIn("## 4. Riesgo sin cobertura", self.report)

    def test_invariants_edit_flagged_and_judged_against_base(self):
        self.assertIn("modifica `invariants/**`", self.report)
        self.assertIn("NO con las del propio cambio", self.report)

    def test_own_method_does_not_need_super_when_core_check_says_no(self):
        code = ("import sys\n"
                f"sys.path.insert(0, {str(helpers.SCRIPTS)!r})\n"
                "import guardian\n"
                "guardian.core_defines = lambda *a, **k: False\n"
                "guardian.main(['report', '--container', 'proj'])\n")
        out = helpers.run([sys.executable, "-c", code], self.w.ext).stdout
        self.assertIn("**PROPIO** `x.move._propio`", out)


class CrossRepoImpactTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)

    def test_change_in_core_repo_reaches_descendants_in_other_repo(self):
        w = self.w
        w.branch(w.core, "fix-ti_20001-core")
        w.write(w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("return 1", "return 11"))
        w.commit(w.core, "[FIX] base_mod #20001")
        out = guardian(w.core, "--no-container").stdout
        self.assertIn("Descendientes (1):** ext_repo: child_mod", out)
        self.assertIn("cadena: base_mod [core_repo] → child_mod [ext_repo]", out)
        self.assertIn("sobrescrito aguas abajo (verificar):** child_mod", out)

    def test_removed_method_overridden_downstream_is_flagged(self):
        w = self.w
        w.branch(w.core, "fix-ti_20002-del")
        w.write(w.core, "base_mod/models/move.py",
                helpers.BASE_MODEL.replace("    def _do_thing(self):\n        return 1\n\n", ""))
        w.commit(w.core, "[FIX] base_mod #20002 quita _do_thing")
        out = guardian(w.core, "--no-container").stdout
        self.assertIn("**ELIMINADO** `x.move._do_thing`", out)
        self.assertIn("child_mod lo sobrescriben y su super() fallará", out.replace("los módulos ", "").replace("child_mod lo", "child_mod lo"))

    def test_inherited_view_in_other_repo_is_found(self):
        w = self.w
        base_view = '<odoo><record id="view_x" model="ir.ui.view"><field name="name">x</field></record></odoo>\n'
        heir = ('<odoo><record id="view_x_child" model="ir.ui.view"><field name="inherit_id" ref="base_mod.view_x"/>'
                '</record></odoo>\n')
        w.write(w.core, "base_mod/views/x.xml", base_view)
        w.write(w.ext, "child_mod/views/x.xml", heir)
        w.commit(w.core, "vista")
        w.commit(w.ext, "vista hija")
        w.branch(w.core, "fix-ti_20003-v")
        w.write(w.core, "base_mod/views/x.xml", base_view.replace(">x<", ">y<"))
        w.commit(w.core, "[FIX] vista #20003")
        out = guardian(w.core, "--no-container").stdout
        self.assertIn("`base_mod.view_x` heredada en **child_mod** [ext_repo]", out)

    def test_no_changes_prints_message(self):
        out = guardian(self.w.root, "--no-container").stdout
        self.assertIn("Sin cambios que revisar", out)

    def test_worktrees_only_from_root_when_asked(self):
        w = self.w
        wt = w.worktree(w.ext, "wt-y", "fix-ti_20005-wt")
        w.write(wt, "child_mod/models/move.py", helpers.CHILD_MODEL.replace("return 2", "return 23"))
        w.commit(wt, "[FIX] child #20005")
        self.assertIn("Sin cambios", guardian(w.root, "--no-container").stdout)
        self.assertIn("Expediente: `wt-y`", guardian(w.root, "--no-container", "--worktrees").stdout)

    def test_worktree_is_analyzed_when_you_are_inside_it(self):
        w = self.w
        wt = w.worktree(w.ext, "wt-x", "fix-ti_20004-wt")
        w.write(wt, "child_mod/models/move.py", helpers.CHILD_MODEL.replace("return 2", "return 22"))
        w.commit(wt, "[FIX] child #20004")
        out = guardian(wt, "--no-container").stdout
        self.assertIn("Expediente: `wt-x`", out)
        self.assertIn("**20004**", out)
        self.assertIn("child_mod [ext_repo]", out)  # el módulo se atribuye al repo, no al worktree
        self.assertNotIn("[wt-x]", out)


class ConsistencyCliTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)

    def test_candidate_conflict_exits_1_and_clean_exits_0(self):
        bad = self.w.root.parent / "bad.yml"
        bad.write_text('invariantes:\n  - id: CAND-1\n    regla: x\n    texto: "`tolerance` DEBE tener por defecto 0,50 siempre."\n'
                       '    modulos: [base_mod]\n    guards: ["x.move.field:tolerance", "x.move._no_existe"]\n')
        r = guardian(self.w.root, "consistency", "--candidate", str(bad), check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("guard_huerfano", r.stdout)
        good = self.w.root.parent / "good.yml"
        good.write_text('invariantes:\n  - id: CAND-2\n    regla: y\n    texto: "El total se muestra."\n'
                        '    modulos: [base_mod]\n    guards: ["x.move._compute_total"]\n')
        self.assertEqual(guardian(self.w.root, "consistency", "--candidate", str(good), check=False).returncode, 0)

    def test_spec_vs_code_drift_found(self):
        out = guardian(self.w.root, "consistency", "--all").stdout
        self.assertIn("spec_vs_codigo", out)  # spec dice 0,05; el código 0.03


if __name__ == "__main__":
    unittest.main()
