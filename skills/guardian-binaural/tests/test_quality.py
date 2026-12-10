"""Calidad del cambio: pruebas del PR, cirugía, señales de parche, origen vs síntoma y setup de los tests."""
import unittest

from tests import helpers
from tests.helpers import FakeWorkspace, git, guardian

import codefacts as cf  # noqa: E402
import flows as FL  # noqa: E402
import quality as Q  # noqa: E402


def kinds(findings):
    return {f["tipo"] for f in findings}


OLD_T = '''
class T:
    def test_a(self):
        self.assertEqual(self.x(), 5)
        self.assertEqual(self.y(), 6)
    def test_b(self):
        self.assertAlmostEqual(1.0, 1.001, places=2)
    def test_c(self):
        self.assertTrue(self.z())
    def test_d(self):
        self.assertEqual(self.w(), 1)
'''


class TestDeltaTests(unittest.TestCase):
    def test_removed_fewer_and_weaker_assertions_and_wider_tolerance(self):
        new = '''
class T:
    def test_a(self):
        self.assertEqual(self.x(), 5)
    def test_b(self):
        self.assertAlmostEqual(1.0, 1.1, delta=0.5)
    def test_d(self):
        self.assertTrue(self.w())
'''
        sm, F = Q.test_delta(OLD_T, new)
        by = {(f["tipo"], f["test"]) for f in F}
        self.assertIn(("TEST-ELIMINADO", "T.test_c"), by)
        self.assertIn(("ASERCIONES-MENOS", "T.test_a"), by)
        self.assertIn(("TOLERANCIA-MAYOR", "T.test_b"), by)
        self.assertIn(("ASERCIONES-MAS-DEBILES", "T.test_d"), by)
        self.assertEqual((sm["nuevos"], sm["modificados"], sm["eliminados"]), (0, 3, 1))

    def test_new_tests_without_assertions_or_vacuous_or_skipped(self):
        new = OLD_T + '''
    def test_n(self):
        self.env["x.move"].create({})
    def test_v(self):
        self.assertTrue(True)
    def test_e(self):
        self.assertEqual(self.a, self.a)
    @unittest.skip("luego")
    def test_s(self):
        self.assertEqual(1, 2)
    def test_k(self):
        self.skipTest("no")
'''
        _, F = Q.test_delta(OLD_T, new)
        by = {(f["tipo"], f["test"]) for f in F}
        self.assertIn(("SIN-ASERCIONES", "T.test_n"), by)
        self.assertIn(("ASERCION-VACIA", "T.test_v"), by)
        self.assertIn(("ASERCION-VACIA", "T.test_e"), by)
        self.assertIn(("NUEVO-DESACTIVADO", "T.test_s"), by)
        self.assertIn(("NUEVO-DESACTIVADO", "T.test_k"), by)

    def test_assertion_helpers_count_as_assertions(self):
        # el test verifica con un helper propio de la clase
        new = OLD_T + '''
    def _values_ok(self, rec):
        self.assertEqual(rec.x, 1)
    def test_helper_local(self):
        self._values_ok(self.env["x.move"].create({}))
    def test_helper_by_name(self):
        self._assert_totals(self.env["x.move"].create({}))
    def test_nothing(self):
        self._prepare_data()
'''
        _, F = Q.test_delta(OLD_T, new)
        by = {(f["tipo"], f["test"]) for f in F}
        self.assertNotIn(("SIN-ASERCIONES", "T.test_helper_local"), by)
        self.assertNotIn(("SIN-ASERCIONES", "T.test_helper_by_name"), by)
        self.assertIn(("SIN-ASERCIONES", "T.test_nothing"), by)

    def test_existing_test_getting_skipped_and_vacuous_is_flagged(self):
        new = OLD_T.replace("def test_a(self):\n        self.assertEqual(self.x(), 5)\n        self.assertEqual(self.y(), 6)",
                            "def test_a(self):\n        self.skipTest('x')\n        self.assertEqual(self.x(), 5)\n        self.assertEqual(self.y(), 6)")
        self.assertIn("TEST-DESACTIVADO", kinds(Q.test_delta(OLD_T, new)[1]))

    def test_good_new_test_has_no_findings_and_narrow_test_is_a_warning(self):
        good = OLD_T + '''
    def test_flow(self):
        inv = self.env["account.move"].create({})
        self.env["account.retention"].create({})
        self.assertEqual(inv.amount_total, 10)
        self.assertEqual(inv.state, "posted")
'''
        _, F = Q.test_delta(OLD_T, good, touched_models=["account.move"])
        self.assertEqual(F, [])
        narrow = OLD_T + '''
    def test_narrow(self):
        self.env["account.move"].create({})
        self.assertEqual(1, 1 + 0)
'''
        _, F = Q.test_delta(OLD_T, narrow, touched_models=["account.move"])
        self.assertEqual([(f["tipo"], f["nivel"]) for f in F], [("SOLO-EL-FIX", "aviso")])

    def test_unchanged_file_and_syntax_errors(self):
        self.assertEqual(Q.test_delta(OLD_T, OLD_T)[1], [])
        self.assertEqual(Q.test_delta(OLD_T, "def (:")[0]["eliminados"], 4)


