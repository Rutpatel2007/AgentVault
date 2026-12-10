"""Operator identity for the admin API (Phase 4.4).

Each operator has their own account with a role:
  viewer    read budgets, usage, requests, traces, approvals, audit, reconciliation
  operator  viewer + decide approvals, kill/reactivate budgets, revoke keys, run the reconciler
  admin     operator + create/change projects, keys, budget limits and policy, correct charges, manage operators

Passwords are stored as scrypt hashes (stdlib hashlib.scrypt, N=2^14, r=8, p=1, 16-byte salt). Login returns a
random bearer token ("dow_op_..."); only its SHA-256 is stored, it expires (DOW_OPERATOR_SESSION_TTL_S, default
8 h) and can be revoked. Five failed logins lock the account for 15 minutes. The role is read from the database
on every request, so a role change or a disabled account takes effect at once.

Every authenticated caller is an `Actor`: a str (the name written to audit records and approvals) that also
carries the verified role, the operator id and how it was authenticated (session, bootstrap_token, local_cli).
An OIDC/SSO login would be one more way to produce an Actor (method "oidc") after verifying the provider's
ID token; that is a design hook only and is NOT implemented.

Second factor: TOTP (RFC 6238: SHA-1, 30 s steps, 6 digits, one step of clock drift either way). An operator sets
it up with POST /admin/mfa/setup and confirms it with a code (POST /admin/mfa/enable); from then on login needs the
current code, and a code can be used once (replays are refused). With DOW_REQUIRE_MFA (on in production) an
operator who has not confirmed a second factor gets a session that can only set one up (role "mfa_setup").
An admin can reset another operator's second factor.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, select, update

from app.gateway.db import operator_sessions, operators
from app.gateway.ledger import ledger, new_id, utcnow

ROLES = ("viewer", "operator", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
RESERVED_NAMES = {"bootstrap-admin", "admin-token", "automated", "system"}
MIN_PASSWORD_LEN = 12
MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
TOKEN_PREFIX = "dow_op_"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


MFA_SETUP_ROLE = "mfa_setup"  # a session that may only enrol a second factor (no rank: every role check fails)
TOTP_STEP_S, TOTP_DIGITS, TOTP_DRIFT_STEPS = 30, 6, 1
TOTP_ISSUER = "Denial of Wallet"


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_code(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return str(value % 10 ** TOTP_DIGITS).zfill(TOTP_DIGITS)


def totp_match(secret: str, code: Optional[str], last_step: Optional[int], now_s: float) -> Optional[int]:
    """The time step the code belongs to, or None. A step at or before last_step is a replay and never matches."""
    code = (code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == TOTP_DIGITS):
        return None
    current = int(now_s // TOTP_STEP_S)
    for step in range(current - TOTP_DRIFT_STEPS, current + TOTP_DRIFT_STEPS + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(totp_code(secret, step), code):
            return step
    return None


def _now_s() -> float:
    import time
    return time.time()


class Actor(str):
    """A verified identity. Behaves as its name (a str) wherever an actor string is expected."""

    role: str
    method: str
    operator_id: Optional[str]
    project_ids: Optional[Tuple[str, ...]]  # None: every project

    def __new__(cls, name: str, role: str, method: str, operator_id: Optional[str] = None,
                project_ids: Optional[List[str]] = None):
        obj = super().__new__(cls, name)
        obj.role, obj.method, obj.operator_id = role, method, operator_id
        obj.project_ids = tuple(project_ids) if project_ids is not None else None
        return obj

    def sees(self, project_id: Optional[str]) -> bool:
        return self.project_ids is None or (project_id is not None and project_id in self.project_ids)

    def can(self, role: str) -> bool:
        return ROLE_RANK.get(self.role, -1) >= ROLE_RANK[role]

    def view(self) -> Dict[str, Any]:
        return {"name": str(self), "role": self.role, "auth_method": self.method, "operator_id": self.operator_id,
                "project_ids": list(self.project_ids) if self.project_ids is not None else None}


class OperatorError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def session_ttl_s() -> int:
    raw = os.getenv("DOW_OPERATOR_SESSION_TTL_S")
    return int(raw) if raw else 8 * 3600


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b64(salt)}${b64(h)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.b64decode(h)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want))
        return hmac.compare_digest(got, want)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = None


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    return _DUMMY_HASH


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _check_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        raise OperatorError("weak_password", f"Password must be at least {MIN_PASSWORD_LEN} characters")


def operator_view(o: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in o.items() if k not in ("password_hash", "totp_secret", "totp_last_step")}


def _check_projects(project_ids: Optional[List[str]]) -> Optional[List[str]]:
    if project_ids is None:
        return None
    from app.gateway.db import projects
    ids = sorted(set(project_ids))
    with ledger.engine.connect() as conn:
        found = {r[0] for r in conn.execute(select(projects.c.id).where(projects.c.id.in_(ids)))} if ids else set()
    missing = [p for p in ids if p not in found]
    if missing:
        raise OperatorError("unknown_project", f"Unknown project(s): {', '.join(missing)}")
    return ids


def create_operator(username: str, password: str, role: str, created_by: str,
                    display_name: Optional[str] = None, project_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username) or username in RESERVED_NAMES:
        raise OperatorError("invalid_username", "Username must be 3-64 characters of a-z 0-9 . _ - and not reserved")
    if role not in ROLES:
        raise OperatorError("invalid_role", f"Role must be one of {', '.join(ROLES)}")
    _check_password(password)
    scope = _check_projects(project_ids)
    row: Dict[str, Any] = {"id": new_id("op"), "username": username, "display_name": display_name, "role": role,
           "password_hash": hash_password(password), "disabled": False, "failed_logins": 0,
           "created_by": str(created_by)[:200], "created_at": utcnow(), "project_ids": scope}
    with ledger.engine.begin() as conn:
        if conn.execute(select(operators.c.id).where(operators.c.username == username)).first():
            raise OperatorError("exists", f"Operator '{username}' already exists")
        conn.execute(operators.insert().values(**row))
        ledger._audit(conn, None, created_by, "operator.created", row["id"],
                      {"username": username, "role": role, "project_ids": scope})
    return operator_view(row)


def get_operator(operator_id: str) -> Optional[Dict[str, Any]]:
    with ledger.engine.connect() as conn:
        r = conn.execute(select(operators).where(operators.c.id == operator_id)).mappings().first()
    return dict(r) if r else None


def list_operators() -> List[Dict[str, Any]]:
    with ledger.engine.connect() as conn:
        rows = conn.execute(select(operators).order_by(operators.c.username)).mappings().all()
    return [operator_view(dict(r)) for r in rows]


def update_operator(operator_id: str, actor: str, role: Optional[str] = None, disabled: Optional[bool] = None,
                    password: Optional[str] = None, mfa_reset: bool = False,
                    project_ids: Any = ...) -> Dict[str, Any]:
    """project_ids: a list scopes the operator to those projects, None gives every project, ... leaves it."""
    values: Dict[str, Any] = {}
    if project_ids is not ...:
        values["project_ids"] = _check_projects(project_ids)
    if mfa_reset:
        values.update(totp_secret=None, totp_enabled=False, totp_last_step=None)
    if role is not None:
        if role not in ROLES:
            raise OperatorError("invalid_role", f"Role must be one of {', '.join(ROLES)}")
        values["role"] = role
    if disabled is not None:
        values["disabled"] = bool(disabled)
    if password is not None:
        _check_password(password)
        values.update(password_hash=hash_password(password), failed_logins=0, locked_until=None)
    if getattr(actor, "operator_id", None) == operator_id and (values.get("disabled") or
                                                                (role is not None and role != "admin")):
        raise OperatorError("self_lockout", "An admin cannot disable or demote their own account")
    now = utcnow()
    with ledger.engine.begin() as conn:
        if not conn.execute(select(operators.c.id).where(operators.c.id == operator_id)).first():
            raise OperatorError("not_found", "Operator not found")
        conn.execute(update(operators).where(operators.c.id == operator_id).values(**values, updated_at=now))
        if values.get("disabled") or password is not None or mfa_reset:
            # Disabling an account or resetting its password or second factor ends its sessions.
            conn.execute(update(operator_sessions).where(and_(
                operator_sessions.c.operator_id == operator_id, operator_sessions.c.revoked_at.is_(None)))
                .values(revoked_at=now))
        ledger._audit(conn, None, actor, "operator.updated", operator_id,
                      {k: v for k, v in {"role": role, "disabled": disabled,
                                         "password_reset": True if password is not None else None,
                                         "mfa_reset": True if mfa_reset else None,
                                         "project_ids": values["project_ids"] if "project_ids" in values else None,
                                         "scope_changed": True if "project_ids" in values else None}.items()
                       if v is not None})
    return operator_view(get_operator(operator_id))


def login(username: str, password: str, totp: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    """Returns (bearer token, session info). Raises OperatorError("invalid_login"|"locked") without saying
    whether the username exists, and "mfa_required" (after a correct password) when a code is needed."""
    now = utcnow()
    username = (username or "").strip().lower()
    with ledger.engine.connect() as conn:
        o = conn.execute(select(operators).where(operators.c.username == username)).mappings().first()
    if not o:
        verify_password(password or "", _dummy_hash())  # same work as a real check (no user enumeration by timing)
        raise OperatorError("invalid_login", "Invalid username or password")
    locked = o["locked_until"]
    if locked is not None and locked.tzinfo is None:
        from datetime import timezone
        locked = locked.replace(tzinfo=timezone.utc)
    if locked and locked > now:
        verify_password(password or "", _dummy_hash())
        raise OperatorError("locked", "Account temporarily locked after repeated failed logins")
    ok = verify_password(password or "", o["password_hash"]) and not o["disabled"]
    mfa_step = None
    if ok and o.get("totp_enabled"):
        if not (totp or "").strip():
            raise OperatorError("mfa_required", "Enter the 6-digit code from your authenticator app")
        mfa_step = totp_match(o["totp_secret"], totp, o.get("totp_last_step"), _now_s())
        ok = mfa_step is not None  # a wrong or replayed code counts as a failed login
    if not ok:
        with ledger.engine.begin() as conn:  # committed BEFORE raising, so the failure counts
            # Atomic increment: concurrent guesses cannot undercount.
            conn.execute(update(operators).where(operators.c.id == o["id"])
                         .values(failed_logins=operators.c.failed_logins + 1))
            fails = conn.execute(select(operators.c.failed_logins).where(operators.c.id == o["id"])).scalar()
            locked_now = fails >= MAX_FAILED_LOGINS
            if locked_now:
                conn.execute(update(operators).where(operators.c.id == o["id"])
                             .values(failed_logins=0, locked_until=now + LOCKOUT))
            ledger._audit(conn, None, Actor(o["username"], o["role"], "unauthenticated", o["id"]), "operator.login_failed",
                          o["id"], {"locked": locked_now or None})
        raise OperatorError("invalid_login", "Invalid username or password")
    with ledger.engine.begin() as conn:
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        sess = {"id": new_id("ses"), "operator_id": o["id"], "token_hash": _token_hash(token), "created_at": now,
                "expires_at": now + timedelta(seconds=session_ttl_s())}
        conn.execute(operator_sessions.insert().values(**sess))
        conn.execute(update(operators).where(operators.c.id == o["id"]).values(
            failed_logins=0, locked_until=None, last_login_at=now,
            **({"totp_last_step": mfa_step} if mfa_step is not None else {})))
        ledger._audit(conn, None, Actor(o["username"], o["role"], "session", o["id"]), "operator.login", sess["id"])
    from app.gateway.config import get_settings
    setup_only = get_settings().require_mfa and not o.get("totp_enabled")
    return token, {"session_id": sess["id"], "expires_at": sess["expires_at"], "username": o["username"],
                   "role": MFA_SETUP_ROLE if setup_only else o["role"], "mfa_enabled": bool(o.get("totp_enabled"))}


def authenticate_session(token: str) -> Optional[Actor]:
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    now = utcnow()
    with ledger.engine.connect() as conn:
        row = conn.execute(select(operator_sessions, operators.c.username, operators.c.role, operators.c.disabled,
                                  operators.c.totp_enabled, operators.c.project_ids)
                           .join(operators, operators.c.id == operator_sessions.c.operator_id)
                           .where(operator_sessions.c.token_hash == _token_hash(token))).mappings().first()
    if not row or row["revoked_at"] is not None or row["disabled"]:
        return None
    exp = row["expires_at"]
    if exp.tzinfo is None:
        from datetime import timezone
        exp = exp.replace(tzinfo=timezone.utc)
    if exp <= now:
        return None
    from app.gateway.config import get_settings
    if get_settings().require_mfa and not row["totp_enabled"]:
        return Actor(row["username"], MFA_SETUP_ROLE, "session", row["operator_id"], row["project_ids"])
    return Actor(row["username"], row["role"], "session", row["operator_id"], row["project_ids"])


def mfa_setup(actor: Actor) -> Dict[str, Any]:
    """Starts enrolment for the calling operator: a new secret (shown once) and an otpauth:// URI for a QR code."""
    from urllib.parse import quote
    if actor.method != "session" or not actor.operator_id:
        raise OperatorError("not_an_operator", "Only an operator session can set up a second factor")
    secret = new_totp_secret()
    with ledger.engine.begin() as conn:
        o = conn.execute(select(operators.c.totp_enabled).where(operators.c.id == actor.operator_id)).first()
        if o is None:
            raise OperatorError("not_found", "Operator not found")
        if o.totp_enabled:
            raise OperatorError("mfa_already_enabled", "A second factor is already enabled; an admin can reset it")
        conn.execute(update(operators).where(operators.c.id == actor.operator_id)
                     .values(totp_secret=secret, totp_enabled=False, totp_last_step=None, updated_at=utcnow()))
        ledger._audit(conn, None, actor, "operator.mfa_setup_started", actor.operator_id)
    label = quote(f"{TOTP_ISSUER}:{actor}")
    uri = (f"otpauth://totp/{label}?secret={secret}&issuer={quote(TOTP_ISSUER)}"
           f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP_S}")
    return {"secret": secret, "otpauth_uri": uri,
            "next": "Add it to an authenticator app, then POST /admin/mfa/enable with the current code."}


