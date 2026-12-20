from __future__ import annotations

from pathlib import Path

import yaml

from pheasant.config.loader import config_hash, dump_config_yaml
from pheasant.config.schema import PheasantConfig

REPO = Path(__file__).resolve().parents[1]


def test_the_shipped_example_config_parses() -> None:
    data = yaml.safe_load((REPO / "pheasant.example.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert data["pheasant"]["name"]
    try:
        yaml.safe_load("storage:\n  max_state_size_gb: 10\n    keep_event_days: 30\n")
    except yaml.YAMLError:
        pass
    else:  # pragma: no cover - would mean the guard cannot bite
        raise AssertionError("the parser accepted a misindented mapping")


def test_the_dumper_round_trips_and_indents_its_sequences() -> None:
    payload = {"a": {"b": ["x:y", "z"], "c": 1}, "d": True}
    text = dump_config_yaml(payload)

    assert yaml.safe_load(text) == payload
    assert "  b:\n    - x:y\n" in text, text


def test_a_url_in_a_list_stays_a_string(tmp_path: Path) -> None:
    payload = {"server": {"api": {"cors_origins": ["http://localhost:5173"]}}}
    assert yaml.safe_load(dump_config_yaml(payload)) == payload


def test_a_connector_plugin_source_can_be_hashed_and_written(tmp_path: Path) -> None:
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "plugins",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "sources": [{"name": "wiki", "type": "notion", "path": str(tmp_path)}],
        }
    )

    source_type = config.sources[0].type
    assert isinstance(source_type, str) and type(source_type) is not str, (
        "this test is only meaningful while plugin types are a str subclass"
    )

    payload = config.model_dump(mode="json")
    assert type(payload["sources"][0]["type"]) is str
    assert yaml.safe_load(dump_config_yaml(payload))["sources"][0]["type"] == "notion"
    assert len(config_hash(config)) == 64
