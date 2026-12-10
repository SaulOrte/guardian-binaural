"""Calidad del cambio: ¿mejora las pruebas?, ¿es quirúrgico?, ¿ataca el origen o pone un parche?

Todo es evidencia estática sobre el diff (AST + git). No puede PROBAR que algo sea la causa raíz, pero sí
señalar lo que suele delatar un parche, y lo que el skill debe cuestionar antes de dar el cambio por bueno:

  1. Pruebas del PR:  tests nuevos sin aserciones o vacíos, aserciones debilitadas o eliminadas, tolerancias
     ensanchadas, tests desactivados o borrados, y tests nuevos que solo cubren el modelo del fix.
  2. Cirugía:  tamaño del cambio de producción, ruido de formato, dispersión (módulos/modelos distintos),
     cambios sin tests y manifiestos sin versión aumentada.
  3. Señales de parche:  excepciones tragadas, literales en condiciones, `sudo()` o banderas de contexto
     añadidos, validaciones reducidas, guardas de caso especial y ajustes DESPUÉS de `super()`.
  4. Origen vs síntoma:  otros puntos que escriben el mismo campo (un arreglo parcial deja a los demás
     escritores inconsistentes) y qué miembros ascendentes de la cadena lo escriben.
"""
import ast
import re
import textwrap

import codefacts as cf
import flows as FL
import ws as W

STRONG = {"assertEqual", "assertEquals", "assertAlmostEqual", "assertDictEqual", "assertListEqual",
          "assertCountEqual", "assertRecordValues", "assertRaises", "assertRaisesRegex", "assertNotEqual"}
WEAK = {"assertTrue", "assertFalse", "assertIsNone", "assertIsNotNone", "assertIs", "assertIsNot"}


# ----------------------------------------------------------------------- 1. tests
def _assert_name(call):
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")


# Helpers de aserción con nombre propio (`self._assert_values(...)`, `self._check_totals(...)`): cuentan como
# aserción aunque vivan en una clase base de otro archivo.
HELPER_PREFIXES = ("_assert", "assert_", "_check", "_verify", "_expect")


def _assert_helpers(cls):
    """Métodos no-test de la clase que contienen aserciones: llamarlos es verificar."""
    out = set()
    for fn in cls.body:
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and not fn.name.startswith("test") \
                and test_info(fn)["asserts"]:
            out.add(fn.name)
    return out


def test_info(fn, helpers=frozenset()):
    """Aserciones, fuerza, tolerancia, desactivado y vacuidad de un método de test."""
    asserts, strength, tols, vacuous = 0, 0, [], False
    for n in ast.walk(fn):
        if isinstance(n, ast.Assert):
            asserts += 1
            strength += 1
        elif isinstance(n, ast.Call):
            name = _assert_name(n)
            if isinstance(n.func, ast.Attribute) and (name in helpers or name.startswith(HELPER_PREFIXES)):
                asserts += 1
                strength += 2
            elif name.startswith("assert") or name == "fail":
                asserts += 1
                strength += 3 if name in STRONG else 1 if name in WEAK else 2
                if name == "assertAlmostEqual":
                    kw = {k.arg: k.value for k in n.keywords}
                    if "delta" in kw and isinstance(kw["delta"], ast.Constant):
                        tols.append(float(kw["delta"].value))
                    else:
                        places = kw["places"].value if "places" in kw and isinstance(kw["places"], ast.Constant) else 7
                        tols.append(10.0 ** -places)
                if name in ("assertTrue", "assertFalse") and n.args and isinstance(n.args[0], ast.Constant):
                    vacuous = True                                  # assertTrue(True)
                if name in ("assertEqual", "assertEquals") and len(n.args) >= 2 \
                        and ast.dump(n.args[0]) == ast.dump(n.args[1]):
                    vacuous = True                                  # assertEqual(x, x)
    skipped = any("skip" in ast.dump(d).lower() or "expectedFailure" in ast.dump(d) for d in fn.decorator_list) \
        or any(isinstance(n, ast.Call) and _assert_name(n) == "skipTest" for n in ast.walk(fn))
    return {"asserts": asserts, "strength": strength, "tol": max(tols) if tols else None, "skipped": skipped,
            "vacuous": vacuous, "models": FL.method_refs(fn, set())["models"]}


