from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

SOURCE_ROOT = REPO_ROOT / "src" / "pheasant"

LAYERS: dict[str, int] = {
    "api": 3,
    "mcp_server": 3,
    "cli": 3,
    "cli_benchmarks": 3,
    "terminal": 3,
    "services": 2,
    "upkeep": 1,
    "assistant": 2,
    "readiness": 2,
    "assistant/catalog": 1,
    "assistant/providers": 1,
    "assistant/llm": 1,
    "assistant/credentials": 1,
    "assistant/decisions": 1,
    "assistant/systemone": 1,
    "assistant/reranking": 1,
    "a2a": 1,
    "search": 1,
    "drafts": 1,
    "extensions": 1,
    "graph": 1,
    "memory": 1,
    "artifacts": 1,
    "sync": 1,
    "schedule_rule": 1,
    "schedule_events": 1,
    "speech": 1,
    "media": 1,
    "web_sitemap": 1,
    "ingestion": 1,
    "evaluation": 1,
    "tuning": 1,
    "telemetry": 1,
    "security": 1,
    "connectors": 1,
    "federation": 1,
    "connections": 1,
    "web": 1,
    "outbound": 1,
    "sandbox": 1,
    "registry": 1,
    "deployment": 1,
    "config": 1,
    "persistence": 1,
    "packs": 1,
    "packs/connector": 1,
    "decision": 1,
    "analytics": 1,
    "capacity": 1,
    "evalset": 1,
    "git_auth": 1,
    "jobs": 1,
    "job_snapshots": 1,
    "job_publication": 1,
    "request_budget": 1,
    "stage_clock": 1,
    "cancel_scope": 1,
    "foundry": 1,
    "sharding": 1,
    "mcp_client": 1,
    "quickstart": 1,
    "setup_questions": 1,
    "setup_wizard": 1,
}

COMPOSITION_ROOTS = {
    "cli.py",
    "__main__.py",
    "evaluation/benchmark.py",
    "evaluation/public/region.py",
    "memory/benchmark.py",
    "artifacts/benchmark.py",
}


def _layer_of(relative: str) -> int | None:
    parts = relative.removesuffix(".py").split("/")
    for depth in range(len(parts), 0, -1):
        declared = LAYERS.get("/".join(parts[:depth]))
        if declared is not None:
            return declared
    return None


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("pheasant"):
                found.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("pheasant"):
                    found.add(alias.name)
    return found


def _module_files() -> list[Path]:
    return [p for p in sorted(SOURCE_ROOT.rglob("*.py")) if p.name != "__init__.py"]


def test_no_module_imports_a_layer_above_its_own() -> None:
    offenders: list[str] = []
    for path in _module_files():
        relative = path.relative_to(SOURCE_ROOT).as_posix()
        if relative in COMPOSITION_ROOTS:
            continue
        own = _layer_of(relative)
        if own is None:
            continue
        for imported in _imports(path):
            target = imported.removeprefix("pheasant.")
            other = _layer_of(target.replace(".", "/"))
            if other is not None and other > own:
                offenders.append(f"{relative} imports {imported}")
    assert not offenders, (
        "upward imports break the layering (transport → services → domain → persistence):\n  "
        + "\n  ".join(sorted(offenders))
        + "\nMove the shared thing down into the layer that both callers can reach."
    )


def test_the_service_layer_imports_no_transport() -> None:
    offenders: list[str] = []
    for path in sorted((SOURCE_ROOT / "services").rglob("*.py")):
        for imported in _imports(path):
            if imported.startswith(("pheasant.api", "pheasant.mcp_server", "pheasant.cli")):
                offenders.append(f"{path.name} imports {imported}")
    assert not offenders, offenders


@pytest.mark.parametrize("module", ["assistant/retrieval.py", "mcp_server/tools.py"])
def test_the_modules_that_reached_into_http_no_longer_do(module: str) -> None:
    imports = _imports(SOURCE_ROOT / module)
    assert not any(name.startswith("pheasant.api") for name in imports), (
        f"{module} still imports from the HTTP transport: "
        f"{sorted(n for n in imports if n.startswith('pheasant.api'))}"
    )


def test_every_package_declares_its_layer() -> None:
    packages = {
        path.relative_to(SOURCE_ROOT).parts[0].removesuffix(".py") for path in _module_files()
    }
    undeclared = sorted(packages - set(LAYERS))
    undeclared = [
        name for name in undeclared if name not in {"version", "targets", "testing", "__main__"}
    ]
    assert not undeclared, (
        f"these packages have no declared layer: {undeclared}. Add them to LAYERS — a package "
        "whose layer nobody stated is one the rule cannot check."
    )
