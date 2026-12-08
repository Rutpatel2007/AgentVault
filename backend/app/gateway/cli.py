"""Command line admin for the gateway. Talks to the database directly (DATABASE_URL).

  python -m app.gateway.cli check-config
  python -m app.gateway.cli migrate [--status]
  python -m app.gateway.cli migrate-down --to 0010_twin_plans --yes     (take a backup first)
  python -m app.gateway.cli create-project --name demo --budget-usd 5 [--models gemini-2.5-flash ...]
  python -m app.gateway.cli create-key --project prj_... [--name laptop]
  python -m app.gateway.cli usage --project prj_...
  python -m app.gateway.cli kill --project prj_... [--scope run --key run-42]
  python -m app.gateway.cli reconcile [--project prj_... for the consistency report]
  python -m app.gateway.cli approvals --project prj_... [--status pending]
  python -m app.gateway.cli approve --id apr_... --actor alice [--amount-usd 2] [--ttl-s 3600] [--note ...]
  python -m app.gateway.cli reject --id apr_... --actor alice [--note ...]
  python -m app.gateway.cli audit --project prj_...
  python -m app.gateway.cli evidence-export --project prj_... --out evidence.zip [--run run-42]
  python -m app.gateway.cli evidence-verify evidence.zip
  python -m app.gateway.cli create-operator --username alice --role admin   (password from $DOW_NEW_OPERATOR_PASSWORD
                                                                           or prompted)

The CLI talks to the database directly, so whoever runs it already holds the database credentials. Its changes
are audited as "cli:<--actor or $USER>" with auth_method=local_cli (the name is asserted, not authenticated).
Use create-operator to create the first admin account; after that, operators log in through the admin API.
"""
import os
import argparse
import json
import sys
from typing import Any, Dict

