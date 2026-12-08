"""Phase 4.6 tests: per-request evidence, provenance labels and the deterministic evidence package.
SQLite and (with DOW_TEST_POSTGRES_URL) Postgres."""
import hashlib
import io
import json
import zipfile

import httpx

from app.gateway import GATEWAY_VERSION, evidence, metering
from app.gateway.ledger import ledger
from app.gateway.upstream import Upstream, set_upstream
from tests.test_gateway import ADMIN, MODEL, chat, gw, login_as, make_project  # noqa: F401
from tools.mock_upstream import app as mock_app

H = {"Authorization": f"Bearer {ADMIN}"}
SECRET_PROMPT = "zebra-quokka-7731 private prompt text"


def _detail(client, rid):
    return client.get(f"/admin/requests/{rid}", headers=H).json()["evidence"]


def test_request_evidence_fields_and_provenance(client, gw):
    p, key = make_project()
    rid = chat(client, key, f"{SECRET_PROMPT} [mock:tokens=20]", headers={"X-DoW-Run": "r1", "X-DoW-Agent": "a1"},
               max_tokens=50).headers["X-DoW-Request-Id"]
    ev = _detail(client, rid)
    assert ev["provenance"] == "MOCK_PROVIDER" and ev["execution_mode"] == "mock"
    assert ev["usage"]["provenance"] == "MOCK_PROVIDER" and ev["cost"]["provenance"] == "DERIVED"
    assert ev["gateway"]["version"] == GATEWAY_VERSION and ev["gateway"]["instance"].startswith("gwi_")
    assert ev["api_key"]["fingerprint"] == hashlib.sha256(key.encode()).hexdigest()[:16]
    assert ev["scope"] == {"run_id": "r1", "parent_run_id": None, "agent_id": "a1"}
    assert ev["provider"]["contacted"] is True and ev["provider"]["response_id"].startswith("chatcmpl-mock")
    assert ev["provider"]["requested_model"] == ev["provider"]["forwarded_model"] == ev["provider"]["served_model"] == MODEL
    assert ev["pricing"]["version"] == metering.pricing_version() and ev["cost"]["actual_micros"] > 0
    assert ev["settlement"]["status"] == "completed" and ev["settlement"]["uncertainty"] is None
    text = json.dumps(ev, default=str)
    assert key not in text and SECRET_PROMPT not in text


def test_downgrade_shows_requested_vs_forwarded_model(client, gw):
    cheap = "gemini-2.5-flash-lite"
    p, key = make_project(budget_micros=metering.cost_micros(MODEL, 10, 300), allow_clamp=False,
                          downgrade_models={MODEL: cheap})
    r = chat(client, key, max_tokens=1000)
    assert r.status_code == 200
    ev = _detail(client, r.headers["X-DoW-Request-Id"])
    assert ev["provider"]["requested_model"] == MODEL and ev["provider"]["forwarded_model"] == cheap


def test_blocked_and_released_requests_never_contacted_the_provider(client, gw):
    p, key = make_project(allowed_models=["gemini-2.5-flash-lite"])
    chat(client, key)
    blocked = ledger.list_requests(p["id"])[0]
    ev = evidence.evidence_record(blocked)
    assert ev["provider"] == {**ev["provider"], "forwarded": False, "contacted": False} and ev["usage"]["provenance"] is None
    p2, key2 = make_project()
    gw.fail_connect = True
    ev = _detail(client, chat(client, key2).headers["X-DoW-Request-Id"])
    assert ev["provider"]["forwarded"] is True and ev["provider"]["contacted"] is False


def test_estimated_and_unverified_provenance(client, gw):
    p, key = make_project()
    ev = _detail(client, chat(client, key, "[mock:no_usage]").headers["X-DoW-Request-Id"])
    assert ev["usage"]["provenance"] == "DERIVED" and ev["settlement"]["uncertainty"]["basis"] == "reservation"
    set_upstream(Upstream("http://mock/v1", "k", 30, transport=httpx.ASGITransport(app=mock_app), mode="unverified"))
    ev = _detail(client, chat(client, key).headers["X-DoW-Request-Id"])
    assert ev["provenance"] == "UNVERIFIED" and ev["usage"]["provenance"] == "UNVERIFIED"


