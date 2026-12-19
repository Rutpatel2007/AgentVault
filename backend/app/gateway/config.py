"""Gateway settings, read from the environment, and validated once at startup.

Secrets never live in files in this repository: put them in the process environment, an untracked .env file
(see .env.example) or a mounted secret file (`*_FILE` variables). `validate_settings()` lists every problem
at once; the application refuses to start in production with any of them, and in development it starts
with warnings. Without a provider key the gateway still starts: mock-mode projects work, and requests for
provider-mode projects are refused with 503 upstream_not_configured (fail closed)."""
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import List, Optional, Tuple
from urllib.parse import urlparse

from dotenv import load_dotenv

from app.gateway import providers

if os.getenv("DOW_DOTENV", "1") != "0":  # DOW_DOTENV=0: ignore any .env file (tests, CI)
    load_dotenv()

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
ENVIRONMENTS = ("development", "production", "test")
LOG_FORMATS = ("text", "json")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(Exception):
    """Raised at startup with every configuration problem, one per line."""


def _secret(name: str) -> Optional[str]:
    """A secret from NAME, or from the file named by NAME_FILE (Docker/Kubernetes secrets)."""
    path = os.getenv(f"{name}_FILE")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip() or None
        except OSError:
            return None
    return os.getenv(name) or None


