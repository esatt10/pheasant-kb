from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from pheasant.ingestion.pipeline import _match_any, within_max_depth

ABSOLUTE_MAX_ENTRIES = 5_000_000


class SyncBudgetExceeded(RuntimeError):
    def __init__(self, message: str, report: WalkReport) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True)
class WalkBudget:
    max_files: int | None = None
    max_file_size_bytes: int | None = None
    max_total_bytes: int | None = None

    @classmethod
    def unlimited(cls) -> WalkBudget:
        return cls(None, None, None)

    @classmethod
    def from_settings(cls, settings: object | None) -> WalkBudget:
        if settings is None:
            return cls.unlimited()
        if isinstance(settings, dict):
            get = settings.get
        else:

            def get(name, default=None):
                return getattr(settings, name, default)

        megabytes = get("max_file_size_mb")
        total_megabytes = get("max_total_mb")
        return cls(
            max_files=get("max_files"),
            max_file_size_bytes=int(megabytes * 1024 * 1024) if megabytes else None,
            max_total_bytes=int(total_megabytes * 1024 * 1024) if total_megabytes else None,
        )


@dataclass
class WalkReport:
    files: list[Path] = field(default_factory=list)
    total_bytes: int = 0
    entries_scanned: int = 0
    directories_pruned: int = 0
    oversized: list[tuple[str, int]] = field(default_factory=list)
    bytes_by_subtree: dict[str, int] = field(default_factory=dict)
    files_by_depth: dict[int, int] = field(default_factory=dict)
    limit_hit: str | None = None
    aborted: bool = False

    @property
    def file_count(self) -> int:
        return len(self.files)

    def as_dict(self) -> dict:
        return {
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "total_mb": round(self.total_bytes / (1024 * 1024), 2),
            "entries_scanned": self.entries_scanned,
            "directories_pruned": self.directories_pruned,
            "oversized": [{"path": p, "bytes": b} for p, b in self.oversized[:20]],
            "oversized_count": len(self.oversized),
            "bytes_by_subtree": dict(
                sorted(self.bytes_by_subtree.items(), key=lambda kv: -kv[1])[:20]
            ),
            "files_by_depth": dict(sorted(self.files_by_depth.items())),
            "limit_hit": self.limit_hit,
            "aborted": self.aborted,
        }


def should_prune_directory(relative: str, exclude: list[str]) -> bool:
    if _match_any(relative, exclude):
        return True
    for pattern in exclude:
        if pattern.endswith("/**") and _match_any(relative, [pattern[:-3]]):
            return True
    return False


def walk_source(
    root: Path,
    *,
    include: list[str],
    exclude: list[str],
    max_depth: int | None = None,
    budget: WalkBudget | None = None,
    follow_symlinks: bool = False,
    collect_stats: bool = True,
) -> WalkReport:
    budget = budget or WalkBudget.unlimited()
    report = WalkReport()

    if not root.exists():
        return report

    if root.is_file():
        relative = root.name
        if not _match_any(relative, exclude) and (not include or _match_any(relative, include)):
            size = root.stat().st_size
            if budget.max_file_size_bytes and size > budget.max_file_size_bytes:
                report.oversized.append((relative, size))
            else:
                report.files.append(root)
                report.total_bytes += size
                report.files_by_depth[0] = 1
        report.entries_scanned = 1
        return report

    stack: list[tuple[Path, str, int]] = [(root, "", 0)]
    seen_real_dirs: set[str] = set()

    while stack:
        directory, rel_dir, depth = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except (PermissionError, OSError):
            continue

        for entry in sorted(entries, key=lambda e: e.name):
            report.entries_scanned += 1
            if report.entries_scanned > ABSOLUTE_MAX_ENTRIES:
                report.aborted = True
                report.limit_hit = report.limit_hit or "absolute_max_entries"
                return _finalize(report)

            relative = f"{rel_dir}/{entry.name}" if rel_dir else entry.name

            try:
                is_dir = entry.is_dir(follow_symlinks=follow_symlinks)
            except OSError:
                continue

            if is_dir:
                if should_prune_directory(relative, exclude):
                    report.directories_pruned += 1
                    continue
                if max_depth is not None and len(Path(relative).parts) > max_depth:
                    continue
                if follow_symlinks:
                    try:
                        real = os.path.realpath(entry.path)
                    except OSError:
                        continue
                    if real in seen_real_dirs:
                        continue
                    seen_real_dirs.add(real)
                stack.append((Path(entry.path), relative, depth + 1))
                continue

            try:
                if not entry.is_file(follow_symlinks=follow_symlinks):
                    continue
            except OSError:
                continue

            if not within_max_depth(relative, max_depth):
                continue
            if _match_any(relative, exclude):
                continue
            if include and not _match_any(relative, include):
                continue

            try:
                size = entry.stat(follow_symlinks=follow_symlinks).st_size
            except OSError:
                continue

            if budget.max_file_size_bytes and size > budget.max_file_size_bytes:
                report.oversized.append((relative, size))
                continue

            if budget.max_files is not None and report.file_count >= budget.max_files:
                report.limit_hit = "max_files"
                return _finalize(report)
            if (
                budget.max_total_bytes is not None
                and report.total_bytes + size > budget.max_total_bytes
            ):
                report.limit_hit = "max_total_mb"
                return _finalize(report)

            report.files.append(Path(entry.path))
            report.total_bytes += size
            if collect_stats:
                depth_of_file = max(0, len(Path(relative).parts) - 1)
                report.files_by_depth[depth_of_file] = (
                    report.files_by_depth.get(depth_of_file, 0) + 1
                )
                top = relative.split("/", 1)[0] if "/" in relative else "."
                report.bytes_by_subtree[top] = report.bytes_by_subtree.get(top, 0) + size

    return _finalize(report)


def _finalize(report: WalkReport) -> WalkReport:
    report.files.sort()
    return report


def budget_message(source_name: str, report: WalkReport, budget: WalkBudget) -> str:
    biggest = sorted(report.bytes_by_subtree.items(), key=lambda kv: -kv[1])[:3]
    hint = ", ".join(f"{name} ({_mb(size)} MB)" for name, size in biggest)
    if report.limit_hit == "max_files":
        what = f"more than {budget.max_files} matching files"
    elif report.limit_hit == "max_total_mb":
        what = f"more than {_mb(budget.max_total_bytes or 0)} MB of matching content"
    else:
        what = f"more than {ABSOLUTE_MAX_ENTRIES} directory entries"
    return (
        f"source {source_name!r} would index {what} — refusing to sync. "
        f"Scanned {report.entries_scanned} entries"
        + (f"; largest subtrees: {hint}. " if hint else ". ")
        + "Narrow it with `max_depth`, a tighter `include`, or more `exclude` "
        "patterns; run `pheasant scan` to see the shape first; or raise "
        "`sync.limits` / pass full_scan to index it anyway."
    )


def _mb(value: int) -> int:
    return int(value / (1024 * 1024))


def aggregate_depth_counts(report: WalkReport) -> list[dict]:
    cumulative: dict[int, int] = defaultdict(int)
    running = 0
    for depth in sorted(report.files_by_depth):
        running += report.files_by_depth[depth]
        cumulative[depth] = running
    return [{"max_depth": d, "files": cumulative[d]} for d in sorted(cumulative)]
