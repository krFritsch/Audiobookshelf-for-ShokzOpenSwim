"""End-to-end test of the download + convert job against a fake server."""

import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import abs_shokz.pipeline as pipeline  # noqa: E402
from abs_shokz.ffmpeg_tools import find_ffmpeg  # noqa: E402
from abs_shokz.planning import build_plan  # noqa: E402

_found = find_ffmpeg()
FFMPEG = _found[0] if _found else None


class FakeClient:
    """Stands in for AbsClient: 'downloads' by copying a local file."""

    def __init__(self, files: dict):
        self.files = files
        self.downloads = []

    def download_file(self, item_id, ino, dest, on_bytes=None, cancel=None):
        self.downloads.append(ino)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.files[ino], dest)
        if on_bytes:
            on_bytes(dest.stat().st_size)
        return dest


@unittest.skipIf(FFMPEG is None, "ffmpeg not installed")
class TestRunJob(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.source = cls.dir / "book.m4b"
        subprocess.run(
            [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=30:sample_rate=44100",
             "-c:a", "aac", "-b:a", "64k", str(cls.source)],
            check=True,
        )
        cls.size = cls.source.stat().st_size

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        # Redirect the download cache into the temp folder.
        self.cache = self.dir / f"cache-{self.id().rsplit('.', 1)[-1]}"
        self.cache.mkdir(parents=True, exist_ok=True)
        self._orig_cache_dir = pipeline.cache_dir
        pipeline.cache_dir = lambda: self.cache
        self.addCleanup(setattr, pipeline, "cache_dir", self._orig_cache_dir)

        self.item = {
            "id": "li_job",
            "media": {
                "metadata": {"title": "Job: Test", "authorName": "A. Author"},
                "audioFiles": [{
                    "index": 1, "ino": "77", "duration": 30.0,
                    "metadata": {"filename": "book.m4b", "ext": ".m4b", "size": self.size},
                }],
                "chapters": [
                    {"start": 0, "end": 10, "title": "One"},
                    {"start": 10, "end": 20, "title": "Two"},
                    {"start": 20, "end": 30, "title": "Three"},
                ],
            },
        }
        self.client = FakeClient({"77": self.source})
        self.logs = []
        self.reporter = pipeline.Reporter(
            log=self.logs.append,
            progress=lambda v: None,
            status=lambda s: None,
            cancel=threading.Event(),
        )

    def _plan(self, current_time=10.0, target=15):
        return build_plan(self.item, {"currentTime": current_time}, target_seconds=target)

    def test_writes_one_mp3_per_chapter_into_a_book_subfolder(self):
        out = self.dir / "out1"
        folder = pipeline.run_job(
            self.client, self._plan(), out, FFMPEG, self.reporter, book_subfolder=True
        )
        self.assertEqual(folder, out / "Job Test")  # ':' stripped for FAT
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(names, ["001 - Two.mp3", "002 - Three.mp3"])
        for path in folder.iterdir():
            self.assertGreater(path.stat().st_size, 1000)

    def test_writes_flat_when_subfolder_disabled(self):
        out = self.dir / "out2"
        folder = pipeline.run_job(
            self.client, self._plan(), out, FFMPEG, self.reporter, book_subfolder=False
        )
        self.assertEqual(folder, out)
        self.assertTrue((out / "001 - Two.mp3").is_file())

    def test_source_is_downloaded_once_and_then_cached(self):
        out = self.dir / "out3"
        pipeline.run_job(self.client, self._plan(), out, FFMPEG, self.reporter)
        self.assertEqual(self.client.downloads, ["77"])
        pipeline.run_job(self.client, self._plan(), out, FFMPEG, self.reporter)
        self.assertEqual(self.client.downloads, ["77"])  # no second download
        self.assertTrue(any("Cached" in line for line in self.logs))

    def test_truncated_cache_entry_is_re_downloaded(self):
        out = self.dir / "out4"
        pipeline.run_job(self.client, self._plan(), out, FFMPEG, self.reporter)
        cached = pipeline.cached_path("li_job", "77", "m4b")
        with open(cached, "r+b") as handle:  # simulate an interrupted download
            handle.truncate(500)
        pipeline.run_job(self.client, self._plan(), out, FFMPEG, self.reporter)
        self.assertEqual(self.client.downloads, ["77", "77"])

    def test_clear_output_only_removes_mp3s(self):
        out = self.dir / "out5"
        folder = out / "Job Test"
        folder.mkdir(parents=True)
        (folder / "999 - stale.mp3").write_bytes(b"old")
        (folder / "keep.txt").write_bytes(b"keep")
        pipeline.run_job(
            self.client, self._plan(), out, FFMPEG, self.reporter, clear_output=True
        )
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(names, ["001 - Two.mp3", "002 - Three.mp3", "keep.txt"])

    def test_cancel_stops_the_job(self):
        out = self.dir / "out6"
        self.reporter.cancel.set()
        with self.assertRaises(pipeline.Cancelled):
            pipeline.run_job(self.client, self._plan(), out, FFMPEG, self.reporter)

    def test_empty_plan_is_rejected(self):
        empty = build_plan({"id": "x", "media": {}}, None, target_seconds=60)
        with self.assertRaises(ValueError):
            pipeline.run_job(self.client, empty, self.dir / "out7", FFMPEG, self.reporter)


if __name__ == "__main__":
    unittest.main()
