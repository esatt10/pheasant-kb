from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pheasant.persistence import guard_tables, workspace_rls
from pheasant.registry.kb_names import owner_of
from pheasant.security import content_guard

logger = logging.getLogger(__name__)

HELD_REPORT_LIMIT = 50


@dataclass
class Decision:
    parsed: Any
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
    masked_ids: set[str] = field(default_factory=set)
    keep_media: bool = True
    removed: int = 0

    @classmethod
    def for_source(cls, engine: Any, source: Any, connector: Any) -> GuardPass | Off:
        config = engine.config
        configured = config.knowledge_base_id
        base = content_guard.config_policy(config)
        if not base.enabled and not _has_row(engine.state, configured):
            return Off()
        kb_id = owner_of(source.name, configured)
        workspace = (
            configured
            if kb_id == configured
            else workspace_rls.workspace_of_kb(engine.state, kb_id, configured)
        )
        policy = content_guard.resolve(engine.state, workspace, kb_id, base)
        if not policy.enabled:
            return Off()
        exception = getattr(connector, "content_guard_exception", None)
        try:
            salt = guard_tables.salt(engine.state)
            flagged = guard_tables.flagged_artifacts(engine.state, kb_id, source.name)
            decisions = guard_tables.decisions(engine.state, kb_id, source.name)
        except Exception:  # noqa: BLE001 - a store without the tables: guard off, said so
            logger.warning("%s: content guard tables unavailable; guard skipped", source.name)
            return Off()
        return cls(
            engine,
            source.name,
            kb_id,
            content_guard.Scanner(policy, salt=salt, exception=exception),
            flagged,
            decisions,
        )

    def screen(self, parsed: Any, artifacts: dict[str, Any]) -> Any:
        decision = self.check(parsed)
        self.keep_media = decision.keep_media
        if decision.parsed is None:
            self.removed += self.keep_out(parsed, artifacts)
        return decision.parsed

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
            self.masked_ids.add(parsed.id)
            self.masked_documents += 1
            self.masked_values += verdict.masked
        return Decision(verdict.parsed, keep_media=not verdict.masked)

    def keep_out(self, parsed: Any, artifacts: dict[str, Any]) -> int:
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

    def finish(self, artifacts: dict[str, Any], details: dict[str, Any]) -> int:
        details.update(self.summary(artifacts))
        return self.removed

    def summary(self, artifacts: dict[str, Any]) -> dict[str, Any]:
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


class Off:
    keep_media = True

    def screen(self, parsed: Any, artifacts: dict[str, Any]) -> Any:
        return parsed

    def finish(self, artifacts: dict[str, Any], details: dict[str, Any]) -> int:
        return 0


def _has_row(state: Any, kb_id: str) -> bool:
    try:
        rows = state.rows(
            "SELECT 1 FROM region_settings WHERE section=? LIMIT 1", (content_guard.SECTION,)
        )
    except Exception:  # noqa: BLE001
        return False
    return bool(rows)
