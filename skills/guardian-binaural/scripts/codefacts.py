"""Hechos del código: la fuente de verdad de las invariantes.

Las invariantes parten de lo que el código HACE hoy en la rama base. El spec
(openspec) puede estar desactualizado o ser impreciso, así que solo se usa como
contexto de apoyo y para detectar desacuerdos con el código.

De cada archivo .py (por AST, sin ejecutar Odoo) se extraen:
  - restricciones: @api.constrains, _sql_constraints, models.Constraint
  - derivaciones: campos almacenados calculados y de qué dependen
  - cadena de herencia de cada miembro y si cada sobrescritura llama a super()
  - defaults numéricos de campos (para contrastar con lo que dice el spec)
"""
import ast
import hashlib

EXC = {"UserError", "ValidationError", "AccessError", "RedirectWarning"}
GENERIC = {"create", "write", "unlink", "default_get", "copy", "name_get", "search",
           "read", "fields_get", "onchange", "_compute_display_name"}


def _strs(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _un(node, n=140):
    try:
        return ast.unparse(node)[:n]
    except Exception:
        return "?"


def _kwstr(kw, key):
    if key in kw:
        v = _strs(kw[key])
        return v[0] if v else None
    return None


_NOT_FIELDS = {"env", "context", "_context", "ids", "id", "display_name"}


def _collect_writes(n, writes):
    """Campos que un método ESCRIBE: `rec.campo = ...`, `vals['campo'] = ...`, `.write({...})`, `.update({...})`."""
    targets = []
    if isinstance(n, ast.Assign):
        targets = n.targets
    elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
        targets = [n.target]
    for t in targets:
        if isinstance(t, ast.Attribute) and not t.attr.startswith("_") and t.attr not in _NOT_FIELDS:
            writes.add(t.attr)
        elif isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and isinstance(t.slice.value, str):
            writes.add(t.slice.value)
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("write", "update", "create"):
        for a in n.args:
            if isinstance(a, ast.Dict):
                writes.update(k.value for k in a.keys if isinstance(k, ast.Constant) and isinstance(k.value, str))
        for kw in n.keywords:
            if kw.arg:
                writes.add(kw.arg)


def _method_info(fn):
    decos = {}
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute):
            decos.setdefault(d.func.attr, []).extend(
                s for a in d.args for s in _strs(a))
    has_super = any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Call) and isinstance(n.func.value.func, ast.Name)
        and n.func.value.func.id == "super" for n in ast.walk(fn))
    raises, conds, writes = [], [], set()
    for n in ast.walk(fn):
        _collect_writes(n, writes)
        if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call):
            nm = getattr(n.exc.func, "id", getattr(n.exc.func, "attr", ""))
            if nm in EXC:
                raises.append((nm, _un(n.exc.args[0], 100) if n.exc.args else ""))
        if isinstance(n, ast.If) and any(isinstance(x, ast.Raise) for b in n.body for x in ast.walk(b)):
            conds.append(_un(n.test))
    return {"decos": decos, "super": has_super, "raises": raises, "conds": conds, "writes": writes}


