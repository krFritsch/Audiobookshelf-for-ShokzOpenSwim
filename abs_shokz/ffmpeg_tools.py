"""Locating ffmpeg and cutting the source audio into one mp3 per chapter."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import threading
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple
from urllib.parse import urlsplit

from .config import tools_dir
from .planning import Segment

# Official Windows build (static, includes ffprobe).
FFMPEG_WINDOWS_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
# The digest the publisher states for that archive. It cannot be pinned in this
# file: the URL above always serves the newest build, so a hard-coded hash would
# start rejecting a legitimate download the day ffmpeg next releases.
FFMPEG_WINDOWS_SHA256 = FFMPEG_WINDOWS_ZIP + ".sha256"

# Only these are taken out of the archive, by base name, so nothing else in it
# can be written to disk.
WANTED_TOOLS = ("ffmpeg.exe", "ffprobe.exe")
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_MEMBER_BYTES = 512 * 1024 * 1024

_EXE = ".exe" if os.name == "nt" else ""
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SHA256_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class FfmpegError(Exception):
    pass


class ChecksumError(FfmpegError):
    """The download did not match the checksum published for it."""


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


def _is_secure_url(url: str) -> bool:
    """HTTPS, or plain HTTP to this machine - loopback never crosses a network."""
    parts = urlsplit(url or "")
    scheme = parts.scheme.lower()
    if scheme == "https":
        return True
    return scheme == "http" and (parts.hostname or "").lower() in _LOOPBACK_HOSTS


def parse_sha256(text: str) -> str:
    """Pull the digest out of a checksum file (bare hash, or 'hash  filename')."""
    match = _SHA256_RE.search(text or "")
    if not match:
        raise ChecksumError("The published checksum file contained no SHA-256 digest.")
    return match.group(1).lower()


def fetch_sha256(url: str, timeout: int = 30) -> str:
    """Read the digest the publisher states for a download."""
    import requests  # local import: only needed for this optional path

    try:
        resp = requests.get(url, timeout=timeout)
    except requests.RequestException as exc:
        raise ChecksumError(
            f"Could not fetch the checksum from {url}: {exc}\n\n"
            "ffmpeg was not installed, because it cannot be verified."
        ) from exc
    if resp.status_code >= 400:
        raise ChecksumError(
            f"Could not fetch the checksum from {url} (HTTP {resp.status_code}).\n\n"
            "ffmpeg was not installed, because it cannot be verified."
        )
    return parse_sha256(resp.text)


def download_verified(
    url: str,
    dest: Path,
    expected_sha256: str,
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[threading.Event] = None,
    timeout: int = 60,
) -> str:
    """Stream `url` to `dest`, hashing as it goes.

    The file is deleted and ChecksumError raised unless the digest matches, so a
    corrupted or substituted download is never left on disk to be executed.
    """
    if not _is_secure_url(url):
        raise FfmpegError(f"Refusing to download over an unencrypted connection: {url}")
    import requests  # local import: only needed for this optional path

    expected = (expected_sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(expected):
        raise ChecksumError(f"{expected_sha256!r} is not a SHA-256 digest.")

    digest = hashlib.sha256()
    received = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with requests.get(url, stream=True, timeout=timeout) as resp:
            if resp.status_code >= 400:
                raise FfmpegError(f"Download failed (HTTP {resp.status_code}).")
            total = int(resp.headers.get("Content-Length") or 0)
            with open(dest, "wb") as handle:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if cancel is not None and cancel.is_set():
                        raise FfmpegError("Cancelled.")
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > MAX_DOWNLOAD_BYTES:
                        raise FfmpegError("The download is far larger than expected - aborted.")
                    handle.write(chunk)
                    digest.update(chunk)
                    if on_progress:
                        on_progress(received, total)
    except requests.RequestException as exc:
        dest.unlink(missing_ok=True)
        raise FfmpegError(f"Download failed: {exc}") from exc
    except BaseException:
        dest.unlink(missing_ok=True)
        raise

    actual = digest.hexdigest()
    if actual != expected:
        dest.unlink(missing_ok=True)
        raise ChecksumError(
            "The download does not match the checksum published for it and was "
            "discarded. Nothing was installed.\n\n"
            f"expected: {expected}\n"
            f"received: {actual}"
        )
    return actual


def extract_tools(archive: Path, target: Path) -> List[Path]:
    """Take only the wanted executables out of `archive`, by base name.

    Paths inside the archive are ignored entirely, so a member such as
    ``../../ffmpeg.exe`` cannot escape `target`.
    """
    written: List[Path] = []
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                base = os.path.basename(info.filename.replace("\\", "/"))
                if base.lower() not in WANTED_TOOLS:
                    continue
                if info.file_size > MAX_MEMBER_BYTES:
                    raise FfmpegError(f"{base} inside the archive is implausibly large.")
                dest = target / base
                with zf.open(info) as src, open(dest, "wb") as handle:
                    shutil.copyfileobj(src, handle)
                written.append(dest)
    except zipfile.BadZipFile as exc:
        raise FfmpegError(f"The downloaded archive is not a valid zip file: {exc}") from exc
    return written


def download_ffmpeg(
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[threading.Event] = None,
    expected_sha256: str = "",
    on_log: Optional[Callable[[str], None]] = None,
) -> Path:
    """Fetch a static ffmpeg build into the app's tools folder (Windows only).

    The archive is checked against the digest the publisher states for it before
    anything is unpacked; pass `expected_sha256` to check against your own.
    """
    if os.name != "nt":
        raise FfmpegError(
            "Automatic download is only available on Windows. "
            "Install ffmpeg with your package manager instead."
        )
    target = tools_dir()
    archive = target / "ffmpeg-download.zip"

    expected = expected_sha256 or fetch_sha256(FFMPEG_WINDOWS_SHA256)
    if on_log:
        on_log(f"Publisher checksum: {expected}")

    try:
        actual = download_verified(
            FFMPEG_WINDOWS_ZIP, archive, expected, on_progress, cancel
        )
        if on_log:
            on_log(f"Checksum verified: {actual}")
        extract_tools(archive, target)
    finally:
        archive.unlink(missing_ok=True)

    ffmpeg = target / "ffmpeg.exe"
    if not ffmpeg.is_file():
        raise FfmpegError("The verified archive did not contain ffmpeg.exe.")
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


def run_capture(
    args: List[str],
    cancel: Optional[threading.Event] = None,
    timeout: Optional[float] = None,
) -> str:
    """Run ffmpeg and return everything it printed (for measurement passes).

    Reads in chunks rather than by line on purpose: ffmpeg writes its progress
    with carriage returns and no newline, so a readline() here blocks for the
    whole run - which made Cancel do nothing and the window look hung.
    """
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

    chunks: List[str] = []
    started = time.monotonic()
    assert proc.stdout is not None
    try:
        while True:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                raise FfmpegError("Cancelled.")
            if timeout is not None and time.monotonic() - started > timeout:
                proc.terminate()
                raise FfmpegError(f"ffmpeg took longer than {timeout:.0f}s; gave up.")
            chunk = proc.stdout.read1(8192)
            if not chunk:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            chunks.append(chunk.decode("utf-8", "replace"))
    finally:
        proc.stdout.close()
        proc.wait()

    output = "".join(chunks)
    if proc.returncode != 0:
        raise FfmpegError(
            "ffmpeg failed:\n" + "\n".join(output.splitlines()[-15:]).strip()
        )
    return output


def _encode_args(
    ffmpeg: Path,
    source: Path,
    offset: float,
    duration: float,
    dest: Path,
    bitrate: int,
    mono: bool,
    audio_filter: str = "",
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
    ]
    if audio_filter:
        # Loudness matching, when the caller asked for it. Every chapter of a
        # book is given the same filter string, so they all move by one gain.
        args += ["-af", audio_filter]
    args += [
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
    audio_filter: str = "",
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
                    audio_filter,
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
                        audio_filter,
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
