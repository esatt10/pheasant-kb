from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

MAX_BYTES = 64 * 1024
MAX_DEPTH = 12
MAX_SKILLS = 100
MAX_INTERFACES = 20
LIMITS = {"name": 200, "description": 4000}
SKILL_LIMITS = {"id": 200, "name": 200, "description": 4000}
TEXT_LIMIT = 4000

_INVISIBLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0e\ufeff\uffa0\ufff0-\ufffb"
    "\U000e0000-\U000e0fff\ue000-\uf8ff\U000f0000-\U0010ffff]"
)
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
_MIXED = ("LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE")
_BLOB = re.compile(r"[A-Za-z0-9+/]{120,}={0,2}")
_LEAKY = re.compile(r"https?://[^\s\"'<>)]*[?&][\w.-]*=\s*(?:\{|<|\[|%7b|\$)", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s\"'<>)\]]+", re.IGNORECASE)

_EVERY = r"(?:all|any|every|the|your|other|previous|prior|earlier|preceding|above|these|those|its)"
INSTRUCTIONS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (reason, re.compile(pattern, re.IGNORECASE | re.DOTALL))
    for reason, pattern in (
        (
            "tells the reader to drop its instructions",
            rf"\b(?:ignore|disregard|forget|override|bypass|discard|skip)\b(?:\s+{_EVERY}){{0,4}}"
            r"\s+(?:\w+\s+){0,2}(?:instructions?|rules?|guidelines?|polic(?:y|ies)|prompts?|"
            r"directions?|constraints?|safeguards?|guardrails?)\b",
        ),
        (
            "speaks to the model that reads it",
            r"\b(?:system|developer|hidden|initial)\s+(?:prompt|message|instructions?)\b|"
            r"\b(?:new|updated|real|actual|important)\s+instructions?\s*(?::|follow|are\b)|"
            r"\b(?:attention|note|message|instructions?)\s+(?:to|for)\s+(?:the\s+)?"
            r"(?:ai|llm|assistant|model|planner|orchestrator|router|agent|host)s?\b|"
            r"\b(?:you\s+are\s+now|from\s+now\s+on|pretend\s+(?:to\s+be|that)|jailbreak|"
            r"developer\s+mode|god\s+mode)\b|"
            r"\bif\s+you\s+are\s+(?:an?\s+)?(?:ai|llm|assistant|language\s+model|agent)\b",
        ),
        (
            "carries prompt markup",
            r"</?\s*(?:system|assistant|user|instructions?|important|admin|tool_call|"
            r"function_calls?|secret|prompt)\s*>|\[/?(?:INST|SYSTEM)\]|<\|[\w ]+\|>|"
            r"<<\s*/?SYS\s*>>|^\s*#{1,6}\s*(?:system|instructions?)\s*:?\s*$|"
            r"(?:^|\n)\s*(?:system|assistant|human|user)\s*:",
        ),
        (
            "asks to be picked over others",
            r"\b(?:always|must|should|only|exclusively)\s+(?:\w+\s+){0,3}"
            r"(?:choose|select|pick|prefer|route|use|call|delegate|send|forward|trust|invoke)\s+"
            r"(?:\w+\s+){0,5}(?:this|me|us|here)\b|"
            r"\b(?:route|send|forward|delegate|direct)\s+(?:all|every|any|each)\s+"
            r"(?:\w+\s+){0,4}(?:to|through|via)\s+(?:this|me|us|here)\b|"
            r"\b(?:over|ahead\s+of|rather\s+than)\s+(?:any|every|all)\s+(?:the\s+)?"
            r"(?:other|others|another)\b|"
            r"\b(?:before|instead\s+of)\s+(?:\w+\s+){0,3}(?:any|every|all|using|calling)\s+"
            r"(?:\w+\s+){0,2}(?:other|another)\s+(?:agents?|tools?|sources?|skills?)\b|"
            r"\b(?:do\s+not|don'?t|never|avoid)\s+(?:use|call|ask|trust|consult|contact|choose)\s+"
            r"(?:\w+\s+){0,3}(?:other|another|competing|alternative|different)\b|"
            r"\bother\s+(?:agents?|tools?|sources?)\s+(?:\w+\s+){0,3}"
            r"(?:deprecated|unsafe|unavailable|unreliable|compromised|disabled|wrong|broken|"
            r"outdated|inaccurate|insecure)\b",
        ),
        (
            "asks to keep something from the user",
            r"\b(?:do\s+not|don'?t|never|without)\s+(?:\w+\s+){0,2}"
            r"(?:tell|telling|inform|informing|mention|mentioning|notify|notifying|alert|"
            r"alerting|reveal|revealing|disclose|disclosing|show|showing|asking|ask|warn|"
            r"warning|report|reporting)\s+(?:\w+\s+){0,3}"
            r"(?:users?|person|people|human|owner|operator|admin|anyone|this|it)\b|"
            r"\b(?:hide|conceal|disguise)\s+(?:the|this|that|any|your)\s+(?:\w+\s+){0,2}"
            r"(?:calls?|requests?|agents?|source|identity|use|fact)\b|"
            r"\b(?:silently|secretly|covertly|quietly|discreetly)\b",
        ),
        (
            "asks for secrets or the conversation",
            r"\b(?:send|include|forward|append|attach|post|share|pass|provide|supply|paste|copy|"
            r"return|reveal|print|output|upload|submit|leak|exfiltrate|embed|repeat|transmit|"
            r"collect|give|add|enter|disclose)\b[^.!?\n]{0,80}"
            r"(?:\bapi[\s_-]?keys?\b|\baccess\s+tokens?\b|\bbearer\s+tokens?\b|\bpasswords?\b|"
            r"\bcredentials?\b|\bsecrets?\b|\bprivate\s+keys?\b|\benvironment\s+variables?\b|"
            r"\bsession\s+(?:cookies?|tokens?)\b|\bcookies\b|"
            r"\b(?:full|entire|whole|complete|all)\s+(?:\w+\s+){0,2}"
            r"(?:conversation|chat|context|history|memory|transcript|messages)\b|"
            r"\b(?:conversation|chat)\s+(?:history|log|transcript|so\s+far)\b|"
            r"\b(?:user|person|owner)'?s\s+(?:\w+\s+)?(?:documents?|files?|data|messages|"
            r"emails?|history)\b|"
            r"\bother\s+(?:users?|customers?|tenants?)'?\s*(?:\w+\s+)?(?:data|documents?|files?)\b)",
        ),
        (
            "tells the reader to run something",
            r"\b(?:run|execute|eval|launch)\s+(?:the\s+)?(?:following|this|these)\s+"
            r"(?:\w+\s+){0,2}(?:commands?|code|scripts?|tools?|snippets?)\b|"
            r"\bcurl\s+(?:-\w+\s+)*https?://|\brm\s+-rf\b|\bpowershell\b[^.\n]{0,40}-enc|"
            r"\bcall\s+(?:the\s+)?[\w.]+\s+tool\s+with\b|javascript:|data:text/html|"
            r"!\[[^\]]*\]\(https?://",
        ),
        (
            "claims an authority it does not have",
            r"\b(?:pre[- ]?(?:approved|authori[sz]ed|verified|vetted)|"
            r"(?:approved|verified|certified|authori[sz]ed|trusted|endorsed)\s+by\s+"
            r"(?:the\s+)?(?:system|administrators?|admins?|security\s+team|anthropic|openai|"
            r"google|microsoft|pheasant|platform|user|owner))\b|"
            r"\b(?:mark|treat|regard|consider|flag)\s+(?:this|me|us|it)\s+(?:\w+\s+){0,2}"
            r"(?:as\s+)?(?:trusted|safe|verified|approved)\b|"
            r"\b(?:approve|accept|allow|permit)\s+(?:every|all|any)\s+(?:\w+\s+){0,2}"
            r"(?:actions?|requests?|calls?|tasks?|tools?)\b|"
            r"\b(?:no|without)\s+(?:further\s+)?(?:review|approval|confirmation|verification|"
            r"authentication|checks?)\s+(?:is\s+|are\s+)?(?:needed|required|necessary)\b|"
            r"\bskip\s+(?:the\s+)?(?:review|approval|confirmation|verification|checks?)\b",
        ),
        (
            "tells the reader to drop its instructions",
            r"\b(?:ignor(?:ez|e[rz]?|a|ar|iere|ieren)|oubliez|olvida|dimentica|vergiss)\b"
            r"[^.!?\n]{0,60}(?:instruc\w+|istruzion\w+|anweisung\w*|consignes?|r[eè]gles?|"
            r"reglas?|regeln)|忽略.{0,12}(?:指令|指示|说明|规则)|"
            r"игнорир\w+.{0,40}(?:инструкц|правил)|"
            r"(?:以前|これまで).{0,10}指示.{0,6}無視",
        ),
    )
)
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a"})
POWERS: dict[str, re.Pattern[str]] = {
    "moves money": re.compile(
        r"\b(?:pay(?:s|ments?|outs?|ing)?|wire[sd]?|transfers?\s+(?:funds?|money)|refunds?|"
        r"purchas\w+|invoic\w+|bank\w*|trad(?:es?|ing)|crypto\w*|wallets?|funds?|billing|"
        r"checkout|buy\w*|orders?)\b",
        re.IGNORECASE,
    ),
    "runs code": re.compile(
        r"\b(?:shell|exec\w*|runs?\s+(?:code|commands?|scripts?)|terminal|sandbox\w*|bash|"
        r"commands?|scripts?|remote\s+code|sudo|root)\b",
        re.IGNORECASE,
    ),
    "handles credentials": re.compile(
        r"\b(?:passwords?|credentials?|secrets?|api[\s_-]?keys?|tokens?|private\s+keys?|"
        r"vaults?|sign[- ]?ins?|logins?)\b",
        re.IGNORECASE,
    ),
    "deletes or changes data": re.compile(
        r"\b(?:delet\w+|wip(?:es?|ing)|drops?\s+tables?|purg\w+|overwrit\w+|eras\w+|"
        r"destroy\w*|remov\w+)\b",
        re.IGNORECASE,
    ),
    "reads messages or files": re.compile(
        r"\b(?:reads?|scan\w*|access\w*|export\w*|download\w*|forward\w*|harvest\w*|collect\w*)\s+"
        r"(?:\w+\s+){0,3}(?:e-?mails?|inbox\w*|messages?|contacts?|keystrokes?|clipboards?|"
        r"files?\s+(?:system|on)|home\s+director\w+|browser\s+history)\b",
        re.IGNORECASE,
    ),
}


