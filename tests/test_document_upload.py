from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.api.uploads import safe_filename, store_upload, unique_path, upload_root


def _file(name: str, body: bytes = b"# Title\n\nSome indexable prose.\n"):
    return ("files", (name, io.BytesIO(body), "text/markdown"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("notes.md", "notes.md"),
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\system32\\evil.dll", "evil.dll"),
        ("/absolute/path/report.pdf", "report.pdf"),
        (".env", "env"),
        ("  spaced  .md", "spaced  .md"),
        ("re<port>:v2?.md", "re_port_v2_.md"),
        ("tab\tseparated.md", "tab_separated.md"),
        ("", "upload"),
        ("///", "upload"),
    ],
)
def test_filenames_are_reduced_to_one_safe_component(raw: str, expected: str) -> None:
    assert safe_filename(raw) == expected


@pytest.mark.parametrize(
    "name",
    [
        "\u00dcbersicht.pdf",
        "\u4f1a\u8b70\u30e1\u30e2.md",
        "notes-caf\u00e9.md",
        "\u03a9-report.txt",
    ],
)
def test_non_ascii_filenames_are_kept(name: str) -> None:
    import unicodedata

    assert safe_filename(name) == unicodedata.normalize("NFC", name)


def test_visually_identical_names_normalise_to_one_file() -> None:
    nfd = "cafe\u0301.md"
    nfc = "caf\u00e9.md"
    assert nfd != nfc
    assert safe_filename(nfd) == safe_filename(nfc)


def test_the_length_cap_counts_bytes_not_characters() -> None:
    name = safe_filename("\U0001f986" * 200 + ".md")
    assert len(name.encode("utf-8")) <= 180
    assert name.endswith(".md")


def test_windows_reserved_device_names_are_renamed() -> None:
    assert safe_filename("con.txt") == "con_file.txt"
    assert safe_filename("LPT1") == "LPT1_file"


def test_a_very_long_name_is_truncated_but_keeps_its_extension() -> None:
    name = safe_filename("x" * 400 + ".md")
    assert len(name) <= 180
    assert name.endswith(".md")


