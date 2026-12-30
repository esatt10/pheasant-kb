# ruff: noqa: F811
from __future__ import annotations

import json
from typing import Any

import pytest

from pheasant.terminal import sets, wire
from tests.test_terminal_commands import alone, region, run, served  # noqa: F401

pytest.importorskip("mcp")
pytestmark = pytest.mark.module_database
STEPS = [
    {"do": "pause_source", "source": "{source}"},
    {"do": "resume_source", "source": "{source}", "after": [1]},
]


@pytest.fixture
def kept(region, capsys):
    code, out, err = run(
        capsys, "sets", "save", "Nap", "--steps", json.dumps(STEPS), "--about", "Pause and go on"
    )
    assert code == 0, err
    yield region
    run(capsys, "sets", "put-away", "nap")


def test_cli_1_a_set_is_kept_listed_changed_and_put_away(kept, capsys):
    code, out, _ = run(capsys, "sets")
    assert code == 0 and "nap" in out and "needs --source" in out and "ready" in out
    code, out, _ = run(capsys, "sets", "show", "nap")
    assert "1. Stop reading a source again by itself: source the open source" in out
    assert "after 1" in out
    code, out, _ = run(capsys, "sets", "edit", "nap", "--about", "A short rest", "--json")
    assert code == 0 and json.loads(out)["version"] == 2
    code, _, err = run(capsys, "sets", "edit", "nap")
    assert code == wire.USAGE and "say what to change" in err
    code, out, _ = run(capsys, "sets", "share", "nap", "--kb", "harbor", "--field", "shared_with")
    assert (code, out.strip()) == (0, "harbor")
    assert run(capsys, "sets", "share", "nap", "--private")[0] == 0
    assert run(capsys, "sets", "put-away", "nap")[0] == 0
    assert run(capsys, "sets", "show", "nap")[0] == wire.REFUSED
    assert run(capsys, "sets", "bring-back", "nap")[0] == 0


def test_cli_1_a_set_runs_to_its_end_from_a_page_or_a_value(kept, capsys):
    for given in (("--page", "sources/source/files"), ("--source", "files")):
        code, out, err = run(
            capsys, "sets", "run", "nap", *given, "--kb", "harbor", "--yes", "--timeout", "40"
        )
        assert code == 0, (out, err)
        assert "[ok] 1. Pause syncing files" in out and "[ok] 2." in out


def test_cli_1_it_waits_with_a_link_and_leaves_with_its_own_code(kept, capsys):
    said = ("sets", "run", "nap", "--source", "files", "--kb", "harbor")
    code, out, err = run(capsys, *said, "--no-wait")
    assert code == wire.LATER and "Waits for you: " in err and "Pause syncing files" in out
    list_id = err.split("sets follow ")[1].split()[0]
    assert run(capsys, "sets", "stop", list_id)[0] == 0
    assert run(capsys, "sets", "follow", list_id, "--timeout", "5")[0] != 0


def test_cli_1_a_step_that_cannot_run_ends_with_an_error_code(kept, capsys):
    code, out, err = run(capsys, "sets", "run", "nap", "--source", "nowhere", "--kb", "harbor")
    assert code == wire.REFUSED and "nowhere" in out + err
    code, _, err = run(capsys, "sets", "run", "nap", "--kb", "harbor")
    assert code == wire.REFUSED and "Say which source" in err
    code, _, err = run(capsys, "sets", "run", "nap", "--moon", "x", "--kb", "harbor")
    assert code == wire.REFUSED and "no blank called moon" in err
    assert run(capsys, "sets", "show", "nothing")[0] == wire.REFUSED


def test_perm_1_a_key_that_may_only_read_cannot_run_or_be_signed_out(kept, capsys, monkeypatch):
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "reader-test-token")
    code, out, _ = run(
        capsys, "sets", "run", "read-failed-again", "--kb", "harbor", "--timeout", "5"
    )
    assert code == wire.REFUSED
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "wrong")
    assert run(capsys, "sets")[0] == wire.SIGN_IN


@pytest.mark.parametrize(
    ("states", "state", "code"),
    (
        (["done", "done"], "done", wire.OK),
        (["done", "failed"], "ended", wire.REFUSED),
        (["done", "unsure"], "ended", wire.REFUSED),
        (["done", "ready"], "stopped", wire.REFUSED),
        (["done", "ready"], "waiting", wire.LATER),
        (["done", "running"], "working", wire.LATER),
    ),
)
def test_cli_1_the_exit_code_says_how_it_ended(states, state, code, capsys):
    steps: list[dict[str, Any]] = [
        {"n": n, "title": f"Step {n}", "state": one, "rows": [], "warnings": []}
        for n, one in enumerate(states, 1)
    ]
    given = sets._parser().parse_args(["follow", "ls_1"])
    assert sets._ended({"id": "ls_1", "state": state, "steps": steps}, given) == code
    assert "Step 1" in capsys.readouterr().out
