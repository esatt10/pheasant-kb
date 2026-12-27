from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import unquote, urlparse

from pheasant.config.schema import SourceConfig, SourceType
from pheasant.connectors.sharepoint_urls import is_microsoft_url, sharepoint_target
from pheasant.git_auth import (
    git_env as _signed_git_env,
)
from pheasant.git_auth import (
    github_authentication_error as _github_authentication_error,
)
from pheasant.git_auth import (
    has_credential as _has_credential,
)
from pheasant.git_auth import (
    signed_by_target as _signed_by_target,
)
from pheasant.security import destinations

GIT_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org", "git.sr.ht")

TYPE_PREFIXES = {
    "repo": SourceType.repository,
    "repository": SourceType.repository,
    "git": SourceType.repository,
    "vault": SourceType.markdown_folder,
    "obsidian": SourceType.markdown_folder,
    "folder": SourceType.document_folder,
    "docs": SourceType.document_folder,
    "markdown": SourceType.markdown_folder,
    "notes": SourceType.markdown_folder,
    "file": SourceType.single_file,
    "web": SourceType.web_collection,
    "api": SourceType.api,
    "memory": SourceType.memory,
    "artifact": SourceType.artifact,
}

MARKDOWN_INCLUDES = ["**/*.md", "**/*.markdown"]
GIT_COMMAND_TIMEOUT_SECONDS = 600


class TargetError(ValueError): ...


@dataclass
class ResolvedTarget:
    name: str
    type: str
    path: str
    description: str
    include: list[str] | None = None
    urls: list[str] = field(default_factory=list)
    connector: dict | None = None
    clone_url: str | None = None
    clone_path: str | None = None
    clone_ref: str | None = None
    local: bool = True

    def renamed(self, name: str) -> ResolvedTarget:
        target = replace(self, name=name)
        if self.clone_url and self.clone_path:
            old = Path(self.clone_path)
            new = old.parent / name
            target.clone_path = str(new)
            target.path = str(new / Path(self.path).relative_to(old))
        elif not self.local:
            target.path = str(Path(self.path).parent / name)
        return target

    def to_source_dict(self) -> dict:
        payload: dict = {
            "name": self.name,
            "type": self.type,
            "path": self.path,
            "description": self.description,
        }
        if self.include:
            payload["include"] = list(self.include)
        if self.urls:
            payload["urls"] = list(self.urls)
        if self.connector:
            payload["connector"] = dict(self.connector)
        if self.clone_url:
            payload["repo"] = {
                "clone_url": self.clone_url,
                "clone_path": self.clone_path or self.path,
                "clone_ref": self.clone_ref,
            }
        return payload


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "source"


def is_git_url(spec: str) -> bool:
    if spec.startswith(("git@", "ssh://", "git://")):
        return True
    if spec.endswith(".git"):
        return True
    parsed = urlparse(spec)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        host = parsed.netloc.split("@")[-1].split(":")[0].lower()
        if host.removeprefix("www.") in GIT_HOSTS:
            parts = [p for p in parsed.path.split("/") if p]
            return len(parts) == 2 or (
                host.removeprefix("www.") == "github.com" and len(parts) >= 4 and parts[2] == "tree"
            )
    return False


CLONE_SCHEMES = frozenset({"http", "https", "ssh", "git", "git+ssh"})

SCP_LIKE = re.compile(r"^[A-Za-z0-9._~+-]+@[A-Za-z0-9.-]+:(?!//).+$")


