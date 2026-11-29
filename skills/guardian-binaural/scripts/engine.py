"""Motor que se ejecuta DENTRO de `odoo shell` (no se importa en el host).

El runner antepone `__SCENARIO_SRC__ = <código del escenario>` y envía este archivo por stdin.
Cada camino del escenario se ejecuta en su propio savepoint con su propio `setup` y se revierte siempre:
la base queda intacta. Al final imprime una línea `@@GUARDIAN@@{json}` con las observaciones.
"""
import copy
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


# ------------------------------------------------------------- pruebas inventadas (mutaciones)
def _thaw(x):
    return [_thaw(i) for i in x] if isinstance(x, (list, tuple)) else \
        {k: _thaw(v) for k, v in x.items()} if isinstance(x, dict) else x


def _leaves(x, path=()):
    if isinstance(x, bool):
        return
    if isinstance(x, (int, float)):
        yield path, x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _leaves(v, path + (i,))


def _at(x, path):
    for k in path:
        x = x[k]
    return x


def _set(inputs, path, value):
    out = copy.deepcopy(inputs)
    holder = _at(out, path[:-1])
    holder[path[-1]] = value
    return out


def _droppable(x, path=()):
    """Listas cuyos elementos son estructuras (líneas), no números sueltos."""
    if isinstance(x, list):
        if x and all(isinstance(i, (list, dict)) for i in x):
            yield path, x
        for i, v in enumerate(x):
            yield from _droppable(v, path + (i,))
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from _droppable(v, path + (k,))


def gen_mutations(inputs, max_n):
    """Mutaciones de UNA entrada cada una, deterministas y repartidas por tipo (no hace falta que el
    autor del escenario las escriba): x2, +17.31 (decimales que exponen redondeos), quitar y duplicar
    elementos de una lista de líneas."""
    kinds = {"x2": [], "+17.31": [], "drop": [], "dup": []}
    for path, v in _leaves(inputs):
        name = ".".join(map(str, path))
        kinds["x2"].append((f"{name}*2", _set(inputs, path, v * 2)))
        kinds["+17.31"].append((f"{name}+17.31", _set(inputs, path, round(v + 17.31, 6))))
    for path, lst in _droppable(inputs):
        name = ".".join(map(str, path))
        for i in range(len(lst)):
            if len(lst) > 1:
                m = copy.deepcopy(inputs)
                del _at(m, path)[i]
                kinds["drop"].append((f"{name}[{i}] quitada", m))
            m = copy.deepcopy(inputs)
            _at(m, path).insert(i + 1, copy.deepcopy(lst[i]))
            kinds["dup"].append((f"{name}[{i}] duplicada", m))
    ordered, i = [], 0
    while len(ordered) < max_n and any(kinds.values()):
        for k in kinds:
            if kinds[k] and len(ordered) < max_n:
                ordered.append(kinds[k].pop(0))
    return ordered


def _once(env, fn):
    """Ejecuta fn() en un savepoint que siempre se revierte y devuelve su resultado."""
    box = {}
    try:
        with env.cr.savepoint():
            box["v"] = fn()
            raise _Rollback()
    except _Rollback:
        pass
    env.invalidate_all()
    return box["v"]


def run_mutations(env, ns, observe):
    inputs = _thaw(ns["INPUTS"])
    setup, build, edit_to = ns["setup"], ns["build"], ns["edit_to"]
    baseline = _once(env, lambda: (lambda c: observe(env, build(env, c, inputs)))(setup(env)))
    out = {}
    for name, mutated in gen_mutations(inputs, ns.get("MAX_MUTATIONS", 12)):
        try:
            fresh = _once(env, lambda: (lambda c: observe(env, build(env, c, mutated)))(setup(env)))

            def edited_run():
                c = setup(env)
                return observe(env, edit_to(env, c, build(env, c, inputs), mutated))
            out[name] = {"baseline": baseline, "fresh": fresh, "edited": _once(env, edited_run)}
        except Exception:  # noqa: BLE001
            env.invalidate_all()
            out[name] = {"error": traceback.format_exc(limit=5)[-600:]}
    return out


def compute_cone(env, seeds):
    """Solo los nombres de campo del cono (ver `_cone`)."""
    return _cone(env, seeds)[0]


def _cone(env, seeds):
    """Campos alcanzables aguas abajo desde `seeds` según el REGISTRO real de Odoo (core incluido).

    Devuelve (nombres, {modelo: [campos]}). Sirve para dos cosas: decidir si una diferencia de
    comportamiento está relacionada con lo que el cambio toca (un precio mueve subtotal, impuesto y
    total: no es colateral) y mostrar a QUÉ MODELOS llega el efecto (órdenes de venta y de compra,
    pagos...), para comprobar que algún escenario los observe.
    """
    models = list(env.registry.values())
    known = set()
    for m in models:
        known |= set(m._fields)
    names = {x for x in seeds if x in known}
    by_model = {}
    for _ in range(12):
        grew = False
        for m in models:
            for fname, f in m._fields.items():
                if fname in names or not f.compute:
                    continue
                try:
                    deps = f.get_depends(m)[0]
                except Exception:  # noqa: BLE001
                    deps = getattr(f, "depends", ()) or ()
                if any(seg in names for d in deps if isinstance(d, str) for seg in d.split(".")):
                    names.add(fname)
                    by_model.setdefault(m._name, set()).add(fname)
                    grew = True
        if not grew:
            break
    return sorted(names), {k: sorted(v) for k, v in sorted(by_model.items())}


