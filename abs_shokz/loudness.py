"""Match every book to the same perceived loudness.

Audiobooks arrive mastered at very different levels - publisher to publisher,
and sometimes narrator to narrator. On a bone-conduction player underwater,
where ambient noise is high and you cannot easily reach the volume buttons,
that difference is the difference between comfortable and unusable.

This measures loudness the way broadcasters do (EBU R128 / ITU-R BS.1770,
in LUFS) rather than by peak or raw RMS, because LUFS tracks what the ear
actually hears.

One gain for the whole book
---------------------------
The span being exported is measured **once**, and that single constant gain is
applied to every chapter in it. Normalising each chapter on its own would drag
a whispered chapter up and push a loud one down, flattening the contrast the
narrator intended and making the book sound as though the volume knob moved
between chapters. Measuring once keeps every chapter's level *relative to its
own book* while making different books match each other - which is what
"every book at the same level" actually requires.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from .ffmpeg_tools import FfmpegError, run_capture
from .planning import Segment

# Integrated-loudness targets, in LUFS. Lower is quieter.
TARGET_CHOICES = ("-14", "-16", "-18", "-23")
TARGET_NOTES = {
    "-14": "Loudest - streaming level, for noisy pools",
    "-16": "Recommended - Apple Books audiobook level",
    "-18": "Gentle - close to the Audible/ACX range",
    "-23": "Broadcast EBU R128 - usually too quiet to swim to",
}
DEFAULT_TARGET = -16.0

# Leave headroom under 0 dBFS: lossy encoders overshoot the decoded waveform,
# so normalising right up to the ceiling reintroduces clipping after encoding.
TRUE_PEAK_CEILING = -1.5
TARGET_LRA = 11.0

# Analysis is sampled rather than exhaustive. Narration is a very stationary
# signal, so a few minutes spread across the export gives essentially the same
# integrated figure as decoding all of it - and it keeps the wait constant
# instead of growing with how much you asked for. Decoding a full 2-hour export
# took over a minute, during which the window had nothing to show.
MAX_ANALYSIS_SECONDS = 240.0
SAMPLE_WINDOW_SECONDS = 20.0
MEASURE_TIMEOUT_SECONDS = 180.0

_JSON_BLOCK = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


@dataclass
class Loudness:
    """What one measurement pass found, plus the target it will be taken to."""

    target_i: float
    measured_i: float
    measured_tp: float
    measured_lra: float
    measured_thresh: float
    offset: float

    @property
    def gain_db(self) -> float:
        """How far the whole book is moved. Informational only."""
        return self.target_i - self.measured_i

    def filter_string(self, sample_rate: int = 44100) -> str:
        """One constant gain for the whole book, then a safety limiter.

        Deliberately *not* ffmpeg's two-pass ``loudnorm`` apply step. With
        ``linear=true`` that filter silently falls back to a dynamic,
        per-input mode whenever the target LRA sits below the source's - and
        a book whose chapters differ in level has exactly that shape. The
        fallback re-levels every chapter independently, which is the one
        behaviour this feature exists to avoid, and it does it without
        failing, so it would ship unnoticed.

        Applying the measured gain directly cannot drift that way. The
        limiter catches the peaks the boost would otherwise push past the
        ceiling; the resample is here because loudnorm-style chains run at
        192 kHz and would otherwise leave the output there.
        """
        limit = 10 ** (TRUE_PEAK_CEILING / 20.0)
        return (
            f"volume={self.gain_db:+.2f}dB,"
            f"alimiter=limit={limit:.4f}:attack=5:release=50:level=0,"
            f"aresample={sample_rate}"
        )


def _slice_span(segments: List[Segment], start: float, length: float) -> List[Segment]:
    """The part of the export between `start` and `start + length` seconds."""
    out: List[Segment] = []
    end = start + length
    position = 0.0
    for segment in segments:
        seg_start, seg_end = position, position + segment.duration
        position = seg_end
        low, high = max(start, seg_start), min(end, seg_end)
        if high - low <= 0.01:
            continue
        out.append(
            Segment(
                file=segment.file,
                offset=segment.offset + (low - seg_start),
                duration=high - low,
            )
        )
    return out


def sample_windows(
    segments: List[Segment],
    max_total: float = MAX_ANALYSIS_SECONDS,
    window: float = SAMPLE_WINDOW_SECONDS,
) -> List[Segment]:
    """Pick evenly spread windows to measure, or everything if it is short.

    The windows are spread across the export so a quiet opening or a loud
    finale cannot skew the result the way one contiguous sample would.
    """
    total = sum(s.duration for s in segments)
    if total <= max_total:
        return list(segments)
    count = max(1, int(max_total // window))
    sampled: List[Segment] = []
    for index in range(count):
        centre = total * (index + 0.5) / count
        start = max(0.0, min(centre - window / 2.0, total - window))
        sampled.extend(_slice_span(segments, start, window))
    return sampled


def write_concat_list(
    segments: List[Segment], sources: Dict[str, Path], dest: Path
) -> Path:
    """Describe the exported span as one continuous stream for ffmpeg.

    `inpoint`/`outpoint` let the concat demuxer read just the slice each
    chapter uses, so the measurement covers exactly the audio being written -
    no more, and without decoding hours of book that are not being exported.
    """
    lines: List[str] = []
    for segment in segments:
        path = str(sources[segment.file.ino].resolve()).replace("\\", "/")
        lines.append("file '{}'".format(path.replace("'", "'\\''")))
        lines.append(f"inpoint {segment.offset:.3f}")
        lines.append(f"outpoint {segment.offset + segment.duration:.3f}")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def parse_measurement(output: str, target_i: float) -> Loudness:
    """Pull loudnorm's JSON summary out of ffmpeg's output."""
    match = None
    for match in _JSON_BLOCK.finditer(output or ""):
        pass  # keep the last block; earlier ones can be progress noise
    if match is None:
        raise FfmpegError("ffmpeg reported no loudness measurement.")
    try:
        data = json.loads(match.group(0))
        return Loudness(
            target_i=target_i,
            measured_i=float(data["input_i"]),
            measured_tp=float(data["input_tp"]),
            measured_lra=float(data["input_lra"]),
            measured_thresh=float(data["input_thresh"]),
            offset=float(data.get("target_offset", 0.0)),
        )
    except (ValueError, KeyError) as exc:
        raise FfmpegError(f"Could not read the loudness measurement: {exc}") from exc


def measure(
    ffmpeg: Path,
    segments: List[Segment],
    sources: Dict[str, Path],
    work_dir: Path,
    target_i: float = DEFAULT_TARGET,
    cancel: Optional[threading.Event] = None,
) -> Loudness:
    """Measure the export in one pass, sampling it when it is long."""
    if not segments:
        raise FfmpegError("Nothing to measure.")
    listing = work_dir / "loudness-span.txt"
    write_concat_list(sample_windows(segments), sources, listing)
    try:
        output = run_capture(
            [
                str(ffmpeg),
                "-hide_banner",
                "-nostdin",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(listing),
                "-vn",
                "-af",
                f"loudnorm=I={target_i}:TP={TRUE_PEAK_CEILING}:LRA={TARGET_LRA}"
                ":print_format=json",
                "-f",
                "null",
                "-",
            ],
            cancel=cancel,
            timeout=MEASURE_TIMEOUT_SECONDS,
        )
    finally:
        listing.unlink(missing_ok=True)
    return parse_measurement(output, target_i)
