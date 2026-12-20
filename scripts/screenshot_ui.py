from __future__ import annotations

import argparse
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
TARGET = REPO / "docs" / "assets" / "ui"
VIEWPORT = {"width": 1440, "height": 900}
WIDE_VIEWPORT = {"width": 1920, "height": 1080}
MIN_GRAPH_NODES = 50

TEAM_WORDS = {
    "router": "pheasant-flock",
    "watcher": "filewatch",
    "runbook": "kestrel",
}

CORPUS = {
    "deploy/rollout.md": (
        "# Rollout\n\n"
        "The pheasant-flock service coordinates every rollout and canary.\n"
        "Promotion waits on the health check before traffic shifts.\n"
    ),
    "deploy/canary.md": (
        "# Canary\n\nCanary steps are driven by the pheasant-flock service before promotion.\n"
    ),
    "runbooks/kestrel.md": (
        "# Kestrel Runbook\n\n"
        "The filewatch daemon restarts nightly at 0300 UTC.\n"
        "Escalate to the on-call rota if it fails twice in a row.\n"
    ),
    "guides/onboarding.md": (
        "# Onboarding\n\nRead the handbook, request access, then pair for a week.\n"
    ),
}

SEARCHES = [
    ("router rollout coordination", "sess-ada"),
    ("router canary promotion", "sess-ada"),
    ("runbook escalation rota", "sess-ada"),
    ("watcher restart schedule", "sess-ada"),
    ("router rollout", "sess-bo"),
    ("router canary steps", "sess-bo"),
    ("runbook oncall", "sess-bo"),
    ("watcher nightly", "sess-bo"),
    ("promotion health gate", "sess-bo"),
    ("promotion health gate", "sess-ada"),
    ("vault seal rotation", "sess-ada"),
    ("vault seal rotation", "sess-bo"),
    ("quarterly capacity forecast", "sess-ada"),
    ("quarterly capacity forecast", "sess-bo"),
]

MEMORIES = [
    ("The staging cluster lives in us-east-2.", "org", "infra"),
    ("Rollouts are frozen on Fridays after 1400 UTC.", "org", "deploy"),
    ("Ada owns the kestrel on-call rota.", "org", "people"),
]

EVIDENCE = [
    ("router rollout coordination", "deploy/rollout.md", "explicit_accept"),
    ("router rollout coordination", "guides/onboarding.md", "explicit_reject"),
    ("router canary promotion", "deploy/canary.md", "explicit_accept"),
    ("runbook escalation rota", "runbooks/kestrel.md", "downstream_success"),
    ("watcher restart schedule", "runbooks/kestrel.md", "selected"),
    ("router rollout", "deploy/rollout.md", "selected"),
    ("promotion health gate", "deploy/rollout.md", "cited"),
]


def _free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _fetch_benchmark(root: Path) -> dict | None:
    import subprocess

    corpus = root / "workspace" / "scifact"
    try:
        subprocess.run(
            [
                sys.executable,
                str(REPO / "scripts" / "fetch_benchmark_corpus.py"),
                "--cache",
                str(REPO / ".benchmark-cache"),
                "--out",
                str(corpus),
            ],
            check=True,
            cwd=REPO,
        )
    except Exception as exc:  # noqa: BLE001 - a missing benchmark is not fatal
        print(f"  benchmark corpus unavailable ({exc}); tuning panels will be thin")
        return None
    index = json.loads((corpus.parent / "benchmark.json").read_text(encoding="utf-8"))
    index["path"] = str(corpus)
    return index