def tests_in(src):
    """{(Clase, método): (info, texto)} de los tests de un archivo."""
    try:
        tree = ast.parse(src or "")
    except SyntaxError:
        return {}
    lines = (src or "").splitlines()
    out = {}
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    helpers = set().union(*(_assert_helpers(c) for c in classes)) if classes else set()
    for cls in classes:
        for fn in cls.body:
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test"):
                out[(cls.name, fn.name)] = (test_info(fn, helpers), "\n".join(lines[fn.lineno - 1:fn.end_lineno]))
    return out


def test_delta(old_src, new_src, touched_models=()):
    """Hallazgos de los tests de UN archivo entre la base y el cambio.

    Devuelve (resumen, hallazgos); cada hallazgo {tipo, test, detalle, nivel}: `malo` es lo que debilita la
    red de seguridad, `aviso` lo que conviene revisar."""
    old, new = tests_in(old_src), tests_in(new_src)
    F = []
    add = lambda nivel, tipo, t, d: F.append({"nivel": nivel, "tipo": tipo, "test": f"{t[0]}.{t[1]}", "detalle": d})  # noqa: E731
    added = [k for k in new if k not in old]
    removed = [k for k in old if k not in new]
    modified = [k for k in new if k in old and new[k][1] != old[k][1]]
    for k in removed:
        add("malo", "TEST-ELIMINADO", k, "el test ya no existe")
    for k in added:
        info = new[k][0]
        if info["asserts"] == 0:
            add("malo", "SIN-ASERCIONES", k, "test nuevo que no verifica nada")
        if info["vacuous"]:
            add("malo", "ASERCION-VACIA", k, "assertTrue(True) / assertEqual(x, x): no puede fallar")
        if info["skipped"]:
            add("malo", "NUEVO-DESACTIVADO", k, "test nuevo ya saltado o con expectedFailure")
        models = set(info["models"])
        if touched_models and models and models <= set(touched_models) and len(models) <= 1:
            add("aviso", "SOLO-EL-FIX", k, f"solo recorre {', '.join(sorted(models))}: no ejercita el flujo completo")
    for k in modified:
        o, n = old[k][0], new[k][0]
        if n["asserts"] < o["asserts"]:
            add("malo", "ASERCIONES-MENOS", k, f"{o['asserts']} → {n['asserts']} aserciones")
        elif n["strength"] < o["strength"]:
            add("malo", "ASERCIONES-MAS-DEBILES", k, f"fuerza {o['strength']} → {n['strength']} (p. ej. assertEqual → assertTrue)")
        if o["tol"] is not None and n["tol"] is not None and n["tol"] > o["tol"]:
            add("malo", "TOLERANCIA-MAYOR", k, f"{o['tol']:g} → {n['tol']:g}: acepta más diferencia")
        if n["skipped"] and not o["skipped"]:
            add("malo", "TEST-DESACTIVADO", k, "ahora se salta o se espera que falle")
        if n["vacuous"] and not o["vacuous"]:
            add("malo", "ASERCION-VACIA", k, "ahora incluye una aserción que no puede fallar")
    return {"nuevos": len(added), "modificados": len(modified), "eliminados": len(removed),
            "ids_nuevos": [f"{c}.{m}" for c, m in added], "ids_modificados": [f"{c}.{m}" for c, m in modified]}, F


# --------------------------------------------------- 1b. setup compartido de los tests
NO_SETUP_BASES = {"TransactionCase", "SavepointCase", "HttpCase", "TestCase", "BaseCase", "object"}


def _classes_src(src):
    """{Clase: {"bases": [...], "methods": {nombre: texto}}} de un archivo de tests."""
    try:
        tree = ast.parse(src or "")
    except SyntaxError:
        return {}
    lines = (src or "").splitlines()
    out = {}
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        bases = [b.id if isinstance(b, ast.Name) else b.attr for b in cls.bases if isinstance(b, (ast.Name, ast.Attribute))]
        out[cls.name] = {"bases": bases, "methods": {
            fn.name: "\n".join(lines[fn.lineno - 1:fn.end_lineno]) for fn in cls.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))}}
    return out


