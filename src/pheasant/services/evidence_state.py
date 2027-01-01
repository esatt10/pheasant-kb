from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)


def _digest(table: str, *columns: str) -> str:
    joined = ", '|', ".join(columns)
    return f"SELECT COUNT(*) AS n, SUM(hashtextextended(CONCAT({joined}), 0)) AS h FROM {table}"


_QUERIES = (
    _digest("artifacts", "id", "source_id", "sha256", "acl", "status", "last_indexed_at"),
    _digest("archived_documents", "source_id", "relative_path", "archived_at"),
    _digest("removed_sources", "source_id", "removed_at"),
    _digest("private_scopes", "source_id", "path_prefix", "owner_principal"),
    _digest("source_watermark", "source_id", "seq", "lance_version", "committed_at"),
    _digest("graph_generations", "kb_id", "generation_id"),
    _digest("corrections", "id", "kb_id", "created_at"),
    _digest("region_settings", "kb_id", "section", "data_json"),
)
_RECORDS = (
    "SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE valid_until <= ?) AS ended, "
    "COUNT(*) FILTER (WHERE valid_from <= ?) AS begun, "
    "SUM(hashtextextended(CONCAT(record_id, '|', valid_from, '|', valid_until, '|', "
    "subsumed_by, '|', tier), 0)) AS h FROM memory_records"
)


def token(context: Any, principal: str | None) -> str | None:
    from pheasant.security.idp import fresh_idp_groups

    state = context.state
    now = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        found: list[Any] = [
            [str(value) for value in dict(state.rows(sql, ())[0]).values()] for sql in _QUERIES
        ]
        found.append([str(value) for value in dict(state.rows(_RECORDS, (now, now))[0]).values()])
        security = getattr(context.config, "security", None)
        if principal:
            groups = fresh_idp_groups(state, principal, getattr(security, "idp", None))
            found.append(sorted(groups))
        if (searcher := getattr(context, "searcher", None)) is not None:
            found.append(searcher.ranking_parameters().describe())
    except Exception:
        logger.debug("the evidence state could not be read", exc_info=True)
        return None
    canonical = json.dumps(found, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