def _seed(root: Path, benchmark: dict | None = None) -> Path:
    workspace = root / "workspace" / "handbook"
    for name, body in CORPUS.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    for name in ("state", "exports"):
        (root / name).mkdir(parents=True, exist_ok=True)

    config = {
        "pheasant": {
            "name": "handbook",
            "defaults": "standalone",
            "description": "Engineering handbook, runbooks and deploy notes.",
            "state_path": str(root / "state"),
            "workspace_root": str(root / "workspace"),
            "exports_path": str(root / "exports"),
        },
        "storage": {"graph_snapshots": False},
        "search": {"embeddings": {"provider": "stub"}},
        "assistant": {"enabled": True, "provider": "none"},
        "sync": {"watcher": {"enabled": False}, "scheduler": {"enabled": False}},
        "observability": {
            "interactions": {
                "enabled": True,
                "flush_batch_size": 1,
                "stage_sample_rate": 1.0,
            }
        },
        "artifacts": {
            "learning": {
                "steering_enabled": True,
                "formation": {"enabled": True, "min_observations": 2, "min_sessions": 2},
            },
        },
        "tuning": {"enabled": True, "max_results": 2, "minimum_paired_queries": 2},
        "evaluation": {
            "enabled": True,
            "proof": {
                "minimum_eligible_queries": 3,
                "minimum_evidenced_queries": 2,
                "minimum_independent_interactions": 2,
                "maximum_single_query_proof_share": 1.0,
            },
            "cohorts": {"anchor_minimum_queries": 5},
        },
        "sources": [
            {
                "name": "handbook",
                "type": "markdown_folder",
                "path": str(workspace),
                "include": ["**/*.md"],
                "sync": {"on_startup": False},
            },
        ],
    }
    if benchmark:
        config["sources"].insert(
            1,
            {
                "name": "scifact",
                "type": "markdown_folder",
                "path": benchmark["path"],
                "include": ["**/*.md", "**/*.pdf"],
                "sync": {"on_startup": False},
            },
        )
        config["tuning"]["max_results"] = 5
        config["tuning"]["minimum_paired_queries"] = 5
        config["evaluation"]["cohorts"]["anchor_minimum_queries"] = 10
    path = root / "pheasant.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def _drive_benchmark(client, engine, benchmark: dict) -> None:
    import pheasant.evaluation as evaluation

    artifacts = {
        str(row["relative_path"]): str(row["id"])
        for row in engine.state.rows("SELECT id, relative_path FROM artifacts")
    }
    queries = [entry["query"] for entry in benchmark["queries"]]
    for index in range(3):
        for query in queries:
            client.post(
                "/search",
                json={"query": query, "mode": "hybrid", "max_results": 5},
                headers={
                    "X-Pheasant-Session": f"scifact-{index}",
                    "X-Pheasant-Principal": "user:reviewer",
                },
            )
    recorded = 0
    for entry in benchmark["evidence"]:
        target = artifacts.get(entry["path"])
        if not target:
            continue
        client.post(
            "/evaluation/evidence",
            json={
                "query": entry["query"],
                "target_id": target,
                "event_type": entry["event_type"],
                "principal": "user:reviewer",
                "session_id": "scifact-0",
                "interaction_id": f"scifact-{entry['doc_id']}",
            },
        )
        recorded += 1
    _ = evaluation
    print(f"  benchmark: {len(queries)} claims asked, {recorded} expert judgements recorded")


def _drive(app, benchmark: dict | None = None) -> None:
    from fastapi.testclient import TestClient

    from pheasant.artifacts.formation import run_candidate_rules, run_session_digests
    from pheasant.services.artifact_records import RECORDS_SOURCE

    engine = app.state.engine
    engine.sync_source("handbook", "full")
    if benchmark:
        engine.sync_source("scifact", "full")

    artifacts = {
        str(row["relative_path"]): str(row["id"])
        for row in engine.state.rows("SELECT id, relative_path FROM artifacts")
    }

    with TestClient(app) as client:
        for text, scope, subject in MEMORIES:
            client.post(
                "/artifacts/records", json={"text": text, "scope": scope, "subject": subject}
            )
        for pass_index in range(3):
            for query, session in SEARCHES:
                client.post(
                    "/search",
                    json={"query": query, "mode": "hybrid", "max_results": 8},
                    headers={
                        "X-Pheasant-Session": f"{session}-{pass_index}" if pass_index else session,
                        "X-Pheasant-Principal": "user:ada",
                    },
                )
        if benchmark:
            _drive_benchmark(client, engine, benchmark)
        for query, path, event in EVIDENCE:
            target = artifacts.get(path)
            if not target:
                continue
            client.post(
                "/evaluation/evidence",
                json={
                    "query": query,
                    "target_id": target,
                    "event_type": event,
                    "principal": "user:ada",
                    "session_id": "sess-ada",
                    "interaction_id": f"shot-{path}-{event}",
                },
            )
        app.state.interaction_buffer.flush()

    run_session_digests(engine)
    run_candidate_rules(engine)
    engine.sync_source(RECORDS_SOURCE, "full")
    _evaluate(engine)
    _tune(engine)


