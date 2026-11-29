"""Flujos reconocidos desde los TESTS que ya existen en los repos.

Los repos ya contienen sus flujos escritos como tests (venta -> factura -> pago -> retención...). En vez de
pedir que alguien los reescriba como escenarios, se leen con AST (sin ejecutar nada) y se cataloga, por cada
test, qué modelos recorre y qué métodos invoca, resolviendo las clases base y los helpers que arman los
documentos (setUp, mixins como `RetentionFlowHelpers`...).

Con ese catálogo, un cambio selecciona los tests de CUALQUIER módulo o repo que atraviesen lo tocado, no solo
los del módulo tocado.
"""
import ast
import re
from collections import defaultdict

import codefacts as cf

GENERIC = cf.GENERIC | {"search", "browse", "ensure_one", "mapped", "filtered", "sorted", "with_context",
                        "sudo", "with_user", "exists", "flush_all", "invalidate_all", "assertEqual", "assertTrue"}
SETUPS = ("setUpClass", "setUp", "setUpData")
_MODEL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")


# ------------------------------------------------------------------ extracción
def method_refs(fn, known_models):
    """Modelos (en orden de aparición) y métodos que usa un método de test."""
    found, calls, self_calls = [], set(), set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Attribute) and n.value.attr == "env" \
                and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            found.append((n.lineno, n.col_offset, "m", n.slice.value))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in known_models:
            found.append((n.lineno, n.col_offset, "m", n.value))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if isinstance(n.func.value, ast.Name) and n.func.value.id == "self":
                self_calls.add(n.func.attr)
                found.append((n.lineno, n.col_offset, "s", n.func.attr))
            else:
                calls.add(n.func.attr)
    seq = [(k, v) for _, _, k, v in sorted(found) if k == "s" or _MODEL.match(v)]
    models = []
    for k, v in seq:
        if k == "m" and v not in models:
            models.append(v)
    return {"models": models, "calls": calls, "self_calls": self_calls, "seq": seq}


