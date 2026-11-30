"""Línea base del espacio de trabajo: invariantes generadas desde el código de las ramas base.

Lee SIEMPRE desde los refs base publicados (origin/<base>, `git cat-file`), nunca del árbol de
trabajo: la línea base es el estado ANTERIOR a las ediciones. Cubre todos los repos de la raíz:
  - repos protegidos (con maintenance-*): código, restricciones, derivaciones, cadenas, specs
  - repos externos (enterprise, third-party-addons...): solo manifests, para la herencia
Resultado en `<raíz>/.guardian/` (fuera de cualquier repo).
"""
import ast
import json
import re
import subprocess
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict

import codefacts as cf
import flows as FL
import ws as W

TOKEN = re.compile(r"`([A-Za-z_][\w.]*(?:::[\w]+)?)`")
TEST = re.compile(r"\b(test_[A-Za-z0-9_]+)\b")


# ------------------------------------------------------------------- utilidades
def parse_yaml(text):
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text)
    except ImportError:
        return json.loads(subprocess.check_output(
            ["ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.load(STDIN.read))"],
            input=text, text=True))


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:48]


def fetch(repo, branch):
    try:
        subprocess.run(["git", "-C", str(repo), "fetch", "--quiet", "origin", branch],
                       check=True, timeout=30, stderr=subprocess.DEVNULL)
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def resolve_ref(repo, branch):
    for cand in (f"origin/{branch}", branch):
        try:
            return cand, W.git(repo, "rev-parse", cand).strip()
        except W.GitError:
            continue
    return None, None


# ------------------------------------------------------------- índice por repo
def index_repo(repo, ref, protected):
    """Lee un repo en `ref`. Devuelve dict con módulos, miembros, hechos y specs."""
    files = W.git(repo, "ls-tree", "-r", "--name-only", ref).splitlines()
    manif = [f for f in files if f.count("/") == 1 and f.endswith("/__manifest__.py")]
    texts = W.read_many(repo, ref, manif)
    mods = {}
    for f, txt in texts.items():
        try:
            data = ast.literal_eval(txt or "")
            mods[f.split("/")[0]] = {"depends": data.get("depends", []), "version": data.get("version", ""),
                                     "repo": repo.name}
        except (ValueError, SyntaxError):
            continue
    out = {"mods": mods, "members": defaultdict(dict), "code_invs": [], "defaults": {},
           "intent": {}, "computed": [], "specs": [], "curated": [], "tests": []}
    if not protected:
        return out
    pys = [f for f in files if f.endswith(".py") and f.split("/")[0] in mods and f.count("/") >= 2
           and f.split("/")[1] not in ("tests", "migrations") and not f.rsplit("/", 1)[1].startswith("__")]
    for f, src in W.read_many(repo, ref, pys).items():
        mod = f.split("/")[0]
        facts = cf.extract(src or "", mod)
        for m in facts["members"]:
            out["members"][(m["model"], m["member"])][mod] = {"h": m["h"], "super": m["super"],
                                                              "w": m.get("writes", [])}
            if m.get("doc") or m.get("string") or m.get("help"):
                out["intent"].setdefault(f"{m['model']}.{m['member']}", {})[mod] = {
                    k: m[k] for k in ("doc", "string", "help") if m.get(k)}
            if m.get("default") is not None:
                out["defaults"][f"{m['model']}.{m['member']}"] = {"modulo": mod, "default": m["default"]}
        for fd in facts["fields"]:
            out["computed"].append({**fd, "modulo": mod})
        for iv in facts["invs"]:
            out["code_invs"].append({**iv, "modulo": mod, "archivo": f"{repo.name}/{f}"})
    tfiles = [f for f in files if f.endswith(".py") and f.split("/")[0] in mods and f.count("/") >= 2
              and f.split("/")[1] == "tests" and not f.rsplit("/", 1)[1].startswith("__")]
    for f, src in W.read_many(repo, ref, tfiles).items():
        out["tests"].append((repo.name, f.split("/")[0], f, src or ""))
    specs = [f for f in files if re.fullmatch(r"openspec/specs/[^/]+/spec\.md", f)]
    for f, txt in W.read_many(repo, ref, specs).items():
        m = f.split("/")[2]
        if m in mods:
            out["specs"].append((m, f"{repo.name}/{f}", txt or ""))
    cur = [f for f in files if re.fullmatch(r"invariants/[^/]+\.yml", f)]
    for f, txt in W.read_many(repo, ref, cur).items():
        out["curated"].append((f"{repo.name}/{f}", txt or ""))
    return out


