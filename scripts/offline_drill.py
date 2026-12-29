from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "pheasant-offline-drill"
SIZES = {
    "PHEASANT_API_MEMORY": "1024m",
    "PHEASANT_GRAPH_MEMORY": "512m",
    "PHEASANT_INDEXER_MEMORY": "1536m",
    "PHEASANT_LOGGER_MEMORY": "384m",
    "PHEASANT_POSTGRES_MEMORY": "512m",
    "PHEASANT_POSTGRES_SHARED_BUFFERS": "128MB",
    "PHEASANT_WORKERS": "1",
    "PHEASANT_LOCAL_MODEL_KEY": "local",
}
ASK = """
import json, sys, urllib.error, urllib.request
token = open('/run/pheasant/secrets/api-token').read().strip()
method, path, body = sys.argv[1], sys.argv[2], sys.argv[3]
request = urllib.request.Request('http://127.0.0.1:8765' + path, method=method,
    data=body.encode() if body else None,
    headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
try:
    print(urllib.request.urlopen(request, timeout=30).read().decode())
except urllib.error.HTTPError as exc:
    if exc.code != 409:
        raise
    print('{}')
"""
REACH = """
import socket
out = []
for host, port in (('1.1.1.1', 443), ('example.com', 443)):
    try:
        socket.create_connection((host, port), 3).close()
        out.append(host)
    except OSError:
        pass
print(','.join(out))
"""


class Drill:
    def __init__(self, folder: Path, new_image: str) -> None:
        self.folder = folder
        self.env = {
            **os.environ,
            "COMPOSE_PROJECT_NAME": PROJECT,
            "DRILL_FILES": (ROOT / "deploy/compose/ci/offline").as_posix(),
            "DRILL_MODELS_IMAGE": new_image,
            "MSYS_NO_PATHCONV": "1",
        }
        self.steps: list[dict[str, Any]] = []

    def compose(self, *args: str, check: bool = True, **extra: str) -> str:
        done = subprocess.run(
            [
                "docker", "compose", "--env-file", ".env", "--env-file", "images.env",
                "-f", "compose.yaml", "-f", "deploy/compose/docker-compose.self-hosted.yml",
                "-f", str(ROOT / "deploy/compose/ci/offline/overlay.yml"), *args,
            ],
            cwd=self.folder, env=self.env | extra, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )  # fmt: skip
        if check and done.returncode:
            raise RuntimeError(f"{' '.join(args)}: {done.stdout[-800:]}\n{done.stderr[-2500:]}")
        return done.stdout

    def step(self, name: str, act: Any) -> Any:
        started = time.monotonic()
        try:
            found, passed = act(), True
        except Exception as exc:  # noqa: BLE001 - the drill records what failed
            found, passed = str(exc), False
        took = round(time.monotonic() - started, 1)
        self.steps.append({"step": name, "passed": passed, "seconds": took, "found": found})
        print(f"{'ok  ' if passed else 'FAIL'} {name} ({took}s): {found}", flush=True)
        if not passed:
            raise SystemExit(1)
        return found

    def up(self, **extra: str) -> str:
        self.compose("up", "-d", "--no-build", "--pull", "never", **extra)
        deadline = time.monotonic() + 240
        for service in ("api", "indexer", "graph", "logger"):
            path = "/ready" if service in {"api", "graph"} else "/health"
            probe = ("curl", "-fsS", "-m", "10", f"http://127.0.0.1:8765{path}")
            while True:
                try:
                    self.compose("exec", "-T", service, *probe, **extra)
                    break
                except RuntimeError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(1)
        listed = self.compose("ps", "--format", "{{.Service}}={{.Image}}", **extra)
        return " ".join(sorted(listed.split()))

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        sent = json.dumps(body) if body is not None else ""
        said = self.compose("exec", "-T", "api", "python", "-c", ASK, method, path, sent)
        return json.loads(said)

    def outside(self) -> str:
        for service in ("api", "indexer", "graph", "logger", "worker"):
            reached = self.compose("exec", "-T", service, "python", "-c", REACH).strip()
            if reached:
                raise RuntimeError(f"{service} reached {reached}")
        return "no service reached an outside address"

    def index(self, name: str, word: str) -> str:
        text = f"# {name}\n\nThe {word} roosts in the barn beside the {name} ledger.\n"
        write = (
            "import pathlib,sys; p=pathlib.Path('/state/uploads/uploads'); "
            "p.mkdir(parents=True, exist_ok=True); (p/sys.argv[1]).write_text(sys.argv[2])"
        )
        self.compose("exec", "-T", "indexer", "python", "-c", write, f"{name}.md", text)
        self.ask("POST", "/sync/uploads")
        return self.finds(name, word, 150)

    def finds(self, name: str, word: str, seconds: float = 30) -> str:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            for mode in ("hybrid", "vector"):
                hits = self.ask(
                    "POST", "/search", {"query": f"{word} {name}", "mode": mode, "max_results": 5}
                )["results"]
                if not any(str(hit.get("relative_path")) == f"{name}.md" for hit in hits):
                    break
            else:
                return f"{name} found by hybrid and vector search"
            time.sleep(1)
        raise RuntimeError(f"{name} was not found")

    def lacks(self, name: str, word: str) -> str:
        hits = self.ask("POST", "/search", {"query": f"{word} {name}", "max_results": 10})
        if any(str(hit.get("relative_path")) == f"{name}.md" for hit in hits["results"]):
            raise RuntimeError(f"{name} is still found")
        return f"{name} is gone, as before the backup"


