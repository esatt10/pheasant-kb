from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.persistence.state_store import StateStore
from pheasant.upkeep import preview, registry, rules
from tests.test_region_status import _config


def _tables(state: object) -> set[str]:
    return {
        str(row["name"])
        for row in state.rows(
            "SELECT relname AS name FROM pg_class WHERE relkind IN ('r','p') "
            "AND NOT relispartition AND relnamespace=current_schema()::regnamespace"
        )
    }


def test_every_table_names_an_owner_a_kind_and_a_rule(tmp_path: Path) -> None:
    app = create_app(_config(tmp_path))
    held = _tables(app.state.state)
    declared = registry.tables()
    missing = sorted(held - set(declared))
    assert not missing, f"add these to pheasant.upkeep.registry: {missing}"
    for name, kept in declared.items():
        assert kept.owner and kept.rule and kept.kind in registry.KINDS, name


def test_no_declared_table_is_only_a_name(tmp_path: Path) -> None:
    app = create_app(_config(tmp_path))
    held = _tables(app.state.state)
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for base in ("src", "extensions")
        for path in Path(base).rglob("*.py")
        if path.name not in ("registry.py", "upkeep.py")
    )
    stale = [
        name
        for name in set(registry.tables()) - held
        if not re.search(rf"CREATE TABLE IF NOT EXISTS {name}\b", source)
    ]
    assert not stale, stale


@pytest.mark.parametrize("kind", [registry.PERSON, registry.PROTECTED, registry.DERIVED])
def test_upkeep_refuses_every_kind_that_is_not_its_own(tmp_path: Path, kind: str) -> None:
    config = _config(tmp_path)
    state = StateStore.from_config(config)
    names = [name for name, kept in registry.tables().items() if kept.kind == kind]
    assert names
    env = rules.Env(config, state, datetime.now(UTC))
    for name in names:
        with pytest.raises(rules.RefusedError):
            rules.delete_rows(state, name, "1=1", (), 1)
        rule = rules.aged(registry.AgedRows("x", "x", "x", name, "1=1", lambda env: ()))
        with pytest.raises(rules.RefusedError):
            rule.count(env)


def test_audit_usage_and_feedback_are_protected() -> None:
    for name in ("audit_events", "usage_daily", "answer_feedback"):
        assert registry.tables()[name].kind == registry.PROTECTED


def test_an_installed_extension_declares_all_it_stores() -> None:
    declared = registry.extension_upkeep()
    for name in ("capture", "gtm", "workplace"):
        if name not in declared:
            pytest.skip(f"the {name} extension is not installed")
        source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in Path(f"extensions/{name}/src").rglob("*.py")
        )
        made = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", source))
        assert made <= set(declared[name].tables), made - set(declared[name].tables)


def test_a_failing_extension_rule_is_skipped_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> list:
        raise RuntimeError("the extension is broken")

    monkeypatch.setattr(
        registry, "extension_upkeep", lambda: {"bad": registry.ExtensionUpkeep(rules=broken)}
    )
    config = _config(tmp_path)
    env = rules.Env(config, StateStore.from_config(config), datetime.now(UTC))
    found = preview.build(env)
    assert [problem["id"] for problem in found["problems"]] == ["bad"]


def test_an_extension_that_cannot_name_its_images_keeps_them_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(state: object) -> set[str]:
        raise RuntimeError("no answer")

    monkeypatch.setattr(
        registry,
        "extension_upkeep",
        lambda: {"bad": registry.ExtensionUpkeep(media_in_use=broken)},
    )
    config = _config(tmp_path)
    state = SimpleNamespace(rows=lambda sql, params=(): [{"sha256": "a" * 64}])
    root = Path(config.pheasant.state_path) / "media"
    (root / "bb").mkdir(parents=True)
    (root / "bb" / ("b" * 64 + ".png")).write_bytes(b"x")
    env = rules.Env(config, state, datetime.now(UTC))
    assert rules.unused_media(env, root, {}) == {}
    assert "bad" in env.skipped["media"]


def test_the_config_section_has_a_home() -> None:
    assert PheasantConfig().upkeep.hold_days == 14
