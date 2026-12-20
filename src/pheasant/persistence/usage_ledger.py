from __future__ import annotations

from typing import Any

USAGE_SCHEMA = """\
-- What the region spent and did, by day (`persistence/usage_ledger.py`).
-- Totals only: never a question, an answer or a document.
CREATE TABLE IF NOT EXISTS usage_daily (
  kb_id TEXT NOT NULL,
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  model TEXT NOT NULL,
  tenant_id TEXT NOT NULL,
  principal TEXT NOT NULL,
  channel TEXT NOT NULL,
  requests INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cached_input_tokens INTEGER NOT NULL DEFAULT 0,
  reasoning_tokens INTEGER NOT NULL DEFAULT 0,
  duration_ms REAL NOT NULL DEFAULT 0,
  b0 INTEGER NOT NULL DEFAULT 0,
  b1 INTEGER NOT NULL DEFAULT 0,
  b2 INTEGER NOT NULL DEFAULT 0,
  b3 INTEGER NOT NULL DEFAULT 0,
  b4 INTEGER NOT NULL DEFAULT 0,
  b5 INTEGER NOT NULL DEFAULT 0,
  b6 INTEGER NOT NULL DEFAULT 0,
  b7 INTEGER NOT NULL DEFAULT 0,
  b8 INTEGER NOT NULL DEFAULT 0,
  b9 INTEGER NOT NULL DEFAULT 0,
  cost_micros BIGINT,
  workspace_id TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (kb_id, day, kind, model, tenant_id, principal, channel, workspace_id)
);
"""

_KEYS = ("kb_id", "day", "kind", "model", "tenant_id", "principal", "channel", "workspace_id")
_PRIMARY = "PRIMARY KEY (" + ", ".join(_KEYS) + ")"
_SUMS = (
    "requests",
    "errors",
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "reasoning_tokens",
    "duration_ms",
    *(f"b{i}" for i in range(10)),
)
_COLUMNS = (*_KEYS[:-1], *_SUMS, "cost_micros", "workspace_id")
_FROZEN = (
    "CAST(ROUND(usage_daily.input_tokens * ? + usage_daily.output_tokens * ? "
    "+ usage_daily.cached_input_tokens * ?) AS BIGINT)"
)
_UPSERT = (
    f"INSERT INTO usage_daily({','.join(_COLUMNS)}) VALUES({','.join('?' * len(_COLUMNS))}) "
    f"ON CONFLICT({','.join(_KEYS)}) DO UPDATE SET "
    + ", ".join(f"{name}=usage_daily.{name}+excluded.{name}" for name in _SUMS)
    + ", cost_micros = CASE WHEN usage_daily.cost_micros IS NULL AND excluded.cost_micros IS NULL "
    f"THEN NULL ELSE COALESCE(usage_daily.cost_micros, {_FROZEN}, 0) "
    "+ COALESCE(excluded.cost_micros, 0) END"
)


class PartialWrite(Exception):
    def __init__(self, remaining: dict[tuple[str, ...], Any], cause: BaseException) -> None:
        super().__init__(f"{len(remaining)} usage row(s) not written: {cause}")
        self.remaining = remaining
        self.cause = cause


def add(
    state: Any,
    kb_id: str,
    rows: dict[tuple[str, ...], Any],
    price_of: Any = None,
) -> None:
    keys = list(rows)
    for index, key in enumerate(keys):
        try:
            price = price_of(key[2]) if price_of is not None else None
            _add_one(state, kb_id, key, rows[key], price)
        except Exception as exc:
            raise PartialWrite({k: rows[k] for k in keys[index:]}, exc) from exc


def _add_one(state: Any, kb_id: str, key: tuple[str, ...], totals: Any, price: Any = None) -> None:
    day, kind, model, tenant, principal, channel, *rest = key
    workspace = str(rest[0]) if rest else ""
    sums = (
        totals.requests,
        totals.errors,
        totals.input_tokens,
        totals.output_tokens,
        totals.cached_input_tokens,
        totals.reasoning_tokens,
        totals.duration_ms,
        *totals.buckets,
    )
    cost = getattr(totals, "cost_micros", None)
    fresh, written, cached = _rates(price)
    state.execute(
        _UPSERT,
        (
            kb_id,
            day,
            kind,
            model,
            tenant,
            principal,
            channel,
            *(max(0, v) for v in sums),
            None if cost is None else max(0, int(cost)),
            workspace,
            fresh,
            written,
            cached,
        ),
    )


