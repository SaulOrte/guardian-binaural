"""¿Hace falta lo que el cambio agrega? Funciones, campos y sobrescrituras que podrían sobrar.

Evidencia estática (AST + git) para cuestionar código innecesario antes de aprobar:

  1. Funciones nuevas: cortas y con un solo llamador (podrían vivir en él), casi iguales a otra que ya existe
     en el modelo (duplicado) o privadas sin llamador ni `super()` (¿quién la usa?).
  2. Campos nuevos: calculados y almacenados (¿hace falta guardarlos?), relacionados almacenados (copia de
     un dato que ya existe), banderas booleanas que solo usa el código para decidir algo (¿basta una
     validación o un cálculo sin almacenar?) y nombres casi iguales a un campo existente del modelo.
  3. Sobrescrituras completas: un método heredado que no llama a `super()` y copia buena parte del método
     padre para cambiar poco (mejor `super()` y ajustar, o un hook en el padre).

Son señales, no veredictos: la revisión debe confirmarlas leyendo el diff.
"""
import ast
import difflib

import ws as W

SHORT = 4          # sentencias: una función así de corta con un solo llamador cabe en él
SIMILAR = 0.85     # parecido de cuerpos para considerar dos funciones duplicadas
COPY = 0.6         # parecido con el método padre para considerar que lo copia
FRAMEWORK = ("_compute_", "_inverse_", "_search_", "_onchange_", "_check_", "_default_", "_selection_")


def _classes(src):
    try:
        return [n for n in ast.parse(src).body if isinstance(n, ast.ClassDef)]
    except SyntaxError:
        return []


def _model(cls):
    name = inherit = None
    for st in cls.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            v = st.value
            first = v.elts[0] if isinstance(v, (ast.List, ast.Tuple)) and v.elts else v
            val = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None
            if st.targets[0].id == "_name":
                name = val
            elif st.targets[0].id == "_inherit":
                inherit = val
    return name or inherit


def transient(cls):
    """Modelo transitorio (asistente): sus campos se guardan por diseño y no se importan."""
    return any((getattr(b, "attr", None) or getattr(b, "id", None)) == "TransientModel" for b in cls.bases)


def methods(src):
    """{(modelo, método): FunctionDef}."""
    return {(_model(c), f.name): f for c in _classes(src) if _model(c)
            for f in c.body if isinstance(f, ast.FunctionDef)}


def fields(src):
    """{(modelo, campo): {tipo, kw}}."""
    out = {}
    for c in _classes(src):
        m = _model(c)
        for st in c.body if m else []:
            if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name) and isinstance(st.value, ast.Call) \
                    and isinstance(st.value.func, ast.Attribute) and isinstance(st.value.func.value, ast.Name) \
                    and st.value.func.value.id == "fields":
                out[(m, st.targets[0].id)] = {"tipo": st.value.func.attr, "transient": transient(c),
                                              "kw": {k.arg: k.value for k in st.value.keywords if k.arg}}
    return out


def _true(kw, key):
    v = kw.get(key)
    return isinstance(v, ast.Constant) and v.value is True


def _body(fn):
    """Cuerpo normalizado (sin docstring) para comparar funciones."""
    body = fn.body[1:] if fn.body and isinstance(fn.body[0], ast.Expr) and isinstance(
        getattr(fn.body[0], "value", None), ast.Constant) else fn.body
    return "\n".join(ast.unparse(s) for s in body), sum(isinstance(n, ast.stmt) for s in body for n in ast.walk(s))


def _calls_super(fn):
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Call)
               and getattr(n.func.value.func, "id", None) == "super" for n in ast.walk(fn))


def _callers(tree, name):
    """Funciones del archivo que llaman a `name` (por atributo o por nombre de método en una cadena)."""
    out = set()
    for f in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        for n in ast.walk(f):
            if (isinstance(n, ast.Attribute) and n.attr == name) or (
                    isinstance(n, ast.Constant) and n.value == name):
                out.add(f.name)
    out.discard(name)
    return out


def _field_uses(tree, name):
    """Dónde usa el código el campo: en condiciones, en escrituras o en otra parte."""
    conds = writes = other = 0
    tests = {id(x) for n in ast.walk(tree) if isinstance(n, (ast.If, ast.IfExp, ast.While, ast.Assert))
             for x in ast.walk(n.test)}
    for n in ast.walk(tree):
        hit = (isinstance(n, ast.Attribute) and n.attr == name) or (isinstance(n, ast.Constant) and n.value == name)
        if not hit:
            continue
        if id(n) in tests:
            conds += 1
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) or isinstance(n, ast.Constant):
            writes += 1
        else:
            other += 1
    return conds, writes, other


def _used_elsewhere(repo, ref, name, path):
    """¿Se nombra `name` en otro archivo del repo (código, vistas, datos)?"""
    out = W.git(repo, "grep", "-l", "-w", name, ref, check=False) or ""
    return any(l.split(":", 1)[1] != path for l in out.splitlines() if ":" in l)