def _raw_int(name: str, default: int, errors: List[str], minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw in (None, ""):
        return default
    try:
        v = int(raw)
    except ValueError:
        errors.append(f"{name}={raw!r} is not an integer")
        return default
    if v < minimum:
        errors.append(f"{name} must be >= {minimum} (got {v})")
        return default
    return v


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw in (None, ""):
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class GatewaySettings:
    database_url: str
    # OpenAI-compatible upstream. Defaults to Gemini's OpenAI-compatible endpoint, because the
    # project's pricing table already covers Gemini models and it reuses GEMINI_API_KEY.
    upstream_base_url: str
    upstream_api_key: Optional[str]
    upstream_timeout_s: int
    # Admin API bearer token. When unset, the bootstrap token is disabled (operators log in instead).
    admin_token: Optional[str]
    # How long a reservation may stay held before the reconciler charges it conservatively.
    reservation_ttl_s: int
    reconcile_interval_s: int
    auto_migrate: bool
    # Largest request body accepted (bytes); larger bodies get 413 before they are parsed.
    max_body_bytes: int
    # Provenance label recorded on every request: live | mock | unverified (see execution_mode_for).
    execution_mode: str
    environment: str = "development"
    allowed_origins: Tuple[str, ...] = ()
    log_level: str = "INFO"
    log_format: str = "text"
    enable_legacy_api: bool = False
    enable_api_docs: bool = True
    login_rate_per_min: int = 10
    admin_max_body_bytes: int = 1_000_000
    hsts: bool = False
    trust_proxy_headers: bool = False
    # How many proxies in front of the gateway append to X-Forwarded-For. The client address is taken that many
    # entries from the right, never from the left (the leftmost entries are whatever the client sent).
    trusted_proxy_hops: int = 1
    bootstrap_admin_username: Optional[str] = None
    bootstrap_admin_password: Optional[str] = None
    gemini_model: str = "gemini-2.5-flash-lite"
    # Public base URL (https://dow.example.com): links in notifications.
    public_url: Optional[str] = None
    # Notification delivery: dispatcher period, repeat-collapsing window, private destinations allowed.
    notify_interval_s: int = 5
    notify_dedupe_s: int = 900
    notify_allow_private_networks: bool = False
    # Database connections per replica (validated here; used by db.make_engine).
    db_pool_size: int = 10
    db_max_overflow: int = 5
    db_pool_timeout_s: int = 10
    # Operators without a confirmed TOTP second factor can only set one up (production default: on).
    require_mfa: bool = False
    # The DOW_ADMIN_TOKEN bootstrap identity stops working once an enabled admin operator exists
    # (production default: on); set DOW_ADMIN_TOKEN_AFTER_SETUP=1 to keep it as a break-glass credential.
    admin_token_after_setup: bool = True
    errors: Tuple[str, ...] = field(default=(), compare=False)
    warnings: Tuple[str, ...] = field(default=(), compare=False)

    @property
    def production(self) -> bool:
        return self.environment == "production"


# Hosts whose traffic is labelled LIVE (a real, billing provider). Anything else is "unverified"
# unless DOW_EXECUTION_MODE says otherwise (e.g. "mock" for tools/mock_upstream.py).
# The paid hosts of every provider preset (providers.py) count, so DOW_UPSTREAM_BASE_URL may point at any of them.
LIVE_PROVIDER_HOSTS = tuple(sorted({"generativelanguage.googleapis.com", "api.openai.com", *providers.live_hosts()}))
EXECUTION_MODES = ("live", "mock", "unverified")


def execution_mode_for(base_url: str, override: Optional[str] = None) -> str:
    if override:
        if override not in EXECUTION_MODES:
            raise ValueError(f"DOW_EXECUTION_MODE must be one of {EXECUTION_MODES}")
        return override
    host = (urlparse(base_url).hostname or "").lower()
    return "live" if host in LIVE_PROVIDER_HOSTS else "unverified"


def _load() -> GatewaySettings:
    errors: List[str] = []
    warnings: List[str] = []
    env = (os.getenv("DOW_ENV") or "development").strip().lower()
    if env not in ENVIRONMENTS:
        errors.append(f"DOW_ENV must be one of {', '.join(ENVIRONMENTS)} (got {env!r})")
        env = "production"  # an unknown environment gets the strictest checks
    prod = env == "production"
    base = (os.getenv("DOW_UPSTREAM_BASE_URL") or GEMINI_OPENAI_BASE_URL).rstrip("/")
    if urlparse(base).scheme not in ("http", "https") or not urlparse(base).hostname:
        errors.append(f"DOW_UPSTREAM_BASE_URL is not an http(s) URL: {base!r}")
    try:
        mode = execution_mode_for(base, os.getenv("DOW_EXECUTION_MODE"))
    except ValueError as exc:
        errors.append(str(exc))
        mode = "unverified"
    if mode == "live" and urlparse(base).scheme != "https":
        errors.append("A live provider must be reached over https")
    database_url = os.getenv("DATABASE_URL") or ""
    if not database_url:
        if prod:
            errors.append("DATABASE_URL is required in production (postgresql://user:password@host:5432/db)")
        database_url = "sqlite:///./dow_gateway.db"
    if prod and database_url.startswith("sqlite") and not _flag("DOW_ALLOW_SQLITE_IN_PRODUCTION", False):
        errors.append("SQLite is for local development; use PostgreSQL in production "
                      "(or set DOW_ALLOW_SQLITE_IN_PRODUCTION=1 for a single-instance trial)")
    admin_token = _secret("DOW_ADMIN_TOKEN")
    if admin_token and len(admin_token) < 32:
        (errors if prod else warnings).append("DOW_ADMIN_TOKEN must be at least 32 characters "
                                              "(generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\")")
    origins = tuple(o.strip().rstrip("/") for o in (os.getenv("DOW_ALLOWED_ORIGINS") or "").split(",") if o.strip())
    if "*" in origins:
        errors.append("DOW_ALLOWED_ORIGINS must list explicit origins; '*' is not allowed (admin sessions are bearer tokens)")
    if prod:
        for o in origins:
            if urlparse(o).scheme != "https":
                errors.append(f"DOW_ALLOWED_ORIGINS entry {o!r} must be https in production")
    log_level = (os.getenv("DOW_LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        errors.append(f"DOW_LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
        log_level = "INFO"
    log_format = (os.getenv("DOW_LOG_FORMAT") or ("json" if prod else "text")).lower()
    if log_format not in LOG_FORMATS:
        errors.append(f"DOW_LOG_FORMAT must be one of {', '.join(LOG_FORMATS)}")
        log_format = "text"
    legacy = _flag("DOW_ENABLE_LEGACY_API", False)
    if prod and legacy:
        errors.append("DOW_ENABLE_LEGACY_API=1 is not allowed in production: the legacy hackathon API is unauthenticated")
    bu, bp = os.getenv("DOW_BOOTSTRAP_ADMIN_USERNAME") or None, _secret("DOW_BOOTSTRAP_ADMIN_PASSWORD")
    if bool(bu) != bool(bp):
        errors.append("Set both DOW_BOOTSTRAP_ADMIN_USERNAME and DOW_BOOTSTRAP_ADMIN_PASSWORD (or _FILE), or neither")
    if bp and len(bp) < 12:
        errors.append("DOW_BOOTSTRAP_ADMIN_PASSWORD must be at least 12 characters")
    key = _secret("DOW_UPSTREAM_API_KEY") or _secret("GEMINI_API_KEY")
    providers.validate(errors, warnings)
    if not key and not providers.enabled_ids():
        warnings.append("No provider key (GEMINI_API_KEY / DOW_UPSTREAM_API_KEY): only mock-mode projects can make "
                        "requests; provider-mode projects get 503 upstream_not_configured")
    if prod and not _flag("DOW_REQUIRE_MFA", True):
        warnings.append("DOW_REQUIRE_MFA=0 in production: operators can sign in with a password alone")
    if prod and not admin_token and not bu:
        warnings.append("Neither DOW_ADMIN_TOKEN nor DOW_BOOTSTRAP_ADMIN_* is set: create the first admin with "
                        "`python -m app.gateway.cli create-operator --role admin`")
    settings = GatewaySettings(
        database_url=database_url,
        upstream_base_url=base,
        upstream_api_key=key,
        upstream_timeout_s=_raw_int("DOW_UPSTREAM_TIMEOUT_S", 120, errors, 1),
        admin_token=admin_token,
        reservation_ttl_s=_raw_int("DOW_RESERVATION_TTL_S", 600, errors, 10),
        reconcile_interval_s=_raw_int("DOW_RECONCILE_INTERVAL_S", 60, errors, 1),
        auto_migrate=_flag("DOW_AUTO_MIGRATE", True),
        max_body_bytes=_raw_int("DOW_MAX_BODY_BYTES", 8_000_000, errors, 1024),
        execution_mode=mode,
        environment=env,
        allowed_origins=origins,
        log_level=log_level,
        log_format=log_format,
        enable_legacy_api=legacy,
        enable_api_docs=_flag("DOW_ENABLE_API_DOCS", not prod),
        login_rate_per_min=_raw_int("DOW_LOGIN_RATE_PER_MIN", 10, errors, 1),
        admin_max_body_bytes=_raw_int("DOW_ADMIN_MAX_BODY_BYTES", 1_000_000, errors, 1024),
        hsts=_flag("DOW_HSTS", prod),
        trust_proxy_headers=_flag("DOW_TRUST_PROXY_HEADERS", False),
        trusted_proxy_hops=_raw_int("DOW_TRUSTED_PROXY_HOPS", 1, errors, 1),
        bootstrap_admin_username=bu,
        bootstrap_admin_password=bp,
        gemini_model=os.getenv("GEMINI_MODEL") or "gemini-2.5-flash-lite",
        # Render sets RENDER_EXTERNAL_URL (https://<service>.onrender.com) on every web service.
        public_url=(os.getenv("DOW_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/") or None,
        notify_interval_s=_raw_int("DOW_NOTIFY_INTERVAL_S", 5, errors, 1),
        notify_dedupe_s=_raw_int("DOW_NOTIFY_DEDUPE_S", 900, errors, 1),
        notify_allow_private_networks=_flag("DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS", False),
        db_pool_size=_raw_int("DOW_DB_POOL_SIZE", 10, errors, 1),
        db_max_overflow=_raw_int("DOW_DB_MAX_OVERFLOW", 5, errors, 0),
        db_pool_timeout_s=_raw_int("DOW_DB_POOL_TIMEOUT_S", 10, errors, 1),
        require_mfa=_flag("DOW_REQUIRE_MFA", prod),
        admin_token_after_setup=_flag("DOW_ADMIN_TOKEN_AFTER_SETUP", not prod),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )
    return settings


@lru_cache(maxsize=1)
def get_settings() -> GatewaySettings:
    return _load()


def validate_settings(settings: Optional[GatewaySettings] = None) -> GatewaySettings:
    """Raises ConfigError listing every problem. Called at startup; problems are fatal in every environment
    (a typo in a limit must not silently fall back to a default), warnings are logged."""
    s = settings or get_settings()
    if s.errors:
        raise ConfigError("Invalid Denial of Wallet configuration:\n  - " + "\n  - ".join(s.errors))
    return s


def reset_settings() -> None:
    get_settings.cache_clear()
