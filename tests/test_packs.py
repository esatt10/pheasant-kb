from __future__ import annotations

import importlib
import io
import json
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.services import kb_scope

pytest.importorskip("cryptography")
pytest.importorskip("duckdb")
pytest.importorskip("lancedb")


def _config(tmp: Path, dimensions: int = 64) -> PheasantConfig:
    for name in ("ws", "state", "exports"):
        (tmp / name).mkdir(exist_ok=True)
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "kb",
                "defaults": "standalone",
                "workspace_root": str(tmp / "ws"),
                "state_path": str(tmp / "state"),
                "exports_path": str(tmp / "exports"),
            },
            "knowledge_bases": {"enabled": True},
            "search": {
                "embeddings": {"enabled": True, "provider": "stub", "dimensions": dimensions}
            },
            "sources": [],
        }
    )


class Region:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, **options: Any) -> None:
        self.config = _config(tmp, **options)
        self.tmp = tmp
        app_module = importlib.import_module("pheasant.api.app")
        held: dict[str, Any] = {}
        register = app_module.register_pack_routes

        def capture(app: Any, *, services: Any) -> None:
            held["services"] = services
            register(app, services=services)

        monkeypatch.setattr(app_module, "register_pack_routes", capture)
        self.app = create_app(self.config)
        self.client = TestClient(self.app)
        self.state = self.app.state.state
        self.engine = self.app.state.engine
        self.synced: list[str] = []
        self.services = held["services"]
        self.paused = False

        def start(name: str, *_: Any) -> dict[str, Any]:
            self.synced.append(name)
            if not self.paused:
                self.engine.sync_source(name)
                kb_scope.invalidate()
            return {"status": "started"}

        object.__setattr__(self.services.indexing, "start_sync", start)

    def call(self, method: str, path: str, status: int = 200, **kw: Any) -> Any:
        found = self.client.request(method, path, **kw)
        assert found.status_code == status, found.text
        return found.json()

    def folder(self, kb: str, name: str, files: dict[str, str], **extra: Any) -> str:
        path = self.tmp / "ws" / kb / name
        for relative, text in files.items():
            target = path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        full = f"{kb}~{name}" if kb != "kb" else name
        from pheasant.registry.source_registry import SourceRegistry

        SourceRegistry(self.config, self.state).install(
            {"name": full, "type": "document_folder", "path": str(path), **extra}
        )
        self.engine.sync_source(full)
        kb_scope.invalidate()
        return full

    def kb(self, name: str) -> str:
        return self.call("POST", "/knowledge-bases", json={"name": name})["id"]

    def job(self, job_id: str, status: str = "succeeded") -> dict[str, Any]:
        for _ in range(200):
            job = self.call("GET", f"/jobs/{job_id}")
            if job["status"] in ("succeeded", "failed"):
                assert job["status"] == status, job["error"]
                return job
            time.sleep(0.1)
        raise AssertionError("the job never finished")

    def export(self, kb: str, **body: Any) -> tuple[dict[str, Any], bytes]:
        started = self.call("POST", f"/knowledge-bases/{kb}/packs", json=body)
        result = self.job(started["job_id"])["result"]
        got = self.client.get(result["download"])
        assert got.status_code == 200, got.text
        return result, got.content

    def inspect(self, data: bytes, status: int = 200) -> dict[str, Any]:
        return self.call(
            "POST",
            "/knowledge-bases/packs/inspect",
            status,
            files={"file": ("x.pkpack", io.BytesIO(data))},
        )

    def open(self, digest: str, **body: Any) -> dict[str, Any]:
        started = self.call("POST", "/knowledge-bases/packs/open", json={"pack": digest, **body})
        self.job(started["job_id"])
        return started

    def search(self, kb: str, query: str, mode: str = "text") -> list[dict[str, Any]]:
        return self.call(
            "POST",
            "/search",
            headers={"x-pheasant-knowledge-base": kb},
            json={"query": query, "mode": mode, "max_results": 5},
        )["results"]

    def another_company(self) -> None:
        self.state.execute("DELETE FROM pack_keys")
        self.state.execute("DELETE FROM pack_versions")


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PHEASANT_CREDENTIAL_KEY", "a key for these tests")
    made = Region(tmp_path, monkeypatch)
    with made.client:
        yield made
    kb_scope.invalidate()


FILES = {
    "guide.md": "# Kiln guide\n\nFire the kiln slowly.\n\n## Cooling\n\nThe zirconia shelf cools "
    "for nine hours. See [notes](notes/shift.md).\n",
    "notes/shift.md": "# Shift notes\n\nThe night shift checks the burner.\n",
}


