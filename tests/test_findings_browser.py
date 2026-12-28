from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import findings, job_spaces
from tests.fake_realtime import serve, stop
from tests.test_receipt_browser import DIST, browser  # noqa: F401

SHOTS = os.environ.get("PHEASANT_FINDINGS_SHOTS")
SIZES = [(390, 844), (1440, 900)]
SAID = "Invoice totals are rounded in the ledger, not in the cart"


@pytest.fixture()
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("PHEASANT_UI_DIST", str(DIST))
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "billing.md").write_text(
        "# Invoice rounding\n\nInvoice totals are rounded half up in the ledger.\n",
        encoding="utf-8",
    )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "team",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "sync": {"scheduler": {"enabled": False, "startup_sync": False}},
            "artifacts": {"index_on_save": False},
            "sources": [
                {
                    "name": "notes",
                    "type": "markdown_folder",
                    "path": str(notes),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("notes", "full")
    job = job_spaces.open_space(
        tools.services, job_spaces.OpenRequest("Trace the invoice rounding", ("cart", "ledger"))
    )
    for text in (SAID, "The cart keeps four decimals until checkout"):
        findings.leave(
            tools.services,
            findings.LeaveRequest(
                findings.parse(
                    [
                        {
                            "text": text,
                            "reason": "The next agent looks in the cart first",
                            "evidence": [{"source": "notes", "path": "billing.md"}],
                        }
                    ]
                ),
                agent="codex",
                session="session-42",
                job=job["job"],
            ),
        )
    server, serving, url = serve(create_app(config))
    try:
        yield {"url": url, "tools": tools}
    finally:
        stop(server, serving)


def _fits(page: Any, name: str, size: tuple[int, int]) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{name} scrolls sideways by {wide}px at {size[0]}"
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}-{size[0]}.png", full_page=True)


@pytest.mark.parametrize("size", SIZES)
def test_a_person_reviews_findings_and_sees_what_agents_are_told(
    browser: Any,  # noqa: F811
    running: dict[str, Any],
    size: tuple[int, int],
) -> None:
    services = running["tools"].services
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{running['url']}/artifacts")
    page.get_by_role("tab", name="Findings (2)").click()
    item = page.locator(".findings__item", has_text=SAID)
    item.wait_for()
    for shown in ("codex", "session-42", "The next agent looks in the cart first", "billing.md"):
        assert item.get_by_text(shown).count() >= 1, shown
    _fits(page, "findings", size)

    page.get_by_role("tab", name="What agents are told").click()
    page.get_by_label("The task").fill("Fix the invoice rounding in the ledger")
    page.get_by_role("button", name="Show the brief").click()
    page.get_by_text("not confirmed").first.wait_for()

    page.get_by_role("tab", name="Findings (2)").click()
    item.get_by_role("button", name="Confirm", exact=True).click()
    page.get_by_role("tab", name="Findings (1)").wait_for()
    assert findings.list_findings(services, state="shared")["findings"][0]["text"] == SAID

    page.get_by_role("tab", name="What agents are told").click()
    page.get_by_label("The task").fill("Fix the invoice rounding in the ledger")
    page.get_by_role("button", name="Show the brief").click()
    page.get_by_text(SAID).wait_for()
    _fits(page, "told", size)
    page.get_by_role("button", name="Show the exact text").click()
    assert SAID in page.locator(".findings__exact").inner_text()

    page.get_by_role("tab", name="Findings (1)").click()
    page.get_by_role("button", name="Reject").click()
    send = page.locator(".findings__form").get_by_role("button", name="Reject")
    assert send.is_disabled()
    page.get_by_label("Why not?").fill("It rounds at checkout")
    send.click()
    page.get_by_text("Nothing is waiting for you.").wait_for()
    rejected = findings.list_findings(services, state="rejected")["findings"][0]
    assert rejected["state_reason"] == "It rounds at checkout"

    page.goto(f"{running['url']}/activity")
    page.get_by_text("Trace the invoice rounding").click()
    page.get_by_text("cart", exact=False).first.wait_for()
    _fits(page, "jobs", size)
    page.close()
