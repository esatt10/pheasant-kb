from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.persistence import auth_tokens, run_store
from pheasant.persistence import schedules as store
from pheasant.persistence.run_store import Offer
from pheasant.security import workers
from pheasant.security.authorization import (
    NobodyActing,
    PermissionDenied,
    allowed,
    granted,
    permissions,
    require_permission,
)
from pheasant.security.identity import (
    API_TOKEN,
    ENTRA_SSO,
    PERSONAL_KEY,
    SHARED_TOKEN_PRINCIPAL,
    Identity,
    bind_identity,
    current_identity,
    reset_identity,
)
from pheasant.services import (
    ServiceContext,
    acting,
    agent_settings,
    artifact_lifecycle,
    artifacts,
    run_engine,
    schedule_runs,
    schedules,
)
from pheasant.services.errors import ScheduleLimit

KEY = "PHEASANT_TEST_SHARED_KEY"
ANA = Identity("ana@example.com", ENTRA_SSO, subject="ana", roles=("Admin",))


@pytest.fixture(autouse=True)
def as_in_production():
    workers.by_hand(False)
    yield
    workers.by_hand(True)


def test_only_tests_act_by_hand() -> None:
    root = Path(workers.__file__).parents[1]
    used = [p.name for p in root.rglob("*.py") if "by_hand(True" in p.read_text(encoding="utf-8")]
    assert used == []


@pytest.fixture()
def signed_in_only():
    workers.require_names(True)
    yield
    workers.require_names(False)


