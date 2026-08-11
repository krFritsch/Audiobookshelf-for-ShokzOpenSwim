"""Tests for the chapter selection / segment mapping logic (no network, no ffmpeg)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from abs_shokz.planning import (  # noqa: E402
    build_plan,
    chapter_index_at,
    chapters_from_item,
    audio_files_from_item,
    format_duration,
    sanitize,
)


def make_item(audio_files, chapters, current_time=None, title="Test Book"):
    item = {
        "id": "li_test",
        "media": {
            "metadata": {"title": title, "authorName": "Some Author"},
            "audioFiles": audio_files,
            "chapters": chapters,
        },
    }
    if current_time is not None:
        item["userMediaProgress"] = {"currentTime": current_time}
    return item


def audio_file(index, ino, duration, size=1000, ext="m4b"):
    return {
        "index": index,
        "ino": ino,
        "duration": duration,
        "metadata": {"filename": f"file{index}.{ext}", "ext": f".{ext}", "size": size},
    }


def chapter(start, end, title):
    return {"start": start, "end": end, "title": title}


SINGLE_M4B = [audio_file(1, "100", 3600.0, size=50_000_000)]
CHAPTERS_10MIN = [chapter(i * 600, (i + 1) * 600, f"Chapter {i + 1}") for i in range(6)]


class TestChapterSelection(unittest.TestCase):
    def test_current_chapter_from_progress(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN, current_time=1500)  # 25 min -> ch 3
        chapters = chapters_from_item(item, audio_files_from_item(item))
        self.assertEqual(chapter_index_at(chapters, 1500), 2)

    def test_plan_collects_enough_playback_time(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN, current_time=1500)
        plan = build_plan(item, None, target_seconds=1800)  # 30 min
        self.assertEqual([c.number for c in plan.chapters], [1, 2, 3])
        self.assertEqual(plan.chapters[0].chapter.title, "Chapter 3")
        self.assertAlmostEqual(plan.duration, 1800.0)
        self.assertEqual(plan.start_chapter_index, 2)

    def test_plan_stops_at_end_of_book(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN, current_time=3000)  # last chapter
        plan = build_plan(item, None, target_seconds=7200)
        self.assertEqual(len(plan.chapters), 1)
        self.assertEqual(plan.chapters[0].chapter.title, "Chapter 6")

    def test_finished_book_restarts_at_beginning(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN)
        item["userMediaProgress"] = {"currentTime": 3600, "isFinished": True}
        plan = build_plan(item, None, target_seconds=1200)
        self.assertEqual(plan.chapters[0].chapter.title, "Chapter 1")

    def test_no_progress_starts_at_first_chapter(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN)
        plan = build_plan(item, None, target_seconds=1200)
        self.assertEqual(plan.start_chapter_index, 0)
        self.assertEqual(len(plan.chapters), 2)

    def test_trim_current_chapter_starts_at_progress(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN, current_time=1500)
        plan = build_plan(item, None, target_seconds=600, trim_current_chapter=True)
        first = plan.chapters[0]
        self.assertAlmostEqual(first.segments[0].offset, 1500.0)
        self.assertAlmostEqual(first.duration, 300.0)  # 1500 -> 1800


class TestSegmentMapping(unittest.TestCase):
    def test_single_file_offsets(self):
        item = make_item(SINGLE_M4B, CHAPTERS_10MIN, current_time=0)
        plan = build_plan(item, None, target_seconds=1200)
        second = plan.chapters[1]
        self.assertEqual(len(second.segments), 1)
        self.assertAlmostEqual(second.segments[0].offset, 600.0)
        self.assertAlmostEqual(second.segments[0].duration, 600.0)

    def test_chapter_spanning_two_files(self):
        files = [audio_file(1, "a", 900.0), audio_file(2, "b", 900.0)]
        # One chapter crosses the file boundary at t=900.
        chapters = [chapter(0, 600, "One"), chapter(600, 1200, "Two"), chapter(1200, 1800, "Three")]
        item = make_item(files, chapters, current_time=700)
        plan = build_plan(item, None, target_seconds=600)
        crossing = plan.chapters[0]
        self.assertEqual(crossing.chapter.title, "Two")
        self.assertEqual(len(crossing.segments), 2)
        self.assertEqual(crossing.segments[0].file.ino, "a")
        self.assertAlmostEqual(crossing.segments[0].offset, 600.0)
        self.assertAlmostEqual(crossing.segments[0].duration, 300.0)
        self.assertEqual(crossing.segments[1].file.ino, "b")
        self.assertAlmostEqual(crossing.segments[1].offset, 0.0)
        self.assertAlmostEqual(crossing.segments[1].duration, 300.0)

    def test_only_needed_files_are_downloaded(self):
        files = [audio_file(1, "a", 900.0), audio_file(2, "b", 900.0), audio_file(3, "c", 900.0)]
        chapters = [chapter(i * 900, (i + 1) * 900, f"Part {i + 1}") for i in range(3)]
        item = make_item(files, chapters, current_time=0)
        plan = build_plan(item, None, target_seconds=900)
        self.assertEqual([f.ino for f in plan.files], ["a"])

    def test_server_track_offsets_are_used(self):
        files = [audio_file(1, "a", 900.0), audio_file(2, "b", 900.0)]
        item = make_item(files, CHAPTERS_10MIN, current_time=0)
        item["media"]["tracks"] = [
            {"ino": "a", "startOffset": 0},
            {"ino": "b", "startOffset": 900},
        ]
        parsed = audio_files_from_item(item)
        self.assertAlmostEqual(parsed[1].start, 900.0)


class TestFallbacks(unittest.TestCase):
    def test_one_chapter_per_file_when_no_chapter_marks(self):
        files = [audio_file(1, "a", 300.0, ext="mp3"), audio_file(2, "b", 300.0, ext="mp3")]
        item = make_item(files, [])
        chapters = chapters_from_item(item, audio_files_from_item(item))
        self.assertEqual([c.title for c in chapters], ["file1", "file2"])

    def test_single_unchaptered_file_is_chunked(self):
        item = make_item(SINGLE_M4B, [])
        chapters = chapters_from_item(item, audio_files_from_item(item))
        self.assertEqual(len(chapters), 4)  # 60 min / 15 min
        self.assertEqual(chapters[0].title, "Part 1")

    def test_zero_length_chapters_are_dropped(self):
        item = make_item(SINGLE_M4B, [chapter(0, 0, "Empty"), chapter(0, 600, "Real")])
        chapters = chapters_from_item(item, audio_files_from_item(item))
        self.assertEqual([c.title for c in chapters], ["Real"])


class TestNaming(unittest.TestCase):
    def test_filenames_are_ordered_and_fat_safe(self):
        chapters = [chapter(0, 600, 'Ch 1: A/B\\C*?"<>|'), chapter(600, 1200, "Ch 2")]
        item = make_item(SINGLE_M4B, chapters)
        plan = build_plan(item, None, target_seconds=1200)
        self.assertEqual(plan.chapters[0].filename, "001 - Ch 1 ABC.mp3")
        self.assertEqual(plan.chapters[1].filename, "002 - Ch 2.mp3")

    def test_sanitize_trims_and_never_returns_empty(self):
        self.assertEqual(sanitize("  ...  "), "Chapter")
        self.assertEqual(len(sanitize("x" * 200)), 60)

    def test_format_duration(self):
        self.assertEqual(format_duration(7200), "2:00:00")
        self.assertEqual(format_duration(95), "1:35")


if __name__ == "__main__":
    unittest.main()
