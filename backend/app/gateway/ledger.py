"""Persistent economic ledger: projects, API keys, hierarchical budgets and atomic reservations.

Reservation protocol (the core safety property):
  1. Before a provider call, the gateway reserves the request's worst-case cost on every budget
     in scope (project -> agent -> run). Each budget row is updated with a single conditional
     UPDATE ("... WHERE spent + reserved + amount <= limit"), all in one transaction, always in
     the same order. Concurrent requests therefore can never jointly overspend a budget, on
     Postgres or SQLite, without application-level locks.
  2. After the call, settle() moves the reservation into spent at the actual cost and frees the
     rest. A failed upstream call releases it (actual = 0).
  3. If the gateway dies mid-request, the reservation stays held until it expires; the
     reconciler then charges the full reserved amount (fail closed: unknown spend is assumed to
     be the worst case). A late settlement of an expired reservation applies only the difference.
"""
import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.gateway import audit_chain, db
from app.gateway.db import (
    api_keys, approvals, audit_events, audit_head, budgets, projects, request_events, requests, reservations, run_predictions,
)

KEY_PREFIX = "dow_sk_"
SCOPE_ORDER = {"project": 0, "key": 1, "agent": 2, "run": 3}
PERIODS = ("total", "day", "month", "minute")
PERIOD_ORDER = {p: i for i, p in enumerate(PERIODS)}
PERIOD_LABEL = {"total": "", "day": "daily ", "month": "monthly ", "minute": "per-minute "}


def window_start(period: str, now: datetime) -> Optional[datetime]:
    """Start of the fixed UTC window a 'day', 'month' or 'minute' budget is currently in."""
    if period == "day":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if period == "minute":
        return now.replace(second=0, microsecond=0)
    return None


def window_end(period: str, now: datetime) -> Optional[datetime]:
    """End (exclusive) of the window that contains `now`; None for lifetime budgets."""
    ws = window_start(period, now)
    if ws is None:
        return None
    if period == "day":
        return ws + timedelta(days=1)
    if period == "minute":
        return ws + timedelta(minutes=1)
    return (ws.replace(year=ws.year + 1, month=1) if ws.month == 12 else ws.replace(month=ws.month + 1))


def roll_values(ws: datetime, now: datetime) -> Dict[str, Any]:
    """Column values that open a new window: spend, request count, new-scope count and any
    operator extension reset; in-flight reservations carry over."""
    return dict(spent_micros=0, request_count=0, child_count=0, extension_micros=0, extension_expires_at=None,
                extension_approval_id=None, window_start=ws, updated_at=now)


def window_is_stale(row: Dict[str, Any], now: datetime) -> bool:
    ws = window_start(row.get("period") or "total", now)
    if ws is None:
        return False
    current = _aware(row.get("window_start"))
    return current is None or current < ws


POLICY_FIELDS = ("require_run_id", "key_daily_new_scopes", "key_requests_per_minute", "approval_max_extension_micros",
                 "approval_ttl_s", "warn_at_pct", "downgrade_models", "reasoning_effort", "reasoning_reserve_tokens",
                 "run_child_limit", "twin_policy")
HELD_PLAN = "(held: no admissible plan)"
MAX_RUN_DEPTH = 8  # ancestors a run may have (parent, grandparent, ...)
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high")


def validate_policy(p: Dict[str, Any]) -> None:
    for k in ("key_daily_new_scopes", "key_requests_per_minute", "reasoning_reserve_tokens",
              "approval_max_extension_micros", "run_child_limit"):
        if p.get(k) is not None and int(p[k]) < 0:
            raise ValueError(f"{k} must be non-negative")
    if p.get("approval_ttl_s") is not None and int(p["approval_ttl_s"]) <= 0:
        raise ValueError("approval_ttl_s must be positive")
    if p.get("warn_at_pct") is not None and not 1 <= int(p["warn_at_pct"]) <= 100:
        raise ValueError("warn_at_pct must be between 1 and 100")
    if p.get("reasoning_effort") is not None and p["reasoning_effort"] not in REASONING_EFFORTS:
        raise ValueError(f"reasoning_effort must be one of {', '.join(REASONING_EFFORTS)}")
    dm = p.get("downgrade_models")
    if dm is not None and (not isinstance(dm, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in dm.items())):
        raise ValueError("downgrade_models must map model names to model names")
    if p.get("twin_policy") is not None:
        from app.gateway.twin_link import validate_twin_policy
        try:
            validate_twin_policy(p["twin_policy"])
        except ValueError as exc:
            raise ValueError(f"twin_policy: {exc}") from None
    if p.get("default_max_output_tokens") and p.get("max_output_tokens") and \
            int(p["default_max_output_tokens"]) > int(p["max_output_tokens"]):
        raise ValueError("default_max_output_tokens cannot exceed max_output_tokens")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


LAST_USED_RESOLUTION = timedelta(seconds=60)


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _aware(ts: Optional[datetime]) -> Optional[datetime]:
    # SQLite returns naive datetimes; treat them as UTC.
    if ts is not None and ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts


class _Refused(Exception):
    pass


class ApprovalError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class AuthContext:
    project: Dict[str, Any]
    api_key_id: str


@dataclass
class ReserveResult:
    ok: bool
    reservation_id: Optional[str] = None
    failed_scope: Optional[Dict[str, Any]] = None
    reason: Optional[str] = None


