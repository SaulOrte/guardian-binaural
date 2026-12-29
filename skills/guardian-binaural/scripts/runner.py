"""Runner: ejecuta escenarios de regresión en TU contenedor Odoo y compara resultados.

Pregunta 1 (equivalencia de caminos, en el código del cambio): el mismo documento construido desde cero,
editando, cambiando la fecha o con un ciclo de borrador debe terminar en el MISMO estado.
Pregunta 2 (regresión, base vs cambio): la referencia no debe cambiar sin decisión de producto y la
equivalencia no debe romperse por el cambio.

Cómo se ejecuta (nada toca tus repos):
  - el código base se extrae con `git archive` a <raíz>/.guardian/code/ (sin worktrees ni ramas)
  - se usan bases propias `zz_guardian_*` que se pueden borrar con `guardian.py clean`
  - cada camino corre en un savepoint que se revierte: la base queda intacta
  - los escenarios los definen los dueños de la vertical (ver scenarios/examples/)
"""
import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import ws as W

MARK = "@@GUARDIAN@@"
DB_PREFIX = "zz_guardian"
CORE_PATHS = ["/usr/lib/python3/dist-packages/odoo/addons"]
ENGINE = Path(__file__).with_name("engine.py")


class RunnerError(Exception):
    pass


# --------------------------------------------------------------------- escenarios
def scenario_meta(path):
    """Metadatos de un escenario SIN ejecutarlo (importa `odoo`, que en el host no existe)."""
    tree = ast.parse(Path(path).read_text())
    meta = {"NAME": Path(path).stem, "MODULES": [], "GUARDS": [], "TOLERANCE": 0.005, "REFERENCE": "scratch",
            "OBSERVES": []}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in meta:
            try:
                meta[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    meta["path"] = str(path)
    return meta


def discover(dirs):
    found = []
    for d in dirs:
        d = Path(d)
        if d.is_file():
            found.append(d)
        elif d.is_dir():
            found += sorted(p for p in d.rglob("*.py") if not p.name.startswith("_"))
    return [scenario_meta(p) for p in found]


def applies(meta, touched_members, touched_modules, touched_models=()):
    """Un escenario aplica si vigila un miembro tocado, cruza un módulo tocado o descendiente, u OBSERVA un
    modelo tocado (el modelo exacto o su prefijo: `sale.order` cubre `sale.order.line`). Lo último hace que un
    cambio en la orden de venta dispare el escenario que observa la factura que de ella nace, y al revés."""
    observes = meta.get("OBSERVES", [])
    by_model = any(m == o or m.startswith(o + ".") for m in touched_models for o in observes)
    return bool(set(meta["GUARDS"]) & set(touched_members) or set(meta["MODULES"]) & set(touched_modules) or by_model)


# ------------------------------------------------------------------- código/rutas
def to_container(ws, host_path):
    rel = Path(host_path).resolve().relative_to(ws.root.resolve())
    return f"{ws.container_src()}/{rel}"


def stage_base(ws, baseline):
    """Extrae cada repo protegido en su ref base a <raíz>/.guardian/code/ (git archive; no toca el repo)."""
    out = {}
    for name, info in baseline["repos"].items():
        if not info.get("protegido"):
            continue
        dest = ws.store / "code" / f"{name}@{info['sha'][:9]}"
        if not dest.exists():
            tmp = dest.with_name(dest.name + ".tmp")
            tmp.mkdir(parents=True, exist_ok=True)
            p1 = subprocess.Popen(["git", "-C", str(ws.root / name), "archive", "--format=tar", info["sha"]],
                                  stdout=subprocess.PIPE)
            subprocess.run(["tar", "-x", "-C", str(tmp)], stdin=p1.stdout, check=True)
            p1.stdout.close()
            p1.wait()
            if p1.returncode != 0:
                raise RunnerError(f"git archive falló para {name}@{info['sha'][:9]}")
            tmp.rename(dest)
        out[name] = dest
    return out


def stage_base_with_tests(ws, repo, rng, base_dir):
    """Código BASE + los archivos de tests del cambio (copia de la extracción base con los tests del head).

    Sirve para la prueba "falla antes, pasa después": los tests nuevos o modificados se ejecutan contra el
    código ANTERIOR al arreglo. Solo se superponen los archivos bajo `tests/`; nada toca el repo.
    """
    head = rng.split("..")[-1]
    out = W.git(repo, "diff", "--name-status", "--no-renames", rng, check=False)
    files = [p for st, p in (l.split("\t", 1) for l in out.splitlines() if l)
             if st != "D" and "/tests/" in "/" + p]
    blobs = [W.git(repo, "rev-parse", f"{head}:{p}").strip() for p in files]
    key = hashlib.sha1("".join(blobs).encode()).hexdigest()[:8]
    dest = Path(base_dir).with_name(f"{Path(base_dir).name}+t{key}")
    if not dest.exists():
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(base_dir, tmp, symlinks=True)
        for p in files:
            target = tmp / p
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(W.read(repo, head, p) or "")
        tmp.rename(dest)
    return dest


def addons_path(ws, baseline, dirs):
    """dirs: {repo: carpeta del host}. Repos sin ruta propia usan su clon vivo."""
    parts = []
    for name in sorted({m.get("repo") for m in baseline["modulos"].values()} - {None}):
        parts.append(to_container(ws, dirs.get(name, ws.root / name)))
    return ",".join(parts + ws.extra_addons() + CORE_PATHS)


# ------------------------------------------------------------------- contenedor
def _kill_leftovers(container, args):
    """Tras un timeout, `docker exec` muere pero el `odoo` del contenedor sigue (CPU y bloqueos en la base):
    se mata por su base de datos. Mejor esfuerzo."""
    db = args[args.index("-d") + 1] if "-d" in args and args.index("-d") + 1 < len(args) else None
    if not db:
        return
    try:
        subprocess.run(["docker", "exec", "-u", "odoo", container, "pkill", "-f", f"odoo.* -d {db}( |$)"],
                       capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def _exec(container, args, stdin=None, timeout=None):
    try:
        return subprocess.run(["docker", "exec", "-i", "-u", "odoo", container, *args], input=stdin,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_leftovers(container, args)
        raise RunnerError(f"tiempo agotado ({timeout} s): {' '.join(args[:3])}…") from None


def drop_db(container, db):
    """Elimina una base (mejor esfuerzo): se usa para no dejar bases a medio instalar."""
    code = ("import sys\nfrom odoo.tools import config\nconfig.parse_config([])\n"
            "from odoo.service.db import exp_drop\nexp_drop(sys.argv[1])")
    try:
        _exec(container, ["python3", "-c", code, db], timeout=300)
    except RunnerError:
        pass


def db_exists(container, db):
    code = ("import sys\nfrom odoo.tools import config\nconfig.parse_config([])\n"
            "from odoo.service.db import exp_db_exist\nprint('EXISTS' if exp_db_exist(sys.argv[1]) else 'NO')")
    r = _exec(container, ["python3", "-c", code, db], timeout=120)
    if "EXISTS" in r.stdout:
        return True
    if "NO" in r.stdout:
        return False
    raise RunnerError(f"no pude consultar las bases del contenedor: {r.stderr[-300:]}")


def odoo_cmd(container, args, timeout, label):
    r = _exec(container, ["odoo", *args, "--without-demo=all", "--stop-after-init", "--workers=0",
                          "--http-port=0", "--log-level=warn"], timeout=timeout)
    # Errores conocidos e inocuos de la base (no del cambio): al instalar en limpio, tax.unit ya trae
    # su registro por defecto cuando l10n_ve_payment_extension agrega available_date (required).
    benign = ('column "available_date" of relation "tax_unit" contains null values',)
    bad = [l for l in (r.stdout + r.stderr).splitlines()
           if (" ERROR " in l or " CRITICAL " in l) and not any(b in l for b in benign)]
    if r.returncode != 0 or bad:
        raise RunnerError(f"{label} falló (código {r.returncode}):\n" + "\n".join(bad[-6:] or (r.stderr or r.stdout).splitlines()[-6:]))


def ensure_db(container, db, modules, addons, update=None, log=print):
    """Crea la base instalando `modules` si no existe; si existe y hay `update`, los actualiza."""
    mods = ",".join(sorted(modules))
    if not db_exists(container, db):
        log(f"  · instalando {len(modules)} módulos en {db} (la primera vez tarda)")
        try:
            odoo_cmd(container, ["-d", db, f"--addons-path={addons}", "-i", mods], 3600, f"instalación de {db}")
        except RunnerError:
            drop_db(container, db)   # una base a medio instalar se daría por buena en la corrida siguiente
            raise
    elif update:
        log(f"  · actualizando {', '.join(sorted(update))} en {db}")
        odoo_cmd(container, ["-d", db, f"--addons-path={addons}", "-u", ",".join(sorted(update))], 1800,
                 f"actualización de {db}")


def run_in_odoo(container, db, addons, scenario_path, timeout=900, mutate=False, cone_seeds=(),
                touched_models=()):
    """Ejecuta el escenario en `odoo shell` y devuelve el dict de resultados."""
    src = Path(scenario_path).read_text()
    script = f"__SCENARIO_SRC__ = {src!r}\n__MUTATE__ = {mutate!r}\n__CONE_SEEDS__ = {sorted(cone_seeds)!r}\n__TOUCHED_MODELS__ = {sorted(touched_models)!r}\n" + ENGINE.read_text()
    r = _exec(container, ["odoo", "shell", "-d", db, f"--addons-path={addons}", "--no-http", "--log-level=error"],
              stdin=script, timeout=timeout)
    for line in r.stdout.splitlines():
        if line.startswith(MARK):
            return json.loads(line[len(MARK):])
    raise RunnerError("el escenario no devolvió resultado:\n" + (r.stderr or r.stdout)[-800:])


# ------------------------------------------------------------ tests existentes de Odoo
_START = re.compile(r"odoo\.addons\.(\w+)\.tests\.(\w+): Starting (\w+)\.(\w+) \.\.\.")
# Con `self.subTest`, Odoo antepone "Subtest " al nombre de la clase.
_FAIL = re.compile(r"odoo\.addons\.(\w+)\.tests\.(\w+): (FAIL|ERROR): (?:Subtest )?(\w+)\.(\w+)")
_SUMMARY = re.compile(r"(\d+) failed, (\d+) error\(s\) of (\d+) tests")


def parse_test_log(text):
    """Log de `odoo --test-enable` -> {"ran": [ids], "failed": {id: FAIL|ERROR}, "resumen": (f, e, total)}."""
    ran = {f"{m}.{f}.{c}.{t}" for m, f, c, t in _START.findall(text)}
    failed = {f"{m}.{f}.{c}.{t}": kind for m, f, kind, c, t in _FAIL.findall(text)}
    summary = _SUMMARY.findall(text)
    return {"ran": sorted(ran | set(failed)), "failed": failed,
            "resumen": tuple(int(x) for x in summary[-1]) if summary else None}


def run_tests(container, db, addons, modules, timeout=3600, tags=None):
    """Ejecuta los tests existentes de `modules` (actualizándolos con --test-enable) en la base `db`.

    `tags` (lista de etiquetas de Odoo, p. ej. `/modulo:Clase.metodo`) limita la ejecución a esos tests."""
    tags = ",".join(tags) if tags else ",".join(f"/{m}" for m in sorted(modules))
    r = _exec(container, ["odoo", "-d", db, f"--addons-path={addons}", "-u", ",".join(sorted(modules)),
                          "--test-enable", f"--test-tags={tags}", "--without-demo=all", "--stop-after-init",
                          "--workers=0", "--http-port=0", "--log-level=info"], timeout=timeout)
    out = parse_test_log(r.stdout + "\n" + r.stderr)
    if out["resumen"] is None and r.returncode != 0:
        raise RunnerError("los tests no terminaron (código %d):\n%s" % (r.returncode, (r.stderr or r.stdout)[-600:]))
    return out


def clean(container, log=print):
    code = ("from odoo.tools import config\nconfig.parse_config([])\nfrom odoo.service.db import list_dbs, exp_drop\n"
            f"names=[d for d in list_dbs(True) if d.startswith('{DB_PREFIX}_')]\n"
            "[exp_drop(d) for d in names]\nprint('DROPPED', ','.join(names))")
    r = _exec(container, ["python3", "-c", code], timeout=600)
    for line in r.stdout.splitlines():
        if line.startswith("DROPPED"):
            log("Bases eliminadas: " + (line.split(" ", 1)[1] or "ninguna"))
            return
    raise RunnerError("no pude limpiar: " + r.stderr[-300:])


def db_name(kind, key):
    return f"{DB_PREFIX}_{kind}_{hashlib.sha1(key.encode()).hexdigest()[:10]}"
