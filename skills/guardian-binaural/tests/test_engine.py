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
    def __init__(self, compute=None, deps=(), type="float", comodel=None):
        self.compute, self._deps, self.type, self.comodel_name = compute, deps, type, comodel

    def get_depends(self, model):
        return self._deps, ()


class Model:
    def __init__(self, name="m", transient=False, **fields):
        self._name, self._fields, self._transient = name, fields, transient


class FakeEnv:
    def __init__(self, models):
        models = [m if m._name != "m" else Model(f"m{i}", **m._fields) for i, m in enumerate(models)]
        self.registry = {m._name: m for m in models}

    def __getitem__(self, name):
        return self.registry[name]


class ConeTests(unittest.TestCase):
    def test_closure_follows_dotted_dependencies_across_models(self):
        env = FakeEnv([
            Model("line", price_unit=Field(), price_subtotal=Field("_c", ("price_unit", "quantity")), quantity=Field()),
            Model("move", amount_untaxed=Field("_t", ("line_ids.price_subtotal",)), line_ids=Field(),
                  amount_total=Field("_t", ("amount_untaxed", "amount_tax")), amount_tax=Field(), memo=Field()),
        ])
        cone = E["compute_cone"](env, ["price_unit", "no_es_campo"])
        self.assertEqual(cone, ["amount_total", "amount_untaxed", "price_subtotal", "price_unit"])

    def test_unrelated_fields_are_not_in_the_cone(self):
        env = FakeEnv([Model("m", a=Field(), b=Field("_c", ("a",)), z=Field("_c", ("memo",)), memo=Field())])
        self.assertEqual(E["compute_cone"](env, ["a"]), ["a", "b"])

    def test_cone_reports_models_reached(self):
        env = FakeEnv([Model("line", price=Field()),
                       Model("order", total=Field("_t", ("order_line.price",)), order_line=Field()),
                       Model("other", z=Field())])
        names, by_model = E["_cone"](env, ["price"])
        self.assertEqual(by_model, {"order": ["total"]})


def two_flows():
    """order.line -> (invoice line); invoice.amount depende de line_ids.subtotal; subtotal de price_unit."""
    return FakeEnv([
        Model("order", amount=Field("_a", ("order_line.subtotal",)), order_line=Field(type="one2many", comodel="order.line")),
        Model("order.line", subtotal=Field("_s", ("price_unit",)), price_unit=Field(),
              order_id=Field(type="many2one", comodel="order"),
              invoice_line_ids=Field(type="many2many", comodel="inv.line")),
        Model("inv.line", price_unit=Field(), subtotal=Field("_s", ("price_unit", "qty")), qty=Field(),
              move_id=Field(type="many2one", comodel="inv")),
        Model("inv", total=Field("_t", ("line_ids.subtotal",)),
              line_ids=Field(type="one2many", comodel="inv.line")),
    ])


class UpstreamTests(unittest.TestCase):
    def test_up_cone_resolves_dotted_paths_through_relations(self):
        up = E["_cone_up"](two_flows(), ["total"], ["inv"])
        self.assertEqual(up, {"inv": ["line_ids"], "inv.line": ["price_unit", "qty", "subtotal"]})

    def test_up_cone_is_limited_to_touched_models(self):
        up = E["_cone_up"](two_flows(), ["subtotal"], ["order.line"])
        self.assertEqual(up, {"order.line": ["price_unit"]})

    def test_up_cone_ignores_non_computed_and_unknown_seeds(self):
        self.assertEqual(E["_cone_up"](two_flows(), ["qty", "inexistente"], []), {})


class FlowNeighborhoodTests(unittest.TestCase):
    def test_flow_links_models_that_no_depends_connects(self):
        # order.line <-> inv.line por una relación, sin ningún @api.depends entre ellos
        flow = E["_flow_models"](two_flows(), ["order.line"], hops=2)
        self.assertEqual(flow, {"order.line": 0, "inv.line": 1, "order": 1, "inv": 2})

    def test_hops_limit(self):
        self.assertEqual(set(E["_flow_models"](two_flows(), ["order.line"], hops=1)), {"order.line", "inv.line", "order"})

    def test_hubs_are_shown_but_not_traversed_and_noise_is_dropped(self):
        models = [Model("a", x=Field(type="many2one", comodel="hub")), Model("far", y=Field(type="many2one", comodel="hub")),
                  Model("ir.model", z=Field(type="many2one", comodel="a")),
                  Model("hub", **{f"r{i}": Field(type="many2one", comodel="far") for i in range(3)})]
        flow = E["_flow_models"](FakeEnv(models), ["a"], hops=2, hub_degree=1)
        self.assertEqual(flow, {"a": 0, "hub": 1})        # `far` queda detrás del hub; `ir.model` es ruido

    def test_transient_models_are_ignored(self):
        env = FakeEnv([Model("a", x=Field(type="many2one", comodel="wiz")),
                       Model("wiz", transient=True, y=Field(type="many2one", comodel="a"))])
        self.assertEqual(E["_flow_models"](env, ["a"]), {"a": 0, "wiz": 1})


if __name__ == "__main__":
    unittest.main()
