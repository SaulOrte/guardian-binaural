"""Espacio de trabajo: la RAÍZ (normalmente `src/`) que contiene varios repos.

    src/
      repo-a/             repo protegido (tiene ramas maintenance-*)
      repo-b/             repo protegido
      enterprise/         repo externo (solo se leen sus manifests para la herencia)
      third-party/        repo externo
      wt-xxx/             worktrees (el .git es un archivo): se analizan como cambios, no se indexan

Todo lo que se genera vive en `<raíz>/.guardian/`, fuera de cualquier repo: ninguna rama de
ningún repo recibe archivos de la herramienta.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path


class GitError(Exception):
    pass


def git(repo, *args, check=True, timeout=None):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def toplevel(path):
    try:
        return Path(git(path, "rev-parse", "--show-toplevel").strip())
    except (GitError, OSError):
        return None


def _has_repo_child(d):
    try:
        return any((c / ".git").exists() for c in d.iterdir() if c.is_dir() and not c.name.startswith("."))
    except OSError:
        return False


def find_root(explicit=None, start=None):
    """Raíz del espacio de trabajo: el ancestro más cercano (o la propia carpeta) que contiene repos.

    No se usa el toplevel de git a ciegas: `src/` puede estar dentro de OTRO repo (el del proyecto).
    """
    if explicit:
        return Path(explicit).resolve()
    p = Path(start or os.getcwd()).resolve()
    for d in [p, *p.parents]:
        if _has_repo_child(d):
            return d
    top = toplevel(p)
    return top.parent if top else p


def read_many(repo, ref, paths):
    """Lee muchos archivos de un ref con un solo `git cat-file --batch`. {path: texto|None}."""
    paths = list(paths)
    if not paths:
        return {}
    req = "".join(f"{ref}:{p}\n" for p in paths).encode()
    out = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], input=req,
                         capture_output=True).stdout
    res, pos = {}, 0
    for p in paths:
        nl = out.index(b"\n", pos)
        header = out[pos:nl].decode()
        pos = nl + 1
        if header.endswith(" missing") or header.endswith(" ambiguous"):
            res[p] = None
            continue
        size = int(header.split()[-1])
        res[p] = out[pos:pos + size].decode("utf-8", "replace")
        pos += size + 1
    return res


def read(repo, ref, path):
    return read_many(repo, ref, [path]).get(path)


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.store = self.root / ".guardian"
        # Ajustes de la corrida (los fija guardian.py): base forzada con --base, cabeza del rango explícito y
        # la línea del repo en foco, que heredan los repos superficiales vecinos.
        self.base_override = {}
        self.head_override = {}
        self.default_line = None

    # ------------------------------------------------------------ descubrimiento
    def _children(self):
        return [p for p in sorted(self.root.iterdir()) if p.is_dir() and not p.name.startswith(".")] \
            if self.root.is_dir() else []

    @staticmethod
    def _is_submodule(p):
        """Submódulo: su `.git` es un archivo que apunta a `<padre>/.git/modules/<x>`, no a un worktree.

        En Binaural los repos de producto (odoo-venezuela, integra-addons, third-party-addons) viven como
        submódulos del repo ensamblador: son clones, no worktrees."""
        try:
            line = (p / ".git").read_text().strip()
        except OSError:
            return False
        return line.startswith("gitdir:") and "/modules/" in line and "/worktrees/" not in line

    def clones(self):
        return [p for p in self._children()
                if (p / ".git").is_dir() or ((p / ".git").is_file() and self._is_submodule(p))]

    def worktrees(self):
        return [p for p in self._children() if (p / ".git").is_file() and not self._is_submodule(p)]

    def focus(self, cwd):
        """Repo o worktree (hijo directo de la raíz) que contiene `cwd`, o None si estás en la raíz."""
        cwd = Path(cwd).resolve()
        for d in self.clones() + self.worktrees():
            if cwd == d or d in cwd.parents:
                return d
        return None

    def clone_of(self, path):
        """Repo principal al que pertenece un clon o worktree."""
        path = Path(path)
        if (path / ".git").is_dir() or self._is_submodule(path):
            return path
        common = Path(git(path, "rev-parse", "--git-common-dir").strip())
        common = common if common.is_absolute() else (path / common)
        return common.resolve().parent

    # ----------------------------------------------------------------- config
    def conf(self):
        f = self.store / "conf.json"
        return json.loads(f.read_text()) if f.exists() else {}

    _LINE = re.compile(r"(?:origin/)?((maintenance-)?(\d+)\.(\d+))")

    def _refs(self, repo):
        return git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads",
                   "refs/remotes/origin", check=False).split()

    def _distance(self, repo, ref, head="HEAD"):
        """(commits de head que no están en ref, commits de ref que no están en head), o None."""
        out = git(repo, "rev-list", "--left-right", "--count", f"{head}...{ref}", check=False).split()
        return (int(out[0]), int(out[1])) if len(out) == 2 else None

    def base_branch(self, repo):
        """La línea de la que sale la rama actual: la más cercana entre `X.Y` y `maintenance-X.Y`.

        En Binaural una tarea sale de `19.0` y un ticket de `maintenance-19.0` (`convenciones-git`), así que
        la base no es siempre la de mantenimiento ni la versión más alta (existe `20.0`): es la línea de la que
        la rama tiene menos commits propios. Empate: gana la de mantenimiento y, dentro, la versión más alta.
        `bases` en `conf.json` fija la base a mano."""
        repo_path = Path(repo).resolve()
        clone = self.clone_of(repo_path)
        forced = self.base_override.get(clone.name) or self.conf().get("bases", {}).get(clone.name)
        if forced:
            return forced
        cache = self.__dict__.setdefault("_base_cache", {})
        if repo_path in cache:
            return cache[repo_path]
        refs = self._refs(clone)
        head = self.head_override.get(clone.name, "HEAD")
        if head == "HEAD" and self.is_shallow(repo_path):
            # Clon superficial (los submódulos de docker-odoo vienen con --depth 1): sin historia, la
            # distancia no dice nada. Se usa la línea del repo en foco si existe aquí.
            for line in filter(None, (self.default_line, (self.default_line or "").removeprefix("maintenance-"))):
                if line in refs or f"origin/{line}" in refs:
                    cache[repo_path] = line
                    return line
            print(f"aviso: {clone.name} es un clon superficial y sin línea de referencia: su base puede salir mal. "
                  "Corre desde el repo del cambio, o usa --base o `bases` en .guardian/conf.json.", file=sys.stderr)
        lines = {}                                    # línea -> ref (se prefiere la de origin)
        for r in refs:
            m = self._LINE.fullmatch(r)
            if m and (r.startswith("origin/") or m[1] not in lines):
                lines[m[1]] = r
        cache[repo_path] = self._nearest(repo_path, clone, lines, head)
        return cache[repo_path]

    def is_shallow(self, repo):
        return git(repo, "rev-parse", "--is-shallow-repository", check=False).strip() == "true"

    def _nearest(self, repo_path, clone, lines, head="HEAD"):
        best = None
        for name, ref in lines.items():
            dist = self._distance(repo_path, ref, head)
            if dist is None:
                continue
            m = self._LINE.fullmatch(name)
            key = (dist[0], dist[1], 0 if m[2] else 1, -int(m[3]), -int(m[4]))
            if best is None or key < best[0]:
                best = (key, name)
        if best:
            return best[1]
        refs = self._refs(clone)
        for cand in ("19.0", "main", "master"):
            if cand in refs or f"origin/{cand}" in refs:
                return cand
        return "main"

    def is_protected(self, repo):
        """Protegido = tiene ramas maintenance-*. Los demás son dependencias externas.

        `protected` en `conf.json` fija la lista a mano."""
        forced = self.conf().get("protected")
        if forced is not None:
            return self.clone_of(repo).name in forced
        return any(re.fullmatch(r"(?:origin/)?maintenance-\d+\.\d+", r) for r in self._refs(self.clone_of(repo)))

    # ------------------------------------------------------------- contenedor
    container = None          # nombre del contenedor Odoo; lo fija guardian.py al elegirlo

    def _inspect(self):
        """Montajes, directorio de trabajo y entorno del contenedor (docker inspect), o {}."""
        if not self.container or self.container == "-":
            return {}
        cache = self.__dict__.setdefault("_inspect_cache", {})
        if self.container not in cache:
            try:
                out = subprocess.run(["docker", "inspect", self.container, "--format",
                                      "{{json .Mounts}}\t{{.Config.WorkingDir}}\t{{json .Config.Env}}"],
                                     capture_output=True, text=True, timeout=30).stdout.strip()
                mounts, wd, env = out.split("\t")
                cache[self.container] = {"mounts": json.loads(mounts), "wd": wd or "/",
                                         "env": dict(e.split("=", 1) for e in json.loads(env) if "=" in e)}
            except (OSError, ValueError, subprocess.SubprocessError):
                cache[self.container] = {}
        return cache[self.container]

    def container_src(self):
        """Ruta de la raíz dentro del contenedor: `container_src` de conf.json, o la que da el montaje
        del contenedor que contiene la raíz (docker-odoo monta `./src` en `/home/odoo/src`)."""
        forced = self.conf().get("container_src")
        if forced:
            return forced
        for m in self._inspect().get("mounts", []):
            src = Path(m.get("Source", "") or "/nonexistent")
            try:
                rel = self.root.relative_to(src.resolve())
            except ValueError:
                continue
            return str(Path(m["Destination"]) / rel)
        return "/home/odoo/src"

    def extra_addons(self):
        """Rutas de addons del contenedor ajenas a la raíz (enterprise): `extra_addons` de conf.json, o las
        de `INSTANCE_ADDONS` (docker-odoo) que no caen dentro de la raíz."""
        forced = self.conf().get("extra_addons")
        if forced is not None:
            return list(forced)
        info = self._inspect()
        raw = info.get("env", {}).get("INSTANCE_ADDONS", "")
        root_c = self.container_src().rstrip("/")
        out = []
        for p in filter(None, (x.strip() for x in raw.split(","))):
            p = p if p.startswith("/") else f"{info.get('wd', '/').rstrip('/')}/{p}"
            if p != root_c and not p.startswith(root_c + "/"):
                out.append(p)
        return out