def extract(src, module):
    """-> dict con members, fields, invs (invariantes de código sin id de cadena)."""
    out = {"members": [], "fields": [], "invs": []}
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    lines = src.splitlines()
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        name, inherit = None, []
        for st in cls.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                if st.targets[0].id == "_name":
                    v = _strs(st.value)
                    name = v[0] if v else None
                elif st.targets[0].id == "_inherit":
                    inherit = _strs(st.value)
        model = name or (inherit[:1] or [None])[0]
        if not model:
            continue
        methods = {st.name: st for st in cls.body if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for fn in methods.values():
            info = _method_info(fn)
            h = hashlib.sha1("\n".join(lines[fn.lineno - 1:fn.end_lineno]).encode()).hexdigest()[:10]
            out["members"].append({"model": model, "member": fn.name, "a": fn.lineno, "b": fn.end_lineno,
                                   "h": h, "super": info["super"],
                                   "doc": (ast.get_docstring(fn) or "")[:400],
                                   "writes": sorted(w for w in info["writes"] if w not in ("write", "update"))[:25]})
            if "constrains" in info["decos"]:
                fields = info["decos"]["constrains"]
                out["invs"].append({
                    "kind": "constrains", "model": model, "name": fn.name, "fields": fields,
                    "texto": (f"Al guardar {model}, `{fn.name}` valida {', '.join(fields) or 'el registro'}"
                              + (f" y lanza error cuando: {' | '.join(info['conds'][:3])}" if info["conds"] else "")
                              + (f". Mensajes: {' | '.join(m for _, m in info['raises'][:2])}" if info["raises"] else "")
                              + "."),
                })
        for st in cls.body:
            if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name):
                tgt = st.targets[0].id
                v = st.value
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute):
                    if isinstance(v.func.value, ast.Name) and v.func.value.id == "fields":
                        kw = {k.arg: k.value for k in v.keywords if k.arg}
                        default = None
                        if "default" in kw and isinstance(kw["default"], ast.Constant) \
                                and isinstance(kw["default"].value, (int, float)) \
                                and not isinstance(kw["default"].value, bool):
                            default = kw["default"].value
                        out["members"].append({"model": model, "member": "field:" + tgt, "a": st.lineno,
                                               "b": st.end_lineno,
                                               "h": hashlib.sha1("\n".join(lines[st.lineno - 1:st.end_lineno]).encode()).hexdigest()[:10],
                                               "super": False, "default": default,
                                               "string": _kwstr(kw, "string"), "help": (_kwstr(kw, "help") or "")[:400]})
                        comp = _strs(kw["compute"])[0] if "compute" in kw and _strs(kw["compute"]) else None
                        stored = isinstance(kw.get("store"), ast.Constant) and kw["store"].value is True
                        deps = []
                        if comp and comp in methods:
                            deps = _method_info(methods[comp])["decos"].get("depends", [])
                        if comp:
                            out["fields"].append({"model": model, "name": tgt, "compute": comp,
                                                  "stored": stored, "deps": deps})
                        if comp and stored:
                            out["invs"].append({
                                "kind": "derivacion", "model": model, "name": tgt, "compute": comp,
                                "fields": deps,
                                "texto": (f"`{tgt}` de {model} es un campo almacenado calculado por `{comp}`"
                                          f" a partir de {', '.join(deps) or '(dependencias no declaradas)'}; "
                                          f"debe seguir siendo coherente con esas fuentes tras cualquier escritura que las cambie."),
                            })
                    elif v.func.attr == "Constraint" and v.args:
                        sql = _strs(v.args[0])
                        msg = _strs(v.args[1]) if len(v.args) > 1 else []
                        out["invs"].append({
                            "kind": "sql", "model": model, "name": tgt, "fields": [],
                            "texto": f"Restricción de base de datos `{tgt}` en {model}: {sql[0] if sql else '?'}"
                                     + (f" — «{msg[0]}»" if msg else "") + "."})
                elif tgt == "_sql_constraints" and isinstance(v, (ast.List, ast.Tuple)):
                    for el in v.elts:
                        if isinstance(el, (ast.Tuple, ast.List)) and len(el.elts) >= 2:
                            nm, sql = _strs(el.elts[0]), _strs(el.elts[1])
                            out["invs"].append({
                                "kind": "sql", "model": model, "name": nm[0] if nm else "?", "fields": [],
                                "texto": f"Restricción de base de datos `{nm[0] if nm else '?'}` en {model}: "
                                         f"{sql[0] if sql else '?'}."})
    return out


def _ancestors(mods, m):
    seen, stack = set(), list(mods.get(m, {}).get("depends", []))
    while stack:
        cur = stack.pop()
        if cur not in seen:
            seen.add(cur)
            stack.extend(mods.get(cur, {}).get("depends", []))
    return seen


def chain_invariants(members_by_key, manifests=None):
    """Una invariante por miembro definido en >=2 módulos (cadena de herencia del repo).

    members_by_key: {(model, member): {módulo: {"h":..., "super": bool}}}
    """
    out = []
    for (model, member), mods in sorted(members_by_key.items()):
        if len(mods) < 2 or member in GENERIC or member.startswith("field:"):
            continue
        # Solo cuenta como "sobrescritura sin super()" la de un módulo que tiene OTRO módulo
        # de la cadena entre sus ancestros; el módulo raíz define el método, no lo sobrescribe
        # (si sobrescribe core no se sabe aquí; eso lo comprueba guardian con el contenedor).
        sin_super = sorted(m for m, v in mods.items() if not v.get("super") and (
            manifests is None or any(o != m and o in _ancestors(manifests, m) for o in mods)))
        out.append({
            "model": model, "member": member, "modulos": sorted(mods), "sin_super": sin_super,
            "texto": (f"`{model}.{member}` está sobrescrito por {len(mods)} módulos ({', '.join(sorted(mods))}). "
                      f"El resultado final debe seguir resultando de toda la cadena."
                      + (f" Hoy sobrescriben SIN llamar a super(): {', '.join(sin_super)}." if sin_super else
                         " Hoy todas las sobrescrituras llaman a super().")),
        })
    return out
