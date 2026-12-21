#!/usr/bin/env python3
"""Guardián de ramas de mantenimiento: una sola herramienta sobre la raíz (src/).

    guardian.py                      # expediente de los repos/worktrees con cambios sobre su base
    guardian.py report [A..B]        # igual, o un rango explícito del repo donde estás
    guardian.py sync [--force]       # regenera la línea base (los hooks lo hacen solos)
    guardian.py consistency [--candidate x.yml]   # coherencia entre invariantes
    guardian.py hooks                # instala los hooks post-merge/post-checkout en cada repo
    guardian.py run [--scenario F]   # EJECUTA los flujos de regresión en tu contenedor (base vs cambio)
    guardian.py clean                # borra las bases zz_guardian_* creadas por el runner

Opciones: --root RAIZ (por defecto la carpeta que contiene los repos) · --container NOMBRE ·
          --no-container · --worktrees (desde la raíz, incluir worktrees)

Se ejecuta en TU entorno. Todo lo generado vive en <raíz>/.guardian/ (fuera de cualquier repo).
Las invariantes salen del CÓDIGO de la rama base; el spec solo apoya. Un ticket es una PROPUESTA,
no una verdad; un cambio a `invariants/**` lo decide el dueño de la vertical (producto).
"""
import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import codefacts as cf  # noqa: E402
import flows as FL  # noqa: E402
import quality as Q  # noqa: E402
import consistency as cons  # noqa: E402
import impact  # noqa: E402
import importables as IMP  # noqa: E402
import necesidad as NEC  # noqa: E402
import sync as S  # noqa: E402
import ws as W  # noqa: E402

CORE_PATHS = ["/usr/lib/python3/dist-packages/odoo/addons"]


# ----------------------------------------------------------------------- ticket
def find_ticket(texts):
    """Tickets de 5-6 dígitos (ti-16743, ta_80539, #16743). Los PR de GitHub (4) no se confunden."""
    for src, t in texts:
        m = re.search(r"(?i)\bt[ia][-_ ]?(\d{5,6})\b|ti[-_](\d{5,6})|#(\d{5,6})", t)
        if m:
            return next(g for g in m.groups() if g), src
    return None, None


# ------------------------------------------------------------------- contenedor
def odoo_containers():
    try:
        out = subprocess.check_output(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}"], text=True,
                                      stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return None
    return [n for n, img in (l.split("\t") for l in out.splitlines())
            if "odoo" in img and "_db" not in n and "nginx" not in n]


def pick_container(explicit):
    if explicit:
        return explicit
    found = odoo_containers()
    if found and len(found) == 1:
        return found[0]
    if not sys.stdin.isatty():
        return "-"  # sin terminal interactivo: no se pregunta; se avisa en el informe
    if found:
        print("Contenedores Odoo detectados: " + ", ".join(found))
    elif found is None:
        print("! docker no está disponible en este equipo.", file=sys.stderr)
    return input("Nombre del contenedor Odoo (vacío para omitir): ").strip() or "-"


def core_defines(ws, container, model, member):
    """¿Odoo core/enterprise ya define el método para el modelo? True/False/None(no verificable)."""
    if not container or container == "-":
        return None
    roots = CORE_PATHS + ws.extra_addons()
    try:
        out = subprocess.run(["docker", "exec", container, "grep", "-rlE", f"def {member}\\(",
                              "--include=*.py", *roots], capture_output=True, text=True, timeout=60).stdout.split()
        for f in out:
            txt = subprocess.run(["docker", "exec", container, "cat", f], capture_output=True, text=True,
                                 timeout=20).stdout
            if re.search(rf"_(name|inherit)\s*=\s*\[?['\"]{re.escape(model)}['\"]", txt):
                return True
    except (OSError, subprocess.SubprocessError):
        return None
    return False


def test_command(ws, baseline, container, modules):
    prefix = ws.container_src()
    paths = [f"{prefix}/{n}" for n in sorted({m.get('repo') for m in baseline["modulos"].values()} - {None})]
    mods = ",".join(sorted(modules))
    return (f"docker exec -u odoo {container} odoo -d zz_guardian --addons-path="
            f"{','.join(paths + ws.extra_addons() + CORE_PATHS)} -i {mods} --without-demo=all --test-enable "
            f"--stop-after-init --workers=0 --http-port=0")


# --------------------------------------------------------------------- contraste
def contrast(ws, res, baseline, repo, rng, container):
    """Contrasta cada miembro tocado con lo que el CÓDIGO hacía en la base (cadena y super())."""
    head = rng.split("..")[-1]
    manifests = dict(baseline["modulos"])
    for mod in {c["modulo"] for c in res["miembros_tocados"]}:
        txt = W.read(repo, head, f"{mod}/__manifest__.py")
        try:
            manifests[mod] = {"depends": ast.literal_eval(txt).get("depends", [])}
        except (ValueError, SyntaxError, TypeError):
            pass
    rows = []
    for c in res["miembros_tocados"]:
        key = f"{c['modelo']}.{c['miembro']}"
        chain = baseline["miembros"].get(key, {})
        base = chain.get(c["modulo"])
        if c["eliminado"]:
            down = f"; los módulos {', '.join(c['aguas_abajo'])} lo sobrescriben y su super() fallará" \
                if c["aguas_abajo"] else ""
            rows.append((key, "ELIMINADO", f"el método ya no existe en {c['modulo']}{down}"))
            continue
        now = next((m for m in cf.extract(W.read(repo, head, c["archivo"]) or "", c["modulo"])["members"]
                    if m["model"] == c["modelo"] and m["member"] == c["miembro"]), None)
        if now is None:
            continue
        if base and base.get("super") and not now["super"]:
            rows.append((key, "ALERTA", "antes llamaba a super() y ahora NO: rompe la cadena de herencia"))
        elif now["super"]:
            rows.append((key, "OK-cadena", "llama a super()" + (" (nuevo)" if base is None else "")))
        else:
            upstream = sorted(m for m in chain if m != c["modulo"] and m in impact.ancestors(manifests, c["modulo"]))
            origen = f"sobrescribe a {', '.join(upstream)}" if upstream else None
            if not origen and not c["miembro"].startswith("field:"):
                core = core_defines(ws, container, c["modelo"], c["miembro"])
                if core is None:
                    rows.append((key, "SIN-SUPER?", "no llama a super(); no pude verificar si sobrescribe un "
                                 "método de core (pasa --container para comprobarlo)"))
                    continue
                origen = "sobrescribe un método de Odoo core/enterprise" if core else None
            if origen:
                rows.append((key, "SIN-SUPER", f"{'preexistente' if base else 'NUEVO'}: {origen} y no llama a "
                             f"super(); el resultado final de la cadena puede perderse"))
            else:
                rows.append((key, "PROPIO", "método propio, no sobrescribe nada: super() no aplica"))
    return rows


