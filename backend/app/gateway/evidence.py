"""Evidence and provenance (Phase 4.6).

Every result the product shows is labelled with where it came from:
  LIVE_PROVIDER  observed from a real, billing provider (execution_mode=live)
  MOCK_PROVIDER  observed from the mock provider (tests, benchmarks, the Attack Lab)
  DERIVED        computed by the gateway from observed values (costs from the price table, estimates,
                 reservation-based charges)
  SIMULATED      produced by the Digital Twin / a simulation, never observed
  UNVERIFIED     the upstream is neither a known live provider nor the mock, so the source is unknown

An evidence package is a deterministic zip of the records (canonical JSON: sorted keys, no whitespace,
ASCII, records in a fixed order, fixed zip timestamps) plus manifest.json with each file's SHA-256.
Hashes let anyone detect that a package was changed AFTER export. They do not prove that the records are
authentic or complete: whoever can write the database, or the package, can produce matching hashes.
"""
import hashlib
import io
import json
import os
import subprocess
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import and_, select

from app.gateway import GATEWAY_VERSION, metering
from app.gateway.db import (
    api_keys, approvals, audit_events, budgets, request_events, requests, reservations, run_predictions,
)
from app.gateway.ledger import ledger, utcnow

LABELS = ("LIVE_PROVIDER", "MOCK_PROVIDER", "DERIVED", "SIMULATED", "UNVERIFIED")
MODE_LABEL = {"live": "LIVE_PROVIDER", "mock": "MOCK_PROVIDER"}
FORMAT_VERSION = "dow-evidence/1"
INTEGRITY_NOTE = ("SHA-256 hashes let a reader detect changes made to this package after it was exported. They do "
                  "not prove the records are authentic or complete: anyone able to write the gateway database or "
                  "this package can produce matching hashes. Sign the manifest hash with your own key, or store "
                  "it somewhere append-only, if you need that.")
INSTANCE_ID = f"gwi_{uuid.uuid4().hex[:16]}"  # this gateway process


def _git_commit() -> str:
    # The image bakes DOW_GIT_COMMIT=unknown unless built with --build-arg; Render sets RENDER_GIT_COMMIT at runtime.
    for name in ("DOW_GIT_COMMIT", "RENDER_GIT_COMMIT"):
        env = os.getenv(name)
        if env and env != "unknown":
            return env[:64]
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent, capture_output=True,
                             text=True, timeout=2)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()[:64]
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


GIT_COMMIT = _git_commit()


def gateway_identity() -> Dict[str, str]:
    return {"version": GATEWAY_VERSION, "commit": GIT_COMMIT, "instance": INSTANCE_ID}


def provenance_of_mode(mode: Optional[str]) -> str:
    return MODE_LABEL.get(mode or "", "UNVERIFIED")


def usage_provenance(req: Dict[str, Any]) -> str:
    """Provider usage is observed (live or mock); anything estimated, reserved or corrected is derived."""
    if req.get("usage_source") == "provider":
        return provenance_of_mode(req.get("execution_mode"))
    if req.get("usage_source") in ("estimated", "reserved", "corrected"):
        return "DERIVED"
    return "UNVERIFIED" if req.get("usage_source") else "DERIVED"


def key_fingerprint(key_hash: Optional[str]) -> Optional[str]:
    """A stable, non-secret identifier of an API key: the first 16 hex chars of SHA-256(key)."""
    return key_hash[:16] if key_hash else None