from app.gateway import db, metering
from app.gateway import operators as operators_mod
from app.gateway.admin import approval_view, budget_view, project_view, request_view
from app.gateway.ledger import ApprovalError, ledger
from app.gateway.operators import OperatorError, cli_actor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dow-gateway")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mg = sub.add_parser("migrate", help="upgrade the schema to the latest migration (or --status)")
    mg.add_argument("--status", action="store_true", help="print current and head revision; change nothing")
    md = sub.add_parser("migrate-down", help="DOWNGRADE the schema to a revision (take a backup first)")
    md.add_argument("--to", required=True, help="target revision id, e.g. 0010_twin_plans")
    md.add_argument("--yes", action="store_true", help="confirm: columns/tables added after --to are dropped")
    sub.add_parser("check-config", help="validate the environment configuration and print problems")
    cp = sub.add_parser("create-project")
    cp.add_argument("--name", required=True)
    cp.add_argument("--budget-usd", type=float)
    cp.add_argument("--models", nargs="*")
    cp.add_argument("--default-max-output-tokens", type=int, default=1024)
    cp.add_argument("--max-output-tokens", type=int, default=4096)
    cp.add_argument("--agent-budget-usd", type=float)
    cp.add_argument("--run-budget-usd", type=float)
    cp.add_argument("--run-request-limit", type=int)
    cp.add_argument("--daily-budget-usd", type=float)
    cp.add_argument("--monthly-budget-usd", type=float)
    cp.add_argument("--key-daily-budget-usd", type=float, help="default daily limit for every API key")
    cp.add_argument("--require-run-id", action="store_true", help="refuse requests without X-DoW-Run")
    cp.add_argument("--key-daily-new-scopes", type=int, help="new run/agent ids one key may create per day")
    cp.add_argument("--key-requests-per-minute", type=int, help="THROTTLE: per-key request rate")
    cp.add_argument("--approval-max-extension-usd", type=float, help="enable HOLD approvals, with this hard max")
    cp.add_argument("--warn-at-pct", type=int)
    cp.add_argument("--reasoning-effort", choices=["none", "minimal", "low", "medium", "high"])
    cp.add_argument("--reasoning-reserve-tokens", type=int)
    cp.add_argument("--with-key", action="store_true", help="also issue an API key")
    cp.add_argument("--mock", action="store_true",
                    help="provider_mode=mock: requests go to the built-in mock provider (free, no key; immutable)")
    ck = sub.add_parser("create-key")
    ck.add_argument("--project", required=True)
    ck.add_argument("--name", default="")
    us = sub.add_parser("usage")
    us.add_argument("--project", required=True)
    us.add_argument("--limit", type=int, default=20)
    kl = sub.add_parser("kill")
    kl.add_argument("--project", required=True)
    kl.add_argument("--scope", default="project", choices=["project", "key", "agent", "run"])
    kl.add_argument("--key", default="")
    kl.add_argument("--revive", action="store_true")
    kl.add_argument("--actor", default=os.getenv("USER") or "cli")
    rc = sub.add_parser("reconcile")
    rc.add_argument("--project")
    al = sub.add_parser("approvals")
    al.add_argument("--project", required=True)
    al.add_argument("--status")
    for name in ("approve", "reject"):
        d = sub.add_parser(name)
        d.add_argument("--id", required=True)
        d.add_argument("--actor", required=True)
        d.add_argument("--note")
        if name == "approve":
            d.add_argument("--amount-usd", type=float)
            d.add_argument("--ttl-s", type=int)
    co = sub.add_parser("create-operator")
    co.add_argument("--username", required=True)
    co.add_argument("--role", required=True, choices=["viewer", "operator", "admin"])
    co.add_argument("--display-name")
    co.add_argument("--actor", default=None)
    ee = sub.add_parser("evidence-export")
    ee.add_argument("--project", required=True)
    ee.add_argument("--out", required=True)
    ee.add_argument("--run")
    ee.add_argument("--actor", default=None)
    ev = sub.add_parser("evidence-verify")
    ev.add_argument("path")
    au = sub.add_parser("audit")
    au.add_argument("--project", required=True)
    au.add_argument("--limit", type=int, default=50)
    sub.add_parser("audit-verify", help="re-compute the audit log hash chain; exit 1 if it was tampered with")
    pu = sub.add_parser("purge", help="retention: delete old request traces and sent notifications (dry run "
                                      "unless --yes); the ledger, budgets, approvals and audit log are kept")
    pu.add_argument("--trace-days", type=int, help="delete request lifecycle traces older than this many days")
    pu.add_argument("--notification-days", type=int, help="delete delivered or failed notifications older than this")
    pu.add_argument("--yes", action="store_true", help="really delete (default: only count)")
    pu.add_argument("--actor", default=None)
    args = ap.parse_args(argv)

    if args.cmd == "check-config":
        from app.gateway.config import ConfigError, validate_settings
        try:
            st = validate_settings()
        except ConfigError as exc:
            print(exc)
            return 2
        for w in st.warnings:
            print(f"warning: {w}")
        print(f"Configuration OK (environment={st.environment}, upstream mode={st.execution_mode}, "
              f"database={'postgresql' if st.database_url.startswith('postgres') else 'sqlite'})")
        return 0
    if args.cmd == "migrate":
        if args.status:
            from alembic.script import ScriptDirectory
            from alembic.config import Config
            from sqlalchemy import inspect, text
            cfg = Config(str(db.BACKEND_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", str(db.BACKEND_DIR / "migrations"))
            head = ScriptDirectory.from_config(cfg).get_current_head()
            with db.get_engine().connect() as conn:
                cur = conn.execute(text("SELECT version_num FROM alembic_version")).scalar() \
                    if inspect(conn).has_table("alembic_version") else None
            print(json.dumps({"current": cur, "head": head, "up_to_date": cur == head}))
            return 0 if cur == head else 1
        db.migrate()
        print("Migrations applied.")
        return 0
    if args.cmd == "migrate-down":
        if not args.yes:
            print("Refusing to downgrade without --yes. Back up the database first (see docs/operations.md).")
            return 2
        db.downgrade(args.to)
        print(f"Schema downgraded to {args.to}.")
        return 0
    db.migrate()  # idempotent; keeps the CLI usable on a fresh database
    if args.cmd == "create-project":
        p = ledger.create_project(
            args.name, budget_micros=metering.micros(args.budget_usd), allowed_models=args.models,
            default_max_output_tokens=args.default_max_output_tokens, max_output_tokens=args.max_output_tokens,
            agent_budget_micros=metering.micros(args.agent_budget_usd),
            run_budget_micros=metering.micros(args.run_budget_usd), run_request_limit=args.run_request_limit,
            daily_budget_micros=metering.micros(args.daily_budget_usd),
            monthly_budget_micros=metering.micros(args.monthly_budget_usd),
            key_daily_budget_micros=metering.micros(args.key_daily_budget_usd),
            require_run_id=args.require_run_id or None, key_daily_new_scopes=args.key_daily_new_scopes,
            key_requests_per_minute=args.key_requests_per_minute,
            approval_max_extension_micros=metering.micros(args.approval_max_extension_usd),
            warn_at_pct=args.warn_at_pct, reasoning_effort=args.reasoning_effort,
            reasoning_reserve_tokens=args.reasoning_reserve_tokens,
            provider_mode="mock" if args.mock else "provider",
        )
        out: Dict[str, Any] = {"project": project_view(p)}
        if args.with_key:
            row, plaintext = ledger.create_api_key(p["id"], "cli")
            out["api_key"] = plaintext
            out["note"] = "Store this key now. It is not shown again."
        print(json.dumps(out, indent=2, default=str))
    elif args.cmd == "create-key":
        if not ledger.get_project(args.project):
            print("Project not found", file=sys.stderr)
            return 1
        row, plaintext = ledger.create_api_key(args.project, args.name)
        print(json.dumps({**row, "api_key": plaintext}, indent=2, default=str))
    elif args.cmd == "usage":
        print(json.dumps({
            "budgets": [budget_view(b) for b in ledger.list_budgets(args.project)],
            "requests": [request_view(r) for r in ledger.list_requests(args.project, limit=args.limit)],
        }, indent=2, default=str))
    elif args.cmd == "kill":
        b = ledger.set_budget(args.project, args.scope, args.key, status="active" if args.revive else "killed")
        if not b:
            print("Project not found", file=sys.stderr)
            return 1
        ledger.audit(args.project, cli_actor(args.actor), "budget.reactivated" if args.revive else "budget.killed", b["id"],
                     {"scope": f"{args.scope}:{args.key}", "via": "cli"})
        print(json.dumps(budget_view(b), indent=2, default=str))
    elif args.cmd == "reconcile":
        out = {"expired_reservations_charged": ledger.expire_stale()}
        if args.project:
            out["report"] = ledger.reconciliation_report(args.project)
        print(json.dumps(out, indent=2, default=str))
    elif args.cmd == "approvals":
        print(json.dumps([approval_view(a) for a in ledger.list_approvals(args.project, args.status)], indent=2, default=str))
    elif args.cmd in ("approve", "reject"):
        try:
            a = ledger.decide_approval(args.id, cli_actor(args.actor), args.cmd == "approve",
                                       metering.micros(getattr(args, "amount_usd", None)), getattr(args, "ttl_s", None),
                                       args.note)
        except ApprovalError as exc:
            print(f"{exc.code}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(approval_view(a), indent=2, default=str))
    elif args.cmd == "create-operator":
        import getpass
        password = os.getenv("DOW_NEW_OPERATOR_PASSWORD") or getpass.getpass("Password (12+ characters): ")
        try:
            o = operators_mod.create_operator(args.username, password, args.role, cli_actor(args.actor), args.display_name)
        except OperatorError as exc:
            print(f"{exc.code}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(o, indent=2, default=str))
    elif args.cmd == "evidence-export":
        from app.gateway import evidence
        who = cli_actor(args.actor)
        try:
            pkg = evidence.build_package(args.project, run_id=args.run, exported_by=who)
        except KeyError:
            print("Project not found", file=sys.stderr)
            return 1
        with open(args.out, "wb") as f:
            f.write(pkg["zip"])
        ledger.audit(args.project, who, "evidence.exported", None, {"manifest_sha256": pkg["manifest_sha256"],
                                                                    "via": "cli"})
        print(json.dumps({"path": args.out, "manifest_sha256": pkg["manifest_sha256"],
                          "counts": pkg["manifest"]["counts"], "note": evidence.INTEGRITY_NOTE}, indent=2))
    elif args.cmd == "evidence-verify":
        from app.gateway import evidence
        with open(args.path, "rb") as f:
            out = evidence.verify_package(f.read())
        print(json.dumps(out, indent=2))
        return 0 if out["ok"] else 1
    elif args.cmd == "audit":
        print(json.dumps(ledger.list_audit(args.project, args.limit), indent=2, default=str))
    elif args.cmd == "purge":
        if args.trace_days is None and args.notification_days is None:
            print("Nothing to do: give --trace-days and/or --notification-days")
            return 2
        for v in (args.trace_days, args.notification_days):
            if v is not None and v < 1:
                print("Ages must be at least 1 day")
                return 2
        out = ledger.purge(args.trace_days, args.notification_days, cli_actor(args.actor), dry_run=not args.yes)
        print(json.dumps(out, indent=2))
    elif args.cmd == "audit-verify":
        out = ledger.verify_audit_chain()
        print(json.dumps(out, indent=2))
        return 0 if out["ok"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