def declared_purpose(res, baseline):
    out = []
    for c in res["miembros_tocados"]:
        info = baseline.get("intencion", {}).get(f"{c['modelo']}.{c['miembro']}", {}).get(c["modulo"], {})
        out.append((f"{c['modelo']}.{c['miembro']}",
                    " · ".join(f"{k}: {' '.join(v.split())[:160]}" for k, v in info.items())))
    return out


def impact_cone(res, baseline, max_nodes=25):
    graph, computa = baseline.get("grafo", {}), baseline.get("computa", {})
    seeds = set()
    for c in res["miembros_tocados"]:
        key = f"{c['modelo']}.{c['miembro']}"
        if c["miembro"].startswith("field:"):
            seeds.add(key)
        seeds |= set(computa.get(key, ()))
    depth, order, frontier = {s: 0 for s in seeds}, [], list(seeds)
    while frontier:
        nxt = []
        for n in frontier:
            for d in graph.get(n, ()):
                if d not in depth:
                    depth[d] = depth[n] + 1
                    order.append(d)
                    nxt.append(d)
        frontier = nxt
    return sorted(seeds), [(n, depth[n]) for n in order][:max_nodes], len(order), \
        [n for n in order if not graph.get(n)]


def impact_cone_up(res, baseline, max_nodes=25):
    """Hacia ATRÁS (estático, solo campos calculados de los repos): lo que alimenta a lo tocado."""
    graph, computa = baseline.get("grafo", {}), baseline.get("computa", {})
    feeds = {}
    for src, dsts in graph.items():
        for d in dsts:
            feeds.setdefault(d, set()).add(src)
    seeds = set()
    for c in res["miembros_tocados"]:
        key = f"{c['modelo']}.{c['miembro']}"
        if c["miembro"].startswith("field:"):
            seeds.add(key)
        seeds |= set(computa.get(key, ()))
    depth, order, frontier = {x: 0 for x in seeds}, [], list(seeds)
    while frontier:
        nxt = []
        for n in frontier:
            for src in sorted(feeds.get(n, ())):
                if src not in depth:
                    depth[src] = depth[n] + 1
                    order.append(src)
                    nxt.append(src)
        frontier = nxt
    return sorted(seeds), [(n, depth[n]) for n in order][:max_nodes], len(order)


# ---------------------------------------------------------------------- objetivos
def targets(ws, focus, rng_arg, with_worktrees=False):
    """Sin foco (estás en la raíz): las ramas actuales de los repos protegidos. Los worktrees solo si
    estás dentro de uno o pasas --worktrees (suelen ser muchos y antiguos)."""
    out = []
    pool = [focus] if focus else ws.clones() + (ws.worktrees() if with_worktrees else [])
    for repo in pool:
        clone = ws.clone_of(repo)
        if not focus and not ws.is_protected(clone) and repo == clone:
            continue
        ref, _ = S.resolve_ref(clone, ws.base_branch(clone))
        if not ref:
            continue
        head = W.git(repo, "rev-parse", "HEAD").strip()
        if rng_arg:
            rng = rng_arg
        else:
            mb = W.git(repo, "merge-base", ref, "HEAD").strip()
            if mb == head:
                continue
            rng = f"{mb}..HEAD"
        out.append((repo, rng))
    return out


