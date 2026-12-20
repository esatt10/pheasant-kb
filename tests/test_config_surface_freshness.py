from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from pheasant.api.app import LIVE_APPLICABLE_SECTIONS, RETRIEVAL_FIELD_HELP
from pheasant.config.schema import PheasantConfig, RetrievalSettings
from pheasant.setup_wizard import build_sections, schema_default

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIGURATION_DOC = REPO_ROOT / "docs" / "configuration.md"

WIZARD_EXEMPT = {
    "sources": "collected interactively, not a settings block",
}


def _top_level_sections() -> list[str]:
    return [field.name for field in dataclasses.fields(PheasantConfig)]


def test_every_config_section_is_reachable_from_pheasant_setup() -> None:
    covered: set[str] = set()
    for section in build_sections():
        covered.update(section.covers)
        for question in section.questions:
            if not question.key.startswith("__"):
                covered.add(question.key.split(".")[0])

    missing = [
        name for name in _top_level_sections() if name not in covered and name not in WIZARD_EXEMPT
    ]
    assert not missing, (
        "These config sections are not reachable from `pheasant setup`: "
        f"{', '.join(missing)}. Add a Section (or a Question) covering each in "
        "src/pheasant/setup_wizard.py, or add it to WIZARD_EXEMPT here with the "
        "reason it is deliberately not asked about."
    )


def test_every_config_section_is_documented() -> None:
    text = CONFIGURATION_DOC.read_text(encoding="utf-8")
    missing = [name for name in _top_level_sections() if name not in text]
    assert not missing, (
        f"docs/configuration.md does not mention these config sections: "
        f"{', '.join(missing)}. Document each one there."
    )


def test_every_wizard_question_points_at_a_live_schema_field() -> None:
    for section in build_sections():
        for question in section.questions:
            if question.key.startswith("__"):
                continue
            schema_default(question.key)


def test_every_live_editable_section_is_a_real_config_field() -> None:
    fields = set(_top_level_sections())
    unknown = [name for name in LIVE_APPLICABLE_SECTIONS if name not in fields]
    assert not unknown, f"LIVE_APPLICABLE_SECTIONS names non-existent sections: {unknown}"


def test_every_config_section_declares_whether_it_applies_live() -> None:
    missing = [
        name
        for name in _top_level_sections()
        if name not in LIVE_APPLICABLE_SECTIONS and name != "sources"
    ]
    assert not missing, (
        f"These sections have no entry in LIVE_APPLICABLE_SECTIONS: {', '.join(missing)}. "
        "Add one saying whether the running process can pick the change up."
    )


def test_every_retrieval_knob_has_help_text() -> None:
    fields = {field.name for field in dataclasses.fields(RetrievalSettings)}
    missing = fields - set(RETRIEVAL_FIELD_HELP)
    assert not missing, (
        f"RETRIEVAL_FIELD_HELP is missing: {', '.join(sorted(missing))}. "
        "Add one line per knob in src/pheasant/api/app.py."
    )


@pytest.mark.parametrize("extra", ["mcp", "vector", "agent", "wasm", "dev", "analytics", "otel"])
def test_documented_extras_still_exist(extra: str) -> None:
    import tomllib

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert extra in data["project"]["optional-dependencies"]
