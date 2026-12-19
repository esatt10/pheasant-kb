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


def test_signature_is_syntax_only_and_never_runs_the_body():
    code = "# π\nasync def submit(value: int = 3) -> bool:\n    raise AssertionError\n"
    chunk = {"chunk_id": "c", "text": code, "start_line": 12}
    status, [row] = generate("doc", "rev", "src/example.py", [chunk])
    assert status == "ready"
    assert row["minimal_answer"] == "async def submit(value: int = 3) -> bool:"
    evidence = row["evidence"][0]
    assert valid_span(evidence, code)
    assert evidence["locator"]["start_line"] == 13
    assert generate("doc", "r", "vendor/example.py", [chunk]) == ("unsupported", [])
    chunk["text"] = "from lib import submit\n# def submit(value): ..."
    assert generate("doc", "r", "src/example.py", [chunk])[1] == []


def test_export_revalidates_rights_evidence_and_split_grants():
    import io
    import zipfile

    import pytest

    from pheasant.services.companion_exports import bundle, verify_okf

    text = "Queue timeout defaults to 20 minutes."
    _, [question] = extract(text)
    question["evidence"][0]["excerpt"] = text
    scope = dict(origin="kb", source="manuals", artifact_id="doc", source_digest="a" * 64)
    doc = {**scope, "questions": [question]}
    grant = dict(
        **scope,
        retain=True,
        redistribute=True,
        privacy_reviewed=True,
        license="CC0",
        family="manual",
        domain="ops",
        split_group="ops1",
        purpose="okf",
        approval_id="approval1",
    )
    config = {"grants": [grant]}
    data = bundle([doc], config, "okf")
    assert verify_okf(data, data) == data
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "index.md" in z.namelist()
        assert any(name.endswith(".questions.jsonl") for name in z.namelist())
    with pytest.raises(ValueError):
        verify_okf(data.replace(b"20 minutes", b"30 minutes"), data)
    for bad in (
        {"grants": []},
        {**config, "revoked": ["approval1"]},
        {"grants": [{**grant, "privacy_reviewed": False}]},
    ):
        with pytest.raises(ValueError):
            bundle([doc], bad, "okf")
    grant["purpose"] = "training"
    assert bundle([doc], config, "training")
    config["grants"].append({**grant, "purpose": "evaluation"})
    with pytest.raises(ValueError):
        bundle([doc], config, "training")
    config["grants"].pop()
    from pheasant.services.companion_exports import digest, encoded

    grant["purpose"] = "evaluation"
    grant["adjudicated_evidence"] = [question["evidence_revision"]]
    with pytest.raises(ValueError):
        bundle([doc], config, "evaluation")
    grant["adjudicated_pairs"] = [
        {
            **{
                k: question[k]
                for k in ("id", "label_revision", "answer_revision", "evidence_revision")
            },
            "pair_digest": digest(encoded([question["question"], question["minimal_answer"]])),
        }
    ]
    assert bundle([doc], config, "evaluation")
    question["label_revision"] += 1
    with pytest.raises(ValueError):
        bundle([doc], config, "evaluation")
    grant["purpose"] = "training"
    question["question"] = "Can I contact someone@example.org?"
    with pytest.raises(ValueError):
        bundle([doc], config, "training")


def test_package_discovery_protects_baseline_and_checks_original_query(monkeypatch):
    from pheasant.services import companion_packages as service

    text = "Queue timeout defaults to 20 minutes."
    assert service.relevance("What is the default value of queue timeout?", text)
    for prompt in (
        "queue timeout 10 minutes",
        "queue timeout seconds",
        "queue timeout not enabled",
        "queue timeout staging",
    ):
        assert not service.relevance(prompt, text)
    row = dict(
        origin="demo",
        source_id="s",
        artifact_id="d",
        sha256="a",
        path="manual",
        text=text,
        chunk_id="c",
    )
    baseline = {"results": [row, row]}
    monkeypatch.setattr(service.fluid_search, "search", lambda *a, **kw: baseline)
    monkeypatch.setenv("PHEASANT_QUESTION_SEARCH_KBS", "demo")

    def failed(*args):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(service, "_routes", failed)
    result = service.search(None, "actor", "id", "queue timeout", 5)
    assert result["results"] is baseline["results"]
    assert len(result["packages"][0]["passages"]) == 1
    assert result["also_found_via_questions"] == []


