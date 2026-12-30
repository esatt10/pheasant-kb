from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

REVISION = 1
FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpeg,mpegts,mpegvideo,mpegps,ogg,mxf,"
    "wav,w64,mp3,flac,aac,amr,aiff,caf,rm,dv"
)
CAPTION_FORMATS = {"subrip", "webvtt", "mov_text", "ass", "ssa", "text"}
PLAYABLE_VIDEO = {"h264", "vp8", "vp9", "av1"}
PLAYABLE_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac"}
PICTURE_SIDE = 1600
STILL_SIDE = 768
MAX_PIXELS = 120_000_000
MAX_LINE = 1 << 20
STEP_SECONDS = 1800
SEEN_WIDTH = 160
SEEN_HEIGHT = 90
SEEN_FPS = 2
SEEN_STEP = 24
SEEN_SHARE = 0.012
LOCKED = (b"encv", b"enca")


class CannotOpen(Exception):
    def __init__(self, reason: str, code: str = "unreadable") -> None:
        super().__init__(reason)
        self.code = code


def _plain(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    said = " ".join(lines[-2:])[:300]
    said = re.sub(r"\[[^\]]*@ 0x[0-9a-f]+\]\s*", "", said)
    return re.sub(r"(?:file:)?(?:/[^\s:]+)+/", "", said)


def _run(command: list[str], seconds: float, *, text: bool = True) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=seconds,
            check=False,
            **({"encoding": "utf-8", "errors": "replace"} if text else {}),
        )
    except FileNotFoundError as exc:
        raise CannotOpen(f"{command[0]} is not installed", "opener_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise CannotOpen(f"it took over {int(seconds)} seconds to open", "too_slow") from exc


def _source(path: str) -> list[str]:
    return ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS, "-i", f"file:{path}"]


def _ffmpeg(arguments: list[str], seconds: float) -> subprocess.CompletedProcess:
    return _run(["ffmpeg", "-hide_banner", "-nostdin", "-threads", "1", "-y", *arguments], seconds)


def _need(done: subprocess.CompletedProcess, target: Path, what: str) -> None:
    if done.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise CannotOpen(f"could not {what}: {_plain(str(done.stderr)) or 'no output'}")


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _rate(value: Any) -> float:
    top, _, bottom = str(value or "").partition("/")
    return _number(top) / (_number(bottom) or 1.0)


def probe(path: str, _work: Path, _args: dict[str, Any]) -> dict[str, Any]:
    done = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            *_source(path),
        ],
        120,
    )
    told = str(done.stderr or "")
    lowered = told.lower()
    if "encrypt" in lowered or "decryption" in lowered or "drm" in lowered:
        raise CannotOpen("the file is encrypted", "encrypted")
    if done.returncode != 0:
        raise CannotOpen(f"the file is damaged: {_plain(told) or 'no streams'}", "damaged")
    data = json.loads(str(done.stdout) or "{}")
    streams = data.get("streams") or []
    held = data.get("format") or {}
    if "mp4" in str(held.get("format_name")) and _locked(path):
        raise CannotOpen("the file is encrypted", "encrypted")
    video = [
        {
            "index": int(s["index"]),
            "codec": s.get("codec_name"),
            "width": int(s.get("width") or 0),
            "height": int(s.get("height") or 0),
            "fps": round(_rate(s.get("avg_frame_rate")), 3),
        }
        for s in streams
        if s.get("codec_type") == "video"
        and not (s.get("disposition") or {}).get("attached_pic")
        and s.get("codec_name")
    ]
    audio = [
        {
            "index": int(s["index"]),
            "codec": s.get("codec_name"),
            "channels": int(s.get("channels") or 0),
            "language": (s.get("tags") or {}).get("language"),
        }
        for s in streams
        if s.get("codec_type") == "audio" and s.get("codec_name")
    ]
    captions = [
        {
            "index": int(s["index"]),
            "codec": s.get("codec_name"),
            "language": (s.get("tags") or {}).get("language"),
        }
        for s in streams
        if s.get("codec_type") == "subtitle" and s.get("codec_name") in CAPTION_FORMATS
    ]
    seconds = _number(held.get("duration")) or max(
        (_number(s.get("duration")) for s in streams), default=0.0
    )
    if not video and not audio:
        raise CannotOpen("the file has no picture and no sound", "damaged")
    if seconds <= 0:
        seconds = _measured(path)
    return {
        "duration_ms": int(seconds * 1000),
        "format": held.get("format_name"),
        "title": (held.get("tags") or {}).get("title"),
        "video": video,
        "audio": audio,
        "captions": captions,
    }


