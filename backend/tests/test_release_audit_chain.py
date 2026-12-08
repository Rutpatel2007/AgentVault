"""The audit log is hash-chained: edits, deletions and reordering are detected."""
import threading

from fastapi.testclient import TestClient
from sqlalchemy import update

from app.gateway import audit_chain, db
from app.gateway.ledger import ledger
from tests.test_gateway import ADMIN, gw, make_project  # noqa: F401 (fixture)


def _write(n, pid=None):
    for i in range(n):
        ledger.audit(pid, "tester", "test_action", target=f"t{i}", details={"i": i, "f": 0.1, "nested": {"b": [1, 2]}})


def test_untouched_chain_verifies(gw):
    p, _ = make_project()
    _write(5, p["id"])
    out = ledger.verify_audit_chain()
    assert out["ok"] and out["checked"] >= 5 and out["head_seq"] == out["checked"]


def test_an_edited_event_is_detected(gw):
    _write(4)
    with db.get_engine().begin() as conn:
        conn.execute(update(db.audit_events).where(db.audit_events.c.seq == 2).values(actor="someone-else"))
    out = ledger.verify_audit_chain()
    assert not out["ok"] and out["broken_at"] == 2


def test_a_deleted_event_is_detected(gw):
    _write(4)
    with db.get_engine().begin() as conn:
        conn.execute(db.audit_events.delete().where(db.audit_events.c.seq == 3))
    out = ledger.verify_audit_chain()
    assert not out["ok"] and out["broken_at"] == 3


def test_removing_the_newest_events_is_detected_by_the_head(gw):
    _write(4)
    last = ledger.verify_audit_chain()["head_seq"]
    with db.get_engine().begin() as conn:
        conn.execute(db.audit_events.delete().where(db.audit_events.c.seq == last))
    out = ledger.verify_audit_chain()
    assert not out["ok"] and "head" in out["reason"]


def test_concurrent_writers_form_one_chain(gw):
    threads = [threading.Thread(target=_write, args=(5,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    out = ledger.verify_audit_chain()
    assert out["ok"] and out["checked"] >= 20


def test_keyed_chain_rejects_a_recomputed_unkeyed_chain(gw, monkeypatch):
    monkeypatch.setenv("DOW_AUDIT_HMAC_KEY", "k" * 32)
    _write(3)
    assert ledger.verify_audit_chain()["ok"] and ledger.verify_audit_chain()["keyed"]
    # an attacker without the key rewrites event 2 and recomputes plain SHA-256 hashes from there on
    with db.get_engine().begin() as conn:
        rows = sorted((dict(r) for r in conn.execute(db.audit_events.select()).mappings()), key=lambda r: r["seq"])
        prev = rows[0]["hash"]
        for r in rows[1:]:
            r["actor"] = "forged" if r["seq"] == 2 else r["actor"]
            h = audit_chain.entry_hash(prev, r["seq"], r, None)
            conn.execute(update(db.audit_events).where(db.audit_events.c.id == r["id"])
                         .values(actor=r["actor"], prev_hash=prev, hash=h))
            prev = h
        conn.execute(update(db.audit_head).values(hash=prev))
    assert not ledger.verify_audit_chain()["ok"]


def test_admin_endpoint_and_role(gw, monkeypatch):
    from app.main import app
    c = TestClient(app)
    _write(2)
    r = c.get("/admin/audit/verify", headers={"Authorization": f"Bearer {ADMIN}"})
    assert r.status_code == 200 and r.json()["ok"]
    assert c.get("/admin/audit/verify").status_code in (401, 403)
