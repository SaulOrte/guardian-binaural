#!/usr/bin/env python3
"""Coherencia entre invariantes: detecta choques al generarlas y al agregar una nueva.

    guardian.py consistency                       # revisa el conjunto generado
    guardian.py consistency --candidate nueva.yml # ¿la nueva choca con las existentes?

Qué detecta (todo heurístico y determinista; lo dudoso lo decide producto):
  ERROR     id duplicado · guard huérfano (apunta a un miembro que ya no existe)
  REVISAR   posible contradicción: dos invariantes sobre el MISMO miembro con
              - polaridad opuesta (una obliga, otra prohíbe/rechaza) o
              - cifras distintas para lo mismo (tolerancias, porcentajes, umbrales)
            redundancia: mismo módulo, mismos guards y texto casi igual
  INFO      zona compartida: invariantes de módulos distintos que gobiernan el mismo
            miembro; deben poder cumplirse a la vez (no es un choque, es donde mirar)

Con --candidate sale con código 1 si la nueva produce ERROR o REVISAR contra las existentes.
"""
import argparse
import difflib
import itertools
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

NEG = re.compile(r"(?i)\b(no\s+deb(e|en)|nunca|shall\s+not|must\s+not|no\s+(se\s+)?(puede|permite|genera|crea|modifica|recalcula|escribe)|"
                 r"prohib\w+|rechaz\w+|impid\w+|bloque\w+)\b")
NUM = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)?\s?%?")
WORD = re.compile(r"[a-záéíóúñ_]{5,}")
STOP = set("deber debe deben sistema cuando campo factura valor solo todas todos cada misma mismo para desde entre sobre donde donde".split())


# Métodos que casi todo módulo sobrescribe: compartirlos no dice nada del dominio.
GENERIC = {"create", "write", "unlink", "default_get", "copy", "name_get", "_compute_display_name",
           "search", "read", "fields_get", "onchange", "action_post"}


def _member_name(guard):
    return guard.rsplit(".", 1)[1].replace("field:", "") if "." in guard else guard


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.;])\s+", text or "") if s.strip()]


def _words(s):
    return {w for w in WORD.findall(s.lower()) if w not in STOP}


def _nums(s):
    out = set()
    for n in NUM.findall(s):
        n = n.replace(" ", "").replace(",", ".").rstrip("%")
        if len(n) > 1 or n != n.rstrip("%"):
            try:
                v = float(n)
                if v >= 1000 and v == int(v):  # números de ticket/PR, no cifras de negocio
                    continue
                out.add(f"{v:g}")
            except ValueError:
                pass
    return out


def _sents_about(inv, member):
    key = member.lower()
    return [s for s in _sentences(inv.get("texto") or inv.get("detalle") or inv.get("regla", ""))
            if key in s.lower()]