def build_report(ws, repo, rng, invs, baseline, meta, container):
    branch = W.git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    res = impact.analyze(ws, repo, rng, baseline)
    touched = {f"{c['modelo']}.{c['miembro']}" for c in res["miembros_tocados"]}
    triggered = [i for i in invs if touched & set(i.get("guards", []))]
    guarded = {g for i in invs for g in i.get("guards", [])}
    edits_inv = [p for p in res["archivos_fuera_de_modulos"] if "/invariants/" in "/" + p]
    texts = [("rama", branch)] + [("commit", l) for l in W.git(repo, "log", "--format=%s", rng).splitlines()]
    tid, src = find_ticket(texts)
    tpl = ws.conf().get("ticket_url_template")

    L = [f"# Expediente: `{repo.name}` · rama `{branch}`", f"Rango: `{rng}`", "", "## 1. Ticket (PROPUESTA, no verdad)"]
    if tid:
        L.append(f"- Ticket **{tid}** (detectado en {src}): "
                 + (tpl.format(id=tid) if tpl else "_configura `ticket_url_template` en .guardian/conf.json_"))
    else:
        L.append("- No se detectó ticket en la rama ni en los commits.")
    L += ["- El ticket describe lo que alguien **pidió o sugirió**: puede ser un síntoma, proponer código que no "
          "corresponde o equivocarse de causa.",
          "- La revisión debe llegar a la **causa raíz** por su cuenta y contrastarla con el ticket, no al revés.",
          "", "## 2. Radio de impacto (todo el espacio de trabajo)", impact.render(res), ""]

    repos = ", ".join(f"{n}@{v['sha'][:7]}" for n, v in meta["repos"].items())
    L += ["## 3. Invariantes que se activan", f"_Fuente: {repos}; generadas {meta['generado']} "
          f"({meta['invariantes']} invariantes: {meta.get('de_codigo', 0)} del código, "
          f"{meta['invariantes'] - meta.get('de_codigo', 0) - meta['curadas']} de specs de apoyo, "
          f"{meta['curadas']} curadas)_"]
    if edits_inv:
        L.append("> Este cambio modifica `invariants/**` (" + ", ".join(edits_inv) + "). Se juzga con las "
                 "invariantes de la rama base, NO con las del propio cambio; requiere aprobación del dueño de la "
                 "vertical (producto).")
    L += [f"- **{i['id']}** ({i['origen']}): {i['regla']}" for i in triggered] or ["_Ninguna._"]

    L += ["", "## 3b. Contraste contra lo que el código hacía en la base"]
    L += [f"- **{st}** `{k}`: {m}" for k, st, m in contrast(ws, res, baseline, repo, rng, container)] \
        or ["_Sin miembros tocados._"]

    L += ["", "## 3c. Propósito declarado (lo que el código dice que pretende)"]
    L += [f"- `{k}`: {t or '_sin docstring, string ni help: la finalidad hay que inferirla del código_'}"
          for k, t in declared_purpose(res, baseline)] or ["_Sin miembros tocados._"]

    seeds, cone, total, sinks = impact_cone(res, baseline)
    L += ["", "## 3d. Cono de efectos derivados (cadena que termina en valores finales)"]
    if cone:
        L += [f"- Origen: {', '.join('`%s`' % x for x in seeds)}",
              f"- {total} campos derivados aguas abajo (aproximado); finales: "
              + (", ".join(f"`{x}`" for x in sinks[:10]) or "—")]
        L += [f"  - nivel {d}: `{n}`" for n, d in cone]
        L.append("> Verificar los valores FINALES de esta lista, no solo el campo tocado: cada salto puede "
                 "estar dentro del redondeo y aun así acumular desvío.")
    else:
        L.append("_Lo tocado no alimenta campos derivados conocidos._")

    up_seeds, up, up_total = impact_cone_up(res, baseline)
    L += ["", "## 3d-bis. Hacia atrás: lo que alimenta a lo tocado"]
    if up:
        L += [f"- {up_total} campos de los que dependen los tocados (aproximado, solo campos de los repos)"]
        L += [f"  - nivel {d}: `{n}`" for n, d in up]
        L.append("> Un fallo ORIGINADO ahí (otro flujo: orden de venta/compra, pagos...) llega a lo tocado: "
                 "verifica también ese sentido.")
    else:
        L.append("_Lo tocado no depende de campos calculados conocidos de los repos._")

    catalog = S.load_flows(ws)
    L += ["", "## 3f. Flujos (tests existentes) que cruzan lo tocado, en cualquier módulo o repo"]
    if catalog["tests"] and res["miembros_tocados"]:
        f_touched, f_related = flow_inputs(res, baseline)
        sel = FL.select(catalog, f_touched, f_related, 60)
        L.append(FL.render(catalog, sel, f_touched))
        mods = sorted({i.split(".")[0] for i in sel["elegidos"]})
        other = [m for m in mods if m not in res["modulos_tocados"]]
        L.append(f"- selección: {len(sel['elegidos'])} tests en {len(mods)} módulos"
                 + (f" ({len(other)} fuera de los módulos tocados)" if other else "")
                 + " — `guardian.py run --container NOMBRE` los ejecuta en la base y en el cambio.")
    else:
        L.append("_Sin catálogo de tests o sin miembros tocados._")

    L += ["", "## 3g. Calidad del cambio: pruebas, cirugía y causa raíz", Q.render(Q.analyze(repo, rng, res, baseline, S.load_flows(ws))),
          "- **¿Hace falta lo agregado?** (funciones, campos y sobrescrituras que podrían sobrar):",
          NEC.render(NEC.analyze(ws, repo, rng, res, baseline))]
    L += ["", "## 3h. Campos y el asistente de importación (decisión por ticket)",
          IMP.render(IMP.analyze(ws, repo, rng, res))]

    findings = cons.analyze(invs, baseline["miembros"], {i["id"] for i in triggered}, baseline.get("campos"))
    bad = [f for f in findings if f["nivel"] in ("ERROR", "REVISAR")]
    L += ["", "## 3e. Coherencia de las invariantes activadas"]
    L += [f"- [{f['nivel']}/{f['tipo']}] {' ↔ '.join(f['ids'][:3])}: {f['detalle'][:200]}" for f in bad[:10]] \
        or ["_Sin choques detectados._"]

    unguarded = sorted(touched - guarded)
    L += ["", "## 4. Riesgo sin cobertura (miembros tocados que ninguna invariante vigila)"]
    L += [f"- `{m}`" for m in unguarded] or ["_Ninguno._"]
    if unguarded:
        L.append("> Aviso al dueño de la vertical: considerar si falta una invariante. No bloquea por sí solo.")

    mods = {m for m in set(res["modulos_tocados"]) | set(res["descendientes"])
            if baseline["modulos"].get(m, {}).get("repo") in {n for n, v in meta["repos"].items() if v["protegido"]}}
    L += ["", "## 5. Pruebas en tu contenedor", f"Contenedor: `{container}`"]
    if container == "-":
        L.append("_Sin contenedor: pasa `--container NOMBRE` para verificar contra core y ver el comando._")
    else:
        L += ["```bash", test_command(ws, baseline, container, mods or res["modulos_tocados"]), "```"]
    sdirs = _scenario_dirs(ws, None)
    if sdirs:
        import runner as R
        scope = set(res["modulos_tocados"]) | set(res["descendientes"])
        hit = [m["NAME"] for m in R.discover(sdirs)
               if R.applies(m, touched, scope, {c["modelo"] for c in res["miembros_tocados"]})]
        L.append("Flujos de regresión aplicables: " + (", ".join(f"`{n}`" for n in hit) or "ninguno")
                 + (" — ejecútalos con `guardian.py run --container NOMBRE`." if hit else "."))
    else:
        L.append("_Sin escenarios configurados (`scenarios_dir`): `guardian.py run --scenario F.py` ejecuta uno "
                 "en tu contenedor._")
    return "\n".join(L)


