from __future__ import annotations

from pathlib import Path

import pytest

from pheasant.evaluation.public import places


def hit(path, **place):
    return {"relative_path": path, "place": place}


def test_the_right_file_at_the_wrong_minute_is_not_the_right_place():
    questions = [
        {"ability": "said", "question": "a", "document": "talk.mp4", "at_seconds": 70},
        {"ability": "said", "question": "b", "document": "talk.mp4", "at_seconds": 10},
        {"ability": "page", "question": "c", "document": "log.pdf", "page": 2},
    ]
    found = {
        "a": [
            hit("x/talk.mp4", start_ms=0, end_ms=60_000),
            hit("x/talk.mp4", start_ms=60_000, end_ms=90_000),
        ],
        "b": [hit("x/talk.mp4", start_ms=0, end_ms=60_000)],
        "c": [hit("log.pdf", page=1), hit("catalog.pdf", page=2)],
    }
    result = places.score(questions, found.__getitem__)
    said = result["abilities"]["said"]
    assert said == {"questions": 2, "document_first": 2, "place_first": 1, "place_top": 2}
    assert result["abilities"]["page"]["place_top"] == 0
    assert [row["question"] for row in result["missed"]] == ["c"]
    assert "| said | 2 | 100% | 50% | 100% |" in places.markdown(result)


def test_the_shipped_questions_load():
    rows = places.load(Path("benchmarks/places/juniper-harbor.json"))
    assert {row["ability"] for row in rows} == set(places.ABILITIES)


def test_a_question_without_a_document_is_refused(tmp_path):
    path = tmp_path / "q.json"
    path.write_text('[{"question": "x", "ability": "said"}]')
    with pytest.raises(ValueError, match="needs a question and a document"):
        places.load(path)
