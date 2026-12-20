"""Activity's ingest monitor and its fixes, on both surfaces.

A web collection over a local site with one readable page, one script shell
(markup and a script, no text) and one that answers 503, beside a Markdown
folder. What it holds down:

* ``GET /ingest/monitor`` and MCP ``get_ingest_monitor`` answer alike: each
  source's lane (its partition), its freshness (the watermark its last sync
  moved), whether its links are catching up, and what did not read;
* each item offers only the fixes that can work: *Retry tonight* for a web
  page that was refused or busy, *Use rendered fetch* only for a shell and only
  with a page renderer installed, *Upload as files* always;
* ``recheck_documents`` (``POST .../documents/recheck``) with ``when:
  tonight`` makes a never-read page due at 02:00 UTC and starts nothing, and is
  refused, with one text on both surfaces, for a folder;
* ``fetch: rendered`` reads the shell again through the renderer, and the
  rendered text is what gets indexed.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import sync_ledger
from pheasant.services.errors import InvalidRequest
from pheasant.sync import partitions

SHELL = (
    b"<!doctype html><html><head><title>App</title>"
    b'<script src="/bundle.js"></script></head><body><div id="root"></div></body></html>'
)
PAGE = (
    b"<!doctype html><html><head><title>Guide</title></head><body><h1>Guide</h1>"
    b"<p>The quillfeather gateway routes every request through one lane.</p></body></html>"
)
RENDERED = (
    "<!doctype html><html><head><title>App</title></head><body><h1>App</h1>"
    "<p>The marrowbine console renders its catalogue in the browser.</p></body></html>"
)


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's spelling
            if self.path.startswith("/busy"):
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == "/robots.txt":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = SHELL if self.path.startswith("/app") else PAGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory, site: str) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("monitor")
    notes = root / "workspace" / "notes"
    notes.mkdir(parents=True)
    (notes / "lane.md").write_text("# Lanes\n\nOne lane per source.\n", encoding="utf-8")
    urls = [f"{site}/guide", f"{site}/app", f"{site}/busy"]
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "monitor",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "workspace_root": str(root / "workspace"),
                "exports_path": str(root / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "assistant": {"provider": "none"},
            "ingestion": {"extractor": {"html_text": True}},
            "sources": [
                {"name": "notes", "type": "markdown_folder", "path": str(notes)},
                {
                    "name": "web",
                    "type": "web_collection",
                    "urls": urls,
                    "sync": {"on_startup": False},
                    "connector": {"allow_experimental": True},
                },
            ],
        }
    )
    tools = PheasantTools(config)
    for source in ("notes", "web"):
        tools.engine.sync_source(source, "full")
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))
    return {"config": config, "tools": tools, "client": client, "kb": config.knowledge_base_id}


pytestmark = pytest.mark.module_database


def _steady(view: dict[str, Any]) -> dict[str, Any]:
    """The monitor less what moves with the clock between two reads."""

    for row in view["sources"]:
        row["freshness"].pop("seconds", None)
    return view


def _row(view: dict[str, Any], name: str) -> dict[str, Any]:
    return next(row for row in view["sources"] if row["source"] == name)


def _actions(item: dict[str, Any]) -> list[str]:
    return [fix["action"] for fix in item["fixes"]]


def test_the_monitor_answers_alike_on_both_surfaces(region: dict[str, Any]) -> None:
    http = region["client"].get("/ingest/monitor")
    assert http.status_code == 200, http.text
    mcp = region["tools"].get_ingest_monitor(region["kb"])
    assert _steady(http.json()) == _steady(mcp)


def test_each_source_says_its_lane_and_freshness(region: dict[str, Any]) -> None:
    view = region["tools"].get_ingest_monitor(region["kb"])
    for name in ("notes", "web"):
        row = _row(view, name)
        assert row["lane"]["partition"] == partitions.partition_of(region["kb"], name)
        assert row["lane"]["reserved"] is False
        # A finished sync moved the watermark: what a search reads is dated.
        assert row["freshness"]["committed_at"], row
        assert row["freshness"]["seq"] is not None
        assert row["links"] == {"catching_up": False}
    assert view["renderer"] is False


def test_each_source_states_its_freshness_target_beside_what_was_measured(
    region: dict[str, Any],
) -> None:
    from pheasant.services.ingest_monitor import target_for

    view = region["tools"].get_ingest_monitor(region["kb"])
    notes, web = _row(view, "notes"), _row(view, "web")
    assert notes["freshness"]["target"] == {
        "kind": "pushed",
        "seconds": None,
        "label": "Indexed after submission",
    }
    assert web["freshness"]["target"]["kind"] == "scheduled"
    from types import SimpleNamespace

    scheduler = SimpleNamespace(enabled=True, interval_seconds=900)
    source = SimpleNamespace(
        name="remote",
        sync=SimpleNamespace(
            min_interval_seconds=None, pipeline=True, schedule="auto", paused=False
        ),
    )
    context = SimpleNamespace(
        config=SimpleNamespace(sync=SimpleNamespace(scheduler=scheduler), sources=[source]),
        state=None,
    )
    for kind in ("sharepoint", "onedrive", "gdrive", "google_drive"):
        assert target_for({"type": kind, "name": "remote"}, context) == {
            "kind": "scheduled",
            "label": "Scheduled checks: every 15 min",
            "seconds": None,
        }
    source.sync.min_interval_seconds = 3600
    remote = {"type": "sharepoint", "name": "remote"}
    assert "1 h" in target_for(remote, context)["label"]
    scheduler.enabled = False
    assert "disabled" in target_for(remote, context)["label"]
    assert target_for({"type": "gtm_research"})["kind"] == "scheduled"
    # Both syncs committed documents today, so the median is measured.
    measured = notes["freshness"]["measured"]
    assert measured and measured["documents"] >= 1 and measured["p50_seconds"] is not None


def test_a_member_past_its_lease_is_gone_not_standing_by(region: dict[str, Any]) -> None:
    """Found on prod: the revision a rollout replaced read "standby" for good."""

    from datetime import UTC, datetime, timedelta

    state = region["tools"].engine.state
    now = datetime.now(UTC)
    rows = [("monitor-live", now), ("monitor-gone", now - timedelta(minutes=2))]
    for owner, beat in rows:
        state.conn.execute(
            "INSERT INTO indexer_members(owner,started_at,heartbeat_at) VALUES(?,?,?)",
            (owner, beat.isoformat(), beat.isoformat()),
        )
    state.conn.commit()
    try:
        view = region["tools"].get_ingest_monitor(region["kb"])["indexers"]
        live = {member["owner"]: member["live"] for member in view["members"]}
        assert live["monitor-live"] is True and live["monitor-gone"] is False
        assert view["standby"] == sum(
            1 for member in view["members"] if member["live"] and not member["partitions"]
        )
        assert view["standby"] >= 1
    finally:
        state.conn.execute(
            "DELETE FROM indexer_members WHERE owner IN ('monitor-live','monitor-gone')"
        )
        state.conn.commit()


def test_unreadable_items_offer_only_the_fixes_that_can_work(region: dict[str, Any]) -> None:
    web = _row(region["tools"].get_ingest_monitor(region["kb"]), "web")
    items = {item["path"].rsplit("/", 1)[-1]: item for item in web["unreadable"]["items"]}
    busy = next(item for key, item in items.items() if key.startswith("busy"))
    assert _actions(busy) == ["retry_now", "retry_tonight", "upload_as_files"]
    shell = next(item for key, item in items.items() if key.startswith("app"))
    assert shell["reason"] == "script_shell"
    # No renderer installed: rendered fetch is not offered.
    assert _actions(shell) == ["retry_now", "upload_as_files"]
    assert web["unreadable"]["total"] >= 2
    assert _row(region["tools"].get_ingest_monitor(region["kb"]), "notes")["unreadable"] == {
        "total": 0,
        "items": [],
    }


def test_retry_tonight_makes_a_page_due_at_two_and_starts_nothing(
    region: dict[str, Any], site: str
) -> None:
    busy = f"{site}/busy"
    answer = region["client"].post(
        "/sync/pipelines/web/documents/recheck", json={"paths": [busy], "when": "tonight"}
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    due = datetime.fromisoformat(body["due_at"])
    assert (due.hour, due.minute) == (sync_ledger.TONIGHT_HOUR_UTC, 0)
    assert due > datetime.now(UTC)
    assert body["sync"] is None and body["marked_due"] == 1
    cursor = region["tools"].engine.state.get_source_checkpoint("web")["cursor"]
    entry = cursor["validators"][busy]
    assert entry["checked_at"] + entry["interval"] == pytest.approx(due.timestamp())
    # The same through MCP, and the same answer.
    again = region["tools"].recheck_documents(region["kb"], "web", [busy], "tonight")
    assert {k: again[k] for k in ("due_at", "sync", "when")} == {
        k: body[k] for k in ("due_at", "sync", "when")
    }


def test_retry_tonight_is_refused_alike_for_a_folder(region: dict[str, Any]) -> None:
    http = region["client"].post(
        "/sync/pipelines/notes/documents/recheck", json={"paths": ["lane.md"], "when": "tonight"}
    )
    assert http.status_code == InvalidRequest.status
    with pytest.raises(ValueError) as refused:
        region["tools"].recheck_documents(region["kb"], "notes", ["lane.md"], "tonight")
    assert str(refused.value) in http.text
    assert "only a web page can be retried tonight" in str(refused.value)


def test_rendered_fetch_reads_the_shell_through_a_renderer(
    region: dict[str, Any], site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def render(url: str) -> tuple[str, str, str]:
        calls.append(url)
        return url, "text/html", RENDERED

    import pheasant.extensions as extensions

    monkeypatch.setattr(extensions, "page_renderer", lambda: render)
    view = region["tools"].get_ingest_monitor(region["kb"])
    shell = next(i for i in _row(view, "web")["unreadable"]["items"] if "/app" in i["path"])
    assert "use_rendered" in _actions(shell)
    assert view["renderer"] is True

    tools = region["tools"]
    tools.configure_sync_pipeline(region["kb"], "web", {"fetch": "rendered"})
    sync_ledger.recheck(tools.services, "web", [f"{site}/app"], region["kb"])
    tools.engine.sync_source("web", "incremental")
    assert calls == [f"{site}/app"]
    hits = tools.search_context(region["kb"], "marrowbine console catalogue", max_results=5)
    assert "marrowbine" in repr(hits["results"]).lower()
    # Rendered, it is no longer a shell: the monitor stops offering a fix for it.
    after = _row(tools.get_ingest_monitor(region["kb"]), "web")["unreadable"]["items"]
    assert not any("/app" in item["path"] for item in after)


def test_an_unknown_fetch_mode_is_refused(region: dict[str, Any]) -> None:
    answer = region["client"].patch("/sync/pipelines/web", json={"fetch": "magic"})
    assert answer.status_code == InvalidRequest.status
    assert "fetch must be one of direct, rendered" in answer.text


def test_a_refused_page_offers_rendered_fetch_and_upload() -> None:
    from pheasant.services.ingest_monitor import fixes_for

    fixes = [
        f["action"]
        for f in fixes_for("web_collection", "HTTPError: HTTP Error 403: Forbidden", renderer=True)
    ]
    assert "use_rendered" in fixes and "upload_as_files" in fixes
    assert "use_rendered" not in [
        f["action"]
        for f in fixes_for("web_collection", "HTTPError: HTTP Error 403", renderer=False)
    ]
