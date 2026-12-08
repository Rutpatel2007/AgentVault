"""Stage E: the Security Lab page. Static checks that every section is wired to a real admin route (no dead
links, no placeholder sections), plus the global held-run queue the Human Approval section reads. The page itself
was exercised end to end in Chromium (all eight sections, every demonstration, decisions from the UI)."""
import re
import shutil
import subprocess

import pytest
from fastapi.routing import APIRoute

from app.gateway.lab import SCENARIOS
from app.main import create_app
from tests.test_gateway import ADMIN, gw, make_project  # noqa: F401
from tests.test_release_twin_fail_closed import MEDIUM, reg

H = {"Authorization": f"Bearer {ADMIN}"}
LAB = (__import__("pathlib").Path(__file__).resolve().parents[1] / "app/gateway/static/lab.html").read_text()
SCRIPT = LAB.split("<script>", 1)[1].split("</script>", 1)[0]
SECTIONS = ["monitor", "attacks", "failures", "approvals", "twin", "ledger", "evidence", "runaway", "notify"]


def _routes(app):
    out = []
    stack = list(app.routes)
    while stack:
        r = stack.pop()
        if isinstance(r, APIRoute):
            out.append((r.path, r.methods))
        sub = getattr(r, "original_router", None) or getattr(r, "routes", None)
        if sub is not None and not isinstance(r, APIRoute):
            stack.extend(getattr(sub, "routes", sub) if not isinstance(sub, list) else sub)
    return out


def test_all_sections_exist_and_are_in_the_navigation():
    tabs = re.search(r"const TABS = (\[.*?\]);", SCRIPT, re.S).group(1)
    assert re.findall(r'\["(\w+)",', tabs) == SECTIONS
    for s in SECTIONS:
        assert f'<section id="{s}"' in LAB
    loaders = re.search(r"\(\{monitor: .*?\}\[t\]\)", SCRIPT, re.S).group(0)
    assert all(f"{s}:" in loaders for s in SECTIONS)


def test_every_scenario_is_reachable_from_a_section():
    names = set(re.findall(r'data-names="([\w,]+)"', LAB))
    listed = {n for group in names for n in group.split(",")}
    kinds = {k for g in re.findall(r'data-kinds="([\w,]+)"', LAB) for k in g.split(",")}
    for s in SCENARIOS.values():
        assert s.name in listed or s.kind in kinds, s.name


def _called_paths(script):
    """Admin paths passed to api(...) or fetch(...): template literals (with ${...} parts) and plain strings."""
    out = set()
    for m in re.finditer(r'(?:api|fetch)\(\s*([`"])', script):
        q, i, buf, depth = m.group(1), m.end(), "", 0
        while i < len(script):
            c = script[i]
            if depth == 0 and c == q:
                break
            if q == "`" and script.startswith("${", i) and depth == 0:
                depth, buf, i = 1, buf + "\0", i + 2
                continue
            if depth:
                depth += {"{": 1, "}": -1}.get(c, 0)
            else:
                buf += c
            i += 1
        if buf.endswith("/") and script[i + 1:].lstrip().startswith("+"):  # "/admin/requests/" + id
            buf += "\0"
        path = buf.split("?")[0]
        if path.startswith("/admin/"):
            out.add(path)
    return out


def test_every_api_call_in_the_page_matches_a_route():
    routes = _routes(create_app())
    paths = _called_paths(SCRIPT)
    assert len(paths) >= 15, paths
    for p in paths:
        pattern = "[^/]+".join(re.escape(part) for part in p.split("\0"))
        ok = any(re.fullmatch(pattern, re.sub(r"\{[^}]+\}", "X", rp)) for rp, _ in routes)
        assert ok, f"{p!r} has no route"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_page_script_is_valid_javascript(tmp_path):
    f = tmp_path / "lab.js"
    f.write_text(SCRIPT)
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_global_held_run_queue_lists_and_clears(client, gw):
    p, key = make_project(twin_policy={"max_tokens": 80000, "min_quality": 80.0})
    assert reg(client, key, "job", MEDIUM).status_code == 409
    held = client.get("/admin/held-runs", headers=H).json()["held_runs"]
    assert [(h["project_id"], h["run_id"]) for h in held] == [(p["id"], "job")]
    assert held[0]["selection"]["held_reason"] and held[0]["plans"]
    r = client.post(f"/admin/projects/{p['id']}/runs/job/resolve", headers=H, json={"decision": "reject"})
    assert r.status_code == 200
    assert client.get("/admin/held-runs", headers=H).json()["held_runs"] == []
    twin = client.get(f"/admin/projects/{p['id']}/twin/job", headers=H).json()
    assert twin["status"] == "rejected" and twin["resolved_by"] == "bootstrap-admin"


def test_held_run_queue_needs_an_operator_session(client, gw):
    assert client.get("/admin/held-runs").status_code == 401