def mfa_enable(actor: Actor, code: str) -> Dict[str, Any]:
    if actor.method != "session" or not actor.operator_id:
        raise OperatorError("not_an_operator", "Only an operator session can enable a second factor")
    with ledger.engine.begin() as conn:
        o = conn.execute(select(operators.c.totp_secret, operators.c.totp_enabled, operators.c.totp_last_step)
                         .where(operators.c.id == actor.operator_id)).first()
        if o is None or not o.totp_secret:
            raise OperatorError("mfa_not_started", "Start with POST /admin/mfa/setup")
        if o.totp_enabled:
            raise OperatorError("mfa_already_enabled", "A second factor is already enabled")
        step = totp_match(o.totp_secret, code, o.totp_last_step, _now_s())
        if step is None:
            raise OperatorError("invalid_code", "That code is not valid; check the time on your device")
        conn.execute(update(operators).where(operators.c.id == actor.operator_id)
                     .values(totp_enabled=True, totp_last_step=step, updated_at=utcnow()))
        ledger._audit(conn, None, actor, "operator.mfa_enabled", actor.operator_id)
    return {"mfa_enabled": True, "note": "Future logins need a code from your authenticator app."}


def logout(token: str) -> bool:
    with ledger.engine.begin() as conn:
        return conn.execute(update(operator_sessions).where(and_(
            operator_sessions.c.token_hash == _token_hash(token), operator_sessions.c.revoked_at.is_(None)))
            .values(revoked_at=utcnow())).rowcount == 1


def enabled_admin_exists() -> bool:
    with ledger.engine.connect() as conn:
        return conn.execute(select(operators.c.id).where(and_(operators.c.role == "admin",
                                                              operators.c.disabled.is_(False))).limit(1)).first() is not None


BOOTSTRAP = "bootstrap-admin"


def bootstrap_actor() -> Actor:
    """The DOW_ADMIN_TOKEN identity: a shared break-glass admin, recorded as such (never as a person)."""
    return Actor(BOOTSTRAP, "admin", "bootstrap_token")


def cli_actor(name: Optional[str] = None) -> Actor:
    """Local CLI: whoever can run it already holds the database credentials. The name is asserted."""
    return Actor(f"cli:{(name or os.getenv('USER') or 'unknown')[:60]}", "admin", "local_cli")
