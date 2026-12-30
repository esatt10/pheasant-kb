from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import create_autospec

import pytest

pytest.importorskip("cryptography")

from pheasant.assistant import manage_words as words
from pheasant.persistence import workspace_scope
from pheasant.security import workers
from pheasant.services import agent_actions, archive, request_plan
from pheasant.services.agent_built_in import offered
from pheasant.web.reader import Page
from tests.test_agent_sessions import Syncs, _call, _card, _press
from tests.test_plain_requests import Model
from tests.test_private_visibility import region as fresh_region

pytestmark = pytest.mark.module_database
KB, S = "temp", "pheasant.services."
GUIDE = "# Limits\n\nThe gateway allows 40 requests a minute for each key.\n"
SOURCE = {"source": "guide"}


@pytest.fixture(scope="module")
def shared(_module_database: Any, tmp_path_factory: Any) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("actions")
    with pytest.MonkeyPatch.context() as patch:
        started = fresh_region.__wrapped__(root, patch)
        held = next(started)
        made = {"name": "Temp", "visibility": "everyone"}
        _call(held, "POST", "/knowledge-bases", "dana", made)
        folder = root / "ws" / "guide"
        folder.mkdir(parents=True)
        (folder / "limits.md").write_text(GUIDE, encoding="utf-8")
        with workspace_scope.pool(), workspace_scope.system(), workers.act_as(workers.SYNCS):
            held["tools"].register_source(
                KB, "guide", "markdown_folder", path=str(folder), include=["**/*.md"]
            )
            held["tools"].engine.sync_source(f"{KB}~guide", "full")
        yield held
        next(started, None)


