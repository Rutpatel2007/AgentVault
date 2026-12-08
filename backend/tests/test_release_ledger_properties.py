"""Property-based and race tests for the ledger (Stage B). Hypothesis generates random sequences of reserve /
settle / release / expire / duplicate-settle operations on a project with key, agent and run budgets, and after
every step checks the accounting invariants against the reservation table, which is the source of truth:

  I1  reserved_micros of every budget row == sum of HELD reservations that include it
  I2  spent_micros of every budget row    == sum of charged amounts of settled + expired reservations
  I3  a reservation is only ever granted if committed + amount <= limit (+ active extension) on every row
  I4  settling twice, or settling after expiry, never charges a reservation twice
  I5  request_count == reservations that were not released (a released request never reached the provider)
Then concurrent settle/expire races on the same reservation are checked to apply exactly once."""
import threading
from datetime import timedelta

from hypothesis import HealthCheck, given, settings, strategies as st

from app.gateway import db
from app.gateway.db import reservations
from app.gateway.ledger import Ledger, utcnow
from sqlalchemy import select

LIMIT = 50_000
OPS = st.lists(st.one_of(
    st.tuples(st.just("reserve"), st.integers(min_value=0, max_value=20_000), st.sampled_from(["a1", "a2"]),
              st.sampled_from(["r1", "r2", None])),
    st.tuples(st.just("settle"), st.integers(min_value=0, max_value=40), st.integers(min_value=0, max_value=30_000)),
    st.tuples(st.just("release"), st.integers(min_value=0, max_value=40)),
    st.tuples(st.just("expire"), st.integers(min_value=0, max_value=40)),
    st.tuples(st.just("resettle"), st.integers(min_value=0, max_value=40), st.integers(min_value=0, max_value=30_000)),
), min_size=1, max_size=30)


def _fresh(tmp_path_factory):
    path = tmp_path_factory.mktemp("prop") / "l.db"
    eng = db.make_engine(f"sqlite:///{path}")
    db.migrate(eng)
    return eng, Ledger(eng)


def _check(ledger, pid):
    with ledger.engine.connect() as conn:
        res = [dict(r) for r in conn.execute(select(reservations).where(reservations.c.project_id == pid)).mappings()]
    for b in ledger.list_budgets(pid):
        if b["period"] != "total":
            continue
        mine = [r for r in res if b["id"] in r["budget_ids"]]
        held = sum(r["amount_micros"] for r in mine if r["status"] == "held")
        charged = sum(r["actual_micros"] or 0 for r in mine if r["status"] in ("settled", "expired"))
        assert b["reserved_micros"] == held, (b, mine)  # I1
        assert b["spent_micros"] == charged, (b, mine)  # I2
        counted = [r for r in mine if r["status"] != "released" and b["id"] not in (r["rollup_ids"] or [])]
        assert b["request_count"] == len(counted)  # I5


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ops=OPS)
def test_ledger_invariants_hold_for_any_operation_sequence(tmp_path_factory, ops):
    eng, ledger = _fresh(tmp_path_factory)
    try:
        p = ledger.create_project("prop", budget_micros=LIMIT, agent_budget_micros=30_000, run_budget_micros=25_000)
        _, key = ledger.create_api_key(p["id"])
        auth = ledger.authenticate(key)
        made = []  # reservation ids in creation order
        for op in ops:
            if op[0] == "reserve":
                _, amount, agent, run = op
                rows = ledger.scope_budgets(p, "project", "") + ledger.scope_budgets(p, "key", auth.api_key_id) \
                    + ledger.scope_budgets(p, "agent", agent) + (ledger.scope_budgets(p, "run", run) if run else [])
                before = {r["id"]: Ledger.remaining(r) for r in rows if r["limit_micros"] is not None}
                res = ledger.reserve(p["id"], f"req{len(made)}", rows, amount, 600)
                if res.ok:
                    assert all(amount <= rem for rem in before.values())  # I3
                    made.append(res.reservation_id)
                else:
                    assert any(amount > rem for rem in before.values())  # refused only when something does not fit
            elif made:
                rid = made[op[1] % len(made)]
                if op[0] == "settle":
                    ledger.settle(rid, op[2])
                elif op[0] == "release":
                    ledger.release(rid)
                elif op[0] == "expire":
                    r = ledger.get_reservation(rid)
                    ledger.expire_stale(now=r["expires_at"] + timedelta(seconds=1), project_id=p["id"])
                else:  # resettle: a duplicate settlement must never charge twice (I4)
                    first = ledger.get_reservation(rid)
                    out = ledger.settle(rid, op[2])
                    after = ledger.get_reservation(rid)
                    if first["status"] in ("settled", "released"):
                        assert out.get("duplicate") and after["actual_micros"] == first["actual_micros"]
            _check(ledger, p["id"])
    finally:
        eng.dispose()


def _race(ledger, fns):
    barrier = threading.Barrier(len(fns))
    out = []

    def run(fn):
        barrier.wait()
        try:
            out.append(fn())
        except Exception as exc:  # noqa: BLE001
            out.append(exc)
    ts = [threading.Thread(target=run, args=(f,)) for f in fns]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out


def test_concurrent_settle_and_expire_apply_exactly_once(tmp_path_factory):
    eng, ledger = _fresh(tmp_path_factory)
    try:
        p = ledger.create_project("race", budget_micros=10**9)
        rows = ledger.scope_budgets(p, "project", "")
        for i in range(15):
            res = ledger.reserve(p["id"], f"q{i}", rows, 1000, 600)
            when = ledger.get_reservation(res.reservation_id)["expires_at"] + timedelta(seconds=1)
            _race(ledger, [lambda: ledger.settle(res.reservation_id, 400), lambda: ledger.settle(res.reservation_id, 400),
                           lambda: ledger.expire_stale(now=when, project_id=p["id"]), lambda: ledger.release(res.reservation_id)])
            _check(ledger, p["id"])
        b = next(x for x in ledger.list_budgets(p["id"]) if x["period"] == "total")
        assert b["reserved_micros"] == 0
    finally:
        eng.dispose()


def test_duplicate_client_requests_are_each_charged_once(tmp_path_factory):
    """A client retry is a second provider call and is billed as one; the same reservation is never charged twice."""
    eng, ledger = _fresh(tmp_path_factory)
    try:
        p = ledger.create_project("dup", budget_micros=10_000)
        rows = ledger.scope_budgets(p, "project", "")
        a = ledger.reserve(p["id"], "same-body-1", rows, 3000, 600)
        b = ledger.reserve(p["id"], "same-body-2", rows, 3000, 600)
        assert a.ok and b.ok and a.reservation_id != b.reservation_id
        for _ in range(3):
            ledger.settle(a.reservation_id, 2000)
            ledger.settle(b.reservation_id, 2000)
        assert next(x for x in ledger.list_budgets(p["id"]) if x["period"] == "total")["spent_micros"] == 4000
        _check(ledger, p["id"])
        assert utcnow()  # keep import used
    finally:
        eng.dispose()
