"""Ejemplo (Odoo estándar): facturar una orden de VENTA debe dejar el mismo estado final, en la factura Y
en la orden, se llegue por el camino que se llegue.

Un cambio en facturación puede alterar la orden de venta (cantidades facturadas, importe por facturar,
estado de facturación). Este escenario observa AMBAS cosas: la factura y la OV con sus líneas.
Los caminos: facturar directo; editar la factura (cambiar y devolver una cantidad); publicar → borrador →
publicar; y facturar, emitir la nota de crédito y volver a facturar.
"""
NAME = "sale_invoice_roundtrip"
MODULES = ["sale", "l10n_generic_coa"]
OBSERVES = ["account.move", "sale.order"]        # modelos que el escenario observa (se compara con el alcance real)
GUARDS = ["account.move._compute_amount", "account.move._post"]
TOLERANCE = 0.005
REFERENCE = "scratch"
LINES = [(3, 33.333), (7, 12.5), (1, 99.99)]


def setup(env):
    tax = env["account.tax"].search([("type_tax_use", "=", "sale"), ("amount_type", "=", "percent"),
                                     ("company_id", "=", env.company.id)], limit=1)
    return {"partner": env["res.partner"].create({"name": "Guardian Cliente"}), "tax": tax,
            "product": env["product.product"].create({"name": "Guardian Servicio", "type": "service",
                                                      "list_price": 1})}


def _order(env, ctx):
    so = env["sale.order"].create({
        "partner_id": ctx["partner"].id,
        "order_line": [(0, 0, {"product_id": ctx["product"].id, "product_uom_qty": q, "price_unit": p,
                               "tax_ids": [(6, 0, ctx["tax"].ids)]}) for q, p in LINES]})
    so.action_confirm()
    return so


def observe(env, move):
    obs = default_observe(env, move)  # noqa: F821  (la inyecta el motor)
    order = move.line_ids.sale_line_ids.order_id
    obs["order"] = observe_row(order, ["invoice_status", "amount_untaxed", "amount_total", "amount_to_invoice"])  # noqa: F821
    rows = [observe_row(l, ["price_unit", "product_uom_qty", "qty_invoiced", "qty_to_invoice", "amount_invoiced",  # noqa: F821
                            "amount_to_invoice", "price_subtotal"]) for l in order.order_line]
    obs["order_lines"] = sorted(rows, key=lambda r: (r.get("price_unit", 0), r.get("product_uom_qty", 0)))
    return obs


def scratch(env, ctx):
    inv = _order(env, ctx)._create_invoices()
    inv.action_post()
    return inv


def edit(env, ctx):
    inv = _order(env, ctx)._create_invoices()
    line = inv.invoice_line_ids[0]
    original = line.quantity
    line.quantity = original + 5
    line.quantity = original
    inv.action_post()
    return inv


def draft_cycle(env, ctx):
    inv = _order(env, ctx)._create_invoices()
    inv.action_post()
    inv.button_draft()
    inv.action_post()
    return inv


def refund_and_reinvoice(env, ctx):
    so = _order(env, ctx)
    first = so._create_invoices()
    first.action_post()
    first._reverse_moves([{}], cancel=False).action_post()
    again = so._create_invoices()
    again.action_post()
    return again


PATHS = {"scratch": scratch, "edit": edit, "draft_cycle": draft_cycle, "refund_and_reinvoice": refund_and_reinvoice}
