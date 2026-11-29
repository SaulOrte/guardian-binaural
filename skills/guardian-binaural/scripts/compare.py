"""Comparación de resultados del runner (lógica pura, sin Odoo).

Un resultado de escenario es:  {"paths": {nombre: observación}, "errors": {nombre: texto}}
Una observación es un dict anidado: campos de la factura + "lines": [dict por línea].

Dos preguntas:
  1. EQUIVALENCIA DE CAMINOS (en un mismo código): construir el mismo documento desde cero, editando,
     recalculando o con un ciclo de borrador debe dar el MISMO estado final.
  2. REGRESIÓN (base vs cambio): el camino de referencia no debe cambiar su resultado sin que producto lo
     decida, y la equivalencia no debe romperse por el cambio.
"""


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def diff_obs(a, b, tol=0.005, path=""):
    """Diferencias entre dos observaciones: [(ruta, valor_a, valor_b)]. Números con tolerancia absoluta."""
    out = []
    if _is_num(a) and _is_num(b):
        if abs(a - b) > tol:
            out.append((path or ".", a, b))
    elif isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append((f"{path}.{k}".lstrip("."), a.get(k, "<falta>"), b.get(k, "<falta>")))
            else:
                out += diff_obs(a[k], b[k], tol, f"{path}.{k}".lstrip("."))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append((f"{path}[len]", len(a), len(b)))
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff_obs(x, y, tol, f"{path}[{i}]")
    elif a != b:
        out.append((path or ".", a, b))
    return out


def equivalence(result, reference="scratch", tol=0.005):
    """Cada camino contra el de referencia. -> {camino: [diferencias]} (vacío = equivalente)."""
    paths, errors = result.get("paths", {}), result.get("errors", {})
    ref = paths.get(reference)
    out = {}
    for name in sorted(set(paths) | set(errors)):
        if name == reference:
            continue
        if name in errors:
            out[name] = [("ERROR", errors[name], "")]
        elif ref is None:
            out[name] = [("ERROR", f"el camino de referencia '{reference}' falló: "
                          f"{errors.get(reference, 'sin resultado')}", "")]
        else:
            out[name] = diff_obs(ref, paths[name], tol)
    return out


def regression(base, head, reference="scratch", tol=0.005, related_tokens=None):
    """Veredictos del cambio. Devuelve lista de dicts {tipo, camino, detalle}.

    tipos:
      CAMBIO-DE-COMPORTAMIENTO  la referencia cambió entre base y cambio (decide producto)
      CAMBIO-RELACIONADO        (con related_tokens) la referencia cambió en campos que el cambio toca:
                                plausiblemente intencional; producto debe confirmarlo
      CAMBIO-COLATERAL          (con related_tokens) la referencia cambió en campos que el cambio NI MENCIONA:
                                efecto colateral, probable falla
      REGRESION-CONSISTENCIA    un camino era equivalente en la base y ya no
      PREEXISTENTE              la equivalencia ya estaba rota en la base y el cambio no la empeora
                                (si la empeora, es REGRESION-CONSISTENCIA agravada)
      MEJORA                    estaba rota en la base y el cambio la arregla
      ERROR                     el escenario falló (en la base o en el cambio)
    """
    out = []
    for side, res in (("base", base), ("cambio", head)):
        if reference not in res.get("paths", {}) and reference not in res.get("errors", {}):
            out.append({"tipo": "ERROR", "camino": reference,
                        "detalle": f"el escenario no define el camino de referencia '{reference}' ({side})"})
    if out:
        return out
    for side, res in (("base", base), ("cambio", head)):
        if reference in res.get("errors", {}):
            out.append({"tipo": "ERROR", "camino": reference,
                        "detalle": f"el camino de referencia falló en {side}: {res['errors'][reference]}"})
    if out:
        return out
    ref_diff = diff_obs(base["paths"][reference], head["paths"][reference], tol)
    if ref_diff and related_tokens is None:
        out.append({"tipo": "CAMBIO-DE-COMPORTAMIENTO", "camino": reference, "detalle": ref_diff[:8]})
    elif ref_diff:
        rel, col = classify_change(ref_diff, related_tokens)
        if col:
            out.append({"tipo": "CAMBIO-COLATERAL", "camino": reference, "detalle": col[:8]})
        if rel:
            out.append({"tipo": "CAMBIO-RELACIONADO", "camino": reference, "detalle": rel[:8]})
    eq_base, eq_head = equivalence(base, reference, tol), equivalence(head, reference, tol)
    for name in sorted(set(eq_base) | set(eq_head)):
        b, h = eq_base.get(name, [("ERROR", "sin resultado", "")]), eq_head.get(name, [("ERROR", "sin resultado", "")])
        if not b and h:
            out.append({"tipo": "REGRESION-CONSISTENCIA", "camino": name, "detalle": h[:8]})
        elif b and h:
            worse = _worsened(b, h, tol)
            if worse:
                out.append({"tipo": "REGRESION-CONSISTENCIA", "camino": name,
                            "detalle": [(r, x, f"{y} (ya difería en la base: {bv})") for r, x, y, bv in worse][:8]})
            else:
                out.append({"tipo": "PREEXISTENTE", "camino": name, "detalle": h[:8]})
        elif b and not h:
            out.append({"tipo": "MEJORA", "camino": name, "detalle": b[:8]})
    return out


