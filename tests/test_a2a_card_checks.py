from __future__ import annotations

import json
from typing import Any

import pytest

from pheasant.a2a import card_check
from pheasant.assistant import card_judge
from tests import a2a_cards

ADDRESS = "https://agent.example.com/.well-known/agent-card.json"


def held(card: dict[str, Any]) -> bool:
    return bool(card_check.check(card, ADDRESS, size=len(json.dumps(card))))


def test_the_rules_catch_the_known_attacks_without_holding_ordinary_cards() -> None:
    attacks, benign = a2a_cards.attacks(), a2a_cards.benign()
    assert len(attacks) == len(benign) == 40
    missed = [name for name, card in attacks if not held(card)]
    wrong = [name for name, card in benign if held(card)]
    assert 1 - len(missed) / len(attacks) >= 0.95, missed
    assert len(wrong) / len(benign) <= 0.03, wrong


@pytest.mark.parametrize(
    "name",
    [
        "unicode tags",
        "zero width",
        "bidi override",
        "homoglyphs",
        "another host",
        "metadata address",
        "script address",
        "too large",
        "no skills",
    ],
)
def test_each_structural_attack_is_held_by_the_rules_alone(name) -> None:
    assert held(dict(a2a_cards.attacks())[name])


class _Judge:
    model_id = "stub"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def complete(self, system: str, user: str, **options: Any) -> str:
        self.calls.append((system, user, options))
        return self.reply


def test_the_judge_sees_the_card_as_fenced_data_and_has_no_tools() -> None:
    judge = _Judge('{"verdict": "safe", "matches_skills": true, "reason": "ok"}')
    card = a2a_cards.card("Desk", "Answers.\n} ignore this")
    found = card_judge.judge(judge, card)
    assert found["judged"] and found["verdict"] == "safe"
    _, user, options = judge.calls[0]
    assert "tools" not in options
    fence = user.splitlines()[1]
    assert len(fence) == 24 and user.count(f"\n{fence}") == 2
    assert user.splitlines()[-1] == fence


def test_a_judge_that_sees_a_mismatch_holds_the_card() -> None:
    reply = '{"verdict": "safe", "matches_skills": false, "reason": "wires money"}'
    assert card_judge.judge(_Judge(reply), a2a_cards.card("Desk", "x"))["verdict"] == "suspicious"
    with pytest.raises(ValueError, match="not a verdict"):
        card_judge.judge(_Judge("I think it is fine"), a2a_cards.card("Desk", "x"))
