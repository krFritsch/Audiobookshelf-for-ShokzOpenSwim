"""Locating ffmpeg and cutting the source audio into one mp3 per chapter."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from .config import tools_dir
from .planning import Segment

# Official Windows build (static, includes ffprobe).
FFMPEG_WINDOWS_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"

_EXE = ".exe" if os.name == "nt" else ""
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class FfmpegError(Exception):
    pass


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def find_ffmpeg(configured: str = "") -> Optional[Tuple[Path, Optional[Path]]]:
    """Return (ffmpeg, ffprobe) from the configured path, PATH or a local copy."""
    candidates: List[Path] = []
    if configured:
        candidates.append(Path(configured))
    on_path = shutil.which("ffmpeg")
    if on_path:
        candidates.append(Path(on_path))
    candidates.append(tools_dir() / f"ffmpeg{_EXE}")
    app_dir = _app_dir()
    candidates.append(app_dir / f"ffmpeg{_EXE}")
    candidates.append(app_dir / "ffmpeg" / "bin" / f"ffmpeg{_EXE}")

    for candidate in candidates:
        if candidate.is_file():
            probe = candidate.with_name(f"ffprobe{_EXE}")
            if not probe.is_file():
                found = shutil.which("ffprobe")
                probe = Path(found) if found else None
            return candidate, probe
    return None


def download_ffmpeg(
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[threading.Event] = None,
) -> Path:
    """Fetch a static ffmpeg build into the app's tools folder (Windows only)."""
    if os.name != "nt":
        raise FfmpegError(
            "Automatic download is only available on Windows. "
            "Install ffmpeg with your package manager instead."
        )
    import requests  # local import: only needed for this optional path

    target = tools_dir()
    archive = target / "ffmpeg-download.zip"
    try:
        with requests.get(FFMPEG_WINDOWS_ZIP, stream=True, timeout=60) as resp:
            if resp.status_code >= 400:
                raise FfmpegError(f"Download failed (HTTP {resp.status_code}).")
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(archive, "wb") as handle:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if cancel is not None and cancel.is_set():
                        raise FfmpegError("Cancelled.")
                    handle.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)
        with zipfile.ZipFile(archive) as zf:
            for name in zf.namelist():
                base = os.path.basename(name)
                if base.lower() in ("ffmpeg.exe", "ffprobe.exe"):
                    with zf.open(name) as src, open(target / base, "wb") as dst:
                        shutil.copyfileobj(src, dst)
    except Exception as exc:  # noqa: BLE001 - surfaced to the user as a message
        raise FfmpegError(str(exc)) from exc
    finally:
        archive.unlink(missing_ok=True)

    ffmpeg = target / "ffmpeg.exe"
    if not ffmpeg.is_file():
        raise FfmpegError("The downloaded archive did not contain ffmpeg.exe.")
    return ffmpeg


def _run(args: List[str], cancel: Optional[threading.Event]) -> None:
    try:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
    except OSError as exc:
        raise FfmpegError(f"Could not start ffmpeg: {exc}") from exc

    output: List[str] = []
    assert proc.stdout is not None
    try:
        while True:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                raise FfmpegError("Cancelled.")
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            output.append(line.decode("utf-8", "replace"))
            del output[:-40]
    finally:
        proc.stdout.close()
        proc.wait()

    if proc.returncode != 0:
        raise FfmpegError("ffmpeg failed:\n" + "".join(output[-15:]).strip())


def _encode_args(
    ffmpeg: Path,
    source: Path,
    offset: float,
    duration: float,
    dest: Path,
    bitrate: int,
    mono: bool,
) -> List[str]:
    args = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        f"{max(0.0, offset):.3f}",
        "-i",
        str(source),
        "-t",
        f"{max(0.1, duration):.3f}",
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-c:a",
        "libmp3lame",
        "-b:a",
        f"{bitrate}k",
        "-ar",
        "44100",
    ]
    if mono:
        args += ["-ac", "1"]
    args.append(str(dest))
    return args


def encode_chapter(
    ffmpeg: Path,
    segments: List[Segment],
    sources: dict,
    dest: Path,
    tags: dict,
    bitrate: int = 64,
    mono: bool = True,
    cancel: Optional[threading.Event] = None,
) -> None:
    """Write one chapter as a single mp3, joining slices when it spans files."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(dest.name + ".tmp.mp3")
    parts: List[Path] = []
    try:
        if len(segments) == 1:
            segment = segments[0]
            _run(
                _encode_args(
                    ffmpeg,
                    sources[segment.file.ino],
                    segment.offset,
                    segment.duration,
                    temp,
                    bitrate,
                    mono,
                ),
                cancel,
            )
        else:
            for index, segment in enumerate(segments):
                part = dest.with_name(f"{dest.name}.part{index}.mp3")
                parts.append(part)
                _run(
                    _encode_args(
                        ffmpeg,
                        sources[segment.file.ino],
                        segment.offset,
                        segment.duration,
                        part,
                        bitrate,
                        mono,
                    ),
                    cancel,
                )
            listing = dest.with_name(dest.name + ".parts.txt")
            # The concat demuxer resolves relative entries against the list file's
            # own folder, so the parts must be written as absolute paths.
            listing.write_text(
                "\n".join(
                    "file '{}'".format(
                        str(p.resolve()).replace("\\", "/").replace("'", "'\\''")
                    )
                    for p in parts
                ),
                encoding="utf-8",
            )
            parts.append(listing)
            _run(
                [
                    str(ffmpeg),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(listing),
                    "-c",
                    "copy",
                    str(temp),
                ],
                cancel,
            )
        _write_tags(ffmpeg, temp, dest, tags, cancel)
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
        temp.unlink(missing_ok=True)


def _write_tags(
    ffmpeg: Path,
    source: Path,
    dest: Path,
    tags: dict,
    cancel: Optional[threading.Event],
) -> None:
    args = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-c",
        "copy",
        "-id3v2_version",
        "3",
        "-write_id3v1",
        "1",
    ]
    for key, value in tags.items():
        if value:
            args += ["-metadata", f"{key}={value}"]
    args.append(str(dest))
    _run(args, cancel)
