"""Opt-in evidence delivery. Approvals are operator-owned, never supplied by the caller."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import zipfile
from pathlib import Path

import yaml

from pheasant.security.content_guard import Policy, Scanner
from pheasant.services import builder_questions, companion_worker

PROFILE = "pheasant.question-companion.v1"
MAX_BYTES = 16 * 1024 * 1024
PURPOSES = {"okf", "training", "evaluation"}
UNSAFE = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.|@|bearer\s|private.key|password|api.key)")
KEY = re.compile(r"[A-Za-z0-9_.-]{1,120}")


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def policy():
    path = os.getenv("PHEASANT_COMPANION_RIGHTS_FILE")
    if not path:
        raise ValueError("companion export disabled")
    try:
        raw = Path(path).read_bytes()
        if len(raw) > 1048576:
            raise ValueError
        data = json.loads(raw)
        if (
            data.get("version") != 1
            or not isinstance(data.get("grants"), list)
            or not all(isinstance(g, dict) for g in data["grants"])
        ):
            raise ValueError
        return data
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError("invalid export policy") from exc


def grant_for(config, doc, purpose):
    keys = ("origin", "source", "artifact_id", "source_digest")
    grants = [
        g
        for g in config["grants"]
        if all(g.get(k) == doc[k] for k in keys) and g.get("purpose") == purpose
    ]
    if len(grants) != 1:
        return None
    grant = grants[0]
    if not all(grant.get(k) is True for k in ("retain", "redistribute", "privacy_reviewed")):
        return None
    if not all(
        isinstance(grant.get(k), str) and KEY.fullmatch(grant[k])
        for k in ("license", "family", "domain", "split_group", "approval_id")
    ):
        return None
    if grant["approval_id"] in config.get("revoked", []):
        return None
    if purpose != "okf":
        for other in config["grants"]:
            if other.get("purpose") in PURPOSES - {"okf", purpose} and any(
                other.get(k) == grant[k]
                for k in ("family", "split_group", "artifact_id", "source_digest")
            ):
                return None
    return grant


def records(doc, grant, purpose, scanner):
    for q in doc["questions"]:
        if q["validation"].get("decision") != "supported" or len(q["evidence"]) != 1:
            continue
        e = q["evidence"][0]
        if digest(e["excerpt"].encode()) != e["span_digest"].removeprefix("sha256:"):
            continue
        if purpose == "evaluation":
            # Rewording, a revised answer or a new binding requires a fresh judgment.
            judgment = {
                key: q[key]
                for key in ("id", "label_revision", "answer_revision", "evidence_revision")
            }
            judgment["pair_digest"] = digest(encoded([q["question"], q["minimal_answer"]]))
            approvals = grant.get("adjudicated_pairs")
            if not isinstance(approvals, list) or judgment not in approvals:
                continue
        row = {
            k: q[k]
            for k in (
                "id",
                "label_revision",
                "answer_revision",
                "evidence_revision",
                "question",
                "minimal_answer",
                "language",
                "kind",
                "fidelity",
                "generation",
                "validation",
                "section",
            )
        }
        row.update(
            {
                "schema": PROFILE,
                "revision": doc["source_digest"],
                "source_id": digest(encoded([doc["origin"], doc["source"]])),
                "document_id": digest(encoded([doc["origin"], doc["artifact_id"]])),
                "evidence": [
                    {
                        "chunk_ref": digest(e["chunk_id"].encode()),
                        "span_digest": e["span_digest"],
                        "excerpt": e["excerpt"],
                        "locator": {k: v for k, v in e["locator"].items() if k != "path"},
                    }
                ],
                "rights": {
                    k: grant[k]
                    for k in ("license", "approval_id", "family", "domain", "split_group")
                },
                "purpose": purpose,
                "tier": "human_adjudicated" if purpose == "evaluation" else "machine_checked",
            }
        )
        display = "\n".join(str(row[k]) for k in ("section", "question", "minimal_answer"))
        if (
            UNSAFE.search(encoded(row).decode())
            or scanner.check_text(display + "\n" + e["excerpt"])[1]
        ):
            continue
        yield row


def lines(rows):
    return b"".join(encoded(row) + b"\n" for row in rows)


def markdown(value):
    return re.sub(r"([\\\x60*_\[\]()<>#!|])", r"\\\1", " ".join(value.splitlines()))


def concept(rows):
    first = rows[0]
    name = first["document_id"]
    attachment = name + ".questions.jsonl"
    meta = {
        "type": "Question Companion",
        "title": "Questions for " + name[:12],
        "tags": [first["rights"]["domain"]],
        "sources": [
            {"id": name, "resource": "urn:sha256:" + first["revision"].removeprefix("sha256:")}
        ],
        "x-pheasant-companion": {
            "schema": PROFILE,
            "revision": first["revision"],
            "records_ref": "./" + attachment,
        },
    }
    body = ["[Question index](./index.md)", ""]
    for row in rows:
        e = row["evidence"][0]
        loc = e["locator"]
        body.extend(
            [
                "## " + markdown(row["question"]),
                "",
                markdown(row["minimal_answer"]),
                "",
                f"[Evidence](./{attachment}) · {e['chunk_ref']} · "
                f"UTF-8 [{loc['start']}, {loc['end']})",
                "",
                "> " + markdown(e["excerpt"]),
                "",
            ]
        )
    return {
        name + ".md": (
            "---\n" + yaml.safe_dump(meta, sort_keys=False) + "---\n" + "\n".join(body)
        ).encode(),
        attachment: lines(rows),
    }


def bundle(documents, config, purpose, policies=None):
    if purpose not in PURPOSES:
        raise ValueError("unknown export purpose")
    files = {}
    selected = []
    links = []
    for doc in documents:
        if policies is not None and doc["origin"] not in policies:
            raise ValueError("content policy unavailable")
        scanner = Scanner(
            policies[doc["origin"]] if policies is not None else Policy(), salt="companion-export"
        )
        grant = grant_for(config, doc, purpose)
        if not grant:
            continue
        rows = list(records(doc, grant, purpose, scanner))
        if not rows:
            continue
        selected.extend(rows)
        if len(selected) > 2000:
            raise ValueError("narrow the export scope")
        if purpose == "okf":
            files.update(concept(rows))
            name = rows[0]["document_id"]
            links.append(f"- [Questions for {name[:12]}](./{name}.md)")
    if not selected:
        raise ValueError("no eligible evidence for this purpose")
    if purpose == "okf":
        files["index.md"] = ("# Question index\n\n" + "\n".join(links) + "\n").encode()
    else:
        files["questions.jsonl"] = lines(selected)
    manifest = {
        "version": 1,
        "profile": PROFILE,
        "purpose": purpose,
        "count": len(selected),
        "format": "OKF 0.3" if purpose == "okf" else "JSONL",
        "files": {k: digest(v) for k, v in files.items()},
        "approvals": sorted({r["rights"]["approval_id"] for r in selected}),
    }
    files["manifest.json"] = encoded(manifest)
    if sum(map(len, files.values())) > MAX_BYTES:
        raise ValueError("narrow the export scope")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(zipfile.ZipInfo(name), data)
    return output.getvalue()


def verify_okf(data: bytes, authorized: bytes):
    """Preserve bounded extra metadata, but authenticate all published evidence."""
    scanner = Scanner(Policy(), salt="companion-import")

    class UniqueLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node):
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node)
            if not isinstance(key, str) or key in result:
                raise ValueError("invalid or duplicate metadata key")
            result[key] = loader.construct_object(value_node)
        return result

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate manifest key")
            result[key] = value
        return result

    def extra(value, depth=0):
        if depth > 8:
            raise ValueError("metadata too deep")
        if isinstance(value, dict):
            if len(value) > 100:
                raise ValueError("metadata too large")
            for key, child in value.items():
                if not isinstance(key, str) or not KEY.fullmatch(key):
                    raise ValueError("unsafe metadata key")
                extra(child, depth + 1)
        elif isinstance(value, list):
            if len(value) > 100:
                raise ValueError("metadata too large")
            for child in value:
                extra(child, depth + 1)
        elif isinstance(value, str):
            if len(value) > 4096 or UNSAFE.search(value) or scanner.check_text(value)[1]:
                raise ValueError("unsafe metadata")
        elif value is not None and type(value) not in (bool, int, float):
            raise ValueError("unsafe metadata")
        elif type(value) is float and not math.isfinite(value):
            raise ValueError("unsafe metadata")

    def matches(actual, expected, depth=0):
        if depth > 8:
            raise ValueError("metadata too deep")
        if isinstance(expected, dict):
            if not isinstance(actual, dict) or len(actual) > 100:
                raise ValueError("invalid metadata")
            for key, value in expected.items():
                if key not in actual:
                    raise ValueError("missing authorized metadata")
                matches(actual[key], value, depth + 1)
            for key in actual.keys() - expected.keys():
                if not isinstance(key, str) or not KEY.fullmatch(key):
                    raise ValueError("unsafe metadata key")
                extra(actual[key], depth + 1)
        elif isinstance(expected, list):
            if not isinstance(actual, list) or len(actual) != len(expected):
                raise ValueError("invalid metadata")
            for item, reference in zip(actual, expected, strict=True):
                matches(item, reference, depth + 1)
        elif type(actual) is not type(expected) or actual != expected:
            raise ValueError("authorized metadata changed")

    def markdown_parts(raw):
        if len(raw) > 1048576 or not raw.startswith(b"---\n"):
            raise ValueError("invalid companion profile")
        front, body = raw[4:].split(b"---\n", 1)
        return yaml.load(front, Loader=UniqueLoader), body

    if len(data) > MAX_BYTES + 1048576:
        raise ValueError("bundle too large")
    try:
        with (
            zipfile.ZipFile(io.BytesIO(data)) as z,
            zipfile.ZipFile(io.BytesIO(authorized)) as local,
        ):
            if (
                len(set(z.namelist())) != len(z.namelist())
                or sorted(z.namelist()) != sorted(local.namelist())
                or "index.md" not in z.namelist()
            ):
                raise ValueError("unexpected bundle entries")
            if sum(i.file_size for i in z.infolist()) > MAX_BYTES:
                raise ValueError("bundle too large")
            manifest = json.loads(z.read("manifest.json"), object_pairs_hook=unique_pairs)
            reference_manifest = json.loads(local.read("manifest.json"))
            files = manifest.pop("files")
            reference_manifest.pop("files")
            matches(manifest, reference_manifest)
            if not isinstance(files, dict) or set(files) != set(z.namelist()) - {"manifest.json"}:
                raise ValueError("invalid bundle hashes")
            for name in z.namelist():
                if not KEY.fullmatch(name) or name in {".", ".."}:
                    raise ValueError("unsafe path")
                raw = z.read(name)
                if name == "manifest.json":
                    continue
                if files[name] != digest(raw):
                    raise ValueError("bundle hash mismatch")
                if name.endswith(".md") and name != "index.md":
                    fields, body = markdown_parts(raw)
                    reference_fields, reference_body = markdown_parts(local.read(name))
                    if body != reference_body:
                        raise ValueError("bundle body changed")
                    matches(fields, reference_fields)
                    ext = fields["x-pheasant-companion"]
                    if (
                        fields["type"] != "Question Companion"
                        or ext["schema"] != PROFILE
                        or ext["records_ref"] != "./" + name[:-3] + ".questions.jsonl"
                    ):
                        raise ValueError("invalid companion profile")
                elif raw != local.read(name):
                    raise ValueError("bundle no longer matches approved evidence")
    except (zipfile.BadZipFile, KeyError, yaml.YAMLError, UnicodeError, TypeError) as exc:
        raise ValueError("invalid bundle") from exc
    return data


def export(fluid, actor, composition_id, purpose, origins):
    config = policy()
    docs, binding = builder_questions._snapshot(fluid, actor, composition_id, None, origins)
    context = getattr(fluid, "context", None)
    if context is None or getattr(context, "config", None) is None:
        raise ValueError("content policy unavailable")
    policies = {
        origin: companion_worker.content_policy(fluid.state, context.config, origin)
        for origin in {doc["origin"] for doc in docs}
    }
    data = bundle(docs, config, purpose, policies)
    if purpose == "okf":
        verify_okf(data, data)
    if (
        (docs, binding) != builder_questions._snapshot(fluid, actor, composition_id, None, origins)
        or (config != policy())
        or policies
        != {
            origin: companion_worker.content_policy(fluid.state, context.config, origin)
            for origin in policies
        }
    ):
        raise ValueError("export authorization changed")
    return data