def _evaluate(engine) -> None:
    import pheasant.evaluation as evaluation

    outcome = evaluation.run(engine)
    passed = sum(1 for gate in outcome.gates if gate.passed)
    print(f"  evaluation: {outcome.status}, {passed}/{len(outcome.gates)} gates passed")
    if outcome.status not in ("completed", "truncated"):
        raise SystemExit(f"the seeded evaluation run ended as {outcome.status}")


def _tune(engine) -> None:
    import pheasant.tuning as tuning

    outcome = tuning.run(engine, force=True)
    decision = outcome.decision.outcome if outcome.decision else "none"
    print(f"  tuning: {outcome.status}, {outcome.trials_run} trials, decision {decision}")
    if outcome.status != "completed":
        raise SystemExit(f"the seeded tuning batch ended as {outcome.status}")


def _settle(page) -> None:
    page.wait_for_load_state("load")
    page.wait_for_timeout(1000)


def _open_place(page, label: str) -> None:
    link = page.locator('nav[aria-label="Main"]').get_by_role("link", name=label, exact=True)
    if link.count() and link.first.is_visible():
        link.first.click()
        return
    more = page.locator('nav[aria-label="Main"]').get_by_role("button", name="More")
    if more.count() and more.first.is_visible():
        more.first.click()
        if link.count() and link.first.is_visible():
            link.first.click()
            return
        page.keyboard.press("Escape")
    page.keyboard.press("Control+k")
    palette = page.get_by_role("dialog", name="Command bar")
    palette.get_by_role("combobox").fill(label)
    page.keyboard.press("Enter")


def _shoot(port: int, shots: dict[str, str]) -> None:
    from playwright.sync_api import sync_playwright

    TARGET.mkdir(parents=True, exist_ok=True)
    provisioned = Path("/opt/pw-browsers/chromium-1194/chrome-linux/chrome")
    launch: dict[str, object] = {}
    if provisioned.exists():
        launch["executable_path"] = str(provisioned)

    with sync_playwright() as play:
        browser = play.chromium.launch(**launch)
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=2)
        page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
        page.wait_for_timeout(1500)

        composer = page.locator(".composer textarea")
        composer.click()
        composer.fill("What restarts nightly, and who should be paged if it fails?")
        composer.press("Enter")
        page.wait_for_timeout(4000)

        for name, link in shots.items():
            if name == "activity":
                _open_place(page, "Sources")
                handbook = page.get_by_role("row").filter(has_text="handbook")
                handbook.get_by_role("button", name="Sync", exact=True).click()
            _open_place(page, link or "Ask")
            _settle(page)
            page.wait_for_timeout(1200)
            if name == "command-bar":
                page.keyboard.press("Control+k")
                page.get_by_role("dialog", name="Command bar").wait_for()
            if name == "activity":
                finished = page.get_by_role("region", name="Finished")
                finished.get_by_text("Indexing handbook", exact=True).first.wait_for(timeout=60000)
            if name == "records":
                page.get_by_role("button", name="Show evidence").first.click()
                _settle(page)
                page.wait_for_timeout(600)
                page.get_by_role("button", name="Trace").first.click()
                page.wait_for_timeout(500)
                keys = page.get_by_title("the content-addressed ids this call returned")
                if keys.count():
                    keys.first.click()
                    page.wait_for_timeout(400)
                    content_key = page.locator(".sidepanel__key")
                    if content_key.count():
                        content_key.first.click()
                        _settle(page)
                        page.wait_for_timeout(600)
                        resolved = page.locator(".sidepanel__resolved pre").count()
                        print(f"  panel: key selected, resolved={resolved}")
                        if not resolved:
                            raise SystemExit(
                                "the selected content key did not resolve to text -- "
                                "the recorded result ids and /nodes/content disagree"
                            )
                else:
                    raise SystemExit("no content keys on the trace -- nothing to select")
            if name == "graph":
                clear = page.get_by_role("button", name="Clear ✕")
                if clear.count():
                    clear.first.click()
                    _settle(page)
                    page.wait_for_timeout(600)
                page.get_by_role("button", name="Show all", exact=True).click()
                page.get_by_label("Graph layout").select_option("cose")
                _settle(page)
                page.wait_for_timeout(9000)
                drawn = page.locator(".graph-badge").first.inner_text()
                print(f"  graph: {drawn}")
                count = int("".join(ch for ch in drawn if ch.isdigit()) or 0)
                if count < MIN_GRAPH_NODES:
                    raise SystemExit(
                        f"the graph canvas drew {count} nodes -- expanding it did not "
                        f"take, and the shot would be a subselection again"
                    )
            if name == "evaluation":
                tile = page.locator(".eval-tiles__item").first
                tile.click()
                _settle(page)
                page.wait_for_timeout(800)
                if not page.locator(".eval-detail").count():
                    raise SystemExit(
                        "clicking a health tile opened no calculation -- the page cannot "
                        "resolve an aggregate to the formula behind it"
                    )
                pass
            out = TARGET / f"{name}.png"
            page.screenshot(path=str(out))
            print(f"  {out.relative_to(REPO)}  ({out.stat().st_size // 1024} KiB)")
            if name == "command-bar":
                page.keyboard.press("Escape")
            if name == "evaluation":
                gates = page.locator("section.eval-section").filter(has_text="Hard gates").first
                if not gates.count():
                    raise SystemExit("no gates section on the page")
                gates.scroll_into_view_if_needed()
                page.wait_for_timeout(400)
                shot = TARGET / "evaluation-gates.png"
                gates.screenshot(path=str(shot))
                print(f"  {shot.relative_to(REPO)}  ({shot.stat().st_size // 1024} KiB)")
        browser.close()


