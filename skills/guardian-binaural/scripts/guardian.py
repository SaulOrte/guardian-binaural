#!/usr/bin/env python3
"""Guardián de ramas de mantenimiento: una sola herramienta sobre la raíz (src/).

    guardian.py                      # expediente de los repos/worktrees con cambios sobre su base
    guardian.py report [A..B]        # igual, o un rango explícito del repo donde estás
    guardian.py sync [--force]       # regenera la línea base (los hooks lo hacen solos)
    guardian.py consistency [--candidate x.yml]   # coherencia entre invariantes
    guardian.py hooks                # instala los hooks post-merge/post-checkout en cada repo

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
import consistency as cons  # noqa: E402
import impact  # noqa: E402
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
    roots = CORE_PATHS + [f"{ws.container_src()}/enterprise"]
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
            f"{','.join(paths + CORE_PATHS)} -i {mods} --without-demo=all --test-enable "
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
    L.append("_Las invariantes aún no son ejecutables: faltan los flujos de regresión._")
    return "\n".join(L)


# ------------------------------------------------------------------------ hooks
HOOK = """#!/bin/sh
# guardian: regenera la línea base de invariantes al actualizar la rama
[ -f "{tool}" ] && python3 "{tool}" sync --quiet --root "{root}" >/dev/null 2>&1 || true
"""


def install_hooks(ws):
    tool = Path(__file__).resolve()
    for repo in ws.clones():
        hooks = repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("post-merge", "post-checkout"):
            p = hooks / name
            if p.exists() and "guardian" not in p.read_text():
                print(f"! {p} ya existe y no es del guardián; añade a mano: python3 {tool} sync --quiet")
                continue
            p.write_text(HOOK.format(tool=tool, root=ws.root))
            p.chmod(0o755)
            print(f"hook instalado: {p}")


# --------------------------------------------------------------------------- main
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and argv[0] in ("report", "sync", "consistency", "hooks") else "report"
    if cmd == "consistency":
        return cons.main(argv)
    ap = argparse.ArgumentParser(prog=f"guardian.py {cmd}")
    ap.add_argument("rango", nargs="?")
    ap.add_argument("--root")
    ap.add_argument("--container")
    ap.add_argument("--no-container", action="store_true")
    ap.add_argument("--worktrees", action="store_true", help="desde la raíz, incluir también los worktrees")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    ws = W.Workspace(W.find_root(a.root))
    if cmd == "hooks":
        return install_hooks(ws)
    if cmd == "sync":
        S.sync(ws, a.force, a.quiet)
        return 0
    meta = S.sync(ws, quiet=True)
    invs, baseline, meta = S.load(ws)
    focus = ws.focus(Path.cwd())
    tg = targets(ws, focus, a.rango, a.worktrees)
    if not tg:
        print("Sin cambios que revisar: ningún repo del espacio de trabajo tiene commits sobre su rama base.")
        return 0
    container = "-" if a.no_container else pick_container(a.container)
    for repo, rng in tg:
        print(build_report(ws, repo, rng, invs, baseline, meta, container))
        print("\n---\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
