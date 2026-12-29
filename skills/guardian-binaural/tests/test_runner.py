"""Orquestación del runner con un `docker` falso: bases, código base, selección y veredictos."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import helpers
from tests.helpers import FakeWorkspace, git, guardian

import runner as R  # noqa: E402
import ws as W  # noqa: E402

SCENARIO = '''NAME = "demo_flow"
MODULES = ["base_mod"]
GUARDS = ["x.move._do_thing"]
TOLERANCE = 0.005
REFERENCE = "scratch"
PATHS = {}
'''


def obs(tax=16.0):
    return {"amount_tax": tax, "lines": [{"balance": 84.0}, {"balance": -84.0}]}


class Fixture:
    def __init__(self, test):
        self.w = FakeWorkspace()
        test.addCleanup(self.w.cleanup)
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.state = t / "state"
        self.state.mkdir()
        bindir = t / "bin"
        bindir.mkdir()
        (bindir / "docker").symlink_to(Path(helpers.__file__).with_name("fake_docker.py"))
        self.scenario = t / "demo_flow.py"
        self.scenario.write_text(SCENARIO)
        self.env = {"PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_DOCKER_STATE": str(self.state),
                    "FAKE_RESULT_BASE": str(t / "base.json"), "FAKE_RESULT_HEAD": str(t / "head.json")}
        self.results(base={"scratch": obs(), "edit": obs()}, head={"scratch": obs(), "edit": obs()})
        ws = W.Workspace(self.w.root)
        ws.store.mkdir()
        (ws.store / "conf.json").write_text(json.dumps({"container_src": "/c/src"}))

    def results(self, base, head):
        for name, paths in (("base", base), ("head", head)):
            Path(self.env[f"FAKE_RESULT_{name.upper()}"]).write_text(json.dumps({"name": "demo_flow", "paths": paths, "errors": {}}))

    def calls(self):
        f = self.state / "calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def run(self, cwd, *args, check=True):
        return guardian(cwd, *args, "--container", "fakeodoo", check=check, env=self.env)

    def change_core(self, comment="", with_tests=False):
        self.w.branch(self.w.core, "fix-ti_40001-demo")
        body = helpers.BASE_MODEL.replace("return 1", "return 11" + (f"  # {comment}" if comment else ""))
        self.w.write(self.w.core, "base_mod/models/move.py", body)
        if with_tests:
            self.w.write(self.w.core, "base_mod/tests/__init__.py", "from . import test_x\n")
            self.w.write(self.w.core, "base_mod/tests/test_x.py", "# tests\n")
        self.w.commit(self.w.core, "[FIX] base_mod #40001")

    def raw(self, base=None, head=None):
        """Resultados completos del motor (con mutaciones, cono...)."""
        for name, data in (("base", base), ("head", head)):
            if data is not None:
                Path(self.env[f"FAKE_RESULT_{name.upper()}"]).write_text(json.dumps({"name": "demo_flow", "errors": {}, **data}))

    def testlog(self, base="", head=""):
        for name, text in (("BASE", base), ("HEAD", head)):
            p = Path(self.tmp.name) / f"tests_{name}.log"
            p.write_text(text)
            self.env[f"FAKE_TESTLOG_{name}"] = str(p)


class UnitTests(unittest.TestCase):
    def test_scenario_meta_reads_literals_without_executing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.py"
            p.write_text("from odoo.tests import Form  # no existe en el host\nNAME='x'\nMODULES=['a']\nGUARDS=['m.n']\n"
                         "TOLERANCE=0.001\nREFERENCE='ref'\nPATHS={}\n")
            m = R.scenario_meta(p)
            self.assertEqual((m["NAME"], m["MODULES"], m["GUARDS"], m["TOLERANCE"], m["REFERENCE"]),
                             ("x", ["a"], ["m.n"], 0.001, "ref"))

    def test_scenario_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "solo_nombre.py"
            p.write_text("PATHS = {}\n")
            m = R.scenario_meta(p)
            self.assertEqual((m["NAME"], m["TOLERANCE"], m["REFERENCE"]), ("solo_nombre", 0.005, "scratch"))

    def test_applies_by_guard_or_module(self):
        m = {"GUARDS": ["a.b.c"], "MODULES": ["mod1"]}
        self.assertTrue(R.applies(m, {"a.b.c"}, set()))
        self.assertTrue(R.applies(m, set(), {"mod1", "x"}))
        self.assertFalse(R.applies(m, {"z.z"}, {"other"}))

    def test_applies_by_observed_model_in_both_directions(self):
        m = {"GUARDS": [], "MODULES": [], "OBSERVES": ["account.move", "sale.order"]}
        self.assertTrue(R.applies(m, set(), set(), {"account.move.line"}))            # la línea cuelga de account.move
        self.assertTrue(R.applies(m, set(), set(), {"account.move"}))                 # factura tocada
        self.assertTrue(R.applies(m, set(), set(), {"sale.order.line"}))              # OV tocada: prefijo
        self.assertFalse(R.applies(m, set(), set(), {"purchase.order"}))

    def test_scenario_meta_reads_observes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.py"
            p.write_text("OBSERVES=['a.b']\nPATHS={}\n")
            self.assertEqual(R.scenario_meta(p)["OBSERVES"], ["a.b"])
            p.write_text("PATHS={}\n")
            self.assertEqual(R.scenario_meta(p)["OBSERVES"], [])

    def test_discover_skips_private_files_and_accepts_files_and_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("PATHS={}\n")
            (Path(d) / "_helper.py").write_text("x=1\n")
            self.assertEqual([m["NAME"] for m in R.discover([d])], ["a"])
            self.assertEqual([m["NAME"] for m in R.discover([Path(d) / "a.py"])], ["a"])

    def test_db_name_is_stable_and_prefixed(self):
        self.assertEqual(R.db_name("head", "k"), R.db_name("head", "k"))
        self.assertNotEqual(R.db_name("head", "k"), R.db_name("base", "k"))
        self.assertTrue(R.db_name("base", "k").startswith("zz_guardian_base_"))


class SyntaxGuardTests(unittest.TestCase):
    """El motor y el escenario de ejemplo se ejecutan dentro de Odoo: al menos deben ser Python válido."""

    def test_engine_and_example_scenario_parse(self):
        import ast
        ast.parse(R.ENGINE.read_text())
        example = helpers.SCRIPTS.parent.parent.parent / "scenarios/examples/invoice_foreign_currency.py"
        ast.parse(example.read_text())
        meta = R.scenario_meta(example)
        self.assertEqual(meta["REFERENCE"], "scratch")
        self.assertLess(meta["TOLERANCE"], 0.01)  # menor que una unidad de redondeo monetaria


class StageTests(unittest.TestCase):
    def test_stage_base_extracts_without_touching_repo_and_is_idempotent(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        guardian(w.root, "sync")
        _, baseline, _ = __import__("sync").load(W.Workspace(w.root))
        ws = W.Workspace(w.root)
        out = R.stage_base(ws, baseline)
        self.assertEqual(set(out), {"core_repo", "ext_repo"})  # solo protegidos; el externo no se extrae
        self.assertTrue((out["core_repo"] / "base_mod/models/move.py").exists())
        self.assertFalse((out["core_repo"] / ".git").exists())
        self.assertEqual(git(w.core, "status", "--porcelain").stdout, "")
        self.assertEqual(git(w.core, "worktree", "list").stdout.count("\n"), 1)  # sin worktrees nuevos
        self.assertEqual(R.stage_base(ws, baseline), out)

    def test_addons_path_maps_host_dirs_to_container(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        guardian(w.root, "sync")
        ws = W.Workspace(w.root)
        (ws.store / "conf.json").write_text(json.dumps({"container_src": "/c/src"}))
        _, baseline, _ = __import__("sync").load(ws)
        path = R.addons_path(ws, baseline, {"core_repo": w.root / ".guardian" / "code" / "core_repo@abc"})
        parts = path.split(",")
        self.assertIn("/c/src/.guardian/code/core_repo@abc", parts)
        self.assertIn("/c/src/ext_repo", parts)
        self.assertIn("/c/src/vendor_repo", parts)
        self.assertEqual(parts[-1], R.CORE_PATHS[-1])


class OrchestrationTests(unittest.TestCase):
    def test_no_scenarios_and_no_container_messages(self):
        f = Fixture(self)
        r = guardian(f.w.root, "run", "--container", "x", check=False, env=f.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("No hay escenarios", r.stdout)
        r = guardian(f.w.root, "run", "--scenario", str(f.scenario), check=False, env=f.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("necesita el nombre de tu contenedor", r.stdout)

    def test_no_changes_runs_path_equivalence_on_live_code(self):
        f = Fixture(self)
        f.results(base={}, head={"scratch": obs(), "edit": obs(), "recalc": obs(15.99)})
        r = f.run(f.w.root, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("**DIFIERE** `recalc`", r.stdout)
        self.assertIn("OK `edit`", r.stdout)
        kinds = [c["kind"] for c in f.calls()]
        self.assertEqual(kinds, ["install", "shell"])  # solo base viva; sin base de contraste
        self.assertTrue(f.calls()[1]["has_engine"])

    def test_change_runs_head_and_base_and_reports_regression(self):
        f = Fixture(self)
        f.change_core()
        f.results(base={"scratch": obs(), "edit": obs()}, head={"scratch": obs(), "edit": obs(15.0)})
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("**REGRESION-CONSISTENCIA** `edit`", r.stdout)
        calls = f.calls()
        base_calls = [c for c in calls if "_base_" in c["db"]]
        head_calls = [c for c in calls if "_head_" in c["db"]]
        self.assertTrue(base_calls and head_calls)
        # la base usa el código extraído de la rama base; el cambio, el repo vivo
        self.assertIn("/c/src/.guardian/code/core_repo@", base_calls[0]["addons"])
        self.assertIn("/c/src/core_repo", head_calls[0]["addons"])
        self.assertNotIn(".guardian/code", head_calls[0]["addons"])
        self.assertEqual(git(f.w.core, "status", "--porcelain").stdout, "")

    def test_clean_change_exits_zero(self):
        f = Fixture(self)
        f.change_core()
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("OK: el resultado de referencia no cambió", r.stdout)

    def test_behavior_change_exits_one(self):
        f = Fixture(self)
        f.change_core()
        f.results(base={"scratch": obs(), "edit": obs()}, head={"scratch": obs(17.0), "edit": obs(17.0)})
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(r.returncode, 1)
        # `run` clasifica: el diff no menciona amount_tax, así que la diferencia es colateral
        self.assertIn("**CAMBIO-COLATERAL** `scratch`", r.stdout)

    def test_second_run_updates_head_db_and_reuses_base_db(self):
        f = Fixture(self)
        f.change_core()
        f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        before = [c["kind"] for c in f.calls()]
        f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        new = [c for c in f.calls()][len(before):]
        self.assertEqual([c["kind"] for c in new if "_base_" in c["db"]], ["shell"])        # base: solo se ejecuta
        self.assertEqual([c["kind"] for c in new if "_head_" in c["db"]], ["update", "shell"])  # cambio: -u y ejecuta
        self.assertEqual([c["modules"] for c in new if c["kind"] == "update"], ["base_mod"])

    def test_non_applicable_scenario_is_not_run_unless_explicit(self):
        f = Fixture(self)
        f.change_core()
        other = Path(f.tmp.name) / "otro.py"
        other.write_text("NAME='otro'\nMODULES=['zzz']\nGUARDS=['no.aplica']\nPATHS={}\n")
        f.run(f.w.core, "run", "--scenario", str(other), check=False)  # explícito: se ejecuta sin fallar
        (W.Workspace(f.w.root).store / "conf.json").write_text(
            json.dumps({"container_src": "/c/src", "scenarios_dir": [str(other.parent)]}))
        r2 = guardian(f.w.core, "run", "--container", "fakeodoo", check=False, env=f.env)
        self.assertIn("demo_flow", r2.stdout)   # aplica por GUARDS
        self.assertNotIn("Escenario `otro`", r2.stdout)  # no aplica: no se ejecuta

    def test_paths_only_skips_base(self):
        f = Fixture(self)
        f.change_core()
        f.run(f.w.core, "run", "--scenario", str(f.scenario), "--paths-only", check=False)
        self.assertFalse([c for c in f.calls() if "_base_" in c["db"]])

    def test_clean_drops_only_guardian_dbs(self):
        f = Fixture(self)
        f.change_core()
        f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        out = guardian(f.w.root, "clean", "--container", "fakeodoo", env=f.env).stdout
        self.assertIn("Bases eliminadas: zz_guardian_", out)


REAL_LOG = """2026-11-29 18:04:31,456 1882 INFO db odoo.addons.guardian_demo.tests.test_demo: Starting TestDemo.test_always_fails ...
2026-11-29 18:04:31,457 1882 ERROR db odoo.addons.guardian_demo.tests.test_demo: FAIL: TestDemo.test_always_fails
  File "x.py", line 13, in test_always_fails
