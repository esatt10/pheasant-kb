from __future__ import annotations

import pytest

from tests.conftest import REPO_ROOT

SOURCE_ROOT = REPO_ROOT / "src" / "pheasant"

THRESHOLD = 800

CEILINGS: dict[str, int] = {
    "api/app.py": 4750,
    "assistant/retrieval.py": 1350,
    "assistant/workflows/agentic.py": 1400,
    "cli.py": 2850,
    "config/schema.py": 1100,
    "evaluation/metrics.py": 1150,
    "evaluation/runner.py": 1150,
    "graph/enrichment.py": 900,
    "mcp_server/descriptions.py": 1800,
    "mcp_server/server.py": 1000,
    "mcp_server/tools.py": 1600,
    "persistence/schema.py": 1250,
    "persistence/state_store.py": 1250,
    "search/vector_store.py": 1050,
    "setup_wizard.py": 2150,
    "sync/engine.py": 2350,
    "telemetry/interactions.py": 900,
    "tuning/runner.py": 1150,
}


def _line_counts() -> dict[str, int]:
    return {
        path.relative_to(SOURCE_ROOT).as_posix(): len(path.read_text(encoding="utf-8").splitlines())
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
    }


def test_no_new_module_is_born_oversized() -> None:
    offenders = {
        name: count
        for name, count in _line_counts().items()
        if count > THRESHOLD and name not in CEILINGS
    }
    assert not offenders, (
        f"new modules over {THRESHOLD} lines: {offenders}. Split it, or — if it genuinely "
        "belongs as one unit — add it to CEILINGS with a note saying why, so the exception "
        "is a reviewed line rather than a silent one."
    )


@pytest.mark.parametrize("name", sorted(CEILINGS))
def test_an_oversized_module_does_not_grow(name: str) -> None:
    counts = _line_counts()
    if name not in counts:
        pytest.skip(f"{name} no longer exists — remove it from CEILINGS")
    ceiling = CEILINGS[name]
    assert counts[name] <= ceiling, (
        f"{name} is {counts[name]} lines, over its {ceiling}-line ceiling. Take something "
        "out, split the file, or raise the ceiling deliberately — a 5,000-line module "
        "cannot be reviewed as a unit, and a diff cannot show you that the block you just "
        "wrote already exists 2,000 lines up."
    )


def test_the_ceilings_are_not_far_above_reality() -> None:
    counts = _line_counts()
    slack = {
        name: ceiling - counts[name]
        for name, ceiling in CEILINGS.items()
        if name in counts and ceiling - counts[name] > 400
    }
    assert not slack, (
        f"these ceilings have drifted far above their modules: {slack}. Lower them — the "
        "ratchet is only as tight as its loosest entry."
    )


def test_the_headline_module_is_tracked() -> None:
    assert "api/app.py" in CEILINGS