def _locked(path: str) -> bool:
    reach = 8 << 20
    with open(path, "rb") as held:
        parts = [held.read(reach)]
        end = held.seek(0, os.SEEK_END)
        if end > reach:
            held.seek(max(reach, end - reach))
            parts.append(held.read(reach))
    return any(mark in part and b"schm" in part for part in parts for mark in LOCKED)


def _measured(path: str) -> float:
    done = _ffmpeg(
        [*_source(path), "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"], 600
    )
    times = re.findall(r"time=(\d+):(\d\d):(\d\d(?:\.\d+)?)", str(done.stderr))
    if not times:
        raise CannotOpen("the file is damaged: it has no length", "damaged")
    hours, minutes, seconds = times[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def sound(path: str, work: Path, args: dict[str, Any]) -> dict[str, Any]:
    start, end = int(args.get("start_ms") or 0), int(args.get("end_ms") or 0)
    out = work / str(args.get("out") or "sound.ogg")
    span = ["-ss", f"{start / 1000:.3f}"] if start else []
    length = ["-t", f"{(end - start) / 1000:.3f}"] if end > start else []
    done = _ffmpeg(
        [
            *span,
            *_source(path),
            *length,
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-af",
            "aresample=async=1:first_pts=0,silencedetect=noise=-35dB:d=0.45",
            "-c:a",
            "libopus",
            "-b:a",
            "32k",
            "-application",
            "voip",
            str(out),
        ],
        STEP_SECONDS,
    )
    _need(done, out, "take the sound out")
    told = str(done.stderr)
    starts = [float(v) for v in re.findall(r"silence_start: (-?[\d.]+)", told)]
    ends = [float(v) for v in re.findall(r"silence_end: (-?[\d.]+)", told)]
    pauses = [
        [start + int(max(0.0, a) * 1000), start + int(b * 1000)]
        for a, b in zip(starts, ends, strict=False)
    ]
    loud = re.findall(r"max_volume: (-?[\d.]+)", told)
    return {
        "file": out.name,
        "bytes": out.stat().st_size,
        "pauses": pauses,
        **({"max_volume": float(loud[-1])} if loud else {}),
    }


def _changes(frames: Any, size: int) -> list[int]:
    from PIL import Image, ImageChops

    found: list[int] = []
    recent: list[float] = []
    before, number = None, 0
    while len(raw := frames.read(size)) == size:
        now = Image.frombytes("L", (SEEN_WIDTH, SEEN_HEIGHT), raw)
        if before is not None:
            moved = sum(ImageChops.difference(before, now).histogram()[SEEN_STEP:]) / size
            usual = sorted(recent)[len(recent) // 2] if recent else 0.0
            if moved > max(SEEN_SHARE, usual * 5):
                found.append(int(number * 1000 / SEEN_FPS))
            recent = [*recent[-19:], moved]
        before = now
        number += 1
    return found if number else [-1]


def scenes(path: str, _work: Path, args: dict[str, Any]) -> dict[str, Any]:
    big = int(args.get("height") or 0) > 1100 or int(args.get("width") or 0) > 2000
    long = int(args.get("duration_ms") or 0) > 3_600_000
    hurry = ["-skip_frame", "nokey"] if big or long else []
    command = [
        *("ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-threads", "1"),
        *hurry,
        *_source(path),
        *("-map", "0:v:0", "-an", "-sn", "-dn", "-vf"),
        f"fps={SEEN_FPS},scale={SEEN_WIDTH}:{SEEN_HEIGHT},format=gray",
        *("-f", "rawvideo", "-"),
    ]
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as running:
        late = threading.Timer(STEP_SECONDS, running.kill)
        late.start()
        try:
            found = _changes(running.stdout, SEEN_WIDTH * SEEN_HEIGHT)
        finally:
            late.cancel()
    if found == [-1]:
        if not hurry:
            raise CannotOpen("could not read the picture")
        found = []
    return {"changes": found, "key_frames_only": bool(hurry)}


def stills(path: str, work: Path, args: dict[str, Any]) -> dict[str, Any]:
    side = int(args.get("side") or STILL_SIDE)
    made = []
    for number, at in enumerate(args.get("at_ms") or []):
        out = work / f"{args.get('prefix') or 'still'}-{number:04d}.jpg"
        for instant in (int(at), max(0, int(at) - 1000), 0):
            done = _ffmpeg(
                [
                    "-ss",
                    f"{instant / 1000:.3f}",
                    *_source(path),
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale='if(gte(iw,ih),min({side},iw),-2)':'if(gte(iw,ih),-2,min({side},ih))'",
                    "-pix_fmt",
                    "yuvj420p",
                    "-q:v",
                    "4",
                    str(out),
                ],
                180,
            )
            if done.returncode == 0 and out.is_file() and out.stat().st_size:
                made.append({"at_ms": instant, "file": out.name})
                break
            out.unlink(missing_ok=True)
        else:
            made.append({"at_ms": int(at), "file": None, "error": _plain(str(done.stderr))})
    return {"stills": made}


def captions(path: str, work: Path, args: dict[str, Any]) -> dict[str, Any]:
    out = work / "captions.vtt"
    done = _ffmpeg(
        [*_source(path), "-map", f"0:{int(args['index'])}", "-f", "webvtt", str(out)], 300
    )
    _need(done, out, "read the caption track")
    return {"file": out.name}


def playable(path: str, work: Path, args: dict[str, Any]) -> dict[str, Any]:
    video, audio = str(args.get("video") or ""), str(args.get("audio") or "")
    if not video:
        out = work / "playable.m4a"
        how = ["-c:a", "copy"] if audio == "aac" else ["-c:a", "aac", "-b:a", "96k"]
        done = _ffmpeg(
            [*_source(path), "-map", "0:a:0", "-vn", *how, "-movflags", "+faststart", str(out)],
            STEP_SECONDS,
        )
        _need(done, out, "make a copy a browser can play")
        return {"file": out.name, "mime": "audio/mp4", "remade": audio != "aac"}
    out = work / "playable.mp4"
    keep = video == "h264"
    picture = (
        ["-c:v", "copy"]
        if keep
        else [
            *("-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p"),
            *("-vf", "scale=-2:'min(480,ih)'", "-g", "120"),
        ]
    )
    heard = ["-c:a", "copy"] if audio == "aac" else ["-c:a", "aac", "-b:a", "96k"]
    done = _ffmpeg(
        [
            *_source(path),
            *("-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"),
            *picture,
            *(heard if audio else []),
            *("-movflags", "+faststart", str(out)),
        ],
        STEP_SECONDS * 4,
    )
    _need(done, out, "make a copy a browser can play")
    return {"file": out.name, "mime": "video/mp4", "remade": not keep}


def _heif(path: str, work: Path) -> Path:
    out = work / "heif.jpg"
    for tool in ("heif-dec", "heif-convert"):
        if shutil.which(tool):
            done = _run([tool, "-q", "92", path, str(out)], 120)
            made = sorted(work.glob("heif*.jpg"))
            if done.returncode == 0 and made:
                return made[0]
            raise CannotOpen(
                f"the picture is damaged: {_plain(str(done.stderr) or str(done.stdout))}", "damaged"
            )
    raise CannotOpen("no HEIC reader is installed", "opener_missing")


def _save(image: Any, out: Path, side: int, quality: int = 86) -> tuple[int, int]:
    from PIL import Image, ImageOps

    shown = ImageOps.exif_transpose(image)
    if shown.mode in {"RGBA", "LA", "PA"} or "transparency" in shown.info:
        shown = shown.convert("RGBA")
        behind = Image.new("RGB", shown.size, "white")
        behind.paste(shown, mask=shown.getchannel("A"))
        shown = behind
    elif shown.mode.startswith("I;16") or shown.mode in {"I", "F"}:
        low, high = shown.getextrema()
        reach = (high - low) or 1
        shown = shown.convert("F").point(lambda v: (v - low) * 255.0 / reach).convert("RGB")
    else:
        shown = shown.convert("RGB")
    shown.thumbnail((side, side), Image.Resampling.LANCZOS)
    shown.save(out, "JPEG", quality=quality, optimize=True)
    return shown.size


def picture(path: str, work: Path, args: dict[str, Any]) -> dict[str, Any]:
    from PIL import Image, ImageSequence

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    side = int(args.get("side") or PICTURE_SIDE)
    first, last = int(args.get("first") or 1), int(args.get("last") or 200)
    suffix = Path(path).suffix.lower()
    with open(path, "rb") as held:
        head = held.read(32)
    opened = path
    if head[4:8] == b"ftyp" and head[8:12] in {
        b"heic",
        b"heix",
        b"hevc",
        b"mif1",
        b"msf1",
        b"heim",
    }:
        opened = str(_heif(path, work))
    try:
        with Image.open(opened) as image:
            total = int(getattr(image, "n_frames", 1) or 1)
            paged = image.format == "TIFF"
            pages = []
            for number, frame in enumerate(ImageSequence.Iterator(image), start=1):
                if number < first:
                    continue
                if number > last or (number > 1 and not paged):
                    break
                out = work / f"picture-{number:04d}.jpg"
                width, height = _save(frame, out, side)
                pages.append({"page": number, "file": out.name, "width": width, "height": height})
            return {
                "pages": pages,
                "total": total if paged else 1,
                "format": image.format if opened == path else "HEIC",
                "moving": total > 1 and not paged,
            }
    except CannotOpen:
        raise
    except Image.DecompressionBombError as exc:
        raise CannotOpen("the picture is too large to open safely", "too_large") from exc
    except Exception as exc:
        raise CannotOpen(
            f"the picture is damaged: {_plain(str(exc)) or type(exc).__name__} ({suffix})",
            "damaged",
        ) from exc


def _lines(page: Any) -> list[dict[str, Any]]:
    width, height = page.get_size()
    if not width or not height:
        return []
    words = page.get_textpage()
    try:
        rows: list[dict[str, Any]] = []
        for number in range(min(words.count_rects(), 4000)):
            left, bottom, right, top = words.get_rect(number)
            text = " ".join(words.get_text_bounded(left, bottom, right, top).split())
            if not text:
                continue
            box = [
                round(1000 * left / width),
                round(1000 * (height - top) / height),
                round(1000 * right / width),
                round(1000 * (height - bottom) / height),
            ]
            before = rows[-1] if rows else None
            if (
                before
                and abs(before["box"][1] - box[1]) < 6
                and 0 <= box[0] - before["box"][2] < 40
            ):
                before["text"] += f" {text}"
                before["box"] = [
                    min(before["box"][0], box[0]),
                    min(before["box"][1], box[1]),
                    max(before["box"][2], box[2]),
                    max(before["box"][3], box[3]),
                ]
            else:
                rows.append({"text": text, "box": box})
        return rows
    finally:
        words.close()


def pages(path: str, work: Path, args: dict[str, Any]) -> dict[str, Any]:
    import pypdfium2

    side = int(args.get("side") or PICTURE_SIDE)
    first, last = int(args.get("first") or 1), int(args.get("last") or 0)
    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as exc:
        locked = "password" in str(exc).lower()
        raise CannotOpen(
            "the PDF needs a password" if locked else f"the PDF is damaged: {_plain(str(exc))}",
            "encrypted" if locked else "damaged",
        ) from exc
    try:
        total = len(document)
        made = []
        for number in range(first, min(last or total, total) + 1):
            page = document[number - 1]
            try:
                width, height = page.get_size()
                scale = min(side / max(width, height, 1.0), 4.0)
                out = work / f"page-{number:05d}.jpg"
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil().convert("RGB")
                image.save(out, "JPEG", quality=82, optimize=True)
                lines = _lines(page)
                made.append(
                    {
                        "page": number,
                        "file": out.name,
                        "width": image.width,
                        "height": image.height,
                        "lines": lines,
                        "characters": sum(len(line["text"]) for line in lines),
                    }
                )
                bitmap.close()
            finally:
                page.close()
        return {"pages": made, "total": total}
    finally:
        document.close()


def count(path: str, _work: Path, _args: dict[str, Any]) -> dict[str, Any]:
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as exc:
        locked = "password" in str(exc).lower()
        raise CannotOpen(
            "the PDF needs a password" if locked else f"the PDF is damaged: {_plain(str(exc))}",
            "encrypted" if locked else "damaged",
        ) from exc
    try:
        characters = []
        for number in range(len(document)):
            page = document[number]
            words = page.get_textpage()
            characters.append(len(words.get_text_range().split()))
            words.close()
            page.close()
        return {"total": len(characters), "words": characters}
    finally:
        document.close()


def about(_path: str, _work: Path, _args: dict[str, Any]) -> dict[str, Any]:
    done = _run(["ffmpeg", "-version"], 20)
    return {
        "revision": REVISION,
        "ffmpeg": str(done.stdout).splitlines()[0][:120] if done.stdout else None,
        "heif": bool(shutil.which("heif-dec") or shutil.which("heif-convert")),
    }


OPERATIONS = {
    one.__name__: one
    for one in (about, captions, count, pages, picture, playable, probe, scenes, sound, stills)
}


def answer(request: dict[str, Any], spool: Path | None = None) -> dict[str, Any]:
    operation = OPERATIONS.get(str(request.get("op") or ""))
    if operation is None:
        return {"ok": False, "code": "unknown", "error": "unknown operation"}
    work = Path(str(request.get("work") or ""))
    path = str(request.get("path") or "")
    if spool is not None:
        inside = spool.resolve()
        for one in (work, Path(path)) if path else (work,):
            if not one.resolve().is_relative_to(inside):
                return {"ok": False, "code": "outside", "error": "the file is outside the spool"}
    try:
        work.mkdir(parents=True, exist_ok=True)
        return {"ok": True, **operation(path, work, dict(request.get("args") or {}))}
    except CannotOpen as exc:
        return {"ok": False, "code": exc.code, "error": str(exc)}
    except MemoryError:
        return {"ok": False, "code": "too_large", "error": "the file needs too much memory"}
    except Exception as exc:
        return {"ok": False, "code": "unreadable", "error": f"{type(exc).__name__}: {exc}"[:300]}


def _limits() -> None:
    try:
        import resource

        most = int(os.environ.get("PHEASANT_MEDIA_MEMORY_MB") or 480) << 20
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 30, 4 << 30))
        if os.environ.get("PHEASANT_MEDIA_LIMIT_ADDRESS_SPACE") == "1":
            resource.setrlimit(resource.RLIMIT_AS, (most, most))
    except (ImportError, ValueError, OSError):
        return


