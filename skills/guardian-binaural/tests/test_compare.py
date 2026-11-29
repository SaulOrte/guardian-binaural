"""Comparador del runner: equivalencia de caminos y regresión base vs cambio (lógica pura)."""
import unittest

from tests import helpers  # noqa: F401

import compare as C  # noqa: E402


def obs(total=100.0, tax=16.0, lines=None):
    return {"amount_total": total, "amount_tax": tax,
            "lines": lines if lines is not None else [{"balance": 84.0}, {"balance": 16.0}]}


def result(**paths):
    return {"paths": paths, "errors": {}}


class DiffTests(unittest.TestCase):
    def test_numbers_within_tolerance_are_equal(self):
        self.assertEqual(C.diff_obs({"a": 1.000}, {"a": 1.004}, tol=0.005), [])
        self.assertEqual(C.diff_obs({"a": 1.000}, {"a": 1.011}, tol=0.005), [("a", 1.0, 1.011)])

    def test_one_cent_is_a_finding_with_default_tolerance(self):
        self.assertTrue(C.diff_obs({"t": 47.2}, {"t": 47.19}))

    def test_nested_paths_missing_keys_and_list_length(self):
        d = C.diff_obs({"lines": [{"b": 1}], "x": 1}, {"lines": [{"b": 1}, {"b": 2}]})
        routes = {r for r, _, _ in d}
        self.assertIn("lines[len]", routes)
        self.assertIn("x", routes)

    def test_strings_and_bool_are_compared_exactly(self):
        self.assertEqual(C.diff_obs({"s": "posted"}, {"s": "draft"}), [("s", "posted", "draft")])
        self.assertEqual(C.diff_obs({"f": True}, {"f": False}), [("f", True, False)])


class EquivalenceTests(unittest.TestCase):
    def test_equivalent_and_divergent_paths(self):
        r = result(scratch=obs(), edit=obs(), recalc=obs(tax=15.99))
        eq = C.equivalence(r)
        self.assertEqual(eq["edit"], [])
        self.assertEqual([x[0] for x in eq["recalc"]], ["amount_tax"])

    def test_path_error_is_reported(self):
        r = {"paths": {"scratch": obs()}, "errors": {"form": "Traceback boom"}}
        self.assertEqual(C.equivalence(r)["form"][0][0], "ERROR")

    def test_reference_failure_is_reported_for_every_path(self):
        r = {"paths": {"edit": obs()}, "errors": {"scratch": "boom"}}
        self.assertEqual(C.equivalence(r)["edit"][0][0], "ERROR")


class RegressionTests(unittest.TestCase):
    def v(self, base, head):
        return {(x["tipo"], x["camino"]) for x in C.regression(base, head)}

    def test_no_change_is_clean(self):
        r = result(scratch=obs(), edit=obs())
        self.assertEqual(C.regression(r, r), [])

    def test_reference_change_is_behavior_change(self):
        base, head = result(scratch=obs(), edit=obs()), result(scratch=obs(total=101.0), edit=obs(total=101.0))
        self.assertEqual(self.v(base, head), {("CAMBIO-DE-COMPORTAMIENTO", "scratch")})

    def test_consistency_broken_only_in_head(self):
        base, head = result(scratch=obs(), edit=obs()), result(scratch=obs(), edit=obs(tax=15.0))
        self.assertEqual(self.v(base, head), {("REGRESION-CONSISTENCIA", "edit")})

    def test_preexisting_divergence_is_not_blamed(self):
        both = result(scratch=obs(), recalc=obs(tax=15.99))
        self.assertEqual(self.v(both, both), {("PREEXISTENTE", "recalc")})

    def test_worsened_preexisting_divergence_is_a_regression(self):
        base = result(scratch=obs(), recalc=obs(tax=15.99))      # 1 centavo en la base
        head = result(scratch=obs(), recalc=obs(tax=15.50))      # el cambio lo empeora a 50 centavos
        self.assertEqual(self.v(base, head), {("REGRESION-CONSISTENCIA", "recalc")})

    def test_new_divergence_route_on_top_of_preexisting_is_a_regression(self):
        base = result(scratch=obs(), recalc=obs(tax=15.99))
        head = result(scratch=obs(), recalc=obs(tax=15.99, total=99.0))
        self.assertEqual(self.v(base, head), {("REGRESION-CONSISTENCIA", "recalc")})

    def test_improvement_is_reported(self):
        base = result(scratch=obs(), recalc=obs(tax=15.99))
        head = result(scratch=obs(), recalc=obs())
        self.assertEqual(self.v(base, head), {("MEJORA", "recalc")})

    def test_reference_error_short_circuits(self):
        base = {"paths": {}, "errors": {"scratch": "boom"}}
        head = result(scratch=obs())
        out = C.regression(base, head)
        self.assertEqual([x["tipo"] for x in out], ["ERROR"])

    def test_exit_code_rules(self):
        self.assertEqual(C.worst([]), 0)
        self.assertEqual(C.worst([{"tipo": "PREEXISTENTE"}, {"tipo": "MEJORA"}]), 0)
        self.assertEqual(C.worst([{"tipo": "REGRESION-CONSISTENCIA"}]), 1)
        self.assertEqual(C.worst([{"tipo": "CAMBIO-DE-COMPORTAMIENTO"}]), 1)
        self.assertEqual(C.worst([{"tipo": "ERROR"}]), 1)

    def test_rendering_mentions_paths_and_values(self):
        eq = C.equivalence(result(scratch=obs(), recalc=obs(tax=15.99)))
        txt = C.render_equivalence("demo", eq)
        self.assertIn("**DIFIERE** `recalc`", txt)
        self.assertIn("16.0 ≠ 15.99", txt)


