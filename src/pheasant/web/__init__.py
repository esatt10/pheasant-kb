"""Web research's two primitives: a search provider and a careful page reader.

``services.web_research`` composes them into the operation behind an answer's
``web`` switch. Both take an injectable ``getter`` -- the one HTTP call
``sync.web_discovery._get`` makes (public addresses only, bounded, cancellable)
-- so the suite drives them from fixtures and never reaches the network.
"""

from __future__ import annotations

from collections.abc import Callable

#: ``(url, headers, timeout) -> (status, headers, body)``: ``web_discovery._get``.
Getter = Callable[[str, dict, float], tuple[int, dict, bytes]]


def default_getter() -> Getter:
    from pheasant.sync.web_discovery import _get

    return _get