def parse_test_file(src, known_models):
    """Clases del archivo: [{name, bases, methods: {nombre: refs}}]. Incluye helpers y mixins."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        bases = [b.id if isinstance(b, ast.Name) else b.attr for b in cls.bases
                 if isinstance(b, (ast.Name, ast.Attribute))]
        methods = {fn.name: method_refs(fn, known_models) for fn in cls.body
                   if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))}
        out.append({"name": cls.name, "bases": bases, "methods": methods})
    return out


def _mro(rec, table, depth=6):
    chain, queue, seen = [], [rec], {rec["name"]}
    while queue and len(chain) < 24:
        cur = queue.pop(0)
        chain.append(cur)
        if depth <= 0:
            continue
        for b in cur["bases"]:
            for cand in table.get(b, ()):
                if cand["name"] not in seen or cand is not cur:
                    if id(cand) not in {id(c) for c in chain}:
                        queue.append(cand)
        depth -= 0
    return chain


def resolve_test(rec, mname, table):
    """Modelos (en orden REAL de ejecución) y métodos de un test, expandiendo en su sitio las llamadas a
    helpers (`self._make_invoice()`) y anteponiendo el setUp de toda la jerarquía de clases."""
    chain = _mro(rec, table)
    models, calls, body = [], set(), []   # body = solo lo que ejecuta el test (sin el setUp compartido)

    def find(name):
        for c in chain:
            if name in c["methods"]:
                return c["methods"][name]
        return None

    def expand(name, depth, stack, in_body=False):
        refs = find(name)
        if refs is None or depth > 4 or name in stack:
            return
        calls.update(refs["calls"])
        for kind, val in refs["seq"]:
            if kind == "m":
                if val not in models:
                    models.append(val)
                if in_body and val not in body:
                    body.append(val)
            elif not val.startswith("assert"):
                expand(val, depth + 1, stack | {name}, in_body)

    for c in reversed(chain):  # la base se prepara antes que la clase hija
        for st in SETUPS:
            if st in c["methods"]:
                refs = c["methods"][st]
                calls.update(refs["calls"])
                for kind, val in refs["seq"]:
                    if kind == "m":
                        if val not in models:
                            models.append(val)
                    elif not val.startswith("assert") and val not in SETUPS:
                        expand(val, 1, frozenset(SETUPS))
    expand(mname, 0, frozenset(), True)
    return models, calls, body


def build_catalog(test_sources, known_models, member_names):
    """test_sources: [(repo, módulo, ruta, texto)]. Devuelve {"tests": [...]}.

    Cada test: id (el mismo formato que el log de Odoo: módulo.archivo.Clase.método), repo, módulo,
    modelos en orden de aparición (la 'cadena' del flujo) y los métodos que invoca de entre los conocidos.
    """
    parsed, table = [], defaultdict(list)
    for repo, module, path, src in test_sources:
        stem = path.rsplit("/", 1)[-1][:-3]
        for rec in parse_test_file(src, known_models):
            rec["_meta"] = (repo, module, stem)
            table[rec["name"]].append(rec)
            parsed.append(rec)
    tests = []
    for rec in parsed:
        repo, module, stem = rec["_meta"]
        for mname in rec["methods"]:
            if not mname.startswith("test"):
                continue
            models, calls, body = resolve_test(rec, mname, table)
            tests.append({"id": f"{module}.{stem}.{rec['name']}.{mname}", "repo": repo, "modulo": module,
                          "models": models[:14], "chain": body[:8],
                          "calls": sorted(c for c in calls if c in member_names)[:60]})
    return {"tests": tests}


# ------------------------------------------------------------------- selección
def signature(test, n=6):
    """La cadena del flujo = modelos que recorre el propio test (no los del setUp compartido)."""
    return tuple((test.get("chain") or test["models"])[:n])


def select(catalog, touched, related_models=(), max_n=60):
    """Tests que cruzan lo tocado. touched: [(modelo, miembro)].

    nivel 1 (directo)   el test referencia el modelo Y llama al método tocado
    nivel 2 (por flujo) el test referencia el modelo tocado o uno de los alcanzados; se elige UN
                        representante por cadena de flujo distinta, priorizando las cadenas que cruzan más
                        modelos relevantes (diversidad antes que volumen: un hub como account.move
                        aparece en miles de tests)
    Devuelve {"directos": [...], "flujos": [...], "firmas": {firma: n_tests}, "elegidos": [ids]}.
    """
    t_models = {m for m, _ in touched}
    relevant = t_models | set(related_models)
    direct, by_flow = [], defaultdict(list)
    for t in catalog["tests"]:
        models, calls = set(t["models"]), set(t["calls"])
        if any(m in models and name in calls and name not in GENERIC for m, name in touched):
            direct.append(t)
        elif models & relevant:
            by_flow[signature(t)].append(t)
    ranked = sorted(by_flow.items(), key=lambda kv: (-len(set(kv[0]) & relevant), -len(kv[1]), kv[0]))
    reps = [ts[0] for _, ts in ranked]
    chosen = [t["id"] for t in direct][:max_n]
    for t in reps:
        if len(chosen) >= max_n:
            break
        if t["id"] not in chosen:
            chosen.append(t["id"])
    return {"directos": [t["id"] for t in direct], "flujos": reps,
            "firmas": {sig: len(ts) for sig, ts in ranked}, "elegidos": chosen}


def tags_for(ids):
    """Etiquetas de Odoo (`/módulo:Clase.método`) para una lista de ids módulo.archivo.Clase.método."""
    out = []
    for i in ids:
        module, _file, cls, meth = i.split(".", 3)
        out.append(f"/{module}:{cls}.{meth}")
    return out


def render(catalog, sel, touched, limit=6):
    L = []
    t_models = sorted({m for m, _ in touched})
    L.append(f"- {len(catalog['tests'])} tests catalogados; {len(sel['directos'])} llaman directo a lo tocado; "
             f"{len(sel['firmas'])} flujos distintos cruzan {', '.join(f'`{m}`' for m in t_models) or '—'}")
    for sig, n in list(sel["firmas"].items())[:limit]:
        L.append(f"  - flujo `{' → '.join(sig)}`: {n} tests")
    if sel["directos"]:
        L.append("- llamados directos: " + ", ".join(f"`{i}`" for i in sel["directos"][:5])
                 + (" …" if len(sel["directos"]) > 5 else ""))
    else:
        L.append("- **ningún test llama directamente a lo tocado**: solo lo ejercitan de forma indirecta por flujo")
    if not sel["firmas"] and not sel["directos"]:
        L.append("- **ningún test recorre un modelo relacionado con lo tocado: sin red de seguridad previa**")
    return "\n".join(L)