def validate_clone_url(url: str) -> str:
    candidate = url.strip()
    if not candidate:
        raise TargetError("empty clone URL")
    if candidate.startswith("-"):
        raise TargetError(
            f"refusing to clone {url!r}: a URL starting with '-' would be read by git as an option"
        )
    parsed = urlparse(candidate)
    scheme = parsed.scheme.lower()
    if scheme:
        if scheme not in CLONE_SCHEMES:
            raise TargetError(
                f"refusing to clone {url!r}: unsupported transport {scheme!r} "
                f"(allowed: {', '.join(sorted(CLONE_SCHEMES))})"
            )
        if scheme in {"http", "https"} and (parsed.username or parsed.password):
            raise TargetError(
                "refusing a clone URL containing credentials; put a GitHub token in "
                "GITHUB_TOKEN/GH_TOKEN (or configure SSH) so secrets are never persisted"
            )
        return candidate
    if SCP_LIKE.match(candidate):
        return candidate
    raise TargetError(
        f"refusing to clone {url!r}: expected a "
        f"{'/'.join(sorted(CLONE_SCHEMES))} URL or a user@host:path remote"
    )


def repo_name_from_url(url: str) -> str:
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    if tail.endswith(".git"):
        tail = tail[:-4]
    return slugify(tail)


def detect_local_type(path: Path) -> SourceType:
    if path.is_file():
        return SourceType.single_file
    if (path / ".obsidian").is_dir():
        return SourceType.markdown_folder
    if (path / ".git").is_dir():
        return SourceType.repository
    if _is_mostly_markdown(path):
        return SourceType.markdown_folder
    return SourceType.document_folder


def _is_mostly_markdown(path: Path) -> bool:
    markdown = 0
    other = 0
    try:
        for entry in list(path.rglob("*"))[:400]:
            if not entry.is_file() or entry.name.startswith("."):
                continue
            if entry.suffix.lower() in (".md", ".markdown"):
                markdown += 1
            else:
                other += 1
    except OSError:
        return False
    return markdown > 0 and markdown >= other


def _describe(source_type: SourceType, origin: str) -> str:
    return f"Auto-detected {source_type.value} from {origin}"


def _local_target(path: Path, *, name: str | None, forced: SourceType | None) -> ResolvedTarget:
    resolved = path.expanduser().resolve()
    if not resolved.exists():
        raise TargetError(f"path does not exist: {resolved}")
    source_type = forced or detect_local_type(resolved)
    include = None
    if source_type is SourceType.markdown_folder:
        include = list(MARKDOWN_INCLUDES)
    elif source_type is SourceType.document_folder:
        include = ["**/*"]
    elif source_type is SourceType.single_file:
        include = [resolved.name]
    return ResolvedTarget(
        name=name or slugify(resolved.stem if resolved.is_file() else resolved.name),
        type=source_type.value,
        path=str(resolved.parent if resolved.is_file() else resolved),
        description=_describe(source_type, str(resolved)),
        include=include,
    )


def _git_target(url: str, clone_root: Path, *, name: str | None) -> ResolvedTarget:
    original_url = url
    parsed = urlparse(url)
    parts = [unquote(part) for part in parsed.path.split("/") if part]
    tree_ref: str | None = None
    subpath: Path | None = None
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host == "github.com" and len(parts) >= 4 and parts[2] == "tree":
        owner, repository, _, tree_ref, *subparts = parts
        if any(part in {"", ".", ".."} or "/" in part or "\\" in part for part in subparts):
            raise TargetError("GitHub repository subpath cannot contain '.' or '..'")
        url = f"{parsed.scheme}://github.com/{owner}/{repository}"
        subpath = Path(*subparts) if subparts else None
    url = validate_clone_url(url)
    repo = name or repo_name_from_url(url)
    destination = (clone_root / repo).resolve()
    return ResolvedTarget(
        name=repo,
        type=SourceType.repository.value,
        path=str(destination / subpath) if subpath else str(destination),
        description=f"Git repository cloned from {original_url}",
        clone_url=url,
        clone_path=str(destination),
        clone_ref=tree_ref,
    )