def smell_kinds(old, new, member="f"):
    def span(src):
        m = next((x for x in cf.extract(src, "m")["members"] if x["member"] == member), None)
        return (m["a"], m["b"]) if m else (0, 0)
    (a0, b0), (a1, b1) = span(old), span(new)
    return {t for t, _ in Q.smells(old, new, member, a0, b0, a1, b1)}


def wrap(body):
    return f'class A(models.Model):\n    _inherit = "x.m"\n\n    def f(self):\n{body}\n'


BASE_F = wrap("        for rec in self:\n            rec.total = rec.a + rec.b\n        return True")


class SmellTests(unittest.TestCase):
    def test_swallowed_exception(self):
        new = wrap("        for rec in self:\n            try:\n                rec.total = rec.a / rec.b\n"
                   "            except Exception:\n                pass\n        return True")
        self.assertEqual(smell_kinds(BASE_F, new), {"EXCEPCION-TRAGADA", "TRY-EXCEPT-AÑADIDO"})

    def test_handled_exception_is_not_swallowed(self):
        new = wrap("        for rec in self:\n            try:\n                rec.total = rec.a / rec.b\n"
                   "            except ZeroDivisionError:\n                raise UserError('b')\n        return True")
        self.assertEqual(smell_kinds(BASE_F, new), {"TRY-EXCEPT-AÑADIDO"})

    def test_hardcoded_literal_special_case(self):
        new = wrap("        for rec in self:\n            if rec.partner_id.id == 4821:\n                continue\n"
                   "            rec.total = rec.a + rec.b\n        return True")
        self.assertIn("LITERAL-EN-CONDICION", smell_kinds(BASE_F, new))

    def test_trivial_literals_are_not_flagged(self):
        new = wrap("        for rec in self:\n            if rec.a > 0:\n                rec.total = rec.a + rec.b\n        return True")
        self.assertNotIn("LITERAL-EN-CONDICION", smell_kinds(BASE_F, new))

    def test_sudo_and_context_flags(self):
        new = wrap("        for rec in self.sudo().with_context(skip_check=True):\n            rec.total = rec.a + rec.b\n        return True")
        self.assertTrue({"SUDO-AÑADIDO", "BANDERA-DE-CONTEXTO"} <= smell_kinds(BASE_F, new))

    def test_reduced_validation(self):
        old = wrap("        if not self.a:\n            raise UserError('a')\n        if not self.b:\n            raise UserError('b')\n        return True")
        new = wrap("        if not self.a:\n            raise UserError('a')\n        return True")
        self.assertIn("VALIDACION-REDUCIDA", smell_kinds(old, new))

    def test_special_case_early_exit_guard(self):
        new = wrap("        if self.env.company.id == 2:\n            return True\n        for rec in self:\n"
                   "            rec.total = rec.a + rec.b\n        return True")
        self.assertIn("GUARDA-ESPECIAL", smell_kinds(BASE_F, new))

    def test_fix_after_super_is_flagged_as_downstream_patch(self):
        old = wrap("        res = super().f()\n        return res")
        new = wrap("        res = super().f()\n        for rec in self:\n            rec.foreign_balance = round(rec.foreign_balance, 2)\n        return res")
        d = dict(Q.smells(old, new, "f", *[(m["a"], m["b"]) for m in cf.extract(old, "m")["members"]][0],
                          *[(m["a"], m["b"]) for m in cf.extract(new, "m")["members"]][0]))
        self.assertIn("foreign_balance", d["AJUSTE-TRAS-SUPER"])

    def test_adjustments_already_present_in_base_after_super_are_not_new(self):
        code = wrap("        res = super().f()\n        for rec in self:\n            rec.x = 1\n        return res")
        self.assertNotIn("AJUSTE-TRAS-SUPER", smell_kinds(code, code))

    def test_neutral_refactor_has_no_smells(self):
        new = wrap("        for rec in self:\n            rec.total = rec.b + rec.a\n        return True")
        self.assertEqual(smell_kinds(BASE_F, new), set())