def install(bundle: Path, key: Path, target: Path) -> str:
    done = subprocess.run(
        [
            shutil.which("bash") or "bash", "install.sh", "--key", key.as_posix(),
            "--to", target.as_posix(), "--no-start",
        ],
        cwd=bundle, capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode:
        raise RuntimeError(done.stdout + done.stderr)
    return done.stdout.strip().splitlines()[-1]


def tampered(bundle: Path, key: Path, target: Path) -> str:
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "bundle"
        shutil.copytree(bundle, copy, ignore=shutil.ignore_patterns("images.tar"))
        os.link(bundle / "images.tar", copy / "images.tar") if (
            bundle.drive == copy.drive
        ) else shutil.copy2(bundle / "images.tar", copy / "images.tar")
        said = []
        script = copy / "stack/compose.yaml"
        original = script.read_bytes()
        script.write_bytes(original + b"# changed\n")
        for what in ("a changed file", "an added file"):
            try:
                install(copy, key, target)
            except RuntimeError:
                said.append(what)
            script.write_bytes(original)
            (copy / "stack/extra.sh").write_bytes(b"echo\n")
        if len(said) != 2:
            raise RuntimeError(f"only refused {said}")
    if target.exists():
        raise RuntimeError("a refused bundle left files behind")
    return "refused " + " and ".join(said)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install, index, back up, upgrade, roll back and restore offline."
    )
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--new", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    images = {
        name: json.loads((bundle / "manifest.json").read_text())["images"]
        for name, bundle in (("old", args.old), ("new", args.new))
    }
    old, new = (next(iter(images[name])) for name in ("old", "new"))
    drill = Drill(args.folder, new)
    folder, key = args.folder, args.key
    passed = False
    try:
        drill.step("refuse a changed bundle", lambda: tampered(args.old, key, folder))
        drill.step("install the old release", lambda: install(args.old, key, folder))
        (args.folder / ".env").write_text("".join(f"{k}={v}\n" for k, v in SIZES.items()))
        drill.step("start it", drill.up)
        drill.step("nothing leaves the network", drill.outside)
        drill.step("index a document", lambda: drill.index("first", "owl"))
        drill.step("back it up", lambda: drill.compose("run", "--rm", "-T", "backup")[-160:])
        drill.step("install the new release over it", lambda: install(args.new, key, folder))
        drill.step("new api beside old indexer", lambda: drill.up(DRILL_INDEXER_IMAGE=old))
        drill.step("search and index across versions", lambda: drill.index("second", "heron"))
        drill.step("old api beside new indexer", lambda: drill.up(DRILL_API_IMAGE=old))
        drill.step("search and index the other way", lambda: drill.index("third", "kestrel"))
        drill.step("everything on the new release", drill.up)
        drill.step("the first document is still found", lambda: drill.finds("first", "owl"))
        drill.step("roll back to the old release", lambda: install(args.old, key, folder))
        drill.step("start it on the upgraded database", drill.up)
        drill.step("index after rolling back", lambda: drill.index("fourth", "plover"))
        drill.step("roll forward again", lambda: install(args.new, key, folder))
        drill.step("start the new release", drill.up)
        drill.step("everything indexed is found", lambda: [
            drill.finds(name, word) for name, word in
            (("first", "owl"), ("second", "heron"), ("third", "kestrel"), ("fourth", "plover"))
        ])  # fmt: skip
        name = sorted(path.name for path in (args.folder / "backups").glob("pheasant-kb-*"))[-1]
        drill.step("stop it for a restore", lambda: drill.compose(
            "stop", "api", "graph", "indexer", "logger", "worker"))  # fmt: skip
        drill.step("restore the backup", lambda: drill.compose(
            "run", "--rm", "-T", "restore", name, "--force")[-300:])  # fmt: skip
        drill.step("start the restored region", drill.up)
        drill.step("the backed up document is found", lambda: drill.finds("first", "owl", 90))
        drill.step("later documents are not", lambda: drill.lacks("second", "heron"))
        drill.step("still nothing leaves the network", drill.outside)
        passed = True
    finally:
        if not passed:
            print(drill.compose("logs", "--tail", "25", check=False)[-6000:])
        drill.compose("down", "--volumes", "--remove-orphans", check=False)
        if args.out:
            report = {
                "ran_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "passed": passed,
                "images": images,
                "steps": drill.steps,
            }
            args.out.write_bytes((json.dumps(report, indent=2) + "\n").encode())
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