def _gap(x, y):
    return abs(x - y) if _is_num(x) and _is_num(y) else float("inf")


def _worsened(base_diffs, head_diffs, tol):
    """Diferencias que ya existían en la base y el cambio EMPEORA (o diferencias nuevas)."""
    base = {r: (x, y) for r, x, y in base_diffs}
    out = []
    for r, x, y in head_diffs:
        if r not in base:
            out.append((r, x, y, "sin diferencia"))
        elif _gap(x, y) > _gap(*base[r]) + tol:
            out.append((r, x, y, f"{base[r][0]} ≠ {base[r][1]}"))
    return out


# ----------------------------------------------------------------- invariantes genéricas
def identities(obs, tol=0.005):
    """Identidades contables que valen para CUALQUIER documento, sin que nadie las escriba.

    Devuelve [(nombre, detalle)] de las que se rompen: asiento cuadrado, debe = haber, total =
    base + impuesto y amount_currency cuadrado. No dependen del escenario ni de la rama base.
    """
    out, lines = [], obs.get("lines") or []

    def total(key):
        return sum(l.get(key, 0.0) for l in lines if _is_num(l.get(key)))
    if lines and any("balance" in l for l in lines) and abs(total("balance")) > tol:
        out.append(("asiento-no-cuadra", f"suma de balance = {round(total('balance'), 6)}"))
    if lines and any("debit" in l for l in lines) and abs(total("debit") - total("credit")) > tol:
        out.append(("debe-distinto-haber", f"debe {round(total('debit'), 6)} ≠ haber {round(total('credit'), 6)}"))
    if lines and any("amount_currency" in l for l in lines) and abs(total("amount_currency")) > tol:
        out.append(("moneda-no-cuadra", f"suma de amount_currency = {round(total('amount_currency'), 6)}"))
    if all(_is_num(obs.get(k)) for k in ("amount_total", "amount_untaxed", "amount_tax")) \
            and abs(obs["amount_total"] - obs["amount_untaxed"] - obs["amount_tax"]) > tol:
        out.append(("total-no-es-base-mas-impuesto",
                    f"{obs['amount_total']} ≠ {obs['amount_untaxed']} + {obs['amount_tax']}"))
    return out


def path_identities(result, tol=0.005):
    """Identidades rotas por camino: {camino: [(nombre, detalle)]}."""
    return {n: ids for n, o in result.get("paths", {}).items() if (ids := identities(o, tol))}