def _web_target(url: str, workspace: Path, *, name: str | None) -> ResolvedTarget:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    parts = [part for part in parsed.path.split("/") if part]
    if host == "github.com" and len(parts) >= 3 and parts[2] == "tree":
        raise TargetError(
            "GitHub /tree/ URLs are repository paths, not web collections; "
            "use https://github.com/<owner>/<repo>/tree/<ref>/<path>"
        )
    label = name or slugify(parsed.netloc or "web")
    return ResolvedTarget(
        name=label,
        type=SourceType.web_collection.value,
        path=str((workspace / "web" / label).resolve()),
        description=f"Web collection seeded from {url}",
        urls=[url],
        connector={"allow_experimental": True},
        local=False,
    )


def _plugin_target(kind: str, value: str, workspace: Path, *, name: str | None) -> ResolvedTarget:
    label = name or slugify(value or kind)
    return ResolvedTarget(
        name=label,
        type=kind,
        path=str((workspace / kind / label).resolve()),
        description=f"{kind} connector source ({value})" if value else f"{kind} connector source",
        local=False,
    )


def expand_specs(specs: list[str], *, split: bool = False) -> list[str]:
    expanded: list[str] = []
    for spec in specs:
        if any(ch in spec for ch in "*?[") and "://" not in spec:
            root = Path(spec).expanduser()
            base = root.parent if root.parent != root else Path(".")
            matches = sorted(p for p in base.glob(root.name) if p.is_dir() or p.is_file())
            if not matches:
                raise TargetError(f"no paths matched: {spec}")
            expanded.extend(str(p) for p in matches)
            continue
        if split and "://" not in spec:
            candidate = Path(spec).expanduser()
            if candidate.is_dir():
                children = sorted(
                    p for p in candidate.iterdir() if p.is_dir() and not p.name.startswith(".")
                )
                if children:
                    expanded.extend(str(p) for p in children)
                    continue
        expanded.append(spec)
    return expanded


def resolve_target(
    spec: str,
    *,
    clone_root: Path,
    workspace: Path,
    name: str | None = None,
) -> ResolvedTarget:
    spec = spec.strip()
    if not spec:
        raise TargetError("empty target")

    forced: SourceType | None = None
    prefix, separator, remainder = spec.partition(":")
    if separator and prefix.lower() in TYPE_PREFIXES and not remainder.startswith("//"):
        forced = TYPE_PREFIXES[prefix.lower()]
        spec = remainder or spec
    elif separator and prefix.lower() not in TYPE_PREFIXES and "//" not in remainder:
        if len(prefix) > 1 and re.fullmatch(r"[a-z][a-z0-9_-]*", prefix.lower()):
            local_candidate = Path(spec).expanduser()
            if not local_candidate.exists():
                return _plugin_target(prefix.lower(), remainder, workspace, name=name)

    if spec.startswith("s3://"):
        raise TargetError(
            "S3 sources were removed; sync the bucket to a local folder and add that folder"
        )
    if forced is SourceType.repository and "://" in spec or is_git_url(spec):
        return _git_target(spec, clone_root, name=name)
    parsed = urlparse(spec)
    if parsed.scheme in ("http", "https") and forced is None and is_microsoft_url(spec):
        return sharepoint_target(spec, workspace, name=name)
    if parsed.scheme in ("http", "https"):
        if forced is SourceType.api:
            target = _web_target(spec, workspace, name=name)
            return ResolvedTarget(
                name=target.name,
                type=SourceType.api.value,
                path=target.path,
                description=f"API collection at {spec}",
                urls=[spec],
                local=False,
            )
        return _web_target(spec, workspace, name=name)

    return _local_target(Path(spec), name=name, forced=forced)


def merged_urls(existing: list[str], added: list[str]) -> list[str]:
    urls = list(existing)
    for url in added:
        if url not in urls:
            urls.append(url)
    return urls


def joins_collection(target_type: object, existing_type: object) -> bool:
    collections = {SourceType.web_collection.value, SourceType.api.value, "sharepoint"}
    kind = getattr(target_type, "value", target_type)
    return kind in collections and getattr(existing_type, "value", existing_type) == kind


def free_name(base: str, taken: Callable[[str], bool]) -> str:
    name, suffix = base, 2
    while taken(name):
        name, suffix = f"{base}-{suffix}", suffix + 1
    return name


