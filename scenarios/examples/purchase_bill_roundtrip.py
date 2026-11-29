"""Ejemplo (Odoo estándar): facturar una orden de COMPRA debe dejar el mismo estado final, en la factura de
proveedor Y en la orden, se llegue por el camino que se llegue. Ver sale_invoice_roundtrip.py."""
from datetime import date

NAME = "purchase_bill_roundtrip"
MODULES = ["purchase", "l10n_generic_coa"]
OBSERVES = ["account.move", "purchase.order"]
GUARDS = ["account.move._compute_amount", "account.move._post"]
TOLERANCE = 0.005
REFERENCE = "scratch"
LINES = [(3, 33.333), (7, 12.5), (1, 99.99)]
BILL_DATE = date(2026, 3, 10)


def setup(env):
    tax = env["account.tax"].search([("type_tax_use", "=", "purchase"), ("amount_type", "=", "percent"),
                                     ("company_id", "=", env.company.id)], limit=1)
    return {"partner": env["res.partner"].create({"name": "Guardian Proveedor"}), "tax": tax,
            "product": env["product.product"].create({"name": "Guardian Servicio compra", "type": "service",
                                                      "list_price": 1})}


def _order(env, ctx):
    po = env["purchase.order"].create({
        "partner_id": ctx["partner"].id,
        "order_line": [(0, 0, {"product_id": ctx["product"].id, "product_qty": q, "price_unit": p,
                               "tax_ids": [(6, 0, ctx["tax"].ids)]}) for q, p in LINES]})
    po.button_confirm()
    return po


def _bill(po):
    po.action_create_invoice()
    bill = po.invoice_ids.filtered(lambda m: m.state == "draft")[-1]
    bill.invoice_date = BILL_DATE
    return bill


def observe(env, move):
    obs = default_observe(env, move)  # noqa: F821
    order = move.line_ids.purchase_line_id.order_id
    obs["order"] = observe_row(order, ["invoice_status", "amount_untaxed", "amount_total"])  # noqa: F821
    rows = [observe_row(l, ["price_unit", "product_qty", "qty_invoiced", "qty_to_invoice", "price_subtotal"])  # noqa: F821
            for l in order.order_line]
    obs["order_lines"] = sorted(rows, key=lambda r: (r.get("price_unit", 0), r.get("product_qty", 0)))
    return obs


def scratch(env, ctx):
    bill = _bill(_order(env, ctx))
    bill.action_post()
    return bill


def edit(env, ctx):
    bill = _bill(_order(env, ctx))
    line = bill.invoice_line_ids[0]
    original = line.quantity
    line.quantity = original + 5
    line.quantity = original
    bill.action_post()
    return bill


def draft_cycle(env, ctx):
    bill = _bill(_order(env, ctx))
    bill.action_post()
    bill.button_draft()
    bill.action_post()
    return bill


def refund_and_rebill(env, ctx):
    po = _order(env, ctx)
    first = _bill(po)
    first.action_post()
    refund = first._reverse_moves([{"invoice_date": BILL_DATE}], cancel=False)
    refund.action_post()
    again = _bill(po)
    again.action_post()
    return again


PATHS = {"scratch": scratch, "edit": edit, "draft_cycle": draft_cycle, "refund_and_rebill": refund_and_rebill}