def test_a_pack_opens_as_an_equal_knowledge_base(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    result, data = region.export(kb)
    assert result["documents"] == 2 and result["status"] == "ready"
    region.another_company()

    seen = region.inspect(data)
    assert seen["code"] == "PACK_SIGNER_UNKNOWN" and seen["status"] == "needs you"
    assert "model" not in seen
    refused = region.call("POST", "/knowledge-bases/packs/open", 403, json={"pack": seen["digest"]})
    assert "PACK_SIGNER_UNKNOWN" in json.dumps(refused)
    trusted = region.call(
        "POST",
        "/knowledge-bases/packs/signers",
        json={"pack": seen["digest"], "fingerprint": seen["signer"]["fingerprint"]},
    )
    assert trusted["model"]["match"] and trusted["model"]["to_embed"] == 0

    calls: list[int] = []
    embedder = region.engine.vectors.embedder
    real = embedder.embed
    embedder.embed = lambda texts: calls.append(len(texts)) or real(texts)
    opened = region.open(seen["digest"])
    embedder.embed = real
    copy = opened["knowledge_base"]
    assert copy == "ceramics-2" and calls == [16, 2]

    rows = {
        kb_id: region.state.rows(
            "SELECT a.relative_path, a.sha256, c.chunk_index, c.text, c.heading_path, "
            "c.start_line, c.end_line FROM artifacts a JOIN chunks c ON c.artifact_id=a.id "
            "WHERE a.source_id=? ORDER BY 1,3",
            (f"{kb_id}~docs",),
        )
        for kb_id in (kb, copy)
    }
    assert [dict(r) for r in rows[kb]] == [dict(r) for r in rows[copy]]
    for mode in ("text", "vector"):
        assert region.search(copy, "zirconia shelf", mode)
    edges = (
        "SELECT type, COUNT(*) AS n FROM graph_edges WHERE source_id=? GROUP BY type ORDER BY type"
    )
    mine = {r["type"]: r["n"] for r in region.state.rows(edges, (f"{kb}~docs",))}
    theirs = {r["type"]: r["n"] for r in region.state.rows(edges, (f"{copy}~docs",))}
    assert mine == theirs
    told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]
    assert told["status"] == "ready" and told["pack"]["digest"] == seen["digest"]

    again = region.call("POST", "/knowledge-bases/packs/open", 409, json={"pack": seen["digest"]})
    assert "PACK_ALREADY_OPEN" in json.dumps(again)


def test_nothing_that_should_stay_is_in_the_file(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        manifest = json.load(archive.extractfile("manifest.json"))
        names = archive.getnames()
    assert names[:2] == ["manifest.json", "signature.json"]
    assert {name.partition("/")[0].partition("-")[0] for name in names[2:]} == {
        "documents.parquet",
        "chunks.parquet",
        "vectors",
    }, names
    assert str(region.tmp) not in json.dumps(manifest) and "~" not in json.dumps(manifest)
    assert manifest["sources"][0]["origin"]["type"] == "document_folder"


@pytest.mark.parametrize("at", [0.2, 0.5, 0.9])
def test_a_damaged_pack_writes_nothing(region: Region, at: float) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    broken = bytearray(data)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        member = archive.getmember("chunks.parquet")
    where = member.offset_data + int(member.size * at)
    broken[where] ^= 0xFF
    seen = region.inspect(bytes(broken))
    before = region.state.rows("SELECT COUNT(*) AS n FROM sources")[0]["n"]
    refused = region.call("POST", "/knowledge-bases/packs/open", 422, json={"pack": seen["digest"]})
    assert "PACK_UNVERIFIED" in json.dumps(refused) and "chunks.parquet" in json.dumps(refused)
    assert region.state.rows("SELECT COUNT(*) AS n FROM sources")[0]["n"] == before
    assert not region.state.rows("SELECT 1 FROM opened_packs")


def test_another_model_opens_text_first_and_catches_up(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        held = {name: archive.extractfile(name).read() for name in archive.getnames()}
    manifest = json.loads(held["manifest.json"])
    for vector in manifest["spaces"][0]["probe"]:
        vector.reverse()
    from pheasant.packs import container, keys

    raw = container.canonical(manifest)
    pair = keys.region_key(region.config, region.state, keys.SIGNING)
    folder = region.tmp / "made"
    folder.mkdir()
    for name, content in held.items():
        (folder / name).write_bytes(content)
    out = io.BytesIO()
    container.write(
        out, raw, keys.sign(pair, raw, "x"), [folder / e["name"] for e in manifest["layers"]]
    )
    region.state.execute("DELETE FROM chunks WHERE source_id=?", (f"{kb}~docs",))
    seen = region.inspect(out.getvalue())
    assert not seen["model"]["match"] and seen["model"]["to_embed"] == seen["model"]["passages"]

    embedder = region.engine.vectors.embedder
    real = embedder.embed

    def refuse(texts: list[str]) -> Any:
        if len(texts) == 16:
            return real(texts)
        raise RuntimeError("the spend limit is reached")

    embedder.embed = refuse
    copy = region.open(seen["digest"])["knowledge_base"]
    told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]
    assert told["status"] == "catching up" and told["next"]["who"] == "nobody"
    assert region.search(copy, "zirconia shelf")
    embedder.embed = real
    region.state.execute("UPDATE opened_packs SET updated_at='2020-01-01T00:00:00+00:00'")
    from pheasant.services import pack_open

    assert pack_open.beat(region.services) == [f"{copy}~docs"]
    told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]
    assert told["status"] == "ready"


