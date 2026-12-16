"""Ask as you add: a file added with a question is read before it is indexed.

The operation is `services.attachments`, over `services.ingestion.submit` (the
one ingestion path) and the parser the indexer runs. These tests drive it
through both surfaces and hold the promises the design makes:

- a question names attachments by receipt id, and only the principal that
  added them may (`UNKNOWN_ATTACHMENT`, same text on both surfaces);
- before indexing, the attachment's passages are cited with
  ``origin: "attachment"`` and the label the prompt carries;
- once indexed, confirming costs no model call when the index finds what the
  answer cited, and re-asks once when it does not;
- the denylist and the size limit refuse before anything is read;
- no model is needed: the standalone table answers.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import attachments

ZEBRA = (
    "# Zebra rollout\n\n"
    "The zebra rollout freezes deploys on Fridays after 3pm.\n\n"
    "## Owners\n\nThe platform team owns the zebra rollout calendar.\n"
)
QUESTION = "When does the zebra rollout freeze deploys?"


def _region(root: Path, **extra: Any) -> dict[str, Any]:
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "alpha.md").write_text(
        "# Alpha\n\nThe alpha service routes requests to workers.\n", encoding="utf-8"
    )
    data: dict[str, Any] = {
        "pheasant": {
            "defaults": "standalone",
            "name": "ask-as-you-add",
            "state_path": str(root / "state"),
            "workspace_root": str(workspace),
            "exports_path": str(root / "exports"),
        },
        "server": {"host": "127.0.0.1"},
        "storage": {"graph_snapshots": False},
        "sources": [
            {
                "name": "docs",
                "type": "markdown_folder",
                "path": str(workspace),
                "include": ["**/*.md"],
            }
        ],
    }
    for key, value in extra.items():
        data.setdefault(key, {}).update(value)
    config = PheasantConfig.model_validate(data)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))
    return {"config": config, "tools": tools, "client": client}


@pytest.fixture()
def held(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hold indexing back, so the attachment is read before it is indexed."""

    started: list[str] = []

    def hold(context: Any, source: str) -> dict[str, Any]:
        started.append(source)
        return {}

    monkeypatch.setattr(attachments, "archive_start", hold)
    return started