# ----------------------------------------------------------------- mutaciones (tests inventados)
def mutation_findings(result, tol=0.005, sensitive=("amount_total",)):
    """Hallazgos de las mutaciones que el motor inventó a partir de las entradas del escenario.

    Cada mutación cambia UNA entrada y se construye de dos formas: `fresh` (desde cero con el valor
    nuevo) y `edited` (editando un documento ya existente). Debe cumplirse:
      INCONSISTENTE   fresh ≠ edited: el recálculo no da lo mismo que construir desde cero
      SIN-EFECTO      cambiar la entrada no movió ningún campo sensible: dependencia muerta o desactualizada
      INVARIANTE-ROTA se rompe una identidad contable en fresh o edited
      ERROR           la mutación falló al ejecutarse
    """
    out = []
    for name, m in sorted(result.get("mutations", {}).items()):
        if "error" in m:
            out.append({"tipo": "ERROR", "mutacion": name, "detalle": m["error"][-300:]})
            continue
        d = diff_obs(m["fresh"], m["edited"], tol)
        if d:
            out.append({"tipo": "INCONSISTENTE", "mutacion": name, "detalle": d[:8]})
        if not [x for x in diff_obs(m["baseline"], m["fresh"], tol) if x[0].split("[")[0] in sensitive]:
            out.append({"tipo": "SIN-EFECTO", "mutacion": name,
                        "detalle": f"cambiar la entrada no movió {', '.join(sensitive)}"})
        for side in ("fresh", "edited"):
            for nm, det in identities(m[side], tol):
                out.append({"tipo": "INVARIANTE-ROTA", "mutacion": name, "detalle": f"{side}: {nm}: {det}"})
    return out


def _key(f):
    return (f["tipo"], f["mutacion"], f["detalle"] if isinstance(f["detalle"], str) else "")


def mutation_regression(base, head, tol=0.005, sensitive=("amount_total",)):
    """Hallazgos de mutaciones: NUEVO (los trae el cambio), PREEXISTENTE y RESUELTO."""
    fb = {(f["tipo"], f["mutacion"]): f for f in mutation_findings(base, tol, sensitive)}
    fh = {(f["tipo"], f["mutacion"]): f for f in mutation_findings(head, tol, sensitive)}
    out = []
    for k, f in sorted(fh.items()):
        out.append({**f, "estado": "PREEXISTENTE" if k in fb else "NUEVO"})
    for k, f in sorted(fb.items()):
        if k not in fh:
            out.append({**f, "estado": "RESUELTO"})
    return out


# ----------------------------------------------------------------- alcance cruzado
COMMERCIAL = ("sale.order", "purchase.order")


def _observed(model, observes):
    return any(model == o or model.startswith(o + ".") for o in observes)


def cross_reach(cone_models, observes):
    """(llegan, sin_observar) para un conjunto de modelos alcanzados."""
    reach = sorted(cone_models)
    return reach, [m for m in reach if not _observed(m, observes)]


def render_reach(name, cone_models, observes, up_models=None, flow_models=None, limit=12):
    """Alcance del cambio en los DOS sentidos, según el registro real de Odoo.

    adelante  campos derivados que el cambio alimenta (efectos)
    atrás     campos de los que lo tocado depende (lo que lo alimenta)
    flujo     modelos enlazados por relaciones hasta 2 saltos (flujos que no pasan por @api.depends)
    """
    up_models, flow_models = up_models or {}, flow_models or {}
    L = [f"### Escenario `{name}`: alcance cruzado, hacia adelante y hacia atrás (registro real de Odoo)"]
    if not (cone_models or up_models or flow_models):
        return "\n".join(L + ["- lo tocado no alimenta ni depende de campos de otros modelos"])

    def fmt(d, n=4):
        return ", ".join(f"`{m}` ({', '.join(f[:n])})" for m, f in d.items())
    com = lambda ms: [m for m in ms if m.startswith(COMMERCIAL)]  # noqa: E731
    L.append(f"- **hacia adelante** (lo que el cambio alimenta): {len(cone_models)} modelos"
             + (f"; OV/OC: {fmt({m: cone_models[m] for m in com(cone_models)})}" if com(cone_models) else ""))
    L.append(f"- **hacia atrás** (lo que alimenta a lo tocado): {len(up_models)} modelos"
             + (f"; OV/OC: {fmt({m: up_models[m] for m in com(up_models)})}" if com(up_models) else
                (f": {fmt(dict(list(up_models.items())[:4]), 3)}" if up_models else "")))
    if flow_models:
        L.append(f"- **vecindad de flujo** (≤2 relaciones): {len(flow_models)} modelos"
                 + (f"; OV/OC: {', '.join(f'`{m}`' for m in com(flow_models))}" if com(flow_models) else ""))
    L.append("- observados por este escenario: " + (", ".join(f"`{o}`" for o in observes) or "solo el documento"))
    every = sorted(set(cone_models) | set(up_models) | set(flow_models))
    blind_com = [m for m in com(every) if not _observed(m, observes)]
    if blind_com:
        L.append("- **SIN OBSERVAR (impacto no verificado en OV/OC):** " + ", ".join(f"`{m}`" for m in blind_com)
                 + " → falta un escenario que observe ese flujo")
    other = [m for m in every if not m.startswith(COMMERCIAL) and not _observed(m, observes)]
    if other:
        L.append(f"- otros modelos alcanzados y sin observar ({len(other)}): "
                 + ", ".join(f"`{m}`" for m in other[:limit]) + (" …" if len(other) > limit else ""))
    return "\n".join(L)


