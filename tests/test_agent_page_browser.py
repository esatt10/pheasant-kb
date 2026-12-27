from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pheasant_always_on")

from pheasant.api.app import create_app  # noqa: E402
from pheasant.services import agent_settings  # noqa: E402
from tests.fake_realtime import serve, stop  # noqa: E402
from tests.test_findings_browser import SIZES, _fits  # noqa: E402
from tests.test_receipt_browser import browser  # noqa: E402, F401

BUNDLE = Path(os.environ.get("PHEASANT_UI_DIST") or "missing")


@pytest.fixture()
def region(loaded_config: Any) -> Iterator[dict[str, Any]]:
    if not list(BUNDLE.glob("assets/AgentPage*.js")):
        pytest.skip("build the UI with PHEASANT_BUILD_EXTENSIONS=always-on")
    loaded_config.agents = replace(loaded_config.agents, enabled=True)
    loaded_config.sync.scheduler.enabled = False
    app = create_app(loaded_config)
    server, serving, url = serve(app)
    try:
        yield {"url": url, "services": app.state.services}
    finally:
        stop(server, serving)


@pytest.mark.parametrize("size", SIZES)
def test_switching_on_counts_for_a_day_before_it_may_run(browser, region, size):  # noqa: F811
    services = region["services"]
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(f"{region['url']}/agent")
    page.get_by_role("heading", name="Always-on agent").wait_for()
    assert page.get_by_role("button", name="Let it run").count() == 0
    page.get_by_role("button", name="Start one day of counting").click()
    start = page.get_by_role("button", name="Let it run")
    start.wait_for()
    assert start.is_disabled()
    limit = page.get_by_label("Dollars for one prepared item")
    limit.fill("0.1")
    with page.expect_response(
        lambda sent: sent.url.endswith("/agent/settings") and sent.request.method == "PUT"
    ) as saved:
        page.get_by_role("button", name="Save limits").click()
    assert saved.value.status == 200
    assert agent_settings.rules(services).item_limit == 0.1
    page.evaluate("() => document.querySelector('h1').scrollIntoView()")
    _fits(page, "agent", size)

    early = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    agent_settings._store(services, {"counting_since": early}, "ana")
    page.reload()
    page.get_by_role("button", name="Let it run").click()
    page.get_by_role("heading", name="For everyone: running").wait_for()
    assert agent_settings.describe(services)["mode"] == "running"
    page.close()
