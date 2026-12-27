from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import numpy as np

from pheasant.config.vector_store import VectorStoreSettings
from pheasant.persistence import pg_driver, workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from pheasant.search import widening
from pheasant.search.hybrid import HybridSearch
from pheasant.search.text_store import SearchStore
from pheasant.search.vector_store import LanceDBVectorStore, VectorSearcher

NOW = "2026-12-26T00:00:00Z"
REGION = "bench-region"
WORDS = 40
SHARES = {"everything": 1.0, "half": 0.5, "tenth": 0.1, "hundredth": 0.01}
COMPANIES = {"small": 0.025, "medium": 0.175, "large": 0.8}
ARMS = {
    "exact": {},
    "resident": {"resident": True},
    "hnsw": {"ann_index": "ivf_hnsw_sq", "ann_min_rows": 0},
}
THRESHOLDS = {
    "unauthorized": 0,
    "recall_at_10": 0.95,
    "short_answers": 0.0,
    "vector_p95_ms": 500.0,
    "hybrid_p95_ms": 1000.0,
}


class Corpus:
    def __init__(self, size: int, width: int, topics: int, seed: int) -> None:
        pick = np.random.default_rng(seed)
        self.width, self.topics = width, topics
        self.centres = pick.normal(size=(topics, width)).astype(np.float32)
        self.topic = pick.integers(0, topics, size)
        self.vectors = self._unit(
            self.centres[self.topic] + 1.4 * pick.normal(size=(size, width)).astype(np.float32)
        )
        names = list(COMPANIES)
        cuts = np.cumsum([int(size * COMPANIES[name]) for name in names[:-1]])
        self.company = np.array(names)[np.searchsorted(cuts, np.arange(size), side="right")]
        draw = pick.random(size)
        self.grants = {name: draw < share for name, share in SHARES.items()}
        self.private = pick.random(size) < 0.03
        self.deleted = pick.random(size) < 0.02
        self.words = pick.integers(0, 4000, (size, WORDS))

    @staticmethod
    def _unit(matrix: np.ndarray) -> np.ndarray:
        return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)

    def chunk(self, row: int) -> str:
        return f"{self.artifact(row)}#chunk=0"

    def artifact(self, row: int) -> str:
        return f"file:{self.company[row]}~docs:d{row}.md:branch=main"

    def allowed(self, company: str, person: str) -> np.ndarray:
        mine = (self.company == company) & ~self.deleted
        return mine & self.grants[person] & ~self.private

    def acl(self, row: int) -> str:
        if self.private[row]:
            return json.dumps({"allow": ["user:nobody"], "public": False})
        allow = [f"user:{name}" for name in SHARES if self.grants[name][row]]
        return json.dumps({"allow": allow, "public": False})

    def text(self, row: int) -> str:
        filler = " ".join(f"w{word}" for word in self.words[row])
        return f"topic{self.topic[row]} notes {filler}"

    def queries(self, count: int, seed: int) -> list[dict[str, Any]]:
        pick = np.random.default_rng(seed)
        chosen = pick.integers(0, self.topics, count)
        noise = pick.normal(size=(count, self.width)).astype(np.float32)
        vectors = self._unit(self.centres[chosen] + 0.7 * noise)
        return [
            {"text": f"topic{topic} notes q{number}", "topic": int(topic), "vector": vector}
            for number, (topic, vector) in enumerate(zip(chosen, vectors, strict=True))
        ]


class Asked:
    fingerprint = "bench"

    def __init__(self, queries: list[dict[str, Any]], width: int) -> None:
        self.dimensions = width
        self.known = {query["text"]: query["vector"].tolist() for query in queries}

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.known[text] for text in texts]


def named(dsn: str, database: str) -> str:
    return urlunsplit(urlsplit(dsn)._replace(path=f"/{database}"))


