"""Tamper-evident audit log: every audit event is linked to the one before it by a hash chain.

Each event gets a sequence number and hash = H(previous hash, canonical encoding of the event). Changing, deleting
or reordering any chained event breaks every later hash, and `verify` reports the first sequence number where the
chain no longer holds.

H is SHA-256, or HMAC-SHA-256 keyed with DOW_AUDIT_HMAC_KEY (or DOW_AUDIT_HMAC_KEY_FILE) when that is set. Without
a key, someone with database write access could recompute the whole chain after an edit; keep the key outside the
database (a secret manager) and record the chain head (`head`) somewhere append-only to close that gap.

Events written before migration 0012 have no sequence number; they are reported as unchained, not as broken."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

GENESIS = "0" * 64
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ONE_MICRO = timedelta(microseconds=1)
FIELDS = ("id", "project_id", "actor", "action", "target", "details", "actor_id", "actor_role", "auth_method")


def _key() -> Optional[bytes]:
    from app.gateway.config import _secret
    k = _secret("DOW_AUDIT_HMAC_KEY")
    return k.encode("utf-8") if k else None


def _micros(dt: datetime) -> int:
    if dt.tzinfo is None:  # SQLite returns naive datetimes; the gateway always writes UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt - _EPOCH) // _ONE_MICRO



def canonical(seq: int, row: Dict[str, Any]) -> bytes:
    body = {f: row.get(f) for f in FIELDS}
    body["seq"] = seq
    body["created_at_us"] = _micros(row["created_at"])
    return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=True).encode("utf-8")


def entry_hash(prev_hash: str, seq: int, row: Dict[str, Any], key: Optional[bytes] = None) -> str:
    msg = prev_hash.encode("ascii") + b"\n" + canonical(seq, row)
    if key:
        return hmac.new(key, msg, hashlib.sha256).hexdigest()
    return hashlib.sha256(msg).hexdigest()


def verify(rows, head: Optional[Dict[str, Any]] = None, key: Optional[bytes] = None) -> Dict[str, Any]:
    """rows: every audit event, in any order. Returns ok, counts, the head, and the first broken seq if any."""
    chained = sorted((r for r in rows if r.get("seq") is not None), key=lambda r: r["seq"])
    unchained = sum(1 for r in rows if r.get("seq") is None)
    prev, expected_seq = GENESIS, 1
    for r in chained:
        if r["seq"] != expected_seq:
            return {"ok": False, "checked": expected_seq - 1, "unchained_legacy": unchained, "broken_at": expected_seq,
                    "reason": "an event is missing or out of order"}
        if r.get("prev_hash") != prev or entry_hash(prev, r["seq"], r, key) != r.get("hash"):
            return {"ok": False, "checked": expected_seq - 1, "unchained_legacy": unchained, "broken_at": r["seq"],
                    "reason": "an event was changed (its hash does not match its contents)"}
        prev, expected_seq = r["hash"], expected_seq + 1
    out = {"ok": True, "checked": len(chained), "unchained_legacy": unchained, "head_seq": len(chained),
           "head_hash": prev, "keyed": bool(key)}
    if head is not None and (head.get("seq") != len(chained) or head.get("hash") != prev):
        out.update(ok=False, broken_at=len(chained) + 1,
                   reason="the chain head does not match the last event: events were removed from the end")
    return out
