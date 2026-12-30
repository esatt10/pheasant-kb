from __future__ import annotations

import logging
import re
import time
from typing import Any

from pheasant.persistence import workspace_scope

logger = logging.getLogger(__name__)

LABEL_INDEX = "idx_graph_nodes_label_parts"
FUNCTION = "pheasant_label_parts"
LONGEST_LABEL = 2000
LONG = "long label"
RECHECK_SECONDS = 60.0

_BODY = f"""
CREATE OR REPLACE FUNCTION public.{FUNCTION}(label text) RETURNS tsvector
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE COST 1000 {{mark}} AS $body$
DECLARE said text; most integer;
BEGIN
  IF label IS NULL THEN RETURN NULL; END IF;
  said := lower(label);
  most := length(said);
  IF most > {LONGEST_LABEL} THEN RETURN array_to_tsvector(ARRAY['{LONG}']); END IF;
  RETURN array_to_tsvector(ARRAY(
    SELECT DISTINCT substr(said, at, size) FROM generate_series(1, most) at,
    generate_series(2, 3) size WHERE at + size - 1 <= most));
END $body$
"""


def install(store: Any) -> None:
    held = store.rows(
        "SELECT proleakproof AS ok FROM pg_proc WHERE oid = to_regprocedure(?)",
        (f"public.{FUNCTION}(text)",),
    )
    role = store.rows("SELECT rolsuper AS ok FROM pg_roles WHERE rolname = current_user")
    superuser = bool(role and role[0]["ok"])
    if held and (held[0]["ok"] or not superuser):
        return
    store.conn.execute(_BODY.format(mark="LEAKPROOF" if superuser else ""))
    store.conn.commit()
    if not superuser and workspace_scope.REGION.enforced:
        logger.warning(
            "Row security keeps the relationship label index from being used, so every graph "
            "search reads every label. A superuser fixes it by running once in this database: "
            "ALTER FUNCTION public.%s(text) LEAKPROOF",
            FUNCTION,
        )


def usable(store: Any) -> bool:
    now = time.monotonic()
    held = getattr(store, "_label_index", None)
    if held is not None and now - held[1] < RECHECK_SECONDS:
        return held[0]
    with workspace_scope.pool(), workspace_scope.system():
        rows = store.state.rows(
            "SELECT i.indisvalid AND (p.proleakproof OR NOT c.relrowsecurity) AS ok "
            "FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid, pg_proc p "
            "WHERE i.indexrelid = to_regclass(?) AND p.oid = to_regprocedure(?)",
            (LABEL_INDEX, f"public.{FUNCTION}(text)"),
        )
    ok = bool(rows and rows[0]["ok"])
    store._label_index = (ok, now)
    return ok


def _pieces(token: str) -> set[str]:
    found: set[str] = set()
    for run in token.split("_"):
        size = min(len(run), 3)
        if size > 1:
            found.update(run[at : at + size] for at in range(len(run) - size + 1))
    return found


def query(tokens: list[str]) -> str | None:
    asked = [f"'{LONG}'"]
    for token in tokens:
        pieces = _pieces(token)
        if not pieces or not re.fullmatch(r"[a-z0-9_]+", token):
            return None
        asked.append("(" + " & ".join(f"'{piece}'" for piece in sorted(pieces)) + ")")
    return " | ".join(asked)
