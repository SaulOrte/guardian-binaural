"""Motor que se ejecuta DENTRO de `odoo shell` (no se importa en el host).

El runner antepone `__SCENARIO_SRC__ = <código del escenario>` y envía este archivo por stdin.
Cada camino del escenario se ejecuta en su propio savepoint con su propio `setup` y se revierte siempre:
la base queda intacta. Al final imprime una línea `@@GUARDIAN@@{json}` con las observaciones.
"""
import json
import traceback


class _Rollback(Exception):
    pass


MOVE_FIELDS = ["state", "payment_state", "amount_untaxed", "amount_tax", "amount_total", "amount_residual",
               "invoice_currency_rate", "currency_id"]
LINE_FIELDS = ["balance", "amount_currency", "debit", "credit", "price_subtotal", "price_total"]


def _val(rec, fname):
    f = rec._fields[fname]
    v = rec[fname]
    if f.type == "many2one":
        return v.display_name or ""
    if f.type == "float" or f.type == "monetary":
        return round(float(v or 0.0), 6)
    if f.type in ("date", "datetime"):
        return str(v) if v else ""
    if f.type in ("one2many", "many2many"):
        return len(v)
    return v


def _row(rec, names):
    return {n: _val(rec, n) for n in names if n in rec._fields}


def default_observe(env, move, extra_move=(), extra_line=()):
    obs = _row(move, MOVE_FIELDS + list(extra_move))
    lines = []
    for ln in move.line_ids:
        row = _row(ln, LINE_FIELDS + list(extra_line))
        row["account"] = ln.account_id.code or ""
        row["display_type"] = ln.display_type or ""
        lines.append(row)
    lines.sort(key=lambda r: (r["display_type"], r["account"], r.get("balance", 0), r.get("amount_currency", 0)))
    obs["lines"] = lines
    return obs


def main(env, scenario_src):
    ns = {"env": env}
    exec(compile(scenario_src, "<scenario>", "exec"), ns)
    observe = ns.get("observe") or (lambda e, m: default_observe(
        e, m, ns.get("EXTRA_MOVE_FIELDS", ()), ns.get("EXTRA_LINE_FIELDS", ())))
    out = {"name": ns.get("NAME", "?"), "paths": {}, "errors": {}}
    for pname, fn in ns["PATHS"].items():
        try:
            with env.cr.savepoint():
                ctx = ns["setup"](env)
                move = fn(env, ctx)
                out["paths"][pname] = observe(env, move)
                raise _Rollback()
        except _Rollback:
            pass
        except Exception:  # noqa: BLE001  (se informa, no se oculta)
            out["errors"][pname] = traceback.format_exc(limit=5)[-700:]
        env.invalidate_all()
    print("@@GUARDIAN@@" + json.dumps(out, default=str))


main(env, __SCENARIO_SRC__)  # noqa: F821  (variables inyectadas por el runner / odoo shell)
