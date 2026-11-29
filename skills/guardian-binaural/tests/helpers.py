"""Utilidades de prueba: espacios de trabajo sintéticos (varios repos) en carpetas temporales.

Las pruebas NO dependen de ningún repo real, de Docker ni de Odoo.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
BASE = "maintenance-19.0"
MANIFEST = '{"name": "%s", "version": "19.0.1.0.0", "depends": %s}\n'

BASE_MODEL = '''
from odoo import api, fields, models
from odoo.exceptions import UserError


class XMove(models.Model):
    _name = "x.move"

    amount_untaxed = fields.Monetary()
    amount_tax = fields.Monetary()
    amount_total = fields.Monetary(compute="_compute_total", store=True, help="Total = base + impuesto")
    tolerance = fields.Float(default=0.03)

    @api.depends("amount_untaxed", "amount_tax")
    def _compute_total(self):
        """Total del documento."""
        for rec in self:
            rec.amount_total = rec.amount_untaxed + rec.amount_tax

    @api.constrains("amount_untaxed")
    def _check_positive(self):
        for rec in self:
            if rec.amount_untaxed < 0:
                raise UserError("El monto no puede ser negativo")

    def _do_thing(self):
        return 1

    def _prepare(self):
        return {}
'''

CHILD_MODEL = '''
from odoo import api, fields, models


class XMoveChild(models.Model):
    _inherit = "x.move"

    foreign_total = fields.Monetary(compute="_compute_foreign", store=True)

    @api.depends("amount_total")
    def _compute_foreign(self):
        for rec in self:
            rec.foreign_total = rec.amount_total * 2

    def _compute_total(self):
        super()._compute_total()

    def _do_thing(self):
        return 2
'''

SPEC = '''# base_mod

## Requirements

### Requirement: Total del documento

El sistema DEBE (MUST) calcular `amount_total` con `_compute_total` como base más impuesto.

#### Scenario: Suma simple

- **WHEN** hay base e impuesto
- **THEN** el total es la suma

### Requirement: Tolerancia por defecto

`tolerance` DEBE (MUST) tener por defecto 0,05.
'''


def run(cmd, cwd, check=True, env=None):
    r = subprocess.run(cmd, cwd=cwd, env={**ENV, **(env or {})}, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(f"{cmd} falló ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r


def git(cwd, *args, check=True):
    return run(["git", *args], cwd, check)


def guardian(cwd, *args, check=True, env=None):
    return run([sys.executable, str(SCRIPTS / "guardian.py"), *args], cwd, check, env)


class FakeWorkspace:
    """src/ con tres repos:
       core_repo   (protegido)  base_mod (depende de ent_mod, que vive en vendor_repo)
       ext_repo    (protegido)  child_mod (depende de base_mod, otro repo)
       vendor_repo (externo, rama 19.0)  ent_mod: solo manifest
    """

    def __init__(self, with_origin=False):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "src"
        self.root.mkdir()
        self.core, self.ext, self.vendor = (self.root / n for n in ("core_repo", "ext_repo", "vendor_repo"))
        for repo, branch in ((self.core, BASE), (self.ext, BASE), (self.vendor, "19.0")):
            repo.mkdir()
            git(repo, "init", "-q", "-b", branch)
        self.write(self.vendor, "ent_mod/__manifest__.py", MANIFEST % ("ent_mod", "[]"))
        self.write(self.core, "base_mod/__manifest__.py", MANIFEST % ("base_mod", '["ent_mod"]'))
        self.write(self.core, "base_mod/models/move.py", BASE_MODEL)
        self.write(self.core, "openspec/specs/base_mod/spec.md", SPEC)
        self.write(self.ext, "child_mod/__manifest__.py", MANIFEST % ("child_mod", '["base_mod"]'))
        self.write(self.ext, "child_mod/models/move.py", CHILD_MODEL)
        for r in (self.vendor, self.core, self.ext):
            self.commit(r, "base")
        self.origin = None
        if with_origin:
            self.origin = Path(self._tmp.name) / "core_origin.git"
            git(self.core, "init", "-q", "--bare", str(self.origin))
            git(self.core, "remote", "add", "origin", str(self.origin))
            git(self.core, "push", "-q", "origin", BASE)
            git(self.core, "fetch", "-q", "origin")

    def write(self, repo, rel, text):
        p = Path(repo) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, repo, msg):
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", msg)

    def branch(self, repo, name):
        git(repo, "checkout", "-q", "-b", name)

    def worktree(self, repo, name, branch):
        path = self.root / name
        git(repo, "worktree", "add", "-q", "-b", branch, str(path))
        return path

    def cleanup(self):
        self._tmp.cleanup()
