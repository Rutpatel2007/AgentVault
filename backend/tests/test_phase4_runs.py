"""Phase 4.5 tests: run lineage, parent-run cost roll-up from persisted records, child caps and depth
limits. Mock provider; SQLite and (with DOW_TEST_POSTGRES_URL) Postgres."""
import threading
from datetime import timedelta

from app.gateway import metering
from app.gateway.ledger import MAX_RUN_DEPTH, ledger, utcnow
from tests.test_gateway import ADMIN, MODEL, chat, gw, make_project, project_budget  # noqa: F401
from tests.test_sdk_examples import _example, dow_for  # noqa: F401 (fixture)

H = {"Authorization": f"Bearer {ADMIN}"}


def run(r, parent=None, agent=None):
    h = {"X-DoW-Run": r}
    if parent:
        h["X-DoW-Parent-Run"] = parent
    if agent:
        h["X-DoW-Agent"] = agent
    return h


def flat(tree):
    yield tree
    for c in tree["children"]:
        yield from flat(c)


def test_research_agent_roll_up_from_persisted_records(gw, dow_for, client):
    """Acceptance (4.5): a parent research agent with 2 child runs through the gateway: child spend, parent
    spend, total, shared project/key limits, independent run limits and attribution, all from the database."""
    p, key = make_project(run_budget_micros=metering.micros(0.5))
    out = _example("research_agent").main(dow_for(key))
    s = out["summary"]
    reqs = ledger.list_requests(p["id"])
    total = sum(r["actual_micros"] for r in reqs)
    assert s["run_id"] == out["parent_run"] and len(s["children"]) == 2
    assert s["own"]["requests"] == 2 and set(s["own"]["by_agent"]) == {"planner", "writer"}
    for child in s["children"]:
        assert child["parent_run_id"] == out["parent_run"] and set(child["own"]["by_agent"]) == {"researcher"}
        mine = [r for r in reqs if r["run_id"] == child["run_id"]]
        assert child["own"]["spent_micros"] == sum(r["actual_micros"] for r in mine) > 0
        assert child["budget"]["limit_micros"] == metering.micros(0.5)  # its own, independent limit
        assert child["budget_matches_request_log"]
    assert s["children_spent_micros"] == sum(c["own"]["spent_micros"] for c in s["children"])
    assert s["subtree_spent_micros"] == s["own"]["spent_micros"] + s["children_spent_micros"] == total
    # the parent run budget is charged for the whole subtree; its request cap counts only its own requests
    assert s["budget"]["spent_micros"] == total and s["budget_matches_request_log"]
    assert s["budget"]["request_count"] == 2 and s["budget"]["child_count"] == 2
    # shared limits: the project and the key saw every request of the tree
    assert project_budget(p)["spent_micros"] == total
    key_row = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "key" and b["period"] == "total")
    assert key_row["spent_micros"] == total
    # the same roll-up is available to operators
    t = client.get(f"/admin/projects/{p['id']}/runs/{out['parent_run']}", headers=H).json()
    assert t["subtree_spent_usd"] == metering.usd(total)


def test_parent_budget_bounds_the_whole_subtree(client, gw):
    p, key = make_project()
    one = metering.cost_micros(MODEL, 10, 100)
    assert chat(client, key, "hi", headers=run("parent"), max_tokens=10).status_code == 200
    client.put(f"/admin/projects/{p['id']}/budgets", headers=H,
               json={"scope_type": "run", "scope_key": "parent", "limit_usd": metering.usd(4 * one)})
    statuses = [chat(client, key, "[mock:tokens=100]", headers=run(f"kid-{i}", "parent"), max_tokens=100).status_code
                for i in range(8)]
    assert 200 in statuses and statuses[-1] == 402  # each child is new and has no own limit: the parent stops them
    last = ledger.list_requests(p["id"])[0]
    assert last["decision"] == "BLOCK" and last["reasons"][0]["scope"]["key"] == "parent"
    pb = ledger.run_row(p["id"], "parent")
    assert pb["spent_micros"] + pb["reserved_micros"] <= pb["limit_micros"]
    assert ledger.run_tree(p["id"], "parent")["budget_matches_request_log"]


def test_lineage_is_fixed_and_applies_without_the_header(client, gw):
    p, key = make_project()
    assert chat(client, key, headers=run("child", "mom")).status_code == 200
    r = chat(client, key, headers=run("child", "dad"))
    assert r.status_code == 400 and r.json()["error"]["code"] == "run_parent_mismatch"
    assert r.json()["error"]["dow"]["suggested_action"]
    assert chat(client, key, headers=run("child")).status_code == 200  # header omitted: still charged to "mom"
    tree = ledger.run_tree(p["id"], "mom")
    assert tree["children"][0]["own"]["requests"] == 2 and tree["budget"]["spent_micros"] == tree["subtree_spent_micros"]
    assert chat(client, key, headers=run("solo")).status_code == 200
    assert chat(client, key, headers=run("solo", "mom")).json()["error"]["code"] == "run_parent_mismatch"  # no re-parenting
    assert chat(client, key, headers={"X-DoW-Parent-Run": "mom"}).json()["error"]["code"] == "parent_without_run"
    assert chat(client, key, headers=run("x", "x")).json()["error"]["code"] == "run_lineage_invalid"


