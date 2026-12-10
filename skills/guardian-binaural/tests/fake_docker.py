#!/usr/bin/env python3
"""`docker` falso para probar la orquestación del runner sin Docker ni Odoo.

Entiende solo lo que usa el runner: `docker exec [-i] [-u odoo] CONTENEDOR <cmd>`.
Estado y registro de llamadas en $FAKE_DOCKER_STATE; resultados de `odoo shell` en
$FAKE_RESULT_BASE / $FAKE_RESULT_HEAD (archivos JSON) según el nombre de la base (_base_ / _head_).
"""
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_DOCKER_STATE"])
args = sys.argv[1:]
assert args[0] == "exec", args
i = 1
while args[i].startswith("-"):
    i += 2 if args[i] == "-u" else 1
cmd = args[i + 1:]
dbs_file = state / "dbs.json"
dbs = set(json.loads(dbs_file.read_text())) if dbs_file.exists() else set()


def log(**kw):
    with open(state / "calls.jsonl", "a") as f:
        f.write(json.dumps(kw) + "\n")


def opt(prefix):
    return next((a.split("=", 1)[1] for a in cmd if a.startswith(prefix)), None)


if cmd[0] == "python3":
    code = cmd[2]
    if "exp_db_exist" in code:
        print("EXISTS" if cmd[3] in dbs else "NO")
    elif "exp_drop" in code:
        gone = sorted(d for d in dbs if d.startswith("zz_guardian_"))
        dbs_file.write_text(json.dumps(sorted(dbs - set(gone))))
        print("DROPPED " + ",".join(gone))
elif cmd[0] == "odoo" and cmd[1] == "shell":
    db = cmd[cmd.index("-d") + 1]
    stdin = sys.stdin.read()
    seeds = next((l for l in stdin.splitlines() if l.startswith("__CONE_SEEDS__")), "")
    log(kind="shell", db=db, addons=opt("--addons-path="), has_engine="def main(env" in stdin,
        mutate="__MUTATE__ = True" in stdin, seeds=seeds,
        touched=next((l for l in stdin.splitlines() if l.startswith("__TOUCHED_MODELS__")), ""))
    which = "BASE" if "_base" in db else "HEAD"
    sys.stdout.write("noise line\n@@GUARDIAN@@" + Path(os.environ[f"FAKE_RESULT_{which}"]).read_text() + "\n")
elif cmd[0] == "odoo" and "--test-enable" in cmd:
    db = cmd[cmd.index("-d") + 1]
    log(kind="tests", db=db, addons=opt("--addons-path="), tags=opt("--test-tags="))
    which = "BASE" if "_base" in db else "HEAD"
    f = os.environ.get(f"FAKE_TESTLOG_{which}")
    sys.stdout.write(Path(f).read_text() if f else "")
elif cmd[0] == "odoo":
    db = cmd[cmd.index("-d") + 1]
    bad_mod = os.environ.get("FAKE_FAIL_INSTALL_MODULE")
    if bad_mod and "-i" in cmd and bad_mod in cmd[cmd.index("-i") + 1].split(","):
        sys.stderr.write("2026 1 CRITICAL %s odoo.service.server: Failed to initialize database\n" % db)
        sys.exit(255)
    if os.environ.get("FAKE_FAIL_INSTALL") and os.environ["FAKE_FAIL_INSTALL"] in db and "-i" in cmd:
        sys.stderr.write("2026 1 ERROR %s odoo.modules: no se pudo instalar el módulo\n" % db)
        sys.exit(1)
    mode = "install" if "-i" in cmd else "update"
    log(kind=mode, db=db, addons=opt("--addons-path="), modules=cmd[cmd.index("-i" if mode == "install" else "-u") + 1])
    dbs.add(db)
    dbs_file.write_text(json.dumps(sorted(dbs)))
