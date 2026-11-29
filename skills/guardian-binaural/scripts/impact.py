"""Radio de impacto de un cambio en UN repo, evaluado contra todo el espacio de trabajo.

La herencia real cruza repos (un módulo de repo-b depende de uno de repo-a, que
depende de uno de enterprise), así que descendientes y cadenas se calculan sobre el grafo de
módulos y los miembros de TODOS los repos de la línea base, más lo que el cambio añade.
"""
import re
from collections import defaultdict

import codefacts as cf
import ws as W


def ancestors(mods, m):
    seen, stack = set(), list(mods.get(m, {}).get("depends", []))
    while stack:
        cur = stack.pop()
        if cur not in seen:
            seen.add(cur)
            stack.extend(mods.get(cur, {}).get("depends", []))
    return seen


def descendants(mods, seeds):
    rev = defaultdict(set)
    for m, info in mods.items():
        for d in info.get("depends", []):
            rev[d].add(m)
    seen, stack = set(), list(seeds)
    while stack:
        for child in rev.get(stack.pop(), ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return seen - set(seeds)


def topo_order(mods):
    order, seen = {}, set()

    def visit(m):
        if m in seen or m not in mods:
            return
        seen.add(m)
        for d in mods[m].get("depends", []):
            visit(d)
        order[m] = len(order)
    for m in sorted(mods):
        visit(m)
    return order


def _hunks(repo, rng, path):
    out = W.git(repo, "diff", "-U0", "--no-renames", rng, "--", path)
    res = []
    for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", out, re.M):
        start, n = int(m.group(1)), int(m.group(2) or 1)
        res.append((start, start + max(n, 1) - 1))
    return res


def analyze(ws, repo, rng, baseline):
    """repo: carpeta del repo o worktree. rng: 'base..head'."""
    head = rng.split("..")[-1]
    base = rng.split("..")[0]
    mods = {k: dict(v) for k, v in baseline["modulos"].items()}
    clone_name = ws.clone_of(repo).name  # un worktree pertenece al repo del que sale
    changed = [tuple(l.split("\t", 1)) for l in
               W.git(repo, "diff", "--name-status", "--no-renames", rng).splitlines() if l]
    tops = {p.split("/")[0] for _, p in changed if "/" in p}
    heads = W.read_many(repo, head, [f"{t}/__manifest__.py" for t in tops])
    import ast
    for t in tops:
        txt = heads.get(f"{t}/__manifest__.py")
        if txt:
            try:
                mods[t] = {"depends": ast.literal_eval(txt).get("depends", []), "repo": clone_name,
                           "version": ast.literal_eval(txt).get("version", "")}
            except (ValueError, SyntaxError):
                pass

    touched_mods, members, xml_changes, other = set(), [], [], []
    for status, path in changed:
        top = path.split("/")[0]
        if "/" not in path or top not in mods:
            other.append(path)
            continue
        touched_mods.add(top)
        if path.endswith(".py") and "/tests/" not in path and "/migrations/" not in path \
                and not path.endswith("__manifest__.py"):
            new_src = W.read(repo, head, path) or ""
            old_src = W.read(repo, base, path) or ""
            new = cf.extract(new_src, top)["members"]
            old = cf.extract(old_src, top)["members"]
            hs = _hunks(repo, rng, path) if new_src else []
            for m in new:
                if any(not (e < m["a"] or s > m["b"]) for s, e in hs):
                    members.append((top, m["model"], m["member"], path, False))
            new_keys = {(m["model"], m["member"]) for m in new}
            for m in old:
                if (m["model"], m["member"]) not in new_keys:
                    members.append((top, m["model"], m["member"], path, True))
        elif path.endswith(".xml"):
            xml_changes.append((top, path))

    desc = descendants(mods, touched_mods)
    order = topo_order(mods)
    chains = []
    for mod, model, member, path, removed in members:
        definers = set(baseline["miembros"].get(f"{model}.{member}", {})) | ({mod} if not removed else set())
        definers = sorted(definers, key=lambda m: order.get(m, 0))
        chains.append({
            "modulo": mod, "modelo": model, "miembro": member, "archivo": path, "eliminado": removed,
            "repo": repo.name, "cadena": definers,
            "cadena_repos": [mods.get(m, {}).get("repo", "?") for m in definers],
            "aguas_abajo": [m for m in definers if m in desc],
        })
    return {
        "repo": repo.name, "rango": rng, "modulos_tocados": sorted(touched_mods),
        "descendientes": sorted(desc),
        "descendientes_repos": {m: mods.get(m, {}).get("repo", "?") for m in sorted(desc)},
        "miembros_tocados": chains,
        "vistas_afectadas": view_heirs(ws, baseline, xml_changes, repo, head),
        "archivos_fuera_de_modulos": other,
    }


def view_heirs(ws, baseline, xml_changes, repo, head):
    ids = set()
    for mod, path in xml_changes:
        src = W.read(repo, head, path) or ""
        for m in re.finditer(r'<record\b[^>]*>', src):
            tag = m.group(0)
            if 'model="ir.ui.view"' in tag:
                vid = re.search(r'\bid="([^"]+)"', tag)
                if vid:
                    ids.add(vid.group(1) if "." in vid.group(1) else f"{mod}.{vid.group(1)}")
    heirs = []
    for vid in sorted(ids):
        for name, info in baseline.get("repos", {}).items():
            if not info.get("protegido"):
                continue
            out = W.git(ws.root / name, "grep", "-lE", rf'name="inherit_id"[[:space:]]+ref="{re.escape(vid)}"',
                        info["ref"], "--", "*.xml", check=False)
            for line in out.splitlines():
                heirs.append({"vista": vid, "heredada_en": line.split(":", 1)[1].split("/")[0], "repo": name,
                              "archivo": line.split(":", 1)[1]})
    return heirs


def render(res):
    L = [f"**Repo:** {res['repo']} · **Módulos tocados:** " + (", ".join(res["modulos_tocados"]) or "—")]
    byrepo = defaultdict(list)
    for m, r in res["descendientes_repos"].items():
        byrepo[r].append(m)
    L.append(f"**Descendientes ({len(res['descendientes'])}):** "
             + ("; ".join(f"{r}: {', '.join(v)}" for r, v in sorted(byrepo.items())) or "—"))
    L += ["", "### Miembros tocados y su cadena de herencia"]
    if not res["miembros_tocados"]:
        L.append("_Ningún método/campo Python de producción cambió._")
    for c in res["miembros_tocados"]:
        tag = " **(ELIMINADO)**" if c["eliminado"] else ""
        L.append(f"- `{c['modelo']}.{c['miembro']}`{tag} ({c['archivo']})")
        L.append("  - cadena: " + " → ".join(f"{m} [{r}]" for m, r in zip(c["cadena"], c["cadena_repos"])))
        if c["aguas_abajo"]:
            L.append("  - **sobrescrito aguas abajo (verificar):** " + ", ".join(c["aguas_abajo"]))
    L += ["", "### Vistas heredadas afectadas"]
    L += [f"- `{v['vista']}` heredada en **{v['heredada_en']}** [{v['repo']}] ({v['archivo']})"
          for v in res["vistas_afectadas"]] or ["_Ninguna._"]
    if res["archivos_fuera_de_modulos"]:
        L += ["", "### Archivos fuera de módulos"] + [f"- {p}" for p in res["archivos_fuera_de_modulos"]]
    return "\n".join(L)
