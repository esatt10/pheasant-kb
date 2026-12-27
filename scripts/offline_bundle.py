from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[1]
BROKER = "nats:2.11-alpine"
SKIP = {"foundry", "ci", "public", "searxng"}


def digest(path: Path) -> str:
    found = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            found.update(block)
    return found.hexdigest()


def keygen(private: Path, public: Path) -> None:
    if private.exists() or public.exists():
        raise SystemExit("pheasant: refusing to replace an existing key")
    key = Ed25519PrivateKey.generate()
    private.touch(mode=0o600)
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    data = source.read_bytes()
    if source.suffix in {".sh", ".yaml", ".yml", ".json", ".md", ".pub"}:
        data = data.replace(b"\r\n", b"\n")
    target.write_bytes(data)
    shutil.copymode(source, target)


def build(out: Path, image: str, postgres: str, version: str, key: Path, root: Path) -> None:
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"pheasant: {out} is not empty")
    signer = serialization.load_pem_private_key(key.read_bytes(), password=None)
    if not isinstance(signer, Ed25519PrivateKey):
        raise SystemExit("pheasant: the signing key must be Ed25519")
    out.mkdir(parents=True, exist_ok=True)
    images = [image, postgres, BROKER]
    subprocess.run(["docker", "save", "--output", str(out / "images.tar"), *images], check=True)
    ids = {
        name: subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", name],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for name in images
    }
    _copy(root / "compose.yaml", out / "stack/compose.yaml")
    for path in sorted((root / "deploy/compose").rglob("*")):
        inside = path.relative_to(root)
        if path.is_file() and not SKIP & set(inside.parts):
            _copy(path, out / "stack" / inside)
    _copy(ROOT / "deploy/compose/offline-install.sh", out / "install.sh")
    lines = [
        f"PHEASANT_IMAGE={image}",
        f"PHEASANT_POSTGRES_IMAGE={postgres}",
        "PHEASANT_KB_CONFIG=./deploy/compose/self-hosted.yaml",
    ]
    (out / "images.env").write_bytes(("\n".join(lines) + "\n").encode())
    (out / "VERSION").write_bytes(f"{version}\n".encode())
    (out / "manifest.json").write_bytes(
        json.dumps(
            {
                "version": version,
                "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "images": ids,
            },
            indent=2,
        ).encode()
    )
    names = sorted(path for path in out.rglob("*") if path.is_file())
    sums = "".join(f"{digest(path)}  {path.relative_to(out).as_posix()}\n" for path in names)
    (out / "SHA256SUMS").write_bytes(sums.encode())
    (out / "SHA256SUMS.sig").write_bytes(signer.sign(sums.encode()))


def verify(bundle: Path, key: Path) -> list[str]:
    signer = serialization.load_pem_public_key(key.read_bytes())
    if not isinstance(signer, Ed25519PublicKey):
        return ["the key is not Ed25519"]
    try:
        sums = (bundle / "SHA256SUMS").read_bytes()
        signer.verify((bundle / "SHA256SUMS.sig").read_bytes(), sums)
    except Exception:  # noqa: BLE001 - missing, unreadable and forged are one answer
        return ["the signature does not match this key"]
    listed = dict(reversed(line.split("  ", 1)) for line in sums.decode().splitlines())
    held = {
        path.relative_to(bundle).as_posix()
        for path in bundle.rglob("*")
        if path.is_file() and path.name not in {"SHA256SUMS", "SHA256SUMS.sig"}
    }
    problems = [f"{name} is not in the signed list" for name in sorted(held - set(listed))]
    problems += [f"{name} is missing" for name in sorted(set(listed) - held)]
    problems += [
        f"{name} was changed"
        for name in sorted(set(listed) & held)
        if digest(bundle / name) != listed[name]
    ]
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or check a signed offline install bundle.")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("keygen")
    make.add_argument("private", type=Path)
    make.add_argument("public", type=Path)
    pack = sub.add_parser("build")
    pack.add_argument("out", type=Path)
    pack.add_argument("--image", required=True)
    pack.add_argument("--postgres-image", required=True)
    pack.add_argument("--version", required=True)
    pack.add_argument("--key", type=Path, required=True)
    pack.add_argument("--root", type=Path, default=ROOT)
    check = sub.add_parser("verify")
    check.add_argument("bundle", type=Path)
    check.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "keygen":
        keygen(args.private, args.public)
        return 0
    if args.command == "build":
        build(args.out, args.image, args.postgres_image, args.version, args.key, args.root)
        print(f"pheasant: wrote {args.out}")
        return 0
    problems = verify(args.bundle, args.key)
    for problem in problems:
        print(f"pheasant: {problem}")
    print("pheasant: " + ("do not install this bundle" if problems else "signed and unchanged"))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
