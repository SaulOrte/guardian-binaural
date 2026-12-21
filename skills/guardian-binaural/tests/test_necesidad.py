"""Campos nuevos frente al asistente de importación y señales de código que podría sobrar."""
import unittest

from tests import helpers
from tests.helpers import FakeWorkspace, guardian

import importables as IMP  # noqa: E402
import necesidad as NEC  # noqa: E402

FIELDS = '''
from odoo import fields, models


class M(models.Model):
    _inherit = "x.move"

    plain = fields.Char()
    calc = fields.Float(compute="_c")
    calc_rw = fields.Float(compute="_c", readonly=False)
    calc_inv = fields.Float(compute="_c", inverse="_i")
    rel = fields.Char(related="partner_id.name")
    ro = fields.Char(readonly=True)
'''


class OfferedTests(unittest.TestCase):
    def test_native_wizard_offers_only_writable_fields(self):
        d = {k[1]: IMP.offered(v) for k, v in IMP.field_defs(FIELDS).items()}
        self.assertEqual(d, {"plain": True, "calc": False, "calc_rw": True, "calc_inv": True,
                             "rel": False, "ro": False})

    def test_filter_mentions_field_by_name_or_prefix(self):
        self.assertTrue(IMP.mentions({"foreign_", "x"}, "foreign_rate"))
        self.assertTrue(IMP.mentions({"manually_set_rate"}, "manually_set_rate"))
        self.assertFalse(IMP.mentions({"foreign_", "_"}, "amount"))
        self.assertFalse(IMP.mentions({"line_ids", "other.model"}, "line_ids", "x.move"))
        self.assertTrue(IMP.mentions({"line_ids", "x.move"}, "line_ids", "x.move"))

    def test_render_always_asks_for_the_decision(self):
        out = IMP.render([{"modelo": "x.move", "campo": "plain", "modulo": "m", "tipo": "Char", "nuevo": True,
                           "ofrecido": True, "antes": None, "filtros": [], "hay_filtro": False,
                           "validaciones": ["m:_load_records"]}])
        self.assertIn("**nuevo** `x.move.plain`", out)
        self.assertIn("**lo ofrece**", out)
        self.assertIn("`m:_load_records`", out)
        self.assertIn("DECISIÓN-IMPORTACION pendiente", out)
        self.assertEqual(IMP.render([]), "_El cambio no agrega ni toca campos._")


BASE_SRC = '''
from odoo import fields, models


class XMove(models.Model):
    _name = "x.move"

    amount_total = fields.Monetary()

    def action_post(self):
        for rec in self:
            rec.amount_total = rec.amount_total + 1
        return True
'''

NEW_SRC = BASE_SRC + '''
    amount_totals = fields.Monetary()
    total_copy = fields.Char(related="partner_id.name", store=True)
    total_calc = fields.Float(compute="_compute_total_calc", store=True)
    is_checked = fields.Boolean()

    def _compute_total_calc(self):
        for rec in self:
            rec.total_calc = 1

    def _helper(self):
        return self.amount_total * 2

    def action_two(self):
        for rec in self:
            rec.amount_total = rec.amount_total + 1
        return True

    def _unused(self):
        return 1

    def action_check(self):
        self.is_checked = True
        if self.is_checked:
            raise ValueError(self._helper())
'''


