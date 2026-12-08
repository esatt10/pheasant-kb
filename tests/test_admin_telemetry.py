"""The Admin page's Telemetry tab, and the extensions' telemetry behind it.

Acceptance:

1. Every destination says whether it is connected, and Application Insights
   counts as connected in both deployments that reach it: a connection string
   on the container, and Container Apps' managed OpenTelemetry agent, which
   holds the connection string on the environment and injects only
   ``OTEL_EXPORTER_OTLP_*`` (the shape ``deploy/terraform/azure-observability``
   documents, which used to read as "not configured").
2. Reading is an Admin's; the collector addresses and the test are an operator
   admin's, and an Admin a customer granted sees whether each path is
   connected, never where it points.
3. A test reaches a real local collector through the SDK and comes back with
   the KQL that finds it; a missing collector is said, never raised.
4. Each installed extension contributes a summary, and one that fails is shown
   on its own row without failing the tab.
5. HTTP and MCP return the same thing.
6. GTM research reports itself: a step is a span with metrics, its model calls
   count under the ``gtm`` usage channel, a connector refresh likewise, and the
   overview counts runs, issues and catalog companies from the tables.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.config.schema import ObservabilitySettings
from pheasant.persistence.state_store import StateStore
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, telemetry_status
from pheasant.services.errors import InvalidRequest, OperatorRequired
from pheasant.telemetry import destinations
from tests.test_region_controls import _granted_admin
from tests.test_usage_metering import _config

AGENT_ENV = ("CONTAINER_APP_NAME", "CONTAINER_APP_REVISION")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    import os

    for key in list(os.environ):
        if key.startswith(("OTEL_", "CONTAINERAPP_OTEL_")) or key in (
            *AGENT_ENV,
            destinations.CONNECTION_STRING_ENV,
        ):
            monkeypatch.delenv(key)


def _rows(settings: Any) -> dict[str, dict]:
    return {row["id"]: row for row in destinations.describe(settings)}


# -- 1. destinations -----------------------------------------------------------------


def test_without_a_collector_only_the_always_on_paths_are_connected():
    rows = _rows(ObservabilitySettings())
    assert rows["prometheus"]["configured"] and rows["stdout"]["configured"]
    assert rows["otlp"]["configured"] is False and rows["otlp"]["where"] == "not configured"
    assert rows["azure_monitor"]["configured"] is False
    assert "azure-observability" in rows["azure_monitor"]["detail"]


def test_container_apps_managed_agent_is_application_insights(monkeypatch):
    # What ACA injects into a replica once the observability module is applied:
    # the agent's endpoint, never the connection string.
    monkeypatch.setenv("CONTAINER_APP_NAME", "pheasant-api")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    rows = _rows(ObservabilitySettings())
    assert rows["otlp"]["configured"] and rows["otlp"]["protocol"] == "grpc"
    azure = rows["azure_monitor"]
    assert azure["configured"] is True and azure["via"] == "container_apps_agent"
    assert "managed OpenTelemetry agent" in azure["where"]


def test_the_agents_own_variables_are_evidence_too(monkeypatch):
    monkeypatch.setenv("CONTAINERAPP_OTEL_TRACING_GRPC_ENDPOINT", "http://localhost:4317")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    assert _rows(ObservabilitySettings())["azure_monitor"]["via"] == "container_apps_agent"


def test_an_explicit_endpoint_outside_container_apps_is_not_the_agent(monkeypatch):
    rows = _rows(ObservabilitySettings(otlp_endpoint="http://collector:4318/v1/traces"))
    assert rows["otlp"]["configured"] and rows["azure_monitor"]["configured"] is False
    assert rows["otlp"]["logs_where"] == "http://collector:4318/v1/logs"


def test_a_connection_string_names_its_ingestion_host(monkeypatch):
    monkeypatch.setenv(
        destinations.CONNECTION_STRING_ENV,
        "InstrumentationKey=0;IngestionEndpoint=https://westus2-1.in.applicationinsights.azure.com/",
    )
    azure = _rows(ObservabilitySettings(otlp_endpoint="http://c/v1/traces"))["azure_monitor"]
    assert azure["via"] == "connection_string"
    assert azure["where"] == "https://westus2-1.in.applicationinsights.azure.com/"


def test_redaction_hides_addresses_and_keeps_states(monkeypatch):
    monkeypatch.setenv("PHEASANT_OTLP_HEADERS", "api-key=secret")
    rows = destinations.describe(ObservabilitySettings(otlp_endpoint="http://c/v1/traces"))
    hidden = {row["id"]: row for row in destinations.redact(rows)}
    assert hidden["otlp"]["where"] == "hidden" and hidden["otlp"]["headers"] == "hidden"
    assert hidden["otlp"]["configured"] is True
    assert "secret" not in json.dumps(rows), "a header's value is never listed, only its name"


# -- 2-4. the service ----------------------------------------------------------------


@pytest.fixture
def region(tmp_path: Path):
    config = _config(tmp_path)
    state = StateStore()
    state.migrate()
    yield ServiceContext(config, state, None)
    state.close()


@pytest.fixture
def operator():
    token = bind_identity(Identity("shared-token", "api_token", roles=("Admin",)))
    yield
    reset_identity(token)


def test_the_tab_says_what_is_recorded_and_lists_each_extension(region, operator):
    seen = telemetry_status.describe(region, 24)
    assert seen["can_test"] is True and seen["addresses_shown"] is True
    assert {row["id"] for row in seen["destinations"]} == set(destinations.DESTINATIONS)
    assert seen["exported_off_box"] is False
    assert seen["recording"]["usage_metering"] is True
    assert any(s["name"].startswith("pheasant.sync") for s in seen["signals"])
    assert all("AppRequests" in q["kql"] or "AppDependencies" in q["kql"] for q in seen["queries"])
    by_id = {row["id"]: row for row in seen["extensions"]}
    import importlib.util

    for installed in ("harness", "gtm"):
        if importlib.util.find_spec(f"pheasant_{installed}") is not None:
            assert installed in by_id, f"the {installed} extension contributed no row"
            assert "error" not in by_id[installed], by_id[installed]
            assert by_id[installed]["admin_tab"] == "telemetry"
            assert by_id[installed]["headline"] and by_id[installed]["signals"]


def test_a_failing_extension_is_shown_not_raised(region, operator, monkeypatch):
    from pheasant import extensions

    def broken(_services, _hours):
        raise RuntimeError("collector table missing")

    fake = extensions.Extension(id="broken", api_version=1, telemetry=broken)
    monkeypatch.setattr(extensions, "installed_extensions", lambda: (fake,))
    rows = telemetry_status.describe(region)["extensions"]
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "broken" and row["label"] == "broken"
    assert row["error"] == "RuntimeError: collector table missing"
    # Its cost is the region's figure, not the extension's, so it is still shown.
    assert row["cost"]["channel"] == "broken" and row["cost"]["metered"] is True


def test_a_granted_admin_sees_states_not_addresses_and_cannot_test(region):
    region.config.observability.otlp_endpoint = "http://collector.internal:4318/v1/traces"
    token = _granted_admin(region.config)
    try:
        seen = telemetry_status.describe(region)
        otlp = next(row for row in seen["destinations"] if row["id"] == "otlp")
        assert otlp["configured"] is True and otlp["where"] == "hidden"
        assert "collector.internal" not in json.dumps(seen)
        assert seen["can_test"] is False
        with pytest.raises(OperatorRequired):
            telemetry_status.test(region, "stdout")
    finally:
        reset_identity(token)


def test_a_reader_reads_nothing(region):
    token = bind_identity(Identity("reader", "api_token", roles=("Reader",)))
    try:
        with pytest.raises(Exception, match="security.manage"):
            telemetry_status.describe(region)
    finally:
        reset_identity(token)


def test_bad_requests_are_refused(region, operator):
    with pytest.raises(InvalidRequest):
        telemetry_status.describe(region, 0)
    with pytest.raises(InvalidRequest):
        telemetry_status.describe(region, "a week")
    with pytest.raises(InvalidRequest, match="carrier-pigeon"):
        telemetry_status.test(region, "carrier-pigeon")


def test_local_paths_are_proven_and_a_missing_collector_is_said(region, operator, capsys):
    stdout = telemetry_status.test(region, "stdout")
    assert stdout["ok"] is True and stdout["trace_id"] in capsys.readouterr().out
    assert telemetry_status.test(region, "prometheus")["ok"] is True
    for name in ("otlp", "azure_monitor"):
        missing = telemetry_status.test(region, name)
        assert missing["ok"] is False and missing["outcome"] == "not_configured"


class _Collector(BaseHTTPRequestHandler):
    received: list = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        type(self).received.append((self.path, self.rfile.read(length)))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.fixture()
def collector():
    _Collector.received = []
    server = HTTPServer(("127.0.0.1", 0), _Collector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", _Collector.received
    server.shutdown()


def test_the_managed_agent_receives_a_test_span_with_the_query_to_find_it(
    region, operator, collector, monkeypatch
):
    pytest.importorskip("opentelemetry.sdk")
    base, received = collector
    monkeypatch.setenv("CONTAINER_APP_NAME", "pheasant-api")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", base)
    result = telemetry_status.test(region, "azure_monitor")
    assert result["ok"] is True and result["through"] == "container_apps_agent"
    assert received and received[0][0] == "/v1/traces"
    assert bytes.fromhex(result["trace_id"]) in received[0][1]
    assert f'OperationId == "{result["trace_id"]}"' in result["query"]


# -- 5. both surfaces ----------------------------------------------------------------


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pheasant.api.app import create_app

    monkeypatch.setenv("TEST_FOUNDRY_KEY", "k")
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-token")
    monkeypatch.setenv("READER_TOKEN", "reader-token")
    config = _config(tmp_path, api_auth={"role_tokens": {"READER_TOKEN": "Reader"}})
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client
    app.state.engine.close()


ADMIN = {"Authorization": "Bearer admin-token"}
READER = {"Authorization": "Bearer reader-token"}


def _mcp(client: TestClient, headers: dict, name: str, arguments: dict) -> Any:
    pytest.importorskip("mcp")
    response = client.post(
        "/mcp/",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": {"knowledge_base": "kb", **arguments}},
        },
        headers={**headers, "accept": "application/json, text/event-stream"},
    )
    body = response.text
    if "data:" in body:
        body = next(line[5:].strip() for line in body.splitlines() if line.startswith("data:"))
    return json.loads(body)


def _stable(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key != "generated_at"}


def test_both_surfaces_read_the_same_telemetry(served):
    http = served.get("/telemetry", params={"window_hours": 24}, headers=ADMIN)
    assert http.status_code == 200, http.text
    mcp = _mcp(served, ADMIN, "get_telemetry_status", {"window_hours": 24})
    assert _stable(json.loads(mcp["result"]["content"][0]["text"])) == _stable(http.json())
    tested = served.post("/telemetry/test", json={"destination": "stdout"}, headers=ADMIN)
    assert tested.status_code == 200 and tested.json()["ok"] is True
    over_mcp = _mcp(served, ADMIN, "test_telemetry_destination", {"destination": "otlp"})
    assert json.loads(over_mcp["result"]["content"][0]["text"])["outcome"] == "not_configured"
    assert served.get("/telemetry", headers=READER).status_code == 403
    assert "permission required" in json.dumps(_mcp(served, READER, "get_telemetry_status", {}))


# -- 6. GTM --------------------------------------------------------------------------


def _channel() -> str:
    from pheasant.telemetry.usage import _CHANNEL

    return _CHANNEL.get()


def _series(prefix: str) -> dict[str, float]:
    from pheasant.telemetry.metrics import REGISTRY

    found = {}
    for line in REGISTRY.render().splitlines():
        if line.startswith(prefix):
            series, _, value = line.rpartition(" ")
            found[series] = float(value)
    return found


def test_a_gtm_step_is_a_span_with_metrics_and_its_model_calls_are_gtms(loaded_config, monkeypatch):
    pytest.importorskip("pheasant_gtm")
    from pheasant_gtm import run_service as gtm
    from pheasant_gtm import telemetry as gtm_telemetry
    from pheasant_gtm.catalog import Request
    from pheasant_gtm.run_store import RunStore

    gtm_telemetry.ensure_metrics()
    seen: list[str] = []

    def advance(_store, run, _config):
        seen.append(_channel())
        run["phase"] = "complete"
        run["tasks"][0]["attempts"] = 3
        run["errors"].append({"stage": "collect", "kind": "fetch"})

    monkeypatch.setattr(gtm, "_advance", advance)
    before = _series("pheasant_gtm_")
    state = StateStore.from_config(loaded_config)
    try:
        store = RunStore(state, loaded_config.knowledge_base_id, "alice")
        run_id = gtm.start(store, Request(website="https://acme.example/", search=False))["run_id"]
        assert gtm.step(store, run_id)["phase"] == "complete"
        overview = gtm_telemetry.overview(state, loaded_config.knowledge_base_id)
    finally:
        state.close()
    assert seen == ["gtm"], "a step's model calls count as GTM's on the Usage tab"
    assert _channel() == "", "and only inside the step"
    after = _series("pheasant_gtm_")

    def grew(series: str, by: float) -> None:
        assert after.get(series, 0) - before.get(series, 0) == by, (series, after)

    grew('pheasant_gtm_steps_total{outcome="completed",phase="identity"}', 1)
    grew("pheasant_gtm_runs_started_total", 1)
    grew("pheasant_gtm_runs_completed_total", 1)
    grew('pheasant_gtm_page_requests_total{where="run"}', 3)
    grew('pheasant_gtm_errors_total{stage="collect"}', 1)
    assert overview["runs"]["by_phase"].get("complete", 0) >= 1
    assert overview["errors_by_stage"].get("collect", 0) >= 1
    assert overview["research"]["page_requests"] >= 3
    mine = next(r for r in overview["recent_runs"] if r["run_id"] == run_id)
    assert mine["phase"] == "complete" and mine["errors"] == 1
    assert "alice" not in json.dumps(overview), "the person who started a run is never shown"


def test_a_gtm_refresh_is_attributed_and_counted_even_when_it_fails():
    pytest.importorskip("pheasant_gtm")
    from pheasant_gtm import telemetry as gtm_telemetry

    seen: list[str] = []

    class Connector:
        source = type("Source", (), {"name": "catalog"})()

        @gtm_telemetry.refresh("refresh")
        def collect(self, *, row=None):
            seen.append(_channel())
            raise RuntimeError("identity not verified")

    before = _series("pheasant_gtm_refreshes_total")
    with pytest.raises(RuntimeError):
        Connector().collect(row={"company_id": "acme"})
    after = _series("pheasant_gtm_refreshes_total")
    key = 'pheasant_gtm_refreshes_total{kind="refresh",outcome="failed"}'
    assert seen == ["gtm"] and after[key] - before.get(key, 0) == 1


def test_a_gtm_pass_records_its_company_and_kind(monkeypatch):
    pytest.importorskip("pheasant_gtm")
    from pheasant_gtm import telemetry as gtm_telemetry

    recorded = []
    monkeypatch.setattr(
        gtm_telemetry,
        "record_cost",
        lambda _self, kind, company, _counted: recorded.append((kind, company)),
    )

    class Connector:
        source = type("Source", (), {"name": "catalog"})()

        @gtm_telemetry.refresh("describe")
        def describe(self, *, company_id=None):
            return company_id

    assert Connector().describe(company_id="acme") == "acme"
    assert recorded == [("describe", "acme")]


def test_a_gtm_describe_span_names_its_company():
    pytest.importorskip("pheasant_gtm")
    from pheasant_gtm import telemetry as gtm_telemetry

    connector = type("Connector", (), {"source": type("Source", (), {"name": "catalog"})()})()
    company = "pheasant.gtm.company_id"
    # Research is handed the catalog row; describing, only the company id.
    assert gtm_telemetry.refresh_attributes(connector, {"row": {"company_id": "a"}})[company] == "a"
    assert gtm_telemetry.refresh_attributes(connector, {"company_id": "b"})[company] == "b"
    assert gtm_telemetry.refresh_attributes(connector, {})[company] is None


def test_gtm_telemetry_is_an_admins_and_counts_catalog_companies(loaded_config, monkeypatch):
    pytest.importorskip("pheasant_gtm")
    from pheasant.api.app import create_app

    monkeypatch.setattr(loaded_config.sync.scheduler, "enabled", False)
    monkeypatch.setattr(loaded_config.sync.scheduler, "startup_sync", False)
    app = create_app(loaded_config)
    with TestClient(app, base_url="http://localhost:8765") as client:
        for company in ("acme", "bravo"):
            reply = client.post(
                "/gtm/collections",
                json={
                    "name": "companies",
                    "company_id": company,
                    "sync_now": False,
                    "target": {
                        "company": company.title(),
                        "website": f"https://{company}.example/",
                    },
                },
            )
            assert reply.status_code == 200, reply.text
        seen = client.get("/gtm/telemetry", params={"window_hours": 24})
        assert seen.status_code == 200, seen.text
        catalog = next(c for c in seen.json()["catalogs"] if c["source"] == "companies")
        assert catalog["companies"] == 2 and catalog["due"] == 2 and catalog["published"] == 0
        assert client.get("/gtm/telemetry", params={"window_hours": -1}).status_code == 422
        # What each company's research and descriptions cost, added per pass.
        from datetime import UTC, datetime

        from pheasant_gtm import catalog_store

        day = datetime.now(UTC).date().isoformat()
        for kind, micros in (("refresh", 30_000), ("describe", 12_000), ("describe", 8_000)):
            catalog_store.add_cost(
                app.state.engine.state,
                "companies",
                "acme",
                kind,
                micros=micros,
                calls=2,
                unpriced=0,
                day=day,
            )
        costs = client.get("/gtm/telemetry", params={"window_hours": 24}).json()["company_costs"]
        acme = next(row for row in costs if row["company_id"] == "acme")
        assert acme["cost"] == 0.05 and acme["model_calls"] == 6
        assert acme["by_kind"]["describe"] == {"cost": 0.02, "model_calls": 4}
        region = client.get("/telemetry").json()
        gtm_row = next(row for row in region["extensions"] if row["id"] == "gtm")
        assert {"label": "Catalog companies", "value": "2", "note": None} in gtm_row["headline"]
    app.state.engine.close()


# -- 7. cost: the Usage tab's arithmetic, per extension ------------------------------


@pytest.fixture
def metered(tmp_path: Path):
    """A region whose meter prices calls at the catalog's stated prices
    (gpt-6-luna: 1.0 in / 4.0 out per million)."""
    from pheasant.sync.engine import SyncEngine
    from pheasant.telemetry.usage import METER

    config = _config(tmp_path)
    engine = SyncEngine(config)
    engine.state.migrate()
    yield ServiceContext(config=config, state=engine.state, searcher=None)
    METER.unbind()
    engine.close()


def test_a_tally_prices_calls_exactly_as_the_usage_tab_does(metered, operator):
    from pheasant.services import usage
    from pheasant.telemetry.usage import METER, channel, tally

    with channel("harness"), tally() as run:
        with tally() as step:
            METER.model_call("chat", "gpt-6-luna", 1_000_000, 250_000)  # 1.00 + 1.00
        METER.model_call("chat", "no-price-model", 10, 10)
    METER.model_call("chat", "gpt-6-luna", 1_000_000, 0)  # chat's, not the harness's
    assert step.calls == 1 and step.micros == 2_000_000
    assert run.calls == 2 and run.priced_calls == 1 and run.micros == 2_000_000
    assert run.unpriced == {"no-price-model"}, "an unpriced call is named, never costed at zero"

    cost = usage.channel_cost(metered, "harness", hours=24)
    assert cost["metered"] is True and cost["cost_visible"] is True
    assert cost["totals"]["cost"] == 2.0 and cost["totals"]["model_calls"] == 2
    assert cost["unpriced_models"] == ["no-price-model"]
    assert cost["by_model"][0]["model"] == "gpt-6-luna"
    surface = next(
        row for row in usage.describe(metered)["by_channel"] if row["channel"] == "harness"
    )
    assert surface["cost"] == cost["totals"]["cost"], "one ledger, one arithmetic"


def test_a_granted_admin_sees_an_extensions_tokens_and_no_money(metered):
    from pheasant.services import usage
    from pheasant.telemetry.usage import METER, channel

    with channel("gtm"):
        METER.model_call("chat", "gpt-6-luna", 1000, 100)
    token = _granted_admin(metered.config)
    try:
        cost = usage.channel_cost(metered, "gtm", hours=24)
        tab = telemetry_status.describe(metered)
    finally:
        reset_identity(token)
    assert cost["cost_visible"] is False and cost["currency"] is None
    assert cost["totals"]["cost"] is None and cost["totals"]["input_tokens"] == 1000
    assert all(row["cost"] is None for row in cost["by_model"])
    for row in tab["extensions"]:
        assert row["cost"]["totals"]["cost"] is None


def test_without_metering_cost_says_so_rather_than_zero(tmp_path, operator):
    from pheasant.services import usage
    from pheasant.telemetry.usage import METER, tally

    METER.unbind()
    config = _config(tmp_path, usage_on=False)
    state = StateStore()
    state.migrate()
    try:
        with tally() as counted:
            METER.model_call("chat", "gpt-6-luna", 1000, 100)
        assert counted.calls == 0, "an unbound meter prices nothing"
        cost = usage.channel_cost(ServiceContext(config, state, None), "gtm", hours=24)
    finally:
        state.close()
    assert cost["metered"] is False and "observability.usage" in cost["note"]


def test_the_telemetry_tab_shows_each_extensions_cost_from_its_channel(metered, operator):
    from pheasant.telemetry.usage import METER, channel

    with channel("harness"):
        METER.model_call("chat", "gpt-6-luna", 500_000, 0)  # 0.50
    with channel("gtm"):
        METER.model_call("chat", "gpt-6-luna", 0, 250_000)  # 1.00
    rows = {row["id"]: row for row in telemetry_status.describe(metered, 24)["extensions"]}
    if "harness" in rows:
        assert rows["harness"]["cost"]["totals"]["cost"] == 0.5
    if "gtm" in rows:
        assert rows["gtm"]["cost"]["totals"]["cost"] == 1.0


def test_a_gtm_run_keeps_its_own_cost_and_the_overview_shows_it(metered, operator, monkeypatch):
    pytest.importorskip("pheasant_gtm")
    from pheasant_gtm import run_service as gtm
    from pheasant_gtm import telemetry as gtm_telemetry
    from pheasant_gtm.catalog import Request
    from pheasant_gtm.run_store import RunStore

    from pheasant.telemetry.usage import METER

    def advance(_store, run, _config):
        METER.model_call("chat", "gpt-6-luna", 500_000, 0)  # 0.50, inside the step
        run["tasks"][0]["attempts"] = 1

    monkeypatch.setattr(gtm, "_advance", advance)
    kb = metered.config.knowledge_base_id
    store = RunStore(metered.state, kb, "alice")
    run_id = gtm.start(store, Request(website="https://acme.example/", search=False))["run_id"]
    gtm.step(store, run_id)
    status = gtm.status(store, run_id)
    assert "cost" not in status, "a run's owner never reads the operator's cost"
    seen = gtm_telemetry.overview(metered.state, kb, window_hours=24, services=metered)
    mine = next(r for r in seen["recent_runs"] if r["run_id"] == run_id)
    assert mine["cost"] == 0.5
    assert seen["cost"]["totals"]["cost"] == 0.5 and seen["cost"]["runs"]["cost"] == 0.5
    token = _granted_admin(metered.config)
    try:
        hidden = gtm_telemetry.overview(metered.state, kb, window_hours=24, services=metered)
    finally:
        reset_identity(token)
    assert next(r for r in hidden["recent_runs"] if r["run_id"] == run_id)["cost"] is None
    assert hidden["cost"]["runs"]["cost"] is None and hidden["cost"]["totals"]["cost"] is None