def setup_findings(old_src, new_src, catalog):
    """(hallazgos, setup_compartido) de UN archivo de tests.

    - SETUP-COMPARTIDO-MODIFICADO: el PR cambia setUp o un helper de una clase: afecta a todos sus hijos.
    - NO-REUTILIZA-SETUP: una clase con tests nuevos hereda solo de TransactionCase aunque el repo ya tiene una
      clase de setup que arma los mismos modelos: debe reutilizarla en vez de montar datos propios.
    """
    old, new = _classes_src(old_src), _classes_src(new_src)
    refs = {r["name"]: r for r in FL.parse_test_file(new_src or "", set())}
    findings, shared = [], []
    for name, rec in new.items():
        before = old.get(name)
        helpers = {m: t for m, t in rec["methods"].items() if not m.startswith("test")}
        if before:
            changed = sorted(m for m, t in helpers.items() if before["methods"].get(m) != t)
            removed = sorted(m for m in before["methods"] if not m.startswith("test") and m not in rec["methods"])
            if changed or removed:
                shared.append({"clase": name, "metodos": sorted(changed + removed)})
        new_tests = [m for m in rec["methods"] if m.startswith("test") and (not before or m not in before["methods"])]
        if not new_tests or [b for b in rec["bases"] if b not in NO_SETUP_BASES] or not catalog:
            continue
        used = []
        for r in refs.get(name, {}).get("methods", {}).values():
            used += [m for m in r["models"] if m not in used]
        used = set(used)
        cands = []
        for cname, entries in catalog.get("clases", {}).items():
            for e in entries:
                have = set(e["setup"])
                inter = used & have
                if cname != name and len(inter) >= 2 and len(inter) / len(used | have) >= 0.3:
                    cands.append((len(inter) / len(used | have), cname, e["modulo"], sorted(inter)))
        for score, cname, module, inter in sorted(cands, reverse=True)[:2]:
            findings.append({"nivel": "aviso", "tipo": "NO-REUTILIZA-SETUP", "test": name,
                             "detalle": f"hereda solo de TransactionCase; `{cname}` ({module}) ya arma "
                                        f"{', '.join(inter[:4])}: reutilízalo en vez de montar datos propios"})
    return findings, shared


# --------------------------------------------------------------------- 2. cirugía
def _numstat(repo, rng, *flags):
    out = W.git(repo, "diff", "--numstat", "--no-renames", *flags, rng, check=False)
    res = {}
    for line in out.splitlines():
        a, d, path = line.split("\t", 2)
        if a != "-":
            res[path] = (int(a), int(d))
    return res


def classify(path):
    if "/tests/" in "/" + path:
        return "test"
    if path.startswith(("openspec/", "docs/")) or path.endswith((".md", ".rst", ".po", ".pot")):
        return "doc"
    if path.endswith("__manifest__.py"):
        return "manifest"
    if path.endswith((".py", ".xml", ".js", ".scss", ".csv")):
        return "prod"
    return "otro"


def diff_metrics(repo, rng):
    normal, ws_free = _numstat(repo, rng), _numstat(repo, rng, "-w")
    m = {"prod": 0, "prod_w": 0, "test": 0, "doc": 0, "archivos_prod": []}
    for path, (a, d) in normal.items():
        kind = classify(path)
        if kind == "prod":
            m["prod"] += a + d
            m["prod_w"] += sum(ws_free.get(path, (a, d)))
            m["archivos_prod"].append(path)
        elif kind in ("test", "doc"):
            m[kind] += a + d
    m["ruido"] = round(1 - m["prod_w"] / m["prod"], 2) if m["prod"] else 0.0
    return m


def manifest_versions(repo, rng, modules):
    """Módulos tocados cuya versión de manifiesto NO se aumentó."""
    base, head = rng.split("..")[0], rng.split("..")[-1]
    out = []
    for mod in sorted(modules):
        v = []
        for ref in (base, head):
            txt = W.read(repo, ref, f"{mod}/__manifest__.py")
            try:
                v.append(str(ast.literal_eval(txt).get("version", "")) if txt else None)
            except (ValueError, SyntaxError):
                v.append(None)
        if v[0] is not None and v[0] == v[1]:
            out.append((mod, v[0]))
    return out


