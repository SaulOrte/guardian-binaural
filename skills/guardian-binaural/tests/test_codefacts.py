"""Hechos del código (AST): lo que el código HACE es la fuente de verdad."""
import unittest

from tests import helpers

import codefacts as cf  # noqa: E402
import sync as gs  # noqa: E402


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.base = cf.extract(helpers.BASE_MODEL, "base_mod")
        self.child = cf.extract(helpers.CHILD_MODEL, "child_mod")

    def members(self, facts):
        return {(m["model"], m["member"]): m for m in facts["members"]}

    def test_constrains_extracted_with_condition_and_message(self):
        inv = next(i for i in self.base["invs"] if i["kind"] == "constrains")
        self.assertEqual(inv["name"], "_check_positive")
        self.assertIn("amount_untaxed", inv["fields"])
        self.assertIn("< 0", inv["texto"])
        self.assertIn("negativo", inv["texto"])

    def test_stored_computed_field_becomes_derivation_with_depends(self):
        inv = next(i for i in self.base["invs"] if i["kind"] == "derivacion")
        self.assertEqual(inv["name"], "amount_total")
        self.assertEqual(sorted(inv["fields"]), ["amount_tax", "amount_untaxed"])

    def test_super_detection(self):
        m = self.members(self.child)
        self.assertTrue(m[("x.move", "_compute_total")]["super"])
        self.assertFalse(m[("x.move", "_do_thing")]["super"])

    def test_numeric_default_and_purpose_extracted(self):
        m = self.members(self.base)
        self.assertEqual(m[("x.move", "field:tolerance")]["default"], 0.03)
        self.assertEqual(m[("x.move", "field:amount_total")]["help"], "Total = base + impuesto")
        self.assertIn("Total del documento", m[("x.move", "_compute_total")]["doc"])

    def test_computed_fields_listed_for_graph(self):
        names = {f["name"]: f for f in self.child["fields"]}
        self.assertEqual(names["foreign_total"]["deps"], ["amount_total"])

    def test_syntax_error_does_not_crash(self):
        self.assertEqual(cf.extract("def (:", "m"), {"members": [], "fields": [], "invs": []})

    def test_sql_constraints_both_styles(self):
        src = ('class A(models.Model):\n    _name = "a.a"\n'
               '    _sql_constraints = [("uniq_n", "unique(name)", "Duplicado")]\n'
               '    _uniq_x = models.Constraint("unique(code)", "Código duplicado")\n')
        kinds = [(i["kind"], i["name"]) for i in cf.extract(src, "m")["invs"]]
        self.assertIn(("sql", "uniq_n"), kinds)
        self.assertIn(("sql", "_uniq_x"), kinds)


class ChainTests(unittest.TestCase):
    def test_chain_lists_overrides_without_super(self):
        members = {("x.move", "_do_thing"): {"base_mod": {"h": "1", "super": False},
                                              "child_mod": {"h": "2", "super": False}},
                   ("x.move", "_compute_total"): {"base_mod": {"h": "1", "super": False},
                                                   "child_mod": {"h": "2", "super": True}},
                   ("x.move", "create"): {"a": {"h": "1", "super": True}, "b": {"h": "1", "super": True}},
                   ("x.move", "solo_uno"): {"a": {"h": "1", "super": False}}}
        manifests = {"base_mod": {"depends": []}, "child_mod": {"depends": ["base_mod"]}}
        chains = {c["member"]: c for c in cf.chain_invariants(members, manifests)}
        self.assertEqual(set(chains), {"_do_thing", "_compute_total"})  # genéricos y únicos fuera
        self.assertEqual(chains["_do_thing"]["sin_super"], ["child_mod"])  # la raíz no cuenta
        self.assertIn("SIN llamar a super()", chains["_do_thing"]["texto"])
        self.assertIn("todas las sobrescrituras llaman a super()", chains["_compute_total"]["texto"])


class GraphAndSpecTests(unittest.TestCase):
    def test_dependency_edges_and_compute_map(self):
        computed = [{"model": "x.move", "name": "amount_total", "compute": "_compute_total",
                     "stored": True, "deps": ["amount_untaxed", "amount_tax"]},
                    {"model": "x.move", "name": "foreign_total", "compute": "_compute_foreign",
                     "stored": True, "deps": ["amount_total"]},
                    {"model": "x.line", "name": "sub", "compute": "_c", "stored": True,
                     "deps": ["move_id.amount_total"]}]
        graph, computa = gs.build_graph(computed)
        self.assertIn("x.move.field:foreign_total", graph["x.move.field:amount_total"])
        self.assertIn("x.line.field:sub", graph["x.move.field:amount_total"])
        self.assertEqual(computa["x.move._compute_total"], ["x.move.field:amount_total"])

    def test_spec_requirements_become_support_invariants_with_guards(self):
        by_name = {"_compute_total": [("x.move", {"base_mod": {}})],
                   "field:amount_total": [("x.move", {"base_mod": {}})]}
        invs = gs.parse_spec("base_mod", helpers.SPEC, by_name)
        self.assertEqual(len(invs), 2)
        first = invs[0]
        self.assertEqual(first["origen"], "spec")
        self.assertIn("x.move._compute_total", first["guards"])
        self.assertTrue(first["id"].startswith("SPEC:base_mod:"))
        self.assertIsNone(first["check"])

    def test_slug_strips_accents(self):
        self.assertEqual(gs.slug("Términos de pago"), "terminos-de-pago")


if __name__ == "__main__":
    unittest.main()
