from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/worker")
import opener  # noqa: E402

PATTERN = ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12:duration=4"]
TONE = ["-f", "lavfi", "-i", "sine=frequency=440:duration=4"]
H264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
AAC = ["-c:a", "aac"]
VIDEOS = {
    "h264.mp4": H264 + AAC,
    "h264.mov": H264 + AAC,
    "h264.m4v": H264 + AAC + ["-f", "mp4"],
    "hevc.mkv": ["-c:v", "libx265", "-x265-params", "log-level=error", *AAC],
    "vp9.webm": ["-c:v", "libvpx-vp9", "-cpu-used", "8", "-c:a", "libopus"],
    "av1.mkv": ["-c:v", "libsvtav1", "-preset", "12", *AAC],
    "mpeg4.avi": ["-c:v", "mpeg4", "-c:a", "libmp3lame"],
    "wmv2.wmv": ["-c:v", "wmv2", "-c:a", "wmav2"],
    "h264.flv": H264 + AAC + ["-ar", "44100"],
    "mpeg2.mpg": ["-r", "25", "-c:v", "mpeg2video", "-c:a", "mp2"],
    "h264.ts": H264 + AAC,
    "h264.3gp": H264 + AAC,
    "theora.ogv": ["-c:v", "libtheora", "-c:a", "libvorbis"],
    "mpeg2.mxf": ["-r", "25", "-c:v", "mpeg2video", "-c:a", "pcm_s16le", "-ar", "48000"],
}
SOUNDS = {
    "a.mp3": ["-c:a", "libmp3lame"],
    "a.m4a": AAC,
    "a.wav": ["-c:a", "pcm_s16le"],
    "a.flac": ["-c:a", "flac"],
    "a.ogg": ["-c:a", "libvorbis"],
    "a.aac": AAC,
    "a.opus": ["-c:a", "libopus"],
}


QUIET = {"av1.mkv": ["-svtav1-params", "enable-stat-report=0"]}


def make(target: Path, inputs: list[str], how: list[str]) -> None:
    command = ["ffmpeg", "-v", "error", "-y", *inputs, *how, str(target)]
    subprocess.run(command, check=True, timeout=120)


def pictures(folder: Path) -> list[Path]:
    from PIL import Image

    image = Image.new("RGB", (640, 360), "navy")
    made = []
    for suffix in ("png", "jpg", "webp", "gif", "tiff", "bmp", "avif"):
        made.append(folder / f"p.{suffix}")
        image.save(made[-1])
    return [*made, Path(__file__).with_name("sample.heic")]


def ask(operation: str, path: Path, work: Path, **args: object) -> dict:
    work.mkdir(exist_ok=True)
    return opener.OPERATIONS[operation](str(path), work, dict(args))


def main() -> int:
    failed: list[str] = []
    with tempfile.TemporaryDirectory(dir=sys.argv[1] if len(sys.argv) > 1 else None) as held:
        folder = Path(held)
        for names, inputs in ((VIDEOS, PATTERN + TONE), (SOUNDS, TONE)):
            for name, how in names.items():
                path, work = folder / name, folder / f"{name}.work"
                try:
                    make(path, inputs, [*how, *QUIET.get(name, [])])
                    told = ask("probe", path, work)
                    assert 3500 <= told["duration_ms"] <= 4700, told
                    ask("sound", path, work, start=0, end=told["duration_ms"])
                    if names is VIDEOS:
                        made = ask("stills", path, work, at_ms=[500])
                        assert made["stills"][0]["file"], made
                    assert any(work.iterdir()), "nothing was written"
                    print("read", name)
                except Exception as exc:
                    failed.append(f"{name}: {type(exc).__name__}: {str(exc)[-300:]}")
        for path in pictures(folder):
            try:
                told = ask("picture", path, folder / f"{path.name}.work")
                print("read", path.name, json.dumps(told)[:120])
            except Exception as exc:
                failed.append(f"{path.name}: {type(exc).__name__}: {str(exc)[-300:]}")
        broken = folder / "broken.mp4"
        broken.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 400)
        told = opener.answer({"op": "probe", "path": str(broken), "work": held}, None)
        if told.get("ok"):
            failed.append(f"broken.mp4 was read: {told}")
    print("\n".join(["", *failed]) if failed else "every format was read")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
