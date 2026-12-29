from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

Hook = Callable[[Any, str, str, Any], None]

BUILTIN: tuple[str, ...] = (
    "pheasant.artifacts.gap_recheck:after_sync",
    "pheasant.sync.provenance:after_sync",
    "pheasant.packs.opening:after_sync",
    "pheasant.sync.media_pass:after_sync",
)

_REGISTERED: list[Hook] = []


def register(hook: Hook) -> Hook:
    if hook not in _REGISTERED:
        _REGISTERED.append(hook)
    return hook


def _builtin() -> list[Hook]:
    hooks: list[Hook] = []
    for name in BUILTIN:
        module, _, attribute = name.partition(":")
        try:
            hooks.append(getattr(importlib.import_module(module), attribute))
        except Exception:  # noqa: BLE001 - a missing hook is a skipped hook
            logger.warning("post-sync hook %s could not be loaded", name, exc_info=True)
    return hooks


def run(engine: Any, source_name: str, mode: str, result: Any) -> None:
    for hook in [*_builtin(), *_REGISTERED]:
        try:
            hook(engine, source_name, mode, result)
        except Exception:  # noqa: BLE001 - a hook never fails the sync it follows
            logger.warning(
                "post-sync hook %s failed after %s",
                getattr(hook, "__qualname__", hook),
                source_name,
                exc_info=True,
            )


def note(engine: Any, source_name: str, parsed: Any, metadata: Any) -> None:
    try:
        from pheasant.sync import provenance

        provenance.note(engine, source_name, parsed, metadata)
    except Exception:  # noqa: BLE001 - attribution never fails a commit
        logger.debug("provenance note for %s skipped", source_name, exc_info=True)
