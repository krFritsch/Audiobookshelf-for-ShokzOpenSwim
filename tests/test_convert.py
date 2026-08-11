"""Conversion tests. Skipped automatically when ffmpeg is not installed."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from abs_shokz.ffmpeg_tools import encode_chapter, find_ffmpeg  # noqa: E402
from abs_shokz.planning import build_plan  # noqa: E402

_found = find_ffmpeg()
FFMPEG = _found[0] if _found else None


def make_source(ffmpeg: Path, path: Path, seconds: float, volume: str) -> None:
    subprocess.run(
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}:sample_rate=44100",
            "-af", f"volume={volume}", "-c:a", "aac", "-b:a", "64k", str(path),
        ],
        check=True,
    )


def measure(ffmpeg: Path, path: Path, start: float = 0, length: float = 0):
    """Return (duration_seconds, rms_dB) of (a slice of) an audio file."""
    args = [str(ffmpeg), "-hide_banner"]
    if start:
        args += ["-ss", str(start)]
    if length:
        args += ["-t", str(length)]
    args += ["-i", str(path), "-af", "astats=metadata=1:reset=0", "-f", "null", "-"]
    err = subprocess.run(args, capture_output=True).stderr.decode("utf-8", "replace")
    times = re.findall(r"time=(\d+):(\d+):(\d+\.\d+)", err)
    duration = None
    if times:
        h, m, s = times[-1]
        duration = int(h) * 3600 + int(m) * 60 + float(s)
    rms = re.findall(r"RMS level dB: (-?[\d.]+)", err)
    return duration, (float(rms[-1]) if rms else None)


@unittest.skipIf(FFMPEG is None, "ffmpeg not installed")
class TestChapterEncoding(unittest.TestCase):
    """A chapter that straddles two source files must come out as one correct mp3."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        # Two 20 s files; the second is 20 dB quieter so we can tell the halves apart.
        cls.sources = {}
        for ino, volume in (("a", "1.0"), ("b", "0.1")):
            path = cls.dir / f"{ino}.m4b"
            make_source(FFMPEG, path, 20.0, volume)
            cls.sources[ino] = path
        cls.item = {
            "id": "li_test",
            "media": {
                "metadata": {"title": "Book: One/Two", "authorName": "A. Author"},
                "audioFiles": [
                    {"index": 1, "ino": "a", "duration": 20.0,
                     "metadata": {"filename": "a.m4b", "ext": ".m4b", "size": 1}},
                    {"index": 2, "ino": "b", "duration": 20.0,
                     "metadata": {"filename": "b.m4b", "ext": ".m4b", "size": 1}},
                ],
                # "Cross" spans the boundary at t=20 s.
                "chapters": [
                    {"start": 0, "end": 10, "title": "One"},
                    {"start": 10, "end": 30, "title": "Cross"},
                    {"start": 30, "end": 40, "title": "Three"},
                ],
            },
        }

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _encode_cross(self, out_dir: Path) -> Path:
        plan = build_plan(self.item, {"currentTime": 12.0}, target_seconds=15)
        plan_chapter = plan.chapters[0]
        self.assertEqual(plan_chapter.chapter.title, "Cross")
        self.assertEqual(len(plan_chapter.segments), 2)
        dest = out_dir / plan_chapter.filename
        encode_chapter(
            FFMPEG,
            plan_chapter.segments,
            self.sources,
            dest,
            tags={"title": plan_chapter.chapter.title, "album": plan.title,
                  "artist": plan.author, "track": str(plan_chapter.number)},
            bitrate=64,
            mono=True,
        )
        return dest

    def test_cross_file_chapter_has_full_length_and_right_content(self):
        dest = self._encode_cross(self.dir)
        duration, _ = measure(FFMPEG, dest)
        self.assertIsNotNone(duration)
        self.assertAlmostEqual(duration, 20.0, delta=0.3)

        _, loud = measure(FFMPEG, dest, start=1, length=5)     # from file a
        _, quiet = measure(FFMPEG, dest, start=13, length=5)   # from file b
        self.assertIsNotNone(loud)
        self.assertIsNotNone(quiet)
        # File b was encoded 20 dB below file a - the halves must reflect that.
        self.assertAlmostEqual(loud - quiet, 20.0, delta=2.0)

    def test_works_when_output_path_is_relative(self):
        """Regression: the ffmpeg concat list needs absolute part paths."""
        cwd = os.getcwd()
        os.chdir(self.dir)
        try:
            dest = self._encode_cross(Path("relative-out"))
            self.assertTrue(dest.is_file())
            self.assertGreater(dest.stat().st_size, 1000)
        finally:
            os.chdir(cwd)

    def test_no_temporary_files_are_left_behind(self):
        out_dir = self.dir / "clean"
        self._encode_cross(out_dir)
        leftovers = [p.name for p in out_dir.iterdir() if not p.name.endswith(".mp3")]
        self.assertEqual(leftovers, [])
        self.assertEqual(len([p for p in out_dir.iterdir() if p.suffix == ".mp3"]), 1)

    def test_single_file_chapter(self):
        plan = build_plan(self.item, {"currentTime": 0.0}, target_seconds=5)
        plan_chapter = plan.chapters[0]
        self.assertEqual(len(plan_chapter.segments), 1)
        dest = self.dir / "single" / plan_chapter.filename
        encode_chapter(FFMPEG, plan_chapter.segments, self.sources, dest,
                       tags={"title": "One"}, bitrate=64, mono=True)
        duration, _ = measure(FFMPEG, dest)
        self.assertAlmostEqual(duration, 10.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()