def test_companion_content_policy_is_scoped_and_fails_closed(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    import pytest

    from pheasant.services import companion_enrichment, companion_worker

    class State:
        def __init__(self):
            self.values = {
                "root": {"custom_patterns": ["workspace-marker"]},
                "kb": {"custom_patterns": ["restricted-marker"]},
            }

        def rows(self, sql, params):
            row = self.values.get(params[0])
            return [{"data_json": json.dumps(row)}] if row else []

    state = State()
    config = SimpleNamespace(knowledge_base_id="root")
    policy = companion_worker.content_policy(state, config, "kb")
    assert policy.custom_patterns == ("restricted-marker",)
    state.values["kb"] = {"custom_patterns": ["("]}
    with pytest.raises(ValueError):
        companion_worker.content_policy(state, config, "kb")
    with pytest.raises(ValueError):
        companion_worker.content_policy(state, None, "kb")
    operator = tmp_path / "policy.json"
    operator.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PHEASANT_QUESTION_COMPANION_POLICY", str(operator))
    units = [{"chunk_id": str(i), "text": "restricted-marker"} for i in range(8)]
    assert (
        companion_enrichment.configured_enrich(
            state, "kb", "s", units, "lineage", "rev", path="doc.md", guard_policy=policy
        )["status"]
        == "sensitive"
    )
    assert (
        companion_enrichment.configured_enrich(
            state, "kb", "s", units, "lineage", "rev", path="doc.md"
        )["status"]
        == "not_approved"
    )


def test_export_applies_each_origin_custom_policy():
    import pytest

    from pheasant.security.content_guard import Policy
    from pheasant.services.companion_exports import bundle

    text = "Queue timeout defaults to 20 minutes."
    _, [question] = extract(text)
    question["evidence"][0]["excerpt"] = text
    scope = dict(origin="kb", source="manuals", artifact_id="doc", source_digest="a" * 64)
    grant = dict(
        **scope,
        retain=True,
        redistribute=True,
        privacy_reviewed=True,
        license="CC0",
        family="manual",
        domain="ops",
        split_group="ops1",
        purpose="training",
        approval_id="approval1",
    )
    doc = {**scope, "questions": [question]}
    assert bundle([doc], {"grants": [grant]}, "training", {"kb": Policy()})
    with pytest.raises(ValueError, match="no eligible"):
        bundle(
            [doc],
            {"grants": [grant]},
            "training",
            {"kb": Policy(custom_patterns=("Queue timeout",))},
        )
    with pytest.raises(ValueError, match="content policy unavailable"):
        bundle([doc], {"grants": [grant]}, "training", {})


def test_export_fails_closed_when_content_policy_changes(monkeypatch):
    from types import SimpleNamespace

    import pytest

    from pheasant.security.content_guard import Policy
    from pheasant.services import companion_exports

    text = "Queue timeout defaults to 20 minutes."
    _, [question] = extract(text)
    question["evidence"][0]["excerpt"] = text
    scope = dict(origin="kb", source="manuals", artifact_id="doc", source_digest="a" * 64)
    doc = {**scope, "questions": [question]}
    grant = dict(
        **scope,
        retain=True,
        redistribute=True,
        privacy_reviewed=True,
        license="CC0",
        family="manual",
        domain="ops",
        split_group="ops1",
        purpose="training",
        approval_id="approval1",
    )
    monkeypatch.setattr(companion_exports, "policy", lambda: {"grants": [grant]})
    monkeypatch.setattr(
        companion_exports.builder_questions, "_snapshot", lambda *args: ([doc], {"revision": 1})
    )
    states = iter([Policy(), Policy(custom_patterns=("Queue timeout",))])
    monkeypatch.setattr(
        companion_exports.companion_worker, "content_policy", lambda *args: next(states)
    )
    fluid = SimpleNamespace(state=object(), context=SimpleNamespace(config=object()))
    with pytest.raises(ValueError, match="authorization changed"):
        companion_exports.export(fluid, "actor", "scope", "training", {"kb"})
    fluid.context = None
    with pytest.raises(ValueError, match="content policy unavailable"):
        companion_exports.export(fluid, "actor", "scope", "training", {"kb"})


def test_okf_roundtrip_preserves_safe_extra_metadata_but_rejects_evidence_changes():
    import io
    import json
    import zipfile

    import pytest

    from pheasant.services.companion_exports import bundle, digest, encoded, verify_okf

    text = "Queue timeout defaults to 20 minutes."
    _, [question] = extract(text)
    question["evidence"][0]["excerpt"] = text
    scope = dict(origin="kb", source="manuals", artifact_id="doc", source_digest="a" * 64)
    grant = dict(
        **scope,
        retain=True,
        redistribute=True,
        privacy_reviewed=True,
        license="CC0",
        family="manual",
        domain="ops",
        split_group="ops1",
        purpose="okf",
        approval_id="approval1",
    )
    authorized = bundle([{**scope, "questions": [question]}], {"grants": [grant]}, "okf")
    with zipfile.ZipFile(io.BytesIO(authorized)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    concept = next(name for name in files if name.endswith(".md") and name != "index.md")

    def changed(content, update_hash=True):
        modified = dict(files)
        modified[concept] = content
        manifest = json.loads(modified["manifest.json"])
        if update_hash:
            manifest["files"][concept] = digest(content)
        modified["manifest.json"] = encoded(manifest)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            for name, raw in modified.items():
                archive.writestr(name, raw)
        return out.getvalue()

    original = files[concept]
    safe = changed(original.replace(b"---\n", b"---\nx-owner-note: reviewed\n", 1))
    assert verify_okf(safe, authorized) == safe
    with pytest.raises(ValueError):
        verify_okf(changed(original.replace(b"20 minutes", b"30 minutes")), authorized)
    with pytest.raises(ValueError):
        verify_okf(
            changed(original.replace(b"---\n", b"---\nx-note: https://example.com\n", 1)),
            authorized,
        )
    with pytest.raises(ValueError):
        verify_okf(
            changed(original.replace(b"---\n", b"---\nx-note: reviewed\n", 1), False), authorized
        )
