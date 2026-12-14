"""Work that runs after a source's sync finishes, in the process that ran it.

``SyncEngine.sync_source`` is the one place every way of starting a sync
passes (the beat, startup, the watcher, a queued task, the CLI), so a hook
called there sees every sync. A hook is best-effort: it runs after the sync
committed, its failure is logged and never changes the sync's result, and it
should return at once when the sync changed nothing.

Built-in hooks are named by module path, so this module imports nothing it
does not need; an extension adds its own with :func:`register`.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

Hook = Callable[[Any, str, str, Any], None]

#: ``module:function`` names of the hooks every region runs.
BUILTIN: tuple[str, ...] = (
    "pheasant.artifacts.gap_recheck:after_sync",
    "pheasant.sync.provenance:after_sync",
)

_REGISTERED: list[Hook] = []


def register(hook: Hook) -> Hook:
    """Run ``hook(engine, source_name, mode, result)`` after every sync."""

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
    """Hand one committed document's origin to `sync.provenance`. Never raises.

    Here rather than in the engine so the commit loop holds one line for it
    and an import that cannot fail it.
    """

    try:
        from pheasant.sync import provenance

        provenance.note(engine, source_name, parsed, metadata)
    except Exception:  # noqa: BLE001 - attribution never fails a commit
        logger.debug("provenance note for %s skipped", source_name, exc_info=True)