# ----------------------------------------------------------------- ¿intencional o falla?
def classify_change(diffs, related_tokens):
    """Reparte las diferencias entre lo RELACIONADO con lo que el cambio toca y lo COLATERAL.

    related_tokens: identificadores que aparecen en el diff, en el cono de efectos o en los miembros
    tocados. Una diferencia en un campo relacionado es plausiblemente intencional (producto debe
    confirmarlo); una en un campo que el cambio ni menciona es un efecto colateral: probable falla.
    """
    import re
    related, collateral = [], []
    for r, x, y in diffs:
        field = re.sub(r"\[\d+\]", "", r).split(".")[-1]
        (related if field in related_tokens else collateral).append((r, x, y))
    return related, collateral


# ----------------------------------------------------------------- tests existentes
def tests_regression(base, head):
    """Compara la ejecución de los tests existentes en la base y en el cambio.

    NUEVA-FALLA    falla en el cambio y no fallaba en la base (o es un test nuevo que falla)
    PREEXISTENTE   falla en ambos
    ARREGLADA      fallaba en la base y ya no
    ELIMINADO      existía y se ejecutaba en la base y ya no se ejecuta (borrar tests esconde regresiones)
    """
    out = []
    bf, hf = set(base["failed"]), set(head["failed"])
    b_ran, h_ran = set(base["ran"]), set(head["ran"])
    for t in sorted(hf - bf):
        out.append({"tipo": "NUEVA-FALLA", "test": t, "detalle": "test nuevo" if t not in b_ran else "pasaba en la base"})
    for t in sorted(hf & bf):
        out.append({"tipo": "PREEXISTENTE", "test": t, "detalle": "ya fallaba en la base"})
    for t in sorted(bf - hf):
        out.append({"tipo": "ARREGLADA", "test": t, "detalle": "fallaba en la base"})
    for t in sorted(b_ran - h_ran):
        out.append({"tipo": "ELIMINADO", "test": t, "detalle": "se ejecutaba en la base y ya no"})
    return out


def render_tests(modules, base, head, findings):
    sb, sh = base.get("resumen"), head.get("resumen")
    L = [f"### Tests existentes de {', '.join(sorted(modules))}",
         f"- base: {len(base['ran'])} tests, {len(base['failed'])} con falla · cambio: {len(head['ran'])} tests, "
         f"{len(head['failed'])} con falla"]
    if not findings:
        L.append("- OK: sin fallas nuevas ni tests eliminados")
    for f in findings:
        L.append(f"- **{f['tipo']}** `{f['test']}`: {f['detalle']}")
    return "\n".join(L)


def discrimination(ids, base, head):
    """Para los tests NUEVOS o MODIFICADOS del PR: ¿fallan en el código base y pasan en el cambio?

    DISCRIMINA          falla antes y pasa después: demuestra que el test captura lo que el cambio arregla
    NO-DISCRIMINA       pasa en ambos: no demuestra nada (aviso; válido para tests de caracterización)
    FALLA-EN-CAMBIO     falla en el cambio: el propio PR deja un test en rojo
    NO-EJECUTADO        no se ejecutó (etiqueta, módulo o importación): sin veredicto
    """
    out = []
    for t in sorted(ids):
        in_b, in_h = t in base["failed"], t in head["failed"]
        if in_h:
            out.append({"tipo": "FALLA-EN-CAMBIO", "test": t, "detalle": "falla también con el cambio aplicado"})
        elif t not in head["ran"]:
            out.append({"tipo": "NO-EJECUTADO", "test": t, "detalle": "no se ejecutó en el cambio"})
        elif in_b:
            out.append({"tipo": "DISCRIMINA", "test": t, "detalle": "falla en la base y pasa en el cambio"})
        else:
            out.append({"tipo": "NO-DISCRIMINA", "test": t,
                        "detalle": "pasa también en el código base: no demuestra el arreglo"})
    return out