# ------------------------------------------------------------------------ runner
def _scenario_dirs(ws, explicit):
    if explicit:
        return [Path(x) for x in explicit]
    conf = ws.conf().get("scenarios_dir") or []
    return [ws.root / x for x in ([conf] if isinstance(conf, str) else conf)]


_KEYWORDS = set("self def return for in if else elif not and or is none true false import from class pass raise "
                "with as try except finally lambda yield while break continue env cr kwargs args vals".split())


def diff_tokens(repo, rng, res, baseline):
    """Identificadores que el cambio menciona (diff + miembros tocados + cono de efectos): sirven para
    decidir si una diferencia de comportamiento está RELACIONADA con lo que se tocó o es colateral."""
    toks = set()
    for line in W.git(repo, "diff", "-U0", "--no-renames", rng, check=False).splitlines():
        if line[:1] in "+-" and not line.startswith(("+++", "---")):
            toks |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", line))
    for c in res["miembros_tocados"]:
        toks.add(c["miembro"].replace("field:", ""))
    seeds, cone, _, _ = impact_cone(res, baseline, 500)
    for n in list(seeds) + [x for x, _ in cone]:
        toks.add(n.rsplit("field:", 1)[-1] if "field:" in n else n.rsplit(".", 1)[-1])
    return toks - _KEYWORDS


def flow_inputs(res, baseline):
    """(pares (modelo, miembro) tocados, modelos relacionados por el cono estático) para elegir tests por flujo."""
    touched = [(c["modelo"], c["miembro"].replace("field:", "")) for c in res["miembros_tocados"]]
    seeds, cone, _, _ = impact_cone(res, baseline, 500)
    related = {n.split(".field:")[0] for n in list(seeds) + [x for x, _ in cone] if ".field:" in n}
    return touched, related


def _has_tests(ws, baseline, repo, head, module, touched):
    """¿El módulo tiene tests? Los tocados se miran en el cambio; los demás, en su repo en la rama base."""
    if module in touched:
        return W.read(repo, head, f"{module}/tests/__init__.py") is not None
    info = baseline["modulos"].get(module)
    ref = baseline["repos"].get(info["repo"]) if info else None
    return bool(ref) and W.read(ws.root / info["repo"], ref["ref"], f"{module}/tests/__init__.py") is not None


def _flag_new(findings, base_findings):
    """Marca cada hallazgo como NUEVO o PREEXISTENTE según exista en la base."""
    keys = {(f["tipo"], f["mutacion"]) for f in base_findings}
    return [{**f, "estado": "PREEXISTENTE" if (f["tipo"], f["mutacion"]) in keys else "NUEVO"} for f in findings]


def _identity_findings(res):
    return [{"tipo": "INVARIANTE-ROTA", "mutacion": f"camino {p}", "detalle": f"{n}: {d}"}
            for p, ids in C_path_identities(res).items() for n, d in ids]


def C_path_identities(res):
    import compare as C
    return C.path_identities(res)


_EMPTY = {"_Ninguna._", "_El cambio no agrega ni toca campos._", "_Ninguno._", "_Sin choques detectados._", "_Sin miembros tocados._"}
_BOILER = ("- El ticket describe lo que alguien", "- La revisión debe llegar a la **causa raíz**")


def compact(text, max_levels=8):
    """Versión corta del informe para la IA: sin texto fijo (ya está en SKILL.md), sin secciones vacías, sin el
    bloque de comando y con los conos recortados. El informe completo no se pierde: se guarda en .guardian/."""
    out = []
    for i, sec in enumerate(re.split(r"(?m)^(?=## )", text)):
        lines, kept, levels, code = sec.splitlines(), [], 0, False
        for ln in lines:
            if ln.startswith("```"):
                code = not code
                continue
            if code or ln.startswith(_BOILER):
                continue
            if ln.lstrip().startswith("- nivel"):
                levels += 1
                if levels > max_levels:
                    continue
            kept.append(ln)
        body = [x for x in kept[1:] if x.strip()] if i or sec.startswith("## ") else kept
        if sec.startswith("## ") and (not body or all(x in _EMPTY for x in body)):
            continue
        out.append("\n".join(kept).rstrip())
    return "\n\n".join(x for x in out if x)


def _emit(ws, text, brief, name):
    """Imprime; con --brief guarda el completo en .guardian/<name>.md e imprime solo la versión corta."""
    if not brief:
        print(text)
        return
    ws.store.mkdir(exist_ok=True)
    (ws.store / f"{name}.md").write_text(text)
    print(compact(text))
    print(f"\n_(informe completo: {ws.store / (name + '.md')})_")


def _match(tid, tag):
    """¿El id `módulo.archivo.Clase.método` entra en la etiqueta `/módulo` o `/módulo:Clase.método`?"""
    parts = tid.split(".", 3)
    if len(parts) != 4:
        return False
    mod, _file, cls, meth = parts
    t = tag.lstrip("/")
    if ":" not in t:
        return mod == t
    tm, rest = t.split(":", 1)
    return mod == tm and rest == f"{cls}.{meth}"


def _pick(result, tags):
    """La parte de una corrida que corresponde a unas etiquetas (una corrida sirve a varios pasos)."""
    keep = lambda i: any(_match(i, t) for t in tags)  # noqa: E731
    return {"ran": [i for i in result["ran"] if keep(i)],
            "failed": {i: k for i, k in result["failed"].items() if keep(i)}, "resumen": result.get("resumen")}


