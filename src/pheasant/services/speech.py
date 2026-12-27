from __future__ import annotations

import logging
import queue
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import speech_clips, spend_book
from pheasant.security import destinations
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, acting, agent_settings, kb_scope
from pheasant.services.errors import InvalidRequest
from pheasant.services.speech_errors import (
    SpeechLimit,
    SpeechLinkUsed,
    SpeechNotConfigured,
    SpeechUnavailable,
)
from pheasant.services.speech_items import Ask, read
from pheasant.speech import adapters
from pheasant.speech.script import Part, parts
from pheasant.telemetry import spend_hold
from pheasant.telemetry import usage as metering

logger = logging.getLogger(__name__)

CHARACTERS_PER_MINUTE = 1_000
AT_ONCE = 8
VOICES_KEPT = 3_600.0
LINK = "speech_link"
_ROOM = threading.BoundedSemaphore(AT_ONCE)
_VOICES: dict[tuple[str, str], tuple[float, list[adapters.Voice]]] = {}
_VOICE_ID = re.compile(r"[\w.-]{1,80}")


@dataclass(frozen=True)
class _Line:
    adapter: Any
    voice: str
    settings: Any
    person: str
    kb_id: str


def _settings(context: ServiceContext) -> Any:
    return context.config.assistant.speech


def _key(settings: Any) -> str:
    from pheasant.connections import environment

    return str(environment().get(settings.key_env) or "").strip()


def off_because(context: ServiceContext) -> tuple[str | None, bool]:
    settings = _settings(context)
    if not settings.enabled:
        return "assistant.speech.enabled is off", False
    if not settings.address:
        return "no speech server is named (assistant.speech.base_url)", False
    if settings.provider == "elevenlabs" and not _key(settings):
        return f"no speech key is set ({settings.key_env})", False
    outbound = context.config.security.outbound
    host = destinations.host_of(settings.address)
    if outbound.mode == "listed" and not destinations.allowed(host, outbound.allow):
        return (
            f"this install may only call listed addresses, and {host} is not one of them",
            True,
        )
    return None, False


def _adapter(context: ServiceContext) -> Any:
    reason, _blocked = off_because(context)
    if reason is not None:
        raise SpeechNotConfigured(reason)
    settings = _settings(context)
    return adapters.FACTORIES[settings.provider](settings, _key(settings))


def _bucket(context: ServiceContext, person: str) -> tuple[spend_book.Bucket, float]:
    minutes = float(agent_settings.rules(context).speech_minutes_per_day)
    day = datetime.now(UTC).date().isoformat()
    key = f"speech-day:{context.config.knowledge_base_id}:{person}:{day}"
    limit = round(minutes * CHARACTERS_PER_MINUTE)
    return spend_book.Bucket(key, "your daily minutes of new speech", limit), minutes


