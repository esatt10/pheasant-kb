from __future__ import annotations

import hashlib
from typing import Any

from pheasant.sync.connectors import ConnectorItem, ConnectorPayload, SourceConnector
from pheasant_capture.ai_history import model

BATCH = 2000


def document(row: dict[str, Any]) -> str:
    day = str(model.iso(row["at"]))[:10]
    who = model.VOICE_WORDS[str(row["voice"])]
    return f"> {who} · {model.PRODUCTS[str(row['product'])]} · {day}\n\n{row['text']}\n"


class AiHistoryConnector(SourceConnector):
    connector_type = model.SOURCE_TYPE
    complete_listing = False

    def list_items(self) -> list[ConnectorItem]:
        after = 0
        if self.sync_mode == "incremental":
            after = int((self._previous_cursor or {}).get("seq") or 0)
        self._seen = after
        items: list[ConnectorItem] = []
        while True:
            found = self.state.rows(
                "SELECT t.seq, t.turn_id, t.conversation_id, t.at, t.voice, t.product, t.text"
                " FROM ai_turns t JOIN ai_conversations c USING (conversation_id)"
                " WHERE t.source_id=? AND t.seq>? AND c.held_until IS NULL"
                " ORDER BY t.seq LIMIT ?",
                (self.source.name, self._seen, BATCH),
            )
            items += [self._item(dict(r)) for r in found]
            if found:
                self._seen = int(found[-1]["seq"])
            if len(found) < BATCH:
                return items

    def _item(self, row: dict[str, Any]) -> ConnectorItem:
        text = document(row).encode()
        path = model.path_of(str(row["conversation_id"]), str(row["turn_id"]))
        return ConnectorItem(
            identity=f"ai_history:{self.source.name}:{row['turn_id']}",
            relative_path=path,
            uri=f"ai-history://{path}",
            mime_type="text/markdown",
            size_bytes=len(text),
            sha256=hashlib.sha256(text).hexdigest(),
            mtime=model.iso(row["at"]),
            metadata={"ai_turn_id": row["turn_id"], "voice": row["voice"]},
        )

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        found = self.state.rows(
            "SELECT * FROM ai_turns WHERE turn_id=?", (item.metadata["ai_turn_id"],)
        )
        content = document(dict(found[0])).encode() if found else b""
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type="text/markdown",
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            mtime=item.mtime,
        )

    def checkpoint_from_items(self, items: list[ConnectorItem]):
        cursor, mark = super().checkpoint_from_items(items)
        cursor["seq"] = getattr(self, "_seen", 0)
        return cursor, mark


def connector(source: Any, state: Any) -> AiHistoryConnector:
    return AiHistoryConnector(source, state)
