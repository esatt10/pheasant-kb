from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.packs import FORMAT, NEWEST_FORMAT, container, envelope, keys  # noqa: E402
from pheasant.packs.faults import (  # noqa: E402
    KeyUnavailable,
    NeedsUpgrade,
    Private,
    Refused,
    Unverified,
)
from pheasant.persistence.state_store import StateStore  # noqa: E402


def _pack(folder: Path, *, extra: dict | None = None, layers: dict | None = None) -> bytes:
    folder.mkdir(exist_ok=True)
    held = {"documents.parquet": b"d" * 3000, "chunks.parquet": b"c" * 2_500_000, **(layers or {})}
    paths = []
    for name, data in held.items():
        (folder / name).write_bytes(data)
        paths.append(folder / name)
    manifest = container.canonical(
        {
            "type": "KnowledgePack",
            "format": FORMAT,
            "layers": [container.layer_entry(p, optional=p.suffix == ".extra") for p in paths],
            **(extra or {}),
        }
    )
    pair = keys.generate(keys.SIGNING)
    target = io.BytesIO()
    container.write(target, manifest, keys.sign(pair, manifest, "Acme"), paths)
    return target.getvalue()


def test_a_pack_round_trips_and_its_signature_covers_the_manifest(tmp_path: Path) -> None:
    data = _pack(tmp_path / "in")
    out = tmp_path / "out"
    out.mkdir()
    manifest, skipped = container.unpack(io.BytesIO(data), out)
    assert skipped == []
    assert (out / "chunks.parquet").read_bytes() == b"c" * 2_500_000
    _, raw, signature = container.read_head(io.BytesIO(data))
    signer = keys.verify(raw, signature)
    assert signer.publisher == "Acme"
    assert len(signer.fingerprint) == 39
    with pytest.raises(Unverified):
        keys.verify(raw.replace(b"KnowledgePack", b"KnowledgePacK"), signature)
    assert manifest["type"] == "KnowledgePack"


def test_the_same_layers_give_the_same_bytes(tmp_path: Path) -> None:
    paths = []
    for name in ("documents.parquet", "chunks.parquet"):
        (tmp_path / name).write_bytes(b"x")
        paths.append(tmp_path / name)
    first, second = io.BytesIO(), io.BytesIO()
    container.write(first, b"{}", b"{}", paths)
    container.write(second, b"{}", b"{}", paths)
    assert first.getvalue() == second.getvalue()


@pytest.mark.parametrize("where", [700, 5000, 1_000_000])
def test_a_changed_byte_is_never_opened(tmp_path: Path, where: int) -> None:
    data = bytearray(_pack(tmp_path / "in"))
    data[where] ^= 0x01
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises((Unverified, Refused)):
        manifest, _ = container.unpack(io.BytesIO(bytes(data)), out)
        _, raw, signature = container.read_head(io.BytesIO(bytes(data)))
        keys.verify(raw, signature)


def test_a_damaged_layer_is_named(tmp_path: Path) -> None:
    data = bytearray(_pack(tmp_path / "in"))
    data[-300_000] ^= 0x01
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(Unverified, match=r"chunks\.parquet"):
        container.unpack(io.BytesIO(bytes(data)), out)


