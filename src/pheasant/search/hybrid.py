from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from functools import partial, wraps
from typing import Any

from pheasant.artifacts.policy import (
    MemoryPolicy,
    admits,
    load_memory_index,
    may_filter,
    resolve,
    utc_now_iso,
)
from pheasant.federation.hits import dedupe
from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.persistence import time_travel
from pheasant.search import fusion, media_hits, pack_index
from pheasant.search.criteria import (
    path_scope,
    scope_hits,
    section_matches,
    section_needle,
    source_type_map,
    stamp_source_types,
)
from pheasant.search.fair_admission import FairAdmission
from pheasant.search.fusion import Fused
from pheasant.search.graph_search import search_graph
from pheasant.search.memory_hits import annotate_memory, prefer_memory
from pheasant.search.observability import observe_search, should_sample, stage_digest
from pheasant.search.ranking import DEFAULT_RANKING, RankingParameters
from pheasant.search.text_store import SearchStore
from pheasant.search.vector_scope import scope_kwargs as _scope_kwargs
from pheasant.search.vector_store import VectorSearcher
from pheasant.search.wiki_hits import settled
from pheasant.security.authorization import scoped_principal
from pheasant.stage_clock import cut_off, staged
from pheasant.telemetry.interactions import annotate_current

logger = logging.getLogger(__name__)

VALID_MODES = {"hybrid", "text", "graph", "vector"}

MAX_RESULTS_CEILING = 500
GRAPH_ARM_SECONDS = 3.0

_TOP_LEVEL_SEARCHES = FairAdmission(4)
_POSTGRES_LEXICAL_SEARCHES = FairAdmission(2)


class ArmSkipped(Exception):
    pass


def _within(seconds: float, search: Any) -> list[dict[str, Any]]:
    from pheasant.request_budget import remaining_seconds, tightened

    with tightened(seconds):
        try:
            return search()
        except Exception as exc:
            if (remaining_seconds() or 0.0) <= seconds * 0.2:
                cut_off()
                raise ArmSkipped from exc
            raise


