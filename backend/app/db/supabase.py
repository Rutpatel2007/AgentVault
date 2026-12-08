import copy
import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from app.core.config import SUPABASE_PUBLISHABLE_KEY, SUPABASE_URL

logger = logging.getLogger("supabase")


class _Response:
    def __init__(self, data):
        self.data = data
        self.count = len(data) if isinstance(data, list) else (1 if data else 0)


class InMemoryQuery:
    """
    Minimal, real (non-seeded) implementation of the supabase-py query builder used by
    this backend: select / insert / update / delete with eq, order, limit and single.
    Starts empty; it is a local development store, not a source of demo data.
    """

    def __init__(self, store: "InMemoryClient", table: str):
        self._store = store
        self._table = table
        self._op = "select"
        self._payload: Any = None
        self._filters: list[tuple[str, Any]] = []
        self._order: list[tuple[str, bool]] = []
        self._limit: int | None = None
        self._single = False

    # --- builders -------------------------------------------------------
    def select(self, *args, **kwargs):
        self._op = "select"
        return self

    def insert(self, data, *args, **kwargs):
        self._op = "insert"
        self._payload = data
        return self

    def update(self, data, *args, **kwargs):
        self._op = "update"
        self._payload = data
        return self

    def delete(self, *args, **kwargs):
        self._op = "delete"
        return self

    def eq(self, field, value):
        self._filters.append((field, value))
        return self

    def order(self, field, desc: bool = False, **kwargs):
        self._order.append((field, desc))
        return self

    def limit(self, count: int, *args, **kwargs):
        self._limit = count
        return self

    def single(self):
        self._single = True
        return self

    # --- execution ------------------------------------------------------
    def _matches(self, row: dict) -> bool:
        return all(str(row.get(f)) == str(v) for f, v in self._filters)

    def execute(self):
        with self._store.lock:
            rows = self._store.tables.setdefault(self._table, [])

            if self._op == "insert":
                items = self._payload if isinstance(self._payload, list) else [self._payload]
                now = datetime.now(timezone.utc).isoformat()
                created = []
                for item in items:
                    row = dict(item)
                    row.setdefault("id", str(uuid.uuid4()))
                    row.setdefault("created_at", now)
                    rows.append(row)
                    created.append(copy.deepcopy(row))
                return _Response(created)

            matched = [r for r in rows if self._matches(r)]

            if self._op == "update":
                for r in matched:
                    r.update(self._payload or {})
                return _Response(copy.deepcopy(matched))

            if self._op == "delete":
                self._store.tables[self._table] = [r for r in rows if not self._matches(r)]
                return _Response(copy.deepcopy(matched))

            result = copy.deepcopy(matched)
            for field, desc in reversed(self._order):
                result.sort(key=lambda r: (r.get(field) is None, r.get(field) or ""), reverse=desc)
            if self._limit is not None:
                result = result[: self._limit]

            if self._single:
                if len(result) != 1:
                    raise ValueError(f"Expected exactly one row in '{self._table}', found {len(result)}")
                return _Response(result[0])
            return _Response(result)


class InMemoryClient:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {}
        self.lock = threading.RLock()

    def table(self, name: str) -> InMemoryQuery:
        return InMemoryQuery(self, name)

    def reset(self):
        with self.lock:
            self.tables.clear()


def _create_client():
    if SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY:
        try:
            from supabase import create_client
            return create_client(SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY)
        except Exception as exc:
            logger.warning("Failed to initialize Supabase client (%s). Using empty in-memory store.", exc)
    else:
        logger.warning("SUPABASE_URL/SUPABASE_PUBLISHABLE_KEY not set. Using empty, non-persistent in-memory store.")
    return InMemoryClient()


supabase = _create_client()
