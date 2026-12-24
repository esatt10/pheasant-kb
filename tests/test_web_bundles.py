from __future__ import annotations

import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.sync.engine import SyncEngine
from pheasant.sync.web_bundles import split

URL = "https://docs.example.test/llms-full.txt"
AT = "docs.example.test/llms-full.txt"


def titled(name: str, body: str) -> str:
    return f"# {name.title()}\n\nSource: /guide/{name}\n\n{body}\n\n"


def front(name: str, body: str) -> str:
    return (
        f'---\ntitle: "{name}"\nurl: https://docs.example.test/docs/{name}\n'
        f"description: about\n---\n\n# {name}\n\n{body}\n\n"
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("text", "names"),
    [
        (
            "# Welcome\n\n> All of it\n\n" + titled("one", "a") + titled("two", "b"),
            ["index", "guide/one", "guide/two"],
        ),
        (front("one", "a\n\n---\n\nrule") + front("two", "b"), ["docs/one", "docs/two"]),
        (
            "# All\n\n## API\n\n# First\n\na\n\n---\n\n## Not a page\n\n---\n\n# Second page!\n\nx"
            "\n\n```yaml\n---\n\n# comment\n```\n\n---\n\n# Second page!\n\ny\n",
            ["index", "second-page", "second-page-2"],
        ),
    ],
)
def test_each_format_splits_without_losing_a_byte(text, names, newline):
    content = text.replace("\n", newline).encode()
    pages = split(URL, AT, content)
    assert [page.relative_path for page in pages] == [f"{AT}/{name}.md" for name in names]
    assert b"".join(content[page.start : page.end] for page in pages) == content
    for page in pages:
        assert page.sha256 == hashlib.sha256(content[page.start : page.end]).hexdigest()


def test_other_hosts_and_plain_text_are_not_page_boundaries():
    assert split(URL, AT, b"# One\n\nplain text\n\n# Two\n\nmore\n") == []
    foreign = "# Quote\n\nSource: https://elsewhere.test/a\n\n" * 3
    assert split(URL, AT, foreign.encode()) == []


def test_an_unclosed_fence_does_not_swallow_the_rest():
    text = "# A\n\n```sh\nnever closed\n\n```python\nx\n```\n\n---\n\n# B\n\nb\n\n---\n\n# C\n\nc\n"
    assert [p.relative_path for p in split(URL, AT, text.encode())] == [
        f"{AT}/index.md",
        f"{AT}/b.md",
        f"{AT}/c.md",
    ]


class Site:
    def __init__(self) -> None:
        self.pages: dict[str, str] = {}
        self.status = 200
        self.mime = "text/plain"
        self.body: bytes | None = None
        self.requests: list[int] = []

    def content(self) -> bytes:
        if self.body is not None:
            return self.body
        return "".join(titled(name, body) for name, body in self.pages.items()).encode()


@pytest.fixture()
def site():
    state = Site()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if not self.path.endswith("llms-full.txt"):
                self.send_error(404)
                return
            body = state.content()
            tag = hashlib.sha256(body).hexdigest()
            status = state.status
            if status == 200 and self.headers.get("If-None-Match") == tag:
                status = 304
            state.requests.append(status)
            self.send_response(status)
            self.send_header("Content-Type", state.mime)
            self.send_header("ETag", tag)
            if status != 304:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if status != 304:
                self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/llms-full.txt"
    yield state
    server.shutdown()
    server.server_close()


def engine_for(tmp_path, site, interval=0, **source) -> SyncEngine:
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "bundles",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [
                {
                    "name": "web",
                    "type": "web_collection",
                    "path": str(tmp_path / "web"),
                    "urls": [site.url],
                    "connector": {"allow_experimental": True},
                    "sync": {"interval_seconds": interval},
                    **source,
                }
            ],
        }
    )
    engine = SyncEngine(config)
    engine.state.migrate()
    return engine


def held(engine) -> dict[str, str]:
    return {
        row["relative_path"].rsplit("/", 1)[-1]: row["sha256"]
        for row in engine.state.rows("SELECT relative_path, sha256 FROM artifacts")
    }


def graph(engine):
    nodes = {
        row["node_id"]
        for row in engine.state.rows("SELECT node_id FROM graph_nodes WHERE type <> 'source'")
    }
    edges = {
        (row["source"], row["target"], row["type"])
        for row in engine.state.rows("SELECT source, target, type FROM graph_edges")
    }
    return nodes, edges


