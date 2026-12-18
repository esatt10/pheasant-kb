from pheasant.companion_rules import generate, valid_span


def extract(text, revision="a", path="manual.md"):
    return generate("doc", revision, path, [{"chunk_id": "c", "text": text}])


def test_exact_multibyte_span_and_revision_bound_identity():
    line = "Queue timeout defaults to 10 minutes."
    text = "ε-greedy\r\n" + line + "\n"
    state, [row] = extract(text)
    assert state == "ready"
    assert row["minimal_answer"] == "10 minutes"
    [span] = row["evidence"]
    assert valid_span(span, text)
    assert not valid_span(span, text.replace("10", "20"))
    assert not valid_span({**span, "locator": {**span["locator"], "end": 999}}, text)
    assert not valid_span({**span, "locator": {**span["locator"], "start": 1}}, text)
    _, [moved] = extract(line, "b")
    _, [changed] = extract(line.replace("10", "20"), "c")
    assert moved["id"] == changed["id"] == row["id"]
    assert moved["answer_revision"] == row["answer_revision"] != changed["answer_revision"]
    assert moved["evidence_revision"] != row["evidence_revision"]


def test_abstain_without_a_complete_unambiguous_rule():
    for text in (
        "See policy evaluation.",
        "Which ε converges fastest?",
        "It defaults to 4.",
        "Timeout defaults to 4. Unless overridden.",
        "Password defaults to 123.",
        "Timeout defaults to 10.\nTimeout defaults to 20.",
        "Timeout usually defaults to 10.",
    ):
        assert extract(text) == ("no_supported_questions", [])
    for path in ("vendor/docs.md", "config.lock", "module.py", "cover.jpg"):
        assert extract("Timeout defaults to 10.", path=path) == ("unsupported", [])
    assert extract("") == ("unsupported", [])


def test_diversity_and_partial_coverage():
    definition = "Return is defined as the sum of discounted rewards."
    chunks = [
        {
            "chunk_id": "a",
            "section": "A",
            "text": "\n".join(f"Parameter {i} defaults to 3." for i in range(40)),
        },
        {"chunk_id": "b", "section": "B", "text": definition + "\n" + definition},
    ]
    state, rows = generate("doc", "r", "guide.pdf", chunks)
    assert state == "budget_deferred"
    assert len(rows) == 32
    assert rows[1]["minimal_answer"] == "the sum of discounted rewards"
    assert len({row["id"] for row in rows}) == len(rows)
