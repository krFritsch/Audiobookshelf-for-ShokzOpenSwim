"""Turn an Audiobookshelf library item + listening progress into a download plan.

Audiobookshelf keeps chapter marks on a single "book timeline" that runs across
all audio files of the item.  A chapter can therefore live inside one m4b/mp3
file, or straddle several of them.  This module maps chapters back onto the
concrete files and byte offsets that ffmpeg needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

# When a book has no chapter marks at all, cut it into pieces of this length.
FALLBACK_CHUNK_SECONDS = 15 * 60


@dataclass
class AudioFile:
    ino: str
    filename: str
    ext: str
    duration: float
    size: int
    start: float = 0.0  # offset on the book timeline

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class Chapter:
    index: int  # 0-based position in the book
    title: str
    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class Segment:
    """A slice of one source file that belongs to a chapter."""

    file: AudioFile
    offset: float  # seconds into the source file
    duration: float


@dataclass
class PlanChapter:
    number: int  # 1-based position in the output folder
    chapter: Chapter
    segments: List[Segment]
    duration: float
    filename: str


@dataclass
class Plan:
    item_id: str
    title: str
    author: str
    chapters: List[PlanChapter] = field(default_factory=list)
    files: List[AudioFile] = field(default_factory=list)
    start_chapter_index: int = 0
    total_chapters: int = 0
    current_time: float = 0.0
    # Where the start came from: the server's progress, or the user's choice.
    start_is_manual: bool = False
    # Every chapter of the book, so a picker can offer them all.
    all_chapters: List[Chapter] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return sum(c.duration for c in self.chapters)

    @property
    def download_bytes(self) -> int:
        return sum(f.size for f in self.files)


# --------------------------------------------------------------------- utils

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sanitize(name: str, max_length: int = 60) -> str:
    """Make a string safe as a FAT32 file name (the Shokz is a FAT32 device)."""
    name = _ILLEGAL.sub("", name or "").replace("\t", " ")
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > max_length:
        name = name[:max_length].rstrip(" .")
    return name or "Chapter"


def format_duration(seconds: float) -> str:
    seconds = int(round(max(0.0, seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024 or unit == "GB":
            return f"{num_bytes:.0f} {unit}" if unit in ("B", "KB") else f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} GB"


# ------------------------------------------------------------ item -> model


def audio_files_from_item(item: dict) -> List[AudioFile]:
    media = item.get("media") or {}
    raw_files = media.get("audioFiles") or []
    files: List[AudioFile] = []
    for raw in sorted(raw_files, key=lambda f: f.get("index") or 0):
        if raw.get("exclude"):
            continue
        meta = raw.get("metadata") or {}
        ino = str(raw.get("ino") or meta.get("ino") or "")
        if not ino:
            continue
        files.append(
            AudioFile(
                ino=ino,
                filename=meta.get("filename") or f"{ino}",
                ext=(meta.get("ext") or ".m4b").lstrip("."),
                duration=float(raw.get("duration") or 0.0),
                size=int(meta.get("size") or raw.get("size") or 0),
            )
        )
    # Prefer the offsets the server already computed, otherwise chain them.
    tracks = {str(t.get("ino")): t for t in (media.get("tracks") or []) if t.get("ino")}
    cursor = 0.0
    for audio_file in files:
        track = tracks.get(audio_file.ino)
        if track and track.get("startOffset") is not None:
            audio_file.start = float(track["startOffset"])
        else:
            audio_file.start = cursor
        cursor = audio_file.end
    return files


def chapters_from_item(item: dict, files: List[AudioFile]) -> List[Chapter]:
    media = item.get("media") or {}
    raw_chapters = media.get("chapters") or []
    chapters: List[Chapter] = []
    for index, raw in enumerate(sorted(raw_chapters, key=lambda c: float(c.get("start") or 0))):
        start = float(raw.get("start") or 0.0)
        end = float(raw.get("end") or 0.0)
        if end <= start:
            continue
        title = (raw.get("title") or "").strip() or f"Chapter {index + 1}"
        chapters.append(Chapter(index=len(chapters), title=title, start=start, end=end))
    if chapters:
        return chapters
    return _synthesize_chapters(files)


def _synthesize_chapters(files: List[AudioFile]) -> List[Chapter]:
    """No chapter marks: use one chapter per file, or fixed-length chunks."""
    chapters: List[Chapter] = []
    if len(files) > 1:
        for audio_file in files:
            title = re.sub(r"\.[^.]+$", "", audio_file.filename)
            chapters.append(
                Chapter(
                    index=len(chapters),
                    title=title or f"Part {len(chapters) + 1}",
                    start=audio_file.start,
                    end=audio_file.end,
                )
            )
        return chapters
    if not files:
        return []
    total = files[0].duration
    start = 0.0
    while start < total - 1.0:
        end = min(total, start + FALLBACK_CHUNK_SECONDS)
        chapters.append(
            Chapter(
                index=len(chapters),
                title=f"Part {len(chapters) + 1}",
                start=start,
                end=end,
            )
        )
        start = end
    return chapters


def current_time_from_item(item: dict, progress: Optional[dict] = None) -> float:
    for source in (progress or {}, item.get("userMediaProgress") or {}):
        if not source:
            continue
        if source.get("isFinished"):
            return 0.0
        value = source.get("currentTime")
        if value is not None:
            return float(value)
    return 0.0


def chapter_index_at(chapters: List[Chapter], current_time: float) -> int:
    """Index of the chapter that is currently being listened to."""
    index = 0
    for chapter in chapters:
        if current_time >= chapter.start - 0.5:
            index = chapter.index
        else:
            break
    if chapters and current_time >= chapters[-1].end - 0.5:
        # Book is at (or past) the very end - start over from the beginning.
        return 0
    return index


# ---------------------------------------------------------------- the plan


def segments_for(chapter: Chapter, files: List[AudioFile], start_at: Optional[float] = None) -> List[Segment]:
    """Map a chapter's timeline range onto slices of the concrete audio files."""
    chapter_start = chapter.start if start_at is None else max(chapter.start, start_at)
    segments: List[Segment] = []
    for audio_file in files:
        overlap_start = max(chapter_start, audio_file.start)
        overlap_end = min(chapter.end, audio_file.end)
        if overlap_end - overlap_start <= 0.05:
            continue
        segments.append(
            Segment(
                file=audio_file,
                offset=overlap_start - audio_file.start,
                duration=overlap_end - overlap_start,
            )
        )
    return segments