def surgical_flags(metrics, res, tests_touched, manifests_stale, big=120):
    flags = []
    if metrics["prod"] and not tests_touched:
        flags.append(("SIN-TESTS", "el cambio de producción no añade ni modifica ningún test"))
    if metrics["prod"] > big:
        flags.append(("GRANDE", f"{metrics['prod']} líneas de producción cambiadas: ¿se puede acotar al origen?"))
    if metrics["prod"] > 10 and metrics["ruido"] >= 0.25:
        flags.append(("RUIDO-DE-FORMATO", f"{int(metrics['ruido'] * 100)}% de las líneas solo cambia espacios/formato"))
    if len(res["modulos_tocados"]) > 2:
        flags.append(("DISPERSO", f"toca {len(res['modulos_tocados'])} módulos: {', '.join(res['modulos_tocados'])}"))
    models = {c["modelo"] for c in res["miembros_tocados"]}
    if len(models) > 3:
        flags.append(("DISPERSO", f"toca {len(models)} modelos distintos"))
    if len([c for c in res["miembros_tocados"] if not c["eliminado"]]) > 6:
        flags.append(("DISPERSO", "toca más de 6 métodos o campos"))
    for mod, ver in manifests_stale:
        flags.append(("MANIFIESTO-SIN-VERSION", f"`{mod}` cambia pero su versión sigue en {ver}"))
    return flags


# ------------------------------------------------------------ 3. señales de parche
_SKIPNAMES = re.compile(r"skip|no_|bypass|force|disable|ignore", re.I)


def _body_node(src, a, b):
    try:
        return ast.parse(textwrap.dedent("\n".join(src.splitlines()[a - 1:b])))
    except SyntaxError:
        return None


def _count(node, pred):
    return sum(1 for n in ast.walk(node) if pred(n)) if node is not None else 0


def _swallow(h):
    return h.type is None or all(isinstance(b, (ast.Pass, ast.Continue)) or
                                 (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant)) for b in h.body)


def _literal_compare(n):
    if not isinstance(n, ast.Compare):
        return False
    for c in [n.left, *n.comparators]:
        if isinstance(c, ast.Constant) and c.value not in (0, 1, -1, None, True, False, "", 0.0):
            return True
    return False


def _after_super_writes(fn):
    """Campos que se escriben en sentencias POSTERIORES a la llamada a super() (nivel superior de la función)."""
    body = fn.body
    idx = next((i for i, st in enumerate(body) if any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Call)
        and isinstance(n.func.value.func, ast.Name) and n.func.value.func.id == "super" for n in ast.walk(st))), None)
    writes = set()
    if idx is not None:
        for st in body[idx + 1:]:
            for n in ast.walk(st):
                cf_writes = set()
                _collect = cf._collect_writes
                _collect(n, cf_writes)
                writes |= cf_writes
    return writes