def _attach(region: dict[str, Any], text: str = ZEBRA, name: str = "notes/zebra.md") -> dict:
    response = region["client"].post(
        "/assistant/attachments",
        json={
            "documents": [{"relative_path": name, "text": base64.b64encode(text.encode()).decode()}]
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _ask(region: dict[str, Any], receipts: list[str], question: str = QUESTION) -> dict:
    response = region["client"].post(
        "/assistant/chat", json={"question": question, "attachments": receipts}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_an_attachment_is_cited_before_it_is_indexed(tmp_path: Path, held: list[str]) -> None:
    region = _region(tmp_path)
    added = _attach(region)
    assert added["attachments"] and added["accepted"]
    assert added["source_name"] == attachments.SOURCE
    assert held == [attachments.SOURCE]

    answer = _ask(region, added["attachments"])

    cited = [c for c in answer["citations"] if c.get("origin") == "attachment"]
    assert cited, answer["citations"]
    assert cited[0]["receipt_id"] == added["attachments"][0]
    assert cited[0]["relative_path"] == "notes/zebra.md"
    assert "Fridays" in answer["answer"]
    (state,) = answer["attachments"]
    assert state["state"] == "reading" and state["read"] is True
    assert answer["confirmation"]["status"] == attachments.PENDING
    assert answer["confirmation"]["cited"] == added["attachments"]


def test_the_prompt_labels_an_attachment_passage() -> None:
    from pheasant.assistant.chat import ATTACHMENT_LABEL, build_prompt

    passage = {
        "index": 1,
        "node_id": "attachment:r1",
        "title": "zebra.md",
        "relative_path": "notes/zebra.md",
        "origin": "attachment",
        "receipt_id": "r1",
        "snippet": "The zebra rollout freezes deploys on Fridays.",
        "chunks": [{"text_preview": "The zebra rollout freezes deploys on Fridays."}],
    }
    prompt = build_prompt(QUESTION, [passage], [])
    assert ATTACHMENT_LABEL in prompt


def test_confirmation_is_pending_then_confirmed_without_a_model_call(
    tmp_path: Path, held: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    region = _region(tmp_path)
    added = _attach(region)
    receipt = added["attachments"][0]
    body = {"question": QUESTION, "attachments": [receipt], "cited": [receipt]}

    pending = region["client"].post("/assistant/attachments/confirm", json=body).json()
    assert pending["status"] == attachments.PENDING

    region["tools"].engine.sync_source(attachments.SOURCE, "incremental")
    asked: list[Any] = []
    from pheasant.services import assistant

    real = assistant.answer
    monkeypatch.setattr(assistant, "answer", lambda *a, **k: asked.append(a) or real(*a, **k))
    confirmed = region["client"].post("/assistant/attachments/confirm", json=body).json()
    assert confirmed["status"] == attachments.CONFIRMED, confirmed
    assert confirmed["attachments"][0]["state"] == "indexed"
    assert asked == []

    # Indexed now: the same question reads it from the index, not the file.
    again = _ask(region, [receipt])
    assert again["confirmation"]["status"] == attachments.CONFIRMED
    assert again["attachments"][0]["state"] == "indexed"
    assert not [c for c in again["citations"] if c.get("origin") == "attachment"]


def test_an_answer_the_index_does_not_support_is_asked_again(
    tmp_path: Path, held: list[str]
) -> None:
    region = _region(tmp_path)
    added = _attach(region)
    receipt = added["attachments"][0]
    region["tools"].engine.sync_source(attachments.SOURCE, "incremental")

    body = {
        "question": "Which service routes requests to workers?",
        "attachments": [receipt],
        "cited": [receipt],
    }
    updated = region["client"].post("/assistant/attachments/confirm", json=body).json()
    assert updated["status"] == attachments.UPDATED, updated
    assert updated["missing"] == [receipt]
    assert updated["answer"]["answer"]


def test_only_the_principal_that_added_a_file_may_ask_with_it(
    tmp_path: Path, held: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    region = _region(tmp_path)
    added = _attach(region)
    receipt = added["attachments"][0]

    response = region["client"].post(
        "/assistant/chat", json={"question": QUESTION, "attachments": ["no-such-receipt"]}
    )
    assert response.status_code == 404
    assert "Unknown attachment: no-such-receipt" in response.text

    from pheasant.security import identity

    class Other:
        tenant_id = "other-tenant"
        principal = "someone-else"
        groups: list[str] = []

    monkeypatch.setattr(identity, "current_identity", lambda: Other())
    refused = region["client"].post(
        "/assistant/chat", json={"question": QUESTION, "attachments": [receipt]}
    )
    assert refused.status_code == 404
    assert f"Unknown attachment: {receipt}" in refused.text


def test_mcp_and_http_agree(tmp_path: Path, held: list[str]) -> None:
    region = _region(tmp_path)
    added = _attach(region)
    receipt = added["attachments"][0]
    kb = region["config"].knowledge_base_id

    over_mcp = region["tools"].ask_knowledge_base(kb, QUESTION, attachments=[receipt])
    over_http = _ask(region, [receipt])
    for payload in (over_mcp, over_http):
        assert payload["confirmation"]["status"] == attachments.PENDING
        assert [c["receipt_id"] for c in payload["citations"] if c.get("origin")] == [receipt]
        assert payload["attachments"][0]["receipt_id"] == receipt

    refusals = []
    try:
        region["tools"].ask_knowledge_base(kb, QUESTION, attachments=["missing"])
    except Exception as error:  # noqa: BLE001 - the text is what is compared
        refusals.append(str(error))
    response = region["client"].post(
        "/assistant/chat", json={"question": QUESTION, "attachments": ["missing"]}
    )
    refusals.append(response.json()["detail"] if isinstance(response.json(), dict) else "")
    assert all("Unknown attachment: missing" in str(text) for text in refusals), refusals

    # No new MCP tool: an agent adds the file with submit_documents and asks.
    submitted = region["tools"].submit_documents(
        kb, [{"relative_path": "notes/kiwi.md", "text": "# Kiwi\n\nKiwi ships on Mondays.\n"}]
    )
    kiwi = submitted["accepted"][0]["receipt_id"]
    answer = region["tools"].ask_knowledge_base(kb, "When does kiwi ship?", attachments=[kiwi])
    assert held[-1] == "submissions"
    assert [c["receipt_id"] for c in answer["citations"] if c.get("origin")] == [kiwi]


def test_the_denylist_refuses_an_attachment_before_it_is_read(
    tmp_path: Path, held: list[str]
) -> None:
    region = _region(tmp_path, readiness={"corpus_denylist": ["answers/*"]})
    added = region["client"].post(
        "/assistant/attachments",
        json={
            "documents": [
                {
                    "relative_path": "answers/key.md",
                    "text": base64.b64encode(b"# Key\n\nsecret").decode(),
                }
            ]
        },
    )
    # Refused by the one submission path, before a byte lands or is read.
    assert added.status_code == 200, added.text
    assert not added.json()["attachments"]
    assert added.json()["rejected"][0]["error_code"] == "CORPUS_DENYLISTED"


def test_reading_a_large_attachment_stays_within_budget(tmp_path: Path, held: list[str]) -> None:
    region = _region(tmp_path)
    paragraph = "Routine maintenance notes about the cluster and its upgrades. " * 20
    body = "\n\n".join(f"## Section {n}\n\n{paragraph}" for n in range(6000))
    body += "\n\n## Zebra\n\nThe zebra rollout freezes deploys on Fridays after 3pm.\n"
    assert 7_000_000 < len(body.encode()) < attachments.READ_NOW_MAX_BYTES
    added = _attach(region, body, "notes/big.md")
    receipt = added["attachments"][0]

    from pheasant.services.attachments import Reader, resolve

    context = region["tools"].services
    started = time.perf_counter()
    reader = Reader(context, resolve(context, [receipt], None))
    hits = reader.hits(QUESTION, limit=4)
    elapsed = time.perf_counter() - started
    assert hits and any("Fridays" in h["chunks"][0]["text_preview"] for h in hits)
    assert elapsed < 10, elapsed  # the 2 s p95 target is measured on the image, not CI


def test_a_file_too_large_to_read_now_waits_for_indexing(
    tmp_path: Path, held: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    region = _region(tmp_path)
    monkeypatch.setattr(attachments, "READ_NOW_MAX_BYTES", 64)
    added = _attach(region)
    answer = _ask(region, added["attachments"])
    (state,) = answer["attachments"]
    assert state["state"] == "waiting" and "larger than" in state["reason"]
    assert answer["confirmation"]["status"] == attachments.PENDING