def module_tags(catalog, modules, touched, shared, pr_ids, all_tests=False):
    """Etiquetas de los tests de los módulos tocados y una nota del recorte.

    Por defecto solo entran los tests que cruzan lo tocado según el catálogo: los que usan un modelo tocado o
    llaman a un miembro tocado, los que heredan un setup que el PR modifica y los tests del propio PR. Un módulo
    sin catálogo (nuevo) o sin ningún test relacionado corre entero: sin evidencia, no se recorta."""
    if all_tests:
        return [f"/{m}" for m in modules], None
    t_models = {m for m, _ in touched}
    shared = set(shared)
    tags, total, chosen, whole = [], 0, 0, []
    for m in modules:
        mine = [t for t in catalog.get("tests", []) if t["id"].split(".")[0] == m]
        sel = {t["id"] for t in mine
               if set(t["models"]) & t_models or shared & set(t.get("mro") or [])
               or any(mm in t["models"] and n in t["calls"] and n not in FL.GENERIC for mm, n in touched)}
        sel |= {i for i in pr_ids if i.split(".")[0] == m}
        if not mine or not sel:
            tags.append(f"/{m}")
            whole.append(m)
            continue
        total += len(mine)
        chosen += len(sel)
        tags += FL.tags_for(sorted(sel))
    note = None
    if total:
        note = (f"- alcance: {chosen} de {total} tests de los módulos tocados (los que cruzan lo tocado)"
                + (f"; enteros: {', '.join(whole)}" if whole else "") + ". `--all-module-tests` corre todos.")
    return tags, note