def resolve_targets(
    specs: list[str],
    *,
    clone_root: Path,
    workspace: Path,
    split: bool = False,
    name: str | None = None,
) -> list[ResolvedTarget]:
    expanded = expand_specs(specs, split=split)
    single = len(expanded) == 1
    targets: list[ResolvedTarget] = []
    used: set[str] = set()
    for spec in expanded:
        target = resolve_target(
            spec,
            clone_root=clone_root,
            workspace=workspace,
            name=name if single else None,
        )
        same = next((t for t in targets if t.name == target.name), None)
        if same is not None and joins_collection(target.type, same.type):
            same.urls = merged_urls(same.urls, target.urls)
            continue
        if target.name in used:
            target = target.renamed(free_name(target.name, used.__contains__))
        used.add(target.name)
        targets.append(target)
    return targets


def managed_target(source: SourceConfig) -> ResolvedTarget | None:
    repo = getattr(source, "repo", None)
    clone_url = str(getattr(repo, "clone_url", "") or "").strip()
    if not clone_url:
        return None
    path = str(source.path)
    return ResolvedTarget(
        name=str(source.name),
        type=SourceType.repository.value,
        path=path,
        description=str(getattr(source, "description", "") or ""),
        clone_url=clone_url,
        clone_path=str(getattr(repo, "clone_path", "") or path),
        clone_ref=str(getattr(repo, "clone_ref", "") or "") or None,
        connector=(
            {"connection": source.connector.connection}
            if getattr(getattr(source, "connector", None), "connection", None)
            else None
        ),
    )


def _git_env(clone_url: str | None = None) -> dict[str, str]:
    destinations.guard(clone_url)
    from pheasant.connections import ConnectionUnavailable

    try:
        return _signed_git_env(clone_url)
    except ConnectionUnavailable as exc:
        raise TargetError(str(exc)) from exc


def _run_git(destination: Path, args: list[str], clone_url: str) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            ["git", "-C", str(destination), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_env(clone_url),
        )
    except subprocess.TimeoutExpired as exc:
        raise TargetError(
            f"git {' '.join(args[:2])} timed out after {GIT_COMMAND_TIMEOUT_SECONDS}s "
            f"for {destination}"
        ) from exc
    if (
        result.returncode != 0
        and _has_credential(clone_url)
        and _github_authentication_error(result)
    ):
        try:
            anonymous_result = subprocess.run(
                ["git", "-C", str(destination), *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=GIT_COMMAND_TIMEOUT_SECONDS,
                env=_git_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TargetError(
                f"anonymous git {' '.join(args[:2])} timed out after "
                f"{GIT_COMMAND_TIMEOUT_SECONDS}s for {destination}"
            ) from exc
        if anonymous_result.returncode == 0:
            return anonymous_result
        raise TargetError(
            f"git {' '.join(args[:2])} failed for {destination}: the host rejected the "
            "configured token (the source's connection, or GITHUB_TOKEN/GH_TOKEN) and anonymous "
            "access was also denied; connect the account again or use an SSH remote"
        )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "git command failed").strip()
        raise TargetError(f"git {' '.join(args[:2])} failed for {destination}: {detail}")
    return result


def _git_output(destination: Path, args: list[str], clone_url: str = "") -> str:
    return _run_git(destination, args, clone_url).stdout.strip()


def _try_git_output(destination: Path, args: list[str]) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(destination), *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=GIT_COMMAND_TIMEOUT_SECONDS,
        env=_git_env(),
    )
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