def _shoot_tuning(port: int) -> None:
    from playwright.sync_api import sync_playwright

    provisioned = Path("/opt/pw-browsers/chromium-1194/chrome-linux/chrome")
    launch: dict[str, object] = {}
    if provisioned.exists():
        launch["executable_path"] = str(provisioned)

    panels = {
        "tuning-health": 'section:has(h2:text("Live pipeline health"))',
        "tuning-diagnosis": 'section:has(h2:text("Where retrieval loses documents"))',
        "tuning-sweeps": 'section:has(h2:text("Parameter sweeps"))',
        "tuning-decision": 'section:has(h2:text("Decision"))',
        "tuning-config": 'section:has(h2:text("What this region ranks with"))',
    }
    with sync_playwright() as play:
        browser = play.chromium.launch(**launch)
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=2)
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
        page.wait_for_timeout(1200)
        _open_place(page, "Tuning")
        _settle(page)
        page.wait_for_timeout(2500)
        opener = page.locator(
            'section:has(h2:text("Where retrieval loses documents")) .explain > summary'
        )
        if opener.count():
            opener.first.click()
            page.wait_for_timeout(400)

        for name, selector in panels.items():
            panel = page.locator(selector)
            if not panel.count():
                raise SystemExit(f"the tuning page has no {name!r} panel to photograph")
            panel.first.scroll_into_view_if_needed()
            page.wait_for_timeout(400)
            out = TARGET / f"{name}.png"
            panel.first.screenshot(path=str(out))
            print(f"  {out.relative_to(REPO)}  ({out.stat().st_size // 1024} KiB)")
        if errors:
            raise SystemExit(f"the tuning page raised: {errors}")
        browser.close()


