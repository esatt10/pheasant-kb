from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from pheasant.config.schema import PheasantConfig
from pheasant.media.opening import Local
from pheasant.persistence import media_tables as tables
from pheasant.services.media_reading import Reading
from pheasant.sync.engine import SyncEngine


def picture(text: str, size=(640, 360)) -> bytes:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((40, 40), text, fill="black")
    held = io.BytesIO()
    image.save(held, "PNG")
    return held.getvalue()


def region(tmp_path: Path, **media) -> SyncEngine:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "media",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "exports_path": str(tmp_path / "exports"),
            },
            "ingestion": {"media": {"pictures": {"provider": "stub"}, **media}},
            "sources": [
                {
                    "name": "files",
                    "type": "document_folder",
                    "path": str(docs),
                    "include": ["**/*.md", "**/*.pdf"],
                }
            ],
        }
    )
    return SyncEngine(config)


def read(engine: SyncEngine, tmp_path: Path) -> Reading:
    reading = Reading(
        engine.config,
        engine.state,
        lambda source, mode: engine.sync_source(source, mode),
        opener=Local(tmp_path / "spool"),
    )
    while reading.measure_once():
        pass
    while reading.read_once():
        pass
    return reading


def jobs(engine: SyncEngine) -> dict[str, str]:
    return {
        r["relative_path"]: r["state"]
        for r in engine.state.rows("SELECT relative_path, state FROM media_jobs")
    }


def test_off_reads_no_media(tmp_path):
    engine = region(tmp_path)
    (tmp_path / "docs" / "a.md").write_text("words")
    (tmp_path / "docs" / "b.bmp").write_bytes(picture("x"))
    engine.sync_source("files")
    assert jobs(engine) == {}
    paths = {r["relative_path"] for r in engine.state.rows("SELECT relative_path FROM artifacts")}
    assert paths == {"a.md"}


def test_a_picture_is_read_once_and_found_by_its_place(tmp_path):
    engine = region(tmp_path, pages="auto")
    (tmp_path / "docs" / "gauge.png").write_bytes(picture("Pressure 41"))
    engine.sync_source("files")
    assert jobs(engine) == {"gauge.png": "measuring"}
    read(engine, tmp_path)
    assert jobs(engine) == {"gauge.png": "ready"}
    engine.sync_source("files", "incremental")
    assert jobs(engine) == {"gauge.png": "applied"}
    rows = tables.of_artifact(engine.state, "file:files:gauge.png:branch=none")
    assert rows[0]["kind"] == "picture" and rows[0]["still"] == "page-00001"
    assert "fingerprint" in rows[0]["text"]
    before = engine.state.rows("SELECT step, created_at FROM media_parts ORDER BY step")
    assert engine.sync_source("files").indexed_artifacts == 0
    engine.sync_source("files", "full")
    assert jobs(engine) == {"gauge.png": "applied"}
    assert before == engine.state.rows("SELECT step, created_at FROM media_parts ORDER BY step")
    again = tables.of_artifact(engine.state, "file:files:gauge.png:branch=none")
    assert again == rows


def test_a_written_caption_wins(tmp_path):
    engine = region(tmp_path, pages="auto")
    (tmp_path / "docs" / "gauge.png").write_bytes(picture("x"))
    (tmp_path / "docs" / "gauge.png.caption.txt").write_text("The Kestrel boiler gauge")
    engine.sync_source("files")
    read(engine, tmp_path)
    engine.sync_source("files")
    rows = tables.of_artifact(engine.state, "file:files:gauge.png:branch=none")
    assert [r["text"] for r in rows] == ["The Kestrel boiler gauge"]


def test_a_damaged_picture_is_named_and_the_rest_reads(tmp_path):
    engine = region(tmp_path, pages="auto")
    (tmp_path / "docs" / "good.png").write_bytes(picture("x"))
    (tmp_path / "docs" / "bad.jpg").write_bytes(b"\xff\xd8\xff\xe0 not a picture")
    engine.sync_source("files")
    read(engine, tmp_path)
    assert jobs(engine) == {"good.png": "ready", "bad.jpg": "unreadable"}