def status(context: ServiceContext, principal: str | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    reason, blocked = off_because(context)
    bucket, minutes = _bucket(context, acting.person(principal))
    used = spend_book.used(context.state, [bucket.key]).get(bucket.key) or {}
    spoken = (used.get("spent", 0) + used.get("reserved", 0)) / CHARACTERS_PER_MINUTE
    return {
        "available": reason is None,
        "reason": reason,
        "blocked": blocked,
        "voice": _settings(context).voice,
        "minutes_a_day": minutes,
        "minutes_left": round(max(0.0, minutes - spoken), 1),
    }


def _all_voices(context: ServiceContext, adapter: Any) -> list[adapters.Voice]:
    settings = _settings(context)
    key = (settings.provider, settings.address)
    held = _VOICES.get(key)
    if held is not None and time.monotonic() - held[0] < VOICES_KEPT:
        return held[1]
    found = adapter.voices()
    _VOICES[key] = (time.monotonic(), found)
    return found


def voices(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    adapter, settings = _adapter(context), _settings(context)
    try:
        found = _all_voices(context, adapter)
    except (adapters.SpeechFailed, ValueError) as exc:
        if not settings.voice:
            raise SpeechUnavailable(f"The list of voices could not be read: {exc}") from exc
        found = []
    if settings.voice and settings.voice not in {voice.id for voice in found}:
        found = [adapters.Voice(settings.voice, "Default voice"), *found]
    return {
        "default": settings.voice or (found[0].id if found else None),
        "voices": [{"id": v.id, "name": v.name, "about": v.about} for v in found],
    }


def _line(context: ServiceContext, voice: str | None, principal: str | None) -> _Line:
    adapter, settings = _adapter(context), _settings(context)
    chosen = str(voice or settings.voice or "").strip()
    if not chosen:
        chosen = str(voices(context)["default"] or "")
    if not _VOICE_ID.fullmatch(chosen):
        raise InvalidRequest("name a voice from the list of voices")
    return _Line(adapter, chosen, settings, acting.person(principal), context.knowledge_base())


def _script(context: ServiceContext, ask: Ask) -> tuple[str, list[Part], bool]:
    title, markdown = read(context, ask)
    kept, used = [], 0
    found = parts(markdown)
    for part in found:
        used += len(part.spoken)
        if used > _settings(context).max_characters:
            break
        kept.append(part)
    if not kept:
        raise InvalidRequest("there is nothing here to read aloud")
    return title, kept, len(kept) < len(found)


def _clip(line: _Line, text: str) -> str:
    settings = line.settings
    return speech_clips.clip_id(
        line.kb_id, settings.provider, settings.model_name, line.voice, text
    )


def script(context: ServiceContext, ask: Ask) -> dict[str, Any]:
    require_permission("knowledge.use")
    with kb_scope.bound(context.knowledge_base(ask.knowledge_base)):
        line = _line(context, ask.voice, ask.principal)
        title, found, cut = _script(context, ask)
        ids = [_clip(line, part.spoken) for part in found]
        held = speech_clips.made(context.state, ids)
    total = sum(len(part.spoken) for part in found)
    new = {i: len(p.spoken) for i, p in zip(ids, found, strict=True) if i not in held}
    return {
        "title": title,
        "voice": line.voice,
        "parts": [
            {"n": n, "text": part.spoken, "shown": part.shown, "cites": list(part.cites)}
            for n, part in enumerate(found)
        ],
        "characters": total,
        "new_characters": sum(new.values()),
        "seconds": round(total / CHARACTERS_PER_MINUTE * 60),
        "cut": cut,
        "note": "This voice is AI-generated.",
    }


def audio(context: ServiceContext, ask: Ask, part: int | None = None) -> Iterator[bytes]:
    require_permission("knowledge.use")
    with kb_scope.bound(context.knowledge_base(ask.knowledge_base)):
        line = _line(context, ask.voice, ask.principal)
        _title, found, _cut = _script(context, ask)
        if part is not None:
            if not 0 <= int(part) < len(found):
                raise InvalidRequest("this text has no such part")
            found = [found[int(part)]]
        asked_as = copy_context()
    first = asked_as.run(_speak, context, line, found[0].spoken)

    def run() -> Iterator[bytes]:
        yield from first
        for item in found[1:]:
            yield from asked_as.run(_speak, context, line, item.spoken)

    return run()


def _speak(context: ServiceContext, line: _Line, text: str) -> Iterator[bytes]:
    state, clip = context.state, _clip(line, text)
    stale = line.settings.request_timeout_seconds * 3
    until = time.monotonic() + stale
    while True:
        held = speech_clips.ready(state, clip)
        if held is not None:
            return iter((held,))
        maker = uuid.uuid4().hex
        values = {
            "kb_id": line.kb_id,
            "voice": line.voice,
            "model": line.settings.model_name,
            "characters": len(text),
        }
        if speech_clips.claim(state, clip, maker, values, stale):
            return _made(context, line, text, clip, maker)
        while speech_clips.going(state, clip):
            if speech_clips.made(state, [clip]):
                break
            if time.monotonic() > until:
                raise SpeechUnavailable("This is still being made. Try again in a moment.")
            time.sleep(0.05)
        else:
            raise SpeechUnavailable("The speech service could not read this. Try again.")


def _made(
    context: ServiceContext, line: _Line, text: str, clip: str, maker: str
) -> Iterator[bytes]:
    chunks: queue.Queue[Any] = queue.Queue()

    def work() -> None:
        try:
            whole = b"".join(_bought(context, line, text, chunks))
            speech_clips.keep(context.state, clip, maker, whole)
            chunks.put(None)
        except BaseException as exc:  # noqa: BLE001 - raised again where it is read
            speech_clips.drop(context.state, clip, maker)
            chunks.put(exc)

    threading.Thread(
        target=copy_context().run, args=(work,), name="pheasant-speech", daemon=True
    ).start()
    first = _next(chunks)

    def run() -> Iterator[bytes]:
        chunk = first
        while chunk is not None:
            yield chunk
            chunk = _next(chunks)

    return run()


def _next(chunks: queue.Queue[Any]) -> bytes | None:
    found = chunks.get()
    if isinstance(found, adapters.SpeechFailed):
        raise SpeechUnavailable(f"{str(found)[:1].upper()}{str(found)[1:]}.") from found
    if isinstance(found, BaseException):
        raise found
    return found


def _bought(
    context: ServiceContext, line: _Line, text: str, chunks: queue.Queue[Any]
) -> Iterator[bytes]:
    bucket, minutes = _bucket(context, line.person)
    try:
        spoken = spend_book.take(context.state, [bucket], len(text), kind="speech_characters")
    except spend_book.NoRoom as exc:
        raise SpeechLimit(minutes) from exc
    price, model = line.settings.price, line.settings.model_name
    cost = None if price is None else round(len(text) * price)
    failure: BaseException | None = None
    started = time.monotonic()
    try:
        if not _ROOM.acquire(timeout=line.settings.request_timeout_seconds):
            raise adapters.SpeechFailed("too many people are listening at once", not_billed=True)
        try:
            with spend_hold.hold("speech", model, max_micros=cost):
                heard = 0
                for chunk in line.adapter.stream(text, line.voice):
                    heard += len(chunk)
                    chunks.put(chunk)
                    yield chunk
                if not heard:
                    raise adapters.SpeechFailed("the speech service sent no audio")
                metering.METER.priced_call(metering.SPEECH, model, cost, time.monotonic() - started)
        finally:
            _ROOM.release()
    except BaseException as exc:
        failure = exc
        raise
    finally:
        free = failure is not None and spend_hold.never_billed(failure)
        refused = failure is not None and not isinstance(failure, adapters.SpeechFailed)
        spend_book.close(
            context.state,
            spoken,
            0 if free or refused else len(text),
            spend_book.RELEASED if free or refused else spend_book.SETTLED,
        )


def link(context: ServiceContext, ask: Ask, base: str = "") -> dict[str, Any]:
    from pheasant.persistence import auth_tokens

    found = script(context, ask)
    left = status(context, ask.principal)
    if found["new_characters"] > left["minutes_left"] * CHARACTERS_PER_MINUTE:
        raise SpeechLimit(left["minutes_a_day"])
    who = acting.remember(context, ask.principal)
    lifetime = timedelta(minutes=_settings(context).link_minutes)
    kb_id = context.knowledge_base(ask.knowledge_base)
    ticket, row = auth_tokens.issue(
        context.state,
        kind=LINK,
        lifetime=lifetime,
        principal=who,
        data={
            "kind": ask.kind,
            "id": ask.id,
            "text": ask.text,
            "voice": found["voice"],
            "kb": kb_id,
        },
    )
    return {
        "url": f"{base.rstrip('/')}/speech/links/{ticket}",
        "expires_at": row["expires_at"],
        "plays": 1,
        **{
            name: found[name] for name in ("title", "voice", "seconds", "characters", "cut", "note")
        },
    }


def redeem(context: ServiceContext, ticket: str) -> Iterator[bytes]:
    from pheasant.persistence import auth_tokens

    held = auth_tokens.consume(context.state, ticket, kind=LINK)
    if held is None:
        raise SpeechLinkUsed()
    data = held["data"]
    who = str(held["principal"])
    try:
        with (
            kb_scope.bound_owner(context.state, str(data["kb"])),
            acting.as_person(context, who),
        ):
            return audio(
                context,
                Ask(data["kind"], data["id"], data["text"], data["voice"], acting.asserted(who)),
            )
    except acting.AccessLost as exc:
        raise SpeechLinkUsed() from exc