def evidence_record(req: Dict[str, Any], key_hash: Optional[str] = None) -> Dict[str, Any]:
    """The evidence view of one request. Contains no prompt, completion or credential."""
    forwarded = req["decision"] == "ALLOW" and req["status"] != "blocked"
    if not forwarded:
        contacted: Optional[bool] = False
    elif req["status"] == "in_flight":
        contacted = None  # not known yet
    else:  # an unknown outcome (usage_source=reserved) is assumed to have reached the provider
        contacted = req.get("upstream_status") is not None or \
            req.get("usage_source") in ("provider", "estimated", "reserved", "corrected")
    pricing = req.get("pricing") or {}
    return {
        "request_id": req["id"],
        "created_at": req["created_at"], "completed_at": req.get("completed_at"),
        "gateway": {"version": req.get("gateway_version"), "commit": req.get("gateway_commit"),
                    "instance": req.get("gateway_instance")},
        "execution_mode": req.get("execution_mode"),
        "provenance": provenance_of_mode(req.get("execution_mode")),
        "project_id": req["project_id"],
        "api_key": {"id": req.get("api_key_id"), "fingerprint": key_fingerprint(key_hash)},
        "scope": {"run_id": req.get("run_id"), "parent_run_id": req.get("parent_run_id"), "agent_id": req.get("agent_id")},
        "decision": {"decision": req["decision"], "intervention": req.get("intervention"),
                     "reasons": req.get("reasons"), "approval_id": req.get("approval_id")},
        "reservation": {"reserved_micros": req.get("reserved_micros"), "est_input_tokens": req.get("est_input_tokens"),
                        "max_output_tokens": req.get("max_output_tokens")},
        "provider": {"forwarded": forwarded, "contacted": contacted, "upstream_status": req.get("upstream_status"),
                     "response_id": req.get("provider_response_id"), "requested_model": req.get("requested_model"),
                     "forwarded_model": req.get("model") if forwarded else None,
                     "served_model": req.get("provider_model"), "stream": req.get("stream")},
        "usage": {"source": req.get("usage_source"), "input_tokens": req.get("input_tokens"),
                  "output_tokens": req.get("output_tokens"), "provider_usage": req.get("provider_usage"),
                  "provenance": usage_provenance(req) if forwarded else None},
        "pricing": {"version": pricing.get("version"), "model": pricing.get("model"), "tier": pricing.get("tier"),
                    "input_per_1m": pricing.get("input_per_1m"), "output_per_1m": pricing.get("output_per_1m")},
        "cost": {"actual_micros": req.get("actual_micros"), "overage_micros": req.get("overage_micros"),
                 "provenance": "DERIVED"},
        "settlement": {"status": req["status"], "uncertainty": req.get("uncertainty")},
    }


# ---------------------------------------------------------------- deterministic serialization
def _default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    return str(o)


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=_default).encode()


def jsonl(rows: Iterable[Any]) -> bytes:
    return b"".join(canonical(r) + b"\n" for r in rows)


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _rows(conn, q) -> List[Dict[str, Any]]:
    return [dict(r) for r in conn.execute(q).mappings().all()]


def _norm_dt(v: Any) -> Any:
    """Datetimes normalised to UTC ISO strings so SQLite (naive) and Postgres (aware) export identically."""
    if isinstance(v, datetime):
        from datetime import timezone
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    return v


def _clean(rows: List[Dict[str, Any]], drop: Iterable[str] = ()) -> List[Dict[str, Any]]:
    drop = set(drop)
    return [{k: _norm_dt(v) for k, v in r.items() if k not in drop} for r in rows]


