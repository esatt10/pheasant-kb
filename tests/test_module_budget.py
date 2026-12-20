"""A ratchet on module size, while the extraction that fixes it waits.

Fifteen files exceed 1,000 lines and the top five hold roughly a fifth of the
codebase. The review's fix is to split them by bounded context — `app.py` into
one router per plane, `schema.py` into one module per section — and it is
explicit that this is much easier *after* the application-service layer is
extracted, because that extraction is what reveals the seams. Splitting them
first would be guessing at the seams and then living with the guess.

So the split is not here. What is here is the property that makes waiting
safe: **the ratchet only moves one way.** These files are the ones every
feature touches, which is exactly why they grow, and a budget that is checked
only when somebody remembers is not a budget.

Two rules, and the second is the one that matters:

* A **new** module may not be born over the threshold. There is no reason for
  one, and it is the cheapest possible moment to say so.
* An **existing** oversized module may not grow. Each is pinned at a ceiling a
  little above where it stands; a change that pushes one past its ceiling has
  to take something out first, or split the file, or make an explicit decision
  to raise the number in this file — which is a line in a diff a reviewer sees,
  rather than a gradual drift nobody does.

The ceilings are headroom, not targets. Lowering one as a module shrinks is
always welcome and never required.
"""

from __future__ import annotations

import pytest

from tests.conftest import REPO_ROOT

SOURCE_ROOT = REPO_ROOT / "src" / "pheasant"

#: Where a *new* module starts needing a reason. Soft in the sense that the
#: table below exempts what already exists; hard for anything new.
THRESHOLD = 800

