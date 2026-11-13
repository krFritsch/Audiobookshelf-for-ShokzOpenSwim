"""The worker: download the needed source files, then cut them into chapter mp3s."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from .absclient import AbsClient
from .config import cache_dir
from .ffmpeg_tools import FfmpegError, encode_chapter
from .loudness import DEFAULT_TARGET, measure
from .planning import Plan, format_size, sanitize

# Rough split of the progress bar between the phases.
DOWNLOAD_SHARE = 0.55
MEASURE_SHARE = 0.05


class Cancelled(Exception):
    pass


class Reporter:
    """Callbacks into the GUI (log line + 0..1 progress + status text)."""

    def __init__(
        self,
        log: Callable[[str], None],
        progress: Callable[[float], None],
        status: Callable[[str], None],
        cancel: threading.Event,
    ):
        self.log = log
        self.progress = progress
        self.status = status
        self.cancel = cancel

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()


def item_cache_dir(item_id: str) -> Path:
    path = cache_dir() / sanitize(item_id, 80)
    path.mkdir(parents=True, exist_ok=True)
    return path


def cached_path(item_id: str, ino: str, ext: str) -> Path:
    return item_cache_dir(item_id) / f"{sanitize(ino, 40)}.{ext or 'm4b'}"


def clear_cache() -> int:
    """Delete every cached source file. Returns the number of bytes freed."""
    import shutil

    root = cache_dir()
    freed = 0
    for entry in root.glob("**/*"):
        if entry.is_file():
            freed += entry.stat().st_size
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    return freed


def run_job(
    client: AbsClient,
    plan: Plan,
    output_dir: Path,
    ffmpeg: Path,
    reporter: Reporter,
    bitrate: int = 64,
    mono: bool = True,
    book_subfolder: bool = True,
    clear_output: bool = False,
    normalize_loudness: bool = True,
    loudness_target: float = DEFAULT_TARGET,
) -> Path:
    """Download + convert everything in `plan`. Returns the output folder."""
    if not plan.chapters:
        raise ValueError("Nothing to download - the plan is empty.")

    target = output_dir
    if book_subfolder:
        target = output_dir / sanitize(plan.title, 50)
    target.mkdir(parents=True, exist_ok=True)

    if clear_output:
        removed = 0
        for mp3 in sorted(target.glob("*.mp3")):
            try:
                mp3.unlink()
                removed += 1
            except OSError:
                pass
        if removed:
            reporter.log(f"Removed {removed} old mp3 file(s) from {target}")

    sources = _download_sources(client, plan, reporter)

    audio_filter = ""
    if normalize_loudness:
        audio_filter = _measure_loudness(
            plan, sources, ffmpeg, target, reporter, loudness_target
        )

    reporter.status("Converting chapters...")
    total = len(plan.chapters)
    for position, plan_chapter in enumerate(plan.chapters, start=1):
        reporter.check()
        dest = target / plan_chapter.filename
        reporter.status(f"Converting {position}/{total}: {plan_chapter.chapter.title}")
        encode_chapter(
            ffmpeg,
            plan_chapter.segments,
            sources,
            dest,
            tags={
                "title": plan_chapter.chapter.title,
                "album": plan.title,
                "artist": plan.author or "Audiobook",
                "album_artist": plan.author or "Audiobook",
                "track": str(plan_chapter.number),
                "genre": "Audiobook",
            },
            bitrate=bitrate,
            mono=mono,
            audio_filter=audio_filter,
            cancel=reporter.cancel,
        )
        reporter.log(f"{plan_chapter.filename}")
        done = DOWNLOAD_SHARE + MEASURE_SHARE
        reporter.progress(done + (1 - done) * position / total)

    reporter.progress(1.0)
    reporter.status(f"Done - {total} chapter(s) in {target}")
    return target


def _measure_loudness(
    plan: Plan,
    sources: dict,
    ffmpeg: Path,
    work_dir: Path,
    reporter: Reporter,
    loudness_target: float,
) -> str:
    """Measure the whole export once and return the filter every chapter gets.

    One measurement, one gain: chapters keep their level relative to each
    other while separate books are brought to a common target. Failure here
    is not worth losing the export over - the files are still written, just
    at their original level, and the log says so.
    """
    reporter.check()
    reporter.status("Measuring loudness (a short sample of the book)...")
    segments = [s for chapter in plan.chapters for s in chapter.segments]
    try:
        result = measure(
            ffmpeg, segments, sources, work_dir, loudness_target, reporter.cancel
        )
    except FfmpegError as exc:
        reporter.log(f"Loudness not matched ({exc}); writing at the original level.")
        reporter.progress(DOWNLOAD_SHARE + MEASURE_SHARE)
        return ""
    reporter.log(
        "Loudness {measured:+.1f} LUFS -> {target:+.1f} LUFS ({gain:+.1f} dB)".format(
            measured=result.measured_i, target=result.target_i, gain=result.gain_db
        )
    )
    reporter.progress(DOWNLOAD_SHARE + MEASURE_SHARE)
    return result.filter_string()


def _download_sources(client: AbsClient, plan: Plan, reporter: Reporter) -> dict:
    """Fetch every source file the plan touches (skipping ones already cached)."""
    sources: dict = {}
    missing = []
    for audio_file in plan.files:
        path = cached_path(plan.item_id, audio_file.ino, audio_file.ext)
        sources[audio_file.ino] = path
        if path.is_file() and (not audio_file.size or path.stat().st_size == audio_file.size):
            reporter.log(f"Cached: {audio_file.filename}")
        else:
            missing.append(audio_file)

    total_bytes = sum(f.size for f in missing) or 1
    done_bytes = 0

    for audio_file in missing:
        reporter.check()
        label = audio_file.filename
        reporter.status(f"Downloading {label} ({format_size(audio_file.size)})...")
        start_bytes = done_bytes

        def on_bytes(count: int, _start=start_bytes) -> None:
            nonlocal done_bytes
            done_bytes += count
            reporter.progress(DOWNLOAD_SHARE * min(1.0, done_bytes / total_bytes))

        client.download_file(
            plan.item_id,
            audio_file.ino,
            sources[audio_file.ino],
            on_bytes=on_bytes,
            cancel=reporter.cancel,
        )
        done_bytes = start_bytes + audio_file.size
        reporter.log(f"Downloaded: {label}")

    reporter.progress(DOWNLOAD_SHARE)
    return sources
