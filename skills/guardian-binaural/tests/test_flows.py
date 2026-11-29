"""Flujos reconocidos desde los tests existentes: extracción, catálogo, selección y fase de ejecución."""
import json
import unittest
from pathlib import Path

from tests import helpers
from tests.helpers import FakeWorkspace, git, guardian
from tests.test_runner import FAIL_LOG, PASS_LOG, SCENARIO, Fixture, obs  # noqa: F401

import flows as F  # noqa: E402
import sync as S  # noqa: E402
import ws as W  # noqa: E402

COMMON = '''from odoo.tests import TransactionCase


class Common(TransactionCase):
    def setUp(self):
        super().setUp()
        self.partner = self.env["res.partner"].create({"name": "p"})

    def _make(self):
        move = self.env["x.move"].create({})
        move._do_thing()
        return move

    def _unused_helper(self):
        self.env["never.used"].create({})
'''
CORE_TEST = '''from .test_common import Common


class TestCore(Common):
    def test_a(self):
        move = self._make()
        self.assertTrue(move)

    def test_prepare(self):
        self.env["x.move"]._prepare()
'''
CHILD_TEST = '''from odoo.addons.base_mod.tests.test_common import Common


class TestChild(Common):
    def test_x(self):
        move = self.env["x.move"].create({})
        move._compute_total()
        self.env["x.other"].create({})
'''
MEMBERS = {"_do_thing", "_prepare", "_compute_total", "action_post"}


def catalog_of(*files):
    return F.build_catalog([("r", "m", f"m/tests/{n}.py", src) for n, src in files], {"x.move"}, MEMBERS)


class ExtractionTests(unittest.TestCase):
    def test_models_in_real_execution_order_with_setup_first_and_helpers_expanded_in_place(self):
        src = '''
class Common(TransactionCase):
    def setUp(self):
        self.p = self.env["res.partner"].create({})
    def _make_invoice(self):
        inv = self.env["account.move"].create({})
        inv.action_post()
        return inv
class TestFlow(Common):
    def test_retention(self):
        inv = self._make_invoice()
        self.env["account.retention"].create({})
        inv._compute_total()
'''
        t = catalog_of(("test_x", src))["tests"][0]
        self.assertEqual(t["models"], ["res.partner", "account.move", "account.retention"])
        self.assertEqual(t["chain"], ["account.move", "account.retention"])      # sin el setUp compartido
        self.assertEqual(t["calls"], ["_compute_total", "action_post"])
        self.assertEqual(t["id"], "m.test_x.TestFlow.test_retention")

    def test_base_classes_resolve_across_files_and_helpers_unused_do_not_leak(self):
        cat = catalog_of(("test_common", COMMON), ("test_core", CORE_TEST))
        by = {t["id"]: t for t in cat["tests"]}
        self.assertEqual(set(by), {"m.test_core.TestCore.test_a", "m.test_core.TestCore.test_prepare"})
        a = by["m.test_core.TestCore.test_a"]
        self.assertEqual(a["models"], ["res.partner", "x.move"])
        self.assertIn("_do_thing", a["calls"])
        self.assertNotIn("never.used", a["models"])
        self.assertNotIn("_do_thing", by["m.test_core.TestCore.test_prepare"]["calls"])

    def test_known_model_constants_count_even_without_env_subscript(self):
        src = 'class T:\n    def test_a(self):\n        Form(self.helper("x.move"))\n'
        self.assertEqual(catalog_of(("t", src))["tests"][0]["models"], ["x.move"])

    def test_non_test_methods_assertions_and_syntax_errors_are_ignored(self):
        src = 'class T:\n    def helper(self):\n        self.env["a.b"]\n    def test_ok(self):\n        self.assertEqual(1, 1)\n'
        self.assertEqual([t["id"] for t in catalog_of(("t", src))["tests"]], ["m.t.T.test_ok"])
        self.assertEqual(catalog_of(("bad", "def (:"))["tests"], [])

    def test_recursive_helpers_do_not_loop(self):
        src = 'class T:\n    def a(self):\n        self.b()\n    def b(self):\n        self.a()\n        self.env["x.m"]\n    def test_t(self):\n        self.a()\n'
        self.assertEqual(catalog_of(("t", src))["tests"][0]["models"], ["x.m"])