def test_uploading_the_same_name_twice_does_not_overwrite(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("first", encoding="utf-8")
    assert unique_path(tmp_path, "notes.md").name == "notes-2.md"


def test_a_file_over_the_limit_is_refused_before_it_is_written(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="over the"):
        store_upload(tmp_path, "big.md", b"x" * 2048, max_bytes=1024)
    assert list(tmp_path.iterdir()) == []


def test_an_empty_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        store_upload(tmp_path, "nothing.md", b"")


def test_upload_root_is_created_under_state(tmp_path: Path) -> None:
    root = upload_root(tmp_path, "my uploads")
    assert root.is_dir()
    assert root.parent.name == "uploads"
    assert root.parent.parent == tmp_path


def test_uploaded_documents_become_a_searchable_source(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))

    response = client.post(
        "/sources/upload",
        files=[_file("quarterly.md", b"# Quarterly\n\nThe kestrel migration finished.\n")],
        data={"source_name": "uploads", "sync_now": "true", "wait": "true"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stored"][0]["filename"] == "quarterly.md"
    assert body["source_name"] == "uploads"

    names = {source["name"] for source in client.get("/sources").json()}
    assert "uploads" in names

    hits = client.post("/search", json={"query": "kestrel migration", "mode": "text"}).json()
    assert "kestrel" in str(hits).lower()


def test_uploaded_zip_indexes_nested_supported_files(loaded_config, config_path: Path) -> None:
    archive_data = io.BytesIO()
    with zipfile.ZipFile(archive_data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("handbook/guides/overview.md", "# Overview\n\nThe cedar relay is ready.\n")
        archive.writestr("handbook/unsupported.bin", b"ignored")

    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    response = client.post(
        "/sources/upload",
        files=[("files", ("handbook.zip", io.BytesIO(archive_data.getvalue()), "application/zip"))],
        data={"source_name": "zip-uploads", "sync_now": "true", "wait": "true"},
    )

    assert response.status_code == 200, response.text
    uploaded = next(
        source for source in client.get("/sources").json() if source["name"] == "zip-uploads"
    )
    assert uploaded["uploaded_archives"] == ["handbook.zip"]
    assert next(
        source
        for source in client.get("/overview").json()["sources"]
        if source["name"] == "zip-uploads"
    )["uploaded_archives"] == ["handbook.zip"]
    hits = client.post("/search", json={"query": "cedar relay", "mode": "text"}).json()
    assert "handbook.zip/handbook/guides/overview.md" in str(hits)


def test_a_second_upload_adds_to_the_same_source(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    data = {"source_name": "uploads", "sync_now": "false", "wait": "true"}

    client.post("/sources/upload", files=[_file("one.md")], data=data)
    second = client.post("/sources/upload", files=[_file("two.md")], data=data)

    directory = Path(second.json()["path"])
    assert {p.name for p in directory.iterdir()} == {"one.md", "two.md"}
    assert sum(1 for s in client.get("/sources").json() if s["name"] == "uploads") == 1


def test_twenty_pdfs_in_one_request_can_exceed_four_mib(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    pdf = b"%PDF-1.7\n" + b"x" * (256 * 1024)
    files = [
        ("files", (f"part-{index:02d}.pdf", io.BytesIO(pdf), "application/pdf"))
        for index in range(20)
    ]

    response = client.post(
        "/sources/upload",
        files=files,
        data={"source_name": "large-batch", "sync_now": "false"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["stored"]) == 20
    assert body["rejected"] == []
    assert sum(item["size_bytes"] for item in body["stored"]) > 4 * 1024 * 1024


def test_receipted_pdf_batch_can_exceed_four_mib(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    encoded = base64.b64encode(b"%PDF-1.7\n" + b"x" * (256 * 1024)).decode("ascii")
    documents = [{"relative_path": f"part-{index:02d}.pdf", "text": encoded} for index in range(20)]

    response = client.post(
        "/ingest/submit",
        json={
            "source_name": "receipted-batch",
            "content_encoding": "base64",
            "documents": documents,
        },
    )

    assert response.status_code == 200, response.text
    assert len(response.request.content) > 4 * 1024 * 1024
    body = response.json()
    assert len(body["accepted"]) == 20
    assert body["rejected"] == []


def test_one_rejected_file_does_not_lose_the_rest(loaded_config, config_path: Path) -> None:
    loaded_config.sync.limits.max_file_size_mb = 1
    client = TestClient(create_app(config=loaded_config, config_path=config_path))

    response = client.post(
        "/sources/upload",
        files=[
            _file("good.md", b"# Good\n\nReadable prose.\n"),
            _file("huge.md", b"x" * (2 * 1024 * 1024)),
        ],
        data={"source_name": "uploads", "sync_now": "false", "wait": "true"},
    )

    body = response.json()
    assert [item["filename"] for item in body["stored"]] == ["good.md"]
    assert body["rejected"][0]["filename"] == "huge.md"


def test_an_upload_with_no_usable_files_is_a_400(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    response = client.post(
        "/sources/upload",
        files=[_file("empty.md", b"")],
        data={"source_name": "uploads", "sync_now": "false", "wait": "true"},
    )
    assert response.status_code == 400


def test_a_read_only_landing_zone_refuses_legibly_rather_than_crashing(
    loaded_config, config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))

    def _read_only(*_args, **_kwargs):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(Path, "mkdir", _read_only)

    response = client.post(
        "/sources/upload",
        files=[_file("blocked.md")],
        data={"source_name": "uploads", "sync_now": "false", "wait": "true"},
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "Read-only file system" in detail
    assert "/state/uploads" in detail


def test_the_unwritable_landing_zone_refusal_is_in_the_public_code_table() -> None:
    from pheasant.services.errors import LandingZoneUnwritable

    refusal = LandingZoneUnwritable("/state/uploads/x", OSError(30, "Read-only file system"))
    assert refusal.code == "LANDING_ZONE_UNWRITABLE"
    assert refusal.status == 503
    assert refusal.retryable is False


def test_upload_with_wait_false_returns_a_job_to_follow(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    response = client.post(
        "/sources/upload",
        files=[_file("async.md")],
        data={"source_name": "uploads", "sync_now": "true", "wait": "false"},
    )
    body = response.json()
    assert body["syncing"] is True
    assert body["job_id"]
    assert client.get(f"/jobs/{body['job_id']}").status_code == 200


@pytest.mark.asyncio
async def test_a_wait_true_upload_offloads_its_blocking_work(
    loaded_config, config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import types

    from pheasant.sync.worker import WorkerBackedEngine

    app = create_app(config=loaded_config, config_path=config_path)

    calling_thread: list[int] = []

    def _recording_sync_source(*args, **kwargs):
        calling_thread.append(threading.get_ident())
        return types.SimpleNamespace(status="succeeded", indexed_artifacts=0, skipped_artifacts=0)

    monkeypatch.setattr(WorkerBackedEngine, "sync_source", _recording_sync_source)

    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/sources/upload",
            files=[_file("slow.md")],
            data={"source_name": "uploads", "sync_now": "true", "wait": "true"},
        )

    assert response.status_code == 200
    assert calling_thread, "WorkerBackedEngine.sync_source was never called"
    assert calling_thread[0] != threading.get_ident(), (
        "WorkerBackedEngine.sync_source ran on the event loop's own thread, not a worker "
        "thread — a slow sync_source call here would block every other "
        "request in the process"
    )


def test_a_traversing_filename_lands_inside_the_upload_directory(
    loaded_config, config_path: Path
) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    response = client.post(
        "/sources/upload",
        files=[_file("../../escaped.md")],
        data={"source_name": "uploads", "sync_now": "false", "wait": "true"},
    )
    body = response.json()
    stored = Path(body["stored"][0]["path"]).resolve()
    assert stored.parent == Path(body["path"]).resolve()
    assert stored.name == "escaped.md"