class Ledger:
    def __init__(self, engine: Optional[Engine] = None):
        self._engine = engine

    @property
    def engine(self) -> Engine:
        return self._engine or db.get_engine()

    # ------------------------------------------------------------------ projects & keys
    def create_project(
        self,
        name: str,
        budget_micros: Optional[int] = None,
        allowed_models: Optional[List[str]] = None,
        default_max_output_tokens: int = 1024,
        max_output_tokens: int = 4096,
        allow_clamp: bool = True,
        min_output_tokens: int = 64,
        agent_budget_micros: Optional[int] = None,
        run_budget_micros: Optional[int] = None,
        run_request_limit: Optional[int] = None,
        daily_budget_micros: Optional[int] = None,
        monthly_budget_micros: Optional[int] = None,
        key_daily_budget_micros: Optional[int] = None,
        provider_mode: str = "provider",
        **policy: Any,
    ) -> Dict[str, Any]:
        if default_max_output_tokens <= 0 or max_output_tokens <= 0 or min_output_tokens <= 0:
            raise ValueError("Output token limits must be positive")
        if default_max_output_tokens > max_output_tokens:
            raise ValueError("default_max_output_tokens cannot exceed max_output_tokens")
        now = utcnow()
        row = {
            "id": new_id("prj"), "name": name, "status": "active",
            "allowed_models": allowed_models or None,
            "default_max_output_tokens": default_max_output_tokens,
            "max_output_tokens": max_output_tokens, "allow_clamp": allow_clamp,
            "min_output_tokens": min_output_tokens, "agent_budget_micros": agent_budget_micros,
            "run_budget_micros": run_budget_micros, "run_request_limit": run_request_limit,
            "key_daily_budget_micros": key_daily_budget_micros, "created_at": now,
            "require_run_id": False, "approval_ttl_s": 86400,
            "provider_mode": provider_mode,
        }
        if provider_mode not in ("provider", "mock"):
            raise ValueError("provider_mode must be 'provider' or 'mock'")
        unknown = set(policy) - set(POLICY_FIELDS)
        if unknown:
            raise ValueError(f"Unknown project setting(s): {', '.join(sorted(unknown))}")
        row.update({k: v for k, v in policy.items() if v is not None})
        validate_policy(row)
        with self.engine.begin() as conn:
            conn.execute(projects.insert().values(**row))
            conn.execute(budgets.insert().values(
                id=new_id("bdg"), project_id=row["id"], scope_type="project", scope_key="", period="total",
                limit_micros=budget_micros, created_at=now, updated_at=now,
            ))
            for period, limit in (("day", daily_budget_micros), ("month", monthly_budget_micros)):
                if limit is not None:
                    conn.execute(budgets.insert().values(
                        id=new_id("bdg"), project_id=row["id"], scope_type="project", scope_key="", period=period,
                        limit_micros=limit, window_start=window_start(period, now), created_at=now, updated_at=now,
                    ))
        return row

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(projects).where(projects.c.id == project_id)).mappings().first()
            return dict(r) if r else None

    def update_project(self, project_id: str, **fields) -> Optional[Dict[str, Any]]:
        allowed = {c.name for c in projects.columns} - {"id", "created_at", "provider_mode"}  # mode is immutable
        values = {k: v for k, v in fields.items() if k in allowed}
        current = self.get_project(project_id)
        if not current:
            return None
        validate_policy({**current, **values})
        if values:
            with self.engine.begin() as conn:
                conn.execute(update(projects).where(projects.c.id == project_id).values(**values))
        return self.get_project(project_id)

    def create_api_key(self, project_id: str, name: str = "") -> Tuple[Dict[str, Any], str]:
        """Returns (key row, plaintext). The plaintext is shown once and never stored."""
        plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
        row = {
            "id": new_id("key"), "project_id": project_id, "name": name,
            "key_prefix": plaintext[:14], "key_hash": hash_key(plaintext), "created_at": utcnow(),
        }
        with self.engine.begin() as conn:
            conn.execute(api_keys.insert().values(**row))
        public = {k: v for k, v in row.items() if k != "key_hash"}
        return public, plaintext

    def key_hash_of(self, key_id: Optional[str]) -> Optional[str]:
        if not key_id:
            return None
        with self.engine.connect() as conn:
            return conn.execute(select(api_keys.c.key_hash).where(api_keys.c.id == key_id)).scalar()

    def key_project(self, key_id: str) -> Optional[str]:
        with self.engine.connect() as conn:
            return conn.execute(select(api_keys.c.project_id).where(api_keys.c.id == key_id)).scalar()

    def revoke_api_key(self, key_id: str) -> bool:
        with self.engine.begin() as conn:
            res = conn.execute(update(api_keys).where(and_(api_keys.c.id == key_id, api_keys.c.revoked_at.is_(None)))
                               .values(revoked_at=utcnow()))
            return res.rowcount == 1

    def authenticate(self, plaintext: Optional[str]) -> Optional[AuthContext]:
        if not plaintext or not plaintext.startswith(KEY_PREFIX):
            return None
        digest = hash_key(plaintext)
        with self.engine.begin() as conn:
            key = conn.execute(select(api_keys).where(api_keys.c.key_hash == digest)).mappings().first()
            if not key or key["revoked_at"] is not None or not secrets.compare_digest(key["key_hash"], digest):
                return None
            proj = conn.execute(select(projects).where(projects.c.id == key["project_id"])).mappings().first()
            if not proj:
                return None
            now = utcnow()
            last = key["last_used_at"]
            if last is not None and last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            if last is None or now - last >= LAST_USED_RESOLUTION:
                # At most one write per key per minute: every request writing this row made all traffic on one key
                # queue behind a single row lock (measured with tools/load_test.py across 4 replicas).
                conn.execute(update(api_keys).where(and_(
                    api_keys.c.id == key["id"],
                    or_(api_keys.c.last_used_at.is_(None), api_keys.c.last_used_at < now - LAST_USED_RESOLUTION))
                ).values(last_used_at=now))
            return AuthContext(project=dict(proj), api_key_id=key["id"])

    # ------------------------------------------------------------------ budgets
    def ensure_budget(self, project: Dict[str, Any], scope_type: str, scope_key: str,
                      parent_key: Optional[str] = None, period: str = "total") -> Dict[str, Any]:
        """Returns the budget row for (scope, period), creating it with the project's defaults."""
        if scope_type not in SCOPE_ORDER:
            raise ValueError(f"Unknown budget scope '{scope_type}'")
        if period not in PERIODS:
            raise ValueError(f"Unknown budget period '{period}'")
        cond = and_(budgets.c.project_id == project["id"], budgets.c.scope_type == scope_type,
                    budgets.c.scope_key == scope_key, budgets.c.period == period)
        with self.engine.connect() as conn:
            row = conn.execute(select(budgets).where(cond)).mappings().first()
        if row:
            return dict(row)
        now = utcnow()
        limit = request_limit = None
        if period == "total" and scope_type == "agent":
            limit = project.get("agent_budget_micros")
        elif period == "total" and scope_type == "run":
            limit = project.get("run_budget_micros")
            request_limit = project.get("run_request_limit")
        elif period == "day" and scope_type == "key":
            limit = project.get("key_daily_budget_micros")
        elif period == "minute" and scope_type == "key":
            request_limit = project.get("key_requests_per_minute")
        try:
            with self.engine.begin() as conn:
                conn.execute(budgets.insert().values(
                    id=new_id("bdg"), project_id=project["id"], scope_type=scope_type, scope_key=scope_key,
                    period=period, window_start=window_start(period, now), parent_key=parent_key,
                    limit_micros=limit, request_limit=request_limit, created_at=now, updated_at=now,
                ))
        except IntegrityError:
            pass  # created concurrently by another request
        with self.engine.connect() as conn:
            return dict(conn.execute(select(budgets).where(cond)).mappings().one())

    def scope_budgets(self, project: Dict[str, Any], scope_type: str, scope_key: str,
                      parent_key: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every budget row (all periods) that applies to a scope. The lifetime ('total') row always
        exists; a key also gets a daily row when the project sets a default per-key daily limit."""
        rows = [self.ensure_budget(project, scope_type, scope_key, parent_key)]
        if scope_type == "key":
            if project.get("key_daily_budget_micros") is not None or project.get("key_daily_new_scopes") is not None:
                rows.append(self.ensure_budget(project, "key", scope_key, period="day"))
            if project.get("key_requests_per_minute") is not None:
                rows.append(self.ensure_budget(project, "key", scope_key, period="minute"))
        with self.engine.connect() as conn:
            extra = conn.execute(select(budgets).where(and_(
                budgets.c.project_id == project["id"], budgets.c.scope_type == scope_type,
                budgets.c.scope_key == scope_key, budgets.c.id.notin_([r["id"] for r in rows])))).mappings().all()
        return rows + [dict(r) for r in extra]

    def set_budget(self, project_id: str, scope_type: str, scope_key: str = "", period: str = "total",
                   **fields) -> Optional[Dict[str, Any]]:
        allowed = {"limit_micros", "request_limit", "status", "parent_key", "child_limit"}
        values = {k: v for k, v in fields.items() if k in allowed}
        project = self.get_project(project_id)
        if not project:
            return None
        row = self.ensure_budget(project, scope_type, scope_key, period=period)
        if values:
            values["updated_at"] = utcnow()
            with self.engine.begin() as conn:
                conn.execute(update(budgets).where(budgets.c.id == row["id"]).values(**values))
        if "status" in values and period == "total":
            # A kill switch applies to the whole scope, whatever windows it has.
            with self.engine.begin() as conn:
                conn.execute(update(budgets).where(and_(
                    budgets.c.project_id == project_id, budgets.c.scope_type == scope_type,
                    budgets.c.scope_key == scope_key)).values(status=values["status"], updated_at=values["updated_at"]))
        return self.get_budget(row["id"])

    def get_budget(self, budget_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(budgets).where(budgets.c.id == budget_id)).mappings().first()
            return dict(r) if r else None

    def get_budgets(self, budget_ids: Iterable[str]) -> List[Dict[str, Any]]:
        ids = list(budget_ids)
        if not ids:
            return []
        with self.engine.connect() as conn:
            rows = conn.execute(select(budgets).where(budgets.c.id.in_(ids))).mappings().all()
        by_id = {r["id"]: dict(r) for r in rows}
        return [by_id[i] for i in ids if i in by_id]

    def list_budgets(self, project_id: str) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(budgets).where(budgets.c.project_id == project_id)
                                .order_by(budgets.c.scope_type, budgets.c.scope_key)).mappings().all()
        return [dict(r) for r in rows]

    @staticmethod
    def effective_spent(row: Dict[str, Any], now: Optional[datetime] = None) -> int:
        """Spend counted against the row's current window (0 if its window has rolled over)."""
        return 0 if window_is_stale(row, now or utcnow()) else row["spent_micros"]

    @staticmethod
    def active_extension(row: Dict[str, Any], now: Optional[datetime] = None) -> int:
        """Operator-approved extension still in force on this row (0 once expired or the window rolled)."""
        now = now or utcnow()
        exp = _aware(row.get("extension_expires_at"))
        if not row.get("extension_micros") or exp is None or exp <= now or window_is_stale(row, now):
            return 0
        return int(row["extension_micros"])

    @staticmethod
    def effective_limit(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[int]:
        if row["limit_micros"] is None:
            return None
        return row["limit_micros"] + Ledger.active_extension(row, now)

    @staticmethod
    def remaining(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[int]:
        if row["limit_micros"] is None:
            return None
        return Ledger.effective_limit(row, now) - Ledger.effective_spent(row, now) - row["reserved_micros"]

    @staticmethod
    def headroom(rows: List[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[int]:
        """Smallest remaining money across budgets in scope, or None if none of them is capped."""
        now = now or utcnow()
        remaining = [Ledger.remaining(r, now) for r in rows if r["limit_micros"] is not None]
        return min(remaining) if remaining else None

    def scope_alive(self, project_id: str, budget_ids: List[str]) -> Tuple[bool, Optional[str]]:
        """Kill-switch check used mid-stream: is the project still active and no budget in scope killed?"""
        with self.engine.connect() as conn:
            status = conn.execute(select(projects.c.status).where(projects.c.id == project_id)).scalar()
            if status != "active":
                return False, f"Project is {status}"
            if budget_ids:
                killed = conn.execute(select(budgets.c.scope_type, budgets.c.scope_key, budgets.c.status).where(and_(
                    budgets.c.id.in_(budget_ids), budgets.c.status != "active"))).first()
                if killed:
                    label = "project" if killed[0] == "project" else f"{killed[0]} '{killed[1]}'"
                    return False, f"Budget for {label} was {killed[2]}"
        return True, None

    # ------------------------------------------------------------------ reservations
    def reserve(self, project_id: str, request_id: str, budget_rows: List[Dict[str, Any]],
                amount_micros: int, ttl_s: int, rollup_rows: Optional[List[Dict[str, Any]]] = None) -> ReserveResult:
        """Reserves `amount_micros` on every budget row atomically (all or none). `rollup_rows` (ancestor run
        budgets) are checked and charged for money only: the request does not count against their request cap."""
        if amount_micros < 0:
            raise ValueError("Reservation amount must be non-negative")
        rollup_ids = [r["id"] for r in (rollup_rows or []) if r["id"] not in {b["id"] for b in budget_rows}]
        rollup_set = set(rollup_ids)
        ordered = sorted(list(budget_rows) + [r for r in (rollup_rows or []) if r["id"] in rollup_set],
                         key=lambda r: (SCOPE_ORDER[r["scope_type"]], PERIOD_ORDER[r.get("period") or "total"], r["id"]))
        now = utcnow()
        failed: Optional[Dict[str, Any]] = None
        res_id = new_id("rsv")
        try:
            with self.engine.begin() as conn:
                for b in ordered:
                    ws = window_start(b.get("period") or "total", now)
                    if ws is not None:
                        # Start a new window: spend and request count reset; in-flight reservations carry over.
                        conn.execute(update(budgets).where(and_(
                            budgets.c.id == b["id"],
                            or_(budgets.c.window_start.is_(None), budgets.c.window_start < ws),
                        )).values(**roll_values(ws, now)))
                    extension = case((budgets.c.extension_expires_at > now, budgets.c.extension_micros), else_=0)
                    counted = b["id"] not in rollup_set
                    conds = [budgets.c.id == b["id"], budgets.c.status == "active",
                             or_(budgets.c.limit_micros.is_(None),
                                 budgets.c.spent_micros + budgets.c.reserved_micros + amount_micros
                                 <= budgets.c.limit_micros + extension)]
                    values = {"reserved_micros": budgets.c.reserved_micros + amount_micros, "updated_at": now}
                    if counted:
                        conds.append(or_(budgets.c.request_limit.is_(None),
                                         budgets.c.request_count + 1 <= budgets.c.request_limit))
                        values["request_count"] = budgets.c.request_count + 1
                    stmt = update(budgets).where(and_(*conds)).values(**values)
                    if conn.execute(stmt).rowcount != 1:
                        failed = b
                        raise _Refused()  # rolls back the updates already made in this transaction
                conn.execute(reservations.insert().values(
                    id=res_id, project_id=project_id, request_id=request_id,
                    # budget_ids keeps the lock order of every row (ancestors included) so settlement locks rows in
                    # the same order as reservation (no deadlocks); rollup_ids marks the money-only ones.
                    budget_ids=[b["id"] for b in ordered], rollup_ids=rollup_ids or None, amount_micros=amount_micros,
                    status="held", created_at=now, expires_at=now + timedelta(seconds=ttl_s),
                ))
        except _Refused:
            pass
        if failed is None:
            return ReserveResult(ok=True, reservation_id=res_id)
        current = self.get_budget(failed["id"]) or failed
        return ReserveResult(ok=False, failed_scope=current, reason=self.explain_refusal(current, amount_micros))

    @staticmethod
    def explain_refusal(b: Dict[str, Any], amount_micros: int) -> str:
        label = "project" if b["scope_type"] == "project" else f"{b['scope_type']} '{b['scope_key']}'"
        label = PERIOD_LABEL.get(b.get("period") or "total", "") + "budget for " + label
        if b["status"] != "active":
            return f"{label[0].upper() + label[1:]} is {b['status']}"
        if b["request_limit"] is not None and b["request_count"] + 1 > b["request_limit"]:
            return f"Request limit on {label} reached ({b['request_count']}/{b['request_limit']})"
        if b["limit_micros"] is not None:
            committed = Ledger.effective_spent(b) + b["reserved_micros"]
            ext = Ledger.active_extension(b)
            ext_txt = f" (incl. approved extension ${ext / 1e6:.6f})" if ext else ""
            return (f"{label[0].upper() + label[1:]} would be exceeded: committed ${committed / 1e6:.6f} + "
                    f"this request ${amount_micros / 1e6:.6f} > limit ${Ledger.effective_limit(b) / 1e6:.6f}{ext_txt}")
        return f"{label[0].upper() + label[1:]} refused the reservation"

    def _apply(self, conn: Connection, budget_ids: List[str], reserved_delta: int, spent_delta: int,
               count_delta: int = 0, rollup_ids: Optional[List[str]] = None) -> None:
        """Applies money deltas to the reservation's rows (and its ancestor run rows), and the request
        count delta to the counted rows only."""
        now = utcnow()
        money_only = set(rollup_ids or [])
        for bid in budget_ids:  # stored in lock order (the order reserve() locked them)
            if bid in money_only:
                conn.execute(update(budgets).where(budgets.c.id == bid).values(
                    reserved_micros=budgets.c.reserved_micros + reserved_delta,
                    spent_micros=budgets.c.spent_micros + spent_delta, updated_at=now))
                continue
            conn.execute(update(budgets).where(budgets.c.id == bid).values(
                reserved_micros=budgets.c.reserved_micros + reserved_delta,
                spent_micros=budgets.c.spent_micros + spent_delta,
                request_count=case((budgets.c.request_count + count_delta < 0, 0),
                                   else_=budgets.c.request_count + count_delta),
                updated_at=now,
            ))

    def settle(self, reservation_id: str, actual_micros: int, release: bool = False) -> Dict[str, Any]:
        """Reconciles a reservation with the actual cost. Idempotent: settling twice is a no-op.
        If the reservation already expired (and was charged in full), only the difference between
        the actual cost and the charged amount is applied."""
        if actual_micros < 0:
            raise ValueError("Actual cost must be non-negative")
        new_status = "released" if release else "settled"
        with self.engine.begin() as conn:
            r = conn.execute(select(reservations).where(reservations.c.id == reservation_id)).mappings().first()
            if not r:
                raise KeyError(f"Unknown reservation '{reservation_id}'")
            now = utcnow()
            if r["status"] == "held":
                claimed = conn.execute(update(reservations).where(and_(
                    reservations.c.id == reservation_id, reservations.c.status == "held"))
                    .values(status=new_status, actual_micros=actual_micros, settled_at=now)).rowcount
                if claimed == 1:
                    # A released request never reached the provider: give back its request slot too.
                    self._apply(conn, r["budget_ids"], -r["amount_micros"], actual_micros, -1 if release else 0,
                                rollup_ids=r["rollup_ids"])
                    return {"status": new_status, "reserved_micros": r["amount_micros"], "actual_micros": actual_micros,
                            "overage_micros": max(0, actual_micros - r["amount_micros"])}
                r = conn.execute(select(reservations).where(reservations.c.id == reservation_id)).mappings().first()
            if r["status"] == "expired":
                charged = r["actual_micros"] or 0
                claimed = conn.execute(update(reservations).where(and_(
                    reservations.c.id == reservation_id, reservations.c.status == "expired"))
                    .values(status="settled", actual_micros=actual_micros, settled_at=now)).rowcount
                if claimed == 1:
                    self._apply(conn, r["budget_ids"], 0, actual_micros - charged, rollup_ids=r["rollup_ids"])
                    return {"status": "settled_late", "reserved_micros": r["amount_micros"],
                            "actual_micros": actual_micros, "correction_micros": actual_micros - charged}
            return {"status": r["status"], "reserved_micros": r["amount_micros"],
                    "actual_micros": r["actual_micros"], "duplicate": True}

    def release(self, reservation_id: str) -> Dict[str, Any]:
        return self.settle(reservation_id, 0, release=True)

    def expire_stale(self, now: Optional[datetime] = None, project_id: Optional[str] = None) -> int:
        """Charges every held reservation past its expiry at its full reserved amount. `project_id` limits
        it to one project (the Security Lab uses this to simulate time passing on its own projects only)."""
        now = now or utcnow()
        conds = [reservations.c.status == "held", reservations.c.expires_at < now]
        if project_id:
            conds.append(reservations.c.project_id == project_id)
        with self.engine.connect() as conn:
            stale: Sequence[Any] = conn.execute(select(reservations.c.id).where(and_(*conds))).scalars().all()
        count = 0
        for rid in stale:
            with self.engine.begin() as conn:
                r = conn.execute(select(reservations).where(reservations.c.id == rid)).mappings().first()
                claimed = conn.execute(update(reservations).where(and_(
                    reservations.c.id == rid, reservations.c.status == "held"))
                    .values(status="expired", actual_micros=r["amount_micros"], settled_at=now)).rowcount
                if claimed == 1:
                    self._apply(conn, r["budget_ids"], -r["amount_micros"], r["amount_micros"], rollup_ids=r["rollup_ids"])
                    hit = conn.execute(update(requests).where(and_(
                        requests.c.id == r["request_id"], requests.c.status == "in_flight"))
                        .values(status="expired", actual_micros=r["amount_micros"], usage_source="reserved",
                                completed_at=now, uncertainty={
                                    "reason": "reservation_expired_unsettled", "basis": "reservation",
                                    "detail": "The gateway never settled this request (crash, hang or lost "
                                              "connection); the full reservation is charged until corrected."})
                    ).rowcount
                    if hit:
                        self._add_events(conn, r["request_id"], r["project_id"], [{"stage": "RECONCILIATION", "at": now,
                                         "data": {"kind": "expired_unsettled", "charged_micros": r["amount_micros"]}}])
                    count += 1
        if project_id is None:  # a simulated clock for one project must not expire other projects' approvals
            self.expire_approvals(now)
        return count

    def get_reservation(self, reservation_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(reservations).where(reservations.c.id == reservation_id)).mappings().first()
            return dict(r) if r else None

    # ------------------------------------------------------------------ scope creation limit
    def scope_exists(self, project_id: str, scope_type: str, scope_key: str) -> bool:
        with self.engine.connect() as conn:
            return conn.execute(select(budgets.c.id).where(and_(
                budgets.c.project_id == project_id, budgets.c.scope_type == scope_type,
                budgets.c.scope_key == scope_key, budgets.c.period == "total"))).first() is not None

    def claim_new_scope(self, project: Dict[str, Any], api_key_id: str, scope_type: str, scope_key: str,
                        parent_key: Optional[str] = None,
                        overrides: Optional[Dict[str, Any]] = None) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Creates the lifetime budget row of a NEW run/agent scope and counts it against the key's daily
        new-scope cap in the same transaction. Rotating run ids to get a fresh run budget each time is
        therefore bounded per key per day. A new child run is also counted against its parent run's
        child cap (budget child_limit, default project run_child_limit). Returns (ok, the refusing row:
        the key's day row, or the parent run's row)."""
        if self.scope_exists(project["id"], scope_type, scope_key):
            return True, None
        cap = project.get("key_daily_new_scopes")
        key_day = self.ensure_budget(project, "key", api_key_id, period="day")
        now = utcnow()
        ws = window_start("day", now)
        limit = case((budgets.c.child_limit.isnot(None), budgets.c.child_limit), else_=cap) if cap is not None \
            else budgets.c.child_limit
        defaults = {**self._new_scope_defaults(project, scope_type), **(overrides or {})}
        parent_row = None
        if scope_type == "run" and parent_key:
            parent_row = self.ensure_budget(project, "run", parent_key)
        refused_by: Optional[Dict[str, Any]] = None
        try:
            with self.engine.begin() as conn:
                conn.execute(update(budgets).where(and_(
                    budgets.c.id == key_day["id"],
                    or_(budgets.c.window_start.is_(None), budgets.c.window_start < ws),
                )).values(**roll_values(ws, now)))
                claimed = conn.execute(update(budgets).where(and_(
                    budgets.c.id == key_day["id"],
                    or_(limit.is_(None), budgets.c.child_count + 1 <= limit),
                )).values(child_count=budgets.c.child_count + 1, updated_at=now)).rowcount
                if claimed != 1:
                    refused_by = key_day
                    raise _Refused()
                if parent_row is not None:
                    run_cap = project.get("run_child_limit")
                    child_cap = case((budgets.c.child_limit.isnot(None), budgets.c.child_limit), else_=run_cap) \
                        if run_cap is not None else budgets.c.child_limit
                    if conn.execute(update(budgets).where(and_(
                            budgets.c.id == parent_row["id"],
                            or_(child_cap.is_(None), budgets.c.child_count + 1 <= child_cap),
                    )).values(child_count=budgets.c.child_count + 1, updated_at=now)).rowcount != 1:
                        refused_by = parent_row
                        raise _Refused()
                conn.execute(budgets.insert().values(
                    id=new_id("bdg"), project_id=project["id"], scope_type=scope_type, scope_key=scope_key,
                    period="total", parent_key=parent_key, created_at=now, updated_at=now, **defaults))
        except _Refused:
            if self.scope_exists(project["id"], scope_type, scope_key):
                return True, None  # another request created this same scope meanwhile: it is not new
            return False, self.get_budget(refused_by["id"])
        except IntegrityError:
            pass  # created concurrently by another request: not new, and our claim was rolled back
        return True, None

    @staticmethod
    def _new_scope_defaults(project: Dict[str, Any], scope_type: str) -> Dict[str, Any]:
        if scope_type == "agent":
            return {"limit_micros": project.get("agent_budget_micros")}
        if scope_type == "run":
            return {"limit_micros": project.get("run_budget_micros"), "request_limit": project.get("run_request_limit")}
        return {}

    # ------------------------------------------------------------------ run lineage and roll-up (Phase 4.5)
    def run_row(self, project_id: str, run_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(budgets).where(and_(
                budgets.c.project_id == project_id, budgets.c.scope_type == "run",
                budgets.c.scope_key == run_id, budgets.c.period == "total"))).mappings().first()
        return dict(r) if r else None

    def run_ancestors(self, project_id: str, run_id: str) -> List[Dict[str, Any]]:
        """The persisted ancestor run budget rows of a run (parent first). The lineage is fixed when the
        run is created, so a request cannot escape its parent's budget by omitting X-DoW-Parent-Run.
        Raises ValueError on a cycle or more than MAX_RUN_DEPTH ancestors."""
        out: List[Dict[str, Any]] = []
        seen = {run_id}
        row = self.run_row(project_id, run_id)
        parent = row and row["parent_key"]
        while parent:
            if parent in seen:
                raise ValueError(f"run lineage of '{run_id}' has a cycle at '{parent}'")
            if len(out) >= MAX_RUN_DEPTH:
                raise ValueError(f"run '{run_id}' is nested more than {MAX_RUN_DEPTH} levels deep")
            seen.add(parent)
            prow = self.run_row(project_id, parent)
            if not prow:
                break
            out.append(prow)
            parent = prow["parent_key"]
        return out

    def run_tree(self, project_id: str, run_id: str) -> Optional[Dict[str, Any]]:
        """Cost roll-up of a run and its descendants, computed from the persisted request log (not from
        budget counters), with the run budget's own counter alongside as a cross-check."""
        root = self.run_row(project_id, run_id)
        if not root:
            return None
        rows = {run_id: root}
        frontier = [run_id]
        for _ in range(MAX_RUN_DEPTH + 1):
            if not frontier:
                break
            with self.engine.connect() as conn:
                kids = conn.execute(select(budgets).where(and_(
                    budgets.c.project_id == project_id, budgets.c.scope_type == "run", budgets.c.period == "total",
                    budgets.c.parent_key.in_(frontier)))).mappings().all()
            frontier = [k["scope_key"] for k in kids if k["scope_key"] not in rows]
            rows.update({k["scope_key"]: dict(k) for k in kids})
        with self.engine.connect() as conn:
            agg = conn.execute(select(
                requests.c.run_id, requests.c.agent_id, requests.c.decision, func.count(),
                func.coalesce(func.sum(requests.c.actual_micros), 0), func.coalesce(func.sum(requests.c.reserved_micros), 0),
                func.sum(case((requests.c.status == "in_flight", 1), else_=0)))
                .where(and_(requests.c.project_id == project_id, requests.c.run_id.in_(list(rows))))
                .group_by(requests.c.run_id, requests.c.agent_id, requests.c.decision)).all()
        own: Dict[str, Dict[str, Any]] = {r: {"spent_micros": 0, "requests": 0, "blocked": 0, "in_flight": 0,
                                              "by_agent": {}} for r in rows}
        for rid, agent, decision, n, actual, _reserved, in_flight in agg:
            o = own[rid]
            if decision == "ALLOW":
                o["requests"] += n
                o["spent_micros"] += int(actual)
                o["in_flight"] += int(in_flight or 0)
                a = o["by_agent"].setdefault(agent or "(none)", {"spent_micros": 0, "requests": 0})
                a["spent_micros"] += int(actual)
                a["requests"] += n
            else:
                o["blocked"] += n

        def node(rid: str) -> Dict[str, Any]:
            b = rows[rid]
            children = [node(k) for k, v in sorted(rows.items()) if v["parent_key"] == rid and k != rid]
            subtotal = own[rid]["spent_micros"] + sum(c["subtree_spent_micros"] for c in children)
            return {"run_id": rid, "parent_run_id": b["parent_key"], "own": own[rid],
                    "children_spent_micros": subtotal - own[rid]["spent_micros"], "subtree_spent_micros": subtotal,
                    "subtree_requests": own[rid]["requests"] + sum(c["subtree_requests"] for c in children),
                    "budget": {"limit_micros": b["limit_micros"], "spent_micros": b["spent_micros"],
                               "reserved_micros": b["reserved_micros"], "request_limit": b["request_limit"],
                               "request_count": b["request_count"], "child_count": b["child_count"],
                               "child_limit": b["child_limit"], "status": b["status"]},
                    # The run budget is charged for its own and all descendant requests, so its counter must
                    # equal the subtree total from the request log once nothing is in flight.
                    "budget_matches_request_log": b["spent_micros"] == subtotal,
                    "children": children}
        return node(run_id)

    # ------------------------------------------------------------------ approvals (HOLD)
    def raise_approval(self, project: Dict[str, Any], budget_row: Dict[str, Any], amount_micros: int,
                       request_id: str, api_key_id: Optional[str], reason: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Opens (or joins) the pending approval request for a budget that refused a request. One
        pending approval per budget window: duplicates only increase its blocked_requests count."""
        max_ext = project.get("approval_max_extension_micros")
        if max_ext is None or budget_row.get("limit_micros") is None:
            return None
        now = utcnow()
        period = budget_row.get("period") or "total"
        ws = window_start(period, now)
        dedupe = f"{budget_row['id']}:{ws.isoformat() if ws else 'total'}"
        committed = self.effective_spent(budget_row, now) + budget_row["reserved_micros"]
        shortfall = committed + amount_micros - (self.effective_limit(budget_row, now) or 0)
        expires = now + timedelta(seconds=int(project.get("approval_ttl_s") or 86400))
        we = window_end(period, now)
        if we is not None:
            expires = min(expires, we)
        row = {
            "id": new_id("apr"), "project_id": project["id"], "budget_id": budget_row["id"],
            "scope_type": budget_row["scope_type"], "scope_key": budget_row["scope_key"], "period": period,
            "window_start": ws, "dedupe_key": dedupe, "status": "pending", "reason": reason,
            "requested_by_key_id": api_key_id, "trigger_request_id": request_id,
            "spent_micros": self.effective_spent(budget_row, now), "limit_micros": budget_row["limit_micros"],
            "suggested_micros": int(min(max_ext, max(shortfall, amount_micros))), "blocked_requests": 1,
            "created_at": now, "expires_at": expires,
        }
        try:
            with self.engine.begin() as conn:
                conn.execute(approvals.insert().values(**row))
                self._audit(conn, project["id"], "automated", "approval.requested", row["id"],
                            {"budget_id": budget_row["id"], "scope": f"{row['scope_type']}:{row['scope_key']}",
                             "period": period, "suggested_micros": row["suggested_micros"], "request_id": request_id})
            return row
        except IntegrityError:
            with self.engine.begin() as conn:
                conn.execute(update(approvals).where(approvals.c.dedupe_key == dedupe)
                             .values(blocked_requests=approvals.c.blocked_requests + 1))
                r = conn.execute(select(approvals).where(approvals.c.dedupe_key == dedupe)).mappings().first()
            return dict(r) if r else None

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(approvals).where(approvals.c.id == approval_id)).mappings().first()
            return dict(r) if r else None

    def list_approvals(self, project_id: str, status: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        q = select(approvals).where(approvals.c.project_id == project_id)
        if status:
            q = q.where(approvals.c.status == status)
        with self.engine.connect() as conn:
            rows = conn.execute(q.order_by(approvals.c.created_at.desc()).limit(limit)).mappings().all()
        return [dict(r) for r in rows]

    def decide_approval(self, approval_id: str, actor: str, approve: bool, amount_micros: Optional[int] = None,
                        ttl_s: Optional[int] = None, note: Optional[str] = None) -> Dict[str, Any]:
        """Approves (granting a temporary extension on exactly one budget row) or rejects a pending
        approval. Raises ApprovalError with a code when the decision is not allowed."""
        if not actor or not actor.strip():
            raise ApprovalError("actor_required", "An operator identity is required to decide an approval")
        now = utcnow()
        expired_error: Optional[ApprovalError] = None
        with self.engine.begin() as conn:
            a = conn.execute(select(approvals).where(approvals.c.id == approval_id)).mappings().first()
            if not a:
                raise ApprovalError("not_found", "Approval not found")
            if a["status"] != "pending":
                raise ApprovalError("not_pending", f"Approval is already {a['status']}; it cannot be decided again")
            project = conn.execute(select(projects).where(projects.c.id == a["project_id"])).mappings().first()
            b = conn.execute(select(budgets).where(budgets.c.id == a["budget_id"])).mappings().first()
            ws_now = window_start(a["period"], now)
            window_moved = ws_now is not None and _aware(a["window_start"]) != ws_now
            if _aware(a["expires_at"]) <= now or window_moved:
                n = conn.execute(update(approvals).where(and_(approvals.c.id == approval_id, approvals.c.status == "pending"))
                                 .values(status="expired", dedupe_key=None, decided_at=now)).rowcount
                if n:
                    self._audit(conn, a["project_id"], actor, "approval.expired", approval_id,
                                {"why": "budget window ended" if window_moved else "approval request expired"})
                expired_error = ApprovalError("expired", "Approval request has expired; a new blocked request will "
                                                         "raise a new one")
            elif not approve:
                n = conn.execute(update(approvals).where(and_(approvals.c.id == approval_id, approvals.c.status == "pending"))
                                 .values(status="rejected", dedupe_key=None, decided_by=actor, decision_note=note,
                                         decided_at=now)).rowcount
                if n != 1:
                    raise ApprovalError("not_pending", "Approval was decided concurrently")
                self._audit(conn, a["project_id"], actor, "approval.rejected", approval_id, {"note": note})
            if expired_error is None and not approve:
                return {**dict(a), "status": "rejected", "decided_by": actor, "decided_at": now, "dedupe_key": None}
        if expired_error is not None:
            raise expired_error  # raised after commit so the expiry is recorded
        with self.engine.begin() as conn:
            b = conn.execute(select(budgets).where(budgets.c.id == a["budget_id"])).mappings().first()
            max_ext = project["approval_max_extension_micros"] if project else None
            amount = int(amount_micros if amount_micros is not None else a["suggested_micros"])
            if max_ext is None:
                raise ApprovalError("approvals_disabled", "Project has no approval_max_extension_usd configured")
            if amount <= 0:
                raise ApprovalError("invalid_amount", "Extension amount must be positive")
            active = self.active_extension(dict(b), now)
            if active + amount > max_ext:
                raise ApprovalError("above_hard_max", (
                    f"Extension ${amount / 1e6:.6f} (+ ${active / 1e6:.6f} already active) exceeds the project's "
                    f"hard maximum of ${max_ext / 1e6:.6f}"))
            ttl = int(ttl_s if ttl_s is not None else (project["approval_ttl_s"] or 86400))
            grant_expires = now + timedelta(seconds=max(1, ttl))
            we = window_end(a["period"], now)
            if we is not None:
                grant_expires = min(grant_expires, we)
            if active:
                grant_expires = min(grant_expires, _aware(b["extension_expires_at"]))
            claimed = conn.execute(update(approvals).where(and_(
                approvals.c.id == approval_id, approvals.c.status == "pending")).values(
                status="approved", dedupe_key=None, granted_micros=amount, grant_expires_at=grant_expires,
                decided_by=actor, decision_note=note, decided_at=now)).rowcount
            if claimed != 1:
                raise ApprovalError("not_pending", "Approval was decided concurrently")
            # Optimistic check: the extension must not have changed since it was read (hard max holds).
            moved = conn.execute(update(budgets).where(and_(
                budgets.c.id == a["budget_id"], budgets.c.extension_micros == b["extension_micros"])).values(
                extension_micros=active + amount, extension_expires_at=grant_expires,
                extension_approval_id=approval_id, updated_at=now)).rowcount
            if moved != 1:
                raise ApprovalError("conflict", "The budget's extension changed concurrently; retry the approval")
            self._audit(conn, a["project_id"], actor, "approval.approved", approval_id, {
                "budget_id": a["budget_id"], "scope": f"{a['scope_type']}:{a['scope_key']}", "period": a["period"],
                "granted_micros": amount, "grant_expires_at": grant_expires.isoformat(), "note": note})
        return self.get_approval(approval_id)

    def expire_approvals(self, now: Optional[datetime] = None) -> int:
        now = now or utcnow()
        with self.engine.begin() as conn:
            ids = conn.execute(select(approvals.c.id, approvals.c.project_id).where(and_(
                approvals.c.status == "pending", approvals.c.expires_at <= now))).all()
            for aid, pid in ids:
                n = conn.execute(update(approvals).where(and_(approvals.c.id == aid, approvals.c.status == "pending"))
                                 .values(status="expired", dedupe_key=None, decided_at=now)).rowcount
                if n:
                    self._audit(conn, pid, "automated", "approval.expired", aid, {"why": "approval request expired"})
        return len(ids)

    # ------------------------------------------------------------------ reconciliation
    def reconciliation_report(self, project_id: str) -> Dict[str, Any]:
        """Cross-checks the ledger against the request log for one project. Every number is read from
        the database; `consistent` is true when the lifetime project budget equals the sum of every
        settled, released and expired reservation (the invariant the reservation protocol guarantees)."""
        now = utcnow()
        with self.engine.connect() as conn:
            res = conn.execute(select(reservations.c.status, func.count(), func.coalesce(func.sum(reservations.c.amount_micros), 0),
                                      func.coalesce(func.sum(reservations.c.actual_micros), 0))
                               .where(reservations.c.project_id == project_id).group_by(reservations.c.status)).all()
            overdue = conn.execute(select(func.count()).where(and_(
                reservations.c.project_id == project_id, reservations.c.status == "held",
                reservations.c.expires_at < now))).scalar()
            total_row = conn.execute(select(budgets).where(and_(
                budgets.c.project_id == project_id, budgets.c.scope_type == "project", budgets.c.scope_key == "",
                budgets.c.period == "total"))).mappings().first()
            req = conn.execute(select(requests.c.status, requests.c.usage_source, func.count(),
                                      func.coalesce(func.sum(requests.c.actual_micros), 0),
                                      func.coalesce(func.sum(requests.c.overage_micros), 0))
                               .where(requests.c.project_id == project_id)
                               .group_by(requests.c.status, requests.c.usage_source)).all()
            versions: Sequence[Any] = conn.execute(select(requests.c.pricing).where(and_(
                requests.c.project_id == project_id, requests.c.pricing.isnot(None)))
                .order_by(requests.c.created_at.desc()).limit(5000)).scalars().all()
        by_status = {s: {"count": c, "reserved_micros": int(amt), "charged_micros": int(act)} for s, c, amt, act in res}
        charged = sum(v["charged_micros"] for k, v in by_status.items() if k in ("settled", "released", "expired"))
        held = by_status.get("held", {"count": 0, "reserved_micros": 0})
        req_rows = [{"status": s, "usage_source": u, "count": c, "actual_micros": int(a), "overage_micros": int(o)}
                    for s, u, c, a, o in req]
        spent = int(total_row["spent_micros"]) if total_row else 0
        reserved = int(total_row["reserved_micros"]) if total_row else 0
        return {
            "project_id": project_id, "generated_at": now,
            "project_spent_micros": spent, "project_reserved_micros": reserved,
            "reservations_charged_micros": charged, "held_reservations": held["count"],
            "held_reserved_micros": held["reserved_micros"], "held_past_expiry": int(overdue or 0),
            "consistent": spent == charged and reserved == held["reserved_micros"],
            "reservations_by_status": by_status, "requests": req_rows,
            "overage_micros": sum(r["overage_micros"] for r in req_rows),
            "estimated_usage_requests": sum(r["count"] for r in req_rows if r["usage_source"] in ("estimated", "reserved")),
            "pricing_versions": sorted({(v or {}).get("version") for v in versions if isinstance(v, dict)} - {None}),
        }

    # ------------------------------------------------------------------ Digital Twin run predictions
    def register_run(self, project: Dict[str, Any], api_key_id: str, run_id: str, task: Dict[str, Any],
                     sel: Dict[str, Any], limits: Optional[Dict[str, int]], margin: Optional[float] = None) -> Dict[str, Any]:
        """Stores the twin's plans for a NEW run. The run's budget row is created in the same step as the scope
        claim, already carrying the enforced limits, or status "held" (limit $0) when no plan was admissible, so
        no request can slip in under the project defaults first. Raises ValueError if the run already exists or
        the key's new-scope cap is used."""
        if self.scope_exists(project["id"], "run", run_id):
            raise ValueError(f"Run '{run_id}' already exists; register a run before its first request")
        held = bool(sel.get("held"))
        overrides: Dict[str, Any] = {}
        if held:
            overrides = {"status": "held", "limit_micros": 0}
        elif limits:
            overrides = {"limit_micros": limits["limit_micros"], "request_limit": limits["request_limit"]}
        ok, _ = self.claim_new_scope(project, api_key_id, "run", run_id, overrides=overrides)
        if not ok:
            raise ValueError("This API key has reached its daily limit of new run/agent scopes")
        if not self.scope_exists(project["id"], "run", run_id):
            raise ValueError(f"Run '{run_id}' could not be created")
        now = utcnow()
        row = {"id": new_id("rpd"), "project_id": project["id"], "run_id": run_id, "api_key_id": api_key_id,
               "task": task, "plan_name": sel.get("plan_name") or HELD_PLAN, "model": sel.get("model") or "",
               "predicted_micros": sel.get("predicted_micros") or 0, "lower_micros": sel.get("lower_micros") or 0,
               "upper_micros": sel.get("upper_micros") or 0, "expected_llm_calls": sel.get("expected_llm_calls") or 0,
               "enforced": limits is not None and not held, "run_limit_micros": None if held else (limits or {}).get("limit_micros"),
               "run_request_limit": None if held else (limits or {}).get("request_limit"),
               "status": "held" if held else "open", "created_at": now,
               "plans": sel.get("plans"), "selection": sel.get("selection"), "margin": margin}
        with self.engine.begin() as conn:
            conn.execute(run_predictions.insert().values(**row))
            if held:
                self._audit(conn, project["id"], "automated", "run.held_no_admissible_plan", run_id,
                            {"reason": sel["selection"].get("held_reason"),
                             "rejected_alternatives": sel["selection"].get("rejected_alternatives")})
        return row

    def resolve_held_run(self, project_id: str, run_id: str, actor: str, approve: bool,
                         plan: Optional[Dict[str, Any]] = None, limits: Optional[Dict[str, int]] = None,
                         note: Optional[str] = None) -> Dict[str, Any]:
        """An operator resolves a run held for lack of an admissible plan: approve ONE named plan (its enforced
        limits become the run budget) or reject the run (its budget is killed). Exactly once: a second decision
        fails with not_held. Audited with the operator identity."""
        if not actor or not str(actor).strip():
            raise ApprovalError("actor_required", "An operator identity is required")
        now = utcnow()
        with self.engine.begin() as conn:
            pred = conn.execute(select(run_predictions).where(and_(
                run_predictions.c.project_id == project_id, run_predictions.c.run_id == run_id))).mappings().first()
            if not pred:
                raise ApprovalError("not_found", "No registered run with this id")
            if pred["status"] != "held":
                raise ApprovalError("not_held", f"Run is {pred['status']}; only a held run can be resolved")
            resolution = {"decision": "approved_plan" if approve else "rejected", "note": note,
                          "plan_name": plan["plan_name"] if (approve and plan) else None}
            values: Dict[str, Any] = {"status": "open" if approve else "rejected", "resolved_by": str(actor),
                                      "resolved_at": now, "resolution": resolution}
            if approve:
                if not plan or not limits:
                    raise ApprovalError("plan_required", "Approving a held run needs a plan")
                plans = [dict(p, selected=(p["plan_name"] == plan["plan_name"])) for p in (pred["plans"] or [])]
                values.update(plan_name=plan["plan_name"], model=plan["model"], predicted_micros=plan["predicted_micros"],
                              lower_micros=plan["lower_micros"], upper_micros=plan["upper_micros"],
                              expected_llm_calls=plan["assumptions"]["llm_calls"], enforced=True,
                              run_limit_micros=limits["limit_micros"], run_request_limit=limits["request_limit"],
                              plans=plans, selection={**(pred["selection"] or {}), "basis": "operator_approved",
                                                      "admissible": True, "approved_by": str(actor)})
            n = conn.execute(update(run_predictions).where(and_(
                run_predictions.c.id == pred["id"], run_predictions.c.status == "held")).values(**values)).rowcount
            if n != 1:
                raise ApprovalError("not_held", "Run was resolved concurrently")
            bvals: Dict[str, Any] = {"status": "active", "limit_micros": limits["limit_micros"],
                                     "request_limit": limits["request_limit"]} if approve else {"status": "killed"}
            conn.execute(update(budgets).where(and_(
                budgets.c.project_id == project_id, budgets.c.scope_type == "run", budgets.c.scope_key == run_id,
                budgets.c.period == "total")).values(**bvals, updated_at=now))
            self._audit(conn, project_id, actor, "run.plan_approved" if approve else "run.rejected", run_id,
                        {**resolution, "run_limit_micros": (limits or {}).get("limit_micros") if approve else None})
        return self.get_run_prediction(project_id, run_id)

    def complete_run(self, project_id: str, run_id: str) -> Optional[Dict[str, Any]]:
        """Records the run's gateway-measured spend. Held reservations are counted at their reserved
        amount (worst case) so a run completed mid-request is not under-reported."""
        with self.engine.begin() as conn:
            pred = conn.execute(select(run_predictions).where(and_(
                run_predictions.c.project_id == project_id, run_predictions.c.run_id == run_id))).mappings().first()
            if not pred:
                return None
            b = conn.execute(select(budgets).where(and_(
                budgets.c.project_id == project_id, budgets.c.scope_type == "run", budgets.c.scope_key == run_id,
                budgets.c.period == "total"))).mappings().first()
            actual = (b["spent_micros"] + b["reserved_micros"]) if b else 0
            count = b["request_count"] if b else 0
            conn.execute(update(run_predictions).where(and_(
                run_predictions.c.id == pred["id"], run_predictions.c.status == "open")).values(
                status="completed", actual_micros=actual, actual_requests=count, completed_at=utcnow()))
            r = conn.execute(select(run_predictions).where(run_predictions.c.id == pred["id"])).mappings().first()
            return dict(r)

    def get_run_prediction(self, project_id: str, run_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(run_predictions).where(and_(
                run_predictions.c.project_id == project_id, run_predictions.c.run_id == run_id))).mappings().first()
        return dict(r) if r else None

    def requests_for_runs(self, project_id: str, run_ids: List[str], limit: int = 5000) -> List[Dict[str, Any]]:
        """Every request record of the given runs, oldest first (for the twin's live comparison)."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(requests).where(and_(requests.c.project_id == project_id,
                                                            requests.c.run_id.in_(run_ids)))
                                .order_by(requests.c.created_at, requests.c.id).limit(limit)).mappings().all()
        return [dict(r) for r in rows]

    def list_run_predictions(self, project_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(run_predictions).where(run_predictions.c.project_id == project_id)
                                .order_by(run_predictions.c.created_at.desc()).limit(limit)).mappings().all()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ audit log
    @staticmethod
    def _audit(conn: Connection, project_id: Optional[str], actor: str, action: str, target: Optional[str],
               details: Optional[Dict[str, Any]] = None) -> None:
        # An Actor (app.gateway.operators) carries the verified identity; a plain string is recorded as is.
        row = dict(id=new_id("aud"), project_id=project_id, actor=str(actor)[:200], action=action, target=target,
                   details=details, created_at=utcnow(), actor_id=getattr(actor, "operator_id", None),
                   actor_role=getattr(actor, "role", None), auth_method=getattr(actor, "method", None))
        # Hash chain: bump the head first (a write, so concurrent writers queue here), then link to it.
        conn.execute(audit_head.update().where(audit_head.c.id == 1).values(seq=audit_head.c.seq + 1))
        head = conn.execute(select(audit_head.c.seq, audit_head.c.hash).where(audit_head.c.id == 1)).one()
        prev = head.hash
        # JSON round trip so the hash covers exactly what the database will return for details
        row["details"] = json.loads(json.dumps(details, default=str)) if details is not None else None
        digest = audit_chain.entry_hash(prev, head.seq, row, audit_chain._key())
        conn.execute(audit_events.insert().values(**row, seq=head.seq, prev_hash=prev, hash=digest))
        conn.execute(audit_head.update().where(audit_head.c.id == 1).values(hash=digest))

    def purge(self, trace_days: Optional[int], notification_days: Optional[int], actor: str,
              dry_run: bool = True) -> Dict[str, Any]:
        """Retention: deletes request lifecycle traces and finished notifications older than the given ages.
        Request records (the ledger), budgets, approvals and the audit log are kept: they are what reconciliation
        and the hash chain are checked against. A real run is recorded in the audit log."""
        from app.gateway.db import notifications, request_events
        now = utcnow()
        out: Dict[str, Any] = {"dry_run": dry_run}
        with self.engine.begin() as conn:
            if trace_days is not None:
                cond = request_events.c.at < now - timedelta(days=trace_days)
                out["trace_events"] = conn.execute(select(func.count()).select_from(request_events).where(cond)).scalar()
                if not dry_run:
                    conn.execute(request_events.delete().where(cond))
            if notification_days is not None:
                cond = and_(notifications.c.created_at < now - timedelta(days=notification_days),
                            notifications.c.status.in_(("delivered", "failed")))
                out["notifications"] = conn.execute(select(func.count()).select_from(notifications).where(cond)).scalar()
                if not dry_run:
                    conn.execute(notifications.delete().where(cond))
            if not dry_run:
                self._audit(conn, None, actor, "retention.purged", None,
                            {"trace_days": trace_days, "notification_days": notification_days,
                             **{k: v for k, v in out.items() if k != "dry_run"}})
        return out

    def audit(self, project_id: Optional[str], actor: str, action: str, target: Optional[str] = None,
              details: Optional[Dict[str, Any]] = None) -> None:
        with self.engine.begin() as conn:
            self._audit(conn, project_id, actor, action, target, details)

    def verify_audit_chain(self) -> Dict[str, Any]:
        """Re-computes the whole audit hash chain (see app.gateway.audit_chain)."""
        with self.engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(select(audit_events)).mappings().all()]
            head = conn.execute(select(audit_head.c.seq, audit_head.c.hash).where(audit_head.c.id == 1)).first()
        return audit_chain.verify(rows, dict(head._mapping) if head else None, audit_chain._key())

    def list_audit(self, project_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(audit_events).where(audit_events.c.project_id == project_id)
                                .order_by(audit_events.c.created_at.desc()).limit(limit)).mappings().all()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ request log
    def log_request(self, events: Optional[List[Dict[str, Any]]] = None, **row) -> None:
        row.setdefault("created_at", utcnow())
        with self.engine.begin() as conn:
            conn.execute(requests.insert().values(**row))
            self._add_events(conn, row["id"], row.get("project_id"), events)

    def update_request(self, request_id: str, events: Optional[List[Dict[str, Any]]] = None, **values) -> None:
        with self.engine.begin() as conn:
            if values:
                conn.execute(update(requests).where(requests.c.id == request_id).values(**values))
            if events:
                pid = conn.execute(select(requests.c.project_id).where(requests.c.id == request_id)).scalar()
                self._add_events(conn, request_id, pid, events)

    @staticmethod
    def _add_events(conn: Connection, request_id: str, project_id: Optional[str],
                    events: Optional[List[Dict[str, Any]]]) -> None:
        """Appends lifecycle events to a request's trace, numbered after the ones already stored."""
        if not events:
            return
        start = conn.execute(select(func.coalesce(func.max(request_events.c.seq), 0))
                             .where(request_events.c.request_id == request_id)).scalar() or 0
        conn.execute(request_events.insert(), [
            {"id": new_id("evt"), "request_id": request_id, "project_id": project_id, "seq": start + i + 1,
             "stage": e["stage"], "at": e.get("at") or utcnow(), "data": e.get("data")}
            for i, e in enumerate(events)])

    def list_request_events(self, request_id: str) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(request_events).where(request_events.c.request_id == request_id)
                                .order_by(request_events.c.seq)).mappings().all()
        return [dict(r) for r in rows]

    def correct_request(self, request_id: str, actual_micros: int, actor: str, source: str,
                        note: Optional[str] = None, input_tokens: Optional[int] = None,
                        output_tokens: Optional[int] = None) -> Dict[str, Any]:
        """Late reconciliation: replaces a finished request's charge with an authoritative figure (for
        example from the provider's billing export) and applies the difference to every budget row the
        reservation covered. The previous charge and its basis are kept in the uncertainty record, the
        trace and the audit log. Raises ValueError when the request cannot be corrected."""
        if actual_micros < 0:
            raise ValueError("actual cost must be non-negative")
        now = utcnow()
        with self.engine.begin() as conn:
            req = conn.execute(select(requests).where(requests.c.id == request_id)).mappings().first()
            if not req:
                raise KeyError(request_id)
            r = conn.execute(select(reservations).where(reservations.c.request_id == request_id)).mappings().first()
            if not r or r["status"] not in ("settled", "expired"):
                raise ValueError("only a settled or expired request that reached the provider can be corrected "
                                 f"(reservation is {r['status'] if r else 'missing'})")
            previous = int(r["actual_micros"] or 0)
            claimed = conn.execute(update(reservations).where(and_(
                reservations.c.id == r["id"], reservations.c.actual_micros == r["actual_micros"],
                reservations.c.status == r["status"])).values(actual_micros=actual_micros)).rowcount
            if claimed != 1:
                raise ValueError("the request changed while it was being corrected; retry")
            delta = actual_micros - previous
            # Applied to the budget rows' current windows: a day/minute window that has since rolled
            # sees the correction in today's window (documented limitation).
            self._apply(conn, r["budget_ids"], 0, delta, rollup_ids=r["rollup_ids"])
            unc = dict(req["uncertainty"] or {})
            unc["resolved"] = {"by": actor, "source": source, "at": now.isoformat(), "note": note,
                               "previous_micros": previous, "previous_basis": req["usage_source"]}
            values = {"actual_micros": actual_micros, "usage_source": "corrected", "uncertainty": unc,
                      "overage_micros": max(0, actual_micros - (r["amount_micros"] or 0)) or None}
            if input_tokens is not None:
                values["input_tokens"] = input_tokens
            if output_tokens is not None:
                values["output_tokens"] = output_tokens
            conn.execute(update(requests).where(requests.c.id == request_id).values(**values))
            self._add_events(conn, request_id, req["project_id"], [{"stage": "RECONCILIATION", "at": now, "data": {
                "kind": "late_correction", "by": actor, "source": source, "previous_micros": previous,
                "actual_micros": actual_micros, "delta_micros": delta}}])
            self._audit(conn, req["project_id"], actor, "request.correct", request_id,
                        {"previous_micros": previous, "actual_micros": actual_micros, "delta_micros": delta,
                         "source": source, "note": note})
        return {"request_id": request_id, "previous_micros": previous, "actual_micros": actual_micros,
                "delta_micros": delta}

    def get_request(self, request_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            r = conn.execute(select(requests).where(requests.c.id == request_id)).mappings().first()
            return dict(r) if r else None

    def list_requests(self, project_id: str, limit: int = 100, run_id: Optional[str] = None) -> List[Dict[str, Any]]:
        q = select(requests).where(requests.c.project_id == project_id)
        if run_id:
            q = q.where(requests.c.run_id == run_id)
        with self.engine.connect() as conn:
            rows = conn.execute(q.order_by(requests.c.created_at.desc()).limit(limit)).mappings().all()
        return [dict(r) for r in rows]


ledger = Ledger()
