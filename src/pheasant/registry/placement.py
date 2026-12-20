from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pheasant.targets import ResolvedTarget, free_name, joins_collection

Placement = Literal["join", "same", "new"]


def place(
    target: ResolvedTarget, existing: Any, taken: Callable[[str], bool]
) -> tuple[Placement, ResolvedTarget]:
    if existing is None:
        return "new", target
    if joins_collection(target.type, _get(existing, "type")):
        return "join", target
    if same_source(target, existing):
        return "same", target
    return "new", target.renamed(free_name(target.name, taken))


def place_all(
    targets: list[ResolvedTarget], live: Callable[[str], Any]
) -> list[tuple[Placement, ResolvedTarget, Any]]:
    claimed = {target.name for target in targets}
    placed: list[tuple[Placement, ResolvedTarget, Any]] = []
    for target in targets:
        existing = live(target.name)
        kind, target = place(target, existing, lambda n: n in claimed or live(n) is not None)
        claimed.add(target.name)
        placed.append((kind, target, existing))
    return placed


def same_source(target: ResolvedTarget, existing: Any) -> bool:
    kind = _get(existing, "type")
    if getattr(kind, "value", kind) != target.type:
        return False
    repo = _get(existing, "repo") or {}
    if target.clone_url or _get(repo, "clone_url"):
        if (_get(repo, "clone_url"), _get(repo, "clone_ref")) != (
            target.clone_url,
            target.clone_ref,
        ):
            return False
        return _relative(target.path, target.clone_path) == _relative(
            _get(existing, "path"), _get(repo, "clone_path")
        )
    return _resolved(_get(existing, "path")) == _resolved(target.path)


def _get(item: Any, key: str) -> Any:
    return item.get(key) if isinstance(item, dict) else getattr(item, key, None)


def _relative(path: Any, root: Any) -> str:
    try:
        return Path(str(path)).relative_to(Path(str(root))).as_posix()
    except (TypeError, ValueError):
        return _resolved(path)


def _resolved(path: Any) -> str:
    try:
        return str(Path(str(path)).expanduser().resolve())
    except (OSError, ValueError):
        return str(path)