def _tests_phase(ws, a, R, C, container, repo, rng, res, baseline, base_dirs, head_dirs, head, q, shared, log):
    """Tests existentes (1), por flujo (1b) y del PR (1c) con UNA base por lado y UNA corrida en el cambio.

    Antes cada paso instalaba su propia base (headtest, headflow, headpr…) y corría Odoo por separado. Ahora:
    - el cambio instala la unión de módulos una vez y corre todas las etiquetas juntas; cada paso toma su parte;
    - la base (si hace falta) instala una vez; corre la discriminación (tests del PR sobre el código base) y,
      salvo --full, solo los tests que fallaron en el cambio (para separar NUEVA-FALLA de PREEXISTENTE)."""
    from concurrent.futures import ThreadPoolExecutor
    lines, code = [], 0
    touched_mods = set(res["modulos_tocados"])
    shas = sorted(f"{n}@{v['sha'][:9]}" for n, v in baseline["repos"].items() if v.get("protegido"))
    catalog = S.load_flows(ws)
    f_touched, f_related = flow_inputs(res, baseline)
    pr_ids = q["ids_nuevos"] + q["ids_modificados"]

    # 1) módulos tocados con tests, recortados a lo que cruza lo tocado
    pool = touched_mods | (set(res["descendientes"]) if a.tests_descendants else set())
    with_tests = sorted(m for m in pool if _has_tests(ws, baseline, repo, head, m, touched_mods))
    t1, note1 = module_tags(catalog, with_tests, f_touched, shared, pr_ids, a.all_module_tests)
    # 1b) tests de otros módulos/repos que recorren lo tocado (los que el paso 1 ya cubre no se repiten)
    ids, fmods, sel = [], [], None
    if not a.no_flow_tests:
        sel = FL.select(catalog, f_touched, f_related, a.max_flow_tests, shared_classes=shared)
        ids = [i for i in sel["elegidos"] if not any(_match(i, t) for t in t1)]
        fmods = sorted({i.split(".")[0] for i in ids} & set(baseline["modulos"]))
        ids = [i for i in ids if i.split(".")[0] in fmods]
    t2 = FL.tags_for(ids)
    # 1c) tests del PR: deben fallar en el código base y pasar en el cambio
    pr_mods = sorted({i.split(".")[0] for i in pr_ids})
    disc = bool(pr_ids) and not a.no_discrimination and all(m in baseline["modulos"] for m in pr_mods)
    t3 = FL.tags_for(pr_ids) if disc else []

    pre = {}   # avisos de cada paso, para mostrarlos en orden (1, 1b, 1c) junto a sus resultados
    if not with_tests:
        pre[1] = ("### Tests existentes\n_Los módulos tocados no tienen tests (`tests/__init__.py`): "
                  "sin red de seguridad previa._")
    if sel is not None and not ids:
        pre[2] = ("### Tests por flujo\n_" + ("Ningún test existente recorre un modelo relacionado con lo "
                     "tocado: sin red de seguridad por flujo._" if not sel["elegidos"] else
                     "Los tests por flujo ya están cubiertos por los módulos tocados._"))
    if pr_ids and not disc and not a.no_discrimination:
        pre[3] = ("### Tests del PR: ¿fallan antes y pasan después?\n_Los tests están en módulos nuevos "
                     "(no existen en la base): no hay código anterior contra el cual comprobarlos._")
    tags_h = list(dict.fromkeys(t1 + t2 + t3))
    if not tags_h:
        return [pre[k] for k in sorted(pre)], code

    mods_h = sorted(set(with_tests) | set(fmods) | (set(pr_mods) if disc else set()) | touched_mods)
    mods_b = sorted(m for m in mods_h if m in baseline["modulos"])
    head_addons = R.addons_path(ws, baseline, head_dirs)
    base_addons = R.addons_path(ws, baseline, base_dirs)
    hdb = R.db_name("headtests", f"{repo.name}|{mods_h}")
    bdb = R.db_name("basetests", f"{shas}|{mods_b}")
    def reg_tags_b():   # se calcula al usarla: el flujo puede caerse si sus módulos no se instalan juntos
        return [t for t in t1 + t2 if t.lstrip("/").split(":")[0] in baseline["modulos"]]

    flow_err = []

    def head_side():
        nonlocal mods_h, tags_h, hdb, t2, ids, fmods
        log(f"[tests] cambio: {len(tags_h)} etiquetas en {len(mods_h)} módulos (una corrida)")
        try:
            R.ensure_db(container, hdb, set(mods_h), head_addons, log=log)
        except R.RunnerError as e:
            # Los módulos de flujo pueden ser de clientes distintos que no se instalan juntos: sin ellos, los
            # pasos 1 y 1c siguen; el flujo se reporta como no ejecutado (antes era un paso aparte).
            only_flow = set(fmods) - set(with_tests) - set(pr_mods) - touched_mods
            if not only_flow:
                raise
            flow_err.append((str(e).splitlines()[0], len(ids)))
            mods_h = sorted(set(mods_h) - only_flow)
            tags_h = [t for t in tags_h if t not in set(t2)]
            t2, ids, fmods = [], [], []
            if not tags_h:
                return {"ran": [], "failed": {}, "resumen": None}
            hdb = R.db_name("headtests", f"{repo.name}|{mods_h}")
            log(f"  · sin los módulos de flujo: {len(tags_h)} etiquetas en {len(mods_h)} módulos")
            R.ensure_db(container, hdb, set(mods_h), head_addons, log=log)
        return R.run_tests(container, hdb, head_addons, mods_h, tags=tags_h)

    def base_ready():
        nonlocal mods_b, bdb
        mods_b = sorted(m for m in mods_h if m in baseline["modulos"])
        bdb = R.db_name("basetests", f"{shas}|{mods_b}")
        R.ensure_db(container, bdb, set(mods_b), base_addons, log=log)

    def base_disc():
        clone_name = ws.clone_of(repo).name
        overlay = R.stage_base_with_tests(ws, repo, rng, base_dirs[clone_name])
        base_ready()
        log(f"[discriminación] {len(pr_ids)} tests del PR sobre el código base")
        return R.run_tests(container, bdb, R.addons_path(ws, baseline, {**base_dirs, clone_name: overlay}),
                           pr_mods, tags=t3)

    def base_reg(tags):
        base_ready()
        return R.run_tests(container, bdb, base_addons, mods_b, tags=tags)

    H = B = Bd = None
    err_h = err_d = None
    try:
        if a.parallel and (disc or a.full):
            # cambio y base a la vez (bases distintas); en la base, en orden: discriminación y regresión
            def base_all():
                d = base_disc() if disc else None
                r = base_reg(reg_tags_b()) if a.full and reg_tags_b() else None
                return d, r
            with ThreadPoolExecutor(max_workers=2) as pool:
                fh, fb = pool.submit(head_side), pool.submit(base_all)
                try:
                    Bd, B = fb.result()
                except R.RunnerError as e:
                    err_d = e
                H = fh.result()
        else:
            H = head_side()
            if disc:
                try:
                    Bd = base_disc()
                except R.RunnerError as e:
                    err_d = e
            if a.full and reg_tags_b():
                B = base_reg(reg_tags_b())
        if not a.full:
            failed = [i for i in H["failed"] if any(_match(i, t) for t in t1 + t2)
                      and i.split(".")[0] in baseline["modulos"]]
            if failed:
                B = base_reg(FL.tags_for(sorted(failed)))
    except R.RunnerError as e:
        err_h = e
    if err_h is not None and H is None:
        lines += [pre[k] for k in sorted(pre)]
        n_flow = flow_err[0][1] if flow_err else len(ids)
        lines.append(f"### Tests existentes\n- **ERROR** no se pudieron ejecutar: {str(err_h).splitlines()[0]}"
                     + (f"\n_{n_flow} tests por flujo seleccionados sin ejecutar._" if n_flow else ""))
        return lines, 1
    if err_h is not None:
        B = None
        lines.append(f"_La base no se pudo ejecutar ({str(err_h).splitlines()[0]}): sin contraste con la base._")
        code |= 1

    if flow_err:
        msg, n = flow_err[0]
        pre[2] = (f"### Tests por flujo\n_No se pudieron ejecutar ({msg}): {n} tests seleccionados sin ejecutar; "
                  "los módulos de flujo no se instalan juntos en este contenedor._")
    empty = {"ran": [], "failed": {}, "resumen": None}
    for k, title, step_tags, mods, extra in ((1, "existentes de", t1, with_tests, note1),
                                             (2, "por flujo (módulos:", t2, fmods, None)):
        if k in pre:
            lines.append(pre[k])
        if not step_tags:
            continue
        h = _pick(H, step_tags)
        label = ", ".join(mods)
        if B is None and not a.full and not h["failed"]:
            text = (f"### Tests {title} {label}\n- OK: {len(h['ran'])} tests sin fallas en el cambio; la base no se "
                    "ejecutó (`--full` para contrastar siempre).")
        else:
            b = _pick(B, step_tags) if B is not None else empty
            found = C.tests_regression(b, h)
            if not a.full:   # la base solo corrió lo que falló: lo que no corrió allí no está "eliminado"
                found = [f for f in found if f["tipo"] != "ELIMINADO"]
            text = C.render_tests(mods, b, h, found).replace("### Tests existentes de", f"### Tests {title}")
            code |= C.tests_worst(found)
        lines.append(text + (f"\n{extra}" if extra else ""))
    if 3 in pre:
        lines.append(pre[3])
    if disc:
        if err_d is not None:
            lines.append(f"### Tests del PR: ¿fallan antes y pasan después?\n_No se pudo comprobar "
                         f"({str(err_d).splitlines()[0]})._")
        else:
            d = C.discrimination(pr_ids, Bd, _pick(H, t3))
            lines.append(C.render_discrimination(d))
            code |= C.discrimination_worst(d)
    return lines, code