# ------------------------------------------------------------------- invariantes
def parse_spec(module, text, by_member_name, source=None):
    out = []
    for part in re.split(r"(?m)^### Requirement:\s*", text)[1:]:
        title, _, body = part.partition("\n")
        body = re.split(r"(?m)^## ", body)[0]
        rule = " ".join(body.partition("#### Scenario:")[0].split())
        scenarios = [s.strip() for s in re.findall(r"(?m)^#### Scenario:\s*(.+)$", body)]
        guards = set()
        for tok in TOKEN.findall(body):
            name = tok.split("::")[-1].split(".")[-1]
            for key in (name, "field:" + name):
                for model, mods_with in by_member_name.get(key, ()):
                    if module in mods_with:
                        guards.add(f"{model}.{key}")
        out.append({
            "id": f"SPEC:{module}:{slug(title)}", "origen": "spec",
            "confianza": "baja: el spec puede estar desactualizado; manda el código", "tipo": "spec",
            "regla": title.strip(), "detalle": rule[:600], "texto": rule, "escenarios": scenarios,
            "pruebas_citadas": sorted(set(TEST.findall(body))), "modulos": [module],
            "guards": sorted(guards), "check": None, "fuente": source or f"openspec/specs/{module}/spec.md",
        })
    return out


def build_graph(computed):
    """Grafo de derivación (dependencia -> campo). Aproximado en dependencias con punto."""
    by_name = defaultdict(set)
    for fd in computed:
        by_name[fd["name"]].add(f"{fd['model']}.field:{fd['name']}")
    graph, computa = defaultdict(set), defaultdict(set)
    for fd in computed:
        dst = f"{fd['model']}.field:{fd['name']}"
        computa[f"{fd['model']}.{fd['compute']}"].add(dst)
        for dep in fd["deps"]:
            if "." not in dep:
                graph[f"{fd['model']}.field:{dep}"].add(dst)
            else:
                last = dep.split(".")[-1]
                for src in by_name.get(last, ()) or {f"?.field:{last}"}:
                    graph[src].add(dst)
    return ({k: sorted(v) for k, v in graph.items()}, {k: sorted(v) for k, v in computa.items()})


def code_to_invariants(code_invs, members, manifests=None):
    keys = {f"{a}.{b}" for a, b in members}
    out = []
    for iv in code_invs:
        model, mod, kind, name = iv["model"], iv["modulo"], iv["kind"], iv["name"]
        guards = [f"{model}.{name}"] if kind == "constrains" else \
            [f"{model}.field:{name}", f"{model}.{iv.get('compute')}"] if kind == "derivacion" else []
        guards += [f"{model}.field:{fl}" for fl in iv["fields"]]
        out.append({
            "id": f"CODE:{mod}:{model}:{kind}:{name}", "origen": "codigo",
            "tipo": "derivacion" if kind == "derivacion" else "restriccion",
            "regla": {"constrains": f"Restricción {name}", "sql": f"Restricción de BD {name}",
                      "derivacion": f"Derivación de {name}"}[kind],
            "detalle": iv["texto"][:600], "texto": iv["texto"], "modulos": [mod],
            "guards": sorted({g for g in guards if g in keys}), "check": None, "fuente": iv["archivo"],
        })
    for c in cf.chain_invariants(members, manifests):
        out.append({
            "id": f"CODE:{c['model']}.{c['member']}:cadena", "origen": "codigo", "tipo": "cadena",
            "regla": f"Cadena de herencia de {c['member']}", "detalle": c["texto"][:600], "texto": c["texto"],
            "modulos": c["modulos"], "guards": [f"{c['model']}.{c['member']}"],
            "sin_super": c["sin_super"], "check": None, "fuente": "código de la rama base",
        })
    return out


# ------------------------------------------------------------------------- sync
def _plan(ws):
    """[(repo_path, protected, branch)] de los clones con módulos."""
    plan = []
    for repo in ws.clones():
        plan.append((repo, ws.is_protected(repo), ws.base_branch(repo)))
    return plan


def _fresh(repo, ttl):
    """¿El último fetch del repo es más reciente que `ttl` segundos? (ttl 0 = siempre traer)."""
    if ttl <= 0:
        return False
    try:
        return time.time() - (repo / ".git" / "FETCH_HEAD").stat().st_mtime < ttl
    except OSError:
        return False


def fetch_all(ws, plan, do_fetch=True):
    """Trae las ramas base de todos los repos EN PARALELO (la red domina; antes era uno tras otro).
    `fetch_ttl` en .guardian/conf.json (segundos) evita repetir el fetch en comandos seguidos."""
    if not do_fetch:
        return []
    ttl = ws.conf().get("fetch_ttl", 0)
    todo = [(r, b) for r, _, b in plan if not _fresh(r, ttl)]
    if not todo:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
        ok = list(pool.map(lambda rb: fetch(*rb), todo))
    return [r.name for (r, _), good in zip(todo, ok) if not good]