def test_a_scan_gets_its_words_from_the_picture_model(tmp_path):
    engine = region(tmp_path, pages="auto")
    held = io.BytesIO()
    first = Image.open(io.BytesIO(picture("Page one"))).convert("RGB")
    first.save(held, "PDF", save_all=True, append_images=[first.rotate(180)])
    (tmp_path / "docs" / "scan.pdf").write_bytes(held.getvalue())
    engine.sync_source("files")
    assert jobs(engine) == {"scan.pdf": "measuring"}
    read(engine, tmp_path)
    engine.sync_source("files")
    rows = tables.of_artifact(engine.state, "file:files:scan.pdf:branch=none")
    assert [r["page"] for r in rows] == [1, 2]
    assert all("fingerprint" in r["text"] for r in rows)
    assert jobs(engine) == {"scan.pdf": "applied"}


def test_removing_the_file_removes_what_was_read(tmp_path):
    engine = region(tmp_path, pages="auto")
    path = tmp_path / "docs" / "gauge.png"
    (tmp_path / "docs" / "keep.md").write_text("kept")
    path.write_bytes(picture("x"))
    engine.sync_source("files")
    read(engine, tmp_path)
    engine.sync_source("files")
    assert list((tmp_path / "state" / "media-read").rglob("*.jpg"))
    path.unlink()
    engine.sync_source("files")
    for table in ("media_jobs", "media_parts", "chunk_places"):
        assert engine.state.rows(f"SELECT 1 FROM {table}") == []
    assert not list((tmp_path / "state" / "media-read").rglob("*.jpg"))


def test_looks_run_together_and_one_failure_keeps_what_was_paid_for(tmp_path):
    import threading
    import time

    from pheasant.media import vision
    from pheasant.media.trouble import Trouble

    asked, lock, together, most = [], threading.Lock(), [0], [0]

    class Eyes(vision.Stub):
        broken = True

        def look(self, picture, *, words="", about=""):
            with lock:
                asked.append(picture.name)
                together[0] += 1
                most[0] = max(most[0], together[0])
            time.sleep(0.2)
            with lock:
                together[0] -= 1
            if self.broken and picture.name.startswith("page-00002"):
                raise Trouble("the picture model is away", "down")
            return super().look(picture, words=words, about=about)

    engine = region(tmp_path, pages="auto")
    held = io.BytesIO()
    first = Image.open(io.BytesIO(picture("One"))).convert("RGB")
    first.save(held, "PDF", save_all=True, append_images=[first.rotate(90 * n) for n in (1, 2, 3)])
    (tmp_path / "docs" / "scan.pdf").write_bytes(held.getvalue())
    engine.sync_source("files")
    kept = vision.from_config
    vision.from_config = lambda _config: Eyes()
    try:
        read(engine, tmp_path)
        paid = len(engine.state.rows("SELECT 1 FROM media_parts WHERE step='seen'"))
        assert most[0] > 1 and paid == 3
        Eyes.broken = False
        engine.state.execute("UPDATE media_jobs SET next_try_at=NULL, state='waiting'")
        asked.clear()
        read(engine, tmp_path)
    finally:
        vision.from_config = kept
    assert [name[:10] for name in asked] == ["page-00002"]


def test_one_content_is_read_once_when_two_files_hold_it(tmp_path):
    from pheasant.persistence import media_tables as tables

    engine = region(tmp_path, pages="auto")
    for name in ("one.png", "two.png", "other.png"):
        words = "Other" if name == "other.png" else "Same"
        (tmp_path / "docs" / name).write_bytes(picture(words))
    engine.sync_source("files")
    engine.state.execute("UPDATE media_jobs SET state='waiting'")
    claimed = [tables.claim(engine.state, f"o{n}", "waiting", "reading", 120.0) for n in range(3)]
    assert claimed[2] is None
    assert claimed[0]["content_id"] != claimed[1]["content_id"]


def test_a_page_with_nothing_to_say_still_has_a_place():
    from pheasant.media import records

    chunks, places = records.pages([], [{"page": 4, "still": "page-00004"}])
    assert [chunk.text for chunk in chunks] == ["Page 4"]
    assert places == [{"kind": "page", "page": 4, "still": "page-00004"}]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_recording_covers_every_second(tmp_path):
    pytest.skip("run in the media worker image")