def _run_scenario(ws, baseline, container, sc, head_dirs, base_dirs, head_mods, base_mods, touched_mods,
                  repo_key, related, paths_only, mutate, log, touched_models=()):
    """Ejecuta un escenario en el cambio y (salvo paths_only) en la base. Devuelve (texto, código)."""
    import compare as C
    import runner as R
    head_addons = R.addons_path(ws, baseline, head_dirs)
    log(f"[{sc['NAME']}] cambio")
    hdb = R.db_name("head", f"{repo_key}|{sorted(head_mods)}")
    R.ensure_db(container, hdb, head_mods, head_addons, update=touched_mods, log=log)
    head = R.run_in_odoo(container, hdb, head_addons, sc["path"], mutate=mutate, cone_seeds=related or (),
                         touched_models=touched_models)
    if related is not None:
        related = set(related) | set(head.get("cone", []))  # + efectos derivados según el registro real de Odoo
    sens = tuple(head.get("sensitive") or ("amount_total",))
    ref, tol = sc["REFERENCE"], sc["TOLERANCE"]
    eq = C.equivalence(head, ref, tol)
    text, code = [C.render_equivalence(sc["NAME"], eq, ref)], 0
    base = None
    if not paths_only:
        log(f"[{sc['NAME']}] base")
        shas = sorted(f"{n}@{v['sha'][:9]}" for n, v in baseline["repos"].items() if v.get("protegido"))
        bdb = R.db_name("base", f"{shas}|{sorted(base_mods)}")
        base_addons = R.addons_path(ws, baseline, base_dirs)
        R.ensure_db(container, bdb, base_mods, base_addons, log=log)
        base = R.run_in_odoo(container, bdb, base_addons, sc["path"], mutate=mutate)
    if head.get("cone_models") is not None and related is not None:
        text.append(C.render_reach(sc["NAME"], head["cone_models"], sc.get("OBSERVES", []),
                                   head.get("up_models"), head.get("flow_models")))
    ident = _identity_findings(head)
    if base is not None:
        ident = _flag_new(ident, _identity_findings(base))
    mut = []
    if "mutations" in head:
        mut = C.mutation_regression(base, head, tol, sens) if base is not None else C.mutation_findings(head, tol, sens)
    elif mutate:
        text.append(f"_`{sc['NAME']}` no declara INPUTS/build/edit_to: no se inventan pruebas para este escenario._")
    if mut or ident or "mutations" in head:
        text.append(C.render_mutations(sc["NAME"], ident + mut))
    if base is not None:
        verdicts = C.regression(base, head, ref, tol, related)
        text.append(C.render_regression(sc["NAME"], verdicts))
        code |= C.worst(verdicts)
    else:
        code |= int(any(eq.values()))
    code |= C.worst(ident + mut if base is not None else
                    [{"tipo": f["tipo"], "estado": "NUEVO"} for f in ident + mut if f["tipo"] in ("INCONSISTENTE", "INVARIANTE-ROTA", "ERROR")])
    return "\n\n".join(text), code


