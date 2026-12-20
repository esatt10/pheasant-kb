from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping


def unique_symbol_id(mint: Callable[[str], str], seen: Mapping[str, str], name: str) -> str | None:
    symbol_id = mint("")
    recorded = seen.get(symbol_id)
    if recorded is None:
        return symbol_id
    if recorded == name:
        return None
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    symbol_id = mint(f"-{digest}")
    return None if symbol_id in seen else symbol_id