#: The modules already over the line, each with a ceiling above its current
#: size. Ratchet: lower these as the files shrink, and treat raising one as a
#: decision rather than a formality.
#:
#: `api/app.py` is the one to watch — it is the finding's headline. The
#: service-layer extraction has now taken its first bite (the retrieval and
#: graph operations moved to `services/`, and both surfaces call them), which
#: is why its ceiling and `mcp_server/tools.py`'s are lower than they were.
#: Lowering a ceiling after a split is what makes the ratchet mean anything:
#: the space the extraction freed is not left available for the next feature.
CEILINGS: dict[str, int] = {
    "analytics.py": 1100,
    # Lowered from 5500 when a background sync's job bookkeeping moved to
    # `sync/background_jobs.py`, shared with the startup sync and the beat.
    "api/app.py": 5480,
    "assistant/chat.py": 950,
    # The latency candidate adds evidence authorization, two-phase hydration,
    # request-bounded retrieval and combined evidence/answer handling. Keep
    # these cohesive with their owning retriever/workflow and hold a fixed cap.
    "assistant/retrieval.py": 1650,
    "assistant/workflows/agentic.py": 1600,
    # The refusal vocabulary: the readiness contract publishes its code table
    # by reading this one module (a refusal defined elsewhere is a code no
    # client can learn, CLAUDE.md traps), so it is one unit by necessity.
    # Crossed 800 with `DEEP_RESEARCH_BUSY`; new refusals are short classes.
    # Raised to 821 when knowledge gaps' two refusals (#188) met the pooled
    # knowledge bases' re-export of `services/kb_errors.py` (#190), then to
    # 834 for ask-as-you-add's `UnknownAttachment` (#191) beside them; 835 on
    # 2026-12-12 for the re-export of live sources' `services/live_errors.py`,
    # 836 on 2026-12-13 for conflict review's `services/answer_errors.py`,
    # 837 the same day for the content guard's `services/guard_errors.py`,
    # 838 on 2026-12-14 for stewardship's `services/stewardship_errors.py`,
    # 839 on 2026-12-15 for the entity registry's `services/entity_errors.py`.
    "services/errors.py": 839,
    # The one answer operation behind HTTP, the stream and MCP (rule 13), so
    # what every answer gets lands here. Crossed 800 with ask-as-you-add's
    # attachments and next questions; the work itself is in
    # `services/attachments.py` and `services/source_guides.py`. Raised to
    # 830 on 2026-12-12 for live sources (keys taken off a question, the live
    # report); the work is in `services/live_sources.py`. 831 on 2026-12-13
    # for answer reuse, conflicts and receipts (the work is in
    # `services/answer_extras.py`). 833 on 2026-12-13 for the knowledge base
    # a request names being bound for the whole answer (the work is
    # `kb_scope.binds_request`).
    "services/assistant.py": 833,
    # Live sources (2026-12-12) crossed 800 in four modules by a handful of
    # lines each: a `live` argument passed through, the arm's merge, the
    # per-query keys of a batch and the metrics registration. The work itself
    # is in `federation/` and `services/live_sources.py`.
    "assistant/answering.py": 805,
    # 820 on 2026-12-13 for Team ready's `withheld` count (the work is
    # `security/acl.withheld`).
    "search/hybrid.py": 820,
    # Lowered from 850 on 2026-12-14: a search's live-source keying moved to
    # `services/live_sources.for_search` beside the web arm's plumbing
    # (`services/agentic_web.plan_search` / `finish_search`).
    "services/retrieval.py": 835,
    "telemetry/metrics.py": 805,
    # Raised to 3206 for `backup`/`restore` refusing a Postgres region (whose
    # data is not under /state) with the refusal text `persistence/backup.py`
    # owns, instead of writing an archive that holds none of it.
    # Lowered from 3206 when the drainer's progress hook moved to
    # `sync/background_jobs.py`.
    "cli.py": 3204,
    # Typed query budgets, admission, and MCP request-size validation belong
    # with their dataclass settings; this explicit raise accounts for that field.
    # Raised by 14 for the vector store's resident/ANN settings (seven fields,
    # one comment line each; their rationale lives in search/vector_*.py).
    # Raised by 10 for `ingestion.extractor.html_chrome`: one field, its
    # validation, and the docstring paragraph every extractor setting carries;
    # the rules themselves live in `ingestion/html_text.py`.
    # Raised by 7 for `pheasant.defaults` and the two lines that lay a config
    # over the table it names; the table itself is `config/flagship.py`.
    # Raised by 3 for `assistant.voice`: its import, the nested field and its
    # comment line; the section itself is `config/assistant_voice.py`.
    # Raised by 14 for the sync pipeline's six `sources[].sync` fields
    # (schedule, paused, pipeline, the pacing three) and their docstring: they
    # are per-source settings, so they live on `SourceSyncSettings`.
    # + security.connections and connector.connection (the section itself is
    # `config/connections.py`).
    "config/schema.py": 2160,  # learning policies moved to config/artifact_learning.py
    "evaluation/metrics.py": 1450,
    "evaluation/runner.py": 1500,
    "evaluation/store.py": 955,  # + per-knowledge-base run requests (2026-12-13)
    "graph/enrichment.py": 1000,
    "ingestion/taxonomy.py": 1100,
    # Lowered from 950 when the shared snapshot store moved to `job_snapshots.py`.
    # Raised by 3 for the job-clear client taking a managed identity
    # (`security/service_auth.py` holds the rule).
    # Raised by 4 for `Job.origin`, which Activity shows as who started the
    # work (`telemetry/interactions.current_modality` reads it).
    "jobs.py": 807,
    # Raised from 1300 for `get_region_status`, registered from its own
    # module (`mcp_server/region_tools.py`) like every newer plane.
    # Raised from 1303 for register_source's `connection` argument; the
    # connection tools register from `mcp_server/connection_tools.py`.
    # Raised from 1310 on 2026-12-14 for search_context's `web` and
    # list_knowledge_bases' `access` (the work is `services/agentic_web.py`
    # and `services/kb_access.py`).
    "mcp_server/server.py": 1315,
    # Raised from 2050: the ConnectionTools mixin in the base list, and
    # register_source's `connection` (checked in `connection_tools.py`).
    "mcp_server/tools.py": 2059,
    # Same domain implementations, relocated from memory; legacy modules are adapters.
    "artifacts/formation.py": 1150,
    "artifacts/store.py": 950,
    # Raised from 1050 for the readiness plane's two tables. Deliberate, and
    # the one raise that is not a smell: this file *is* the DDL, so 68 lines
    # of `CREATE TABLE` for `ingest_receipts` and `snapshot_seals` have
    # nowhere better to be — the split this ratchet wants for `schema.py` is
    # one module per section, which is a change to `schema_for` and
    # `columns_of`, not to where a table is declared. The receipt ledger's
    # *code* did move out of `state_store.py` in the same change, which is
    # the split this test is actually asking for.
    # Raised to 1115 for `archived_documents`, the per-document tombstone, on
    # the same grounds: a table's DDL belongs in the file that declares tables.
    # Raised to 1124 for `sync_runs` (a running sync and its cancel request),
    # on those grounds again; its code lives in `sync/cancellation.py`.
    # Raised to 1151 for `auth_tokens` and `oauth_clients` (credentials the
    # region issued, MCP clients registered), the same grounds; their code
    # lives in `persistence/auth_tokens.py`.
    # Raised to 1153 for `idx_sync_events_source`, the per-source lookup
    # `describe_source` and `wait_for_sync` make; DDL belongs here.
    # Raised to 1154 for `idx_artifacts_source`: nothing indexed artifacts by
    # source, and the taxonomy reads a source's version on every level.
    # Raised to 1168 for `answer_streams`, a streamed answer kept for a
    # reader who reconnects; DDL belongs here, its code in
    # `services/answer_resume.py`.
    # Raised to 1183 for `saved_artifacts` (composed files and saved reports,
    # kept until deleted) and its owner index; its code lives in
    # `services/artifacts.py`.
    # Durable jobs, immutable artifact versions, publication pointers and source adoption.
    # Raised to 1263 for the hook that appends tables' DDL kept beside their
    # own modules (`persistence/access_grants.py`, `usage_ledger.py`): new
    # tables go there, not here.
    # + chunks.page_start/page_end, the pages a chunk is on (graph/provenance.py).
    # + durable_jobs.dismissed_at; + kb_id on evaluation, watches and harness runs.
    "persistence/schema.py": 1285,  # + document_timings; + commit fence (DDL in commit_fence.py)
    # The SQLite and Postgres backends are one unit: the shared interface and
    # its two implementations. Crossed 800 with the Postgres read path's
    # dropped-connection discard and pool check before a retry.
    "persistence/backends.py": 815,
    # Lowered from 1800 when the derived-index migrations moved to
    # `persistence/derived_indexes.py`.
    # Raised from 1799 for the chunk page columns: their guarded ALTER on both
    # backends, their `required` entry and the insert's two named parameters.
    "persistence/state_store.py": 1819,  # + saved_artifacts columns, + connections in `required`
    # Lowered from 1400 when `VectorIndexer` moved to `search/vector_indexer.py`.
    # The bounded query embedding cache, single-flight registry and query-only
    # retry policy now live with the existing vector cache and embedder.
    # The OpenAI-spec HTTP client moved to `search/embedding_client.py`.
    "search/vector_store.py": 1318,  # + covers(): a write token's read floor; + index_backlog()
    "setup_wizard.py": 2271,  # + the artifacts, models and fleet sections (rule 11)
    # Lowered from 2800 when the preparation types and the process worker's
    # entry point moved to `sync/preparation.py`. Raised from 2780 for the
    # removed-source tombstone guard in `_source`/the enabled-source walk.
    # Raised to 2795 for the archived-document step's two call sites; the step
    # itself lives in `sync/archived.py`, beside `sync/vanished.py`.
    # Raised to 2870 for cancelling a sync and surviving an unreadable item.
    # The steps live beside the others -- the cancelled pass, the run row and
    # the disabled-source skip in `sync/cancellation.py`, the read failures in
    # `sync/preparation.py` -- and what stays is the loop's own wiring: the run
    # in the write lock's `with`, the per-item check and failure note, the two
    # call sites, and the look-ahead executors cancelling unstarted work when
    # the loop stops early, which only the executors can do.
    # Raised to 2895 for the node-index reconcile: two call sites (after a
    # source is saved, and after a killed predecessor) and the method that
    # picks the truth this process holds -- saved rows, or the working graph
    # only when it is loaded. The reconcile itself is in `search/node_index.py`.
    # Raised from 2895: the engine installs its state store as the place
    # this process reads connected accounts from (`connections/resolve.py`).
    # Raised from 2900 by the chunk rows' two page fields.
    # Raised from 2902 by the content guard's step (`sync/content_guard_pass.py`):
    # built once per source, one screen per document, its removals counted.
    # + doc timings; + per-source checkpoints and the commit fence; + visible-first
    # linking (2026-12-15: the rest of it is sync/reconcile.py)
    "sync/engine.py": 2958,
    "sync/queue.py": 1050,
    "telemetry/interactions.py": 1350,
    "tuning/runner.py": 1450,
    "tuning/store.py": 950,
}


