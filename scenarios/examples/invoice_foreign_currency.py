"""Ejemplo (Odoo estándar): una factura en moneda extranjera debe dar el MISMO estado final se construya
desde cero, editando, cambiando la fecha o con un ciclo de borrador.

Un escenario define:
  NAME, MODULES (se instalan), GUARDS (miembros que lo activan), TOLERANCE, REFERENCE
  setup(env) -> ctx            datos base, se ejecuta en cada camino y se revierte
  PATHS = {nombre: fn(env, ctx) -> account.move}   caminos que DEBEN converger
  (opcional) observe(env, move), EXTRA_MOVE_FIELDS, EXTRA_LINE_FIELDS

Para que el runner INVENTE pruebas nuevas (mutaciones) el escenario declara además:
  INPUTS                       las entradas (números, listas de líneas...); el motor cambia UNA cada vez
  build(env, ctx, inputs)      construye el documento desde cero con esas entradas
  edit_to(env, ctx, move, inputs)   lleva un documento existente a esas entradas editándolo
  (opcional) SENSITIVE_FIELDS, MAX_MUTATIONS
El runner comprueba que cambiar una entrada dé lo mismo construyendo desde cero que editando, que sí
mueva los campos sensibles y que las identidades contables se mantengan.
"""
from datetime import date

from odoo.tests import Form

NAME = "invoice_foreign_currency"
MODULES = ["account", "l10n_generic_coa"]
GUARDS = ["account.move._compute_amount", "account.move._compute_tax_totals"]
TOLERANCE = 0.005   # menor que la unidad de redondeo: un centavo de diferencia ES un hallazgo
REFERENCE = "scratch"

FINAL_DATE = date(2026, 3, 10)
OTHER_DATE = date(2026, 3, 5)
FINAL_LINES = [(3, 33.333), (7, 12.5), (1, 99.99)]        # (cantidad, precio)
WRONG_LINES = [(1, 10.0), (2, 20.0)]


def setup(env):
    company = env.company
    foreign = env.ref("base.EUR") if company.currency_id.name != "EUR" else env.ref("base.USD")
    foreign.active = True
    for day, rate in ((OTHER_DATE, 0.80), (FINAL_DATE, 0.9137)):
        env["res.currency.rate"].create({"currency_id": foreign.id, "name": day, "rate": rate,
                                         "company_id": company.id})
    tax = env["account.tax"].search([("type_tax_use", "=", "sale"), ("amount_type", "=", "percent"),
                                     ("company_id", "=", company.id)], limit=1)
    return {"partner": env["res.partner"].create({"name": "Guardian Partner"}),
            "product": env["product.product"].create({"name": "Guardian Product", "list_price": 1}),
            "foreign": foreign, "tax": tax}


def _lines(ctx, spec):
    return [(0, 0, {"product_id": ctx["product"].id, "quantity": q, "price_unit": p,
                    "tax_ids": [(6, 0, ctx["tax"].ids)]}) for q, p in spec]


def _create(env, ctx, when, spec):
    return env["account.move"].create({
        "move_type": "out_invoice", "partner_id": ctx["partner"].id, "currency_id": ctx["foreign"].id,
        "invoice_date": when, "date": when, "invoice_line_ids": _lines(ctx, spec)})


INPUTS = {"date": FINAL_DATE, "lines": FINAL_LINES}
SENSITIVE_FIELDS = ["amount_untaxed", "amount_total"]


def build(env, ctx, inputs):
    move = _create(env, ctx, inputs["date"], [tuple(l) for l in inputs["lines"]])
    move.action_post()
    return move


def edit_to(env, ctx, move, inputs):
    move.button_draft()
    move.write({"invoice_date": inputs["date"], "date": inputs["date"],
                "invoice_line_ids": [(5, 0, 0)] + _lines(ctx, [tuple(l) for l in inputs["lines"]])})
    move.action_post()
    return move


def scratch(env, ctx):
    return build(env, ctx, INPUTS)


def edit(env, ctx):
    move = _create(env, ctx, FINAL_DATE, WRONG_LINES)
    move.write({"invoice_line_ids": [(5, 0, 0)] + _lines(ctx, FINAL_LINES)})
    move.action_post()
    return move


def recalc(env, ctx):
    move = _create(env, ctx, OTHER_DATE, FINAL_LINES)
    move.write({"invoice_date": FINAL_DATE, "date": FINAL_DATE})
    move.action_post()
    return move


def draft_cycle(env, ctx):
    move = _create(env, ctx, FINAL_DATE, FINAL_LINES)
    move.action_post()
    move.button_draft()
    move.action_post()
    return move


def form(env, ctx):
    f = Form(env["account.move"].with_context(default_move_type="out_invoice"))
    f.partner_id = ctx["partner"]
    f.currency_id = ctx["foreign"]
    f.invoice_date = FINAL_DATE
    for q, p in FINAL_LINES:
        with f.invoice_line_ids.new() as line:
            line.product_id = ctx["product"]
            line.quantity = q
            line.price_unit = p
            line.tax_ids.clear()
            line.tax_ids.add(ctx["tax"])
    move = f.save()
    move.action_post()
    return move


PATHS = {"scratch": scratch, "edit": edit, "recalc": recalc, "draft_cycle": draft_cycle, "form": form}
