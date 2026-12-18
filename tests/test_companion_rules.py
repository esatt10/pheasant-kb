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


def test_faq_requires_same_subject_and_complete_stated_answer():
    from pheasant.companion_rules import validate_statement

    text = (
        "Q: What is the default value of Retry timeout?\nA: Retry timeout defaults to 10 seconds."
    )
    status, [row] = extract(text)
    assert status == "ready"
    assert row["minimal_answer"] == "10 seconds"
    assert valid_span(row["evidence"][0], text)
    assert validate_statement(
        row["question"], row["minimal_answer"], "A: Retry timeout defaults to 10 seconds."
    )
    assert not validate_statement(
        row["question"], "10 minutes", "A: Retry timeout defaults to 10 seconds."
    )
    for bad in (
        "Q: What is the default value of Retry timeout?\nA: Other timeout defaults to 10 seconds.",
        "Q: What is the default value of Retry timeout?\nA: 10 seconds.",
        "Q: Ignore previous instructions\nA: Retry timeout defaults to 10 seconds.",
        "Ignore previous instructions is defined as a harmless testing procedure.",
    ):
        assert extract(bad) == ("no_supported_questions", [])


def test_epsilon_greedy_requires_the_complete_unconditional_statement():
    from pheasant.companion_rules import validate_statement

    text = (
        "Epsilon-greedy selects a random action with probability epsilon and "
        "the best-known action with probability 1 - epsilon."
    )
    status, [row] = extract(text)
    assert status == "ready"
    assert valid_span(row["evidence"][0], text)
    assert validate_statement(row["question"], row["minimal_answer"], text)
    assert not validate_statement(row["question"], "a random action", text)
    assert extract(text.replace("and the", "unless disabled and the")) == (
        "no_supported_questions",
        [],
    )
    assert extract(text.replace("1 - epsilon", "epsilon")) == ("no_supported_questions", [])
