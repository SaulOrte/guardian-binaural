"""Velocidad y consumo de tokens: modo --fast, robustez de bases, fetch en paralelo, hooks y salida corta."""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeWorkspace, guardian
from tests.test_runner import FAIL_LOG, PASS_LOG, Fixture

import guardian as G  # noqa: E402
import runner as R  # noqa: E402
import sync as S  # noqa: E402
import ws as W  # noqa: E402


def nl(t):
    return t.replace("\\n", "\n")


class FastModeTests(unittest.TestCase):
    def test_green_change_skips_the_base_run(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=nl(PASS_LOG), head=nl(PASS_LOG))
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--fast", check=False)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("la base no se ejecutó", r.stdout)
        runs = [c for c in f.calls() if c["kind"] == "tests"]
        self.assertEqual(len(runs), 1)
        self.assertIn("headtest", runs[0]["db"])

    def test_failing_change_runs_base_only_with_the_failed_tests(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=nl(PASS_LOG), head=nl(FAIL_LOG))
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--fast", check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("**NUEVA-FALLA** `base_mod.test_x.TestA.test_a`", r.stdout)
        base = [c for c in f.calls() if c["kind"] == "tests" and "basetest" in c["db"]]
        self.assertEqual([c["tags"] for c in base], ["/base_mod:TestA.test_a"])

    def test_parallel_gives_same_verdict_as_sequential(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=nl(PASS_LOG), head=nl(FAIL_LOG))
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--parallel", check=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("**NUEVA-FALLA** `base_mod.test_x.TestA.test_a`", r.stdout)

    def test_default_is_fast_and_full_runs_both_sides(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=nl(PASS_LOG), head=nl(PASS_LOG))
        f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(len([c for c in f.calls() if c["kind"] == "tests"]), 1)
        f2 = Fixture(self)
        f2.change_core(with_tests=True)
        f2.testlog(base=nl(PASS_LOG), head=nl(PASS_LOG))
        f2.run(f2.w.core, "run", "--scenario", str(f2.scenario), "--full", check=False)
        self.assertEqual(len([c for c in f2.calls() if c["kind"] == "tests"]), 2)

    def test_a_runner_error_in_the_existing_tests_does_not_abort_the_run(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.env["FAKE_FAIL_INSTALL"] = "headtest"
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), check=False)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("no se pudieron ejecutar", r.stdout)
        self.assertIn("demo_flow", r.stdout)       # el escenario siguió ejecutándose


class RobustnessTests(unittest.TestCase):
    def test_failed_install_drops_the_half_built_database(self):
        with mock.patch.object(R, "db_exists", return_value=False), \
                mock.patch.object(R, "odoo_cmd", side_effect=R.RunnerError("boom")), \
                mock.patch.object(R, "drop_db") as drop:
            with self.assertRaises(R.RunnerError):
                R.ensure_db("c", "zz_guardian_head_x", {"m"}, "/a", log=lambda *_: None)
        drop.assert_called_once_with("c", "zz_guardian_head_x")

    def test_timeout_kills_leftovers_in_the_container_and_raises_runner_error(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if "pkill" not in cmd:
                raise subprocess.TimeoutExpired(cmd, 1)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(subprocess, "run", side_effect=fake_run):
            with self.assertRaises(R.RunnerError):
                R._exec("c", ["odoo", "-d", "zz_guardian_head_x", "-u", "m"], timeout=1)
        self.assertTrue(any("pkill" in c and any("zz_guardian_head_x" in a for a in c) for c in calls))


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)
        self.ws = W.Workspace(self.w.root)

    def plan(self):
        return S._plan(self.ws)

    def test_fetches_every_repo_and_reports_the_ones_that_fail(self):
        plan = self.plan()
        seen = []

        def fake_fetch(repo, branch):
            seen.append(repo.name)
            return repo.name != plan[0][0].name

        with mock.patch.object(S, "fetch", side_effect=fake_fetch):
            offline = S.fetch_all(self.ws, plan)
        self.assertEqual(sorted(seen), sorted(r.name for r, _, _ in plan))
        self.assertEqual(offline, [plan[0][0].name])

    def test_no_fetch_flag_does_not_touch_the_network(self):
        with mock.patch.object(S, "fetch") as fetch:
            self.assertEqual(S.fetch_all(self.ws, self.plan(), do_fetch=False), [])
        fetch.assert_not_called()

    def test_fetch_ttl_skips_recent_fetches(self):
        self.ws.store.mkdir(exist_ok=True)
        (self.ws.store / "conf.json").write_text('{"fetch_ttl": 600}')
        plan = self.plan()
        for repo, _, _ in plan:
            (repo / ".git" / "FETCH_HEAD").write_text("")
        with mock.patch.object(S, "fetch") as fetch:
            S.fetch_all(self.ws, plan)
        fetch.assert_not_called()
        old = time.time() - 3600
        import os
        for repo, _, _ in plan:
            os.utime(repo / ".git" / "FETCH_HEAD", (old, old))
        with mock.patch.object(S, "fetch", return_value=True) as fetch:
            S.fetch_all(self.ws, plan)
        self.assertEqual(fetch.call_count, len(plan))

    def test_hooks_run_in_background_without_network(self):
        out = guardian(self.w.root, "hooks").stdout
        self.assertIn("hook instalado", out)
        hook = (self.w.core / ".git/hooks/post-merge").read_text()
        self.assertIn("--no-fetch", hook)
        self.assertIn("&)", hook)


