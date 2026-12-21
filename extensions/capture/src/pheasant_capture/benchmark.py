from __future__ import annotations

import argparse
import copy
import http.server
import importlib.util
import json
import math
import operator
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from pheasant_capture import gates, replay

ROOT = Path(__file__).resolve().parents[4]
SPEC_PATH = ROOT / "benchmarks" / "capture-benchmark.json"
BROWSER_BUILD = ROOT / "extensions" / "capture" / "browser" / "dist" / "chromium"
EXAMPLE_HOST = "capture-benchmark.example"
OPS: dict[str, Callable[[float, float], bool]] = {"<=": operator.le, ">=": operator.ge}
TRAIL_BATCH = 500
AGENT_BATCH = 500
WORDS = (
    "quokka rottnest leaves dusk habitat island forage marsupial sanctuary reserve "
    "heron egret wetland estuary tidal mangrove reef coral lagoon kelp harbour ferry "
    "compiler parser lexer runtime scheduler kernel cache queue index ledger receipt "
    "highlight anchor trail gate capture folder sync index graph vector lexical rerank "
    "budget latency tenant token session signin consent refresh archive retention"
).split()


class NotRun(Exception):
    pass


class BenchmarkError(RuntimeError):
    pass


def load_spec(path: Path = SPEC_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return round(ordered[rank - 1], 3)


def regression(before: float | None, after: float | None) -> float | None:
    if before is None or after is None or before <= 0:
        return None
    return round((after - before) / before * 100.0, 2)


class Region:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    def call(self, method: str, path: str, **kwargs: Any) -> tuple[Any, float]:
        started = time.perf_counter()
        response = self.client.request(method, path, **kwargs)
        elapsed = (time.perf_counter() - started) * 1000.0
        if response.status_code >= 400:
            raise BenchmarkError(
                f"{method} {path} answered {response.status_code}: {response.text[:200]}"
            )
        body = response.json() if response.content else None
        return body, elapsed


@dataclass
class Run:
    spec: dict[str, Any]
    scale_name: str
    scale: dict[str, int]
    region_url: str | None
    region: Region | None
    token: str | None
    people_tokens: list[str]
    site_host: str | None
    baseline: dict[str, Any]
    replay_labels: Path | None
    replay_outcomes: Path | None
    transport: Any = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def require_region(self) -> Region:
        if self.region is None:
            raise NotRun("no region: pass --region-url and --token-file (or the environment)")
        return self.region

    def url(self, suite: str, index: int) -> str:
        return f"https://{EXAMPLE_HOST}/{self.run_id}/{suite}/{index}"

    def client_for(self, token: str) -> Region:
        if not self.region_url:
            raise NotRun("no region URL")
        return Region(
            httpx.Client(
                base_url=self.region_url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=120.0,
                follow_redirects=False,
                transport=self.transport,
            )
        )


def _page(token: str, title: str) -> str:
    return (
        f"<html><head><title>{title}</title></head><body><nav>Menu</nav><article>"
        f"<h1>{title}</h1><p>Benchmark page {token}. The quokka forages for leaves at dusk.</p>"
        "</article></body></html>"
    )


def _hits(region: Region, query: str, limit: int = 10) -> list[Any]:
    body, _ = region.call("POST", "/search", json={"query": query, "max_results": limit})
    return list((body or {}).get("hits") or [])


def _mentions(hits: list[Any], token: str) -> bool:
    return any(token in json.dumps(hit) for hit in hits)


def _until_searchable(region: Region, token: str, timeout: float) -> float | None:
    started = time.perf_counter()
    while True:
        if _mentions(_hits(region, token), token):
            return round(time.perf_counter() - started, 3)
        if time.perf_counter() - started >= timeout:
            return None
        time.sleep(0.5)


def _phrases(rng: random.Random, count: int) -> list[str]:
    return [" ".join(rng.sample(WORDS, 2)) for _ in range(count)]


def _timed_searches(region: Region, queries: list[str]) -> list[float]:
    timings: list[float] = []
    for query in queries:
        _, elapsed = region.call("POST", "/search", json={"query": query, "max_results": 10})
        timings.append(elapsed)
    return timings


def _o1(run: Run) -> dict[str, Any]:
    region = run.require_region()
    receipts: list[float] = []
    searchable: list[float] = []
    timeouts = 0
    for index in range(run.scale["pages"]):
        token = f"{run.run_id}o{index}"
        body, elapsed = region.call(
            "POST",
            "/captures",
            json={
                "url": run.url("o1", index),
                "title": f"O1 {index}",
                "html": _page(token, f"O1 {index}"),
            },
        )
        receipts.append(elapsed)
        seconds = _until_searchable(region, token, timeout=30.0)
        if seconds is None:
            timeouts += 1
        else:
            searchable.append(seconds)
    return {
        "pages": len(receipts),
        "click_to_receipt_p50_ms": percentile(receipts, 50),
        "click_to_receipt_p95_ms": percentile(receipts, 95),
        "receipt_to_searchable_p95_s": percentile(searchable, 95),
        "searchable_timeouts": timeouts,
    }


def _search_scale(run: Run) -> dict[str, Any]:
    region = run.require_region()
    rng = random.Random(run.spec["seed"])
    highlights = 0
    started = time.perf_counter()
    for index in range(run.scale["captures"]):
        words = [rng.choice(WORDS) for _ in range(40)]
        body = f"Corpus {index}. " + " ".join(words)
        marks = []
        for mark in range(run.scale["highlights_per_capture"]):
            offset = (mark * 7) % 37
            marks.append({"exact": " ".join(words[offset : offset + 3])})
        highlights += len(marks)
        region.call(
            "POST",
            "/captures",
            json={
                "url": run.url("corpus", index),
                "title": f"Corpus {index}",
                "markdown": body,
                "highlights": marks,
            },
        )
    ingest_seconds = round(time.perf_counter() - started, 3)
    timings = _timed_searches(region, _phrases(rng, run.scale["queries"]))
    p95 = percentile(timings, 95)
    baseline = run.baseline.get("search_p95_ms")
    baseline_value = float(baseline) if baseline is not None else None
    return {
        "captures": run.scale["captures"],
        "highlights": highlights,
        "queries": len(timings),
        "ingest_seconds": ingest_seconds,
        "search_p50_ms": percentile(timings, 50),
        "search_p95_ms": p95,
        "baseline_p95_ms": baseline_value,
        "search_p95_regression_pct": regression(baseline_value, p95),
    }


def _trail_scale(run: Run) -> dict[str, Any]:
    region = run.require_region()
    rng = random.Random(run.spec["seed"] + 1)
    region.call("PUT", "/trail/settings", json={"collectors": {"extension": True, "agent": True}})
    queries = _phrases(rng, run.scale["queries"])
    before = percentile(_timed_searches(region, queries), 95)
    total = run.scale["trail_events"]
    now = time.time()
    batches: list[float] = []
    for start in range(0, total, TRAIL_BATCH):
        events = [
            {
                "url": run.url("trail", index),
                "title": f"Trail {index}",
                "at": now - (total - index) * 5.0,
                "text": f"Trail page {index} about {rng.choice(WORDS)} and {rng.choice(WORDS)}",
            }
            for index in range(start, min(total, start + TRAIL_BATCH))
        ]
        _, elapsed = region.call(
            "POST", "/trail/events", json={"origin": "extension", "events": events}
        )
        batches.append(elapsed)
    after_trail = percentile(_timed_searches(region, queries), 95)
    logged = run.scale["agent_searches"]
    for start in range(0, logged, AGENT_BATCH):
        events = [
            {
                "tool": "search_context",
                "query": " ".join(rng.sample(WORDS, 2)),
                "session": f"{run.run_id}-s{start // AGENT_BATCH}",
                "at": now - (logged - index),
                "results": [],
                "idempotency_key": f"{run.run_id}-log-{index}",
            }
            for index in range(start, min(logged, start + AGENT_BATCH))
        ]
        region.call("POST", "/trail/agent-events", json={"events": events})
    after_logs = percentile(_timed_searches(region, queries), 95)
    lookups: list[float] = []
    for query in queries[:50]:
        _, elapsed = region.call("GET", "/agent-searches", params={"query": query, "limit": 10})
        lookups.append(elapsed)
    return {
        "trail_events": total,
        "agent_searches": logged,
        "trail_batch_p95_ms": percentile(batches, 95),
        "search_p95_before_ms": before,
        "search_p95_after_trail_ms": after_trail,
        "search_p95_after_logs_ms": after_logs,
        "search_regression_trail_pct": regression(before, after_trail),
        "search_regression_logs_pct": regression(after_trail, after_logs),
        "prior_searches_p95_ms": percentile(lookups, 95),
    }


def _agent(run: Run) -> dict[str, Any]:
    region = run.require_region()
    rng = random.Random(run.spec["seed"] + 2)
    queries = _phrases(rng, run.scale["agent_calls"])
    plain = _timed_searches(region, queries)
    hooked: list[float] = []
    logged: list[float] = []
    for index, query in enumerate(queries):
        _, search_ms = region.call("POST", "/search", json={"query": query, "max_results": 5})
        hooked.append(search_ms)
        _, log_ms = region.call(
            "POST",
            "/trail/agent-events",
            json={
                "events": [
                    {
                        "tool": "search_context",
                        "query": query,
                        "session": run.run_id,
                        "at": time.time(),
                        "results": [],
                        "idempotency_key": f"{run.run_id}-hook-{index}",
                    }
                ]
            },
        )
        logged.append(log_ms)
    receipts: list[float] = []
    tokens: list[str] = []
    ids: list[str] = []
    for index in range(run.scale["added_pages"]):
        token = f"{run.run_id}a{index}"
        body, elapsed = region.call(
            "POST",
            "/captures",
            json={
                "url": run.url("added", index),
                "title": f"Added {index}",
                "markdown": f"# {token}\n\nAdded page {token} for the benchmark.",
                "origin": "added",
            },
        )
        receipts.append(elapsed)
        tokens.append(token)
        ids.append(body["capture_id"])
    found = 0
    for token in tokens:
        if _until_searchable(region, token, timeout=30.0) is not None and _mentions(
            _hits(region, token, limit=5), token
        ):
            found += 1
    removed = None
    if ids:
        region.call("DELETE", f"/captures/{ids[0]}")
        started = time.perf_counter()
        while time.perf_counter() - started < 60.0:
            if not _mentions(_hits(region, tokens[0], limit=5), tokens[0]):
                removed = round(time.perf_counter() - started, 3)
                break
            time.sleep(0.5)
    return {
        "tool_calls": len(queries),
        "search_p95_without_hook_ms": percentile(plain, 95),
        "search_p95_with_hook_ms": percentile(hooked, 95),
        "hook_added_p95_ms": percentile(logged, 95),
        "added_pages": len(tokens),
        "star_to_receipt_p95_ms": percentile(receipts, 95),
        "added_found_top5_share": round(found / len(tokens), 4) if tokens else None,
        "remove_visible_seconds": removed,
    }


class _Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_html(self, status: int, text: str) -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _serve(host: str, handler: type[http.server.BaseHTTPRequestHandler]) -> Any:
    server = http.server.ThreadingHTTPServer((host, 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _sign_in_site_handler() -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(_Quiet):
        def do_GET(self) -> None:
            if self.path.startswith("/signin/"):
                self.send_html(
                    401, "<html><body><h1>Sign in</h1><input type=password></body></html>"
                )
            elif self.path.startswith("/shell/"):
                self.send_html(
                    200,
                    "<html><body><div id='app'></div><script src='/app.js'></script></body></html>",
                )
            else:
                self.send_html(404, "not found")

    return Handler


def _source_name(body: Any) -> str:
    if isinstance(body, dict):
        if isinstance(body.get("name"), str):
            return body["name"]
        sources = body.get("sources") or []
        if sources and isinstance(sources[0], dict) and isinstance(sources[0].get("name"), str):
            return sources[0]["name"]
    raise BenchmarkError("quick-add did not name the web collection it joined or created")


def _sign_in_sites(run: Run) -> dict[str, Any]:
    region = run.require_region()
    host = run.site_host or "127.0.0.1"
    server = _serve("0.0.0.0" if run.site_host else "127.0.0.1", _sign_in_site_handler())
    try:
        port = server.server_address[1]
        pages = [f"http://{host}:{port}/signin/{i}" for i in range(run.scale["sign_in_pages"])]
        pages += [f"http://{host}:{port}/shell/{i}" for i in range(run.scale["script_pages"])]
        started = time.perf_counter()
        name: str | None = None
        for url in pages:
            body, _ = region.call(
                "POST",
                "/sources/quick-add",
                json={"target": url, "sync_now": True, "wait": False},
            )
            name = name or _source_name(body)
        body = _finished(region, name)
        seconds = round(time.perf_counter() - started, 3)
        health = (body or {}).get("health") or {}
        percent = health.get("percent")
        unread = ((body or {}).get("last_sync") or {}).get("unreadable") or []
        rescued = _rescue(run, name, run.scale["sign_in_pages"])
        return {
            "pages": len(pages),
            "index_seconds": seconds,
            "read_share": round(float(percent) / 100.0, 4) if percent is not None else None,
            "unreadable_pages": len(unread),
            **rescued,
        }
    finally:
        server.shutdown()


def _finished(region: Region, name: str, since: str | None = None) -> Any:
    body: Any = {}
    deadline = time.perf_counter() + 900.0
    params = {"since": since} if since else None
    while time.perf_counter() < deadline:
        body, _ = region.call("GET", f"/sources/{name}/wait", params=params)
        if (body or {}).get("status") == "finished":
            break
        time.sleep(1.0)
    return body


def _rescue(run: Run, name: str, sign_in_pages: int) -> dict[str, Any]:
    blank = {"job_share": None, "rescue_seconds": None, "rescue_share": None}
    if not run.people_tokens:
        return blank
    person = run.client_for(run.people_tokens[0])
    job: dict[str, Any] | None = None
    deadline = time.perf_counter() + 120.0
    while job is None and time.perf_counter() < deadline:
        listed, _ = person.call("GET", "/me/browser-jobs", params={"source": name})
        job = next(iter((listed or {}).get("jobs") or []), None)
        if job is None:
            time.sleep(2.0)
    if job is None:
        return {**blank, "job_share": 0.0}
    detail, _ = person.call("GET", f"/browser-jobs/{job['job_id']}")
    urls = [u["url"] for u in detail.get("urls") or []]
    signed = [u for u in detail.get("urls") or [] if u["reason"] != "script_shell"]
    clicked = time.perf_counter()
    ticket, _ = person.call("POST", f"/browser-jobs/{job['job_id']}/token")
    items = [
        {"url": url, "text": f"Rescued page {i}, read by the benchmark."}
        for i, url in enumerate(urls)
    ]
    person.call(
        "POST",
        f"/browser-jobs/{job['job_id']}/items",
        json={"token": ticket["token"], "items": items},
    )
    after = _finished(person, name)
    seconds = round(time.perf_counter() - clicked, 3)
    left = {
        str(entry.get("url") or entry.get("path"))
        for entry in ((after or {}).get("last_sync") or {}).get("unreadable") or []
    }
    indexed = [u for u in urls if u not in left]
    return {
        "job_share": round(min(1.0, len(signed) / sign_in_pages), 4) if sign_in_pages else None,
        "rescue_seconds": seconds,
        "rescue_share": round(len(indexed) / len(urls), 4) if urls else None,
    }


def _load(run: Run) -> dict[str, Any]:
    if not run.people_tokens:
        raise NotRun("no --people-tokens file: one personal key per person, one per line")
    people = min(len(run.people_tokens), run.scale["load_people"])
    pages = run.scale["load_pages"]

    def person(number: int) -> tuple[list[float], int]:
        region = run.client_for(run.people_tokens[number])
        receipts: list[float] = []
        failures = 0
        for index in range(pages):
            try:
                _, elapsed = region.call(
                    "POST",
                    "/captures",
                    json={
                        "url": run.url(f"load{number}", index),
                        "title": f"Load {number} {index}",
                        "markdown": f"Load page {index} from person {number}.",
                    },
                )
                receipts.append(elapsed)
            except (BenchmarkError, httpx.HTTPError):
                failures += 1
        region.client.close()
        return receipts, failures

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=people) as pool:
        results = list(pool.map(person, range(people)))
    wall = time.perf_counter() - started
    receipts = [value for done, _ in results for value in done]
    failures = sum(count for _, count in results)
    return {
        "people": people,
        "pages_per_person": pages,
        "receipts": len(receipts),
        "failures": failures,
        "receipt_p95_ms": percentile(receipts, 95),
        "wall_seconds": round(wall, 3),
        "uploads_per_second": round(len(receipts) / wall, 3) if wall > 0 else None,
    }


def _gates(run: Run) -> dict[str, Any]:
    settings = copy.deepcopy(_trail_defaults())
    settings["collectors"]["extension"] = True
    anchors = gates.Anchors(
        gaps=["forest leaves"],
        watched=["quokka habits"],
        recent=["rottnest island wildlife"],
        entities=["Rottnest"],
    )
    profile = "the quokka forages for leaves at dusk on Rottnest island"
    gate0: list[float] = []
    gate2: list[float] = []
    total: list[float] = []
    for index in range(run.scale["gate_iterations"]):
        url = f"https://news.example/{index % 97}/story"
        event = {"url": url, "signals": {"device": {"keep": True}}}
        started = time.perf_counter()
        gates.gate0("extension", url, time.time(), settings)
        mid = time.perf_counter()
        gates.gate1(event)
        gates.gate2(profile, anchors, embed=None, kb_hits=1, company_id=None)
        ended = time.perf_counter()
        gate0.append((mid - started) * 1000.0)
        gate2.append((ended - mid) * 1000.0)
        total.append((ended - started) * 1000.0)
    return {
        "iterations": len(total),
        "gates_1_3_p95_ms": percentile(total, 95),
        "gate0_p95_ms": percentile(gate0, 95),
        "gate2_p95_ms": percentile(gate2, 95),
    }


def _trail_defaults() -> dict[str, Any]:
    from pheasant_capture import trail

    return trail.DEFAULT_SETTINGS


def _pages_handler(count: int) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(_Quiet):
        def do_GET(self) -> None:
            if (
                self.path.startswith("/p/")
                and self.path[3:].isdigit()
                and int(self.path[3:]) < count
            ):
                self.send_html(200, _page(f"browser{self.path[3:]}", f"Browser {self.path[3:]}"))
            else:
                self.send_html(404, "not found")

    return Handler


def _page_loads(urls: list[str], extension: Path | None) -> list[float]:
    from playwright.sync_api import sync_playwright

    args: list[str] = []
    if extension is not None:
        args = [f"--disable-extensions-except={extension}", f"--load-extension={extension}"]
    profile = tempfile.mkdtemp(prefix="pheasant-capture-bench-")
    timings: list[float] = []
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                profile, headless=True, args=args
            )
            page = context.new_page()
            for url in urls:
                started = time.perf_counter()
                page.goto(url, wait_until="load")
                timings.append((time.perf_counter() - started) * 1000.0)
            context.close()
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    return timings


def _browser(run: Run) -> dict[str, Any]:
    if importlib.util.find_spec("playwright") is None:
        raise NotRun(
            "Playwright is not installed: pip install playwright && playwright install chromium"
        )
    if not (BROWSER_BUILD / "manifest.json").is_file():
        raise NotRun("the extension is not built: node extensions/capture/browser/build.mjs")
    count = run.scale["browser_pages"]
    server = _serve("127.0.0.1", _pages_handler(count))
    try:
        port = server.server_address[1]
        urls = [f"http://127.0.0.1:{port}/p/{index}" for index in range(count)]
        without = _page_loads(urls, None)
        with_extension = _page_loads(urls, BROWSER_BUILD)
    finally:
        server.shutdown()
    before = percentile(without, 50)
    after = percentile(with_extension, 50)
    slowdown = round((after - before) / before * 100.0, 2) if before and after else None
    return {
        "pages": count,
        "page_load_p50_without_ms": before,
        "page_load_p50_with_ms": after,
        "page_load_slowdown_pct": slowdown,
        "extension_cpu_avg_pct": None,
    }


def _replay(run: Run) -> dict[str, Any]:
    if run.replay_labels is None or run.replay_outcomes is None:
        raise NotRun(
            "pass --replay-labels and --replay-outcomes (see benchmarks/capture-replay-format.json)"
        )
    labels = replay.read_jsonl(run.replay_labels)
    outcomes = replay.read_jsonl(run.replay_outcomes)
    result = replay.score(labels, outcomes)
    return {
        key: result[key]
        for key in (
            "uploads",
            "hand_added",
            "matched",
            "unmatched",
            "automatic_uploads_in_place_day7",
            "uploads_removed_not_work",
            "hand_added_already_uploaded",
        )
    }


IMPLEMENTATIONS: dict[str, Callable[[Run], dict[str, Any]]] = {
    "o1": _o1,
    "search_scale": _search_scale,
    "trail_scale": _trail_scale,
    "agent": _agent,
    "sign_in_sites": _sign_in_sites,
    "load": _load,
    "gates": _gates,
    "browser": _browser,
    "replay": _replay,
}


def judge(suite: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    verdicts: dict[str, Any] = {}
    for name, rule in (suite.get("targets") or {}).items():
        measured = fields.get(name)
        met = (
            None
            if measured is None
            else bool(OPS[rule["op"]](float(measured), float(rule["value"])))
        )
        verdicts[name] = {
            "measured": measured,
            "op": rule["op"],
            "target": rule["value"],
            "objective": rule["objective"],
            "met": met,
        }
    return verdicts


def run_suite(name: str, spec: dict[str, Any], run: Run) -> dict[str, Any]:
    declared = spec["suites"][name]
    entry: dict[str, Any] = {"title": declared["title"], "objectives": declared["objectives"]}
    try:
        fields = IMPLEMENTATIONS[name](run)
    except NotRun as exc:
        entry.update({"status": "not_run", "reason": str(exc), "fields": {}, "targets": {}})
        return entry
    except Exception as exc:
        entry.update(
            {
                "status": "failed",
                "reason": f"{type(exc).__name__}: {exc}",
                "fields": {},
                "targets": {},
            }
        )
        return entry
    entry.update({"status": "ok", "fields": fields, "targets": judge(declared, fields)})
    return entry


def build_run(args: argparse.Namespace, spec: dict[str, Any]) -> Run:
    region_url = args.region_url or os.environ.get("PHEASANT_BENCHMARK_URL") or None
    token = None
    if args.token_file:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    elif os.environ.get("PHEASANT_BENCHMARK_TOKEN"):
        token = os.environ["PHEASANT_BENCHMARK_TOKEN"].strip()
    people: list[str] = []
    if args.people_tokens:
        people = [
            line.strip()
            for line in Path(args.people_tokens).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    region = None
    if region_url and token:
        region = Region(
            httpx.Client(
                base_url=region_url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=120.0,
                follow_redirects=False,
            )
        )
    baseline: dict[str, Any] = {}
    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    scale_name = args.scale
    return Run(
        spec=spec,
        scale_name=scale_name,
        scale=spec["scales"][scale_name],
        region_url=region_url,
        region=region,
        token=token,
        people_tokens=people,
        site_host=args.site_host,
        baseline=baseline,
        replay_labels=Path(args.replay_labels) if args.replay_labels else None,
        replay_outcomes=Path(args.replay_outcomes) if args.replay_outcomes else None,
    )


def selected(spec: dict[str, Any], requested: str) -> list[str]:
    names = list(spec["suites"])
    if requested == "all":
        return names
    chosen = [part.strip() for part in requested.split(",") if part.strip()]
    unknown = [part for part in chosen if part not in spec["suites"]]
    if unknown:
        raise SystemExit(f"unknown suite(s): {', '.join(unknown)}; choose from {', '.join(names)}")
    return chosen


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pheasant_capture.benchmark",
        description="Capture benchmarks: measured beside target.",
    )
    parser.add_argument("--suite", default="all", help="all, or comma-separated suite names")
    parser.add_argument("--scale", default="small", choices=("tiny", "small", "full"))
    parser.add_argument(
        "--region-url", default=None, help="a region's base URL (or PHEASANT_BENCHMARK_URL)"
    )
    parser.add_argument(
        "--token-file", default=None, help="a personal key file (or PHEASANT_BENCHMARK_TOKEN)"
    )
    parser.add_argument(
        "--people-tokens", default=None, help="one personal key per line, for the load suite"
    )
    parser.add_argument(
        "--site-host",
        default=None,
        help="the host the region uses to reach this machine's test sites",
    )
    parser.add_argument(
        "--baseline", default=None, help="JSON with search_p95_ms, from a run before the corpus"
    )
    parser.add_argument("--replay-labels", default=None)
    parser.add_argument("--replay-outcomes", default=None)
    parser.add_argument("--spec", default=str(SPEC_PATH))
    parser.add_argument("--out", default=None, help="write the JSON report here as well as stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    spec = load_spec(Path(args.spec))
    run = build_run(args, spec)
    report: dict[str, Any] = {
        "version": 1,
        "scale": args.scale,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "region": run.region_url,
        "suites": {},
    }
    failed = False
    for name in selected(spec, args.suite):
        result = run_suite(name, spec, run)
        report["suites"][name] = result
        failed = failed or result["status"] == "failed"
        print(
            f"{name}: {result['status']}"
            + (f" ({result['reason']})" if result.get("reason") else ""),
            file=sys.stderr,
        )
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