def build_plan(
    item: dict,
    progress: Optional[dict],
    target_seconds: float,
    trim_current_chapter: bool = False,
    start_chapter: Optional[int] = None,
) -> Plan:
    """Pick a starting chapter and enough following ones to fill the target.

    `start_chapter` is a 0-based index that overrides the listening position
    held on the server. Audiobookshelf's progress is only a default: you may
    have re-listened, or want to skip ahead, and the server cannot know that.
    Out-of-range values are clamped rather than rejected, so a stale index
    from a client cannot fail the whole export.
    """
    media = item.get("media") or {}
    metadata = media.get("metadata") or {}
    files = audio_files_from_item(item)
    chapters = chapters_from_item(item, files)

    plan = Plan(
        item_id=item.get("id") or "",
        title=(metadata.get("title") or "Audiobook").strip(),
        author=(metadata.get("authorName") or metadata.get("author") or "").strip(),
        total_chapters=len(chapters),
    )
    if not chapters or not files:
        return plan

    current_time = current_time_from_item(item, progress)
    plan.current_time = current_time
    plan.all_chapters = chapters
    if start_chapter is None:
        start_index = chapter_index_at(chapters, current_time)
    else:
        start_index = max(0, min(int(start_chapter), len(chapters) - 1))
        plan.start_is_manual = True
    plan.start_chapter_index = start_index

    collected = 0.0
    number = 1
    for chapter in chapters[start_index:]:
        start_at = None
        if trim_current_chapter and not plan.start_is_manual and chapter.index == start_index:
            start_at = min(max(current_time, chapter.start), chapter.end)
        segments = segments_for(chapter, files, start_at)
        if not segments:
            continue
        duration = sum(s.duration for s in segments)
        plan.chapters.append(
            PlanChapter(
                number=number,
                chapter=chapter,
                segments=segments,
                duration=duration,
                filename=f"{number:03d} - {sanitize(chapter.title)}.mp3",
            )
        )
        number += 1
        collected += duration
        if collected >= target_seconds:
            break

    used = {s.file.ino for c in plan.chapters for s in c.segments}
    plan.files = [f for f in files if f.ino in used]
    return plan