def sync(ws, force=False, quiet=False, do_fetch=True):
    refs = {}
    plan = _plan(ws)
    offline = fetch_all(ws, plan, do_fetch)
    for repo, protected, branch in plan:
        ref, sha = resolve_ref(repo, branch)
        if ref:
            refs[repo.name] = {"ref": ref, "sha": sha, "protegido": protected, "rama": branch}
    meta_path = ws.store / "meta.json"
    if not force and meta_path.exists():
        old = json.loads(meta_path.read_text())
        if {k: v["sha"] for k, v in old.get("repos", {}).items()} == {k: v["sha"] for k, v in refs.items()}:
            return old | {"regenerada": False, "sin_red": offline}

    mods, members = {}, defaultdict(dict)
    code_invs, defaults, intent, computed, specs, curated_raw = [], {}, {}, [], [], []
    test_srcs = []
    for repo, protected, branch in plan:
        if repo.name not in refs:
            continue
        idx = index_repo(repo, refs[repo.name]["ref"], protected)
        if not idx["mods"]:           # carpeta con .git pero sin módulos Odoo: no es parte del espacio de trabajo
            refs.pop(repo.name, None)
            continue
        mods.update(idx["mods"])
        for k, v in idx["members"].items():
            members[k].update(v)
        code_invs += idx["code_invs"]
        defaults.update(idx["defaults"])
        for k, v in idx["intent"].items():
            intent.setdefault(k, {}).update(v)
        computed += idx["computed"]
        specs += idx["specs"]
        curated_raw += idx["curated"]
        test_srcs += idx["tests"]

    by_name = defaultdict(list)
    for (model, member), mw in members.items():
        by_name[member].append((model, mw))
    invs = code_to_invariants(code_invs, members, mods)
    n_code = len(invs)
    for module, source, text in specs:
        invs += parse_spec(module, text, by_name, source)
    curated = 0
    for source, text in curated_raw:
        for inv in (parse_yaml(text) or {}).get("invariantes", []):
            inv["origen"], inv["fuente"] = "curada", inv.get("fuente") or source
            invs.append(inv)
            curated += 1

    grafo, computa = build_graph(computed)
    catalog = FL.build_catalog(test_srcs, {k[0] for k in members}, {k[1] for k in members})
    writers = defaultdict(list)       # campo -> [[modelo, miembro, módulo]]: quién lo ESCRIBE
    for (model, member), by_mod in members.items():
        for mod_, info in by_mod.items():
            for fld in info.get("w", []):
                writers[fld].append([model, member, mod_])
    ws.store.mkdir(exist_ok=True)
    (ws.store / "flows.json").write_text(json.dumps(catalog, ensure_ascii=False))
    (ws.store / "invariants.json").write_text(json.dumps(invs, ensure_ascii=False, indent=1))
    (ws.store / "baseline.json").write_text(json.dumps({
        "modulos": mods, "repos": refs, "campos": defaults, "intencion": intent,
        "grafo": grafo, "computa": computa, "escritores": {k: sorted(v) for k, v in writers.items()},
        "miembros": {f"{k[0]}.{k[1]}": v for k, v in sorted(members.items())},
    }, ensure_ascii=False))
    meta = {"repos": refs, "generado": time.strftime("%Y-%m-%d %H:%M:%S"), "modulos": len(mods),
            "miembros": len(members), "invariantes": len(invs), "curadas": curated, "de_codigo": n_code,
            "tests_catalogados": len(catalog["tests"])}
    meta_path.write_text(json.dumps(meta, indent=1))
    if not quiet:
        desc = ", ".join(f"{n}@{v['sha'][:7]}" for n, v in refs.items())
        print(f"[guardian] línea base de {len(refs)} repos ({desc}): {len(invs)} invariantes "
              f"({n_code} del código, {len(invs) - n_code - curated} de specs, {curated} curadas), "
              f"{len(mods)} módulos, {len(members)} miembros"
              + (f"  (SIN RED: {', '.join(offline)})" if offline else ""))
    return meta | {"regenerada": True, "sin_red": offline}


def load_flows(ws):
    f = ws.store / "flows.json"
    return json.loads(f.read_text()) if f.exists() else {"tests": []}


def load(ws):
    s = ws.store
    return (json.loads((s / "invariants.json").read_text()),
            json.loads((s / "baseline.json").read_text()),
            json.loads((s / "meta.json").read_text()))
