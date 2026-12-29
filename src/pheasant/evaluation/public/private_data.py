from __future__ import annotations

from typing import Any

from pheasant.security.content_guard import CATEGORIES, DETECTORS, Policy, Scanner

KINDS = {
    "CREDIT_CARD": "card_number",
    "IBAN_CODE": "iban",
    "US_SSN": "us_ssn",
    "EMAIL_ADDRESS": "email",
    "PHONE_NUMBER": "phone",
}


def score(samples: tuple[dict[str, Any], ...]) -> dict[str, Any]:
    shipped = Policy()
    everything = Policy(actions={name: "mask" for name in CATEGORIES})
    category = {detector.name: detector.category for detector in DETECTORS}
    default = {kind: shipped.action(category[kind]) != "allow" for kind in KINDS.values()}
    scanners = {
        True: Scanner(shipped, salt="benchmark"),
        False: Scanner(everything, salt="benchmark"),
    }
    found = {
        kind: {"marked": 0, "in_the_clear": 0, "wrongly_masked": 0, "masked_by_default": masked}
        for kind, masked in default.items()
    }
    for sample in samples:
        text = sample["text"]
        masked = {name: scanner.mask_text(text)[0] for name, scanner in scanners.items()}
        marked = {KINDS[span["type"]] for span in sample["spans"] if span["type"] in KINDS}
        for span in sample["spans"]:
            kind = KINDS.get(span["type"])
            if kind:
                value = text[span["start"] : span["end"]]
                found[kind]["marked"] += 1
                found[kind]["in_the_clear"] += value in masked[default[kind]]
        for kind, row in found.items():
            row["wrongly_masked"] += (
                kind not in marked and f"[masked:{kind}]" in masked[default[kind]]
            )
    return {"samples": len(samples), "kinds": found}
