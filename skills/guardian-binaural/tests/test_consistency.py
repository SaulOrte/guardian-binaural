"""Coherencia entre invariantes: choques, falsos positivos conocidos y candidatas."""
import unittest

from tests import helpers  # noqa: F401

import consistency as gc  # noqa: E402


def inv(id_, origen="spec", texto="", guards=(), modulos=("m",), regla=None):
    return {"id": id_, "origen": origen, "texto": texto, "detalle": texto,
            "regla": regla or id_, "guards": list(guards), "modulos": list(modulos)}


MEMBERS = {"x.move.field:tolerance": {}, "x.move._compute_total": {}, "x.move.field:amount_total": {}}


def kinds(F, nivel=None):
    return {(f["nivel"], f["tipo"]) for f in F if nivel is None or f["nivel"] == nivel}


class StructuralTests(unittest.TestCase):
    def test_duplicate_id_is_error(self):
        F = gc.analyze([inv("A"), inv("A")], MEMBERS)
        self.assertIn(("ERROR", "id_duplicado"), kinds(F))

    def test_orphan_guard_is_error(self):
        F = gc.analyze([inv("A", guards=["x.move._no_existe"])], MEMBERS)
        self.assertIn(("ERROR", "guard_huerfano"), kinds(F))

    def test_clean_set_has_no_errors_or_reviews(self):
        F = gc.analyze([inv("A", guards=["x.move._compute_total"]),
                        inv("B", guards=["x.move.field:tolerance"])], MEMBERS)
        self.assertFalse(kinds(F, "ERROR") | kinds(F, "REVISAR"))

    def test_shared_zone_is_info_not_conflict(self):
        F = gc.analyze([inv("A", guards=["x.move._compute_total"], modulos=["m1"]),
                        inv("B", guards=["x.move._compute_total"], modulos=["m2"])], MEMBERS)
        self.assertEqual(kinds(F), {("INFO", "zona_compartida")})

    def test_generic_methods_are_not_shared_zones(self):
        members = {"x.move.create": {}}
        F = gc.analyze([inv("A", guards=["x.move.create"], modulos=["m1"]),
                        inv("B", guards=["x.move.create"], modulos=["m2"])], members)
        self.assertEqual(kinds(F), set())


class ContradictionTests(unittest.TestCase):
    TOL_A = "La edición SOLO DEBE (MUST) aplicarse si el delta no supera `tolerance` configurada, por defecto 0,03."
    TOL_B = "La edición manual de `tolerance` DEBE aceptar deltas configurada de hasta 0,50 de diferencia."

    def test_different_figures_vs_candidate_is_review(self):
        a = inv("SPEC1", texto=self.TOL_A, guards=["x.move.field:tolerance"])
        c = inv("CAND", origen="candidata", texto=self.TOL_B, guards=["x.move.field:tolerance"])
        F = gc.analyze([a, c], MEMBERS, only_ids={"CAND"})
        self.assertIn(("REVISAR", "cifras_distintas"), kinds(F))

    def test_spec_vs_spec_is_only_info(self):
        a = inv("S1", texto=self.TOL_A, guards=["x.move.field:tolerance"])
        b = inv("S2", texto=self.TOL_B, guards=["x.move.field:tolerance"])
        self.assertEqual(kinds(gc.analyze([a, b], MEMBERS)), {("INFO", "cifras_distintas")})

    def test_same_figure_is_not_a_conflict(self):
        a = inv("S1", origen="candidata", texto=self.TOL_A, guards=["x.move.field:tolerance"])
        b = inv("S2", origen="candidata", texto=self.TOL_A.replace("SOLO ", ""), guards=["x.move.field:tolerance"])
        self.assertFalse(kinds(gc.analyze([a, b], MEMBERS), "REVISAR"))

    def test_opposite_polarity_between_human_texts(self):
        a = inv("C1", origen="candidata", guards=["x.move._compute_total"],
                texto="El cálculo `_compute_total` DEBE recalcular siempre los impuestos de cada línea al publicar.")
        b = inv("C2", origen="candidata", guards=["x.move._compute_total"],
                texto="El cálculo `_compute_total` NO DEBE recalcular los impuestos de cada línea al publicar.")
        self.assertIn(("REVISAR", "polaridad_opuesta"), kinds(gc.analyze([a, b], MEMBERS)))

    def test_code_text_never_triggers_polarity(self):
        code = inv("CODE:1", origen="codigo", guards=["x.move._compute_total"],
                   texto="Al guardar, `_compute_total` valida los impuestos de cada línea y calcula el total.")
        spec = inv("SPEC:1", origen="spec", guards=["x.move._compute_total"],
                   texto="El cálculo `_compute_total` NO DEBE recalcular los impuestos de cada línea al guardar.")
        self.assertNotIn("polaridad_opuesta", {f["tipo"] for f in gc.analyze([code, spec], MEMBERS)})

    def test_l10n_and_ticket_numbers_are_not_figures(self):
        self.assertEqual(gc._nums("módulo l10n_xx_demo ticket 15923 y PR 1163"), set())
        self.assertEqual(gc._nums("tolerancia 0,03 y 75%"), {"0.03", "75"})
        self.assertEqual(gc._nums("100.0 y 100%"), {"100"})

    def test_spec_default_differs_from_code_default(self):
        spec = inv("SPEC:t", texto="`tolerance` DEBE tener por defecto 0,05.", guards=["x.move.field:tolerance"])
        campos = {"x.move.field:tolerance": {"modulo": "m", "default": 0.03}}
        F = gc.analyze([spec], MEMBERS, campos=campos)
        self.assertIn(("REVISAR", "spec_vs_codigo"), kinds(F))
        ok = inv("SPEC:t2", texto="`tolerance` DEBE tener por defecto 0,03.", guards=["x.move.field:tolerance"])
        self.assertNotIn("spec_vs_codigo", {f["tipo"] for f in gc.analyze([ok], MEMBERS, campos=campos)})

    def test_member_name_with_dotted_model(self):
        self.assertEqual(gc._member_name("account.move.field:mf_serial"), "mf_serial")
        self.assertEqual(gc._member_name("account.move._sync_tax_lines"), "_sync_tax_lines")


if __name__ == "__main__":
    unittest.main()
