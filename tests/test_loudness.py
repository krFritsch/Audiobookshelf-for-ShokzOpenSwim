"""Loudness matching: parsing, and real end-to-end behaviour through ffmpeg."""

import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import abs_shokz.pipeline as pipeline  # noqa: E402
from abs_shokz.ffmpeg_tools import FfmpegError, find_ffmpeg, run_capture  # noqa: E402
from abs_shokz.loudness import (  # noqa: E402
    DEFAULT_TARGET,
    Loudness,
    measure,
    parse_measurement,
    sample_windows,
    write_concat_list,
)
from abs_shokz.planning import AudioFile, Segment  # noqa: E402
from abs_shokz.planning import build_plan  # noqa: E402

_found = find_ffmpeg()
FFMPEG = _found[0] if _found else None

SAMPLE_JSON = """
[Parsed_loudnorm_0 @ 0x55] 
{
	"input_i" : "-27.45",
	"input_tp" : "-9.08",
	"input_lra" : "4.20",
	"input_thresh" : "-37.80",
	"output_i" : "-16.01",
	"target_offset" : "0.31"
}
"""


def make_source(ffmpeg, path, seconds, amplitude):
    """A chunk of pink noise at a given amplitude - closer to speech than a tone."""
    subprocess.run(
        [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", f"anoisesrc=color=pink:duration={seconds}:sample_rate=44100:amplitude={amplitude}",
         "-c:a", "aac", "-b:a", "96k", str(path)],
        check=True,
    )


def integrated_lufs(ffmpeg, path):
    """Read a finished file's integrated loudness back out of ffmpeg."""
    out = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-nostdin", "-i", str(path),
         "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
        capture_output=True,
    ).stderr.decode("utf-8", "replace")
    matches = re.findall(r"I:\s*(-?\d+\.\d+)\s*LUFS", out)
    return float(matches[-1]) if matches else None


