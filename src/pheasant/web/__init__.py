"""Web research's two primitives: a search provider and a careful page reader.

``services.web_research`` composes them into the operation behind an answer's
``web`` switch. Both take an injectable ``getter`` -- one HTTP call, so the
suite drives them from fixtures and never reaches the network. The reader's is
``sync.web_discovery._get`` (public addresses only, bounded, cancellable); the
search provider's is ``web.search.endpoint_getter``, because its one address is
the operator's own search service, named in the deployment's config.
"""

from __future__ import annotations

from collections.abc import Callable

#: ``(url, headers, timeout) -> (status, headers, body)``: ``web_discovery._get``.
Getter = Callable[[str, dict, float], tuple[int, dict, bytes]]


def default_getter() -> Getter:
    from pheasant.sync.web_discovery import _get

    return _get