def cmd_run(ws, a):
    import compare as C
    import runner as R
    scenarios = R.discover(_scenario_dirs(ws, a.scenario))
    container = pick_container(a.container)
    if container == "-":
        print("El runner necesita el nombre de tu contenedor Odoo: usa --container NOMBRE.")
        return 2
    ws.container = container
    S.sync(ws, quiet=True, do_fetch=not a.no_fetch)
    _, baseline, _ = S.load(ws)
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    focus = ws.focus(Path.cwd())
    tg = targets(ws, focus, a.rango, a.worktrees)
    mutate = not a.no_mutate
    if not scenarios and (not tg or a.no_tests):
        print("No hay escenarios. Pasa --scenario ARCHIVO.py o define `scenarios_dir` en .guardian/conf.json "
              "(ver scenarios/examples/).")
        return 2
    code, lines = 0, []
    if not tg:
        # Sin cambios que contrastar: solo el código vivo (equivalencia, mutaciones e identidades).
        for sc in scenarios:
            try:
                text, c = _run_scenario(ws, baseline, container, sc, {}, {}, set(sc["MODULES"]), set(sc["MODULES"]),
                                        set(), "live", None, True, mutate, log)
            except Exception as e:  # noqa: BLE001
                text, c = (f"### Escenario `{sc['NAME']}`\n- **ERROR** no se pudo ejecutar: "
                           f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"), 1
            lines.append(text)
            code |= c
        _emit(ws, "\n\n".join(lines), a.brief, "last-run")
        return int(code)
    base_dirs = R.stage_base(ws, baseline)
    for repo, rng in tg:
        res = impact.analyze(ws, repo, rng, baseline)
        touched = {f"{c['modelo']}.{c['miembro']}" for c in res["miembros_tocados"]}
        scope = set(res["modulos_tocados"]) | set(res["descendientes"])
        related = diff_tokens(repo, rng, res, baseline)
        head_dirs = {ws.clone_of(repo).name: repo}
        head = rng.split("..")[-1]
        lines.append(f"## Regresión: `{repo.name}` ({rng})")
        q = Q.analyze(repo, rng, res, baseline, S.load_flows(ws))
        shared = [x["clase"] for x in q["setup_compartido"]]
        # ---- 1, 1b y 1c) tests existentes, tests por flujo y tests del PR: UNA base y UNA corrida por lado
        if not a.no_tests:
            t, c = _tests_phase(ws, a, R, C, container, repo, rng, res, baseline, base_dirs, head_dirs, head, q,
                                shared, log)
            lines += t
            code |= c
        # ---- 2) escenarios: caminos, mutaciones inventadas e identidades
        t_models = {c["modelo"] for c in res["miembros_tocados"]}
        chosen = scenarios if a.scenario else [s for s in scenarios if R.applies(s, touched, scope, t_models)]
        if scenarios and not chosen:
            lines.append("_Ningún escenario aplica a lo tocado (por GUARDS ni por módulos)._")
        for sc in chosen:
            head_mods = set(sc["MODULES"]) | set(res["modulos_tocados"])
            base_mods = set(sc["MODULES"]) | {m for m in res["modulos_tocados"] if m in baseline["modulos"]}
            try:
                text, c = _run_scenario(ws, baseline, container, sc, head_dirs, base_dirs, head_mods, base_mods,
                                        set(res["modulos_tocados"]), repo.name, related, a.paths_only, mutate, log,
                                        t_models)
            except Exception as e:  # noqa: BLE001  un escenario roto no debe tumbar el resto de la corrida
                text, c = (f"### Escenario `{sc['NAME']}`\n- **ERROR** no se pudo ejecutar: "
                           f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"), 1
            lines.append(text)
            code |= c
    _emit(ws, "\n\n".join(lines), a.brief, "last-run")
    return int(code)


# ------------------------------------------------------------------------ hooks
HOOK = """#!/bin/sh
# guardian: regenera la línea base de invariantes al actualizar la rama
# en segundo plano y sin red: no hace esperar al git checkout/merge
[ -f "{tool}" ] && (python3 "{tool}" sync --quiet --no-fetch --root "{root}" >/dev/null 2>&1 &) || true
"""


def install_hooks(ws):
    tool = Path(__file__).resolve()
    for repo in ws.clones():
        if not any(repo.glob("*/__manifest__.py")):
            print(f"omitido (no tiene módulos Odoo): {repo.name}")
            continue
        # En un submódulo `.git` es un archivo: git dice dónde viven sus hooks (.git/modules/<x>/hooks).
        hooks = Path(W.git(repo, "rev-parse", "--git-path", "hooks").strip())
        hooks = hooks if hooks.is_absolute() else repo / hooks
        hooks.mkdir(parents=True, exist_ok=True)
        for name in ("post-merge", "post-checkout"):
            p = hooks / name
            if p.exists() and "guardian" not in p.read_text():
                print(f"! {p} ya existe y no es del guardián; añade a mano: python3 {tool} sync --quiet")
                continue
            p.write_text(HOOK.format(tool=tool, root=ws.root))
            p.chmod(0o755)
            print(f"hook instalado: {p}")


# --------------------------------------------------------------------------- main
def _set_base(ws, cwd, a):
    """Fija la base del repo en foco antes de sincronizar: --base manda; con un rango explícito la línea
    se mide desde la cabeza del rango (el HEAD de un submódulo superficial no tiene historia). Los repos
    vecinos superficiales heredan esa línea."""
    focus = ws.focus(cwd)
    if not focus:
        return
    clone = ws.clone_of(focus)
    if a.base:
        ws.base_override[clone.name] = a.base.removeprefix("origin/")
    if a.rango and ".." in a.rango:
        ws.head_override[clone.name] = a.rango.split("..")[-1]
    ws.default_line = ws.base_branch(focus)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and argv[0] in ("report", "sync", "consistency", "hooks", "run", "clean") else "report"
    if cmd == "consistency":
        return cons.main(argv)
    ap = argparse.ArgumentParser(prog=f"guardian.py {cmd}")
    ap.add_argument("rango", nargs="?")
    ap.add_argument("--root")
    ap.add_argument("--container")
    ap.add_argument("--no-container", action="store_true")
    ap.add_argument("--worktrees", action="store_true", help="desde la raíz, incluir también los worktrees")
    ap.add_argument("--scenario", action="append", help="archivo o carpeta de escenarios (repetible)")
    ap.add_argument("--paths-only", action="store_true", help="solo equivalencia de caminos (sin contrastar con la base)")
    ap.add_argument("--no-tests", action="store_true", help="run: no ejecutar los tests existentes de Odoo")
    ap.add_argument("--tests-descendants", action="store_true", help="run: también los tests de los módulos descendientes")
    ap.add_argument("--no-flow-tests", action="store_true", help="run: no ejecutar los tests de otros módulos que cruzan lo tocado")
    ap.add_argument("--max-flow-tests", type=int, default=40, help="run: máximo de tests por flujo a ejecutar")
    ap.add_argument("--no-discrimination", action="store_true", help="run: no comprobar fallan-antes/pasan-después")
    ap.add_argument("--no-mutate", action="store_true", help="run: no inventar pruebas (mutaciones de entradas)")
    ap.add_argument("--fast", action="store_true",
                    help="run: ya es lo predeterminado (la base solo corre lo que falla en el cambio)")
    ap.add_argument("--full", action="store_true",
                    help="run: contrasta siempre con la base todos los tests (detecta ELIMINADO y ARREGLADA)")
    ap.add_argument("--all-module-tests", action="store_true",
                    help="run: todos los tests de los módulos tocados, no solo los que cruzan lo tocado")
    ap.add_argument("--parallel", action="store_true", help="run: tests del cambio y de la base a la vez")
    ap.add_argument("--brief", action="store_true",
                    help="salida corta (sin texto fijo ni secciones vacías); el informe completo queda en .guardian/")
    ap.add_argument("--no-fetch", action="store_true", help="sync: no consultar el remoto")
    ap.add_argument("--base", help="rama base del repo en foco (si no, la línea más cercana: X.Y o maintenance-X.Y)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    ws = W.Workspace(W.find_root(a.root))
    _set_base(ws, Path.cwd(), a)
    if cmd == "hooks":
        return install_hooks(ws)
    if cmd == "sync":
        S.sync(ws, a.force, a.quiet, do_fetch=not a.no_fetch)
        return 0
    if cmd == "clean":
        import runner as R
        container = pick_container(a.container)
        if container == "-":
            print("Pasa --container NOMBRE.")
            return 2
        R.clean(container)
        return 0
    if cmd == "run":
        return cmd_run(ws, a)
    meta = S.sync(ws, quiet=True, do_fetch=not a.no_fetch)
    invs, baseline, meta = S.load(ws)
    focus = ws.focus(Path.cwd())
    tg = targets(ws, focus, a.rango, a.worktrees)
    if not tg:
        print("Sin cambios que revisar: ningún repo del espacio de trabajo tiene commits sobre su rama base.")
        return 0
    container = "-" if a.no_container else pick_container(a.container)
    ws.container = container
    for repo, rng in tg:
        _emit(ws, build_report(ws, repo, rng, invs, baseline, meta, container), a.brief, "last-report")
        print("\n---\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