def _populate(client, key):
    chat(client, key, f"{SECRET_PROMPT} [mock:tokens=30]", headers={"X-DoW-Run": "job-1"})
    chat(client, key, "[mock:tokens=200] [mock:truncate]", stream=True, max_tokens=300, headers={"X-DoW-Run": "job-2"})
    r = client.post("/v1/dow/runs", json={"run_id": "job-3", "task": {"description": "summarise a report",
                                                                  "context_length": 2000, "complexity_level": "medium"}},
                headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text


def _files(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_package_is_deterministic_verifiable_and_tamper_evident(client, gw):
    p, key = make_project()
    _populate(client, key)
    a = evidence.build_package(p["id"], exported_by="t1")
    b = evidence.build_package(p["id"], exported_by="t2")
    fa, fb = _files(a["zip"]), _files(b["zip"])
    assert set(fa) == set(fb) and all(fa[n] == fb[n] for n in fa if n != "manifest.json")
    assert a["manifest"]["files"] == b["manifest"]["files"]
    assert evidence.verify_package(a["zip"])["ok"]
    # every file is canonical JSON(L), and no secret or prompt text is exported
    blob = b"".join(fa.values())
    assert key.encode() not in blob and SECRET_PROMPT.encode() not in blob
    reqs = [json.loads(line) for line in fa["requests.jsonl"].splitlines()]
    assert len(reqs) == 2 and {r["provenance"] for r in reqs} == {"MOCK_PROVIDER"}
    assert all(line == evidence.canonical(json.loads(line)) for line in fa["requests.jsonl"].splitlines())
    preds = [json.loads(line) for line in fa["run_predictions.jsonl"].splitlines()]
    assert preds and all(x["provenance"] == "SIMULATED" for x in preds)
    m = json.loads(fa["manifest.json"])
    assert "do not prove" in m["integrity_note"] and m["provenance_counts"] == {"MOCK_PROVIDER": 2}
    # tampering after export is detected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in fa.items():
            z.writestr(n, d.replace(b'"completed"', b'"COMPLETED"') if n == "requests.jsonl" else d)
        z.writestr("extra.txt", b"x")
    bad = evidence.verify_package(buf.getvalue())
    assert not bad["ok"] and "requests.jsonl: hash mismatch" in bad["problems"] and "extra.txt: not in manifest" in bad["problems"]


def test_package_changes_when_the_ledger_changes(client, gw):
    p, key = make_project()
    _populate(client, key)
    before = evidence.build_package(p["id"])["manifest"]["files"]
    chat(client, key)
    after = evidence.build_package(p["id"])["manifest"]["files"]
    assert before["requests.jsonl"]["sha256"] != after["requests.jsonl"]["sha256"]


def test_export_endpoint_roles_filter_and_audit(client, gw):
    p, key = make_project()
    _populate(client, key)
    assert client.get(f"/admin/projects/{p['id']}/evidence").status_code == 401
    viewer = login_as(client, "auditor", "viewer")
    r = client.get(f"/admin/projects/{p['id']}/evidence", params={"run_id": "job-1"}, headers=viewer)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    files = _files(r.content)
    assert hashlib.sha256(files["manifest.json"]).hexdigest() == r.headers["X-DoW-Manifest-SHA256"]
    assert len(files["requests.jsonl"].splitlines()) == 1
    e = ledger.list_audit(p["id"])[0]
    assert e["action"] == "evidence.exported" and e["actor"] == "auditor"
    assert e["details"]["manifest_sha256"] == r.headers["X-DoW-Manifest-SHA256"]
    assert client.get("/admin/projects/prj_nope/evidence", headers=H).status_code == 404


def test_cli_export_and_verify(client, gw, tmp_path, capsys):
    from app.gateway import cli
    p, key = make_project()
    _populate(client, key)
    out = tmp_path / "ev.zip"
    assert cli.main(["evidence-export", "--project", p["id"], "--out", str(out)]) == 0
    assert cli.main(["evidence-verify", str(out)]) == 0
    data = _files(out.read_bytes())
    data["budgets.jsonl"] += b"{}\n"
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        for n, d in data.items():
            z.writestr(n, d)
    assert cli.main(["evidence-verify", str(bad)]) == 1
