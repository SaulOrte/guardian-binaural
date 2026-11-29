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

    # ------------------------------------------------------------ descubrimiento
    def _children(self):
        return [p for p in sorted(self.root.iterdir()) if p.is_dir() and not p.name.startswith(".")] \
            if self.root.is_dir() else []

    def clones(self):
        return [p for p in self._children() if (p / ".git").is_dir()]

    def worktrees(self):
        return [p for p in self._children() if (p / ".git").is_file()]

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
        if (path / ".git").is_dir():
            return path
        common = Path(git(path, "rev-parse", "--git-common-dir").strip())
        common = common if common.is_absolute() else (path / common)
        return common.resolve().parent

    # ----------------------------------------------------------------- config
    def conf(self):
        f = self.store / "conf.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def base_branch(self, repo):
        repo = self.clone_of(repo)
        forced = self.conf().get("bases", {}).get(repo.name)
        if forced:
            return forced
        refs = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads",
                   "refs/remotes/origin", check=False).split()
        best = None
        for r in refs:
            m = re.fullmatch(r"(?:origin/)?(maintenance-(\d+)\.(\d+))", r)
            if m and (best is None or (int(m[2]), int(m[3])) > best[0]):
                best = ((int(m[2]), int(m[3])), m[1])
        if best:
            return best[1]
        for cand in ("19.0", "main", "master"):
            if cand in refs or f"origin/{cand}" in refs:
                return cand
        return "main"

    def is_protected(self, repo):
        """Protegido = tiene ramas maintenance-*. Los demás son dependencias externas."""
        forced = self.conf().get("protected")
        if forced is not None:
            return self.clone_of(repo).name in forced
        return self.base_branch(repo).startswith("maintenance-")

    def container_src(self):
        return self.conf().get("container_src", "/home/odoo/src")