def test_only_changed_pages_are_written_and_removed_ones_leave(tmp_path, site):
    site.pages = {f"page{i}": f"The quokka {i} explains step {i}." for i in range(12)}
    engine = engine_for(tmp_path, site)
    first = engine.sync_source("web", "incremental")
    assert first.indexed_artifacts == 12
    before = held(engine)

    same = engine.sync_source("web", "incremental")
    assert same.indexed_artifacts == 0
    assert site.requests == [200, 304]

    site.pages["page3"] = "The wombat replaced step 3."
    del site.pages["page5"]
    site.pages["fresh"] = "A new numbat page."
    changed = engine.sync_source("web", "incremental")
    assert changed.indexed_artifacts == 2
    after = held(engine)
    assert set(before) - set(after) == {"page5.md"}
    assert {name for name in after if before.get(name) != after[name]} == {"page3.md", "fresh.md"}
    text = " ".join(r["text"] for r in engine.state.rows("SELECT text FROM chunks"))
    assert "wombat" in text and "quokka 3 " not in text and "quokka 5 " not in text

    incremental = graph(engine)
    engine.sync_source("web", "full")
    assert held(engine) == after
    assert graph(engine) == incremental


@pytest.mark.parametrize("failure", ["error", "html", "shrunk"])
def test_a_bad_answer_keeps_every_page_and_says_so(tmp_path, site, failure):
    site.pages = {f"page{i}": f"Body {i}" for i in range(8)}
    engine = engine_for(tmp_path, site)
    engine.sync_source("web", "incremental")
    before = held(engine)
    if failure == "error":
        site.status = 503
    elif failure == "html":
        site.mime, site.body = "text/html", b"<html><body><p>Down for maintenance</p></body></html>"
    else:
        site.pages = {"page0": "Body 0", "page1": "Body 1"}
    result = engine.sync_source("web", "incremental")
    assert held(engine) == before
    assert result.details["unreadable_items"] == 1

    site.status, site.mime, site.body = 200, "text/plain", None
    site.pages = {f"page{i}": f"Body {i}" for i in range(8)} | {"page0": "Edited"}
    engine.sync_source("web", "incremental")
    assert {n for n, sha in held(engine).items() if before[n] != sha} == {"page0.md"}


def test_a_page_not_due_makes_no_request_and_keeps_its_pages(tmp_path, site):
    site.pages = {f"page{i}": f"Body {i}" for i in range(4)}
    engine = engine_for(tmp_path, site, interval=3600)
    engine.sync_source("web", "incremental")
    engine.sync_source("web", "incremental")
    assert site.requests == [200]
    assert len(held(engine)) == 4


def test_a_whole_file_indexed_before_is_replaced_by_its_pages(tmp_path, site, monkeypatch):
    from pheasant.sync import web_connector

    site.pages = {f"page{i}": f"Body {i}" for i in range(4)}
    engine = engine_for(tmp_path, site, interval=3600)
    with monkeypatch.context() as patch:
        patch.setattr(web_connector.web_bundles, "is_bundle", lambda url: False)
        engine.sync_source("web", "incremental")
    assert set(held(engine)) == {"llms-full.txt"}
    engine.sync_source("web", "incremental")
    assert set(held(engine)) == {f"page{i}.md" for i in range(4)}


def test_a_file_that_is_not_a_bundle_is_read_whole_with_one_request(tmp_path, site):
    site.body = b"# Only one page\n\nPlain text.\n"
    engine = engine_for(tmp_path, site)
    engine.sync_source("web", "incremental")
    assert set(held(engine)) == {"llms-full.txt"}
    assert site.requests == [200]


def test_excluded_pages_are_left_out(tmp_path, site):
    site.pages = {f"page{i}": f"Body {i}" for i in range(4)}
    engine = engine_for(tmp_path, site, exclude=["**/page2.md"])
    engine.sync_source("web", "incremental")
    assert set(held(engine)) == {"page0.md", "page1.md", "page3.md"}


def test_a_stopped_pass_does_not_record_the_bundle_as_read(tmp_path, site):
    site.pages = {f"page{i}": f"Body {i}" for i in range(4)}
    engine = engine_for(tmp_path, site)
    connector = engine.connector_for("web") if hasattr(engine, "connector_for") else None
    if connector is None:
        from pheasant.sync.connectors import connector_for_source

        connector = connector_for_source(engine.config.sources[0], engine.state)
    connector.begin_sync("incremental")
    items = connector.list_items()
    cursor, _ = connector.partial_checkpoint_from_items(items, {items[0].identity})
    assert "bundles" not in cursor and cursor["validators"] == {}
    cursor, _ = connector.partial_checkpoint_from_items(items, {i.identity for i in items})
    assert len(cursor["bundles"][site.url]) == 4


def test_the_ledger_and_recheck_reach_a_page_through_its_file(tmp_path, site):
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app

    site.pages = {f"page{i}": f"Body {i}" for i in range(4)}
    engine = engine_for(tmp_path, site, interval=3600)
    engine.sync_source("web", "incremental")
    with TestClient(create_app(engine.config)) as client:
        listed = client.get("/sync/pipelines/web/documents").json()["documents"]
        assert len(listed) == 4
        assert all(row["next_check_at"] and row["server_said"] == "200" for row in listed)
        answer = client.post(
            "/sync/pipelines/web/documents/recheck",
            json={"paths": [listed[0]["path"]], "when": "tonight"},
        )
        assert answer.json()["marked_due"] == 1