def test_a_cut_short_file_is_unverified(tmp_path: Path) -> None:
    data = _pack(tmp_path / "in")
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(Unverified):
        container.unpack(io.BytesIO(data[: len(data) // 2]), out)


def test_a_newer_format_says_what_it_needs(tmp_path: Path) -> None:
    data = _pack(tmp_path / "in", extra={"format": NEWEST_FORMAT + 1, "needs": "pheasant 3.0"})
    with pytest.raises(NeedsUpgrade, match=r"pheasant 3\.0"):
        container.read_head(io.BytesIO(data))


def test_an_unknown_optional_layer_is_skipped_and_named(tmp_path: Path) -> None:
    data = _pack(tmp_path / "in", layers={"notes.extra": b"later"})
    out = tmp_path / "out"
    out.mkdir()
    _, skipped = container.unpack(io.BytesIO(data), out)
    assert skipped == ["notes.extra"]
    assert not (out / "notes.extra").exists()


@pytest.mark.parametrize("name", ["../evil.parquet", "/etc/passwd", "a/b.parquet", "C:\\x.f32"])
def test_a_path_outside_its_folder_is_refused(tmp_path: Path, name: str) -> None:
    manifest = json.dumps(
        {
            "type": "KnowledgePack",
            "format": 1,
            "layers": [{"name": name, "bytes": 1, "sha256": "0" * 64}],
        }
    ).encode()
    target = io.BytesIO()
    container.write(target, manifest, b"{}", [])
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(Refused):
        container.unpack(io.BytesIO(target.getvalue()), out)
    assert list(out.iterdir()) == []


def test_a_member_the_manifest_does_not_list_is_refused(tmp_path: Path) -> None:
    data = io.BytesIO(_pack(tmp_path / "in"))
    grown = io.BytesIO()
    with tarfile.open(fileobj=data) as source, tarfile.open(fileobj=grown, mode="w") as target:
        for member in source:
            target.addfile(member, source.extractfile(member))
        link = tarfile.TarInfo("evil.parquet")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        target.addfile(link)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(Refused):
        container.unpack(io.BytesIO(grown.getvalue()), out)


def _sealed(data: bytes, recipients: list) -> bytes:
    target = io.BytesIO()
    writer = envelope.SealedWriter(target, recipients)
    for start in range(0, len(data), 700_001):
        writer.write(data[start : start + 700_001])
    writer.close()
    return target.getvalue()


@pytest.mark.parametrize("size", [0, 10, envelope.FRAME, envelope.FRAME * 2 + 5])
def test_an_encrypted_pack_opens_for_its_recipient_only(size: int) -> None:
    mine, other = keys.generate(keys.OPENING), keys.generate(keys.OPENING)
    data = bytes(i % 251 for i in range(size))
    sealed = _sealed(data, [(None, mine.public)])
    assert envelope.is_sealed(io.BytesIO(sealed))
    assert envelope.SealedReader(io.BytesIO(sealed), mine, None).read() == data
    reader = envelope.SealedReader(io.BytesIO(sealed), mine, "dana@example.com")
    assert b"".join(iter(lambda: reader.read(4096), b"")) == data
    with pytest.raises(Private):
        envelope.SealedReader(io.BytesIO(sealed), other, None)


def test_a_named_person_is_the_only_one_who_opens_it() -> None:
    pair = keys.generate(keys.OPENING)
    sealed = _sealed(b"private", [("Dana@Example.com", pair.public)])
    assert envelope.SealedReader(io.BytesIO(sealed), pair, "dana@example.com").read() == b"private"
    for person in (None, "sam@example.com"):
        with pytest.raises(Private):
            envelope.SealedReader(io.BytesIO(sealed), pair, person)
    assert b"dana" not in sealed.lower()


def test_an_encrypted_pack_cannot_be_cut_or_changed() -> None:
    pair = keys.generate(keys.OPENING)
    sealed = _sealed(b"z" * (envelope.FRAME * 2 + 9), [(None, pair.public)])
    changed = bytearray(sealed)
    changed[-20] ^= 1
    for bad in (sealed[:-40], bytes(changed), sealed[: -(9 + 16 + 5)]):
        with pytest.raises(Unverified):
            envelope.SealedReader(io.BytesIO(bad), pair, None).read()


def test_a_recipient_is_an_address_with_an_optional_person() -> None:
    pair = keys.generate(keys.OPENING)
    address = keys.address_of(pair.public)
    assert keys.parse_recipient(address) == (None, pair.public)
    assert keys.parse_recipient(f"Dana@x.com/{address}") == ("dana@x.com", pair.public)
    for bad in ("dana@x.com", "pkaddr1abc", ""):
        with pytest.raises(ValueError):
            keys.parse_recipient(bad)


def test_the_regions_key_is_made_once_and_kept_sealed(tmp_path: Path) -> None:
    config = PheasantConfig.model_validate(
        {"pheasant": {"name": "kb", "defaults": "standalone", "state_path": str(tmp_path)}}
    )
    state = StateStore()
    state.migrate()
    first = keys.region_key(config, state, keys.SIGNING)
    again = keys.region_key(config, state, keys.SIGNING)
    assert first == again
    held = state.rows("SELECT * FROM pack_keys")[0]
    assert keys.b64(first.private) not in str(dict(held))
    elsewhere = SimpleNamespace(
        security=SimpleNamespace(
            connections=SimpleNamespace(key_env="NOT_SET_HERE", generate_key_file=False)
        ),
        pheasant=SimpleNamespace(state_path=tmp_path / "none"),
    )
    with pytest.raises(KeyUnavailable):
        keys.region_key(elsewhere, state, keys.SIGNING)