def _line_counts() -> dict[str, int]:
    return {
        path.relative_to(SOURCE_ROOT).as_posix(): len(path.read_text(encoding="utf-8").splitlines())
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
    }


def test_no_new_module_is_born_oversized() -> None:
    """Anything not already on the list has to fit."""

    offenders = {
        name: count
        for name, count in _line_counts().items()
        if count > THRESHOLD and name not in CEILINGS
    }
    assert not offenders, (
        f"new modules over {THRESHOLD} lines: {offenders}. Split it, or — if it genuinely "
        "belongs as one unit — add it to CEILINGS with a note saying why, so the exception "
        "is a reviewed line rather than a silent one."
    )


@pytest.mark.parametrize("name", sorted(CEILINGS))
def test_an_oversized_module_does_not_grow(name: str) -> None:
    """The ratchet. These are the files every feature touches."""

    counts = _line_counts()
    if name not in counts:
        pytest.skip(f"{name} no longer exists — remove it from CEILINGS")
    ceiling = CEILINGS[name]
    assert counts[name] <= ceiling, (
        f"{name} is {counts[name]} lines, over its {ceiling}-line ceiling. Take something "
        "out, split the file, or raise the ceiling deliberately — a 5,000-line module "
        "cannot be reviewed as a unit, and a diff cannot show you that the block you just "
        "wrote already exists 2,000 lines up."
    )


def test_the_ceilings_are_not_far_above_reality() -> None:
    """A ceiling with a thousand lines of slack is not a ratchet.

    Keeps the table honest as files shrink: an entry that has drifted far above
    its module is one nobody has lowered, and it stops constraining anything
    long before anyone notices.
    """

    counts = _line_counts()
    slack = {
        name: ceiling - counts[name]
        for name, ceiling in CEILINGS.items()
        if name in counts and ceiling - counts[name] > 400
    }
    assert not slack, (
        f"these ceilings have drifted far above their modules: {slack}. Lower them — the "
        "ratchet is only as tight as its loosest entry."
    )


def test_the_headline_module_is_tracked() -> None:
    """`api/app.py` is the finding's headline and the one the service-layer
    extraction exists to move. If it ever leaves this table, that should be
    because it got smaller."""

    assert "api/app.py" in CEILINGS
