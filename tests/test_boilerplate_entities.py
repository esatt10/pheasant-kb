"""Site furniture is not an entity (`graph/boilerplate.py`).

Found on the hosted region: "Your Privacy Choices" was the third most
mentioned entity of a 177-page research collection, because the footer of
every Microsoft page prints it, and the source guide offered it as a subject.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.graph import boilerplate
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import source_guides

FOOTER = "\n".join(
    [
        "Your Privacy Choices",
        "Follow us on LinkedIn · Privacy · Terms of Use",
        "© Contoso 2026. All rights reserved.",
    ]
)


def _page(subject: str, index: int) -> str:
    return (
        f"<html><body><h1>{subject} Guide {index}</h1>\n"
        f"<p>The Kestrel Gateway routes {subject} traffic through Azure Front Door "
        "and keeps a ledger of every rotation it performs for the operators.</p>\n"
        "<p>LinkedIn Learning publishes a course that walks through the Kestrel Gateway "
        "configuration end to end, with labs for each region and each tier.</p>\n"
        f"<footer>{FOOTER.replace(chr(10), '<br>')}</footer></body></html>\n"
    )


def test_furniture_phrases_and_lines() -> None:
    assert boilerplate.is_furniture_entity("Your Privacy Choices")
    assert boilerplate.is_furniture_entity("Terms  of  Use")
    assert not boilerplate.is_furniture_entity("Kestrel Gateway")
    assert boilerplate.is_furniture_line("Follow us on LinkedIn · Privacy · Terms")
    long_line = "LinkedIn explains its privacy approach in " + "many words " * 10
    assert not boilerplate.is_furniture_line(long_line)
    assert boilerplate.content_lines("Kestrel Gateway\n© 2026 Contoso") == "Kestrel Gateway\n"


@pytest.fixture()
def region(tmp_path: Path) -> dict[str, Any]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for index in range(4):
        (workspace / f"page-{index}.html").write_bytes(_page("Billing", index).encode())
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "defaults": "standalone",
                "name": "furniture",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "site",
                    "type": "markdown_folder",
                    "path": str(workspace),
                    "include": ["**/*.html"],
                }
            ],
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("site", "full")
    return {"tools": tools, "workspace": workspace}


def _entities(tools: PheasantTools) -> set[str]:
    rows = tools.state.rows(
        "SELECT label FROM graph_nodes WHERE kb_id = ? AND type = 'entity'",
        (tools.config.knowledge_base_id,),
    )
    return {str(r["label"]) for r in rows}


def test_a_pages_footer_gives_no_entities_and_its_subject_does(region) -> None:
    entities = _entities(region["tools"])
    assert "Your Privacy Choices" not in entities
    assert "Kestrel Gateway" in entities
    # Named in a paragraph, so kept; the footer's mention alone would not be.
    assert "LinkedIn" in entities


def test_the_guide_never_ranks_furniture_even_from_an_older_graph(region, monkeypatch) -> None:
    tools = region["tools"]
    # A graph built before the rule: put the furniture entity back by hand.
    monkeypatch.setattr(boilerplate, "is_furniture_entity", lambda label: False)
    monkeypatch.setattr(boilerplate, "content_lines", lambda text: text)
    tools.engine.sync_source("site", "full")
    assert "Your Privacy Choices" in _entities(tools)
    monkeypatch.undo()

    guide = source_guides.guide(tools.services, "site")
    ranked = [entry["entity"] for entry in guide.get("entities") or []]
    assert ranked, guide
    assert "Your Privacy Choices" not in ranked
    assert "Kestrel Gateway" in ranked


def test_an_incremental_sync_equals_a_full_one(region) -> None:
    tools = region["tools"]
    page = region["workspace"] / "page-1.html"
    page.write_bytes(_page("Payroll", 1).encode())
    tools.engine.sync_source("site", "incremental")
    after_incremental = _entities(tools)
    tools.engine.sync_source("site", "full")
    assert _entities(tools) == after_incremental