_REL = ("many2one", "one2many", "many2many")


def _cone_up(env, seeds, touched_models=()):
    """Hacia ATRÁS: de qué campos (y de qué modelos) depende lo tocado, resolviendo las rutas con punto.

    Sigue los @api.depends del registro real: `line_ids.price_subtotal` lleva de account.move a
    account.move.line y de ahí a lo que alimenta ese subtotal. Devuelve {modelo: [campos]}.
    """
    models = [m for m in env.registry.values()]
    seen = {(m._name, s) for m in models for s in seeds
            if s in m._fields and (not touched_models or m._name in touched_models)}
    frontier, by_model = list(seen), {}
    while frontier:
        mn, fn = frontier.pop()
        f = env[mn]._fields.get(fn)
        if f is None or not f.compute:
            continue
        try:
            deps = f.get_depends(env[mn])[0]
        except Exception:  # noqa: BLE001
            continue
        for d in deps:
            if not isinstance(d, str):
                continue
            cur = mn
            for seg in d.split("."):
                fld = env[cur]._fields.get(seg)
                if fld is None:
                    break
                key = (cur, seg)
                if key not in seen:
                    seen.add(key)
                    by_model.setdefault(cur, set()).add(seg)
                    frontier.append(key)
                if fld.type in _REL and getattr(fld, "comodel_name", None):
                    cur = fld.comodel_name
                else:
                    break
    return {k: sorted(v) for k, v in sorted(by_model.items())}


_NOISE = ("ir.", "mail.", "base.", "bus.", "res.", "web.", "auth.", "portal.", "website", "utm.", "digest.",
          "sms.", "iap.", "uom.", "report.", "format.", "base_", "resource.")


def _flow_models(env, touched_models, hops=2, hub_degree=25):
    """Vecindad de FLUJO: modelos enlazados por campos relacionales a los tocados, hasta `hops` saltos.

    Captura flujos que NO pasan por @api.depends (una OV que al facturar copia precios a la factura):
    el enlace existe aunque ningún cómputo lo declare. {modelo: distancia}.

    Los modelos "hub" (enlazados con decenas de otros: cuentas, diarios, partners...) se muestran pero no
    se atraviesan, y se omiten los modelos de infraestructura (ir.*, mail.*, res.*...): sin esto, dos saltos
    llegan a media base y el dato no sirve.
    """
    adj = {}
    for m in env.registry.values():
        if getattr(m, "_transient", False):
            continue
        for fld in m._fields.values():
            co = getattr(fld, "comodel_name", None)
            if fld.type in _REL and co and co in env.registry:
                adj.setdefault(m._name, set()).add(co)
                adj.setdefault(co, set()).add(m._name)
    dist = {m: 0 for m in touched_models if m in env.registry}
    frontier = list(dist)
    for step in range(1, hops + 1):
        nxt = []
        for n in frontier:
            if len(adj.get(n, ())) > hub_degree and dist[n] > 0:
                continue  # hub: se muestra, no se atraviesa
            for o in adj.get(n, ()):
                if o not in dist and not o.startswith(_NOISE):
                    dist[o] = step
                    nxt.append(o)
        frontier = nxt
    return dict(sorted(dist.items(), key=lambda kv: (kv[1], kv[0])))


def main(env, scenario_src, mutate=False, cone_seeds=(), touched_models=()):
    ns = {"env": env, "default_observe": default_observe, "observe_row": _row}  # ayudas para los escenarios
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
    if mutate and all(k in ns for k in ("INPUTS", "build", "edit_to")):
        out["mutations"] = run_mutations(env, ns, observe)
        out["sensitive"] = list(ns.get("SENSITIVE_FIELDS", ["amount_total"]))
    if cone_seeds:
        out["cone"], out["cone_models"] = _cone(env, cone_seeds)
        out["up_models"] = _cone_up(env, cone_seeds, touched_models)
        out["flow_models"] = _flow_models(env, touched_models) if touched_models else {}
    print("@@GUARDIAN@@" + json.dumps(out, default=str))


main(env, __SCENARIO_SRC__, globals().get("__MUTATE__", False),  # noqa: F821  (inyectadas por el runner)
     globals().get("__CONE_SEEDS__", ()), globals().get("__TOUCHED_MODELS__", ()))