def test_an_unfinished_open_is_hidden_and_resumes(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    region.paused = True
    seen = region.inspect(data)
    started = region.call("POST", "/knowledge-bases/packs/open", json={"pack": seen["digest"]})
    copy = started["knowledge_base"]
    assert copy not in [k["id"] for k in region.call("GET", "/knowledge-bases")["knowledge_bases"]]
    region.call("GET", f"/knowledge-bases/{copy}", 404)
    region.paused = False
    region.state.execute("UPDATE opened_packs SET updated_at='2020-01-01T00:00:00+00:00'")
    from pheasant.services import pack_open

    pack_open.beat(region.services)
    region.job(started["job_id"])
    assert region.search(copy, "zirconia")


def test_only_your_own_pack_may_be_passed_on_without_its_terms_saying_so(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    seen = region.inspect(data)

    def passed_on(copy: str) -> bool:
        part = region.call("GET", f"/knowledge-bases/{copy}")["portability"]["parts"][0]
        return part["sharing"]["pack"]["allowed"]

    assert passed_on(region.open(seen["digest"], name="Mine")["knowledge_base"])
    region.another_company()
    region.inspect(data)
    region.call(
        "POST",
        "/knowledge-bases/packs/signers",
        json={"pack": seen["digest"], "fingerprint": seen["signer"]["fingerprint"]},
    )
    theirs = region.open(seen["digest"], name="Theirs", again=True, visibility="everyone")[
        "knowledge_base"
    ]
    assert not passed_on(theirs)
    refused = region.call("POST", f"/knowledge-bases/{theirs}/packs", 409, json={})
    assert refused["code"] == "NOTHING_TO_SHARE"


def test_what_a_source_holds_back_is_named_to_the_exporter(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    region.folder(kb, "secret", {"plan.md": "# Plan\n\nThe walrus moves in May.\n"})
    region.call(
        "PUT",
        f"/sources/{kb}~secret/sharing",
        headers={"x-pheasant-knowledge-base": kb},
        json={"pack": "no"},
    )
    told = region.call("POST", f"/knowledge-bases/{kb}/packs", json={"preview": True})
    assert told["code"] == "PACK_PARTIAL"
    assert told["left_out"][0]["source"] == f"{kb}~secret"
    _result, data = region.export(kb)
    assert b"walrus" not in data
    region.another_company()
    seen = region.inspect(data)
    assert seen["partial"] and "walrus" not in json.dumps(seen)


def test_a_pack_for_one_workspace_opens_only_there(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    mine = region.call("GET", "/knowledge-bases/packs/address")["address"]
    _result, data = region.export(kb, recipients=[mine])
    assert b"KnowledgePack" not in data
    assert region.inspect(data)["encrypted"]
    region.state.execute("DELETE FROM pack_keys WHERE kind='opening'")
    refused = region.inspect(data, 403)
    assert "PACK_PRIVATE" in json.dumps(refused)


def _everything(data: bytes, tmp: Path) -> str:
    import duckdb

    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        text = [json.dumps(json.load(archive.extractfile("manifest.json")))]
        for name in ("documents.parquet", "chunks.parquet"):
            (tmp / name).write_bytes(archive.extractfile(name).read())
    with duckdb.connect() as db:
        for name in ("documents.parquet", "chunks.parquet"):
            held = db.execute("SELECT * FROM read_parquet(?)", [str(tmp / name)]).fetchall()
            text += [repr(row) for row in held]
    return "\n".join(text)


def test_the_guard_reads_every_document_that_leaves(region: Region) -> None:
    kb = region.kb("ceramics")
    token = "gh" + "p_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5"
    region.folder(kb, "docs", {**FILES, "deploy.md": f"# Deploy\n\ntoken = {token}\n"})
    told = region.call("POST", f"/knowledge-bases/{kb}/packs", json={"preview": True})
    assert told["guard"] == {"checked": True, "held": 1}
    assert [e["code"] for e in told["left_out"]] == ["HELD_FOR_REVIEW"]
    result, data = region.export(kb)
    held = _everything(data, region.tmp)
    assert result["documents"] == 2 and "zirconia" in held
    assert token not in held and "deploy.md" not in held


@pytest.mark.parametrize("kind", ["report", "wiki"])
@pytest.mark.parametrize("shared", [True, False])
def test_a_saved_report_or_wiki_page_leaves_only_with_what_it_cites(
    region: Region, shared: bool, kind: str
) -> None:
    kb = region.kb("ceramics")
    docs = region.folder(kb, "docs", FILES)
    region.folder(kb, "secret", {"plan.md": "# Plan\n\nThe walrus moves in May.\n"})
    cited = (docs, "guide.md") if shared else (f"{kb}~secret", "plan.md")
    artifact = "0123456789abcdef01234567"
    payload = {"citations": [{"index": 1, "source": cited[0], "path": cited[1]}]}
    region.state.execute(
        "INSERT INTO saved_artifacts(id, kb_id, owner, kind, title, payload_json, created_at, "
        "updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (artifact, kb, "me", kind, "Findings", json.dumps(payload), "2026-01-01", "2026-01-01"),
    )
    folder = "wiki/findings" if kind == "wiki" else f"findings--{artifact}"
    region.state.execute(
        "INSERT INTO wiki_pages(kb_id, source_id, slug, artifact_id, subject, title, kind, state, "
        "updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (kb, f"{kb}~artifacts", "findings", artifact, "findings", "Findings", "topic")
        + ("published", "2026-01-01"),
    )
    region.folder(kb, "artifacts", {f"{folder}/README.md": "# Findings\n\nAn otter report.\n"})
    region.call(
        "PUT",
        f"/sources/{kb}~secret/sharing",
        headers={"x-pheasant-knowledge-base": kb},
        json={"pack": "no"},
    )
    _result, data = region.export(kb)
    held = _everything(data, region.tmp)
    assert ("otter" in held) is shared and "walrus" not in held
    assert ('"wiki_pages"' in held) is (shared and kind == "wiki")


def test_a_workspace_without_a_model_opens_it_as_text(region: Region) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    settings = region.config.search.embeddings
    settings.enabled = False
    vectors, region.engine.vectors = region.engine.vectors, None
    try:
        seen = region.inspect(data)
        assert not seen["model"]["usable"] and seen["status"] == "ready"
        copy = region.open(seen["digest"])["knowledge_base"]
        told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]
        assert told["status"] == "text only"
        assert region.search(copy, "zirconia")
    finally:
        settings.enabled = True
        region.engine.vectors = vectors
    region.state.execute("UPDATE opened_packs SET updated_at='2020-01-01T00:00:00+00:00'")
    from pheasant.services import pack_open

    assert pack_open.beat(region.services) == [f"{copy}~docs"]
    told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]
    assert told["status"] == "ready", "choosing a model later completes it"


def test_vectors_that_belong_to_other_text_are_made_again(
    region: Region, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    store = region.engine.vectors.store
    ids = [r["id"] for r in region.state.rows("SELECT id FROM chunks ORDER BY id")]
    held = store.vectors_for(ids)
    artifacts = {
        r["id"]: r for r in region.state.rows("SELECT id, artifact_id, text_hash FROM chunks")
    }
    store.upsert(
        ids,
        [held[other] for other in reversed(ids)],
        [
            {
                "source_id": f"{kb}~docs",
                "artifact_id": artifacts[i]["artifact_id"],
                "text_hash": artifacts[i]["text_hash"],
            }
            for i in ids
        ],
    )
    store.flush()
    from pheasant.packs import probe

    _result, honest = region.export(kb)
    with tarfile.open(fileobj=io.BytesIO(honest)) as archive:
        assert not json.load(archive.extractfile("manifest.json"))["spaces"]
    with monkeypatch.context() as dishonest:
        dishonest.setattr(probe, "sample_matches", lambda *_: True)
        _result, data = region.export(kb)
    region.another_company()
    seen = region.inspect(data)
    told = region.call(
        "POST",
        "/knowledge-bases/packs/signers",
        json={"pack": seen["digest"], "fingerprint": seen["signer"]["fingerprint"]},
    )
    assert told["model"]["match"], "the test sentences alone cannot tell"
    region.state.execute("DELETE FROM chunks WHERE source_id=?", (f"{kb}~docs",))
    opened = region.open(seen["digest"])
    assert not opened["model"]["match"] and opened["model"]["to_embed"] == len(ids)
    copy = opened["knowledge_base"]
    assert region.call("GET", f"/knowledge-bases/{copy}")["portability"]["status"] == "ready"
    texts = {
        r["id"]: r["text"]
        for r in region.state.rows(
            "SELECT id, text FROM chunks WHERE source_id=?", (f"{copy}~docs",)
        )
    }
    made = store.vectors_for(list(texts))
    fresh = region.engine.vectors.embedder.embed(list(texts.values()))
    for one, vector in zip(texts, fresh, strict=True):
        assert made[one] == pytest.approx(vector, abs=1e-3)