if __name__ == "__main__":
    unittest.main()


class IdentityTests(unittest.TestCase):
    GOOD = {"amount_untaxed": 100.0, "amount_tax": 16.0, "amount_total": 116.0,
            "lines": [{"balance": 116.0, "debit": 116.0, "credit": 0.0, "amount_currency": 116.0},
                      {"balance": -116.0, "debit": 0.0, "credit": 116.0, "amount_currency": -116.0}]}

    def test_good_document_has_no_broken_identities(self):
        self.assertEqual(C.identities(self.GOOD), [])

    def test_each_identity_is_detected(self):
        import copy
        bad = copy.deepcopy(self.GOOD)
        bad["amount_total"] = 117.0
        bad["lines"][1]["balance"] = -115.0
        bad["lines"][1]["credit"] = 115.0
        bad["lines"][1]["amount_currency"] = -115.0
        names = {n for n, _ in C.identities(bad)}
        self.assertEqual(names, {"asiento-no-cuadra", "debe-distinto-haber", "moneda-no-cuadra",
                                 "total-no-es-base-mas-impuesto"})

    def test_missing_keys_do_not_raise_false_alarms(self):
        self.assertEqual(C.identities({"lines": []}), [])
        self.assertEqual(C.identities({"amount_total": 5.0}), [])

    def test_path_identities_reports_per_path(self):
        import copy
        bad = copy.deepcopy(self.GOOD)
        bad["lines"][0]["balance"] = 117.0
        res = {"paths": {"scratch": self.GOOD, "edit": bad}}
        self.assertEqual(list(C.path_identities(res)), ["edit"])


def mut(baseline_total=100.0, fresh_total=200.0, edited_total=200.0, ident_ok=True):
    def o(total):
        return {"amount_total": total, "lines": [{"balance": total}, {"balance": -total}]}
    return {"baseline": o(baseline_total), "fresh": o(fresh_total), "edited": o(edited_total)}


class MutationTests(unittest.TestCase):
    def test_consistent_sensitive_mutation_has_no_findings(self):
        self.assertEqual(C.mutation_findings({"mutations": {"qty*2": mut()}}), [])

    def test_inconsistent_mutation(self):
        f = C.mutation_findings({"mutations": {"qty*2": mut(edited_total=201.0)}})
        self.assertEqual([x["tipo"] for x in f], ["INCONSISTENTE"])

    def test_dead_dependency_no_effect(self):
        f = C.mutation_findings({"mutations": {"x": mut(fresh_total=100.0, edited_total=100.0)}})
        self.assertEqual([x["tipo"] for x in f], ["SIN-EFECTO"])

    def test_broken_identity_after_mutation(self):
        m = mut()
        m["edited"]["lines"][1]["balance"] = -150.0
        types = {x["tipo"] for x in C.mutation_findings({"mutations": {"q": m}})}
        self.assertIn("INVARIANTE-ROTA", types)
        self.assertIn("INCONSISTENTE", types)

    def test_mutation_error_is_reported(self):
        f = C.mutation_findings({"mutations": {"q": {"error": "Traceback boom"}}})
        self.assertEqual(f[0]["tipo"], "ERROR")

    def test_regression_marks_new_preexisting_and_resolved(self):
        base = {"mutations": {"a": mut(edited_total=201.0), "b": mut(edited_total=201.0), "c": mut()}}
        head = {"mutations": {"a": mut(edited_total=201.0), "b": mut(), "c": mut(edited_total=250.0)}}
        out = {(f["mutacion"], f["estado"]) for f in C.mutation_regression(base, head)}
        self.assertEqual(out, {("a", "PREEXISTENTE"), ("b", "RESUELTO"), ("c", "NUEVO")})

    def test_worst_counts_only_new_mutation_findings(self):
        self.assertEqual(C.worst([{"tipo": "INCONSISTENTE", "estado": "PREEXISTENTE"}]), 0)
        self.assertEqual(C.worst([{"tipo": "INCONSISTENTE", "estado": "NUEVO"}]), 1)
        self.assertEqual(C.worst([{"tipo": "INVARIANTE-ROTA"}]), 1)
        self.assertEqual(C.worst([{"tipo": "INVARIANTE-ROTA", "estado": "PREEXISTENTE"}]), 0)
        self.assertEqual(C.worst([{"tipo": "INCONSISTENTE", "estado": "RESUELTO"}]), 0)

    def test_render_is_capped_and_summarized(self):
        f = [{"tipo": "INCONSISTENTE", "mutacion": f"m{i}", "detalle": "x", "estado": "NUEVO"} for i in range(20)]
        txt = C.render_mutations("e", f, limit=5)
        self.assertIn("resumen: 20 INCONSISTENTE [NUEVO]", txt)
        self.assertIn("y 15 hallazgos más", txt)