def fill(store: StateStore, corpus: Corpus) -> None:
    rows_by_company = {name: np.flatnonzero(corpus.company == name) for name in COMPANIES}
    with workspace_scope.pool(), workspace_scope.system():
        for company in COMPANIES:
            store.execute(
                "INSERT INTO workspaces(workspace_id,name,status,is_default,created_at) "
                "VALUES(?,?,'active',0,?)",
                (company, company, NOW),
            )
            store.execute(
                "INSERT INTO knowledge_base_lifecycle(kb_id,kind,status,visibility,created_at,"
                "updated_at,workspace_id) VALUES(?,'pooled','active','everyone',?,?,?)",
                (company, NOW, NOW, company),
            )
            source = f"{company}~docs"
            store.upsert_knowledge_base(company, company, None, "bench", NOW)
            store.upsert_source(source, company, source, "folder", "/w", True, {})
        workspace_rls.ensure_partitions(store)
        for rows in rows_by_company.values():
            kept = [int(row) for row in rows if not corpus.deleted[row]]
            for start in range(0, len(kept), 1000):
                batch = kept[start : start + 1000]
                store.replace_documents([_document(corpus, row) for row in batch], fresh=True)
        store.execute("ANALYZE")


def _document(corpus: Corpus, row: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source, artifact = f"{corpus.company[row]}~docs", corpus.artifact(row)
    text = corpus.text(row)
    digest = hashlib.sha256(text.encode()).hexdigest()
    return (
        {
            "id": artifact,
            "source_id": source,
            "type": "file",
            "path": f"/w/d{row}.md",
            "relative_path": f"d{row}.md",
            "mime_type": "text/markdown",
            "size_bytes": len(text),
            "sha256": digest,
            "mtime": 0.0,
            "git_branch": None,
            "git_commit": None,
            "last_indexed_at": NOW,
            "status": "indexed",
            "acl": corpus.acl(row),
        },
        [
            {
                "id": corpus.chunk(row),
                "artifact_id": artifact,
                "source_id": source,
                "chunk_index": 0,
                "heading_path": "",
                "start_line": 1,
                "end_line": 2,
                "text": text,
                "text_hash": digest,
                "summary": "",
                "token_estimate": WORDS,
            }
        ],
    )


def index(corpus: Corpus, folder: Path, settings: VectorStoreSettings) -> dict[str, Any]:
    store = LanceDBVectorStore(folder, settings)
    started = time.perf_counter()
    size = len(corpus.topic)
    for start in range(0, size, 5000):
        rows = range(start, min(size, start + 5000))
        store.upsert(
            [corpus.chunk(row) for row in rows],
            [corpus.vectors[row].tolist() for row in rows],
            [
                {"source_id": f"{corpus.company[row]}~docs", "artifact_id": corpus.artifact(row)}
                for row in rows
            ],
        )
    written = time.perf_counter()
    store.flush()
    finished = time.perf_counter()
    disk = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    return {
        "write_seconds": round(written - started, 2),
        "index_seconds": round(finished - written, 2),
        "vector_mb": round(disk / 1e6, 1),
    }


def ndcg(found: list[int], topic: int, corpus: Corpus, allowed: np.ndarray) -> float | None:
    ideal = min(10, int(((corpus.topic == topic) & allowed).sum()))
    if not ideal:
        return None
    gain = sum(
        1 / math.log2(rank + 2) for rank, row in enumerate(found) if corpus.topic[row] == topic
    )
    return gain / sum(1 / math.log2(rank + 2) for rank in range(ideal))


def ask(
    search: HybridSearch, corpus: Corpus, query: dict, company: str, person: str, mode: str
) -> tuple[list[int], float]:
    security = SimpleNamespace(acl_enforced=True, default_visibility="private", groups={}, idp=None)
    started = time.perf_counter()
    with workspace_scope.bind(company):
        found = search.search_context(
            company,
            query["text"],
            mode=mode,
            max_results=10,
            source_name=f"{company}~docs",
            principal=f"user:{person}",
            security=security,
        )
    took = (time.perf_counter() - started) * 1000
    paths = [str(hit.get("relative_path") or "") for hit in found["results"]]
    return [int(path[1:-3]) for path in paths], took


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    at = lambda share: ordered[min(len(ordered) - 1, int(share * len(ordered)))]  # noqa: E731
    return {
        "p50": round(statistics.median(ordered), 1),
        "p95": round(at(0.95), 1),
        "p99": round(at(0.99), 1),
        "n": len(ordered),
    }


def cell(search: HybridSearch, corpus: Corpus, queries: list[dict], company: str, person: str):
    allowed = corpus.allowed(company, person)
    rows = np.flatnonzero(allowed)
    recall, quality, short, wrong, took = [], [], 0, 0, []
    for query in queries:
        scores = corpus.vectors[rows] @ query["vector"]
        truth = {int(row) for row in rows[np.argsort(-scores, kind="stable")[:10]]}
        found, ms = ask(search, corpus, query, company, person, "vector")
        took.append(ms)
        wrong += sum(1 for row in found if not allowed[row])
        short += len(found) < len(truth)
        if truth:
            recall.append(len(truth & set(found)) / len(truth))
        gain = ndcg(found, query["topic"], corpus, allowed)
        if gain is not None:
            quality.append(gain)
    hybrid = []
    for query in queries:
        found, ms = ask(search, corpus, query, company, person, "hybrid")
        hybrid.append(ms)
        wrong += sum(1 for row in found if not allowed[row])
    return {
        "company": company,
        "sees": person,
        "documents_visible": len(rows),
        "recall_at_10": round(statistics.mean(recall), 4) if recall else None,
        "ndcg_at_10": round(statistics.mean(quality), 4) if quality else None,
        "short_answers": round(short / len(queries), 4),
        "unauthorized": wrong,
        "vector_ms": percentiles(took),
        "hybrid_ms": percentiles(hybrid),
    }


def crowded(search: HybridSearch, corpus: Corpus, queries: list[dict], threads: int) -> dict:
    quiet = [ask(search, corpus, query, "small", "half", "hybrid")[1] for query in queries]
    stop = threading.Event()
    served = [0] * threads

    def load(number: int) -> None:
        turn = number
        while not stop.is_set():
            ask(search, corpus, queries[turn % len(queries)], "large", "tenth", "hybrid")
            served[number] += 1
            turn += 1

    workers = [threading.Thread(target=load, args=(number,)) for number in range(threads)]
    for worker in workers:
        worker.start()
    try:
        noisy = [ask(search, corpus, query, "small", "half", "hybrid")[1] for query in queries]
    finally:
        stop.set()
        for worker in workers:
            worker.join()
    return {
        "neighbour_threads": threads,
        "neighbour_searches": sum(served),
        "small_alone_ms": percentiles(quiet),
        "small_beside_large_ms": percentiles(noisy),
    }


def build() -> dict[str, Any]:
    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
        return done.stdout.strip()

    return {
        "commit": git("rev-parse", "--short", "HEAD"),
        "uncommitted_changes": bool(git("status", "--porcelain", "--untracked-files=no")),
        "machine": platform.processor() or platform.machine(),
        "cores": os.cpu_count(),
        "system": platform.platform(),
        "python": platform.python_version(),
        "lancedb": importlib.metadata.version("lancedb"),
    }


def verdict(arms: dict[str, Any]) -> dict[str, list[str]]:
    missed: dict[str, list[str]] = {}
    for name, arm in arms.items():
        said = missed.setdefault(name, [])
        for one in arm["cells"]:
            where = f"{one['company']}/{one['sees']}"
            if one["unauthorized"] > THRESHOLDS["unauthorized"]:
                said.append(f"{where}: {one['unauthorized']} results the person may not see")
            if (one["recall_at_10"] or 1.0) < THRESHOLDS["recall_at_10"]:
                said.append(f"{where}: recall {one['recall_at_10']}")
            if one["short_answers"] > THRESHOLDS["short_answers"]:
                said.append(f"{where}: {one['short_answers']:.0%} of answers short")
            for mode in ("vector", "hybrid"):
                if one[f"{mode}_ms"]["p95"] > THRESHOLDS[f"{mode}_p95_ms"]:
                    said.append(f"{where}: {mode} p95 {one[f'{mode}_ms']['p95']} ms")
    return missed


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Measure retrieval by company size and by how much a person may see."
    )
    parser.add_argument("--dsn", default=os.environ.get("PHEASANT_TEST_POSTGRES_DSN", ""))
    parser.add_argument("--documents", type=int, default=20_000)
    parser.add_argument("--dimensions", type=int, default=384)
    parser.add_argument("--topics", type=int, default=200)
    parser.add_argument("--queries", type=int, default=25)
    parser.add_argument("--neighbours", type=int, default=3)
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--one-page", action="store_true", help="do not widen a filtered page")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.one_page:
        widening.ROUNDS = 0

    corpus = Corpus(args.documents, args.dimensions, args.topics, args.seed)
    queries = corpus.queries(args.queries, args.seed + 1)
    database = f"pheasant_bench_{uuid.uuid4().hex[:10]}"
    with pg_driver.connect(args.dsn, autocommit=True, scoped=False) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')
    scratch = Path(tempfile.mkdtemp(prefix="pheasant-scale-"))
    store = None
    try:
        workspace_scope.configure(REGION, enforced=True)
        backend = PostgresBackend(named(args.dsn, database), pool_size=8)
        store = StateStore(backend=backend, lexical_index="pg_textsearch")
        store.migrate()
        started = time.perf_counter()
        fill(store, corpus)
        filled = time.perf_counter() - started
        size = store.rows("SELECT pg_database_size(current_database()) AS b")[0]["b"]
        version = store.rows("SELECT current_setting('server_version') AS v")[0]["v"]
        report: dict[str, Any] = {
            "ran_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "build": build() | {"postgres": str(version)},
            "corpus": {
                "kind": "synthetic, seeded; labels are the generating topic",
                "documents": args.documents,
                "dimensions": args.dimensions,
                "topics": args.topics,
                "seed": args.seed,
                "companies": COMPANIES,
                "visible_share": SHARES,
                "private_share": 0.03,
                "deleted_with_vectors_left": 0.02,
            },
            "method": {
                "queries_per_cell": args.queries,
                "warm_up": "one search per arm, reported as first_search_ms",
                "concurrency": 1,
                "widens_a_filtered_page": not args.one_page,
                "truth": "every authorized vector compared, same company and person",
            },
            "thresholds_proposed": THRESHOLDS,
            "database": {"load_seconds": round(filled, 1), "mb": round(int(size) / 1e6, 1)},
            "arms": {},
        }
        for name in args.arms.split(","):
            settings = VectorStoreSettings(**ARMS[name])
            folder = scratch / name
            built = index(corpus, folder, settings)
            vectors = LanceDBVectorStore(folder, settings)
            searcher = VectorSearcher(Asked(queries, args.dimensions), vectors, store)
            search = HybridSearch(SearchStore(store), searcher)
            _found, first = ask(search, corpus, queries[0], "large", "everything", "hybrid")
            cells = [
                cell(search, corpus, queries, company, person)
                for company in COMPANIES
                for person in SHARES
            ]
            report["arms"][name] = {
                **built,
                "first_search_ms": round(first, 1),
                "cells": cells,
                "noisy_neighbour": crowded(search, corpus, queries, args.neighbours),
            }
        report["misses"] = verdict(report["arms"])
    finally:
        if store is not None:
            store.close()
        with pg_driver.connect(args.dsn, autocommit=True, scoped=False) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        shutil.rmtree(scratch, ignore_errors=True)
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.write_bytes((text + "\n").encode())
    print(json.dumps(report["misses"], indent=2))
    return 1 if any(report["misses"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
