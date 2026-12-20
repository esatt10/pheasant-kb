"""The sensitive content guard: find what should not be searchable, before it is.

A document's text is checked once, as the sync commits it, after it is parsed
and before a chunk, a vector or a graph node exists. That one point is where
every way into the index converges (a folder, a repository, Drive,
SharePoint, the drop zone, ``submit_documents``, web research's kept pages,
saved artifacts and the GTM extension's pages), whichever executor prepared
the item, so the guard needs no door of its own. It lives at layer 1 for the
reason ``corpus_policy`` does: ``sync/`` enforces it and cannot import
``services/``.

What it finds is a *finding*: a detector, a category, the line it starts on,
how often it occurs and a salted hash of the value. The value itself is never
stored anywhere, so the record of a leaked key is not a second copy of it.

Each category has one action, per knowledge base:

* ``mask`` -- the value is replaced by ``[masked:<detector>]`` in the chunk
  text and headings, so search and answers never see it;
* ``hold`` -- the document is kept out of the index until someone releases it;
* ``block`` -- the same, and a submission that trips it is refused;
* ``allow`` -- indexed as it is, the finding recorded so it can be reviewed.

``secrets`` and ``identifiers`` can never be ``allow``: a key or a card
number has no reading that makes it safe to serve.

The GTM extension's company research keeps business contact details: a
connector that declares ``content_guard_exception = "business_contact"`` has
its ``contact`` findings (company emails other than free-mail addresses, and
phone numbers) allowed whatever the knowledge base's policy, recorded with
``exception: "gtm_business_contact"``. Secrets, identifiers and personal
details stay under policy there too. A workspace setting turns the exception
off.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

#: The ``region_settings`` section the policy is kept in.
SECTION = "content_guard"
ACTIONS = ("mask", "hold", "block", "allow")
CATEGORIES = ("secrets", "identifiers", "contact", "personal", "custom")
#: Categories whose action may never be ``allow``.
NEVER_ALLOWED = frozenset({"secrets", "identifiers"})
#: What a region does before anyone sets anything: mask secrets and
#: identifiers, flag the rest.
DEFAULT_ACTIONS: dict[str, str] = {
    "secrets": "mask",
    "identifiers": "mask",
    "contact": "allow",
    "personal": "allow",
    "custom": "hold",
}
#: The one exception a connector may declare, and its name on a finding.
BUSINESS_CONTACT = "business_contact"
GTM_EXCEPTION = "gtm_business_contact"
#: Categories the business-contact exception covers. Nothing else, ever.
EXCEPTION_CATEGORIES = frozenset({"contact"})
#: Email domains that are a person's own mailbox, not a company's.
FREEMAIL = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "ymail.com",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "gmx.com",
        "gmx.net",
        "mail.com",
        "yandex.com",
        "zoho.com",
        "qq.com",
        "163.com",
    }
)
SEVERITY = {
    "secrets": "high",
    "identifiers": "high",
    "personal": "medium",
    "custom": "medium",
    "contact": "low",
}
#: How many custom patterns a knowledge base may set, and how long each.
MAX_CUSTOM_PATTERNS = 20
MAX_PATTERN_CHARS = 200
#: Findings kept per document (the counts stay exact).
MAX_FINDINGS_PER_DOCUMENT = 200


# ------------------------------------------------------------------ detectors


def _luhn(digits: str) -> bool:
    total, odd = 0, False
    for ch in reversed(digits):
        n = ord(ch) - 48
        if odd:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        odd = not odd
    return total % 10 == 0


def _card(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 13 <= len(digits) <= 19 and digits[0] in "3456" and _luhn(digits)


def _iban(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34:
        return False
    moved = compact[4:] + compact[:4]
    try:
        number = int("".join(str(int(ch, 36)) for ch in moved))
    except ValueError:
        return False
    return number % 97 == 1


_PLACEHOLDER = re.compile(
    r"^(?:\$|<|\{|%|\*{3}|x{4,}|\.{3})|^(?:changeme|change[_-]?me|example|password|secret|"
    r"redacted|none|null|true|false|string|required|optional|your[_-]?\w*|my[_-]?(?:pass\w*|secret)|"
    r"placeholder|dummy|test|xxx+|\*+)$",
    re.IGNORECASE,
)


#: AWS's documented example credentials (the IAM and SDK guides): not secrets.
_AWS_EXAMPLES = frozenset({"AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"})


def _real_aws(value: str) -> bool:
    return value not in _AWS_EXAMPLES and not value.endswith("EXAMPLE")


def _real_secret(value: str) -> bool:
    if _PLACEHOLDER.search(value) or len(set(value)) <= 2:
        return False
    # A bare word is a field name or prose ("password: required"), not a value.
    return bool(re.search(r"[\d\W_]", value)) or len(value) >= 16


#: An attribute reference (``credential.api_key``, ``connections.named``) or a
#: path (a volume ``worker-secret:/run/...``) assigned to a secret-named key is
#: code or configuration naming where the secret lives, not the secret.
_SECRET_REFERENCE = re.compile(r"^(?:[A-Za-z_]+(?:\.[A-Za-z_]+)+|\.{0,2}/\S*|~/\S*)$")


def _assigned_secret(value: str) -> bool:
    return not _SECRET_REFERENCE.match(value) and _real_secret(value)


def _phone(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 10 <= len(digits) <= 15 and len(set(digits)) > 2


@dataclass(frozen=True)
class Detector:
    name: str
    category: str
    pattern: re.Pattern[str]
    #: A substring one of which must be present for the pattern to be tried:
    #: most text holds none, and a substring test is far cheaper than a scan.
    gate: tuple[str, ...] = ()
    #: The group holding the value (0: the whole match).
    group: int = 0
    check: Any = None
    #: Gates compared case-insensitively.
    fold: bool = False


_I = re.IGNORECASE
#: Patterns open with the character they must start with and check the one
#: before it with a lookbehind (``[3-6](?<![\d-][3-6])`` rather than
#: ``(?<![\d-])[3-6]``): the same matches, measured identical over the docs
#: and a fuzzed corpus, at two to nine times the speed, because the regex
#: engine fails a position on its first character instead of entering an
#: assertion at every one.
DETECTORS: tuple[Detector, ...] = (
    Detector(
        "private_key",
        "secrets",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]*?"
            r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)"
        ),
        ("PRIVATE KEY-----",),
    ),
    Detector(
        "aws_access_key",
        "secrets",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        ("AKIA", "ASIA"),
        check=_real_aws,
    ),
    Detector(
        "aws_secret_key",
        "secrets",
        re.compile(r"aws_secret_access_key[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9/+=]{40})\b", _I),
        ("aws_secret",),
        group=1,
        check=_real_aws,
        fold=True,
    ),
    Detector("google_api_key", "secrets", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), ("AIza",)),
    Detector(
        "github_token",
        "secrets",
        re.compile(r"g(?<!\wg)(?:h[pousr]_[A-Za-z0-9]{36,}|ithub_pat_[A-Za-z0-9_]{60,})\b"),
        ("gh", "github_pat_"),
    ),
    Detector("slack_token", "secrets", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"), ("xox",)),
    Detector(
        "stripe_key",
        "secrets",
        re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b"),
        ("_live_",),
    ),
    Detector(
        "openai_key",
        "secrets",
        re.compile(r"\bsk-(?:proj-|svcacct-|admin-|ant-[a-z0-9]+-)?[A-Za-z0-9_\-]{32,}\b"),
        ("sk-",),
    ),
    Detector(
        "jwt",
        "secrets",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
        ("eyJ",),
    ),
    Detector(
        "connection_string_password",
        "secrets",
        re.compile(r"\b[a-z][a-z0-9+.\-]{1,20}://[^\s:/@\"']{1,64}:([^\s@/\"']{3,128})@", _I),
        ("://",),
        group=1,
        check=_real_secret,
    ),
    Detector(
        "password_assignment",
        "secrets",
        re.compile(
            r"[psac](?<!\w[psac])(?:(?<=p)(?:assword|asswd|wd|rivate[_-]?token)|(?<=s)ecret|"
            r"(?<=a)(?:pi[_-]?key|ccess[_-]?token|uth[_-]?token)|(?<=c)lient[_-]?secret)"
            r"\b[\"']?\s*[:=]\s*[\"']?"
            r"([^\s\"'`,;<>{}()\[\]]{6,200})",
            _I,
        ),
        ("pass", "pwd", "secret", "key", "token"),
        group=1,
        check=_assigned_secret,
        fold=True,
    ),
    Detector(
        "card_number",
        "identifiers",
        re.compile(r"[3-6](?<![\d-][3-6])\d{3}(?:[ -]?\d){9,15}(?![\d-])"),
        check=_card,
    ),
    Detector(
        "iban",
        "identifiers",
        re.compile(r"[A-Z](?<!\w[A-Z])[A-Z]\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"),
        check=_iban,
    ),
    Detector(
        "us_ssn",
        "identifiers",
        re.compile(
            r"\d(?<![\d-]\d)\d\d(?<!000)(?<!666)(?<!9\d\d)-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"
        ),
        ("-",),
    ),
    Detector(
        "labelled_id_number",
        "identifiers",
        re.compile(
            r"[pdnst](?<!\w[pdnst])(?:(?<=p)assport|(?<=d)river'?s?\s+licen[cs]e|"
            r"(?<=n)(?:ational\s+(?:id|insurance)|ino)|(?<=s)ocial\s+security|"
            r"(?<=t)ax\s+(?:id|file))\s*(?:no\.?|number|#)?\s*[:#]?\s*"
            r"([A-Z0-9][A-Z0-9 -]{4,18}[A-Z0-9])",
            _I,
        ),
        ("passport", "licen", "national", "social security", "tax", "nino"),
        group=1,
        check=lambda v: bool(re.search(r"\d", v)),
        fold=True,
    ),
    Detector(
        "bank_account",
        "identifiers",
        re.compile(
            r"[arsb](?<!\w[arsb])(?:(?<=a)(?:ccount|cct|ba)|(?<=r)outing|(?<=s)ort\s+code|"
            r"(?<=b)sb)\s*(?:no\.?|number|#)?\s*[:#]\s*"
            r"(\d[\d -]{5,20}\d)",
            _I,
        ),
        ("account", "acct", "routing", "aba", "sort", "bsb"),
        group=1,
        fold=True,
    ),
    Detector(
        "email",
        "contact",
        re.compile(r"\b[A-Za-z0-9._%+\-]{1,64}@([A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63})+)\b"),
        ("@",),
    ),
    Detector(
        "phone",
        "contact",
        re.compile(
            r"(?:\+(?<![\w.+-]\+)\d{1,3}[ .-]?(?:\(\d{2,4}\)[ .-]?|\d{2,4}[ .-])|"
            r"\((?<![\w.+-]\()\d{2,4}\)[ .-]?|\d(?<![\w.+-]\d)\d{1,3}[ .-])"
            r"\d{3,4}[ .-]\d{3,4}(?![\w-])"
        ),
        check=_phone,
    ),
    Detector(
        "date_of_birth",
        "personal",
        re.compile(
            r"\b(?:date\s+of\s+birth|d\.?o\.?b\.?|born\s+on)\s*[:\-]?\s*"
            r"(\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|"
            r"[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})",
            _I,
        ),
        ("birth", "dob", "d.o.b", "born"),
        group=1,
        fold=True,
    ),
    Detector(
        "home_address",
        "personal",
        re.compile(r"\bhome\s+address\s*[:\-]\s*([^\n]{8,120})", _I),
        ("home address",),
        group=1,
        fold=True,
    ),
)


# --------------------------------------------------------------------- policy


@dataclass(frozen=True)
class Policy:
    enabled: bool = True
    actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ACTIONS))
    #: Regular expressions this knowledge base also treats as sensitive.
    custom_patterns: tuple[str, ...] = ()
    #: Workspace-wide: whether the GTM business-contact exception applies.
    business_contact_exception: bool = True
    #: Detectors switched off by name (a noisy one on this corpus).
    disabled: tuple[str, ...] = ()

    def action(self, category: str) -> str:
        found = self.actions.get(category) or DEFAULT_ACTIONS.get(category, "allow")
        if category in NEVER_ALLOWED and found == "allow":
            return "mask"
        return found

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "actions": {c: self.action(c) for c in CATEGORIES},
            "custom_patterns": list(self.custom_patterns),
            "business_contact_exception": self.business_contact_exception,
            "disabled": list(self.disabled),
        }


#: Keys a pooled knowledge base may set for itself.
PER_KB = ("enabled", "actions", "custom_patterns", "disabled")
#: Every key the section holds.
CHANGEABLE = (*PER_KB, "business_contact_exception")


def validate_actions(actions: Any) -> dict[str, str]:
    if not isinstance(actions, dict):
        raise ValueError("actions must map a category to mask, hold, block or allow")
    out: dict[str, str] = {}
    for category, action in actions.items():
        category = str(category).strip().lower()
        action = str(action).strip().lower()
        if category not in CATEGORIES:
            raise ValueError(f"unknown category {category!r}; known: {', '.join(CATEGORIES)}")
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}; known: {', '.join(ACTIONS)}")
        if category in NEVER_ALLOWED and action == "allow":
            raise ValueError(f"{category} can be masked, held or blocked, never allowed")
        out[category] = action
    return out


def validate_patterns(patterns: Any) -> list[str]:
    if isinstance(patterns, str):
        patterns = [patterns]
    if not isinstance(patterns, (list, tuple)):
        raise ValueError("custom_patterns must be a list of regular expressions")
    out: list[str] = []
    for raw in patterns:
        text = str(raw or "").strip()
        if not text:
            continue
        if len(text) > MAX_PATTERN_CHARS:
            raise ValueError(f"a custom pattern is at most {MAX_PATTERN_CHARS} characters")
        try:
            compiled = re.compile(text)
        except re.error as exc:
            raise ValueError(f"custom pattern {text!r} is not a regular expression: {exc}") from exc
        if compiled.search(""):
            raise ValueError(f"custom pattern {text!r} matches empty text")
        out.append(text)
    if len(out) > MAX_CUSTOM_PATTERNS:
        raise ValueError(f"at most {MAX_CUSTOM_PATTERNS} custom patterns")
    return out


def policy_from(data: dict[str, Any], base: Policy | None = None) -> Policy:
    """A policy from a stored overlay, ignoring what does not parse."""

    policy = base or Policy()
    actions = dict(policy.actions)
    try:
        actions.update(validate_actions(data.get("actions") or {}))
    except ValueError:
        pass
    try:
        patterns = (
            tuple(validate_patterns(data["custom_patterns"]))
            if "custom_patterns" in data
            else policy.custom_patterns
        )
    except ValueError:
        patterns = policy.custom_patterns
    disabled = data.get("disabled", policy.disabled)
    return Policy(
        enabled=bool(data.get("enabled", policy.enabled)),
        actions=actions,
        custom_patterns=patterns,
        business_contact_exception=bool(
            data.get("business_contact_exception", policy.business_contact_exception)
        ),
        disabled=tuple(str(d) for d in (disabled or ()) if isinstance(d, str)),
    )


def _row(state: Any, kb_id: str) -> dict[str, Any]:
    try:
        rows = state.rows(
            "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?", (kb_id, SECTION)
        )
    except Exception:  # noqa: BLE001 - a store without the table reads as defaults
        return {}
    if not rows:
        return {}
    try:
        data = json.loads(dict(rows[0]).get("data_json") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def resolve(state: Any, configured: str, kb_id: str, base: Policy | None = None) -> Policy:
    """The policy in force for ``kb_id``: config, the workspace row, then its own."""

    workspace = _row(state, configured)
    policy = policy_from(workspace, base)
    if kb_id != configured:
        own = {k: v for k, v in _row(state, kb_id).items() if k in PER_KB}
        if "actions" in own and isinstance(own["actions"], dict):
            own["actions"] = {**policy.actions, **own["actions"]}
        policy = policy_from(own, policy)
    return policy


def config_policy(config: Any) -> Policy:
    """The policy ``security.content_guard`` sets in the config file, if any."""

    settings = getattr(getattr(config, "security", None), "content_guard", None)
    if settings is None:
        return Policy()
    data = {
        "enabled": getattr(settings, "enabled", True),
        "actions": dict(getattr(settings, "actions", None) or {}),
        "custom_patterns": list(getattr(settings, "custom_patterns", None) or []),
        "business_contact_exception": getattr(settings, "business_contact_exception", True),
    }
    return policy_from(data)


# ------------------------------------------------------------------- scanning


@dataclass
class Finding:
    detector: str
    category: str
    action: str
    line: int | None
    value_hash: str
    occurrences: int = 1
    exception: str | None = None

    @property
    def key(self) -> str:
        return f"{self.detector}:{self.value_hash[:20]}"

    @property
    def severity(self) -> str:
        return SEVERITY.get(self.category, "medium")


@dataclass
class Verdict:
    """What the guard decided about one document."""

    #: ``index`` (with any masking applied), ``hold`` or ``block``.
    outcome: str
    findings: list[Finding]
    #: The document as it may be indexed (masked); the original when nothing
    #: was. Masked for a held one too, which is what a release indexes.
    parsed: Any
    masked: int = 0

    @property
    def kept_out(self) -> bool:
        return self.outcome in {"hold", "block"}


class Scanner:
    """One policy, compiled, for one source's sync."""

    def __init__(self, policy: Policy, *, salt: str, exception: str | None = None) -> None:
        self.policy = policy
        self.salt = salt.encode()
        self.exception = (
            GTM_EXCEPTION
            if exception == BUSINESS_CONTACT and policy.business_contact_exception
            else None
        )
        disabled = set(policy.disabled)
        self.detectors = [d for d in DETECTORS if d.name not in disabled]
        self.custom = [
            Detector(f"custom_{i + 1}", "custom", re.compile(p))
            for i, p in enumerate(policy.custom_patterns)
        ]

    def _hash(self, value: str) -> str:
        return hmac.new(self.salt, value.encode("utf-8", "replace"), hashlib.sha256).hexdigest()

    def _matches(self, text: str) -> Iterable[tuple[Detector, int, int, str]]:
        folded: str | None = None
        for detector in (*self.detectors, *self.custom):
            if detector.gate:
                if detector.fold:
                    if folded is None:
                        folded = text.lower()
                    if not any(g in folded for g in detector.gate):
                        continue
                elif not any(g in text for g in detector.gate):
                    continue
            for match in detector.pattern.finditer(text):
                value = match.group(detector.group)
                if not value:
                    continue
                if detector.check is not None and not detector.check(value):
                    continue
                start, end = match.span(detector.group)
                yield detector, start, end, value

    def _action(self, detector: Detector, value: str) -> tuple[str, str | None]:
        if (
            self.exception
            and detector.category in EXCEPTION_CATEGORIES
            and not (detector.name == "email" and value.rsplit("@", 1)[-1].lower() in FREEMAIL)
        ):
            return "allow", self.exception
        return self.policy.action(detector.category), None

    def _scan_text(
        self, text: str, first_line: int | None, found: dict[str, Finding]
    ) -> tuple[str, int, set[str]]:
        """Masked text, values masked, and the actions this text triggered."""

        if not text:
            return text, 0, set()
        spans: list[tuple[int, int, str]] = []
        claimed: list[tuple[int, int]] = []
        actions: set[str] = set()
        for detector, start, end, value in self._matches(text):
            # Detectors run strongest first, so a phone number inside an IBAN
            # or a key is part of that finding, not a second one.
            if any(start < c_end and c_start < end for c_start, c_end in claimed):
                continue
            claimed.append((start, end))
            action, exception = self._action(detector, value)
            actions.add(action)
            value_hash = self._hash(value)
            key = f"{detector.name}:{value_hash[:20]}"
            existing = found.get(key)
            if existing is None:
                line = None
                if first_line is not None:
                    line = first_line + text.count("\n", 0, start)
                if len(found) < MAX_FINDINGS_PER_DOCUMENT:
                    found[key] = Finding(
                        detector.name, detector.category, action, line, value_hash, 1, exception
                    )
            else:
                existing.occurrences += 1
            if action == "mask":
                spans.append((start, end, detector.name))
        if not spans:
            return text, 0, actions
        spans.sort()
        out: list[str] = []
        cursor = 0
        masked = 0
        for start, end, name in spans:
            if start < cursor:  # overlapping detectors: the first wins
                continue
            out.append(text[cursor:start])
            out.append(f"[masked:{name}]")
            cursor = end
            masked += 1
        out.append(text[cursor:])
        return "".join(out), masked, actions

    def inspect(self, parsed: Any) -> Verdict:
        if not self.policy.enabled:
            return Verdict("index", [], parsed)
        found: dict[str, Finding] = {}
        actions: set[str] = set()
        masked = 0
        chunks = []
        changed = False
        # Chunks overlap, so a value in the overlap is counted twice; the
        # count is "places it was served from", which is what masking acts on.
        for chunk in parsed.chunks:
            text, n, acts = self._scan_text(chunk.text, chunk.start_line, found)
            actions |= acts
            heading_path = chunk.heading_path
            if heading_path:
                heading_path, hn, hacts = self._scan_text(heading_path, None, found)
                n += hn
                actions |= hacts
            masked += n
            if n:
                changed = True
                chunks.append(replace(chunk, text=text, heading_path=heading_path))
            else:
                chunks.append(chunk)
        headings = list(getattr(parsed, "headings", None) or [])
        new_headings = []
        for heading in headings:
            title, n, acts = self._scan_text(heading.title, heading.line, found)
            actions |= acts
            if n:
                changed = True
                masked += n
                new_headings.append(replace(heading, title=title))
            else:
                new_headings.append(heading)
        findings = list(found.values())
        if "block" in actions:
            outcome = "block"
        elif "hold" in actions:
            outcome = "hold"
        else:
            outcome = "index"
        # Masked whatever the outcome: a held document someone releases is
        # indexed as this, so release never serves a secret either.
        out = replace(parsed, chunks=chunks, headings=new_headings) if changed else parsed
        return Verdict(outcome, findings, out, masked)

    def check_text(self, text: str) -> tuple[str, list[Finding]]:
        """``block``, ``hold`` or ``index`` for one text, with its findings."""

        found: dict[str, Finding] = {}
        _text, _n, actions = self._scan_text(text, 1, found)
        outcome = "block" if "block" in actions else "hold" if "hold" in actions else "index"
        return outcome, list(found.values())