BASELINE = {"escritores": {"foreign_balance": [["account.move", "_compute_a", "m1"], ["account.move", "_sync", "m2"],
                                                 ["account.move", "_compute_a", "m3"], ["other.model", "x", "m1"]]},
            "miembros": {"account.move._compute_a": {"m1": {"w": ["foreign_balance", "z"]}, "m3": {"w": ["foreign_balance"]}}}}


class WritersTests(unittest.TestCase):
    def test_other_writers_of_the_same_model_only(self):
        out = Q.other_writers("account.move", "_compute_a", "m3", ["foreign_balance", "no_lo_escribe_nadie"], BASELINE)
        self.assertEqual(list(out), ["foreign_balance"])
        self.assertEqual(out["foreign_balance"], [("account.move", "_compute_a", "m1"), ("account.move", "_sync", "m2")])

    def test_upstream_origin_candidates_come_from_ancestor_modules(self):
        up = Q.upstream_writers("account.move", "_compute_a", "m3", ["foreign_balance"], BASELINE, {"m1"})
        self.assertEqual(up, {"m1": ["foreign_balance"]})
        self.assertEqual(Q.upstream_writers("account.move", "_compute_a", "m3", ["foreign_balance"], BASELINE, set()), {})


def catalog_with(**classes):
    return {"tests": [], "clases": {k: [{"bases": [], "modulo": "m", "repo": "r", "archivo": "f", "setup": v}] for k, v in classes.items()}}


COMMON_OLD = '''
class Common(TransactionCase):
    def setUp(self):
        self.p = self.env["res.partner"].create({})
    def _make(self):
        return self.env["account.move"].create({})
'''


class SetupReuseTests(unittest.TestCase):
    def test_changing_a_shared_helper_marks_shared_setup(self):
        new = COMMON_OLD.replace('create({})\n', 'create({"x": 1})\n', 1)
        _, shared = Q.setup_findings(COMMON_OLD, new, None)
        self.assertEqual(shared, [{"clase": "Common", "metodos": ["setUp"]}])
        _, shared = Q.setup_findings(COMMON_OLD, COMMON_OLD.replace("def _make", "def _make2"), None)
        self.assertEqual(shared[0]["metodos"], ["_make", "_make2"])

    def test_adding_tests_to_a_class_is_not_a_setup_change(self):
        _, shared = Q.setup_findings(COMMON_OLD, COMMON_OLD + "    def test_x(self):\n        self.assertTrue(self._make())\n", None)
        self.assertEqual(shared, [])

    def test_new_class_with_only_transactioncase_is_told_to_reuse_existing_setup(self):
        new = '''
class TestNew(TransactionCase):
    def test_flow(self):
        p = self.env["res.partner"].create({})
        m = self.env["account.move"].create({})
        self.assertTrue(m and p)
'''
        cat = catalog_with(Common=["res.partner", "account.move"], Otro=["hr.payslip"])
        findings, _ = Q.setup_findings("", new, cat)
        self.assertEqual([f["tipo"] for f in findings], ["NO-REUTILIZA-SETUP"])
        self.assertIn("`Common`", findings[0]["detalle"])
        self.assertNotIn("Otro", findings[0]["detalle"])

    def test_inheriting_any_repo_setup_or_core_common_is_reuse(self):
        for base in ("Common", "AccountTestInvoicingCommon"):
            new = f'''
class TestNew({base}):
    def test_flow(self):
        self.env["res.partner"].create({{}})
        self.env["account.move"].create({{}})
        self.assertTrue(1 + 1)
'''
            self.assertEqual(Q.setup_findings("", new, catalog_with(Common=["res.partner", "account.move"]))[0], [])

    def test_no_suggestion_without_enough_overlap_or_catalog(self):
        new = 'class T(TransactionCase):\n    def test_a(self):\n        self.env["res.partner"].create({})\n        self.assertTrue(1)\n'
        self.assertEqual(Q.setup_findings("", new, catalog_with(Common=["res.partner", "account.move"]))[0], [])
        self.assertEqual(Q.setup_findings("", new, None)[0], [])


class SurgicalTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWorkspace()
        self.addCleanup(self.w.cleanup)
        self.w.branch(self.w.core, "fix-ti_70001-x")

    def metrics(self):
        base = git(self.w.core, "rev-parse", "HEAD~1").stdout.strip()
        return Q.diff_metrics(self.w.core, f"{base}..HEAD")

    def test_formatting_only_changes_are_noise(self):
        text = helpers.BASE_MODEL.replace("    def _prepare(self):\n        return {}", "    def _prepare(self):\n\n        return   {}")
        text = text.replace("def _do_thing(self):\n        return 1", "def _do_thing(self):\n        return   1")
        self.w.write(self.w.core, "base_mod/models/move.py", text)
        self.w.commit(self.w.core, "formato")
        m = self.metrics()
        self.assertGreater(m["ruido"], 0.4)

    def test_real_change_has_no_noise_and_classifies_files(self):
        self.w.write(self.w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("return 1", "return 11"))
        self.w.write(self.w.core, "base_mod/tests/test_x.py", "x = 1\n")
        self.w.write(self.w.core, "openspec/x.md", "texto\n")
        self.w.commit(self.w.core, "fix")
        m = self.metrics()
        self.assertEqual((m["prod"], m["test"], m["doc"]), (2, 1, 1))
        self.assertEqual(m["ruido"], 0.0)

    def test_flags_no_tests_big_dispersed_and_stale_manifest(self):
        res = {"modulos_tocados": ["a", "b", "c"], "miembros_tocados": [
            {"modelo": f"m{i}", "miembro": f"x{i}", "eliminado": False} for i in range(7)]}
        flags = dict(Q.surgical_flags({"prod": 300, "ruido": 0.5, "test": 0, "doc": 0}, res, False, [("a", "19.0.1.0.0")]))
        self.assertTrue({"SIN-TESTS", "GRANDE", "RUIDO-DE-FORMATO", "DISPERSO", "MANIFIESTO-SIN-VERSION"} <= set(flags))
        self.assertEqual(Q.surgical_flags({"prod": 5, "ruido": 0.0, "test": 3, "doc": 0},
                                          {"modulos_tocados": ["a"], "miembros_tocados": []}, True, []), [])

    def test_manifest_version_must_increase_for_touched_modules(self):
        self.w.write(self.w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace("return 1", "return 11"))
        self.w.commit(self.w.core, "fix sin versión")
        base = git(self.w.core, "rev-parse", "HEAD~1").stdout.strip()
        self.assertEqual(Q.manifest_versions(self.w.core, f"{base}..HEAD", ["base_mod"]), [("base_mod", "19.0.1.0.0")])
        self.w.write(self.w.core, "base_mod/__manifest__.py", helpers.MANIFEST.replace("19.0.1.0.0", "19.0.1.0.1") % ("base_mod", '["ent_mod"]'))
        self.w.commit(self.w.core, "versión")
        self.assertEqual(Q.manifest_versions(self.w.core, f"{base}..HEAD", ["base_mod"]), [])


class ReportIntegrationTests(unittest.TestCase):
    def test_report_has_quality_section_with_every_part(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        w.branch(w.core, "fix-ti_70002-x")
        w.write(w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace(
            "    def _prepare(self):\n        return {}",
            "    def _prepare(self):\n        res = super()._prepare()\n        for rec in self:\n            rec.amount_total = 0\n        return res"))
        w.commit(w.core, "[FIX] sin tests #70002")
        out = guardian(w.core, "--no-container").stdout
        part = out.split("## 3g")[1].split("## 3e")[0]
        self.assertIn("**SIN-TESTS**", part)
        self.assertIn("**MANIFIESTO-SIN-VERSION**", part)
        self.assertIn("**AJUSTE-TRAS-SUPER**", part)
        self.assertIn("Origen vs síntoma", part)


if __name__ == "__main__":
    unittest.main()