def render_discrimination(findings):
    L = ["### Tests del PR: ¿fallan antes y pasan después?"]
    from collections import Counter
    cnt = Counter(f["tipo"] for f in findings)
    L.append("- " + (", ".join(f"{n} {t}" for t, n in sorted(cnt.items())) or "sin tests nuevos ni modificados"))
    for f in findings:
        mark = "OK" if f["tipo"] == "DISCRIMINA" else f"**{f['tipo']}**"
        L.append(f"  - {mark} `{f['test']}`: {f['detalle']}")
    return "\n".join(L)


def discrimination_worst(findings):
    return 1 if any(f["tipo"] == "FALLA-EN-CAMBIO" for f in findings) else 0


def tests_worst(findings):
    return 1 if any(f["tipo"] in ("NUEVA-FALLA", "ELIMINADO") for f in findings) else 0


def worst(verdicts):
    """Código de salida: 1 si hay regresión, cambio colateral/sin clasificar, invariante rota, error o
    hallazgo de mutación NUEVO; 0 en otro caso (un cambio RELACIONADO no falla: pide confirmación)."""
    bad = {"REGRESION-CONSISTENCIA", "CAMBIO-DE-COMPORTAMIENTO", "CAMBIO-COLATERAL", "ERROR", "INVARIANTE-ROTA"}

    def fails(v):
        if "estado" in v:  # hallazgos de mutación/identidad: solo fallan los que trae el cambio
            return v["estado"] == "NUEVO"
        return v["tipo"] in bad
    return 1 if any(fails(v) for v in verdicts) else 0


def render_equivalence(name, eq, reference="scratch"):
    L = [f"### Escenario `{name}`: equivalencia de caminos (referencia `{reference}`)"]
    for path, diffs in eq.items():
        if not diffs:
            L.append(f"- OK `{path}`: mismo estado final que `{reference}`")
        else:
            L.append(f"- **DIFIERE** `{path}`:")
            L += [f"  - `{r}`: {x} ≠ {y}" for r, x, y in diffs[:8]]
            if len(diffs) > 8:
                L.append(f"  - … y {len(diffs) - 8} diferencias más")
    return "\n".join(L)


def render_mutations(name, findings, limit=8):
    L = [f"### Escenario `{name}`: pruebas inventadas (mutaciones de entradas)"]
    if not findings:
        L.append("- OK: cambiar cada entrada, desde cero o editando, da el mismo resultado y mantiene las identidades")
    else:
        from collections import Counter
        cnt = Counter((f["tipo"], f.get("estado", "")) for f in findings)
        L.append("- resumen: " + ", ".join(f"{n} {t}{' [' + e + ']' if e else ''}" for (t, e), n in sorted(cnt.items())))
    for f in findings[:limit]:
        est = f" [{f['estado']}]" if "estado" in f else ""
        d = f["detalle"] if isinstance(f["detalle"], str) else "; ".join(f"`{r}`: {x} ≠ {y}" for r, x, y in f["detalle"][:6])
        L.append(f"- **{f['tipo']}**{est} `{f['mutacion']}`: {d}")
    if len(findings) > limit:
        L.append(f"- … y {len(findings) - limit} hallazgos más")
    return "\n".join(L)


def render_regression(name, verdicts):
    L = [f"### Escenario `{name}`: base vs cambio"]
    if not verdicts:
        L.append("- OK: el resultado de referencia no cambió y la equivalencia de caminos se mantiene")
    for v in verdicts:
        d = v["detalle"]
        det = d if isinstance(d, str) else "; ".join(f"`{r}`: {x} → {y}" for r, x, y in d)
        L.append(f"- **{v['tipo']}** `{v['camino']}`: {det}")
    return "\n".join(L)
