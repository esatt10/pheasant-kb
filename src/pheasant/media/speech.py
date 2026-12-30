from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pheasant import foundry
from pheasant.connections import secret
from pheasant.media import calls
from pheasant.media.captions import Said, spread
from pheasant.media.moments import Moment, pieces
from pheasant.media.trouble import Later, NotConnected, Trouble
from pheasant.telemetry import usage as metering

MAI = "MAI-Transcribe on Azure Speech"
SCRIBE = "ElevenLabs Scribe"
MAI_VERSION = "2025-10-15"
MOST_HINTS = 900
PAUSE_MS = 900
SENTENCE_END = re.compile(r"[.!?。！？]['\")\]]*$")
SPEAKERS_MISSING = "speakers_missing"
SPEAKERS_RESTART = "speakers_restart"


@dataclass(frozen=True)
class Heard:
    rows: list[Said]
    service: str
    model: str
    language: str | None = None
    notes: tuple[str, ...] = ()
    micros: int = 0


@dataclass(frozen=True)
class Listening:
    duration_ms: int
    pauses: Sequence[tuple[int, int]] = ()
    hints: tuple[str, ...] = ()
    needs_speakers: bool = False
    prefer: str = "mai"
    down_seconds: float = 0.0
    kept: dict[int, dict[str, Any]] = field(default_factory=dict)


Cut = Callable[[int, int], Path]
Keep = Callable[[int, dict[str, Any]], None]


def _lines(words: Iterable[tuple[int, int, str]], speaker: str | None) -> list[Said]:
    rows: list[Said] = []
    held: list[tuple[int, int, str]] = []

    def close() -> None:
        if held:
            text = " ".join(word for _, _, word in held)
            rows.append(
                Said(held[0][0], max(held[-1][1], held[0][0] + 1), text, speaker, tuple(held))
            )
            held.clear()

    for word in words:
        if held and (word[0] - held[-1][1] > PAUSE_MS or word[1] - held[0][0] > 15_000):
            close()
        held.append(word)
        if SENTENCE_END.search(word[2]) and len(held) > 1:
            close()
    close()
    return rows


def _mai_rows(data: dict[str, Any]) -> tuple[list[Said], str | None, bool]:
    rows: list[Said] = []
    language, voices = None, set()
    for phrase in data.get("phrases") or []:
        start = int(phrase.get("offsetMilliseconds") or 0)
        end = start + int(phrase.get("durationMilliseconds") or 0)
        number = phrase.get("speaker")
        speaker = f"Speaker {int(number) + 1}" if isinstance(number, int) else None
        voices.add(speaker)
        language = language or phrase.get("locale")
        words = [
            (
                int(word.get("offsetMilliseconds") or 0),
                int(word.get("offsetMilliseconds") or 0)
                + int(word.get("durationMilliseconds") or 0),
                str(word.get("text") or "").strip(),
            )
            for word in phrase.get("words") or []
            if str(word.get("text") or "").strip()
        ]
        if words:
            rows += _lines(words, speaker)
        elif str(phrase.get("text") or "").strip():
            rows += [
                replace(
                    row, start_ms=row.start_ms + start, end_ms=row.end_ms + start, speaker=speaker
                )
                for row in spread(str(phrase["text"]), max(1, end - start))
            ]
    rows.sort(key=lambda row: row.start_ms)
    return rows, language, bool(voices - {None})


def _cost(duration_ms: int, dollars_per_hour: float) -> int:
    return round(duration_ms / 3_600_000 * dollars_per_hour * 1_000_000)


def mai_url(base: str) -> str:
    parts = urlsplit(base)
    host = parts.netloc.replace(".services.ai.azure.com", ".cognitiveservices.azure.com")
    host = host.replace(".openai.azure.com", ".cognitiveservices.azure.com")
    return (
        f"{parts.scheme or 'https'}://{host}/speechtotext/transcriptions:transcribe"
        f"?api-version={MAI_VERSION}"
    )


