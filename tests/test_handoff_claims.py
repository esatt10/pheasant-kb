from __future__ import annotations

import re

import pytest

from pheasant.deployment.roles import POLICIES, Role
from tests.conftest import REPO_ROOT

HANDOFF = REPO_ROOT / "CLAUDE.md"
TESTS = REPO_ROOT / "tests"


@pytest.fixture(scope="module")
def handoff() -> str:
    return HANDOFF.read_text(encoding="utf-8")


def test_the_documented_roles_are_the_roles_that_exist(handoff: str) -> None:
    line = next(
        (row for row in handoff.splitlines() if row.startswith("pheasant serve --role ")),
        None,
    )
    assert line, "CLAUDE.md no longer documents `pheasant serve --role`"

    documented = set(line.split("--role ", 1)[1].split()[0].split("|"))
    assert documented == {role.value for role in Role}, (
        f"CLAUDE.md documents roles {sorted(documented)}; the code defines "
        f"{sorted(role.value for role in Role)}. A tier missing from the hand-off is a tier "
        "nobody planning a fleet from it knows about."
    )


def test_every_role_the_code_defines_has_a_policy() -> None:
    assert set(POLICIES) == set(Role)


def test_the_test_module_count_is_current(handoff: str) -> None:
    claimed = re.search(r"←\s*(\d+)\s*pytest modules", handoff)
    assert claimed, "CLAUDE.md no longer states a test-module count"
    actual = len(list(TESTS.glob("test_*.py")))
    assert int(claimed.group(1)) == actual, (
        f"CLAUDE.md says {claimed.group(1)} pytest modules; there are {actual}."
    )


def test_the_repository_layout_names_modules_that_exist(handoff: str) -> None:
    block = handoff.split("```", 2)[1]
    named = {
        match.group(1)
        for match in re.finditer(r"([a-z_]+(?:/[a-z_]+)*\.py)\b", block)
        if not match.group(1).startswith(("docker", "mkdocs"))
    }
    missing = sorted(
        name
        for name in named
        if not (REPO_ROOT / "src" / "pheasant" / name).exists()
        and not (REPO_ROOT / name).exists()
        and not list(REPO_ROOT.rglob(name))
    )
    assert not missing, f"CLAUDE.md's layout names files that do not exist: {missing}"


def test_the_scale_axes_name_metrics_the_code_publishes(handoff: str) -> None:
    from pheasant.telemetry import metrics

    metrics.register_default_metrics("test")
    published = set(metrics.REGISTRY._metrics)  # noqa: SLF001 - the registry is the source

    referenced = set(re.findall(r"`(pheasant_[a-z_]+)`", handoff))
    assert referenced, "CLAUDE.md names no metrics at all"
    missing = sorted(name for name in referenced if name not in published)
    assert not missing, (
        f"CLAUDE.md names metrics that nothing registers: {missing}. A scaling policy "
        "pointed at one of these would read zero forever."
    )