def _tracking_ref(destination: Path, requested_ref: str | None) -> str:
    upstream = _try_git_output(destination, ["rev-parse", "--symbolic-full-name", "@{upstream}"])
    if upstream:
        return upstream
    candidates: list[str] = []
    if requested_ref:
        candidates.extend([f"refs/remotes/origin/{requested_ref}", f"refs/tags/{requested_ref}"])
    origin_head = _try_git_output(destination, ["symbolic-ref", "refs/remotes/origin/HEAD"])
    if origin_head:
        candidates.append(origin_head)
    for candidate in candidates:
        if _try_git_output(destination, ["rev-parse", "--verify", candidate]):
            return candidate
    raise TargetError(
        f"managed repository at {destination} has no upstream tracking ref; "
        "configure the branch upstream or add it again with a GitHub tree URL"
    )


def _canonical_remote(url: str) -> str:
    return url.strip().rstrip("/").removesuffix(".git")


def _fast_forward_target(target: ResolvedTarget, destination: Path, clone_url: str) -> None:
    origin = _git_output(destination, ["remote", "get-url", "origin"], clone_url)
    if _canonical_remote(origin) != _canonical_remote(clone_url):
        raise TargetError(
            f"managed repository {target.name!r} points at {origin!r}, not its configured "
            f"remote {clone_url!r}; remove/re-add the source instead of indexing the wrong clone"
        )
    dirty = _git_output(destination, ["status", "--porcelain"], clone_url)
    if dirty:
        raise TargetError(
            f"managed repository {target.name!r} has local working-tree changes; "
            "commit/stash them or use a separate local repository source"
        )
    _run_git(destination, ["fetch", "--prune", "origin"], clone_url)
    remote_ref = _tracking_ref(destination, target.clone_ref)
    local_commit = _git_output(destination, ["rev-parse", "HEAD"], clone_url)
    remote_commit = _git_output(destination, ["rev-parse", remote_ref], clone_url)
    if local_commit != remote_commit:
        ancestor = subprocess.run(
            [
                "git",
                "-C",
                str(destination),
                "merge-base",
                "--is-ancestor",
                local_commit,
                remote_commit,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_env(clone_url),
        )
        if ancestor.returncode != 0:
            raise TargetError(
                f"managed repository {target.name!r} is ahead of or diverged from {remote_ref}; "
                "Pheasant will not discard local commits"
            )
        _run_git(destination, ["merge", "--ff-only", "--quiet", remote_commit], clone_url)
    updated = _git_output(destination, ["rev-parse", "HEAD"], clone_url)
    if updated != remote_commit:
        raise TargetError(
            f"managed repository {target.name!r} did not reach {remote_ref} ({remote_commit})"
        )


@_signed_by_target
def managed_repository_state(target: ResolvedTarget) -> dict[str, object]:
    destination = Path(target.clone_path or target.path)
    local_commit = _git_output(destination, ["rev-parse", "HEAD"], target.clone_url or "")
    remote_ref = _tracking_ref(destination, target.clone_ref)
    remote_commit = _git_output(destination, ["rev-parse", remote_ref], target.clone_url or "")
    branch = _git_output(destination, ["rev-parse", "--abbrev-ref", "HEAD"], target.clone_url or "")
    return {
        "managed": True,
        "remote_url": target.clone_url,
        "requested_ref": target.clone_ref,
        "tracking_ref": remote_ref,
        "branch": branch,
        "local_commit": local_commit,
        "remote_commit": remote_commit,
        "fresh": local_commit == remote_commit,
    }


@_signed_by_target
def remote_head(target: ResolvedTarget, ref: str) -> str | None:
    clone_url = validate_clone_url(target.clone_url or "")
    destination = Path(target.clone_path or target.path)
    listed = _git_output(destination, ["ls-remote", clone_url, ref], clone_url)
    for line in listed.splitlines():
        commit, _, name = line.partition("\t")
        if name.strip() == ref:
            return commit.strip()
    return None


def _remote_git(target: ResolvedTarget, args: list[str], timeout: float) -> str:
    clone_url = validate_clone_url(target.clone_url or "")
    try:
        result = subprocess.run(
            ["git", *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_git_env(clone_url),
        )
    except subprocess.TimeoutExpired as exc:
        raise TargetError(f"{clone_url} timed out after {timeout:.0f}s") from exc
    if result.returncode != 0:
        raise TargetError((result.stderr or result.stdout or "git command failed").strip())
    return result.stdout


@_signed_by_target
def reachable(target: ResolvedTarget, *, timeout: float) -> None:
    clone_url = validate_clone_url(target.clone_url or "")
    ref = target.clone_ref or "HEAD"
    if not _remote_git(target, ["ls-remote", "--", clone_url, ref], timeout).strip():
        raise TargetError(f"remote branch {ref} not found in {clone_url}")


@_signed_by_target
def listed_files(target: ResolvedTarget, folder: Path, *, timeout: float) -> list[str]:
    clone_url = validate_clone_url(target.clone_url or "")
    branch = ["--branch", target.clone_ref] if target.clone_ref else []
    shallow = ["clone", "--quiet", "--bare", "--depth", "1", "--no-tags", "--filter=blob:none"]
    _remote_git(target, [*shallow, *branch, "--", clone_url, str(folder)], timeout)
    inside = Path(target.path).relative_to(target.clone_path or target.path).as_posix()
    only = [] if inside == "." else ["--", inside]
    listing = ["--git-dir", str(folder), "ls-tree", "-r", "-z", "--name-only", "HEAD", *only]
    return [path for path in _remote_git(target, listing, timeout).split("\0") if path]


def refresh_managed_repository(source: SourceConfig) -> dict[str, object] | None:
    target = managed_target(source)
    if target is None:
        return None
    fetch_target(target)
    state = managed_repository_state(target)
    if not state["fresh"]:
        raise TargetError(
            f"managed repository {target.name!r} is not at its fetched remote revision"
        )
    return state


@_signed_by_target
def fetch_target(target: ResolvedTarget) -> str | None:
    if not target.clone_url:
        return None
    clone_url = validate_clone_url(target.clone_url)
    if shutil.which("git") is None:
        raise TargetError("git is required to clone a remote repository but was not found on PATH")
    destination = Path(target.clone_path or target.path)
    if (destination / ".git").is_dir():
        _fast_forward_target(target, destination, clone_url)
        source_path = Path(target.path)
        if not source_path.exists():
            raise TargetError(
                f"GitHub repository path does not exist at ref {target.clone_ref!r}: {source_path}"
            )
        return f"{target.name}: reusing existing clone at {source_path}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "git",
        "clone",
        "--quiet",
        "--depth",
        "1",
        "--no-tags",
        *(["--branch", target.clone_ref, "--single-branch"] if target.clone_ref else []),
        "--",
        clone_url,
        str(destination),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_env(clone_url),
        )
    except subprocess.TimeoutExpired as exc:
        raise TargetError(
            f"git clone timed out after {GIT_COMMAND_TIMEOUT_SECONDS}s for {target.name!r}"
        ) from exc
    if (
        result.returncode != 0
        and _has_credential(clone_url)
        and _github_authentication_error(result)
        and not destination.exists()
    ):
        try:
            anonymous_result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=GIT_COMMAND_TIMEOUT_SECONDS,
                env=_git_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TargetError(
                "anonymous git clone timed out after "
                f"{GIT_COMMAND_TIMEOUT_SECONDS}s for {target.name!r}"
            ) from exc
        if anonymous_result.returncode == 0:
            result = anonymous_result
        else:
            raise TargetError(
                f"could not clone {target.clone_url}: the host rejected the configured "
                "token (the source's connection, or GITHUB_TOKEN/GH_TOKEN) and anonymous access "
                "was also denied; connect the account again or use an SSH remote"
            )
    if result.returncode != 0:
        raise TargetError(
            f"could not clone {target.clone_url}: {result.stderr.strip() or 'git clone failed'}"
        )
    source_path = Path(target.path)
    if not source_path.exists():
        raise TargetError(
            f"GitHub repository path does not exist at ref {target.clone_ref!r}: {source_path}"
        )
    return f"{target.name}: cloned {target.clone_url} → {source_path}"