def _mai(settings: Any, sound: Path, length_ms: int, hints: Sequence[str]) -> Heard:
    key = secret(settings.api_key_env) or ""
    if key:
        signed = {"Ocp-Apim-Subscription-Key": key}
    else:
        signed = foundry.credential_headers(settings.base_url, "")
        if not signed:
            raise NotConnected(f"{MAI} has no key ({settings.api_key_env})")
    micros = _cost(length_ms, settings.dollars_per_hour)

    def ask(speakers: bool) -> Any:
        definition: dict[str, Any] = {
            "enhancedMode": {
                "enabled": True,
                "model": settings.model,
                "modelOptions": {"timestamps": "word"},
            }
        }
        if speakers:
            definition["diarization"] = {"enabled": True}
        if hints:
            definition["phraseList"] = {"phrases": list(hints)[:MOST_HINTS]}
        body, kind = calls.form(
            {"definition": json.dumps(definition, ensure_ascii=False)}, "audio", sound, "audio/ogg"
        )
        with calls.bought(metering.SPEECH, settings.model, micros):
            return calls.post(
                MAI,
                mai_url(settings.base_url),
                body,
                {**signed, "Content-Type": kind},
                settings.timeout_seconds,
            )

    notes: tuple[str, ...] = ()
    spent = micros
    try:
        data = ask(True)
        rows, language, told = _mai_rows(data)
        if rows and not told:
            notes = (SPEAKERS_MISSING,)
        elif not rows and (data.get("combinedPhrases") or [{}])[0].get("text"):
            raise calls.Refused(MAI, 200, "words without times")
    except calls.Refused as exc:
        if exc.status in {401, 403, 404, 413}:
            raise
        rows, language, _ = _mai_rows(ask(False))
        notes = (SPEAKERS_MISSING,)
        rows = [replace(row, speaker=None) for row in rows]
    return Heard(rows, MAI, settings.model, language, notes, spent)


def _scribe(settings: Any, sound: Path, length_ms: int, hints: Sequence[str]) -> Heard:
    key = calls.key(settings.fallback_key_env, SCRIBE)
    terms = [
        h
        for h in hints
        if len(h) <= 50 and len(h.split()) <= 5 and not re.search(r"[<>{}\[\]\\]", h)
    ]
    body, kind = calls.form(
        {
            "model_id": settings.fallback_model,
            "diarize": "true",
            "timestamps_granularity": "word",
            "tag_audio_events": "false",
            "keyterms": terms[:100],
        },
        "file",
        sound,
        "audio/ogg",
    )
    micros = _cost(length_ms, settings.fallback_dollars_per_hour)
    with calls.bought(metering.SPEECH, settings.fallback_model, micros):
        data = calls.post(
            SCRIBE,
            f"{settings.fallback_url.rstrip('/')}/v1/speech-to-text",
            body,
            {"xi-api-key": key, "Content-Type": kind},
            settings.timeout_seconds,
        )
    names: dict[str, str] = {}
    runs: list[tuple[str | None, list[tuple[int, int, str]]]] = []
    for word in data.get("words") or []:
        if word.get("type", "word") != "word" or not str(word.get("text") or "").strip():
            continue
        voice = word.get("speaker_id")
        speaker = names.setdefault(str(voice), f"Speaker {len(names) + 1}") if voice else None
        timed = (
            int(float(word.get("start") or 0) * 1000),
            int(float(word.get("end") or 0) * 1000),
            str(word["text"]).strip(),
        )
        if runs and runs[-1][0] == speaker:
            runs[-1][1].append(timed)
        else:
            runs.append((speaker, [timed]))
    rows = [row for speaker, words in runs for row in _lines(words, speaker)]
    notes = () if names or not rows else (SPEAKERS_MISSING,)
    return Heard(rows, SCRIBE, settings.fallback_model, data.get("language_code"), notes, micros)


