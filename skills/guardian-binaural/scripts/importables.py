"""Campos nuevos o tocados frente al asistente de importación (base_import).

Cada campo que el cambio agrega o modifica plantea una decisión de producto que el ticket casi nunca dice:
¿debe poder cargarse desde el asistente de importación del módulo para los casos del ticket? Algunos no deben
aparecer (los calcula la localización o solo los escribe el código) y otros solo pueden entrar con una
validación al importar. Este módulo reúne la evidencia estática para que la revisión exija esa decisión:

  1. Si el asistente lo ofrece hoy. Odoo (base_import.get_fields_tree) ofrece todo campo que `fields_get`
     no marca `readonly`: un campo calculado o relacionado sin `inverse` es de solo lectura salvo
     `readonly=False` explícito.
  2. Filtros del asistente en los repos: clases que heredan `base_import.import` y nombran el campo
     (literal o por prefijo `algo_`).
  3. Validaciones al importar del modelo: `_load_records*` o `load` sobrescritos.

No reemplaza la decisión: la pide.
"""
import ast

import ws as W

IMPORT_WIZARD = "base_import.import"
IMPORT_HOOKS = ("_load_records", "_load_records_create", "_load_records_write", "load")


def _str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _model_of(cls):
    name, inherit = None, []
    for st in cls.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            if st.targets[0].id == "_name":
                name = _str(st.value)
            elif st.targets[0].id == "_inherit":
                v = st.value
                inherit = [_str(e) for e in v.elts] if isinstance(v, (ast.List, ast.Tuple)) else [_str(v)]
                inherit = [x for x in inherit if x]
    return name or (inherit[:1] or [None])[0], inherit


def _classes(src):
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    return [n for n in tree.body if isinstance(n, ast.ClassDef)]


def field_defs(src):
    """{(modelo, campo): propiedades} de las declaraciones `fields.X(...)` de un archivo."""
    out = {}
    for cls in _classes(src):
        model, _ = _model_of(cls)
        if not model:
            continue
        for st in cls.body:
            if not (isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name)):
                continue
            v = st.value
            if not (isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                    and isinstance(v.func.value, ast.Name) and v.func.value.id == "fields"):
                continue
            kw = {k.arg: k.value for k in v.keywords if k.arg}
            ro = kw.get("readonly")
            out[(model, st.targets[0].id)] = {
                "tipo": v.func.attr,
                "transient": any((getattr(b, "attr", None) or getattr(b, "id", None)) == "TransientModel"
                                 for b in cls.bases),
                "compute": "compute" in kw,
                "related": "related" in kw,
                "inverse": "inverse" in kw,
                # True/False explícitos; None si no se declara o es una expresión
                "readonly": ro.value if isinstance(ro, ast.Constant) and isinstance(ro.value, bool) else None,
            }
    return out


def offered(p):
    """¿El asistente de importación nativo ofrece el campo como columna?"""
    if p["readonly"] is not None:
        return not p["readonly"]
    return not ((p["compute"] or p["related"]) and not p["inverse"])


def _literals(src):
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def mentions(literals, name, model=None):
    """El filtro nombra el campo, literal o por un prefijo terminado en `_` (y al modelo, si se da)."""
    if model and model not in literals:
        return False
    return name in literals or any(x.endswith("_") and len(x) > 2 and name.startswith(x) for x in literals)


def scan_hooks(sources):
    """sources: [(repo, ref)]. -> (filtros [(ruta, literales)], validaciones {modelo: ['mod:método']})."""
    filters, validators, seen = [], {}, set()
    for repo, ref in sources:
        out = W.git(repo, "grep", "-lE", r"base_import\.import|def (_load_records\w*|load)\(", ref, "--", "*.py",
                    check=False) or ""
        paths = [l.split(":", 1)[1] for l in out.splitlines() if ":" in l and "/tests/" not in l]
        for path, src in W.read_many(repo, ref, paths).items():
            key = f"{repo.name}/{path}"
            if key in seen or not src:
                continue
            seen.add(key)
            for cls in _classes(src):
                model, inherit = _model_of(cls)
                if IMPORT_WIZARD in inherit or model == IMPORT_WIZARD:
                    filters.append((key, _literals(src)))
                    continue
                hooks = [st.name for st in cls.body if isinstance(st, ast.FunctionDef) and st.name in IMPORT_HOOKS]
                if model and hooks:
                    validators.setdefault(model, []).extend(f"{path.split('/')[0]}:{h}" for h in hooks)
    return filters, validators


def analyze(ws, repo, rng, res):
    base, head = rng.split("..")[0], rng.split("..")[-1]
    touched = [c for c in res["miembros_tocados"] if c["miembro"].startswith("field:") and not c["eliminado"]]
    if not touched:
        return []
    own = ws.clone_of(repo) if ws else None
    sources = [(repo, head)] + [(c, "HEAD") for c in (ws.clones() if ws else []) if c != own]
    filters, validators = scan_hooks(sources)
    out, cache = [], {}
    for c in touched:
        name = c["miembro"][len("field:"):]
        if c["archivo"] not in cache:
            cache[c["archivo"]] = (field_defs(W.read(repo, head, c["archivo"]) or ""),
                                   field_defs(W.read(repo, base, c["archivo"]) or ""))
        new, old = (d.get((c["modelo"], name)) for d in cache[c["archivo"]])
        if not new or new["transient"]:      # los asistentes no se importan
            continue
        out.append({
            "modelo": c["modelo"], "campo": name, "modulo": c["modulo"], "tipo": new["tipo"],
            "nuevo": old is None, "ofrecido": offered(new), "antes": offered(old) if old else None,
            "filtros": [p for p, lits in filters if mentions(lits, name, c["modelo"])],
            "hay_filtro": bool(filters),
            "validaciones": sorted(set(validators.get(c["modelo"], []))),
        })
    return out


def render(items):
    if not items:
        return "_El cambio no agrega ni toca campos._"
    L = []
    for x in items:
        estado = "**nuevo**" if x["nuevo"] else "modificado"
        ofr = "el asistente **lo ofrece**" if x["ofrecido"] else "el asistente no lo ofrece (solo lectura)"
        if x["antes"] is not None and x["antes"] != x["ofrecido"]:
            ofr += " — **cambió con este PR** (antes " + ("sí" if x["antes"] else "no") + ")"
        if x["filtros"]:
            ofr += "; un filtro lo oculta: " + ", ".join(f"`{p}`" for p in x["filtros"])
        L.append(f"- {estado} `{x['modelo']}.{x['campo']}` ({x['tipo']}, `{x['modulo']}`): {ofr}"
                 + ("; validación al importar: " + ", ".join(f"`{v}`" for v in x["validaciones"])
                    if x["validaciones"] else ""))
    L.append("> **DECISIÓN-IMPORTACION pendiente:** para los casos del ticket, el autor o producto debe "
             "especificar por cada campo si (a) entra en el asistente de importación tal cual, (b) no debe "
             "aparecer (ocultarlo en el filtro de `base_import.import` del módulo) o (c) entra solo con "
             "validación al importar (`_load_records` con `import_file` en el contexto) y una prueba que importe "
             "un valor inválido. Si ni el ticket ni el PR lo dicen, pídelo antes de aprobar.")
    return "\n".join(L)