def analyze(invs, members, only_ids=None, campos=None):
    """members: {"modelo.miembro": {...}} del baseline. only_ids: limita a pares con esos ids."""
    F = []

    def add(nivel, tipo, ids, detalle):
        if only_ids is None or set(ids) & only_ids:
            F.append({"nivel": nivel, "tipo": tipo, "ids": list(ids), "detalle": detalle})

    # --- ERROR: ids duplicados
    seen = defaultdict(int)
    for i in invs:
        seen[i["id"]] += 1
    for k, n in seen.items():
        if n > 1:
            add("ERROR", "id_duplicado", [k], f"el id aparece {n} veces")

    # --- ERROR: guards huérfanos
    for i in invs:
        for g in i.get("guards", []):
            if g not in members:
                add("ERROR", "guard_huerfano", [i["id"]], f"`{g}` ya no existe en el código base")

    by_guard = defaultdict(list)
    for i in invs:
        for g in i.get("guards", []):
            by_guard[g].append(i)

    # --- INFO: zonas compartidas entre módulos
    for g, lst in by_guard.items():
        mods = {m for i in lst for m in i.get("modulos", [])}
        if len(mods) > 1 and _member_name(g) not in GENERIC:
            add("INFO", "zona_compartida", [i["id"] for i in lst],
                f"`{g}` gobernado por {len(mods)} módulos: {', '.join(sorted(mods))}")

    # --- REVISAR: contradicciones sobre el mismo miembro
    seen_pairs = set()
    for g, lst in by_guard.items():
        name = _member_name(g)
        for a, b in itertools.combinations(lst, 2):
            if a["id"] == b["id"] or (a["id"], b["id"], g) in seen_pairs:
                continue
            seen_pairs.add((a["id"], b["id"], g))
            for sa in _sents_about(a, name):
                for sb in _sents_about(b, name):
                    if len(_words(sa) & _words(sb)) < 3:
                        continue  # hablan de cosas distintas del mismo miembro
                    # spec vs spec: el spec es solo apoyo y puede estar desactualizado;
                    # entre ellos es una ambigüedad a mirar, no un choque. Con código o
                    # con una candidata sí es REVISAR.
                    lvl = "INFO" if a.get("origen") == "spec" and b.get("origen") == "spec" else "REVISAR"
                    na, nb = bool(NEG.search(sa)), bool(NEG.search(sb))
                    # La polaridad solo se compara entre textos escritos por personas (spec o
                    # candidata). El texto generado desde el código no lleva polaridad.
                    human = a.get("origen") != "codigo" and b.get("origen") != "codigo"
                    if na != nb and human:
                        add(lvl, "polaridad_opuesta", [a["id"], b["id"]],
                            f"sobre `{g}`: «{sa[:160]}»  vs  «{sb[:160]}»")
                        break
                    xa, xb = _nums(sa), _nums(sb)
                    if xa and xb and not (xa & xb):
                        add(lvl, "cifras_distintas", [a["id"], b["id"]],
                            f"sobre `{g}`: {sorted(xa)} vs {sorted(xb)} — «{sa[:120]}» / «{sb[:120]}»")
                        break
                else:
                    continue
                break

    # --- REVISAR: el spec afirma un valor por defecto distinto al que tiene el CÓDIGO
    for i in invs:
        if i.get("origen") != "spec":
            continue
        for g in i.get("guards", []):
            info = (campos or {}).get(g)
            if not info:
                continue
            code_val = float(info["default"])
            for sent in _sents_about(i, _member_name(g)):
                if not re.search(r"(?i)defecto|default|predetermin", sent):
                    continue
                vals = set()
                for n in _nums(sent):
                    try:
                        vals.add(float(n.rstrip("%")))
                    except ValueError:
                        pass
                if vals and not any(abs(v - code_val) < 1e-9 for v in vals):
                    add("REVISAR", "spec_vs_codigo", [i["id"]],
                        f"`{g}`: el código tiene default={code_val:g} pero el spec dice {sorted(vals)} — "
                        f"manda el código; el spec está desactualizado o impreciso")
                    break

    # --- REVISAR: redundancia (mismo módulo, mismos guards, título parecido)
    for a, b in itertools.combinations(invs, 2):
        if a["modulos"] != b["modulos"] or not a.get("guards") or \
                set(a["guards"]) != set(b["guards"]):
            continue
        r = difflib.SequenceMatcher(None, a["regla"].lower(), b["regla"].lower()).ratio()
        if r >= 0.9:
            add("REVISAR", "redundante", [a["id"], b["id"]],
                f"mismos guards y títulos casi iguales ({r:.0%})")
    return F


def summarize(F):
    c = defaultdict(int)
    for f in F:
        c[f["nivel"]] += 1
    return dict(c)


def render(F, limit=15):
    out = []
    for nivel in ("ERROR", "REVISAR", "INFO"):
        sel = [f for f in F if f["nivel"] == nivel]
        out.append(f"### {nivel} ({len(sel)})")
        for f in sel[:limit]:
            out.append(f"- [{f['tipo']}] {' ↔ '.join(f['ids'][:3])}: {f['detalle']}")
        if len(sel) > limit:
            out.append(f"- … y {len(sel) - limit} más (ver --all)")
    return "\n".join(out)


def main(argv=None):
    import sync as gs
    import ws as W
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidate", help="YAML con invariantes nuevas a validar")
    ap.add_argument("--all", action="store_true", help="mostrar todos los hallazgos")
    ap.add_argument("--root", help="raíz del espacio de trabajo (por defecto, la carpeta que contiene los repos)")
    a = ap.parse_args(argv)
    ws = W.Workspace(W.find_root(a.root))
    gs.sync(ws, quiet=True)
    invs, baseline, _ = gs.load(ws)
    members = baseline["miembros"]
    only = None
    if a.candidate:
        cands = gs.parse_yaml(Path(a.candidate).read_text()).get("invariantes", [])
        for c in cands:
            c.setdefault("origen", "candidata")
            c.setdefault("guards", [])
            c.setdefault("modulos", [])
            c["texto"] = c.get("texto") or c.get("regla", "")
        only = {c["id"] for c in cands}
        invs = [i for i in invs if i["id"] not in only] + cands
    F = analyze(invs, members, only, baseline.get("campos"))
    print(render(F, limit=10**6 if a.all else 15))
    if a.candidate and any(f["nivel"] in ("ERROR", "REVISAR") for f in F):
        print("\n✗ La candidata choca con las existentes: producto debe resolver antes de aceptarla.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
