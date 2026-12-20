from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_graph_workspace_defaults_to_concentric_layout() -> None:
    source = (REPO_ROOT / "ui" / "src" / "state" / "session.tsx").read_text(encoding="utf-8")
    initial = re.search(r"const INITIAL: SessionState = \{(?P<body>.*?)\n\};", source, re.DOTALL)

    assert initial is not None
    assert re.search(r'^\s*layout: "concentric",$', initial.group("body"), re.MULTILINE)


EVALUATION_PAGE = REPO_ROOT / "ui" / "src" / "pages" / "EvaluationPage.tsx"
EVALUATION_PRIMITIVES = REPO_ROOT / "ui" / "src" / "evaluation" / "primitives.tsx"


def test_the_evaluation_page_is_routed_and_reachable() -> None:
    app = (REPO_ROOT / "ui" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert 'path="/evaluation"' in app
    assert "EvaluationPage" in app

    places = (REPO_ROOT / "ui" / "src" / "shell" / "places.ts").read_text(encoding="utf-8")
    assert 'to: "/evaluation"' not in places


def test_every_evaluation_client_method_points_at_a_real_endpoint() -> None:
    client = (REPO_ROOT / "ui" / "src" / "api" / "client.ts").read_text(encoding="utf-8")
    app = (REPO_ROOT / "src" / "pheasant" / "api" / "app.py").read_text(encoding="utf-8")

    referenced = set(re.findall(r"`(/evaluation/[a-z_]+)", client))
    assert referenced, "the client no longer calls any evaluation endpoint"
    for route in sorted(referenced):
        assert f'"{route}"' in app, f"{route} is called by the UI but not served by the API"


def test_the_page_polls_progress_only_while_a_batch_is_running() -> None:
    source = EVALUATION_PAGE.read_text(encoding="utf-8")
    assert "refetchInterval" in source
    assert 'query.state.data?.status === "running"' in source


def test_a_value_is_never_rendered_without_its_denominator() -> None:
    source = EVALUATION_PRIMITIVES.read_text(encoding="utf-8")
    assert "denominatorLabel" in source
    assert "eval-tile__denominator" in source
    styles = (REPO_ROOT / "ui" / "src" / "styles.css").read_text(encoding="utf-8")
    assert ".eval-tile__denominator" in styles


def test_an_unmeasured_metric_renders_as_a_gap_not_a_zero() -> None:
    source = EVALUATION_PRIMITIVES.read_text(encoding="utf-8")
    formatter = re.search(
        r"export function formatValue\([^)]*\)[^{]*\{(?P<body>.*?)\n\}", source, re.DOTALL
    )
    assert formatter is not None
    body = formatter.group("body")
    assert re.search(r'if \(entry\.value === null[^)]*\) return "—";', body)


def test_gates_are_rendered_apart_from_scores() -> None:
    source = EVALUATION_PAGE.read_text(encoding="utf-8")
    assert "eval-gates" in source
    assert "Hard gates" in source
    styles = (REPO_ROOT / "ui" / "src" / "styles.css").read_text(encoding="utf-8")
    assert ".eval-tiles {" in styles
    assert ".eval-gates {" in styles


def test_the_page_explains_an_interrupted_run_rather_than_spinning() -> None:
    source = EVALUATION_PAGE.read_text(encoding="utf-8")
    assert 'status.status === "interrupted"' in source
    assert "resumes from there" in source
    assert "attempts" in source


SHOT_DIR = REPO_ROOT / "docs" / "assets" / "ui"
SCREENSHOT_SCRIPT = REPO_ROOT / "scripts" / "screenshot_ui.py"


def test_every_referenced_screenshot_exists() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    doc = (REPO_ROOT / "docs" / "knowledge-effectiveness.md").read_text(encoding="utf-8")

    referenced = set(re.findall(r"docs/assets/ui/([\w.-]+\.png)", readme))
    referenced |= set(re.findall(r"\(assets/ui/([\w.-]+\.png)\)", doc))
    assert referenced, "nothing references a UI screenshot any more"

    missing = sorted(name for name in referenced if not (SHOT_DIR / name).exists())
    assert not missing, f"referenced but not checked in: {', '.join(missing)}"


def test_every_evaluation_screenshot_is_produced_by_the_script() -> None:
    script = SCREENSHOT_SCRIPT.read_text(encoding="utf-8")
    for name in sorted(SHOT_DIR.glob("evaluation*.png")):
        stem = name.stem
        assert stem in script, (
            f"{name.name} is checked in but scripts/screenshot_ui.py does not produce it — "
            "it will never be regenerated"
        )


def test_the_screenshot_script_drives_the_evaluation_page() -> None:
    script = SCREENSHOT_SCRIPT.read_text(encoding="utf-8")
    assert '"evaluation": "Retrieval quality"' in script
    assert "/evaluation/evidence" in script, "no proof is recorded, so every tile would be empty"
    assert "evaluation.run(" in script, "no batch is run, so there would be no report to show"
    assert "resolve an aggregate to the formula behind it" in script
