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


def regression(base, head, reference="scratch", tol=0.005):
    """Veredictos del cambio. Devuelve lista de dicts {tipo, camino, detalle}.

    tipos:
      CAMBIO-DE-COMPORTAMIENTO  la referencia cambió entre base y cambio (decide producto)
      REGRESION-CONSISTENCIA    un camino era equivalente en la base y ya no
      PREEXISTENTE              la equivalencia ya estaba rota en la base y el cambio no la empeora
                                (si la empeora, es REGRESION-CONSISTENCIA agravada)
      MEJORA                    estaba rota en la base y el cambio la arregla
      ERROR                     el escenario falló (en la base o en el cambio)
    """
    out = []
    for side, res in (("base", base), ("cambio", head)):
        if reference in res.get("errors", {}):
            out.append({"tipo": "ERROR", "camino": reference,
                        "detalle": f"el camino de referencia falló en {side}: {res['errors'][reference]}"})
    if out:
        return out
    ref_diff = diff_obs(base["paths"][reference], head["paths"][reference], tol)
    if ref_diff:
        out.append({"tipo": "CAMBIO-DE-COMPORTAMIENTO", "camino": reference,
                    "detalle": ref_diff[:8]})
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


def worst(verdicts):
    """Código de salida: 1 si hay regresión, cambio de comportamiento o error; 0 en otro caso."""
    return 1 if any(v["tipo"] in ("REGRESION-CONSISTENCIA", "CAMBIO-DE-COMPORTAMIENTO", "ERROR") for v in verdicts) else 0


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


def render_regression(name, verdicts):
    L = [f"### Escenario `{name}`: base vs cambio"]
    if not verdicts:
        L.append("- OK: el resultado de referencia no cambió y la equivalencia de caminos se mantiene")
    for v in verdicts:
        d = v["detalle"]
        det = d if isinstance(d, str) else "; ".join(f"`{r}`: {x} → {y}" for r, x, y in d)
        L.append(f"- **{v['tipo']}** `{v['camino']}`: {det}")
    return "\n".join(L)