def held_then(state: Any, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [str(hit["chunk_id"]) for hit in hits if hit.get("chunk_id")]
    if not ids:
        return []
    clause, params = state.dialect.in_clause("id", ids)
    held = {str(r["id"]) for r in state.rows(f"SELECT id FROM chunks WHERE {clause}", params)}
    return [hit for hit in hits if str(hit.get("chunk_id") or "") in held]


def _clocked(name: str, search: Any, arm_ms: dict[str, float]) -> Any:
    def timed() -> Any:
        began = time.perf_counter()
        try:
            return search()
        finally:
            arm_ms[name] = round((time.perf_counter() - began) * 1000.0, 3)

    return timed


def _bounded_top_level_search(fn):
    @wraps(fn)
    def wrapped(self, *args, **kwargs):
        from pheasant.request_budget import DeadlineExceeded, remaining_seconds

        started = time.perf_counter()
        remaining = remaining_seconds()
        acquired = (
            _TOP_LEVEL_SEARCHES.acquire()
            if remaining is None
            else _TOP_LEVEL_SEARCHES.acquire(timeout=remaining)
        )
        from pheasant.request_budget import record_active_timing

        record_active_timing("search_admission_wait", time.perf_counter() - started)
        if not acquired:
            raise DeadlineExceeded("search admission exceeded the assistant request deadline")
        try:
            result = fn(self, *args, **kwargs)
            from pheasant.request_budget import check_active

            check_active()
            return result
        finally:
            _TOP_LEVEL_SEARCHES.release()

    return wrapped


class HybridSearch:
    def __init__(
        self,
        store: SearchStore,
        vector: VectorSearcher | None = None,
        node_index: Any = None,
        wasm_relationship_search: bool = False,
        steering_enabled: bool = False,
        default_memory_policy: str = "auto",
        usage_tracking: bool = False,
        stage_sample_rate: float = 0.0,
        observed: bool = True,
        pictures: Any = None,
        graph_budget_ms: float | None = None,
    ):
        self.store = store
        self.pictures = pictures
        self.graph_budget_ms = graph_budget_ms
        self.graph_arm_seconds = (
            float(graph_budget_ms) / 1000.0 if graph_budget_ms else GRAPH_ARM_SECONDS
        )
        self.observed = observed
        self.vector = vector
        self.node_index = node_index
        self.wasm_relationship_search = wasm_relationship_search
        self.steering_enabled = steering_enabled
        self.default_memory_policy = default_memory_policy
        self.usage_tracking = usage_tracking
        self.stage_sample_rate = float(stage_sample_rate or 0.0)

    def ranking_parameters(self) -> RankingParameters:
        resolve = getattr(self.store, "ranking_parameters", None)
        return resolve() if callable(resolve) else DEFAULT_RANKING

    @_bounded_top_level_search
    def search_context(
        self,
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        source_name: str | None = None,
        graph: SimpleMultiDiGraph | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        security: Any = None,
        section: str | None = None,
        memory: Any = None,
        steering_kinds: tuple[str, ...] | None = None,
        extra_steering_records: list[dict[str, Any]] | None = None,
        explain: bool = False,
        path_prefix: str | None = None,
        exclude: Any = None,
        exclude_sources: list[str] | None = None,
        source_names: list[str] | None = None,
        live: Any = None,
        complete: bool = False,
        arm_ms: dict[str, float] | None = None,
    ) -> dict:
        principal, principal_groups = scoped_principal(principal, principal_groups)
        mode = mode if mode in VALID_MODES else "hybrid"
        max_results = min(max(1, int(max_results or 10)), MAX_RESULTS_CEILING)

        enforced = bool(security is not None and getattr(security, "acl_enforced", False))
        policy = MemoryPolicy.parse(memory if memory is not None else self.default_memory_policy)
        past = time_travel.bound()
        if past is not None:
            graph = None
            if not policy.as_of:
                policy = replace(policy, as_of=past)
        memory_index = load_memory_index(getattr(self.store, "state", None))
        memory_now = utc_now_iso() if memory_index else None
        memory_filtered = may_filter(policy, memory_index, now=memory_now or "")
        steering = None
        steering_on = self.steering_enabled if steering_kinds is None else bool(steering_kinds)
        if steering_on and (memory_index or extra_steering_records):
            from pheasant.artifacts.steering import (
                for_caller,
                for_sources,
                load_steering,
                load_steering_records,
            )
            from pheasant.security.identity import effective_principal

            records = for_caller(
                load_steering_records(self.store.state), effective_principal(principal)
            )
            records = for_sources(
                records, [name for name in (source_name, *(source_names or ())) if name]
            )
            records.extend(extra_steering_records or [])
            steering = (
                load_steering(
                    records,
                    policy,
                    now=memory_now or utc_now_iso(),
                    enabled=True,
                    kinds=steering_kinds,
                )
                or None
            )
        sectioned = bool(section_needle(section))
        scoped = bool(path_scope(path_prefix)) or bool(exclude)
        ranking = self.ranking_parameters()
        narrowed = enforced or sectioned or scoped or memory_filtered or bool(exclude_sources)
        narrowed = narrowed or past is not None
        fetch_n = ranking.overfetch(max_results, filtering=narrowed)
        stages: dict[str, Any] | None = None
        sampled = not explain and self._sampled()
        if explain or sampled:
            stages = {
                "parameters": ranking.describe(),
                "query": {
                    "text": query,
                    "mode": mode,
                    "max_results": max_results,
                    "fetch_n": fetch_n,
                    "over_fetching": fetch_n > max_results,
                },
                "candidates": {},
                "surviving": {},
                "filters": {},
                "paths": {},
            }

        text_results: list[dict[str, Any]] = []
        graph_results: list[dict[str, Any]] = []
        vector_results: list[dict[str, Any]] = []

        jobs: dict[str, Any] = {}
        arm_names: dict[str, Any] = (
            {"source_names": list(source_names)} if source_names and not source_name else {}
        )
        if mode in {"hybrid", "text"}:

            def search_text(reach: int = fetch_n) -> list[dict[str, Any]]:
                state = getattr(self.store, "state", None)
                dialect = getattr(state, "dialect", None)
                admitted = False
                if dialect is not None:
                    from pheasant.request_budget import DeadlineExceeded, remaining_seconds

                    remaining = remaining_seconds()
                    wait_started = time.perf_counter()
                    admitted = (
                        _POSTGRES_LEXICAL_SEARCHES.acquire()
                        if remaining is None
                        else _POSTGRES_LEXICAL_SEARCHES.acquire(timeout=remaining)
                    )
                    from pheasant.request_budget import record_active_timing

                    record_active_timing(
                        "postgres_lexical_admission_wait", time.perf_counter() - wait_started
                    )
                    if not admitted:
                        raise DeadlineExceeded(
                            "PostgreSQL lexical admission exceeded the assistant request deadline"
                        )
                try:
                    return self.store.search(
                        query,
                        source_name=source_name,
                        max_results=reach,
                        section=section,
                        memory_policy=policy if memory_index else None,
                        memory_now=memory_now,
                        steering=steering,
                        **({"exclude_sources": exclude_sources} if exclude_sources else {}),
                        **({"path_prefix": path_prefix, "exclude": exclude} if scoped else {}),
                        **arm_names,
                    )
                finally:
                    if admitted:
                        _POSTGRES_LEXICAL_SEARCHES.release()

            jobs["text"] = search_text
        if mode in {"hybrid", "graph"} and graph is not None:
            hurried = mode == "hybrid" and not explain and not complete

            def search_nodes() -> list[dict[str, Any]]:
                return search_graph(
                    graph,
                    query,
                    max_results=fetch_n,
                    source_name=source_name,
                    node_index=self.node_index,
                    wasm_relationship_search=self.wasm_relationship_search,
                    **({"partial": True} if hurried and self.graph_budget_ms else {}),
                    **arm_names,
                )

            jobs["graph"] = search_nodes
            if hurried:
                jobs["graph"] = lambda: _within(self.graph_arm_seconds, search_nodes)
        held = getattr(self.store, "state", None)
        if mode in {"hybrid", "vector"} and pack_index.answers(self.vector, held):

            def search_vectors(reach: int = fetch_n, **narrow: Any) -> list[dict[str, Any]]:
                return pack_index.search(
                    self.vector,
                    held,
                    query,
                    source_name=source_name,
                    max_results=reach,
                    **_scope_kwargs(source_names, exclude_sources),
                    overfetch=ranking.filter_overfetch,
                    **narrow,
                )

            jobs["vector"] = search_vectors

        if self.pictures is not None and mode in {"hybrid", "vector"} and past is None:
            jobs[media_hits.ARM] = lambda: self.pictures.search(
                query,
                max_results=fetch_n,
                source_name=source_name,
                **_scope_kwargs(source_names, exclude_sources),
            )
        if live is not None:
            jobs = {**(jobs if live.local else {}), "live": lambda: live.run(query, max_results)}
        jobs = {name: staged(f"search:{name}", job) for name, job in jobs.items()}
        if arm_ms is not None:
            jobs = {name: _clocked(name, job, arm_ms) for name, job in jobs.items()}
        failed_arms: list[str] = []
        skipped_arms: list[str] = []
        if len(jobs) == 1:
            name, job = next(iter(jobs.items()))
            collected = {name: job()}
        else:
            with ThreadPoolExecutor(max_workers=len(jobs) or 1) as pool:
                futures = {name: pool.submit(copy_context().run, job) for name, job in jobs.items()}
                collected = {}
                for name, future in futures.items():
                    try:
                        collected[name] = future.result()
                    except Exception as exc:
                        from pheasant.request_budget import DeadlineExceeded, remaining_seconds

                        if isinstance(exc, ArmSkipped) and remaining_seconds() != 0.0:
                            logger.warning(
                                "hybrid search: the %s arm took over %.2f s and was skipped",
                                name,
                                self.graph_arm_seconds,
                            )
                            collected[name] = []
                            skipped_arms.append(name)
                            continue
                        if isinstance(exc, (ArmSkipped, DeadlineExceeded)) or (
                            remaining_seconds() is not None and (remaining_seconds() or 0) <= 0
                        ):
                            raise DeadlineExceeded(
                                "assistant request deadline exceeded during hybrid retrieval"
                            ) from exc
                        logger.warning(
                            "hybrid search: %r arm failed, degrading", name, exc_info=True
                        )
                        collected[name] = []
                        failed_arms.append(name)
        text_results = collected.get("text", [])
        graph_results = collected.get("graph", []) + collected.get(media_hits.ARM, [])
        vector_results = collected.get("vector", [])
        came = {"text": len(text_results), "vector": len(vector_results)}
        live_results, live_report = collected.get("live") or ([], [])
        from pheasant.persistence.pack_tables import partial_sources
        from pheasant.persistence.visibility import admit
        from pheasant.search.criteria import source_of
        from pheasant.search.widening import until_enough

        if past is not None:
            vector_results = held_then(self.store.state, vector_results)
        counts = (len(text_results), len(graph_results))
        all_hits = text_results + graph_results + vector_results
        state = getattr(self.store, "state", None)
        visible = admit(state, all_hits) if state is not None else all_hits
        if exclude_sources:
            excluded_sources = set(exclude_sources)
            visible = [hit for hit in visible if source_of(hit) not in excluded_sources]
        admitted = {id(hit) for hit in visible}
        text_results = [h for h in all_hits[: counts[0]] if id(h) in admitted]
        graph_results = [h for h in all_hits[counts[0] : sum(counts)] if id(h) in admitted]
        vector_results = [h for h in all_hits[sum(counts) :] if id(h) in admitted]

        if stages is not None:
            _record_arms(stages, "candidates", text_results, vector_results, graph_results)
            stages["arms_run"] = sorted(jobs)
            stages["arms_failed"] = sorted(failed_arms)
            stages["arms_skipped"] = sorted(skipped_arms)

        def _filter_stage(name: str) -> None:
            if stages is None:
                return
            before = stages["surviving"] or stages["candidates"]
            after = _arm_ids(text_results, vector_results, graph_results)
            stages["filters"][name] = {
                arm: sorted(set(before.get(arm, [])) - set(after.get(arm, [])))
                for arm in ("text", "vector", "graph")
                if set(before.get(arm, [])) - set(after.get(arm, []))
            }
            stages["surviving"] = after

        if sectioned:
            vector_results = [
                r for r in vector_results if section_matches(r.get("heading_path"), section)
            ]
            graph_results = [
                r for r in graph_results if section_matches(r.get("heading_path"), section)
            ]
            _filter_stage("section")

        if scoped:
            vector_results, graph_results = scope_hits(
                path_prefix, vector_results, graph_results, exclude=exclude
            )
            _filter_stage("path")

        if memory_index:

            def memory_admits(item: dict[str, Any]) -> bool:
                return admits(policy, resolve(item, memory_index), now=memory_now)

            vector_results = [r for r in vector_results if memory_admits(r)]
            graph_results = [r for r in graph_results if memory_admits(r)]
            _filter_stage("memory_policy")

        if enforced:
            from pheasant.security.acl import acl_subject, expand_principal, is_allowed, withheld

            identities = expand_principal(
                principal, principal_groups, getattr(security, "groups", None)
            )
            if identities is not None and principal:
                from pheasant.security.idp import fresh_idp_groups

                identities |= fresh_idp_groups(
                    self.store.state, principal, getattr(security, "idp", None)
                )
            default_public = getattr(security, "default_visibility", "public") != "private"

            def subject(item: dict[str, Any]) -> str:
                return acl_subject(
                    str(item.get("node_id") or ""), item.get("type"), item.get("artifact_id")
                )

            candidate_ids = sorted(
                {
                    subject(item)
                    for group in (text_results, vector_results, graph_results)
                    for item in group
                    if item.get("node_id")
                }
            )
            acls = self.store.state.artifact_acls(candidate_ids)
            kept_back = withheld(acls, identities, default_public)

            def visible(item: dict[str, Any]) -> bool:
                key = subject(item)
                if key not in acls:
                    return False
                return is_allowed(acls[key], identities, default_public=default_public)

            text_results = [r for r in text_results if visible(r)]
            vector_results = [r for r in vector_results if visible(r)]
            graph_results = [r for r in graph_results if visible(r)]

            def kept(name: str, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
                if name == "vector":
                    if past is not None:
                        found = held_then(self.store.state, found)
                    if sectioned:
                        found = [
                            r for r in found if section_matches(r.get("heading_path"), section)
                        ]
                    if scoped:
                        found = scope_hits(path_prefix, found, [], exclude=exclude)[0]
                    if memory_index:
                        found = [r for r in found if memory_admits(r)]
                found = admit(self.store.state, found)
                if exclude_sources:
                    found = [r for r in found if source_of(r) not in excluded_sources]
                permitted([subject(r) for r in found if r.get("node_id")])
                return [r for r in found if visible(r)]

            def permitted(names: list[str]) -> set[str]:
                acls.update(self.store.state.artifact_acls(sorted(set(names) - set(acls) - {""})))
                return {
                    name
                    for name in names
                    if name in acls
                    and is_allowed(acls[name], identities, default_public=default_public)
                }

            def wider(name: str, reach: int) -> tuple[int, list[dict[str, Any]]]:
                if name == "text":
                    found = jobs["text"](reach)
                    return len(found), found
                seen: list[int] = []

                def keep(names: list[str]) -> set[str]:
                    seen.append(len(names))
                    return permitted(names)

                found = jobs["vector"](reach, keep=keep)
                return max([len(found), *seen]), found

            first = {"text": text_results, "vector": vector_results}
            text_results, vector_results = (
                until_enough(
                    partial(wider, name),
                    partial(kept, name),
                    first=first[name],
                    came=came[name],
                    reach=fetch_n,
                    wanted=max_results,
                )
                if name in jobs
                else first[name]
                for name in ("text", "vector")
            )
            _filter_stage("acl")

        text_results, vector_results, graph_results = settled(
            getattr(self.store, "state", None),
            (text_results, vector_results, graph_results),
            partial(is_allowed, identities=identities, default_public=default_public)
            if enforced
            else None,
        )

        if memory_index and policy.mode == "prefer":
            text_results, vector_results, graph_results = prefer_memory(
                text_results, vector_results, graph_results, memory_index, max_results
            )

        source_types = source_type_map(getattr(self.store, "state", None))
        for group in (text_results, vector_results, graph_results):
            stamp_source_types(group, source_types)

        text_results, vector_results, graph_results = media_hits.placed(
            getattr(self.pictures, "config", None),
            state,
            query,
            text_results,
            vector_results,
            graph_results,
        )
        graph_results, picture_results = media_hits.split(graph_results)
        if stages is not None and not stages["surviving"]:
            stages["surviving"] = dict(stages["candidates"])
        results = _merge_rrf(
            text_results,
            vector_results,
            graph_results,
            max_results,
            ranking,
            collect=stages,
            live=dedupe(live_results, text_results + vector_results) if live_results else None,
            unmeant=partial_sources(state) if state is not None else frozenset(),
            pictures=picture_results,
            path_prefix=path_prefix,
        )
        media_hits.finish(state, query, results, picture_results)
        if memory_index:
            annotate_memory(results, memory_index, policy)
            if self.usage_tracking:
                self.store.state.record_memory_use(
                    sorted(
                        {
                            str(item["memory"]["record_id"])
                            for item in results
                            if item.get("memory") and item["memory"].get("record_id")
                        }
                    ),
                    memory_now,
                )
        payload = {
            "query": query,
            "knowledge_base": knowledge_base,
            "mode": mode,
            "results": results,
            "counts": {
                "text": len(text_results),
                "graph": len(graph_results),
                "vector": len(vector_results),
                "returned": len(results),
            },
        }
        if media_hits.ARM in jobs:
            payload["counts"][media_hits.ARM] = len(picture_results)
        if live is not None:
            payload["counts"]["live"], payload["live"] = len(live_results), live_report
        if failed_arms:
            payload["arm_failures"] = sorted(failed_arms)
        if skipped_arms:
            payload["arms_skipped"] = sorted(skipped_arms)
        if enforced and kept_back:
            payload["withheld"] = kept_back
        if memory_index:
            payload["memory_policy"] = policy.as_dict()
        if steering:
            payload["memory_steering"] = steering.describe()
        if stages is not None:
            stages["returned"] = [_identity(item) for item in results]
            _record_paths(stages, text_results, vector_results, graph_results, results)
            if steering:
                stages["query"]["steering"] = steering.describe()
            if not sampled:
                payload["stages"] = stages
        if self.observed:
            observe_search(payload, stages)
        if sampled and stages is not None:
            annotate_current("retrieval_stages", stage_digest(payload, stages))
        return payload

    def _sampled(self) -> bool:
        if self.stage_sample_rate <= 0.0:
            return False
        try:
            from pheasant.telemetry.interactions import current_trace

            trace = current_trace()
        except Exception:  # noqa: BLE001 - observation is optional
            return False
        return bool(trace) and should_sample(self.stage_sample_rate, trace[0])


EXPLAIN_MAX_IDS = 200


def _identity(item: dict[str, Any]) -> str:
    return str(item.get("node_id") or item.get("chunk_id") or "")


def _arm_ids(
    text_results: list[dict[str, Any]],
    vector_results: list[dict[str, Any]],
    graph_results: list[dict[str, Any]],
) -> dict[str, list[str]]:
    return {
        arm: [
            _identity(item)
            for item in results[:EXPLAIN_MAX_IDS]
            if _identity(item) and item.get("arm") != media_hits.ARM
        ]
        for arm, results in (
            ("text", text_results),
            ("vector", vector_results),
            ("graph", graph_results),
        )
    }


def _record_arms(
    stages: dict[str, Any],
    key: str,
    text_results: list[dict[str, Any]],
    vector_results: list[dict[str, Any]],
    graph_results: list[dict[str, Any]],
) -> None:
    stages[key] = _arm_ids(text_results, vector_results, graph_results)


def _record_paths(
    stages: dict[str, Any],
    *groups: list[dict[str, Any]],
) -> None:
    paths: dict[str, str] = stages.setdefault("paths", {})
    for group in groups:
        for item in group:
            node_id = _identity(item)
            if node_id and node_id not in paths:
                path = str(item.get("relative_path") or item.get("path") or item.get("title") or "")
                if path:
                    paths[node_id] = path


RRF_K = 60


def _merge_rrf(
    text_results: list[dict[str, Any]],
    vector_results: list[dict[str, Any]],
    graph_results: list[dict[str, Any]],
    max_results: int,
    ranking: RankingParameters = DEFAULT_RANKING,
    collect: dict[str, Any] | None = None,
    live: list[dict[str, Any]] | None = None,
    unmeant: frozenset[str] = frozenset(),
    pictures: list[dict[str, Any]] | None = None,
    path_prefix: str | None = None,
) -> list[dict[str, Any]]:
    from pheasant.search.criteria import source_of

    def key_of(item: dict[str, Any]) -> str:
        if item.get("kind") == "relationship" and item.get("source") and item.get("target"):
            return f"{item['source']}|{item.get('edge_type') or ''}|{item['target']}"
        return str(item.get("chunk_id") or item.get("node_id") or item.get("title") or "")

    arms: tuple[tuple[str, list[dict[str, Any]]], ...] = (
        ("text", text_results),
        ("vector", vector_results),
        ("graph", graph_results),
    )
    arms += ((media_hits.ARM, pictures),) if pictures else ()
    arms += (("live", live),) if live else ()
    candidates = {
        arm: [
            fusion.Candidate(
                key=key_of(item),
                node_id=str(item.get("node_id") or ""),
                kind=str(item.get("kind") or ""),
                unmeant=bool(unmeant) and str(source_of(item) or "") in unmeant,
                many=media_hits.many(item, path_prefix),
            )
            for item in results
        ]
        for arm, results in arms
    }
    by_arm = dict(arms)
    merged = fusion.fuse(
        candidates, max_results=max_results, ranking=ranking, arms=tuple(dict(arms))
    )

    def record(item: Fused) -> dict[str, Any]:
        return by_arm[item.arm][item.position]

    if collect is not None:
        collect["fusion_input"] = {
            arm: [
                [key_of(item), _identity(item), str(item.get("kind") or "")]
                for item in results[:EXPLAIN_MAX_IDS]
                if key_of(item)
            ]
            for arm, results in arms
        }
        collect["fusion_input_truncated"] = any(
            len(results) > EXPLAIN_MAX_IDS for _arm, results in arms
        )
        collect["max_results"] = max_results
        head = merged.ordered[:EXPLAIN_MAX_IDS]
        collect["fusion"] = {
            "ranked": [_identity(record(item)) for item in head if _identity(record(item))],
            "scores": {
                _identity(record(item)): round(item.score, 6)
                for item in head
                if _identity(record(item))
            },
            "contributors": {
                _identity(record(item)): list(item.contributors)
                for item in head
                if _identity(record(item))
            },
            "rrf_k": ranking.rrf_k,
            "arm_weights": {arm: ranking.arm_weight(arm) for arm in ("text", "vector", "graph")},
        }

    results: list[dict[str, Any]] = []
    for rank, item in enumerate(merged.selected, start=1):
        row = record(item)
        row["score"] = round(item.score, 6)
        row["retrieved_by"] = item.retrieved_by
        row["rank"] = rank
        results.append(row)
    return results
