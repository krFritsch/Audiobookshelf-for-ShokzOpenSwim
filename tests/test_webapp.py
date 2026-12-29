"""The web API, driven end to end against a stand-in Audiobookshelf."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from abs_shokz.ffmpeg_tools import find_ffmpeg  # noqa: E402

try:  # the web extras are not installed for a desktop-only build
    from fastapi.testclient import TestClient
    WEB_DEPS = True
except Exception:  # noqa: BLE001
    WEB_DEPS = False

_found = find_ffmpeg()
FFMPEG = _found[0] if _found else None
API_KEY = "test-api-key"
CHAPTERS = [{"start": i * 60, "end": (i + 1) * 60, "title": f"Chapter {i + 1}"} for i in range(10)]


class FakeAbs(BaseHTTPRequestHandler):
    book = b""

    def log_message(self, *a):
        pass

    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {API_KEY}":
            self.send_response(401); self.end_headers(); self.wfile.write(b"{}"); return
        if self.path.startswith("/api/me/items-in-progress"):
            return self._json({"libraryItems": [{
                "id": "li_1",
                "media": {"metadata": {"title": "Test Book", "authorName": "A. Author"}},
                "userMediaProgress": {"progress": 0.4},
            }]})
        if self.path.startswith("/api/me/progress/"):
            return self._json({"currentTime": 300.0})
        if self.path.startswith("/api/me"):
            return self._json({"id": "u1", "username": "swimmer"})
        if self.path.startswith("/api/items/li_1/file/"):
            self.send_response(200)
            self.send_header("Content-Type", "audio/mp4")
            self.send_header("Content-Length", str(len(self.book)))
            self.end_headers()
            self.wfile.write(self.book)
            return
        if self.path.startswith("/api/items/li_1"):
            return self._json({"id": "li_1", "media": {
                "metadata": {"title": "Test Book", "authorName": "A. Author"},
                "audioFiles": [{"index": 1, "ino": "77", "duration": 600.0,
                                "metadata": {"filename": "book.m4b", "ext": ".m4b",
                                             "size": len(self.book)}}],
                "chapters": CHAPTERS}})
        self.send_response(404); self.end_headers(); self.wfile.write(b"{}")


@unittest.skipIf(FFMPEG is None, "ffmpeg not installed")
@unittest.skipIf(not WEB_DEPS, "web extras (fastapi, httpx) not installed")
class TestWebApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        book = Path(cls.tmp.name) / "book.m4b"
        subprocess.run(
            [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", "anoisesrc=color=pink:duration=600:sample_rate=44100:amplitude=0.4",
             "-c:a", "aac", "-b:a", "48k", str(book)], check=True)
        FakeAbs.book = book.read_bytes()
        cls.httpd = HTTPServer(("127.0.0.1", 0), FakeAbs)
        cls.url = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        os.environ["ABS_SHOKZ_DATA"] = cls.tmp.name
        os.environ["ABS_URL"] = cls.url
        os.environ["ABS_API_KEY"] = API_KEY
        from webapp import server
        cls.server = server
        cls.client = TestClient(server.app)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close(); cls.tmp.cleanup()

    # -- plumbing ------------------------------------------------------
    def test_status_reports_a_configured_server(self):
        body = self.client.get("/api/status").json()
        self.assertTrue(body["configured"])
        self.assertTrue(body["env_configured"])
        self.assertTrue(body["ffmpeg"])

    def test_the_page_is_served(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Shokz Sync", page.text)

    def test_credentials_are_never_sent_to_the_page(self):
        text = self.client.get("/api/status").text
        self.assertNotIn(API_KEY, text)

    def test_books_in_progress_are_listed(self):
        books = self.client.get("/api/books").json()["books"]
        self.assertEqual(books[0]["title"], "Test Book")
        self.assertEqual(books[0]["percent"], 40)

    # -- the start point ----------------------------------------------
    def test_start_defaults_to_the_server_progress(self):
        plan = self.client.get("/api/books/li_1/plan?hours=0.05").json()
        self.assertEqual(plan["start_chapter_index"], 5)      # 300 s in
        self.assertFalse(plan["start_is_manual"])
        self.assertEqual(len(plan["all_chapters"]), 10)

    def test_a_chosen_start_overrides_the_server_progress(self):
        plan = self.client.get("/api/books/li_1/plan?hours=0.05&start_chapter=1").json()
        self.assertEqual(plan["start_chapter_index"], 1)
        self.assertTrue(plan["start_is_manual"])
        self.assertEqual(plan["chapters"][0]["title"], "Chapter 2")

    def test_an_out_of_range_start_is_clamped_not_rejected(self):
        plan = self.client.get("/api/books/li_1/plan?hours=0.05&start_chapter=999").json()
        self.assertEqual(plan["start_chapter_index"], 9)

    # -- a whole job ---------------------------------------------------
    def _run_job(self, **payload):
        body = {"item_id": "li_1", "hours": 0.05, "normalize_loudness": False}
        body.update(payload)
        job = self.client.post("/api/jobs", json=body).json()
        for _ in range(240):
            job = self.client.get(f"/api/jobs/{job['id']}").json()
            if job["state"] != "running":
                break
            time.sleep(0.25)
        return job

    def test_a_job_produces_numbered_chapters_in_order(self):
        job = self._run_job(start_chapter=2)
        self.assertEqual(job["state"], "done", job.get("error"))
        names = [f["name"] for f in job["files"]]
        self.assertEqual(names, sorted(names))               # the playing order
        self.assertTrue(names[0].startswith("001 "))
        self.assertIn("Chapter 3", names[0])                 # the chapter we chose
        for entry in job["files"]:
            got = self.client.get(f"/api/jobs/{job['id']}/files/{entry['name']}")
            self.assertEqual(got.status_code, 200)
            self.assertEqual(got.headers["content-type"], "audio/mpeg")
            self.assertGreater(len(got.content), 1000)

    def test_the_zip_holds_the_same_chapters(self):
        job = self._run_job()
        archive = self.client.get(f"/api/jobs/{job['id']}/zip")
        self.assertEqual(archive.status_code, 200)
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as handle:
            handle.write(archive.content)
        with zipfile.ZipFile(handle.name) as zf:
            self.assertEqual(sorted(zf.namelist()), [f["name"] for f in job["files"]])

    def test_a_file_name_cannot_escape_the_job_folder(self):
        job = self._run_job()
        for attack in ("../../settings.json", "..%2f..%2fsettings.json", "%2e%2e%2fsettings.json"):
            got = self.client.get(f"/api/jobs/{job['id']}/files/{attack}")
            self.assertIn(got.status_code, (404, 400), attack)

    def test_an_unknown_job_is_not_found(self):
        self.assertEqual(self.client.get("/api/jobs/nope").status_code, 404)

    # -- the password gate ---------------------------------------------
    def test_a_password_gates_the_api(self):
        self.server.APP_PASSWORD = "swordfish"
        try:
            fresh = self.client.__class__(self.server.app)
            self.assertEqual(fresh.get("/api/status").status_code, 401)
            self.assertEqual(fresh.post("/api/login", json={"password": "wrong"}).status_code, 401)
            self.assertEqual(fresh.post("/api/login", json={"password": "swordfish"}).status_code, 200)
            self.assertEqual(fresh.get("/api/status").status_code, 200)
        finally:
            self.server.APP_PASSWORD = ""

    def test_without_a_password_the_api_is_open(self):
        self.assertEqual(self.client.get("/api/status").status_code, 200)


class TestDataDir(unittest.TestCase):
    """The data volume is the first thing a container gets wrong."""

    def test_an_unwritable_mount_says_what_to_do(self):
        if os.getuid() == 0:
            self.skipTest("root can write anywhere, so the probe cannot fail")
        from webapp import settings as web_settings
        with tempfile.TemporaryDirectory() as tmp:
            locked = Path(tmp) / "data"
            locked.mkdir()
            os.chmod(locked, 0o500)
            old = os.environ.get("ABS_SHOKZ_DATA")
            os.environ["ABS_SHOKZ_DATA"] = str(locked)
            try:
                with self.assertRaises(RuntimeError) as caught:
                    web_settings.data_dir()
                self.assertIn("chown", str(caught.exception))
            finally:
                os.chmod(locked, 0o700)
                if old is None:
                    os.environ.pop("ABS_SHOKZ_DATA", None)
                else:
                    os.environ["ABS_SHOKZ_DATA"] = old

    def test_a_writable_mount_is_used(self):
        from webapp import settings as web_settings
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("ABS_SHOKZ_DATA")
            os.environ["ABS_SHOKZ_DATA"] = tmp
            try:
                self.assertEqual(web_settings.data_dir(), Path(tmp))
            finally:
                if old is None:
                    os.environ.pop("ABS_SHOKZ_DATA", None)
                else:
                    os.environ["ABS_SHOKZ_DATA"] = old
