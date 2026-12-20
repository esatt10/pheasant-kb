from __future__ import annotations

import json
import re
from collections.abc import Callable

_SUFFICIENT = re.compile(r'(?<!\\)"sufficient"\s*:\s*(true|false)(?=\s*[,}])')
_ANSWER = re.compile(r'(?<!\\)"answer"\s*:\s*"')


class JsonAnswerPreview:
    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._raw = ""
        self._sent = ""

    def __call__(self, delta: str) -> None:
        self.feed(delta)

    def restart(self) -> None:
        self._raw = ""

    def feed(self, delta: str) -> None:
        if not delta:
            return
        self._raw += delta
        decision = _SUFFICIENT.search(self._raw)
        if decision is None or decision.group(1) != "true":
            return
        marker = _ANSWER.search(self._raw)
        if marker is None:
            return
        encoded = self._raw[marker.end() :]
        escaped = False
        stop = len(encoded)
        for index, character in enumerate(encoded):
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                stop = index
                break
        try:
            decoded = json.loads('"' + encoded[:stop] + '"')
        except (ValueError, UnicodeError):
            return
        if not isinstance(decoded, str) or not decoded.startswith(self._sent):
            return
        increment = decoded[len(self._sent) :]
        if increment:
            self._sent = decoded
            self._emit(increment)


class TextPreview:
    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._raw = ""
        self._sent = ""

    def __call__(self, delta: str) -> None:
        self.feed(delta)

    def restart(self) -> None:
        self._raw = ""

    def feed(self, delta: str) -> None:
        if not delta:
            return
        self._raw += delta
        if len(self._raw) <= len(self._sent):
            return
        if not self._raw.startswith(self._sent):
            return
        increment = self._raw[len(self._sent) :]
        self._sent = self._raw
        self._emit(increment)