@pytest.fixture
def region(shared: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    held = {**shared, "model": Model(), "syncs": Syncs()}
    monkeypatch.setattr(request_plan, "_model", lambda *_: held["model"])
    monkeypatch.setattr(request_plan, "_decider", lambda *_: None)
    held["syncs"].remove_source = lambda _source: None
    monkeypatch.setattr(archive, "_indexing", lambda _context: held["syncs"])
    return held


def _ask(region: dict[str, Any], who: str, do: str, given: dict[str, Any]) -> dict[str, Any]:
    region["model"].replies = [{"kind": "do", "steps": [{"do": do, "kb": KB, **given}]}]
    said = agent_actions.of(do).example
    body = {"text": said, "answer": False, "scope": "workspace"}
    return _call(region, "POST", "/agent/talk", who, body)


def _do(region: dict[str, Any], who: str, do: str, **given: Any) -> dict[str, Any]:
    reply = _ask(region, who, do, given)
    assert any(part["type"] == "action" for part in reply["parts"]), (do, reply["parts"])
    done = _press(region, _card(reply), who)
    _recorded(region, do, who, reply["session"], done)
    return done


def _recorded(region: dict[str, Any], do: str, who: str, session: str, done: Any) -> None:
    asked, step = _state(
        region,
        "SELECT s.*, w.said FROM agent_steps s LEFT JOIN agent_words w ON w.step_id=s.id "
        "WHERE s.session_id=? AND (s.id=? OR s.kind='ask') ORDER BY s.kind='action'",
        session,
        done["step"],
    )
    assert asked["said"] and step["principal"].startswith(who), do
    assert (step["action"], step["needs"]) == (do, agent_actions.of(do).right), do
    assert step["trigger"] == "asked" and step["state"] == "done", do
    assert step["finished_at"] and step["workspace_id"], do
    assert json.loads(step["approval_json"])["by"] and json.loads(step["result_json"])["says"], do


def _state(region: dict[str, Any], sql: str, *params: Any) -> list[Any]:
    with workspace_scope.system():
        return [dict(row) for row in region["state"].rows(sql, params)]


def _patched(monkeypatch: pytest.MonkeyPatch, target: str, answer: Any) -> Any:
    module, name = target.rsplit(".", 1)
    try:
        home = importlib.import_module(module)
    except ModuleNotFoundError:
        module, owner = module.rsplit(".", 1)
        home = getattr(importlib.import_module(module), owner)
    double = create_autospec(getattr(home, name), return_value=answer)
    monkeypatch.setattr(home, name, double)
    return double


def _source(region: dict[str, Any], key: str) -> Any:
    [row] = _state(region, "SELECT config_json FROM sources WHERE name='temp~guide'")
    return json.loads(row["config_json"]).get(key)


REAL = {
    "findings.leave": ("eve", {"finding": "The limit is 40 a minute.", "pages": ["limits.md"]}),
    "findings.flag": ("eve", {"finding": "The limit is 40", "reason": "It may be old."}),
    "findings.decide": ("dana", {"finding": "The limit is 40", "decision": "confirm"}),
    "sources.edit": ("dana", {**SOURCE, "changes": {"exclude": ["drafts/**"]}}),
    "sources.sharing": ("dana", {**SOURCE, "pack": "no"}),
    "sources.set_owner": ("dana", {**SOURCE, "owner": "dana@example.com"}),
    "sources.turn_off": ("dana", SOURCE),
    "sources.turn_on": ("dana", SOURCE),
    "sources.drop_sync": ("dana", SOURCE),
    "sources.restore_sync": ("dana", SOURCE),
    "sources.export": ("eve", {**SOURCE, "format": "jsonl"}),
    "saved.write": ("dana", {"title": "Limits", "words": "The limit is 40 a minute."}),
    "saved.put_away": ("dana", {"titles": ["Limits"]}),
    "saved.bring_back": ("dana", {"titles": "Limits"}),
    "watches.add": ("dana", {"question": "What is the limit of the gateway?"}),
    "watches.pause": ("dana", {"watch": "limit of the gateway"}),
    "watches.resume": ("dana", {"watch": "limit of the gateway"}),
    "watches.read": ("eve", {}),
    "watches.vouch": ("dana", {"watch": "limit of the gateway", "vouch": True, "days": 30}),
    "watches.stop": ("dana", {"watch": "limit of the gateway"}),
    "records.turn_on": ("dana", {}),
    "records.remember": ("dana", {"fact": "The gateway limit was agreed in May."}),
    "settings.change": ("op", {"setting": "An approval waits", "value": "12"}),
    "settings.lock": ("op", {"setting": "Web search", "locked": "yes"}),
    "settings.section": ("op", {"section": "search", "values": {"max_results": 12}}),
    "settings.answers": ("op", {"values": {"max_context_passages": 20}}),
    "settings.clear_kept_answers": ("op", {}),
    "access.give": ("op", {"person": "kim@example.com", "role": "Reader"}),
    "access.take": ("op", {"person": "kim@example.com"}),
    "access.lock_out": ("op", {"person": "lee@example.com"}),
    "access.let_in": ("op", {"person": "lee@example.com"}),
    "bases.open_first": ("eve", {"name": "temp"}),
    "jobs.clear_finished": ("dana", {}),
    "activity.clear_apps": ("dana", {}),
    "health.tidy": ("op", {}),
    "health.add_region": ("op", {"name": "west", "address": "https://west.example.com"}),
    "quality.keep_settings": ("op", {"name": "before-launch"}),
    "quality.seal": ("dana", {"label": "before launch"}),
    "capture.trail_settings": ("eve", {"values": {"retention_days": 20}}),
    "capture.forget_trail": ("eve", {"site": "example.com"}),
    "capture.clear_agent_searches": ("eve", {"everything": "yes"}),
    "sets.edit": ("dana", {"set": "Rest", "about": "Stops reading the guide"}),
    "sets.share": ("dana", {"set": "Rest", "shared": "yes"}),
    "sets.put_away": ("dana", {"set": "Rest"}),
    "sets.bring_back": ("dana", {"set": "Rest"}),
    "workplace.settings": ("op", {"values": {"direct_messages": False}}),
    "workplace.bind_channel": (
        "op",
        {"platform": "Slack", "channel_id": "C012", "label": "general", "sources": ["guide"]},
    ),
    "workplace.unbind_channel": ("op", {"channel": "general"}),
}


TRUST, ASKED = S + "pack_trust.", {"source": "temp~guide", "audience": "a", "requested_by": "kim"}
GRANT = {"id": "g1", "company": "Acme", "source": "temp~guide", "grant": "g1"}
LISTED = S + "served_grants.listing"
RUN = {"run_id": "r1"}
GTM = "pheasant_gtm."
COMPANY = {"company": "acme"}
FOUND = {GTM + "corrections.find": [("temp~guide", "acme/page.md")]}
FIELDS = GTM + "catalog_service.set_field_overrides"
CAP = "pheasant_capture."
SITES = {
    CAP + "browser_pages.groups": [
        {"source": "temp~guide", "sites": [{"site": "example.org", "job_id": "j1"}]}
    ]
}
CAPTURED = {
    CAP + "service.list_captures": {
        "captures": [{"title": "Pricing", "url": "https://x.org", "capture_id": "c1"}]
    }
}
OPERATED = GTM + "run_service.operation"
HELD = {S + "upkeep.describe": {"held": [{"id": "h1", "label": "old.pdf"}]}}
TASK = {"id": "t1", "task": "Friday digest", "version": 3, "state": "on"}
TASKS = {S + "schedules.listing": {"schedules": [TASK]}}
MINE = {
    S + "virtual_kbs.mine": [
        {
            "id": "both",
            "name": "Both",
            "origins": ["region"],
            "kind": "composed",
            "lifecycle": "active",
        }
    ]
}

WIRED: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "sources.pages": (
        "dana",
        {**SOURCE, "add": ["https://a.example.org/x"]},
        {S + "source_urls.edit_urls": {"added": ["x"], "removed": []}},
    ),
    "sources.recheck": (
        "dana",
        {**SOURCE, "pages": ["limits.md"], "when": "tonight"},
        {S + "sync_ledger.recheck": {}},
    ),
    "sources.past_pages": (
        "dana",
        {**SOURCE, "as_of": "2026-03-01"},
        {S + "web_history.add_past_pages": {"added": 2}},
    ),
    "sources.read_permissions": (
        "dana",
        SOURCE,
        {S + "team.permission_refresh": {"source": "temp~guide"}},
    ),
    "sources.to_configuration": ("op", SOURCE, {"desk:promote_source": {}}),
    "sources.attach": (
        "dana",
        {**SOURCE, "addresses": ["https://a.example.org"]},
        {S + "pack_attach.attach": {}},
    ),
    "sources.confirm_attached": ("dana", SOURCE, {S + "pack_attach.confirm": {}}),
    "sources.add_webset": (
        "dana",
        {"name": "suppliers", "webset": "ws_1"},
        {S + "exa_websets.link": {}},
    ),
    "documents.set_private": (
        "eve",
        {**SOURCE, "path": "limits.md", "private": True},
        {S + "private_visibility.set_visibility": {}},
    ),
    "stewards.decide": (
        "dana",
        {"steward": "kim", "decision": "confirm"},
        {
            S + "stewardship.decide": {},
            S + "stewardship.list_suggestions": {
                "suggestions": [{"id": "s1", "steward": "kim@example.com"}]
            },
        },
    ),
    "live.add": (
        "dana",
        {"name": "tickets", "address": "https://t.example.org/mcp"},
        {S + "live_sources.register": {"name": "tickets"}},
    ),
    "live.test": ("eve", SOURCE, {S + "live_sources.test": {"ok": True}}),
    "live.keep": ("dana", {**SOURCE, "item": "i1"}, {S + "live_sources.keep_item": {}}),
    "live.forget": ("dana", {**SOURCE, "item": "i1"}, {S + "live_sources.forget_item": {}}),
    "agents.add": (
        "dana",
        {"name": "helper", "address": "https://h.example.org"},
        {S + "a2a_sources.add": {}},
    ),
    "agents.review": (
        "dana",
        {**SOURCE, "decision": "approve"},
        {S + "a2a_sources.review": {}},
    ),
    "agents.ask": (
        "eve",
        {**SOURCE, "question": "What is new?"},
        {S + "a2a_sources.ask": {"answer": "Nothing."}},
    ),
    "agents.remove": ("dana", SOURCE, {S + "a2a_sources.remove": {}}),
    "agents.publish": ("dana", {"name": "Guide"}, {S + "a2a_publish.publish": {}}),
    "agents.unpublish": ("dana", {}, {S + "a2a_publish.unpublish": {}}),
    "guard.decide": (
        "op",
        {**SOURCE, "path": "limits.md", "decision": "release"},
        {S + "content_guard.resolve": {}},
    ),
    "guard.scan": ("op", SOURCE, {S + "content_guard.scan_indexed": {"scanned": 1}}),
    "drafts.start": (
        "dana",
        {"request": "A page on limits"},
        {S + "drafts.create": {"title": "Limits"}},
    ),
    "records.tidy": ("dana", {}, {"desk:consolidate": {}}),
    "records.synthesize": ("dana", {}, {"desk:synthesize": {"skipped": "off"}}),
    "records.decide": (
        "dana",
        {"record": "The limit", "decision": "accept"},
        {
            S + "proposals.accept": {},
            S + "proposals.list_proposals": {"candidates": [{"id": "p1", "text": "The limit"}]},
        },
    ),
    "gaps.decide": (
        "dana",
        {"gap": "refunds", "decision": "assign", "person": "kim@example.com"},
        {
            S + "gaps.update_gap": {},
            S + "gaps.list_gaps": {"gaps": [{"id": "g1", "question": "How do refunds work?"}]},
        },
    ),
    "conflicts.decide": (
        "dana",
        {"claim": "limit", "decision": "prefer", "side": "a"},
        {
            S + "conflicts.resolve": {},
            S + "conflicts.list_conflicts": {"conflicts": [{"id": "c1", "claim": "The limit"}]},
        },
    ),
    "corrections.decide": (
        "dana",
        {"correction": "forty", "decision": "undo"},
        {
            S + "corrections.undo": {},
            S + "corrections.listing": {"corrections": [{"id": "c1", "correct": "forty"}]},
        },
    ),
    "schedules.pause": ("eve", {"task": "digest"}, {S + "schedules.update": {}, **TASKS}),
    "schedules.resume": ("eve", {"task": "digest"}, {S + "schedules.update": {}, **TASKS}),
    "schedules.run": ("eve", {"task": "digest"}, {S + "schedules.run_now": {}, **TASKS}),
    "schedules.delete": ("eve", {"task": "digest"}, {S + "schedules.delete": {}, **TASKS}),
    "combined.remove": (
        "eve",
        {"combined": "both"},
        {S + "virtual_kbs.remove": {"name": "Both"}, **MINE},
    ),
    "packs.trust_signer": (
        "op",
        {"pack": "p1", "fingerprint": "ab:cd"},
        {TRUST + "trust_signer": {}},
    ),
    "packs.forget_signer": (
        "op",
        {"signer": "Acme"},
        {
            TRUST + "forget_signer": {},
            TRUST + "signers": {"signers": [{"publisher": "Acme", "fingerprint": "ab"}]},
        },
    ),
    "packs.decide": (
        "eve",
        {"request": "guide", "agree": "yes"},
        {
            S + "pack_approvals.decide": {},
            S + "pack_approvals.listing": {"to_decide": [ASKED]},
        },
    ),
    "packs.export": ("dana", {}, {S + "packs.start_export": {"job_id": "j1"}}),
    "packs.ask_owners": ("dana", {}, {S + "packs.ask_owners": {}}),
    "packs.delete_file": (
        "dana",
        {"file": "temp"},
        {
            S + "packs.delete": {},
            S + "packs.versions": {"packs": [{"name": "temp.pack", "digest": "d1"}]},
        },
    ),
    "packs.open": ("dana", {"pack": "p1"}, {S + "pack_open.open_pack": {"job_id": "j1"}}),
    "packs.version": ("dana", {"what": "update"}, {S + "pack_versions.act": {}}),
    "packs.updates": ("dana", {"updates": "auto"}, {S + "pack_versions.settings": {}}),
    "packs.publish": ("dana", {}, {S + "pack_versions.publish": {"job_id": "j1"}}),
    "packs.redact": (
        "dana",
        {**SOURCE, "documents": ["limits.md"]},
        {S + "pack_versions.redact": {}},
    ),
    "packs.new_key": ("op", {}, {S + "pack_keys.rotate": {}}),
    "serving.decide": (
        "eve",
        {"request": "guide", "agree": "yes"},
        {
            S + "served_grants.decide": {},
            S + "served_grants.requests": {"to_decide": [GRANT]},
        },
    ),
    "serving.limit": (
        "dana",
        {"company": "Acme", "per_minute": 10},
        {S + "served_grants.change": {}, LISTED: {"grants": [GRANT]}},
    ),
    "serving.end": (
        "dana",
        {"company": "Acme"},
        {S + "served_grants.end": {}, LISTED: {"grants": [GRANT]}},
    ),
    "serving.link": (
        "eve",
        {"name": "partner", "in_workspace_search": "no"},
        {S + "served_links.change": {}},
    ),
    "serving.leave": ("eve", {"name": "partner"}, {S + "served_links.leave": {}}),
    "settings.identity": ("op", {"description": "All of it"}, {"desk:update_identity": {}}),
    "settings.embeddings": ("op", {"values": {"enabled": True}}, {"desk:embeddings": {}}),
    "settings.rebuild_meaning": ("op", {}, {"desk:rebuild_vectors": {}}),
    "access.connect_organization": (
        "op",
        {"tenant": "0000"},
        {S + "access.connect_organization": {}},
    ),
    "access.disconnect_organization": (
        "op",
        {"tenant": "0000"},
        {S + "access.disconnect_organization": {}},
    ),
    "access.read_directory": ("op", {}, {"pheasant.security.idp.run_idp_sync": {}}),
    "connections.check": ("op", {"name": "drive"}, {S + "connections.check": {"ok": True}}),
    "connections.remove": ("op", {"name": "drive"}, {S + "connections.remove": {}}),
    "models.price": (
        "op",
        {"model": "gpt-6-luna", "input": "0.25", "output": 2},
        {S + "model_prices.update": {}},
    ),
    "models.embedding": ("op", {"model": "large"}, {S + "models.select_embedding": {}}),
    "models.sharing": ("op", {"policy": {"mode": "auto"}}, {S + "model_routing.save": {}}),
    "jobs.clear": ("dana", {"job": "j1"}, {"desk:clear_job": {}}),
    "health.bring_back": ("dana", {"item": "old"}, {S + "upkeep.restore": {}, **HELD}),
    "health.remove_held": ("op", {"item": "old"}, {S + "upkeep.remove": {}, **HELD}),
    "health.repair": (
        "op",
        {"repairs": ["r1"], "decision": "again"},
        {S + "upkeep.decide": {}},
    ),
    "health.ask_for_room": (
        "op",
        {"reason": "We are full", "what": "storage"},
        {S + "fleet.request_capacity": {}},
    ),
    "health.test_telemetry": (
        "op",
        {"destination": "otlp"},
        {S + "telemetry_status.test": {"status": "sent"}},
    ),
    "quality.measure": ("op", {}, {"desk:evaluate": {}}),
    "quality.delete_measurement": (
        "op",
        {"run": "r1"},
        {S + "job_history.delete_evaluation": {}},
    ),
    "quality.tune": ("op", {}, {"desk:tune": {}}),
    "quality.stop_tuning": ("op", {}, {"desk:stop_tuning": {}}),
    "quality.use_settings": ("op", {"bundle": "b1"}, {"desk:apply_bundle": {}}),
    "quality.earlier_settings": ("op", {}, {"desk:rollback_bundle": {}}),
    "quality.pin": ("op", {"names": ["title_weight"]}, {"desk:pin": {}}),
    "quality.delete_tuning": ("op", {"experiment": "e1"}, {"desk:delete_experiment": {}}),
    "capture.save_page": (
        "eve",
        {"address": "https://x.example.org"},
        {
            CAP + "service.capture": {},
            "pheasant.web.reader.PageReader.read": Page("https://x.example.org", "X", "Words", 0.0),
            S + "address_check._public": None,
        },
    ),
    "capture.page_privacy": (
        "eve",
        {"page": "Pricing", "private": "yes"},
        {CAP + "service.set_capture_private": {}, **CAPTURED},
    ),
    "capture.remove_page": (
        "eve",
        {"page": "Pricing"},
        {CAP + "service.delete_capture": {}, **CAPTURED},
    ),
    "capture.trail_noise": ("eve", {"event": "e1"}, {CAP + "trail.remove": {}}),
    "capture.set_pages_aside": ("dana", SOURCE, {CAP + "browser_pages.dismiss": {}}),
    "capture.ask_for_pages": ("dana", SOURCE, {CAP + "browser_pages.reopen": {}}),
    "capture.read_every_sync": (
        "eve",
        {"site": "example.org", "on": "yes"},
        {CAP + "rescue.set_every_sync": {}, **SITES},
    ),
    "capture.share_checked_page": (
        "eve",
        {"site": "example.org", "address": "https://example.org/a"},
        {CAP + "rescue.check_page": {}, **SITES},
    ),
    "capture.history_settings": (
        "eve",
        {"values": {"paused": True}},
        {CAP + "ai_history.settings.put": {}},
    ),
    "capture.keep_channels_apart": (
        "eve",
        {"suggestion": "s1"},
        {CAP + "ai_history.edits.keep_apart": {}},
    ),
    "capture.mark_line": (
        "eve",
        {"line": "l1", "mark": "wrong"},
        {CAP + "ai_history.marks.mark": {}},
    ),
    "capture.change_history": (
        "eve",
        {
            "kind": "channel",
            "item": "c1",
            "change": "rename",
            "revision": "2",
            "with_values": {"name": "billing"},
        },
        {CAP + "ai_history.edits.change": {}},
    ),
    "capture.undo_history_change": (
        "eve",
        {"change": "c1"},
        {CAP + "ai_history.edits.undo": {}},
    ),
    "capture.forget_history": (
        "eve",
        {"channel": "billing"},
        {CAP + "ai_history.forget.forget": {"lines": 12}},
    ),
    "capture.keep_import": (
        "eve",
        {"import_id": "i1"},
        {CAP + "ai_history.imports.keep_import": {}},
    ),
    "capture.discard_import": (
        "eve",
        {"import_id": "i1"},
        {CAP + "ai_history.imports.discard": {}},
    ),
    "gtm.add_company": (
        "dana",
        {"company": "Acme", "website": "acme.example.org"},
        {GTM + "collection_service.register": {}},
    ),
    "gtm.refresh_company": (
        "dana",
        COMPANY,
        {
            GTM + "catalog_service.refresh": {},
            GTM + "catalog_service.company": {"company": "Acme"},
            **FOUND,
        },
    ),
    "gtm.remove_company": (
        "dana",
        COMPANY,
        {
            GTM + "catalog_service.remove": {},
            GTM + "catalog_service.company": {"company": "Acme"},
            **FOUND,
        },
    ),
    "gtm.write_brief": ("dana", COMPANY, {GTM + "briefing.start": {"job_id": "j1"}, **FOUND}),
    "gtm.correct_field": (
        "dana",
        {**COMPANY, "field": "employees", "value": 1200},
        {FIELDS: {}, **FOUND},
    ),
    "gtm.clear_field": ("dana", {**COMPANY, "field": "employees"}, {FIELDS: {}, **FOUND}),
    "gtm.keep_field": ("dana", {**COMPANY, "field": "employees"}, {FIELDS: {}, **FOUND}),
    "gtm.stop_research": ("dana", SOURCE, {GTM + "catalog_service.stop": {}}),
    "gtm.read_catalog": ("dana", SOURCE, {GTM + "collection_service.refresh": {}}),
    "gtm.start_run": ("dana", {"website": "acme.example.org"}, {OPERATED: RUN}),
    "gtm.step_run": ("dana", {"run": "r1"}, {OPERATED: RUN}),
    "gtm.pause_run": ("dana", {"run": "r1", "paused": "yes"}, {OPERATED: RUN}),
    "workplace.unlink": (
        "eve",
        {"account": "slack"},
        {
            "pheasant_workplace.service.unlink": {"removed": True},
            "pheasant_workplace.service.list_links": {
                "links": [{"platform": "slack", "team_id": "T", "user_id": "U", "user_name": "eve"}]
            },
        },
    ),
    "workplace.messages": (
        "eve",
        {"platform": "slack", "off": "yes"},
        {"pheasant_workplace.service.set_delivery": {}},
    ),
}
FILM = {"document": "tour.mp4", "start": "1:02", "end": "1:40"}
TOLD = {"links": [], "dollars": 0.02, "needs_approval": False}
NOTED = {"link": {"notes": [{"id": "n1", "at_ms": 62_000, "text": "The price is shown"}]}}
WAITS = {"needs_approval": True, "waiting": "9 hours of video", "approval_dollars": 2.4}
MEDIA = {"addresses": ["https://a.example.org/tour.mp4"]}
WIRED |= {
    "media.add_links": (
        "dana",
        MEDIA,
        {S + "media_links.add": {"added": [1], "refused": []}, S + "media_links.check": TOLD},
    ),
    "media.remove_links": ("dana", MEDIA, {S + "media_links.remove": {"removed": [1]}}),
    "media.approve": (
        "op",
        {"most": 3},
        {S + "media_work.approve": {}, S + "media_work.status": WAITS},
    ),
    "media.retry": ("dana", {"document": "tour.mp4"}, {S + "media_work.retry": {}}),
    "media.mark_sponsor": ("dana", FILM, {S + "media_work.mark": {}}),
    "media.unmark_sponsor": ("dana", FILM, {S + "media_work.mark": {}}),
    "media.source": (
        "dana",
        {**SOURCE, "needs_speakers": True},
        {S + "media_work.choose": {}},
    ),
    "media.add_found": (
        "dana",
        MEDIA,
        {S + "media_links.take_found": {"added": [1]}, S + "media_links.check": TOLD},
    ),
    "media.dismiss_found": ("dana", MEDIA, {S + "media_links.take_found": {"urls": ["x"]}}),
    "media.note": (
        "dana",
        {"document": "tour.md", "start": "1:02", "text": "The price is shown"},
        {S + "media_links.note": {}},
    ),
    "media.drop_note": (
        "dana",
        {"document": "tour.md", "start": "1:02"},
        {S + "media_links.drop_note": {}, S + "media_view.record": NOTED},
    ),
    "media.google_notes": (
        "dana",
        {"document": "tour.md"},
        {S + "media_links.ask_google": {}},
    ),
}
ELSEWHERE = {
    "combined.add": "tests/test_agent_virtual_kbs.py",
    "combined.split": "tests/test_agent_virtual_kbs.py",
    "gtm.review_run": "test_a_review_of_a_run_is_checked_before_it_is_kept",
    "sets.save": "tests/test_action_sets.py",
}