class TestParsing(unittest.TestCase):
    def test_reads_the_json_summary(self):
        result = parse_measurement(SAMPLE_JSON, -16.0)
        self.assertAlmostEqual(result.measured_i, -27.45)
        self.assertAlmostEqual(result.measured_tp, -9.08)
        self.assertAlmostEqual(result.offset, 0.31)
        self.assertAlmostEqual(result.gain_db, 11.45, places=2)

    def test_missing_measurement_is_an_error(self):
        for text in ("", "ffmpeg version 7.0", "{}"):
            with self.assertRaises(FfmpegError):
                parse_measurement(text, -16.0)

    def test_filter_is_a_constant_gain_plus_a_limiter(self):
        f = Loudness(-16.0, -27.45, -9.08, 4.2, -37.8, 0.31).filter_string()
        self.assertIn("volume=+11.45dB", f)   # the measured gain, applied flat
        self.assertIn("alimiter=", f)         # catches peaks the boost pushes up
        self.assertIn("level=0", f)           # alimiter must not auto-level
        self.assertNotIn("loudnorm", f)       # never the mode-switching apply step
        self.assertTrue(f.endswith("aresample=44100"))

    def test_concat_list_covers_only_the_exported_slices(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = {"id": "x", "media": {
                "metadata": {"title": "T"},
                "audioFiles": [{"index": 1, "ino": "a", "duration": 60.0,
                                "metadata": {"filename": "a.m4b", "ext": ".m4b", "size": 1}}],
                "chapters": [{"start": 0, "end": 20, "title": "One"},
                             {"start": 20, "end": 40, "title": "Two"}]}}
            plan = build_plan(item, {"currentTime": 25.0}, target_seconds=10)
            segs = [s for c in plan.chapters for s in c.segments]
            dest = Path(tmp) / "list.txt"
            write_concat_list(segs, {"a": Path(tmp) / "a.m4b"}, dest)
            text = dest.read_text()
            self.assertIn("inpoint 20.000", text)
            self.assertIn("outpoint 40.000", text)
            self.assertNotIn("inpoint 0.000", text)


@unittest.skipIf(FFMPEG is None, "ffmpeg not installed")
class TestLoudnessEndToEnd(unittest.TestCase):
    """Two books mastered 18 dB apart must come out matching."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        # Each "book": a loud chapter then a deliberately quieter one.
        for name, scale in (("loud", 1.0), ("quiet", 0.125)):
            for chapter, rel in (("c1", 1.0), ("c2", 0.25)):
                make_source(FFMPEG, cls.dir / f"{name}-{chapter}.m4a", 12, scale * rel)
            subprocess.run(
                [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
                 "-i", str(cls.dir / f"{name}-c1.m4a"),
                 "-i", str(cls.dir / f"{name}-c2.m4a"),
                 "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1",
                 "-c:a", "aac", "-b:a", "96k", str(cls.dir / f"{name}.m4b")],
                check=True,
            )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _item(self, name):
        return {"id": f"li_{name}", "media": {
            "metadata": {"title": name.title(), "authorName": "A"},
            "audioFiles": [{"index": 1, "ino": "1", "duration": 24.0,
                            "metadata": {"filename": f"{name}.m4b", "ext": ".m4b", "size": 1}}],
            "chapters": [{"start": 0, "end": 12, "title": "One"},
                         {"start": 12, "end": 24, "title": "Two"}]}}

    def _export(self, name, normalize=True):
        """Run the real job with a fake client that copies the local file."""
        plan = build_plan(self._item(name), {"currentTime": 0.0}, target_seconds=24)
        src = self.dir / f"{name}.m4b"

        class FakeClient:
            def download_file(self, item_id, ino, dest, on_bytes=None, cancel=None):
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
                return dest

        cache = self.dir / f"cache-{name}-{normalize}"
        cache.mkdir(exist_ok=True)
        original, pipeline.cache_dir = pipeline.cache_dir, lambda: cache
        logs = []
        try:
            folder = pipeline.run_job(
                FakeClient(), plan, self.dir / f"out-{name}-{normalize}", FFMPEG,
                pipeline.Reporter(logs.append, lambda v: None, lambda s: None,
                                  threading.Event()),
                normalize_loudness=normalize, loudness_target=DEFAULT_TARGET,
            )
        finally:
            pipeline.cache_dir = original
        return sorted(folder.glob("*.mp3")), logs

    def _book_lufs(self, files):
        """Loudness of the export as a whole - the level the target applies to."""
        import uuid
        tag = uuid.uuid4().hex[:8]
        listing = self.dir / f"concat-{tag}.txt"
        listing.write_text(
            "\n".join(f"file '{f.resolve()}'" for f in files), encoding="utf-8"
        )
        merged = self.dir / f"merged-{tag}.mp3"
        subprocess.run(
            [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
             "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(merged)],
            check=True,
        )
        return integrated_lufs(FFMPEG, merged)

    def test_books_mastered_apart_end_up_at_the_same_level(self):
        loud, _ = self._export("loud")
        quiet, _ = self._export("quiet")
        a = self._book_lufs(loud)
        b = self._book_lufs(quiet)
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertAlmostEqual(a, b, delta=1.5)

    def test_the_book_as_a_whole_hits_the_target(self):
        """The target is a property of the book, not of each chapter: a loud
        chapter is meant to land above it and a quiet one below."""
        files, _ = self._export("loud")
        self.assertAlmostEqual(self._book_lufs(files), DEFAULT_TARGET, delta=1.5)
        chapters = [integrated_lufs(FFMPEG, f) for f in files]
        self.assertGreater(chapters[0], DEFAULT_TARGET)
        self.assertLess(chapters[1], DEFAULT_TARGET)

    def test_chapter_contrast_inside_a_book_survives(self):
        """The point of one gain per book: chapter 2 must stay quieter."""
        files, _ = self._export("loud")
        first = integrated_lufs(FFMPEG, files[0])
        second = integrated_lufs(FFMPEG, files[1])
        self.assertGreater(first - second, 6.0)

    def test_without_normalising_the_books_stay_apart(self):
        loud, _ = self._export("loud", normalize=False)
        quiet, _ = self._export("quiet", normalize=False)
        gap = self._book_lufs(loud) - self._book_lufs(quiet)
        self.assertGreater(gap, 10.0)

    def test_the_measured_gain_is_reported(self):
        _, logs = self._export("quiet")
        self.assertTrue(any("LUFS" in line for line in logs), logs)

    def test_measure_rejects_an_empty_span(self):
        with self.assertRaises(FfmpegError):
            measure(FFMPEG, [], {}, self.dir)


class TestSampling(unittest.TestCase):
    """Analysis is bounded so the wait does not grow with the export."""

    @staticmethod
    def _span(seconds, pieces=1):
        each = seconds / pieces
        return [
            Segment(
                file=AudioFile(ino=str(i), filename=f"{i}.m4b", ext="m4b",
                               duration=each, size=1),
                offset=0.0,
                duration=each,
            )
            for i in range(pieces)
        ]

    def test_a_short_export_is_measured_whole(self):
        span = self._span(120.0)
        self.assertEqual(sample_windows(span, max_total=240.0), span)

    def test_a_long_export_is_capped(self):
        windows = sample_windows(self._span(7200.0), max_total=240.0, window=20.0)
        self.assertAlmostEqual(sum(w.duration for w in windows), 240.0, delta=1.0)

    def test_the_wait_stops_growing_with_the_export(self):
        short = sum(w.duration for w in sample_windows(self._span(3600.0)))
        long = sum(w.duration for w in sample_windows(self._span(36000.0)))
        self.assertAlmostEqual(short, long, delta=1.0)

    def test_windows_are_spread_across_the_whole_export(self):
        """A drifting level must not be judged from one contiguous chunk."""
        windows = sample_windows(self._span(6000.0, pieces=10), max_total=200.0, window=20.0)
        touched = {w.file.ino for w in windows}
        self.assertGreaterEqual(len(touched), 8)

    def test_windows_stay_inside_the_source(self):
        for w in sample_windows(self._span(7200.0, pieces=4), max_total=240.0, window=20.0):
            self.assertGreaterEqual(w.offset, 0.0)
            self.assertLessEqual(w.offset + w.duration, w.file.duration + 0.01)


@unittest.skipIf(FFMPEG is None, "ffmpeg not installed")
class TestRunCaptureIsInterruptible(unittest.TestCase):
    """Regression: ffmpeg writes progress with carriage returns and no newline,
    so reading by line blocked for the whole run - Cancel did nothing and the
    window looked hung."""

    LONG = ["-f", "lavfi", "-i", "anoisesrc=duration=900:sample_rate=44100",
            "-af", "loudnorm=print_format=json", "-f", "null", "-"]

    def test_cancel_is_noticed_promptly(self):
        cancel = threading.Event()
        threading.Timer(0.4, cancel.set).start()
        start = time.monotonic()
        with self.assertRaises(FfmpegError) as caught:
            run_capture([str(FFMPEG), "-hide_banner", "-nostdin"] + self.LONG, cancel=cancel)
        elapsed = time.monotonic() - start
        self.assertIn("Cancel", str(caught.exception))
        self.assertLess(elapsed, 5.0, f"cancel took {elapsed:.1f}s to be noticed")

    def test_a_runaway_measurement_times_out(self):
        start = time.monotonic()
        with self.assertRaises(FfmpegError) as caught:
            run_capture([str(FFMPEG), "-hide_banner", "-nostdin"] + self.LONG, timeout=1.0)
        self.assertIn("longer than", str(caught.exception))
        self.assertLess(time.monotonic() - start, 6.0)