class IntentTests(unittest.TestCase):
    def test_classify_by_field_name(self):
        rel, col = C.classify_change([("amount_tax", 1, 2), ("lines[1].balance", 1, 2), ("state", "a", "b")],
                                     {"amount_tax", "balance"})
        self.assertEqual([r for r, _, _ in rel], ["amount_tax", "lines[1].balance"])
        self.assertEqual([r for r, _, _ in col], ["state"])

    def test_related_change_does_not_fail_but_collateral_does(self):
        base = result(scratch=obs(), edit=obs())
        head_rel = result(scratch=obs(tax=17.0), edit=obs(tax=17.0))
        out = C.regression(base, head_rel, related_tokens={"amount_tax"})
        self.assertEqual({v["tipo"] for v in out}, {"CAMBIO-RELACIONADO"})
        self.assertEqual(C.worst(out), 0)
        out = C.regression(base, head_rel, related_tokens={"otra_cosa"})
        self.assertEqual({v["tipo"] for v in out}, {"CAMBIO-COLATERAL"})
        self.assertEqual(C.worst(out), 1)

    def test_mixed_change_reports_both_parts(self):
        base = result(scratch=obs(), edit=obs())
        head = result(scratch=obs(total=101.0, tax=17.0), edit=obs(total=101.0, tax=17.0))
        out = C.regression(base, head, related_tokens={"amount_tax"})
        self.assertEqual({v["tipo"] for v in out}, {"CAMBIO-RELACIONADO", "CAMBIO-COLATERAL"})

    def test_without_tokens_behaviour_is_unclassified_and_fails(self):
        base, head = result(scratch=obs(), edit=obs()), result(scratch=obs(tax=17.0), edit=obs(tax=17.0))
        self.assertEqual({v["tipo"] for v in C.regression(base, head)}, {"CAMBIO-DE-COMPORTAMIENTO"})


class ExistingTestsComparison(unittest.TestCase):
    def run_(self, base, head):
        return {(f["tipo"], f["test"]) for f in C.tests_regression(base, head)}

    def t(self, ran, failed=()):
        return {"ran": list(ran), "failed": {x: "FAIL" for x in failed}, "resumen": None}

    def test_new_failure_preexisting_fixed_and_removed(self):
        base = self.t(["a", "b", "c", "gone"], failed=["b", "c"])
        head = self.t(["a", "b", "c", "new"], failed=["a", "b", "new"])
        self.assertEqual(self.run_(base, head),
                         {("NUEVA-FALLA", "a"), ("NUEVA-FALLA", "new"), ("PREEXISTENTE", "b"),
                          ("ARREGLADA", "c"), ("ELIMINADO", "gone")})

    def test_new_test_failure_says_new_test(self):
        out = C.tests_regression(self.t(["a"]), self.t(["a", "n"], failed=["n"]))
        self.assertEqual(out[0]["detalle"], "test nuevo")

    def test_exit_code(self):
        self.assertEqual(C.tests_worst([{"tipo": "PREEXISTENTE"}, {"tipo": "ARREGLADA"}]), 0)
        self.assertEqual(C.tests_worst([{"tipo": "NUEVA-FALLA"}]), 1)
        self.assertEqual(C.tests_worst([{"tipo": "ELIMINADO"}]), 1)

    def test_render_mentions_counts(self):
        txt = C.render_tests(["m"], self.t(["a"]), self.t(["a", "b"], failed=["b"]),
                             C.tests_regression(self.t(["a"]), self.t(["a", "b"], failed=["b"])))
        self.assertIn("1 tests, 0 con falla · cambio: 2 tests, 1 con falla", txt)
        self.assertIn("**NUEVA-FALLA** `b`", txt)