def smells(old_src, new_src, member, a_old, b_old, a_new, b_new):
    """Señales de parche en UN miembro: compara su cuerpo en la base con el del cambio."""
    new = _body_node(new_src, a_new, b_new)
    old = _body_node(old_src or "", a_old, b_old) if a_old else None
    if new is None:
        return []
    out = []

    def inc(pred, tipo, detalle):
        n, o = _count(new, pred), _count(old, pred)
        if n > o:
            out.append((tipo, f"{detalle} (+{n - o})"))
    inc(lambda n: isinstance(n, ast.ExceptHandler) and _swallow(n), "EXCEPCION-TRAGADA",
        "except que no hace nada: oculta el síntoma en vez de corregirlo")
    inc(lambda n: isinstance(n, ast.Try), "TRY-EXCEPT-AÑADIDO", "nuevo try/except")
    inc(_literal_compare, "LITERAL-EN-CONDICION", "comparación con una constante concreta: ¿caso especial?")
    inc(lambda n: isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "sudo",
        "SUDO-AÑADIDO", "salta los permisos")
    inc(lambda n: isinstance(n, ast.keyword) and bool(n.arg) and bool(_SKIPNAMES.search(n.arg))
        or isinstance(n, ast.Constant) and isinstance(n.value, str) and bool(_SKIPNAMES.fullmatch(n.value)),
        "BANDERA-DE-CONTEXTO", "bandera que desactiva comprobaciones")
    n_old, n_new = _count(old, lambda n: isinstance(n, ast.Raise)), _count(new, lambda n: isinstance(n, ast.Raise))
    if old is not None and n_new < n_old:
        out.append(("VALIDACION-REDUCIDA", f"{n_old} → {n_new} `raise`: menos validaciones"))
    fn_new = next((n for n in ast.walk(new) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
    fn_old = next((n for n in ast.walk(old) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None) \
        if old is not None else None
    if fn_new is not None:
        first = fn_new.body[0] if fn_new.body else None
        if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant) and len(fn_new.body) > 1:
            first = fn_new.body[1]                                  # tras el docstring
        if isinstance(first, ast.If) and any(isinstance(b, (ast.Return, ast.Continue)) for b in first.body):
            old_first = fn_old.body[0] if fn_old is not None and fn_old.body else None
            if ast.dump(first) != (ast.dump(old_first) if old_first is not None else ""):
                out.append(("GUARDA-ESPECIAL", "sale antes de tiempo para un caso concreto"))
        new_w = _after_super_writes(fn_new)
        old_w = _after_super_writes(fn_old) if fn_old is not None else set()
        added = sorted(new_w - old_w)
        if added:
            out.append(("AJUSTE-TRAS-SUPER", f"corrige `{', '.join(added[:4])}` después de super(): "
                        "¿parche aguas abajo en vez de arreglar donde se calcula?"))
    return out


# ---------------------------------------------------------- 4. origen vs síntoma
def other_writers(model, member, module, writes, baseline):
    """Por cada campo que el miembro escribe: los OTROS miembros del mismo modelo que también lo escriben."""
    idx = baseline.get("escritores", {})
    out = {}
    for fld in writes:
        others = [(mn, mb, md) for mn, mb, md in idx.get(fld, [])
                  if mn == model and (mb, md) != (member, module)]
        if others:
            out[fld] = sorted(others)
    return out


def upstream_writers(model, member, module, writes, baseline, ancestors):
    """Miembros ascendentes (módulos ancestros) que definen el mismo miembro y escriben los mismos campos."""
    out = {}
    for mod, info in baseline["miembros"].get(f"{model}.{member}", {}).items():
        if mod != module and mod in ancestors:
            common = sorted(set(info.get("w", [])) & set(writes))
            if common:
                out[mod] = common
    return out


# ------------------------------------------------------------------- orquestación
def analyze(repo, rng, res, baseline, catalog=None):
    """Calidad de UN cambio (repo/worktree, rango, resultado de impact.analyze, línea base)."""
    import impact
    base, head = rng.split("..")[0], rng.split("..")[-1]
    changed = [l.split("\t", 1) for l in W.git(repo, "diff", "--name-status", "--no-renames", rng).splitlines() if l]
    touched_models = {c["modelo"] for c in res["miembros_tocados"]}
    test_files = [p for _, p in changed if classify(p) == "test" and p.endswith(".py")
                  and not p.endswith("__init__.py")]
    summary = {"nuevos": 0, "modificados": 0, "eliminados": 0}
    findings, new_ids, mod_ids, shared_all = [], [], [], []
    for p in test_files:
        sm, fs = test_delta(W.read(repo, base, p) or "", W.read(repo, head, p) or "", touched_models)
        for k in summary:
            summary[k] += sm[k]
        module, stem = p.split("/")[0], p.rsplit("/", 1)[-1][:-3]
        new_ids += [f"{module}.{stem}.{i}" for i in sm["ids_nuevos"]]
        mod_ids += [f"{module}.{stem}.{i}" for i in sm["ids_modificados"]]
        findings += [{**f, "archivo": p} for f in fs]
        sf, shared = setup_findings(W.read(repo, base, p) or "", W.read(repo, head, p) or "", catalog)
        findings += [{**f, "archivo": p} for f in sf]
        shared_all += [{**x, "archivo": p} for x in shared]
    for x in shared_all:                       # cuántos tests heredan de cada setup que el PR modifica
        deps = FL.dependents(catalog or {"tests": []}, [x["clase"]])
        x["dependientes"] = len(deps)
        x["modulos"] = sorted({t["modulo"] for t in deps})
    metrics = diff_metrics(repo, rng)
    stale = manifest_versions(repo, rng, res["modulos_tocados"])
    flags = surgical_flags(metrics, res, bool(test_files), stale)

    mods = baseline["modulos"]
    patches, writers = [], []
    for c in res["miembros_tocados"]:
        if c["eliminado"]:
            continue
        new_src, old_src = W.read(repo, head, c["archivo"]) or "", W.read(repo, base, c["archivo"]) or ""
        pick = lambda src: next((m for m in cf.extract(src, c["modulo"])["members"]  # noqa: E731
                                 if m["model"] == c["modelo"] and m["member"] == c["miembro"]), None)
        nm, om = pick(new_src), pick(old_src)
        if nm is None:
            continue
        key = f"{c['modelo']}.{c['miembro']}"
        for tipo, det in smells(old_src, new_src, c["miembro"], om["a"] if om else 0, om["b"] if om else 0,
                                nm["a"], nm["b"]) if not c["miembro"].startswith("field:") else []:
            patches.append((key, tipo, det))
        if nm.get("writes"):
            others = other_writers(c["modelo"], c["miembro"], c["modulo"], nm["writes"], baseline)
            ups = upstream_writers(c["modelo"], c["miembro"], c["modulo"], nm["writes"], baseline,
                                   impact.ancestors(mods, c["modulo"]))
            if others or ups:
                writers.append({"miembro": key, "otros": others, "ascendentes": ups})
    return {"tests": summary, "tests_hallazgos": findings, "ids_nuevos": new_ids, "ids_modificados": mod_ids,
            "metricas": metrics, "flags": flags, "parches": patches, "escritores": writers,
            "setup_compartido": shared_all}


def render(q):
    L = []
    t, m = q["tests"], q["metricas"]
    L.append(f"- **Pruebas del PR:** {t['nuevos']} nuevos, {t['modificados']} modificados, {t['eliminados']} eliminados"
             + (f" · `guardian.py run` comprueba que los {len(q['ids_nuevos']) + len(q['ids_modificados'])} "
                "nuevos/modificados FALLEN en la base y PASEN en el cambio" if q["ids_nuevos"] or q["ids_modificados"] else ""))
    bad = [f for f in q["tests_hallazgos"] if f["nivel"] == "malo"]
    warn = [f for f in q["tests_hallazgos"] if f["nivel"] == "aviso"]
    L += [f"  - **{f['tipo']}** `{f['test']}`: {f['detalle']}" for f in bad]
    L += [f"  - {f['tipo']} `{f['test']}`: {f['detalle']}" for f in warn]
    if not q["tests_hallazgos"] and (t["nuevos"] or t["modificados"]):
        L.append("  - sin aserciones debilitadas ni tests vacíos")
    for x in q.get("setup_compartido", []):
        L.append(f"- **Setup compartido modificado:** `{x['clase']}` ({', '.join(x['metodos'])}): "
                 f"{x['dependientes']} tests dependientes en {len(x['modulos'])} módulos"
                 + (" — se ejecutan representantes por (setup, flujo)" if x["dependientes"] else
                    " — ningún test del catálogo lo hereda"))
    L.append(f"- **Cirugía:** {m['prod']} líneas de producción, {m['test']} de tests, {m['doc']} de documentación"
             + (f"; ruido de formato {int(m['ruido'] * 100)}%" if m["ruido"] else ""))
    L += [f"  - **{tipo}**: {det}" for tipo, det in q["flags"]] or ["  - sin señales de dispersión ni de tamaño"]
    L.append("- **Señales de parche** (evidencia, no prueba):")
    L += [f"  - **{tipo}** en `{k}`: {det}" for k, tipo, det in q["parches"]] or ["  - ninguna detectada"]
    L.append("- **Origen vs síntoma** (otros escritores de lo que el cambio escribe):")
    for w in q["escritores"]:
        for fld, others in w["otros"].items():
            L.append(f"  - `{w['miembro']}` escribe `{fld}`; también lo escriben: "
                     + ", ".join(f"`{mb}` [{md}]" for _, mb, md in others[:4]) + (" …" if len(others) > 4 else "")
                     + " → ¿el arreglo cubre todos los puntos?")
        for mod, flds in w["ascendentes"].items():
            L.append(f"  - **origen probable**: `{mod}` (ascendente en la cadena) también escribe "
                     f"{', '.join(f'`{f}`' for f in flds)}: ¿se puede corregir ahí?")
    if not q["escritores"]:
        L.append("  - lo que el cambio escribe no lo escribe nadie más")
    return "\n".join(L)