def _rates(price: Any) -> tuple[float | None, float | None, float | None]:
    if price is None:
        return None, None, None
    fresh, written, cached = price
    if fresh is None and written is None:
        return None, None, None
    fresh = fresh or 0.0
    return fresh, written or 0.0, cached if cached is not None else fresh


APPEND_ONLY = "usage_daily is append-only, a usage total is never deleted or lowered"
_LOWERED = " OR ".join(
    [*(f"NEW.{key} IS DISTINCT FROM OLD.{key}" for key in _KEYS)]
    + [f"NEW.{name} < OLD.{name}" for name in _SUMS]
    + [
        "(OLD.cost_micros IS NOT NULL AND "
        "(NEW.cost_micros IS NULL OR NEW.cost_micros < OLD.cost_micros))"
    ]
)
_PG_FUNCTION = f"""CREATE OR REPLACE FUNCTION pheasant_usage_daily_append_only() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
  IF TG_OP = 'UPDATE' AND NOT ({_LOWERED}) THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION '{APPEND_ONLY}';
END
$fn$"""
_PG_TRIGGERS = {
    "usage_daily_append_only": (
        "CREATE OR REPLACE TRIGGER usage_daily_append_only BEFORE UPDATE OR DELETE "
        "ON usage_daily FOR EACH ROW EXECUTE FUNCTION pheasant_usage_daily_append_only()"
    ),
    "usage_daily_no_truncate": (
        "CREATE OR REPLACE TRIGGER usage_daily_no_truncate BEFORE TRUNCATE "
        "ON usage_daily FOR EACH STATEMENT EXECUTE FUNCTION pheasant_usage_daily_append_only()"
    ),
}


def protect(store: Any) -> None:
    columns = store.backend.table_columns("usage_daily")
    if columns and "cost_micros" not in columns:
        store.conn.execute("ALTER TABLE usage_daily ADD COLUMN cost_micros BIGINT")
        store.conn.commit()
    if columns and "workspace_id" not in columns:
        store.conn.execute(
            "ALTER TABLE usage_daily ADD COLUMN workspace_id TEXT NOT NULL DEFAULT ''"
        )
        store.conn.commit()
    key = store.rows(
        "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'usage_daily'::regclass AND contype = 'p'",
        (),
    )
    if key and "workspace_id" not in str(key[0]["def"]):
        store.conn.execute(f"ALTER TABLE usage_daily DROP CONSTRAINT {key[0]['conname']}")
        store.conn.execute(f"ALTER TABLE usage_daily ADD {_PRIMARY}")
        store.conn.commit()
    store.conn.execute(_PG_FUNCTION)
    store.conn.commit()
    present = {
        str(row["tgname"])
        for row in store.rows(
            "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE c.relname = 'usage_daily' AND NOT t.tgisinternal",
            (),
        )
    }
    if set(_PG_TRIGGERS) <= present:
        return
    for statement in _PG_TRIGGERS.values():
        store.conn.execute(statement)
    store.conn.commit()


def freeze_costs(state: Any, kb_id: str, prices: dict[str, Any]) -> int:
    changed = 0
    for model, price in prices.items():
        fresh, written, cached = _rates(price)
        if fresh is None:
            continue
        frozen = _FROZEN.replace("usage_daily.", "")
        _, count = state.backend.statement(
            f"UPDATE usage_daily SET cost_micros = {frozen} "
            "WHERE kb_id=? AND model=? AND cost_micros IS NULL",
            (fresh, written, cached, kb_id, model),
        )
        state.backend.commit()
        changed += count
    return changed


def window(
    state: Any, kb_id: str, first_day: str, last_day: str, workspace: str | None = None
) -> list[dict[str, Any]]:
    scoped = "" if workspace is None else " AND workspace_id=?"
    found = state.rows(
        f"SELECT {','.join(_COLUMNS)} FROM usage_daily "
        f"WHERE kb_id=? AND day>=? AND day<=?{scoped} ORDER BY day",
        (kb_id, first_day, last_day, *(() if workspace is None else (workspace,))),
    )
    return [dict(row) for row in found]


def sample(
    state: Any,
    kb_id: str,
    day: str,
    kind: str,
    value: int,
    workspace: str = "",
    channel: str = "internal",
) -> bool:
    _, count = state.backend.statement(
        "INSERT INTO usage_daily(kb_id, day, kind, model, tenant_id, principal, channel, "
        "requests, workspace_id) VALUES(?,?,?,'','','',?,?,?) "
        f"ON CONFLICT({','.join(_KEYS)}) DO NOTHING",
        (kb_id, day, kind, channel, max(0, int(value)), workspace),
    )
    state.backend.commit()
    return bool(count)