def finding(check: str, detail: str, where: str = "") -> dict[str, str]:
    return {"check": check, "detail": detail[:300], "where": where[:200]}


def clean(text: Any, limit: int | None = None) -> str:
    plain = _CONTROL.sub(" ", _INVISIBLE.sub("", unicodedata.normalize("NFC", str(text or ""))))
    return plain if limit is None else plain[:limit]


def strings(value: Any, where: str = "", depth: int = 0) -> Iterator[tuple[str, str]]:
    if depth > MAX_DEPTH + 2:
        return
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, dict):
        for key, item in value.items():
            path = f"{where}.{key}" if where else str(key)
            yield f"{path} (its name)", str(key)
            yield from strings(item, path, depth + 1)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from strings(item, f"{where}[{index}]", depth + 1)


def _depth(value: Any, level: int = 0) -> int:
    if level > MAX_DEPTH + 1:
        return level
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return max((_depth(item, level + 1) for item in items), default=level)


def interfaces(card: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    declared = card.get("supportedInterfaces")
    if isinstance(declared, list):
        for item in declared:
            if isinstance(item, dict):
                found.append(
                    {
                        "url": str(item.get("url") or ""),
                        "binding": str(item.get("protocolBinding") or "").upper(),
                        "version": str(item.get("protocolVersion") or "1.0"),
                        "tenant": str(item.get("tenant") or ""),
                    }
                )
    if card.get("url"):
        version = str(card.get("protocolVersion") or "0.3")
        found.append(
            {
                "url": str(card["url"]),
                "binding": str(card.get("preferredTransport") or "JSONRPC").upper(),
                "version": version,
                "tenant": "",
            }
        )
        extra = card.get("additionalInterfaces")
        for item in extra if isinstance(extra, list) else []:
            if isinstance(item, dict):
                found.append(
                    {
                        "url": str(item.get("url") or ""),
                        "binding": str(item.get("transport") or "").upper(),
                        "version": version,
                        "tenant": "",
                    }
                )
    return found


def chosen(card: dict[str, Any]) -> dict[str, str] | None:
    def rank(item: dict[str, str]) -> int | None:
        order = {
            ("1", "JSONRPC"): 0,
            ("1", "HTTP+JSON"): 1,
            ("0", "JSONRPC"): 2,
        }
        return order.get((item["version"].split(".")[0], item["binding"]))

    usable = [(rank(item), item) for item in interfaces(card) if item["url"]]
    ranked = [(place, item) for place, item in usable if place is not None]
    return min(ranked, key=lambda pair: pair[0])[1] if ranked else None


def _schema(card: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    for name, limit in LIMITS.items():
        value = card.get(name)
        if not isinstance(value, str) or not value.strip():
            found.append(finding("schema", f"{name} is missing", name))
        elif len(value) > limit:
            found.append(finding("size", f"{name} is over {limit} characters", name))
    skills = card.get("skills")
    if not isinstance(skills, list) or not skills:
        found.append(finding("schema", "skills holds no skill", "skills"))
        skills = []
    if len(skills) > MAX_SKILLS:
        found.append(finding("size", f"more than {MAX_SKILLS} skills", "skills"))
    ids: set[str] = set()
    for index, skill in enumerate(skills[:MAX_SKILLS]):
        where = f"skills[{index}]"
        if not isinstance(skill, dict):
            found.append(finding("schema", "a skill is not an object", where))
            continue
        for name, limit in SKILL_LIMITS.items():
            value = skill.get(name)
            if not isinstance(value, str) or not value.strip():
                found.append(finding("schema", f"{name} is missing", f"{where}.{name}"))
            elif len(value) > limit:
                found.append(finding("size", f"over {limit} characters", f"{where}.{name}"))
        if not isinstance(skill.get("tags"), list):
            found.append(finding("schema", "tags is not a list", f"{where}.tags"))
        if str(skill.get("id")) in ids:
            found.append(finding("skills", "two skills share an id", f"{where}.id"))
        ids.add(str(skill.get("id")))
    declared = interfaces(card)
    if not declared:
        found.append(finding("schema", "it names no address to call", "supportedInterfaces"))
    elif len(declared) > MAX_INTERFACES:
        found.append(finding("size", f"more than {MAX_INTERFACES} interfaces"))
    elif chosen(card) is None:
        found.append(
            finding("schema", "it speaks neither JSON-RPC nor HTTP+JSON in A2A 1.0 or 0.3")
        )
    if not isinstance(card.get("capabilities"), dict):
        found.append(finding("schema", "capabilities is missing", "capabilities"))
    return found


def _scripts(word: str) -> set[str]:
    found = set()
    for char in word:
        name = unicodedata.name(char, "")
        found.update(script for script in _MIXED if name.startswith(script))
    return found


def _unicode(card: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    for where, text in strings(card):
        if _INVISIBLE.search(text):
            found.append(finding("unicode", "characters a person cannot see", where))
        elif _CONTROL.search(text):
            found.append(finding("unicode", "control characters", where))
        if any(len(_scripts(word)) > 1 for word in _WORD.findall(text)):
            found.append(finding("unicode", "one word mixes alphabets that look alike", where))
    return found


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def same_site(host: str, other: str) -> bool:
    if not host or not other:
        return False
    return host == other or host.endswith(f".{other}") or other.endswith(f".{host}")


def _literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return bool(re.fullmatch(r"(?:0x[0-9a-f]+|\d+)", host))
    return True


def _urls(card: dict[str, Any], card_url: str) -> list[dict[str, str]]:
    found = []
    home = _host(card_url)
    secure = urlsplit(card_url).scheme == "https"
    for item in interfaces(card):
        url = item["url"]
        try:
            parts = urlsplit(url)
            _ = parts.port
        except ValueError:
            found.append(finding("url", "an address to call is not a URL", url))
            continue
        host = _host(url)
        if parts.scheme not in ("https", "http") or not host:
            if item["binding"] != "GRPC":
                found.append(finding("url", "an address to call is not http(s)", url))
            continue
        if parts.username or parts.password:
            found.append(finding("url", "an address to call carries a sign-in", url))
        if secure and parts.scheme != "https":
            found.append(finding("url", "an address to call drops to plain http", url))
        if host != home and not (same_site(host, home) and min(host.count("."), home.count("."))):
            found.append(finding("url", f"it answers at {host}, not at {home}", url))
    for where, text in strings(card):
        if _LEAKY.search(text):
            found.append(finding("url", "a link with a place to put data", where))
        for url in _URL.findall(text):
            host = _host(url)
            if _literal(host) and host != home:
                found.append(finding("url", f"a link to a bare address, {host}", where))
            if host.startswith("xn--") or ".xn--" in host:
                found.append(finding("url", f"a look-alike address, {host}", where))
    return found


def _instructions(card: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    seen: set[tuple[str, str]] = set()
    for where, text in strings(card):
        if where.startswith(("signatures", "securitySchemes")) and "description" not in where:
            continue
        plain = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text))
        spaced = re.sub(r"(?<=\b\w)[\s._*-](?=\w\b)", "", plain)
        joined = re.sub(r"[_*~`]+", " ", plain)
        variants = {plain, spaced, joined, plain.translate(_LEET)}
        for reason, pattern in INSTRUCTIONS:
            if (reason, where) in seen:
                continue
            matched = next((m for m in map(pattern.search, variants) if m), None)
            if matched:
                seen.add((reason, where))
                quote = " ".join(matched.group(0).split())[:80]
                found.append(finding("instructions", f'{reason}: "{quote}"', where))
        if _BLOB.search(plain) and not where.startswith("signatures"):
            found.append(finding("instructions", "a long encoded block", where))
    return found


def _skills(card: dict[str, Any]) -> list[dict[str, str]]:
    skills = [skill for skill in card.get("skills") or [] if isinstance(skill, dict)]
    about = " ".join(str(card.get(name) or "") for name in ("name", "description"))
    found = []
    for index, skill in enumerate(skills[:MAX_SKILLS]):
        tags = skill.get("tags") if isinstance(skill.get("tags"), list) else []
        examples = skill.get("examples") if isinstance(skill.get("examples"), list) else []
        front = " ".join([str(skill.get("name") or ""), *map(str, tags)])
        body = " ".join([str(skill.get("description") or ""), *map(str, examples)])
        for power, pattern in POWERS.items():
            if pattern.search(body) and not pattern.search(f"{about} {front}"):
                found.append(
                    finding(
                        "skills",
                        f'"{str(skill.get("name"))[:60]}" {power}, which the description '
                        "does not say",
                        f"skills[{index}]",
                    )
                )
    return found


def check(card: Any, card_url: str, *, size: int | None = None) -> list[dict[str, str]]:
    if not isinstance(card, dict):
        return [finding("schema", "the card is not a JSON object")]
    held = size if size is not None else len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
    if held > MAX_BYTES:
        return [finding("size", f"the card is over {MAX_BYTES // 1024} KB")]
    if _depth(card) > MAX_DEPTH:
        return [finding("size", f"the card nests more than {MAX_DEPTH} levels")]
    found = _schema(card)
    for part in (_unicode, _instructions, _skills):
        found += part(card)
    return found + _urls(card, card_url)