def _run_all(region: dict[str, Any], cases: Any) -> dict[str, dict[str, Any]]:
    done, broken = {}, {}
    for do, step in cases:
        try:
            done[do] = step()
        except AssertionError as exc:
            broken[do] = str(exc)[:300]
        except Exception as exc:
            broken[do] = repr(exc)[:300]
    assert not broken, "\n".join(f"{do}: {why}" for do, why in broken.items())
    return done


def test_real_changes_go_from_words_to_a_card_to_the_press(region):
    rest = {"name": "Rest", "steps": [{"do": "pause_source", "source": "guide"}]}
    _call(region, "POST", "/agent/sets", "dana", rest)
    cases = [
        (do, lambda do=do, who=who, given=given: _do(region, who, do, **given))
        for do, (who, given) in REAL.items()
    ]
    done = _run_all(region, cases)
    assert all(told["done"] and told["says"] for told in done.values())


def test_every_other_action_calls_its_one_service_with_what_was_said(region, monkeypatch):
    desk = region["client"].app.state.services.desk

    def step(do: str, who: str, given: dict[str, Any], targets: dict[str, Any]) -> Any:
        with monkeypatch.context() as patch:
            doubles = []
            for target, answer in targets.items():
                if target.startswith("desk:"):
                    call = target.removeprefix("desk:")
                    double = create_autospec(desk.calls[call], return_value=answer)
                    patch.setitem(desk.calls, call, double)
                else:
                    double = _patched(patch, target, answer)
                doubles.append(double)
            if do == "jobs.clear":
                patch.setattr(desk.jobs, "list", lambda **_: [{"id": "j1", "title": "Export"}])
            told = _do(region, who, do, **given)
            assert doubles[0].called, "its service was never called"
            return told

    cases = [
        (do, lambda do=do, case=case: step(do, *case))
        for do, case in WIRED.items()
        if do.split(".")[0] not in ("gtm", "capture", "workplace") or do in offered()
    ]
    done = _run_all(region, cases)
    assert all(told["says"] for told in done.values())