@pytest.fixture()
def region(loaded_config: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv(KEY, "first-value")
    loaded_config.security.api_auth.token_env = KEY
    loaded_config.agents = replace(
        loaded_config.agents, enabled=True, schedules_enabled=True, retry_seconds=[0.0, 0.0]
    )
    monkeypatch.setattr(acting, "RECHECK_SECONDS", 0.0)
    client = TestClient(create_app(loaded_config))
    context = client.app.state.services
    agent_settings._store(context, {"mode": run_store.RUNNING}, "ana")
    yield client, context


class As:
    def __init__(self, identity: Identity | None) -> None:
        self.identity = identity

    def __enter__(self) -> None:
        self.token = bind_identity(self.identity)

    def __exit__(self, *_exc: Any) -> None:
        reset_identity(self.token)


def _save(context: ServiceContext, minute: int = 0, principal: str | None = None) -> str:
    ask = schedules.Ask(
        task=f"tell me what changed {minute}",
        rule={"every": "day", "at": [8, minute]},
        principal=principal,
    )
    shown = schedules.create(context, ask)
    saved = schedules.create(context, replace(ask, confirm=shown["card"]["confirm"]))
    return saved["schedule"]["id"]


def _shared() -> Identity:
    return Identity(SHARED_TOKEN_PRINCIPAL, API_TOKEN, roles=("Admin",))


def test_id_2_nobody_has_no_rights_where_people_sign_in(signed_in_only: None) -> None:
    for permission in ("knowledge.use", "sources.manage", "security.manage"):
        assert not allowed(permission)
        with pytest.raises(NobodyActing) as refused:
            require_permission(permission)
        assert refused.value.status == 403 and "nobody is signed in" in str(refused.value)
        with pytest.raises(PermissionDenied), granted(permission):
            pass


def test_id_2_a_built_in_job_runs_under_its_name_with_rights_fixed_in_code(
    signed_in_only: None,
) -> None:
    with workers.act_as(workers.SYNCS):
        assert allowed("sources.manage") and not allowed("security.manage")
    assert not allowed("sources.manage")
    for worker in workers.known():
        assert not worker.permissions & workers.NEVER and worker.does
    with pytest.raises(ValueError, match="cannot hold"):
        workers.declare("too-strong", "Anything", ("security.manage",))
    with pytest.raises(ValueError, match="other rights"):
        workers.declare(workers.SYNCS, "Something else", ())
    with workers.act_as(workers.SYNCS), As(Identity("rea", ENTRA_SSO, roles=("Reader",))):
        assert not allowed("sources.manage")


def test_an_install_without_sign_in_is_open_as_before(loaded_config: Any) -> None:
    client = TestClient(create_app(loaded_config))
    assert allowed("sources.manage")
    assert client.get("/sources").status_code == 200


def test_id_2_an_app_with_sign_in_requires_a_name(region: Any) -> None:
    client, context = region
    assert client.get("/sources").status_code == 401
    assert client.get("/health").status_code == 200 == client.get("/ready").status_code
    assert not allowed("knowledge.use")
    with pytest.raises(NobodyActing):
        schedules.listing(context)


def test_a_job_runs_as_its_person_even_when_the_handler_forgets(region: Any) -> None:
    _client, context = region
    seen: list[Any] = []

    def handler(_context: Any, _work: Any) -> Any:
        seen.append((current_identity(), allowed("sources.manage")))
        return lambda: seen.append(current_identity()) or {}

    with As(_shared()):
        acting.remember(context, None)
    kb = context.config.knowledge_base_id
    run_store.add_trigger(context.state, kb, "t", "test", SHARED_TOKEN_PRINCIPAL)
    offer = Offer("t", "prepare", SHARED_TOKEN_PRINCIPAL, "doc", "1", joins=False)
    run_engine.offer(context, [offer])
    outcome = run_engine.Worker(context, {"prepare": handler}).run_once()
    assert outcome == run_store.DONE
    assert seen[0][0].principal == SHARED_TOKEN_PRINCIPAL and seen[0][1]
    assert seen[1].principal == SHARED_TOKEN_PRINCIPAL


def test_id_3_a_job_stops_before_its_next_step_when_access_ends(
    region: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, context = region
    steps: list[str] = []

    def handler(_context: Any, work: Any) -> Any:
        steps.append("first")
        monkeypatch.setenv(KEY, "changed-value")
        assert not allowed("sources.manage")
        work.scope.verify(context.state)
        steps.append("second")
        return lambda: {}

    with As(_shared()):
        acting.remember(context, None)
    kb = context.config.knowledge_base_id
    run_store.add_trigger(context.state, kb, "t", "test", SHARED_TOKEN_PRINCIPAL)
    run_engine.offer(context, [Offer("t", "prepare", SHARED_TOKEN_PRINCIPAL, "doc", "1")])
    context.state.execute("UPDATE run_jobs SET not_before='2020-01-01T00:00:00+00:00'")
    assert run_engine.Worker(context, {"prepare": handler}).run_once() == "access_lost"
    assert steps == ["first"]


@pytest.mark.parametrize("ends", ["removed", "rotated"])
def test_a_withdrawn_shared_key_loses_what_it_saved(
    region: Any, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    _client, context = region
    with As(_shared()):
        held = _save(context)
    saved = store.saved_identity(context.state, held, SHARED_TOKEN_PRINCIPAL)
    assert "first-value" not in str(saved)
    kept = acting.identity_of(context, SHARED_TOKEN_PRINCIPAL, saved)
    assert "security.manage" in permissions(kept)
    if ends == "removed":
        monkeypatch.delenv(KEY)
        context.config.security.api_auth.role_tokens = {"ANOTHER": "Reader"}
    else:
        monkeypatch.setenv(KEY, "second-value")
    with pytest.raises(acting.AccessLost):
        acting.identity_of(context, SHARED_TOKEN_PRINCIPAL, saved)


def test_a_revoked_personal_key_stops_its_own_schedule_only(region: Any) -> None:
    _client, context = region
    _secret, row = auth_tokens.issue(
        context.state,
        kind="personal",
        lifetime=timedelta(days=1),
        principal=ANA.principal,
        roles=("Reader",),
    )
    key = replace(ANA, method=PERSONAL_KEY, token_id=row["id"], roles=("Reader",))
    with As(ANA):
        by_hand = _save(context, 1)
    with As(key):
        by_key = _save(context, 2)

    def saved(schedule: str) -> dict[str, Any]:
        return store.saved_identity(context.state, schedule, ANA.principal)

    assert "sources.manage" not in permissions(
        acting.identity_of(context, ANA.principal, saved(by_key))
    )
    auth_tokens.revoke(context.state, row["id"])
    with pytest.raises(acting.AccessLost):
        acting.identity_of(context, ANA.principal, saved(by_key))
    assert acting.identity_of(context, ANA.principal, saved(by_hand)).principal == ANA.principal
    context.state.execute(
        "UPDATE schedules SET next_at='2026-01-01T00:00:00+00:00' WHERE id=?", (by_key,)
    )
    schedule_runs.tick(context)
    worker = run_engine.Worker(context, {schedule_runs.KIND: schedule_runs.run})
    worker.run_once()
    states = {
        str(r["id"]): (r["state"], r["pause_reason"])
        for r in context.state.rows("SELECT id, state, pause_reason FROM schedules")
    }
    assert states[by_key] == ("paused", "access_lost")
    assert states[by_hand] == ("active", None)


def test_sch_1_twenty_saves_at_once_stop_at_the_limit(region: Any) -> None:
    client, context = region
    agent_settings._store(context, {"settings": {"schedules_per_person": 4}}, "ana")
    headers = {"Authorization": "Bearer first-value"}

    def save(minute: int) -> int:
        body = {"task": f"look {minute}", "rule": {"every": "day", "at": [9, minute]}}
        shown = client.post("/schedules", json=body, headers=headers).json()
        body["confirm"] = shown["card"]["confirm"]
        return client.post("/schedules", json=body, headers=headers).status_code

    with ThreadPoolExecutor(8) as pool:
        found = sorted(pool.map(save, range(20)))
    assert found == [200] * 4 + [409] * 16
    listed = client.get("/schedules", headers=headers).json()
    assert (listed["used"], listed["most"]) == (4, 4)


def test_sch_2_every_way_to_hold_a_place_counts_the_same(region: Any) -> None:
    _client, context = region
    agent_settings._store(context, {"settings": {"schedules_per_person": 2}}, "ana")
    with As(ANA):
        first = _save(context, 1)
        ask = schedules.Ask(task="watch it", rule={"every": "day", "at": [7, 0]}, agent="helper")
        shown = schedules.create(context, ask)
        proposed = schedules.create(context, replace(ask, confirm=shown["card"]["confirm"]))
        waiting = proposed["schedule"]
        _save(context, 2)
        with pytest.raises(ScheduleLimit, match="You use 2 of 2. Delete or merge one first."):
            _save(context, 3)
        other = replace(ask, task="another")
        card = schedules.create(context, other)["card"]
        with pytest.raises(ScheduleLimit):
            schedules.create(context, replace(other, confirm=card["confirm"]))
        with pytest.raises(ScheduleLimit):
            schedules.update(context, waiting["id"], waiting["version"], action="approve")
        schedules.update(context, first, 1, action="pause")
        with pytest.raises(ScheduleLimit):
            schedules.update(context, waiting["id"], waiting["version"], action="approve")
        schedules.update(context, first, 2, action="resume")
        schedules.delete(context, first)
        schedules.update(context, waiting["id"], waiting["version"], action="approve")
        assert schedules.listing(context)["used"] == 2


def _reports(context: ServiceContext, count: int) -> list[str]:
    made = artifacts._store(context, "report", "Report", {"content": "x"}, "ana")
    context.state.execute(
        "INSERT INTO saved_artifacts(id, kb_id, owner, kind, title, payload_json, created_at, "
        "updated_at) SELECT 'bulk-'||n, kb_id, owner, kind, title, payload_json, created_at, "
        "updated_at FROM saved_artifacts, generate_series(2, ?) n WHERE id=?",
        (count, made["id"]),
    )
    rows = context.state.rows("SELECT id FROM saved_artifacts ORDER BY id")
    return [str(row["id"]) for row in rows]


def test_del_1_nine_hundred_matches_show_as_nine_hundred(
    loaded_config: Any,
) -> None:
    context = TestClient(create_app(loaded_config)).app.state.services
    _reports(context, 900)
    chosen = artifact_lifecycle.Selection(kind="report")
    shown = artifact_lifecycle.delete_many(context, chosen, dry_run=True)
    assert shown["matched"] == 900 == len(shown["artifacts"]) == len(shown["versions"])


def test_del_2_only_what_was_shown_and_is_unchanged_goes(loaded_config: Any) -> None:
    client = TestClient(create_app(loaded_config))
    context = client.app.state.services
    ids = _reports(context, 4)
    shown = client.post("/artifacts/delete", json={"kind": "report", "dry_run": True}).json()
    context.state.execute(
        'UPDATE saved_artifacts SET payload_json=\'{"content": "edited"}\' WHERE id=?',
        (ids[0],),
    )
    context.state.execute(
        "INSERT INTO saved_artifacts(id, kb_id, owner, kind, title, payload_json, created_at, "
        "updated_at) SELECT 'late', kb_id, owner, kind, title, payload_json, created_at, "
        "updated_at FROM saved_artifacts WHERE id=?",
        (ids[1],),
    )
    done = client.post(
        "/artifacts/delete", json={"kind": "report", "seen": shown["versions"]}
    ).json()
    assert done["changed"] == [ids[0]] and sorted(done["deleted"]) == ids[1:]
    left = {str(r["id"]) for r in context.state.rows("SELECT id FROM saved_artifacts")}
    assert left == {ids[0], "late"}
