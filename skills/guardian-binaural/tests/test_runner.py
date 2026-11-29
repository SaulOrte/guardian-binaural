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
    return {"amount_tax": tax, "lines": [{"balance": 84.0}]}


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

    def change_core(self):
        self.w.branch(self.w.core, "fix-ti_40001-demo")
        self.w.write(self.w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("return 1", "return 11"))
        self.w.commit(self.w.core, "[FIX] base_mod #40001")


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
        self.assertIn("**CAMBIO-DE-COMPORTAMIENTO** `scratch`", r.stdout)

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


if __name__ == "__main__":
    unittest.main()
