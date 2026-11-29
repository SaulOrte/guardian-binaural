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