def cat_with(*tests):
    return {"tests": [{"id": i, "models": ms, "chain": ms, "calls": cs, "repo": "r", "modulo": i.split(".")[0]}
                      for i, ms, cs in tests]}


class SelectionTests(unittest.TestCase):
    CAT = cat_with(("m1.f.A.test_direct", ["x.move"], ["_do_thing"]),
                   ("m2.f.B.test_flow1", ["x.move", "x.pay"], []),
                   ("m2.f.B.test_flow1b", ["x.move", "x.pay"], []),
                   ("m3.f.C.test_flow2", ["x.move"], []),
                   ("m4.f.D.test_unrelated", ["other.model"], ["_do_thing"]))

    def test_direct_requires_model_and_call(self):
        sel = F.select(self.CAT, [("x.move", "_do_thing")])
        self.assertEqual(sel["directos"], ["m1.f.A.test_direct"])    # el de other.model llama _do_thing pero no es x.move
        self.assertNotIn("m4.f.D.test_unrelated", sel["elegidos"])

    def test_one_representative_per_flow_and_signatures_counted(self):
        sel = F.select(self.CAT, [("x.move", "_do_thing")])
        self.assertEqual(sel["elegidos"], ["m1.f.A.test_direct", "m2.f.B.test_flow1", "m3.f.C.test_flow2"])
        self.assertEqual(sel["firmas"][("x.move", "x.pay")], 2)

    def test_flows_crossing_more_relevant_models_rank_first(self):
        sel = F.select(self.CAT, [("x.move", "nada")], related_models={"x.pay"})
        self.assertEqual(sel["elegidos"][0], "m2.f.B.test_flow1")

    def test_cap_and_generic_names(self):
        sel = F.select(self.CAT, [("x.move", "_do_thing")], max_n=2)
        self.assertEqual(len(sel["elegidos"]), 2)
        generic = cat_with(("m.f.A.t", ["x.move"], ["create"]))
        self.assertEqual(F.select(generic, [("x.move", "create")])["directos"], [])

    def test_tags_follow_odoo_format(self):
        self.assertEqual(F.tags_for(["mod.test_file.TestCls.test_meth"]), ["/mod:TestCls.test_meth"])

    def test_render_states_gaps_honestly(self):
        sel = F.select(self.CAT, [("x.move", "_do_thing")])
        self.assertIn("1 llaman directo", F.render(self.CAT, sel, [("x.move", "_do_thing")]))
        empty = F.select(cat_with(("m.f.A.t", ["zzz.zzz"], [])), [("x.move", "_do_thing")])
        txt = F.render(cat_with(("m.f.A.t", ["zzz.zzz"], [])), empty, [("x.move", "_do_thing")])
        self.assertIn("ningún test llama directamente", txt)
        self.assertIn("sin red de seguridad previa", txt)


def add_tests(w):
    w.write(w.core, "base_mod/tests/__init__.py", "from . import test_common, test_core\n")
    w.write(w.core, "base_mod/tests/test_common.py", COMMON)
    w.write(w.core, "base_mod/tests/test_core.py", CORE_TEST)
    w.write(w.ext, "child_mod/tests/__init__.py", "from . import test_child\n")
    w.write(w.ext, "child_mod/tests/test_child.py", CHILD_TEST)
    w.commit(w.core, "tests core")
    w.commit(w.ext, "tests ext")


class WorkspaceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)
        add_tests(self.w)

    def test_sync_builds_catalog_across_repos_using_cross_repo_base_classes(self):
        guardian(self.w.root, "sync", "--force")
        ids = {t["id"] for t in S.load_flows(W.Workspace(self.w.root))["tests"]}
        self.assertEqual(ids, {"base_mod.test_core.TestCore.test_a", "base_mod.test_core.TestCore.test_prepare",
                               "child_mod.test_child.TestChild.test_x"})
        child = next(t for t in S.load_flows(W.Workspace(self.w.root))["tests"] if t["modulo"] == "child_mod")
        self.assertEqual(child["repo"], "ext_repo")
        self.assertIn("res.partner", child["models"])       # heredado del setUp de la clase base de OTRO repo

    def test_catalog_lives_outside_the_repos_and_is_regenerated(self):
        guardian(self.w.root, "sync")
        self.assertTrue((self.w.root / ".guardian" / "flows.json").exists())
        self.assertEqual(git(self.w.ext, "status", "--porcelain").stdout, "")

    def test_report_lists_cross_module_flows_for_a_change_in_another_repo(self):
        self.w.branch(self.w.core, "fix-ti_60001-x")
        self.w.write(self.w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("return 1", "return 11"))
        self.w.commit(self.w.core, "[FIX] base #60001")
        out = guardian(self.w.core, "--no-container").stdout
        self.assertIn("## 3f. Flujos (tests existentes) que cruzan lo tocado", out)
        self.assertIn("`base_mod.test_core.TestCore.test_a`", out)      # llama directo a _do_thing (vía helper)
        self.assertIn("3 tests catalogados", out)
        self.assertIn("flujo `x.move → x.other`", out)                  # el flujo del test del OTRO repo
        self.assertIn("módulos", out)

    def test_change_with_no_crossing_tests_says_so(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        add_tests(w)                      # hay tests, pero ninguno recorre `lonely.model`
        w.write(w.core, "base_mod/models/lonely.py",
                'from odoo import models\n\n\nclass L(models.Model):\n    _name = "lonely.model"\n\n    def hello(self):\n        return 1\n')
        w.commit(w.core, "lonely")
        w.branch(w.core, "fix-ti_60002-x")
        w.write(w.core, "base_mod/models/lonely.py",
                'from odoo import models\n\n\nclass L(models.Model):\n    _name = "lonely.model"\n\n    def hello(self):\n        return 2\n')
        w.commit(w.core, "[FIX] lonely #60002")
        out = guardian(w.core, "--no-container").stdout
        section = out.split("## 3f")[1].split("## 3e")[0]
        self.assertIn("ningún test llama directamente", section)
        self.assertIn("sin red de seguridad previa", section)


class FlowPhaseTests(unittest.TestCase):
    def fixture(self):
        f = Fixture(self)
        add_tests(f.w)
        f.w.branch(f.w.core, "fix-ti_60003-x")
        f.w.write(f.w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("return 1", "return 11"))
        f.w.commit(f.w.core, "[FIX] base #60003")
        return f

    def run_flow(self, f, *extra):
        return f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-mutate", *extra, check=False)

    def test_runs_tests_of_other_modules_that_cross_the_change_with_exact_tags(self):
        f = self.fixture()
        f.testlog(base=PASS_LOG.replace("base_mod", "child_mod").replace("test_x", "test_child").replace("TestA", "TestChild").replace("test_a", "test_x"),
                  head=PASS_LOG.replace("base_mod", "child_mod").replace("test_x", "test_child").replace("TestA", "TestChild").replace("test_a", "test_x"))
        r = self.run_flow(f)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = [c for c in f.calls() if c["kind"] == "tests" and "flow" in c["db"]]
        self.assertEqual(len(calls), 2)                                    # base y cambio
        self.assertTrue(all(c["tags"] == "/child_mod:TestChild.test_x" for c in calls))
        self.assertIn("### Tests por flujo (módulos: child_mod", r.stdout)

    def test_new_failure_in_a_flow_test_of_another_module_fails_the_run(self):
        f = self.fixture()
        mk = lambda t: t.replace("base_mod", "child_mod").replace("test_x", "test_child").replace("TestA", "TestChild").replace("test_a", "test_x")  # noqa: E731
        f.testlog(base=mk(PASS_LOG.replace("\\n", "\n")), head=mk(FAIL_LOG.replace("\\n", "\n")))
        r = self.run_flow(f)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("**NUEVA-FALLA** `child_mod.test_child.TestChild.test_x`", r.stdout)

    def test_flow_tests_are_skippable_and_capped(self):
        f = self.fixture()
        self.run_flow(f, "--no-flow-tests")
        self.assertFalse([c for c in f.calls() if "flow" in c["db"]])
        f2 = self.fixture()
        self.run_flow(f2, "--max-flow-tests", "1")
        self.assertEqual(len([c for c in f2.calls() if c["kind"] == "tests" and "flow" in c["db"]]), 0)  # el cupo lo agota el test directo del módulo tocado

    def test_install_failure_of_a_selected_module_is_reported_not_fatal(self):
        f = self.fixture()
        f.env["FAKE_FAIL_INSTALL"] = "headflow"
        r = self.run_flow(f)
        self.assertIn("No se pudieron ejecutar", r.stdout)
        self.assertIn("seleccionados sin ejecutar", r.stdout)


if __name__ == "__main__":
    unittest.main()