class ReachTests(unittest.TestCase):
    DOWN = {"sale.order.line": ["amount_invoiced"], "account.payment": ["is_matched"]}
    UP = {"account.move.line": ["price_unit"], "purchase.order": ["invoice_status"]}
    FLOW = {"account.move": 0, "sale.order": 1, "purchase.order": 1}

    def test_both_directions_are_reported(self):
        txt = C.render_reach("e", self.DOWN, ["account.move"], self.UP, self.FLOW)
        self.assertIn("hacia adelante", txt)
        self.assertIn("hacia atrás", txt)
        self.assertIn("vecindad de flujo", txt)
        self.assertIn("`sale.order.line` (amount_invoiced)", txt)
        self.assertIn("`purchase.order` (invoice_status)", txt)

    def test_commercial_models_reached_in_any_direction_and_not_observed_are_flagged(self):
        txt = C.render_reach("e", self.DOWN, ["account.move"], self.UP, self.FLOW)
        self.assertIn("SIN OBSERVAR (impacto no verificado en OV/OC)", txt)
        for m in ("sale.order", "sale.order.line", "purchase.order"):
            self.assertIn(f"`{m}`", txt.split("SIN OBSERVAR")[1].split("\n")[0])

    def test_observed_models_are_not_flagged_and_prefix_covers_lines(self):
        txt = C.render_reach("e", self.DOWN, ["account.move", "sale.order", "purchase.order"], self.UP, self.FLOW)
        self.assertNotIn("SIN OBSERVAR", txt)  # sale.order cubre sale.order.line; purchase.order, el suyo

    def test_nothing_reached(self):
        self.assertIn("no alimenta ni depende", C.render_reach("e", {}, [], {}, {}))

    def test_cross_reach_helper(self):
        reach, blind = C.cross_reach({"a.b": [], "c": []}, ["a"])
        self.assertEqual((reach, blind), (["a.b", "c"], ["c"]))


class RobustnessTests(unittest.TestCase):
    def test_scenario_without_reference_path_is_an_error_not_a_crash(self):
        empty = {"paths": {}, "errors": {}}
        out = C.regression(empty, empty)
        self.assertEqual(out[0]["tipo"], "ERROR")
        self.assertIn("no define el camino de referencia", out[0]["detalle"])
        self.assertEqual(C.worst(out), 1)

    def test_reference_missing_only_in_head(self):
        out = C.regression(result(scratch=obs()), {"paths": {}, "errors": {}})
        self.assertEqual(out[0]["tipo"], "ERROR")
        self.assertIn("(cambio)", out[0]["detalle"])


class DiscriminationTests(unittest.TestCase):
    def t(self, ran, failed=()):
        return {"ran": list(ran), "failed": {x: "FAIL" for x in failed}, "resumen": None}

    def test_fail_before_pass_after(self):
        base = self.t(["good", "weak", "red", "gone"], failed=["good", "red"])
        head = self.t(["good", "weak", "red"], failed=["red"])
        out = {f["test"]: f["tipo"] for f in C.discrimination(["good", "weak", "red", "gone"], base, head)}
        self.assertEqual(out, {"good": "DISCRIMINA", "weak": "NO-DISCRIMINA", "red": "FALLA-EN-CAMBIO", "gone": "NO-EJECUTADO"})

    def test_exit_code_only_for_tests_failing_with_the_change(self):
        self.assertEqual(C.discrimination_worst([{"tipo": "NO-DISCRIMINA"}, {"tipo": "DISCRIMINA"}]), 0)
        self.assertEqual(C.discrimination_worst([{"tipo": "FALLA-EN-CAMBIO"}]), 1)

    def test_render(self):
        txt = C.render_discrimination([{"tipo": "DISCRIMINA", "test": "a", "detalle": "x"},
                                       {"tipo": "NO-DISCRIMINA", "test": "b", "detalle": "y"}])
        self.assertIn("1 DISCRIMINA, 1 NO-DISCRIMINA", txt)
        self.assertIn("**NO-DISCRIMINA** `b`", txt)