def build_package(project_id: str, *, since: Optional[datetime] = None, until: Optional[datetime] = None,
                  run_id: Optional[str] = None, exported_by: str = "unknown") -> Dict[str, Any]:
    """Collects a project's evidence and returns {"zip": bytes, "manifest": dict, "manifest_sha256": str}.
    The record files are a pure function of the database state and the filters; only manifest.json's
    `exported_at` / `exported_by` differ between two exports of the same data."""
    project = ledger.get_project(project_id)
    if not project:
        raise KeyError(project_id)
    conds = [requests.c.project_id == project_id]
    if since:
        conds.append(requests.c.created_at >= since)
    if until:
        conds.append(requests.c.created_at < until)
    if run_id:
        conds.append(requests.c.run_id == run_id)
    with ledger.engine.connect() as conn:
        reqs = _rows(conn, select(requests).where(and_(*conds)).order_by(requests.c.created_at, requests.c.id))
        ids = [r["id"] for r in reqs]
        key_hashes = {k["id"]: k["key_hash"] for k in _rows(conn, select(api_keys.c.id, api_keys.c.key_hash)
                                                              .where(api_keys.c.project_id == project_id))}
        events, rsv = [], []
        for i in range(0, len(ids), 500):  # chunked IN lists
            chunk = ids[i:i + 500]
            events += _rows(conn, select(request_events).where(request_events.c.request_id.in_(chunk)))
            rsv += _rows(conn, select(reservations).where(reservations.c.request_id.in_(chunk)))
        bud = _rows(conn, select(budgets).where(budgets.c.project_id == project_id))
        aud = _rows(conn, select(audit_events).where(audit_events.c.project_id == project_id))
        apr = _rows(conn, select(approvals).where(approvals.c.project_id == project_id))
        preds = _rows(conn, select(run_predictions).where(run_predictions.c.project_id == project_id))
    events.sort(key=lambda e: (e["request_id"], e["seq"]))
    rsv.sort(key=lambda r: (str(_norm_dt(r["created_at"])), r["id"]))
    bud.sort(key=lambda b: (b["scope_type"], b["scope_key"], b["period"], b["id"]))
    aud.sort(key=lambda a: (str(_norm_dt(a["created_at"])), a["id"]))
    apr.sort(key=lambda a: (str(_norm_dt(a["created_at"])), a["id"]))
    preds.sort(key=lambda p: (p["run_id"], p["id"]))
    records = _clean([evidence_record(r, key_hashes.get(r.get("api_key_id"))) for r in reqs])
    records = [{k: ({kk: _norm_dt(vv) for kk, vv in v.items()} if isinstance(v, dict) else v) for k, v in rec.items()}
               for rec in records]
    recon = ledger.reconciliation_report(project_id)
    recon.pop("generated_at", None)
    prov_counts: Dict[str, int] = {}
    for r in records:
        prov_counts[r["provenance"]] = prov_counts.get(r["provenance"], 0) + 1
    files = {
        "requests.jsonl": jsonl(records),
        "request_events.jsonl": jsonl(_clean(events, drop=("id",))),
        "reservations.jsonl": jsonl(_clean(rsv)),
        "budgets.jsonl": jsonl(_clean(bud, drop=("updated_at",))),
        "approvals.jsonl": jsonl(_clean(apr)),
        "audit.jsonl": jsonl(_clean(aud)),
        "run_predictions.jsonl": jsonl([{**p, "provenance": "SIMULATED"} for p in _clean(preds)]),
        "reconciliation.json": canonical(_clean([recon])[0]) + b"\n",
    }
    manifest = {
        "format": FORMAT_VERSION,
        "project_id": project_id,
        "filters": {"since": _norm_dt(since), "until": _norm_dt(until), "run_id": run_id},
        "exported_at": utcnow().isoformat(), "exported_by": str(exported_by),
        "exporter": gateway_identity(),
        "pricing_version": metering.pricing_version(),
        "counts": {"requests": len(records), "request_events": len(events), "audit_events": len(aud)},
        "provenance_counts": dict(sorted(prov_counts.items())),
        "provenance_labels": {
            "LIVE_PROVIDER": "observed from a real provider", "MOCK_PROVIDER": "observed from the mock provider",
            "DERIVED": "computed by the gateway (costs, estimates, reservation charges)",
            "SIMULATED": "Digital Twin predictions", "UNVERIFIED": "upstream of unknown kind"},
        "files": {name: {"sha256": sha256(data), "bytes": len(data)} for name, data in sorted(files.items())},
        "integrity_note": INTEGRITY_NOTE,
    }
    mbytes = json.dumps(manifest, sort_keys=True, indent=2, default=_default).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files) + ["manifest.json"]:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, files.get(name, mbytes))
    return {"zip": buf.getvalue(), "manifest": manifest, "manifest_sha256": sha256(mbytes)}


def verify_package(data: bytes) -> Dict[str, Any]:
    """Recomputes every file hash in a package against its manifest. Detects modification after export;
    it cannot detect records that were wrong or missing before export (see INTEGRITY_NOTE)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        manifest = json.loads(z.read("manifest.json"))
        names = set(z.namelist()) - {"manifest.json"}
        problems = []
        for name, meta in manifest.get("files", {}).items():
            if name not in names:
                problems.append(f"{name}: missing")
                continue
            if sha256(z.read(name)) != meta["sha256"]:
                problems.append(f"{name}: hash mismatch")
        problems += [f"{n}: not in manifest" for n in sorted(names - set(manifest.get("files", {})))]
        msha = sha256(z.read("manifest.json"))
    return {"ok": not problems, "problems": problems, "manifest_sha256": msha, "note": INTEGRITY_NOTE}
