"""Backup and restore rehearsal against a running compose deployment.

Takes a pg_dump (custom format) of the live database, restores it into a scratch database on the same server, and
checks that the copy is usable: every dow_ table has the same row count, the schema is at the same revision, and the
audit hash chain of the copy verifies and ends at the same head as the original. The scratch database is dropped
afterwards; the live database is only read.

    python -m tools.acceptance --restore-rehearsal       # after the 30 steps, on the acceptance stack
    python -m tools.restore_rehearsal --project dow --env-file ../.env   # on your own compose deployment

Run it before trusting a backup schedule, and after every upgrade. It needs `docker compose` access to the stack."""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parents[2]
SCRATCH = "dow_restore_check"


def _run(compose: List[str], env_file: str, *args: str, stdin: bytes = None) -> bytes:
    env = {**os.environ, "DOW_ENV_FILE": env_file}
    r = subprocess.run(compose + list(args), input=stdin, capture_output=True, cwd=REPO, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args[:3])} failed: {r.stderr.decode('utf-8', 'replace')[-800:]}")
    return r.stdout


def _env_value(env_file: str, name: str, default: str) -> str:
    for line in Path(env_file).read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip() or default
    return os.environ.get(name) or default


def rehearse(compose: List[str], env_file: str) -> Dict[str, Any]:
    user = _env_value(env_file, "POSTGRES_USER", "dow")
    dbname = _env_value(env_file, "POSTGRES_DB", "dow")
    password = _env_value(env_file, "POSTGRES_PASSWORD", "")

    def psql(db: str, sql: str) -> str:
        return _run(compose, env_file, "exec", "-T", "db", "psql", "-U", user, "-d", db, "-At", "-c", sql
                    ).decode().strip()

    def counts(db: str) -> Dict[str, int]:
        tables = psql(db, "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename LIKE 'dow_%' "
                          "ORDER BY 1").split()
        return {t: int(psql(db, f'SELECT count(*) FROM "{t}"')) for t in tables}

    def audit_verify(db: str) -> Dict[str, Any]:
        url = f"postgresql://{user}:{password}@db:5432/{db}"
        out = _run(compose, env_file, "run", "--rm", "--no-deps", "-T", "-e", f"DATABASE_URL={url}", "migrate",
                   "python", "-m", "app.gateway.cli", "audit-verify")
        return json.loads(out.decode()[out.decode().index("{"):])

    t0 = time.monotonic()
    dump = _run(compose, env_file, "exec", "-T", "db", "pg_dump", "-U", user, "-d", dbname, "-Fc")
    psql("postgres", f"DROP DATABASE IF EXISTS {SCRATCH}")
    psql("postgres", f"CREATE DATABASE {SCRATCH}")
    try:
        _run(compose, env_file, "exec", "-T", "db", "pg_restore", "-U", user, "-d", SCRATCH, "--no-owner",
             stdin=dump)
        restore_s = round(time.monotonic() - t0, 2)
        src, dst = counts(dbname), counts(SCRATCH)
        rev_src = psql(dbname, "SELECT version_num FROM alembic_version")
        rev_dst = psql(SCRATCH, "SELECT version_num FROM alembic_version")
        a_src, a_dst = audit_verify(dbname), audit_verify(SCRATCH)
    finally:
        psql("postgres", f"DROP DATABASE IF EXISTS {SCRATCH}")
    checks = {
        "row_counts_identical": src == dst,
        "schema_revision_identical": rev_src == rev_dst,
        "audit_chain_verifies_on_copy": bool(a_dst.get("ok")),
        "audit_head_identical": (a_src.get("head_seq"), a_src.get("head_hash")) == (a_dst.get("head_seq"),
                                                                                   a_dst.get("head_hash")),
    }
    return {"ok": all(checks.values()), "checks": checks, "dump_bytes": len(dump), "dump_and_restore_s": restore_s,
            "tables": len(src), "rows": sum(src.values()), "schema_revision": rev_dst,
            "audit_events_checked": a_dst.get("checked"),
            "differences": {t: [src.get(t), dst.get(t)] for t in set(src) | set(dst) if src.get(t) != dst.get(t)}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.restore_rehearsal", description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", default="dow", help="compose project name (docker compose -p)")
    ap.add_argument("--env-file", default=str(REPO / ".env"), help="the deployment's env file")
    args = ap.parse_args(argv)
    compose = ["docker", "compose", "-p", args.project, "--env-file", args.env_file]
    out = rehearse(compose, args.env_file)
    print(json.dumps(out, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