def ready(settings: Any) -> bool:
    if settings.provider in {"off", ""}:
        return False
    if settings.provider == "stub":
        return True
    signed = foundry.credential_headers(settings.base_url, secret(settings.api_key_env) or "")
    return bool(signed) or scribe_connected(settings)


def scribe_connected(settings: Any) -> bool:
    return bool(secret(settings.fallback_key_env))


def _choose(settings: Any, ask: Listening) -> str:
    if ask.prefer == "scribe":
        return "scribe"
    long = ask.duration_ms > settings.longest_minutes * 60_000
    if ask.needs_speakers and long and scribe_connected(settings):
        return "scribe"
    if ask.down_seconds >= settings.fallback_after_hours * 3600 and scribe_connected(settings):
        return "scribe"
    return "mai"


def _shifted(row: Said, by: int, part: int | None) -> Said:
    speaker = f"{row.speaker} (part {part})" if row.speaker and part else row.speaker
    words = tuple((a + by, b + by, w) for a, b, w in row.words)
    return Said(row.start_ms + by, row.end_ms + by, row.text, speaker, words)


def _from_kept(kept: dict[str, Any]) -> Heard:
    from pheasant.media.captions import said_from

    return Heard(
        [said_from(row) for row in kept["rows"]],
        kept["service"],
        kept["model"],
        kept.get("language"),
        tuple(kept.get("notes") or ()),
        int(kept.get("micros") or 0),
    )


def _to_keep(heard: Heard) -> dict[str, Any]:
    return {
        "rows": [row.as_dict() for row in heard.rows],
        "service": heard.service,
        "model": heard.model,
        "language": heard.language,
        "notes": list(heard.notes),
        "micros": heard.micros,
    }


def listen(settings: Any, ask: Listening, cut: Cut, keep: Keep) -> Heard:
    if settings.provider in {"off", ""}:
        raise NotConnected("no speech service is set up")
    if settings.provider == "stub":
        return Heard([], "stub", "stub")
    service = _choose(settings, ask)
    longest = settings.longest_minutes * 60_000 if service == "mai" else 14 * 3_600_000
    parts = pieces(ask.duration_ms, ask.pauses, longest)
    hearing = {"mai": _mai, "scribe": _scribe}[service]
    heard: list[tuple[Moment, Heard]] = []
    for number, part in enumerate(parts):
        if number in ask.kept:
            heard.append((part, _from_kept(ask.kept[number])))
            continue
        sound = cut(part.start_ms, part.end_ms)
        try:
            one = hearing(settings, sound, part.end_ms - part.start_ms, ask.hints)
        finally:
            sound.unlink(missing_ok=True)
        again = (
            service == "mai"
            and SPEAKERS_MISSING in one.notes
            and ask.needs_speakers
            and scribe_connected(settings)
        )
        if again:
            sound = cut(part.start_ms, part.end_ms)
            try:
                better = _scribe(settings, sound, part.end_ms - part.start_ms, ask.hints)
                one = replace(better, micros=better.micros + one.micros)
            except (Later, Trouble):
                pass
            finally:
                sound.unlink(missing_ok=True)
        keep(number, _to_keep(one))
        heard.append((part, one))
    split = len(heard) > 1
    rows = [
        _shifted(row, part.start_ms, number + 1 if split else None)
        for number, (part, one) in enumerate(heard)
        for row in one.rows
    ]
    notes = {note for _, one in heard for note in one.notes}
    if split and any(row.speaker for row in rows):
        notes.add(SPEAKERS_RESTART)
    services = list(dict.fromkeys(one.service for _, one in heard))
    return Heard(
        rows,
        " and ".join(services),
        " and ".join(dict.fromkeys(one.model for _, one in heard)),
        next((one.language for _, one in heard if one.language), None),
        tuple(sorted(notes)),
        sum(one.micros for _, one in heard),
    )