def test_child_run_cap_stops_fan_out(client, gw):
    p, key = make_project(run_child_limit=2)
    codes = [chat(client, key, headers=run(f"c{i}", "planner")).status_code for i in range(3)]
    assert codes == [200, 200, 429]
    err = chat(client, key, headers=run("c9", "planner")).json()["error"]
    assert err["code"] == "run_child_limit_exceeded" and err["dow"]["observed"]["child_runs"] == 2
    assert chat(client, key, headers=run("c0", "planner")).status_code == 200  # existing children keep working
    client.put(f"/admin/projects/{p['id']}/budgets", headers=H, json={"scope_type": "run", "scope_key": "planner", "child_limit": 3})
    assert chat(client, key, headers=run("c3", "planner")).status_code == 200


def test_nesting_depth_is_limited(client, gw):
    _, key = make_project()
    parent = "lvl-0"
    assert chat(client, key, headers=run(parent)).status_code == 200
    for depth in range(1, MAX_RUN_DEPTH + 1):
        assert chat(client, key, headers=run(f"lvl-{depth}", parent)).status_code == 200
        parent = f"lvl-{depth}"
    r = chat(client, key, headers=run("too-deep", parent))
    assert r.status_code == 400 and r.json()["error"]["code"] == "run_lineage_invalid"


def test_release_and_expiry_keep_ancestors_consistent(client, gw):
    p, key = make_project()
    gw.fail_connect = True
    assert chat(client, key, headers=run("k1", "root")).status_code == 502  # released
    gw.fail_connect = False
    root = ledger.run_row(p["id"], "root")
    assert root["reserved_micros"] == 0 and root["spent_micros"] == 0 and root["request_count"] == 0
    from app.gateway.firewall import RequestScope, authorize
    body = {"model": MODEL, "max_tokens": 50, "messages": [{"role": "user", "content": "x"}]}
    a = authorize(ledger, ledger.authenticate(key), body, RequestScope(run_id="k2", parent_run_id="root"), False)
    assert ledger.run_row(p["id"], "root")["reserved_micros"] == a.reserved_micros
    assert ledger.expire_stale(now=utcnow() + timedelta(hours=1)) == 1
    root = ledger.run_row(p["id"], "root")
    assert root["reserved_micros"] == 0 and root["spent_micros"] == a.reserved_micros
    ledger.settle(a.reservation_id, 1234)  # late real settlement corrects every row, ancestors included
    assert ledger.run_row(p["id"], "root")["spent_micros"] == 1234
    assert ledger.run_tree(p["id"], "root")["budget_matches_request_log"] is False  # request row not updated by
    # a bare ledger.settle (the gateway updates both); the cross-check exposes exactly that kind of drift
    assert ledger.reconciliation_report(p["id"])["consistent"]


def test_concurrent_children_never_overspend_the_parent(client, gw):
    p, key = make_project()
    chat(client, key, headers=run("hub"), max_tokens=10)
    one = metering.cost_micros(MODEL, 30, 200)
    client.put(f"/admin/projects/{p['id']}/budgets", headers=H,
               json={"scope_type": "run", "scope_key": "hub", "limit_usd": metering.usd(5 * one)})
    results = []

    def worker(i):
        results.append(chat(client, key, "[mock:tokens=200]", headers=run(f"w{i}", "hub"), max_tokens=200).status_code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    hub = ledger.run_row(p["id"], "hub")
    assert hub["spent_micros"] <= hub["limit_micros"] and hub["reserved_micros"] == 0
    assert results.count(200) <= 5 and 402 in results
    assert ledger.run_tree(p["id"], "hub")["budget_matches_request_log"]


def test_run_summary_is_scoped_to_the_key_project(client, gw):
    _, key = make_project()
    _, other = make_project()
    chat(client, key, headers=run("mine"))
    assert client.get("/v1/dow/runs/mine", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    assert client.get("/v1/dow/runs/mine", headers={"Authorization": f"Bearer {other}"}).status_code == 404
    assert client.get("/v1/dow/runs/mine").status_code == 401


def test_killing_a_parent_run_stops_its_children(client, gw):
    p, key = make_project()
    assert chat(client, key, headers=run("kid", "boss")).status_code == 200
    client.put(f"/admin/projects/{p['id']}/budgets", headers=H, json={"scope_type": "run", "scope_key": "boss", "status": "killed"})
    r = chat(client, key, headers=run("kid"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "budget_killed"
