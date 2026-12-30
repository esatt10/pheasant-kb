from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _bundler() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bundle", ROOT / "scripts/offline_bundle.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def made(tmp_path, monkeypatch) -> tuple[ModuleType, Path, Path]:
    bundler = _bundler()

    def docker(command: list[str], **_options: object) -> subprocess.CompletedProcess:
        if command[1] == "save":
            Path(command[3]).write_bytes(b"images")
        return subprocess.CompletedProcess(command, 0, stdout="sha256:abc\n", stderr="")

    monkeypatch.setattr(bundler.subprocess, "run", docker)
    private, public = tmp_path / "signer.pem", tmp_path / "signer.pub"
    bundler.keygen(private, public)
    out = tmp_path / "bundle"
    bundler.build(out, "pheasant:x", "postgres:y", "9.9.9", private, ROOT)
    return bundler, out, public


def test_a_bundle_holds_what_the_stack_mounts_and_is_signed(made) -> None:
    bundler, out, public = made
    assert bundler.verify(out, public) == []
    compose = (out / "stack/compose.yaml").read_text(encoding="utf-8")
    for line in compose.splitlines():
        mounted = line.strip().removeprefix("- ")
        if mounted.startswith("./deploy/compose/"):
            assert (out / "stack" / mounted.split(":")[0]).is_file(), mounted
    assert (out / "stack/deploy/compose/self-hosted.yaml").is_file()
    assert not list(out.rglob("*.pem"))


@pytest.mark.parametrize("change", ["edited", "added", "removed", "resigned"])
def test_any_change_after_signing_is_refused(made, tmp_path, change) -> None:
    bundler, out, public = made
    target = out / "stack/compose.yaml"
    if change == "edited":
        target.write_bytes(target.read_bytes() + b"\n")
    elif change == "added":
        (out / "stack/extra.sh").write_bytes(b"echo\n")
    elif change == "removed":
        target.unlink()
    else:
        bundler.keygen(tmp_path / "other.pem", tmp_path / "other.pub")
        public = tmp_path / "other.pub"
    assert bundler.verify(out, public)


def test_a_key_is_never_replaced(made, tmp_path) -> None:
    bundler, _out, public = made
    with pytest.raises(SystemExit):
        bundler.keygen(tmp_path / "signer.pem", public)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_openssl_reads_the_signature_the_installer_checks(made) -> None:
    _bundler_module, out, public = made
    script = (out / "install.sh").read_text(encoding="utf-8")
    assert "openssl pkeyutl -verify -pubin" in script and "sha256sum --check --strict" in script
    checked = subprocess.Popen(
        [
            "openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(public), "-rawin",
            "-in", str(out / "SHA256SUMS"), "-sigfile", str(out / "SHA256SUMS.sig"),
        ]
    )  # fmt: skip
    assert checked.wait(30) == 0


def test_published_images_are_described_attested_and_built_by_pinned_actions() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/container.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["publish"]["steps"]
    pushes = [step for step in steps if "build-push-action" in str(step.get("uses"))]
    assert len(pushes) == 3
    for step in pushes:
        assert step["with"]["provenance"] == "mode=max" and step["with"]["sbom"] is True
    names = [str(step.get("name")) for step in steps]
    assert names.index("Attest the image") < names.index("Verify the attestation")
    assert names.index("Verify the attestation") < names.index("Commit release version to main")
    for path in (ROOT / ".github").rglob("*.yml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            used = line.strip().removeprefix("- ")
            if not used.startswith("uses:") or "uses: ./" in used:
                continue
            pin = used.split("@", 1)[1].split()[0]
            assert len(pin) == 40 and int(pin, 16), f"{path.name}: {used}"
