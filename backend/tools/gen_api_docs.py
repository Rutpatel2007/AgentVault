"""Generates docs/api-reference.md from the application's own OpenAPI schema, so the reference cannot drift from
the code. CI checks that the committed file is up to date (`python -m tools.gen_api_docs --check`).

  cd backend && python -m tools.gen_api_docs            # rewrite ../docs/api-reference.md
"""
import argparse
import os
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "docs" / "api-reference.md"
AUTH = {"/v1/": "API key (`Authorization: Bearer dow_sk_...`)", "/admin/login": "none (username + password)",
        "/admin/": "operator session (`Bearer dow_op_...`) or bootstrap token; role noted below",
        "/health": "none"}
GROUPS = [("Gateway (OpenAI-compatible)", "/v1/chat", "/v1/models"), ("Runs, approvals and usage (API key)", "/v1/dow"),
          ("Operator authentication", "/admin/login", "/admin/logout", "/admin/me", "/admin/operators"),
          ("Admin: projects, keys, budgets", "/admin/projects", "/admin/keys"),
          ("Admin: approvals, requests, reconciliation", "/admin/approvals", "/admin/requests", "/admin/reconcile",
           "/admin/monitor"),
          ("Security Lab", "/admin/lab"), ("Health", "/health")]


def _role(doc: str) -> str:
    return ""


def render() -> str:
    os.environ.setdefault("DOW_ENV", "development")
    os.environ["DOW_ENABLE_API_DOCS"] = "1"
    os.environ["DOW_ENABLE_LEGACY_API"] = "0"
    from app.gateway import config
    config.reset_settings()
    from app.main import create_app
    spec = create_app().openapi()
    paths = spec["paths"]
    lines = ["# API reference", "",
             f"Generated from the OpenAPI schema of Denial of Wallet {spec['info']['version']} by "
             "`backend/tools/gen_api_docs.py`. Do not edit by hand. A live, interactive version is served at `/docs` "
             "when `DOW_ENABLE_API_DOCS=1` (default in development).", "",
             "Errors from `/v1/*` use the OpenAI shape `{\"error\": {message, type, code, param, dow: {...}}}`; "
             "`error.dow` carries `code`, `reason`, `action`, `scope`, `observed`, `policy`, `suggested_action`, "
             "`request_id` and, for HOLD, `approval_id` (see [troubleshooting.md](troubleshooting.md)). Admin errors "
             "use `{\"detail\": ...}`. Every response carries `X-Request-Id` and the security headers listed in "
             "[security.md](security.md).", ""]
    seen = set()
    for title, *prefixes in GROUPS:
        rows = [(p, m, op) for p, ops in sorted(paths.items()) for m, op in ops.items()
                if any(p.startswith(x) for x in prefixes) and (p, m) not in seen]
        if not rows:
            continue
        auth = next((v for k, v in AUTH.items() if prefixes[0].startswith(k)), "")
        lines += [f"## {title}", "", f"Authentication: {auth}.", ""]
        for p, m, op in rows:
            seen.add((p, m))
            summary = (op.get("description") or op.get("summary") or "").strip()
            lines.append(f"### `{m.upper()} {p}`")
            lines.append("")
            if summary:
                lines.append(summary.replace("\n", " ").replace("  ", " "))
                lines.append("")
            params = [x for x in op.get("parameters", []) if x.get("in") in ("query", "path")]
            if params:
                lines.append("Parameters: " + ", ".join(f"`{x['name']}` ({x['in']})" for x in params))
                lines.append("")
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {}).get("schema")
            if body and "$ref" in body:
                name = body["$ref"].split("/")[-1]
                schema = spec["components"]["schemas"][name]
                fields = []
                for fname, f in schema.get("properties", {}).items():
                    typ = f.get("type") or "/".join(x.get("type", "?") for x in f.get("anyOf", []) if x.get("type") != "null") \
                        or ("enum" if "enum" in f else "object")
                    req = " (required)" if fname in schema.get("required", []) else ""
                    fields.append(f"`{fname}`: {typ}{req}")
                lines.append("Body: " + "; ".join(fields))
                lines.append("")
    rest = [(p, m) for p, ops in paths.items() for m in ops if (p, m) not in seen]
    if rest:
        lines += ["## Other", ""] + [f"- `{m.upper()} {p}`" for p, m in sorted(rest)] + [""]
    return "\n".join(lines).rstrip() + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="fail if docs/api-reference.md is out of date")
    args = ap.parse_args(argv)
    text = render()
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            print("docs/api-reference.md is out of date: run `cd backend && python -m tools.gen_api_docs`")
            return 1
        print("docs/api-reference.md is up to date")
        return 0
    OUT.write_text(text)
    print(f"Wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
