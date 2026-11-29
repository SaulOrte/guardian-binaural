"""Partes puras del motor (se ejecuta dentro de Odoo): mutaciones y cono. Sin Odoo."""
import unittest

from tests import helpers

import runner as R  # noqa: E402


def load_engine():
    """Carga las funciones del motor sin ejecutar su última línea (que necesita `env` de odoo shell)."""
    src = R.ENGINE.read_text().split("\nmain(env, __SCENARIO_SRC__")[0]
    ns = {}
    exec(compile(src, "engine", "exec"), ns)
    return ns


E = load_engine()
INPUTS = {"date": "2026-03-10", "lines": [[3, 33.333], [7, 12.5], [1, 99.99]]}


class MutationGenerationTests(unittest.TestCase):
    def test_deterministic_and_capped(self):
        a, b = E["gen_mutations"](INPUTS, 12), E["gen_mutations"](INPUTS, 12)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 12)

    def test_covers_each_kind_before_repeating(self):
        names = [n for n, _ in E["gen_mutations"](INPUTS, 8)]
        self.assertTrue(any(n.endswith("*2") for n in names))
        self.assertTrue(any(n.endswith("+17.31") for n in names))
        self.assertTrue(any("quitada" in n for n in names))
        self.assertTrue(any("duplicada" in n for n in names))

    def test_each_mutation_changes_exactly_one_thing(self):
        inputs = E["_thaw"](INPUTS)
        for name, mutated in E["gen_mutations"](inputs, 40):
            self.assertNotEqual(mutated, inputs, name)
        by = dict(E["gen_mutations"](inputs, 40))
        self.assertEqual(by["lines.0.0*2"]["lines"][0], [6, 33.333])
        self.assertEqual(by["lines.0.0*2"]["lines"][1:], inputs["lines"][1:])
        self.assertEqual(len(by["lines[0] quitada"]["lines"]), 2)
        self.assertEqual(len(by["lines[0] duplicada"]["lines"]), 4)

    def test_original_inputs_are_never_mutated_in_place(self):
        inputs = E["_thaw"](INPUTS)
        snapshot = __import__("copy").deepcopy(inputs)
        E["gen_mutations"](inputs, 40)
        self.assertEqual(inputs, snapshot)

    def test_single_line_cannot_be_dropped_and_booleans_are_not_numbers(self):
        names = [n for n, _ in E["gen_mutations"]({"lines": [[1, 2.0]], "flag": True}, 40)]
        self.assertFalse(any("quitada" in n for n in names))
        self.assertFalse(any(n.startswith("flag") for n in names))

    def test_thaw_turns_tuples_into_lists(self):
        self.assertEqual(E["_thaw"]({"l": [(1, 2), (3, 4)]}), {"l": [[1, 2], [3, 4]]})


class Field:
    def __init__(self, compute=None, deps=()):
        self.compute, self._deps = compute, deps

    def get_depends(self, model):
        return self._deps, ()


class Model:
    def __init__(self, **fields):
        self._fields = fields


class FakeEnv:
    def __init__(self, models):
        self.registry = {i: m for i, m in enumerate(models)}


class ConeTests(unittest.TestCase):
    def test_closure_follows_dotted_dependencies_across_models(self):
        env = FakeEnv([
            Model(price_unit=Field(), price_subtotal=Field("_c", ("price_unit", "quantity")), quantity=Field()),
            Model(amount_untaxed=Field("_t", ("line_ids.price_subtotal",)), line_ids=Field(),
                  amount_total=Field("_t", ("amount_untaxed", "amount_tax")), amount_tax=Field(), memo=Field()),
        ])
        cone = E["compute_cone"](env, ["price_unit", "no_es_campo"])
        self.assertEqual(cone, ["amount_total", "amount_untaxed", "price_subtotal", "price_unit"])

    def test_unrelated_fields_are_not_in_the_cone(self):
        env = FakeEnv([Model(a=Field(), b=Field("_c", ("a",)), z=Field("_c", ("memo",)), memo=Field())])
        self.assertEqual(E["compute_cone"](env, ["a"]), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