AssertionError: 1 != 2 : falla a propósito
2026-11-29 18:04:31,457 1882 INFO db odoo.addons.guardian_demo.tests.test_demo: Starting TestDemo.test_always_passes ...
2026-11-29 18:04:31,457 1882 INFO db odoo.addons.guardian_demo.tests.test_demo: Starting TestDemo.test_value_is_ten ...
2026-11-29 18:04:31,458 1882 ERROR db odoo.addons.guardian_demo.tests.test_demo: ERROR: TestDemo.test_value_is_ten
2026-11-29 18:04:31,463 1882 ERROR db odoo.tests.result: 1 failed, 1 error(s) of 3 tests when loading database 'db'
"""


class ParseTestLogTests(unittest.TestCase):
    def test_real_odoo_log_format(self):
        r = R.parse_test_log(REAL_LOG)
        self.assertEqual(r["failed"], {"guardian_demo.test_demo.TestDemo.test_always_fails": "FAIL",
                                       "guardian_demo.test_demo.TestDemo.test_value_is_ten": "ERROR"})
        self.assertEqual(len(r["ran"]), 3)
        self.assertEqual(r["resumen"], (1, 1, 3))

    def test_empty_log(self):
        self.assertEqual(R.parse_test_log(""), {"ran": [], "failed": {}, "resumen": None})


PASS_LOG = "INFO db odoo.addons.base_mod.tests.test_x: Starting TestA.test_a ...\n"
FAIL_LOG = PASS_LOG + "ERROR db odoo.addons.base_mod.tests.test_x: FAIL: TestA.test_a\n"


class SubtestFailureParsingTests(unittest.TestCase):
    """Un `subTest` que falla se registra como "FAIL: Subtest Clase.test (params)"."""

    LOG = (
        "INFO db odoo.addons.demo.tests.test_demo: Starting TestDemo.test_cases ...\n"
        "ERROR db odoo.addons.demo.tests.test_demo: FAIL: Subtest TestDemo.test_cases (currency='USD')\n"
        "INFO db odoo.addons.demo.tests.test_demo: Starting TestDemo.test_setup ...\n"
        "ERROR db odoo.addons.demo.tests.test_demo: ERROR: Subtest TestDemo.test_setup (n=1)\n"
    )

    def test_subtest_failures_and_errors_are_detected(self):
        failed = R.parse_test_log(self.LOG)["failed"]
        self.assertEqual(failed, {
            "demo.test_demo.TestDemo.test_cases": "FAIL",
            "demo.test_demo.TestDemo.test_setup": "ERROR",
        })


class ExistingTestsPhaseTests(unittest.TestCase):
    def test_new_failure_in_existing_tests_fails_the_run(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=PASS_LOG.replace("\\n", "\n"), head=FAIL_LOG.replace("\\n", "\n"))
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("### Tests existentes de base_mod", r.stdout)
        self.assertIn("**NUEVA-FALLA** `base_mod.test_x.TestA.test_a`", r.stdout)
        kinds = [c["kind"] for c in f.calls()]
        self.assertEqual(kinds.count("tests"), 2)  # base y cambio

    def test_green_tests_pass(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=PASS_LOG.replace("\\n", "\n"), head=PASS_LOG.replace("\\n", "\n"))
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--full", check=False)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("OK: sin fallas nuevas ni tests eliminados", r.stdout)

    def test_no_tests_flag_skips_the_phase(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        self.assertNotIn("tests", [c["kind"] for c in f.calls()])

    def test_module_without_tests_is_reported(self):
        f = Fixture(self)
        f.change_core()
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertIn("sin red de seguridad previa", r.stdout)

    def test_runs_with_only_tests_when_there_are_no_scenarios(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=PASS_LOG.replace("\\n", "\n"), head=PASS_LOG.replace("\\n", "\n"))
        r = guardian(f.w.core, "run", "--container", "fakeodoo", check=False, env=f.env)  # sin --scenario
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("### Tests existentes", r.stdout)


def mutation(edited_total=200.0):
    o = lambda t: {"amount_total": t, "lines": [{"balance": t}, {"balance": -t}]}  # noqa: E731
    return {"baseline": o(100.0), "fresh": o(200.0), "edited": o(edited_total)}


class InventedTestsPhaseTests(unittest.TestCase):
    def paths(self, tax=16.0):
        return {"scratch": obs(tax), "edit": obs(tax)}

    def test_engine_is_asked_to_mutate_and_given_cone_seeds(self):
        f = Fixture(self)
        f.change_core(comment="amount_tax")
        f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        shell = [c for c in f.calls() if c["kind"] == "shell"]
        self.assertTrue(all(c["mutate"] for c in shell))
        self.assertIn("amount_tax", next(c for c in shell if "_head_" in c["db"])["seeds"])

    def test_no_mutate_flag(self):
        f = Fixture(self)
        f.change_core()
        f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", "--no-mutate", check=False)
        self.assertFalse(any(c["mutate"] for c in f.calls() if c["kind"] == "shell"))

    def test_new_inconsistency_fails_preexisting_does_not(self):
        f = Fixture(self)
        f.change_core()
        f.raw(base={"paths": self.paths(), "mutations": {"qty*2": mutation()}, "sensitive": ["amount_total"]},
              head={"paths": self.paths(), "mutations": {"qty*2": mutation(201.0)}, "sensitive": ["amount_total"]})
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("**INCONSISTENTE** [NUEVO] `qty*2`", r.stdout)
        both = {"paths": self.paths(), "mutations": {"qty*2": mutation(201.0)}, "sensitive": ["amount_total"]}
        f.raw(base=both, head=both)
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("[PREEXISTENTE]", r.stdout)

    def test_broken_identity_in_a_path_is_a_failure(self):
        f = Fixture(self)
        f.change_core()
        bad = {"amount_total": 1.0, "lines": [{"balance": 5.0, "debit": 5.0, "credit": 0.0}]}
        f.raw(base={"paths": {"scratch": obs(), "edit": obs()}},
              head={"paths": {"scratch": obs(), "edit": bad}, "mutations": {}})
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("**INVARIANTE-ROTA** [NUEVO] `camino edit`", r.stdout)

    def test_scenario_without_inputs_says_so(self):
        f = Fixture(self)
        f.change_core()
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        self.assertIn("no declara INPUTS/build/edit_to", r.stdout)


class IntentClassificationTests(unittest.TestCase):
    def run_change(self, comment, head_paths, cone=None, base_paths=None):
        f = Fixture(self)
        f.change_core(comment=comment)
        head = {"paths": head_paths}
        if cone is not None:
            head["cone"] = cone
        f.raw(base={"paths": base_paths or {"scratch": obs(), "edit": obs()}}, head=head)
        return f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)

    def test_change_on_a_field_the_diff_mentions_is_related_and_not_a_failure(self):
        r = self.run_change("amount_tax", {"scratch": obs(17.0), "edit": obs(17.0)})
        self.assertIn("**CAMBIO-RELACIONADO** `scratch`", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_change_on_a_field_the_diff_never_mentions_is_collateral_and_fails(self):
        r = self.run_change("otra_cosa", {"scratch": obs(17.0), "edit": obs(17.0)})
        self.assertIn("**CAMBIO-COLATERAL** `scratch`", r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_odoo_registry_cone_makes_derived_fields_related(self):
        r = self.run_change("price_unit", {"scratch": obs(17.0), "edit": obs(17.0)}, cone=["amount_tax"])
        self.assertIn("**CAMBIO-RELACIONADO** `scratch`", r.stdout)
        self.assertNotIn("CAMBIO-COLATERAL", r.stdout)


class BothDirectionsTests(unittest.TestCase):
    def test_engine_receives_touched_models_and_selection_uses_observed_models(self):
        f = Fixture(self)
        f.change_core()   # toca x.move._do_thing
        obs_only = Path(f.tmp.name) / "observa.py"          # sin GUARDS ni módulos que coincidan
        obs_only.write_text("NAME='observa'\nMODULES=['zzz']\nGUARDS=[]\nOBSERVES=['x.move']\nPATHS={}\n")
        (W.Workspace(f.w.root).store / "conf.json").write_text(
            json.dumps({"container_src": "/c/src", "scenarios_dir": [str(obs_only.parent)]}))
        r = guardian(f.w.core, "run", "--container", "fakeodoo", "--no-tests", check=False, env=f.env)
        self.assertIn("Escenario `observa`", r.stdout)       # seleccionado por el MODELO tocado
        shells = [c for c in f.calls() if c["kind"] == "shell"]
        self.assertIn("x.move", shells[0]["touched"])

    def test_report_shows_both_directions_and_blind_spots(self):
        f = Fixture(self)
        f.change_core()
        head = {"paths": {"scratch": obs(), "edit": obs()},
                "cone_models": {"sale.order.line": ["amount_invoiced"]},
                "up_models": {"purchase.order": ["invoice_status"]},
                "flow_models": {"x.move": 0, "sale.order": 1}, "cone": []}
        f.raw(base={"paths": {"scratch": obs(), "edit": obs()}}, head=head)
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-tests", check=False)
        self.assertIn("hacia adelante", r.stdout)
        self.assertIn("hacia atrás", r.stdout)
        self.assertIn("SIN OBSERVAR (impacto no verificado en OV/OC)", r.stdout)
        self.assertIn("`purchase.order`", r.stdout)


class StaticUpstreamConeTests(unittest.TestCase):
    def test_static_up_cone_walks_the_dependency_graph_backwards(self):
        import guardian as G
        baseline = {"grafo": {"m.field:a": ["m.field:b"], "m.field:b": ["m.field:c"], "m.field:z": ["m.field:c"]},
                    "computa": {"m._compute_c": ["m.field:c"]}}
        res = {"miembros_tocados": [{"modelo": "m", "miembro": "_compute_c"}]}
        seeds, up, total = G.impact_cone_up(res, baseline)
        self.assertEqual(seeds, ["m.field:c"])
        self.assertEqual(dict(up), {"m.field:b": 1, "m.field:z": 1, "m.field:a": 2})
        self.assertEqual(total, 3)

    def test_static_up_cone_for_a_touched_field_and_no_feeders(self):
        import guardian as G
        res = {"miembros_tocados": [{"modelo": "m", "miembro": "field:a"}]}
        self.assertEqual(G.impact_cone_up(res, {"grafo": {"m.field:a": ["m.field:b"]}, "computa": {}})[1], [])


if __name__ == "__main__":
    unittest.main()