def _parent_bodies(sources, model, member, own):
    """Cuerpos del mismo método en otros módulos de los repos (posibles padres)."""
    out = []
    for repo, ref in sources:
        res = W.git(repo, "grep", "-l", f"def {member}(", ref, "--", "*.py", check=False) or ""
        paths = [l.split(":", 1)[1] for l in res.splitlines() if ":" in l and "/tests/" not in l]
        for path, src in W.read_many(repo, ref, paths).items():
            if (repo.name, path) == own:
                continue
            fn = methods(src or "").get((model, member))
            if fn:
                out.append((path.split("/")[0], _body(fn)[0]))
    return out


def analyze(ws, repo, rng, res, baseline):
    base, head = rng.split("..")[0], rng.split("..")[-1]
    by_file = {}
    for c in res["miembros_tocados"]:
        if not c["eliminado"]:
            by_file.setdefault(c["archivo"], []).append(c)
    own_clone = ws.clone_of(repo) if ws else None
    sources = [(repo, head)] + [(c, "HEAD") for c in (ws.clones() if ws else []) if c != own_clone]
    known = baseline.get("miembros", {}) if baseline else {}
    out = []
    for path, members in by_file.items():
        new_src, old_src = W.read(repo, head, path) or "", W.read(repo, base, path) or ""
        try:
            tree = ast.parse(new_src)
        except SyntaxError:
            continue
        nm, om = methods(new_src), methods(old_src)
        nf, of = fields(new_src), fields(old_src)
        for c in members:
            model, member = c["modelo"], c["miembro"]
            key = f"{model}.{member}"
            if member.startswith("field:"):
                name = member[len("field:"):]
                f = nf.get((model, name))
                if not f or (model, name) in of or f["transient"]:
                    continue
                kw = f["kw"]
                if "compute" in kw and _true(kw, "store"):
                    out.append((key, "CAMPO-CALCULADO-ALMACENADO",
                                "se guarda en la tabla un valor que se puede calcular: ¿se busca, agrupa o reporta "
                                "por él? Si no, sin `store=True`"))
                if "related" in kw and _true(kw, "store"):
                    out.append((key, "CAMPO-COPIA", f"almacena una copia de `{ast.unparse(kw['related'])}`: "
                                                    "¿basta con leer el original o un relacionado sin almacenar?"))
                if f["tipo"] == "Boolean" and "compute" not in kw and "related" not in kw:
                    conds, writes, _ = _field_uses(tree, name)
                    if conds:
                        out.append((key, "CAMPO-BANDERA",
                                    f"booleano que el código escribe ({writes}) y consulta en condiciones ({conds}): "
                                    "¿basta con una validación, el contexto o un cálculo sin almacenar en vez de "
                                    "una columna nueva?"))
                existing = sorted({k.split(".field:", 1)[1] for k in known if k.startswith(f"{model}.field:")} - {name})
                close = difflib.get_close_matches(name, existing, n=2, cutoff=0.85)
                if close:
                    out.append((key, "CAMPO-PARECIDO", "el modelo ya tiene " + ", ".join(f"`{x}`" for x in close)
                                + ": ¿se puede reutilizar en vez de crear otro?"))
                continue
            fn = nm.get((model, member))
            if not fn:
                continue
            body, size = _body(fn)
            inherited = key in known and set(known[key]) - {c["modulo"]}
            if (model, member) not in om and not inherited:
                callers = _callers(tree, member)
                elsewhere = _used_elsewhere(repo, head, member, path)
                if len(callers) == 1 and not elsewhere and size <= SHORT and not member.startswith(FRAMEWORK):
                    out.append((key, "FUNCION-UN-LLAMADOR",
                                f"{size} sentencias y solo la llama `{next(iter(callers))}`: ¿cabe dentro de ella?"))
                for (m2, other), fn2 in nm.items():
                    if m2 == model and other != member and size >= 2 and \
                            difflib.SequenceMatcher(None, body, _body(fn2)[0]).ratio() >= SIMILAR:
                        out.append((key, "FUNCION-DUPLICADA",
                                    f"casi igual a `{other}` del mismo modelo: reutilízala o parametrízala"))
                        break
                if member.startswith("_") and not member.startswith(FRAMEWORK) and not callers and not elsewhere \
                        and not _calls_super(fn) and not fn.decorator_list:
                    out.append((key, "FUNCION-SIN-LLAMADOR",
                                "privada, sin llamador en el archivo ni `super()`: ¿la usa alguien o sobra?"))
            elif not _calls_super(fn) and size >= SHORT:
                for mod, parent in _parent_bodies(sources, model, member, (repo.name, path)):
                    ratio = difflib.SequenceMatcher(None, body, parent).ratio()
                    if ratio >= COPY:
                        out.append((key, "SOBRESCRITURA-COMPLETA",
                                    f"no llama a `super()` y copia el {int(ratio * 100)}% del método de `{mod}`: "
                                    "para un cambio pequeño llama a `super()` y ajusta, o agrega un hook en el padre"))
                        break
    return out


def render(items):
    if not items:
        return "  - sin funciones, campos ni sobrescrituras que parezcan sobrar"
    return "\n".join(f"  - **{tipo}** `{k}`: {det}" for k, tipo, det in items)
