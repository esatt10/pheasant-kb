from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from pheasant.config.schema import PheasantConfig
from pheasant.deployment import compatibility
from pheasant.persistence import pg_driver
from tests.conftest import nats_url

ROOT = Path(__file__).resolve().parents[1]


class Answer:
    def __init__(self, *values: Any) -> None:
        self.rows = [values]


class Switchboard:
    def __init__(self) -> None:
        self.setting = ""

    def open(self, *_args: Any, **_options: Any) -> Any:
        return Pooled(self)


class Pooled:
    def __init__(self, board: Switchboard) -> None:
        self.board = board

    def execute(self, sql: str, params: tuple = ()) -> Answer:
        if "set_config" in sql:
            self.board.setting = params[0]
        return Answer(self.board.setting, 7)

    def close(self) -> None:
        return


class Moving:
    turn = 0

    def __init__(self, *_args: Any, **_options: Any) -> None:
        self.mark = ""

    def execute(self, sql: str, params: tuple = ()) -> Answer:
        Moving.turn += 1
        if "set_config" in sql:
            self.mark = params[0]
        return Answer(self.mark, Moving.turn)

    def close(self) -> None:
        return


def _config(**storage: Any) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {"name": "kb", "defaults": "standalone"},
            "storage": {"lexical_index": "pg_textsearch", **storage},
            "sync": {"queue": {"enabled": True, "backend": "nats", "nats_servers": [nats_url()]}},
        }
    )


def test_this_database_and_broker_are_reported(monkeypatch) -> None:
    report = compatibility.report(_config())
    found = {(one["area"], one["name"]): one for one in report["findings"]}
    assert report["status"] in {"ok", "warn"}, report
    assert found[("postgres", "version")]["status"] == "ok"
    assert found[("postgres", "pg_textsearch")]["status"] == "ok"
    assert found[("postgres", "session")]["status"] == "ok"
    assert found[("nats", "jetstream")]["status"] == "ok"
    assert "password" not in json.dumps(report).lower()


def test_a_login_that_can_change_tables_is_not_a_runtime_login() -> None:
    dsn = os.environ["PHEASANT_DATABASE_URL"]
    found = {one.name: one for one in compatibility.postgres(_config(manage_schema=False), dsn)}
    assert found["login"].status == "fail"


@pytest.mark.parametrize(
    ("opened", "said"),
    [(Switchboard().open, "reached another"), (Moving, "moved between")],
)
def test_transaction_pooling_is_told_apart(opened, said) -> None:
    found = compatibility.session_kept("ignored", opened)
    assert found.status == "fail" and said in found.found


def test_what_cannot_be_reached_fails_and_says_so() -> None:
    assert compatibility.nats(["nats://127.0.0.1:9"])[0].status == "fail"
    dsn = "postgresql://pheasant:test@127.0.0.1:9/pheasant"
    assert {one.status for one in compatibility.postgres(_config(), dsn)} == {"fail"}
    with pytest.raises(pg_driver.Error):
        pg_driver.connect(dsn)


def test_the_published_matrix_lists_only_what_ci_and_the_shipped_stack_run() -> None:
    text = (ROOT / "docs/compatibility.md").read_text(encoding="utf-8")
    for version in (
        *compatibility.POSTGRES_TESTED,
        *compatibility.TEXTSEARCH_TESTED,
        *compatibility.NATS_TESTED,
    ):
        assert version in text
    tag = (ROOT / "deploy/postgres/TAG").read_text(encoding="utf-8").strip()
    postgres, textsearch = re.match(r"([\d.]+)-pgts([\d.]+)-", tag).groups()  # type: ignore[union-attr]
    assert compatibility._tested(postgres, compatibility.POSTGRES_TESTED) == "ok"
    assert compatibility._tested(textsearch, compatibility.TEXTSEARCH_TESTED) == "ok"
    services = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]
    broker = services["nats"]["image"].split(":")[1].removesuffix("-alpine")
    assert broker in compatibility.NATS_TESTED
