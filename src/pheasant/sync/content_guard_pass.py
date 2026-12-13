"""The sensitive content guard as a step of one source's sync.

``security/content_guard.py`` decides what a document's text holds; this
module is where a sync acts on it, kept in its own module the way
``vanished.py`` and ``archived.py`` are so the step reads on its own. The
engine builds one :class:`GuardPass` per source per sync (one policy read,
one read of the decisions and of which documents already carry findings),
then asks it about each document it is about to commit.

Cost on the commit path: nothing at all when the guard is off; otherwise one
pass of the detectors over the text of each *changed* document (unchanged
documents are skipped before they are read, as before), and a findings write
only for a document that has findings or had them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pheasant.persistence import guard_tables
from pheasant.registry.kb_names import owner_of
from pheasant.security import content_guard

logger = logging.getLogger(__name__)

#: How many held documents a sync's details name.
HELD_REPORT_LIMIT = 50


@dataclass
class Decision:
    #: The document to commit (masked when anything was), or ``None`` to keep
    #: it out of the index.
    parsed: Any
    #: Whether its stored bytes may be served as they are (no masked value).
    keep_media: bool = True


@dataclass
class GuardPass:
    engine: Any
    source_name: str
    kb_id: str
    scanner: content_guard.Scanner
    flagged: set[str]
    decisions: dict[str, dict[str, Any]]
    held: list[tuple[str, str]] = field(default_factory=list)
    masked_documents: int = 0
    masked_values: int = 0
    exception_findings: int = 0
    kept: set[str] = field(default_factory=set)
    held_ids: set[str] = field(default_factory=set)

    @classmethod
    def for_source(cls, engine: Any, source: Any, connector: Any) -> GuardPass | None:
        """The guard for this source's sync, or ``None`` when it is off."""

        config = engine.config
        configured = config.knowledge_base_id
        base = content_guard.config_policy(config)
        if not base.enabled and not _has_row(engine.state, configured):
            # Off in config and never switched on at runtime: one cheap read,
            # and nothing else this sync differs by.
            return None
        kb_id = owner_of(source.name, configured)
        policy = content_guard.resolve(engine.state, configured, kb_id, base)
        if not policy.enabled:
            return None
        exception = getattr(connector, "content_guard_exception", None)
        try:
            salt = guard_tables.salt(engine.state)
            flagged = guard_tables.flagged_artifacts(engine.state, kb_id, source.name)
            decisions = guard_tables.decisions(engine.state, kb_id, source.name)
        except Exception:  # noqa: BLE001 - a store without the tables: guard off, said so
            logger.warning("%s: content guard tables unavailable; guard skipped", source.name)
            return None
        return cls(
            engine,
            source.name,
            kb_id,
            content_guard.Scanner(policy, salt=salt, exception=exception),
            flagged,
            decisions,
        )

    def check(self, parsed: Any) -> Decision:
        verdict = self.scanner.inspect(parsed)
        outcome = verdict.outcome
        decision = self.decisions.get(parsed.relative_path)
        if (
            verdict.kept_out
            and decision
            and decision.get("decision") == "release"
            and decision.get("sha256") == parsed.sha256
        ):
            outcome = "released"
        self.exception_findings += sum(1 for f in verdict.findings if f.exception)
        if verdict.findings or parsed.id in self.flagged:
            guard_tables.replace_findings(
                self.engine.state,
                self.kb_id,
                artifact_id=parsed.id,
                source_id=self.source_name,
                relative_path=parsed.relative_path,
                sha256=parsed.sha256,
                outcome=outcome,
                findings=verdict.findings,
            )
            if verdict.findings:
                self.flagged.add(parsed.id)
            else:
                self.flagged.discard(parsed.id)
        if outcome in {"hold", "block"}:
            self.held.append((parsed.relative_path, outcome))
            self.held_ids.add(parsed.id)
            logger.warning(
                "%s: held %s out of the index (sensitive content, %s)",
                self.source_name,
                parsed.relative_path,
                outcome,
            )
            return Decision(None, keep_media=False)
        self.kept.add(parsed.id)
        if verdict.masked:
            self.masked_documents += 1
            self.masked_values += verdict.masked
        return Decision(verdict.parsed, keep_media=not verdict.masked)

    def keep_out(self, parsed: Any, artifacts: dict[str, Any]) -> int:
        """Take a held document's earlier version out of the index, if any."""

        rows = self.engine.state.rows(
            "SELECT id, relative_path, git_branch FROM artifacts WHERE source_id=? AND id=?",
            (self.source_name, parsed.id),
        )
        if not rows:
            artifacts.pop(parsed.relative_path, None)
            return 0
        vanished = [(str(r["id"]), str(r["relative_path"]), r["git_branch"]) for r in rows]
        engine = self.engine
        with engine._sync_mutex:
            engine._ensure_persisted_graph_loaded()
            engine.state.delete_artifacts([v[0] for v in vanished])
            engine.graph_builder.remove_vanished_artifacts(self.source_name, vanished)
            artifacts.pop(parsed.relative_path, None)
        return len(vanished)

    def finish(self, artifacts: dict[str, Any]) -> dict[str, Any]:
        """Drop findings of documents no longer indexed or held; the sync's details."""

        present = {
            str(entry.get("artifact_id"))
            for entry in artifacts.values()
            if isinstance(entry, dict) and entry.get("artifact_id")
        }
        stale = self.flagged - present - self.kept - self.held_ids
        if stale:
            guard_tables.clear_findings(self.engine.state, self.kb_id, stale)
        details: dict[str, Any] = {}
        if self.masked_documents:
            details["guard_masked"] = {
                "documents": self.masked_documents,
                "values": self.masked_values,
            }
        if self.held:
            details["guard_held"] = {
                "count": len(self.held),
                "documents": [
                    {"relative_path": path, "outcome": outcome}
                    for path, outcome in self.held[:HELD_REPORT_LIMIT]
                ],
            }
        if self.exception_findings:
            details["guard_exception"] = {
                "exception": content_guard.GTM_EXCEPTION,
                "findings": self.exception_findings,
            }
        return details


def _has_row(state: Any, kb_id: str) -> bool:
    try:
        rows = state.rows(
            "SELECT 1 FROM region_settings WHERE section=? LIMIT 1", (content_guard.SECTION,)
        )
    except Exception:  # noqa: BLE001
        return False
    return bool(rows)