def _serve_one(connection: socket.socket, spool: Path, turn: threading.Lock) -> None:
    with connection:
        connection.settimeout(30)
        held = b""
        while not held.endswith(b"\n"):
            piece = connection.recv(65536)
            if not piece or len(held) > MAX_LINE:
                return
            held += piece
        with turn:
            done = subprocess.run(
                [sys.executable, "-I", __file__, "one", str(spool)],
                input=held,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=STEP_SECONDS * 5,
                check=False,
            )
        reply = (
            done.stdout
            or json.dumps(
                {
                    "ok": False,
                    "code": "too_large" if done.returncode in {-9, 137} else "unreadable",
                    "error": "the file needs too much memory"
                    if done.returncode in {-9, 137}
                    else "the opener stopped while reading the file",
                }
            ).encode()
        )
        connection.settimeout(30)
        connection.sendall(reply.rstrip(b"\n") + b"\n")


def serve(path: str, spool: str) -> None:
    held = Path(path)
    held.unlink(missing_ok=True)
    turn = threading.Lock()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as door:
        door.bind(path)
        held.chmod(0o660)
        door.listen(16)
        while True:
            connection, _ = door.accept()
            threading.Thread(
                target=_guarded, args=(connection, Path(spool), turn), daemon=True
            ).start()


def _guarded(connection: socket.socket, spool: Path, turn: threading.Lock) -> None:
    try:
        _serve_one(connection, spool, turn)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"request ended: {type(exc).__name__}", file=sys.stderr, flush=True)


def main(arguments: list[str]) -> int:
    if arguments[:1] == ["serve"]:
        serve(
            os.environ.get("PHEASANT_MEDIA_SOCKET", "/run/pheasant-media/open.sock"),
            os.environ.get("PHEASANT_MEDIA_SPOOL", "/run/pheasant-media/spool"),
        )
        return 0
    if arguments[:1] == ["one"]:
        _limits()
        spool = Path(arguments[1]) if len(arguments) > 1 else None
        sys.stdout.write(json.dumps(answer(json.loads(sys.stdin.read()), spool)) + "\n")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