def _shoot_taxonomy(port: int) -> None:
    from playwright.sync_api import sync_playwright

    provisioned = Path("/opt/pw-browsers/chromium-1194/chrome-linux/chrome")
    launch: dict[str, object] = {}
    if provisioned.exists():
        launch["executable_path"] = str(provisioned)

    with sync_playwright() as play:
        browser = play.chromium.launch(**launch)
        page = browser.new_page(viewport=WIDE_VIEWPORT, device_scale_factor=2)
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
        page.wait_for_timeout(1200)

        composer = page.locator(".composer textarea")
        composer.click()
        composer.fill("What restarts nightly, and who should be paged if it fails?")
        composer.press("Enter")
        _settle(page)
        page.wait_for_timeout(3000)

        page.get_by_role("button", name="Taxonomy", exact=True).click()
        _settle(page)
        page.wait_for_timeout(1500)
        rows = page.locator(".browser__rows")
        for name in ("handbook", "runbooks", "kestrel.md"):
            rows.locator(".browser-row", has_text=name).first.click()
            _settle(page)
            page.wait_for_timeout(700)
        if not page.locator(".browser__viewer").filter(has_text="Kestrel Runbook").count():
            raise SystemExit("the taxonomy view did not open the runbook in its viewer")
        page.wait_for_timeout(800)
        out = TARGET / "taxonomy.png"
        page.screenshot(path=str(out))
        print(f"  {out.relative_to(REPO)}  ({out.stat().st_size // 1024} KiB)")

        page.get_by_role("button", name="Collapse Sources", exact=True).click()
        page.wait_for_timeout(400)
        page.get_by_role("button", name="Open Taxonomy as its own tile", exact=True).click()
        page.wait_for_timeout(400)
        grip = page.locator('[data-tile-grip="taxonomy"]')
        grip.focus()
        page.keyboard.press("ArrowUp")
        page.wait_for_timeout(300)
        if not page.locator('[data-column="right"] > [data-tile="taxonomy"]').count():
            raise SystemExit("the taxonomy tile did not reach the right column")
        page.wait_for_timeout(800)
        out = TARGET / "taxonomy-tiles.png"
        page.screenshot(path=str(out))
        print(f"  {out.relative_to(REPO)}  ({out.stat().st_size // 1024} KiB)")
        if errors:
            raise SystemExit(f"the Notebook raised: {errors}")
        browser.close()


