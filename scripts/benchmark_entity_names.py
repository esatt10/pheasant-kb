"""Measure entity merges on an offline snapshot of GLEIF legal entities.

Run with one or more JSON pages. Each page is an array of {id, name,
alternates: [{name, type}]}, projected from lei-records data.id and
attributes.entity.{legalName.name,otherNames}. Use distinct active GENERAL
entities. Never supply identifiers or alternate names to the name resolver
as features. The second arm supplies a directory of current legal names only.
Only aggregate results and a snapshot digest leave this script.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from math import comb
from pathlib import Path

from pheasant.graph.entity_registry import Seeds, resolve


def evaluate(records: dict[str, list[str]], seeds: Seeds | None = None) -> dict:
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    positives = abstained = total = 0
    for identifier, names in records.items():
        positives += comb(len(names), 2)
        total += len(names)
        for name in names:
            match = resolve(name, seeds=seeds)
            if match:
                groups[match.key][identifier] += 1
            else:
                abstained += 1
    predicted = sum(comb(sum(group.values()), 2) for group in groups.values())
    correct = sum(comb(n, 2) for group in groups.values() for n in group.values())
    return {
        "names": total,
        "abstained": abstained,
        "same_id_pairs": positives,
        "different_id_pairs": comb(total, 2) - positives,
        "correct_merges": correct,
        "cross_id_merges": predicted - correct,
        "precision": correct / predicted if predicted else None,
        "duplicate_reduction": correct / positives if positives else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Measure entity merges on an offline snapshot of GLEIF legal entities.\n"
            "\n"
            "Run with one or more JSON pages. Each page is an array of {id, name,\n"
            "alternates: [{name, type}]}, projected from lei-records data.id and\n"
            "attributes.entity.{legalName.name,otherNames}. Use distinct active GENERAL\n"
            "entities. Never supply identifiers or alternate names to the name resolver\n"
            "as features. The second arm supplies a directory of current legal names only.\n"
            "Only aggregate results and a snapshot digest leave this script.\n"
        )
    )
    parser.add_argument("pages", nargs="+", type=Path)
    args = parser.parse_args()
    records = {}
    for path in args.pages:
        for item in json.loads(path.read_text(encoding="utf-8-sig")):
            identifier, legal = item["id"], item["name"]
            if not identifier or not legal or identifier in records:
                raise ValueError("Expected distinct identifiers and nonempty legal names")
            aliases = {a["name"] for a in item["alternates"] if a["name"]}
            records[identifier] = [legal, *sorted(aliases - {legal})]
    if not records:
        raise ValueError("Empty sample")
    digest = hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
    directory = Seeds.from_entries(
        {"id": str(index), "names": [names[0]]} for index, names in enumerate(records.values())
    )
    result = {
        "snapshot_sha256": digest,
        "entities": len(records),
        "names_only": evaluate(records),
        "legal_name_directory": evaluate(records, directory),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
