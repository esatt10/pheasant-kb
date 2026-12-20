from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

CONTAINER_MOUNT_ROOT = "/data"

MOUNTINFO_PATH = "/proc/self/mountinfo"


@dataclass(frozen=True)
class Mount:
    mount_point: str
    source: str
    fstype: str
    read_only: bool


def in_container() -> bool:
    override = os.environ.get("PHEASANT_IN_CONTAINER")
    if override is not None:
        return override.strip().lower() in {"1", "true", "yes", "on"}
    if Path("/.dockerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8")
    except OSError:
        return False
    return any(marker in cgroup for marker in ("docker", "kubepods", "containerd", "libpod"))


def _unescape(value: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 3 < len(value) and value[index + 1 : index + 4].isdigit():
            out.append(chr(int(value[index + 1 : index + 4], 8)))
            index += 4
            continue
        out.append(char)
        index += 1
    return "".join(out)


def read_mount_table(path: str | Path = MOUNTINFO_PATH) -> list[Mount]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    mounts: list[Mount] = []
    for line in text.splitlines():
        fields = line.split(" - ", 1)
        if len(fields) != 2:
            continue
        left, right = fields
        left_parts = left.split()
        right_parts = right.split()
        if len(left_parts) < 6 or len(right_parts) < 2:
            continue
        root = _unescape(left_parts[3])
        mount_point = _unescape(left_parts[4])
        options = left_parts[5]
        mounts.append(
            Mount(
                mount_point=mount_point,
                source=root,
                fstype=right_parts[0],
                read_only="ro" in options.split(","),
            )
        )
    return mounts


_WINDOWS_VM_PREFIXES = ("", "/host_mnt", "/run/desktop/mnt/host", "/mnt")


def _clean(path: str) -> str:
    text = str(path).replace("\\", "/")
    while "//" in text:
        text = text.replace("//", "/")
    return text.rstrip("/") or "/"


def _candidates(path: str) -> list[str]:
    text = _clean(path)
    if len(text) >= 2 and text[1] == ":":
        drive = text[0].lower()
        rest = text[2:] or "/"
        if not rest.startswith("/"):
            rest = "/" + rest
        forms = [f"{prefix}/{drive}{rest}" for prefix in _WINDOWS_VM_PREFIXES]
        forms.append(rest)
        return [_clean(form) for form in forms]
    return [text]


def host_to_container(host_path: str, mounts: list[Mount] | None = None) -> str | None:
    mounts = read_mount_table() if mounts is None else mounts
    wanted_forms = _candidates(host_path)
    best: tuple[int, str] | None = None
    for mount in mounts:
        source = _clean(mount.source)
        if source == "/" and mount.fstype in {"overlay", "tmpfs", "proc", "sysfs"}:
            continue
        for wanted in wanted_forms:
            if wanted == source:
                relative = ""
            elif wanted.startswith(source + "/"):
                relative = wanted[len(source) + 1 :]
            else:
                continue
            candidate = (
                str(PurePosixPath(mount.mount_point) / relative) if relative else mount.mount_point
            )
            if best is None or len(source) > best[0]:
                best = (len(source), candidate)
            break
    return best[1] if best else None


def suggested_container_path(host_path: str, root: str = CONTAINER_MOUNT_ROOT) -> str:
    name = PurePosixPath(_clean(host_path)).name or "mount"
    return str(PurePosixPath(root) / name)


def mount_suggestion(host_path: str, container_path: str | None = None) -> dict:
    target = container_path or suggested_container_path(host_path)
    host = str(host_path).replace("\\", "/")
    return {
        "host_path": host,
        "container_path": target,
        "compose_volume": f"{host}:{target}:ro",
        "docker_run_flag": f'-v "{host}:{target}:ro"',
        "config_patch": {"security": {"allow_workspace_roots": [target]}},
        "cli": f"pheasant mount {host}",
    }


def resolve_host_path(host_path: str, mounts: list[Mount] | None = None) -> dict:
    if not in_container():
        resolved = Path(host_path).expanduser()
        return {
            "status": "native",
            "host_path": str(host_path),
            "container_path": str(resolved),
            "exists": resolved.exists(),
            "remedy": None,
        }
    table = read_mount_table() if mounts is None else mounts
    container_path = host_to_container(host_path, table)
    if container_path is not None:
        return {
            "status": "visible",
            "host_path": str(host_path),
            "container_path": container_path,
            "exists": Path(container_path).exists(),
            "remedy": None,
        }
    if not table:
        return {
            "status": "unknown",
            "host_path": str(host_path),
            "container_path": None,
            "exists": False,
            "remedy": mount_suggestion(host_path),
        }
    return {
        "status": "not_mounted",
        "host_path": str(host_path),
        "container_path": None,
        "exists": False,
        "remedy": mount_suggestion(host_path),
    }


def render_compose_override(
    mounts: dict[str, str],
    *,
    service: str = "pheasant",
    existing: str | None = None,
) -> str:
    import yaml

    data: dict = {}
    if existing:
        loaded = yaml.safe_load(existing)
        if isinstance(loaded, dict):
            data = loaded
    services = data.setdefault("services", {})
    if not isinstance(services, dict):
        raise ValueError("compose override's `services` is not a mapping")
    entry = services.setdefault(service, {})
    if not isinstance(entry, dict):
        raise ValueError(f"compose override's `services.{service}` is not a mapping")
    volumes = [v for v in (entry.get("volumes") or []) if isinstance(v, str)]

    by_target = {}
    order: list[str] = []
    for volume in volumes:
        parts = volume.split(":")
        target = parts[1] if len(parts) > 1 else volume
        if target not in by_target:
            order.append(target)
        by_target[target] = volume
    for host, container in mounts.items():
        rendered = f"{str(host).replace(chr(92), '/')}:{container}:ro"
        if container not in by_target:
            order.append(container)
        by_target[container] = rendered

    entry["volumes"] = [by_target[target] for target in order]
    return yaml.safe_dump(data, sort_keys=False)