def _shoot_run_states(port: int, config) -> None:
    from playwright.sync_api import sync_playwright

    from pheasant.evaluation import store as evaluation_store
    from pheasant.evaluation.runner import reclaim_interrupted_runs
    from pheasant.persistence.state_store import StateStore

    state = StateStore.from_config(config)
    provisioned = Path("/opt/pw-browsers/chromium-1194/chrome-linux/chrome")
    launch: dict[str, object] = {}
    if provisioned.exists():
        launch["executable_path"] = str(provisioned)

    try:
        snapshot = evaluation_store.latest_run(state, config.knowledge_base_id)
        snapshot_id = str(snapshot["snapshot_id"]) if snapshot else "kb-demo"
        with sync_playwright() as play:
            browser = play.chromium.launch(**launch)
            page = browser.new_page(viewport=VIEWPORT, device_scale_factor=2)

            from pheasant.evaluation.contracts import utc_now

            now = utc_now()
            evaluation_store.open_run(
                state,
                run_id="run-inflight",
                kb_id=config.knowledge_base_id,
                snapshot_id=snapshot_id,
                started_at=now,
                mode="current_state",
                config_digest="demo",
                owner="indexer-0:31",
                total_units=36,
            )
            evaluation_store.heartbeat_run(
                state,
                run_id="run-inflight",
                now=now,
                phase="replay",
                detail="anchor/B3",
                completed_units=15,
            )
            page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
            page.wait_for_timeout(1200)
            _open_place(page, "Quality")
            _settle(page)
            page.wait_for_timeout(1200)
            if not page.locator(".eval-progress__bar").count():
                raise SystemExit("no progress bar for a running batch")
            out = TARGET / "evaluation-running.png"
            page.locator(".eval-progress").first.screenshot(path=str(out))
            print(f"  {out.relative_to(REPO)}  ({out.stat().st_size // 1024} KiB)")

            time.sleep(2)
            reclaimed = reclaim_interrupted_runs(
                state, config.knowledge_base_id, stale_after_seconds=1
            )
            if "run-inflight" not in reclaimed:
                raise SystemExit("the stalled run was not reclaimed; nothing to photograph")
            page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
            page.wait_for_timeout(1200)
            _open_place(page, "Quality")
            _settle(page)
            page.wait_for_timeout(1200)
            if not page.locator(".eval-progress__note").count():
                raise SystemExit("no explanation rendered for an interrupted run")
            out = TARGET / "evaluation-interrupted.png"
            page.locator(".eval-progress").first.screenshot(path=str(out))
            print(f"  {out.relative_to(REPO)}  ({out.stat().st_size // 1024} KiB)")
            browser.close()
    finally:
        state.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Regenerate the UI screenshots the README shows.\n"
            "\n"
            "Repeatable on purpose. A screenshot checked in once and never regenerated is a\n"
            "picture of a UI that no longer exists — the same rot `sync_version.py` exists\n"
            "to prevent for image tags — so this seeds a region, drives a real browser\n"
            "against the real built UI, and overwrites `docs/assets/ui/*.png`.\n"
            "\n"
            "    npm --prefix ui ci && npm --prefix ui run build\n"
            "    PHEASANT_DATABASE_URL=postgresql://... python scripts/screenshot_ui.py\n"
            "\n"
            "The state store is PostgreSQL with pg_textsearch, so point\n"
            "`PHEASANT_DATABASE_URL` at an empty database on the `deploy/postgres` image;\n"
            "the region is written into it.\n"
            "\n"
            "Everything it shows is produced by the product: the corpus is indexed by the\n"
            "ordinary pipeline, the records are written through `POST /artifacts/records`,\n"
            "and the proposals on the Artifacts page are mined from real searches this\n"
            "script performs. Nothing is mocked for the camera.\n"
        )
    )
    parser.add_argument(
        "--keep", action="store_true", help="Leave the seeded region on disk for inspection."
    )
    parser.add_argument(
        "--root",
        type=Path,
        help=(
            "Seed the region here (a directory that must not exist yet) instead of a "
            "temporary one. The Sources rail shows each source's path, and a temporary "
            "directory under a home folder puts the user name in every published "
            "screenshot; a neutral root such as C:/pheasant-shots or /tmp/pheasant-shots "
            "does not."
        ),
    )
    parser.add_argument(
        "--no-benchmark",
        action="store_true",
        help=(
            "Skip the SciFact corpus. The retrieval and tuning panels then run "
            "over the nine-document narrative corpus, where every query is "
            "served whatever the ranking does — useful for a fast local run, "
            "and not what should be published."
        ),
    )
    parser.add_argument(
        "--only",
        choices=["all", "taxonomy"],
        default="all",
        help="Regenerate one group of screenshots; the region is seeded the same either way.",
    )
    args = parser.parse_args()

    import os

    if not os.environ.get("PHEASANT_DATABASE_URL"):
        raise SystemExit(
            "PHEASANT_DATABASE_URL is unset. The state store is PostgreSQL; point it at an\n"
            "empty database on the deploy/postgres image (pg_textsearch preloaded)."
        )
    dist = REPO / "ui" / "dist"
    if not (dist / "index.html").exists():
        raise SystemExit(
            "ui/dist is missing. Build it first:\n  npm --prefix ui ci && npm --prefix ui run build"
        )

    import uvicorn

    from pheasant.api.app import create_app
    from pheasant.config.schema import PheasantConfig

    if args.root:
        if args.root.exists():
            raise SystemExit(f"--root {args.root} already exists; name a directory to create")
        args.root.mkdir(parents=True)
        root = args.root.resolve()
    else:
        root = Path(tempfile.mkdtemp(prefix="pheasant-shots-"))
    try:
        benchmark = None if args.no_benchmark else _fetch_benchmark(root)
        config_path = _seed(root, benchmark)
        config = PheasantConfig.model_validate(
            yaml.safe_load(config_path.read_text(encoding="utf-8"))
        )
        _drive(create_app(config, config_path=str(config_path)), benchmark)
        app = create_app(config, config_path=str(config_path))

        port = _free_port()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        else:
            raise SystemExit("the server did not start")

        print(f"Serving the seeded region on 127.0.0.1:{port}")
        if args.only == "all":
            _shoot(
                port,
                {
                    "notebook": "Ask",
                    "command-bar": "Ask",
                    "records": "Artifacts",
                    "evaluation": "Retrieval quality",
                    "tuning": "Tuning",
                    "sources": "Sources",
                    "activity": "Activity",
                    "graph": "Graph",
                },
            )
            _shoot_tuning(port)
        _shoot_taxonomy(port)
        if args.only == "all":
            _shoot_run_states(port, config)
        server.should_exit = True
        thread.join(timeout=10)
        print(json.dumps({"screenshots": sorted(p.name for p in TARGET.glob("*.png"))}))
    finally:
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