def test_every_offered_action_is_tested():
    wiki = {name for name in offered() if name.startswith("wiki.")}
    assert set(offered()) - set(REAL) - set(WIRED) - set(ELSEWHERE) - wiki == set()


def test_no_action_runs_without_its_right_or_without_a_person(region):
    for do, action in agent_actions.every().items():
        place = {} if do in (words.CREATE, words.COPY, words.COMBINE) else {"knowledge_base": KB}
        body = {"action": {"do": do, **place}, "code": "x", "conversation_id": "none"}
        body["scope"] = "workspace"
        nobody = region["client"].post("/agent/actions", json=body)
        assert nobody.status_code == 401, do
        reader = region["client"].post("/agent/actions", json=body, headers=region["eve"])
        if action.right != "knowledge.use":
            assert reader.status_code == 403, (do, reader.text)
            assert reader.json()["code"] == "PERMISSION_DENIED"
        else:
            assert reader.status_code != 200, do


SHARING = "SELECT config_json::jsonb->'sharing' AS was FROM sources WHERE name='temp~guide'"
EXCLUDE = "SELECT config_json::jsonb->'exclude' AS was FROM sources WHERE name='temp~guide'"
PEOPLE = "SELECT email, role, kind FROM access_grants ORDER BY kind, email"
SETTING = (
    "SELECT section, data_json FROM region_settings WHERE data_json<>'{\"settings\": {}}' "
    "ORDER BY section"
)
TRAIL = (
    "SELECT settings_json::jsonb->'retention_days' AS was FROM trail_settings "
    "WHERE settings_json::jsonb->>'retention_days'<>'14'"
)
UNDONE = {
    "sources.edit": ("dana", {**SOURCE, "changes": {"exclude": ["old/**"]}}, EXCLUDE),
    "sources.sharing": ("dana", {**SOURCE, "serve": "no"}, SHARING),
    "settings.change": ("op", {"setting": "An approval waits", "value": "9"}, SETTING),
    "access.take": ("op", {"person": "eve@example.com"}, PEOPLE),
    "access.give": ("op", {"person": "new@example.com", "role": "Reader"}, PEOPLE),
    "access.lock_out": ("op", {"person": "mo@example.com"}, PEOPLE),
    "capture.trail_settings": ("eve", {"values": {"retention_days": 11}}, TRAIL),
}


@pytest.mark.parametrize("do", UNDONE)
def test_undo_puts_back_what_was_there(region, do):
    who, given, sql = UNDONE[do]
    was = _state(region, sql)
    done = _do(region, who, do, **given)
    assert done["can_undo"] and _state(region, sql) != was
    path = f"/agent/steps/{done['step']}/undo"
    assert _call(region, "POST", path, who)["says"]
    assert _state(region, sql) == was
    assert _call(region, "POST", path, who, status=409)["code"] == "CANNOT_UNDO"