SAMPLE = """# Expediente: `x` · rama `y`
Rango: `a..b`

## 1. Ticket (PROPUESTA, no verdad)
- Ticket **40001**
- El ticket describe lo que alguien **pidió o sugirió**: puede ser un síntoma.
- La revisión debe llegar a la **causa raíz** por su cuenta.

## 3. Invariantes que se activan
_Fuente: x_
- **CODE:a**: regla

## 3e. Coherencia
_Sin choques detectados._

## 4. Riesgo sin cobertura
_Ninguno._

## 3d. Cono
- Origen: `a`
""" + "\n".join(f"  - nivel {i}: `n{i}`" for i in range(1, 21)) + """

## 5. Pruebas
Contenedor: `c`
```bash
docker exec x
```
"""


class CompactTests(unittest.TestCase):
    def test_drops_boilerplate_empty_sections_commands_and_trims_cones(self):
        out = G.compact(SAMPLE)
        self.assertIn("Ticket **40001**", out)
        self.assertNotIn("El ticket describe", out)
        self.assertNotIn("Sin choques", out)
        self.assertNotIn("Riesgo sin cobertura", out)
        self.assertNotIn("docker exec", out)
        self.assertEqual(out.count("- nivel"), 0 + out.count("  - nivel"))
        self.assertEqual(out.count("nivel "), 8)
        self.assertIn("CODE:a", out)
        self.assertLess(len(out), len(SAMPLE) * 0.6)

    def test_brief_flag_prints_short_and_saves_the_full_report(self):
        f = Fixture(self)
        f.change_core()
        r = f.run(f.w.core, "report", "--brief", check=False)
        full = (f.w.root / ".guardian" / "last-report.md")
        self.assertTrue(full.exists())
        self.assertIn("informe completo:", r.stdout)
        self.assertLessEqual(len(r.stdout), len(full.read_text()) + 200)
        self.assertNotIn("```bash", r.stdout)


class FewerRunsTests(unittest.TestCase):
    """Menos pruebas innecesarias: recorte por lo tocado y una sola base/corrida por lado."""

    CAT = {"tests": [
        {"id": "m.test_a.T.test_move", "models": ["x.move"], "calls": ["action_post"], "mro": ["T"]},
        {"id": "m.test_a.T.test_partner", "models": ["res.partner"], "calls": ["write"], "mro": ["T"]},
        {"id": "m.test_b.U.test_setup", "models": ["res.partner"], "calls": [], "mro": ["U", "Common"]},
        {"id": "n.test_c.V.test_other", "models": ["res.partner"], "calls": [], "mro": ["V"]},
    ]}

    def test_match_and_pick_split_one_run_into_steps(self):
        self.assertTrue(G._match("m.test_a.T.test_move", "/m"))
        self.assertTrue(G._match("m.test_a.T.test_move", "/m:T.test_move"))
        self.assertFalse(G._match("m.test_a.T.test_move", "/m:T.test_partner"))
        self.assertFalse(G._match("mm.test_a.T.test_move", "/m"))
        run = {"ran": ["m.test_a.T.test_move", "n.test_c.V.test_other"], "failed": {"n.test_c.V.test_other": "FAIL"},
               "resumen": None}
        self.assertEqual(G._pick(run, ["/m"])["ran"], ["m.test_a.T.test_move"])
        self.assertEqual(G._pick(run, ["/n:V.test_other"])["failed"], {"n.test_c.V.test_other": "FAIL"})

    def test_module_tests_are_narrowed_to_what_crosses_the_change(self):
        tags, note = G.module_tags(self.CAT, ["m"], [("x.move", "action_post")], ["Common"], ["m.test_n.P.test_new"])
        self.assertEqual(sorted(tags), ["/m:P.test_new", "/m:T.test_move", "/m:U.test_setup"])   # no test_partner
        self.assertIn("3 de 3 tests", note)

    def test_no_evidence_runs_the_whole_module(self):
        tags, _ = G.module_tags(self.CAT, ["m", "nuevo"], [("otro.model", "x")], [], [])
        self.assertEqual(tags, ["/m", "/nuevo"])

    def test_all_module_tests_flag_keeps_the_old_behavior(self):
        tags, note = G.module_tags(self.CAT, ["m"], [("x.move", "action_post")], [], [], all_tests=True)
        self.assertEqual((tags, note), (["/m"], None))

    def test_existing_flow_and_pr_tests_share_one_head_install_and_run(self):
        f = Fixture(self)
        f.change_core(with_tests=True)
        f.testlog(base=nl(PASS_LOG), head=nl(PASS_LOG))
        f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-mutate", check=False)
        head = [c for c in f.calls() if "headtest" in c["db"]]
        self.assertEqual(len([c for c in head if c["kind"] == "tests"]), 1)
        self.assertLessEqual(len([c for c in head if c["kind"] == "install"]), 1)


class FlowInstallFallbackTests(unittest.TestCase):
    def test_flow_modules_that_do_not_install_together_do_not_take_down_the_other_steps(self):
        from tests.test_flows import FlowPhaseTests
        f = FlowPhaseTests.fixture(self)
        f.testlog(base=nl(PASS_LOG), head=nl(PASS_LOG))
        f.env["FAKE_FAIL_INSTALL_MODULE"] = "child_mod"
        r = f.run(f.w.core, "run", "--scenario", str(f.scenario), "--no-mutate", check=False)
        self.assertIn("### Tests existentes de base_mod", r.stdout, r.stdout + r.stderr)
        self.assertIn("seleccionados sin ejecutar", r.stdout)
        runs = [c for c in f.calls() if c["kind"] == "tests"]
        self.assertTrue(runs and all("child_mod" not in (c["tags"] or "") for c in runs))