class NecesidadTests(unittest.TestCase):
    def test_signals_on_new_functions_and_fields(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        w.branch(w.core, "feat-ti_70003-x")
        w.write(w.core, "base_mod/models/extra.py", NEW_SRC)
        w.commit(w.core, "nuevo")
        out = guardian(w.core, "--no-container").stdout
        q = out.split("## 3g")[1].split("## 3h")[0]
        for sig, key in (("CAMPO-CALCULADO-ALMACENADO", "total_calc"), ("CAMPO-COPIA", "total_copy"),
                         ("CAMPO-BANDERA", "is_checked"), ("CAMPO-PARECIDO", "amount_totals"),
                         ("FUNCION-UN-LLAMADOR", "_helper"), ("FUNCION-DUPLICADA", "action_two"),
                         ("FUNCION-SIN-LLAMADOR", "_unused")):
            self.assertIn(f"**{sig}** `x.move.{'field:' if sig.startswith('CAMPO') else ''}{key}`", q, sig)
        self.assertNotIn("`x.move._compute_total_calc`", q)   # los métodos del framework no se cuestionan
        imp = out.split("## 3h")[1].split("## 3e")[0]
        self.assertIn("**nuevo** `x.move.is_checked` (Boolean, `base_mod`): el asistente **lo ofrece**", imp)
        self.assertIn("`x.move.total_calc` (Float, `base_mod`): el asistente no lo ofrece", imp)
        self.assertIn("DECISIÓN-IMPORTACION pendiente", imp)

    def test_wizard_fields_and_functions_used_in_other_files_are_not_questioned(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        w.branch(w.core, "feat-ti_70006-x")
        w.write(w.core, "base_mod/wizard/wiz.py", '''
from odoo import fields, models


class Wiz(models.TransientModel):
    _name = "x.wiz"

    mode = fields.Selection([("a", "A")], compute="_compute_mode", store=True)
    flag = fields.Boolean()

    def _compute_mode(self):
        self.mode = "a"

    def _used_by_view(self):
        if self.flag:
            return 1
''')
        w.write(w.core, "base_mod/models/other.py", "def f(rec):\n    return rec._used_by_view()\n")
        w.commit(w.core, "asistente")
        out = guardian(w.core, "--no-container").stdout
        self.assertIn("sin funciones, campos ni sobrescrituras que parezcan sobrar", out)
        self.assertIn("_El cambio no agrega ni toca campos._", out)

    def test_repeated_logic_suggests_a_common_utility_or_reusing_the_existing_one(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        logic = ("        total = 0\n        for line in lines:\n            if line.amount > 0:\n"
                 "                total += line.amount * line.rate\n        return round(total, 2)\n")
        w.write(w.core, "base_mod/models/util_src.py",
                "from odoo import models\n\n\nclass Old(models.Model):\n    _name = \"x.old\"\n\n"
                "    def _sum_lines(self, lines):\n" + logic)
        w.commit(w.core, "existente")
        w.branch(w.core, "feat-ti_70007-x")
        for f, model in (("a.py", "x.a"), ("b.py", "x.b")):
            w.write(w.core, f"base_mod/models/{f}",
                    f"from odoo import models\n\n\nclass C(models.Model):\n    _name = \"{model}\"\n\n"
                    "    def _total_new(self, lines):\n" + logic.replace("rate", "factor"))
        w.commit(w.core, "repetida")
        out = guardian(w.core, "--no-container").stdout
        self.assertIn("**LOGICA-REPETIDA** `x.a._total_new`: repite la lógica de `x.b._total_new`", out)
        self.assertIn("utilidad común (mixin `models.AbstractModel` o función en `tools/` de `base_mod`)", out)
        self.assertNotIn("`x.b._total_new`: repite", out)          # el par se informa una sola vez

        w.branch(w.ext, "feat-ti_70008-x")
        w.write(w.ext, "child_mod/models/other.py",
                "from odoo import models\n\n\nclass N(models.Model):\n    _name = \"x.new\"\n\n"
                "    def _sum_again(self, lines):\n" + logic)
        w.commit(w.ext, "copia de existente")
        out = guardian(w.ext, "--no-container").stdout
        self.assertIn("**REUTILIZAR-EXISTENTE** `x.new._sum_again`: casi igual a `x.old._sum_lines` "
                      "(base_mod/models/util_src.py), que ya existe", out)

    def test_full_override_copying_the_parent_without_super(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        body = ("        for rec in self:\n            rec.amount_total = rec.amount_untaxed + rec.amount_tax\n"
                "            rec.amount_tax = rec.amount_tax\n            rec.amount_untaxed = rec.amount_untaxed\n")
        w.write(w.core, "base_mod/models/move.py", helpers.BASE_MODEL.replace(
            "    def _prepare(self):\n        return {}", "    def _prepare(self):\n" + body + "        return {}"))
        w.commit(w.core, "padre")
        w.branch(w.ext, "fix-ti_70004-x")
        w.write(w.ext, "child_mod/models/move.py", helpers.CHILD_MODEL + "\n    def _prepare(self):\n"
                + body + "        rec = 1\n        return {}\n")
        w.commit(w.ext, "copia")
        out = guardian(w.ext, "--no-container").stdout
        self.assertIn("**SOBRESCRITURA-COMPLETA** `x.move._prepare`", out)
        self.assertIn("del método de `base_mod`", out)

    def test_import_filter_and_validation_in_the_workspace_are_reported(self):
        w = FakeWorkspace()
        self.addCleanup(w.cleanup)
        w.write(w.core, "base_mod/models/imp.py", '''
from odoo import models

MODELS = ("x.move",)
HIDDEN = ("foreign_",)


class BaseImportImport(models.TransientModel):
    _inherit = "base_import.import"

    def get_fields_tree(self, model, depth=None):
        return super().get_fields_tree(model, depth=depth)


class XMove(models.Model):
    _inherit = "x.move"

    def _load_records(self, data_list, update=False):
        return super()._load_records(data_list, update=update)
''')
        w.commit(w.core, "importación")
        w.branch(w.ext, "feat-ti_70005-x")
        w.write(w.ext, "child_mod/models/move.py", helpers.CHILD_MODEL.replace(
            'foreign_total = fields.Monetary(compute="_compute_foreign", store=True)',
            'foreign_total = fields.Monetary(compute="_compute_foreign", store=True)\n'
            '    foreign_note = fields.Char()'))
        w.commit(w.ext, "campo")
        out = guardian(w.ext, "--no-container").stdout
        imp = out.split("## 3h")[1].split("## 3e")[0]
        self.assertIn("`x.move.foreign_note`", imp)
        self.assertIn("un filtro lo oculta: `core_repo/base_mod/models/imp.py`", imp)
        self.assertIn("validación al importar: `base_mod:_load_records`", imp)


if __name__ == "__main__":
    unittest.main()
