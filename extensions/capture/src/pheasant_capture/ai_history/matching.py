from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Any

from pheasant_capture.ai_history import model
from pheasant_capture.ai_history.model import Batch, Conversation
from pheasant_capture.ai_history.store import Row, rows

FAMILIES = (
    ("claude", "claude-code", "cowork"),
    ("chatgpt", "codex"),
    ("gemini", "antigravity", "gemini-cli"),
)
CLOSE = 2 * 86400.0
HALF = 0.5


def family(product: str) -> tuple[str, ...]:
    return next((f for f in FAMILIES if product in f), (product,))


def said_digest(match_hash: str) -> str:
    return model.digest("said", match_hash)


def _spoken(talk: Conversation) -> list[Any]:
    return [
        t
        for t in sorted(talk.turns, key=lambda t: t.at)
        if t.voice in ("you", "assistant") and not t.aside
    ]


def _in(state: Any, sql: str, column: str, values: Iterable[str], *before: Any) -> list[Row]:
    found: list[Row] = []
    given = list(dict.fromkeys(values))
    for at in range(0, len(given), 5000):
        clause, params = state.dialect.in_clause(column, given[at : at + 5000])
        found += rows(state, sql.replace("{in}", clause), (*before, *params))
    return found


class Matcher:
    def __init__(self, state: Any, principal: str, batch: Batch, mask: Any) -> None:
        self.state = state
        self.principal = principal
        self.batch = batch
        self.mask = mask
        self.joined = 0
        self.forgotten: list[str] = []

    def hash(self, turn: Any) -> str:
        return model.match_hash(self.principal, turn.voice, self.mask(turn.text))

    def run(self) -> None:
        talks = list(self.batch.conversations.values())
        ids = {
            t.native_id: model.conversation_id(self.principal, self.batch.product, t.native_id)
            for t in talks
        }
        held = {
            str(r["conversation_id"])
            for r in _in(
                self.state,
                "SELECT conversation_id FROM ai_conversations WHERE {in}",
                "conversation_id",
                ids.values(),
            )
        }
        new = [t for t in talks if ids[t.native_id] not in held and t.turns]
        spoken = {t.native_id: [(turn, self.hash(turn)) for turn in _spoken(t)] for t in new}
        hashes = {h for found in spoken.values() for _t, h in found}
        gone = {
            str(r["digest"])
            for r in _in(
                self.state,
                "SELECT digest FROM ai_forgotten WHERE principal=? AND kind='said' AND {in}",
                "digest",
                (said_digest(h) for h in hashes),
                self.principal,
            )
        }
        places: dict[str, list[Row]] = {}
        for row in _in(
            self.state,
            "SELECT t.match_hash, t.conversation_id, t.at, c.product FROM ai_turns t"
            " JOIN ai_conversations c USING(conversation_id) WHERE t.principal=? AND {in}",
            "t.match_hash",
            hashes,
            self.principal,
        ):
            places.setdefault(str(row["match_hash"]), []).append(row)
        taken: set[str] = set()
        for talk in sorted(new, key=lambda t: -len(t.turns)):
            found = spoken[talk.native_id]
            if gone and self._was_forgotten(found, gone):
                self.forgotten.append(talk.native_id)
                continue
            best = self._best(found, places, taken)
            if best:
                taken.add(best)
                self._align(talk, found, best)
        for native in self.forgotten:
            del self.batch.conversations[native]

    def _was_forgotten(self, found: list[tuple[Any, str]], gone: set[str]) -> bool:
        hits = sum(said_digest(h) in gone for _t, h in found)
        return hits >= 2 and hits >= HALF * len(found)

    def _best(
        self, found: list[tuple[Any, str]], places: dict[str, list[Row]], taken: set[str]
    ) -> str | None:
        kin = family(self.batch.product)
        votes: Counter[str] = Counter()
        for turn, said in found:
            near = {
                str(r["conversation_id"])
                for r in places.get(said, ())
                if r["product"] in kin and abs(float(r["at"]) - turn.at) <= CLOSE
            }
            votes.update(near - taken)
        if not votes:
            return None
        best, count = votes.most_common(1)[0]
        tied = [c for c, n in votes.items() if n == count]
        enough = count >= 2 and count >= HALF * len(found)
        return best if enough and len(tied) == 1 else None

    def _align(self, talk: Conversation, found: list[tuple[Any, str]], held: str) -> None:
        theirs = rows(
            self.state,
            "SELECT turn_id, match_hash, exchange_key FROM ai_turns WHERE conversation_id=?"
            " AND voice IN ('you', 'assistant') ORDER BY at, seq",
            (held,),
        )
        pairs = SequenceMatcher(
            None, [h for _t, h in found], [str(r["match_hash"]) for r in theirs], autojunk=False
        ).get_matching_blocks()
        keys: dict[str, str] = {}
        for block in pairs:
            for step in range(block.size):
                turn = found[block.a + step][0]
                row = theirs[block.b + step]
                talk.known[turn.key] = str(row["turn_id"])
                keys.setdefault(turn.exchange, str(row["exchange_key"]))
        talk.same_as = held
        talk.turns = [replace(t, exchange=keys.get(t.exchange, t.exchange)) for t in talk.turns]
        talk.calls = [replace(c, exchange=keys.get(c.exchange, c.exchange)) for c in talk.calls]
        self.joined += 1
