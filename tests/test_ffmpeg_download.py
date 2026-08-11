"""Integrity checks on the optional ffmpeg downloader.

A local HTTP server stands in for the publisher so the whole download ->
verify -> extract path runs for real, including the rejection cases.
"""

import hashlib
import io
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from abs_shokz.ffmpeg_tools import (  # noqa: E402
    ChecksumError,
    FfmpegError,
    download_verified,
    extract_tools,
    fetch_sha256,
    parse_sha256,
)


def build_zip(members: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, payload in members.items():
            zf.writestr(name, payload)
    return buffer.getvalue()


REAL_ZIP = build_zip({
    "ffmpeg-7.0-essentials_build/bin/ffmpeg.exe": b"MZ-pretend-ffmpeg" * 100,
    "ffmpeg-7.0-essentials_build/bin/ffprobe.exe": b"MZ-pretend-ffprobe" * 100,
    "ffmpeg-7.0-essentials_build/README.txt": b"readme",
})


class FakePublisher(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        body, status = None, 200
        if self.path == "/ffmpeg.zip":
            body = self.state["zip"]
        elif self.path == "/ffmpeg.zip.sha256":
            if self.state.get("sha_missing"):
                status, body = 404, b"not found"
            else:
                body = self.state["sha"]
        else:
            status, body = 404, b"no route"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Publisher:
    def __init__(self, zip_bytes=REAL_ZIP, sha=None, sha_missing=False):
        digest = hashlib.sha256(zip_bytes).hexdigest()
        FakePublisher.state = {
            "zip": zip_bytes,
            "sha": (sha if sha is not None else digest).encode(),
            "sha_missing": sha_missing,
        }
        self.httpd = HTTPServer(("127.0.0.1", 0), FakePublisher)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.digest = digest
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestParseSha256(unittest.TestCase):
    def test_bare_digest(self):
        digest = "a" * 64
        self.assertEqual(parse_sha256(digest), digest)

    def test_digest_with_filename(self):
        digest = "b" * 64
        self.assertEqual(parse_sha256(f"{digest}  ffmpeg.zip\n"), digest)

    def test_uppercase_is_normalised(self):
        self.assertEqual(parse_sha256("F" * 64), "f" * 64)

    def test_rejects_a_file_without_a_digest(self):
        for text in ("", "not a checksum", "abc123", "z" * 64, "a" * 63):
            with self.assertRaises(ChecksumError):
                parse_sha256(text)


class TestDownloadVerified(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.dest = self.dir / "download.zip"

    def test_matching_digest_keeps_the_file(self):
        pub = Publisher()
        self.addCleanup(pub.stop)
        actual = download_verified(
            pub.url + "/ffmpeg.zip", self.dest, pub.digest, timeout=10
        )
        self.assertEqual(actual, pub.digest)
        self.assertEqual(self.dest.read_bytes(), REAL_ZIP)

    def test_tampered_download_is_rejected_and_deleted(self):
        # Server hands out a different archive than the digest promises.
        pub = Publisher(zip_bytes=build_zip({"bin/ffmpeg.exe": b"malicious payload"}))
        self.addCleanup(pub.stop)
        honest_digest = hashlib.sha256(REAL_ZIP).hexdigest()
        with self.assertRaises(ChecksumError) as caught:
            download_verified(pub.url + "/ffmpeg.zip", self.dest, honest_digest, timeout=10)
        self.assertIn("discarded", str(caught.exception))
        self.assertFalse(self.dest.exists(), "the rejected file must not be left on disk")

    def test_truncated_download_is_rejected(self):
        pub = Publisher(zip_bytes=REAL_ZIP[: len(REAL_ZIP) // 2])
        self.addCleanup(pub.stop)
        with self.assertRaises(ChecksumError):
            download_verified(
                pub.url + "/ffmpeg.zip",
                self.dest,
                hashlib.sha256(REAL_ZIP).hexdigest(),
                timeout=10,
            )
        self.assertFalse(self.dest.exists())

    def test_plain_http_to_a_remote_host_is_refused(self):
        for url in ("http://example.com/x.zip", "ftp://example.com/x.zip", "http://evil/x"):
            with self.assertRaises(FfmpegError) as caught:
                download_verified(url, self.dest, "a" * 64)
            self.assertIn("unencrypted", str(caught.exception))
            self.assertFalse(self.dest.exists())

    def test_nonsense_expected_digest_is_refused(self):
        for bogus in ("", "not-a-hash", "a" * 63):
            with self.assertRaises(ChecksumError):
                download_verified("https://example.com/x.zip", self.dest, bogus)

    def test_cancel_removes_the_partial_file(self):
        pub = Publisher()
        self.addCleanup(pub.stop)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(FfmpegError):
            download_verified(
                pub.url + "/ffmpeg.zip", self.dest, pub.digest, cancel=cancel, timeout=10
            )
        self.assertFalse(self.dest.exists())


class TestFetchSha256(unittest.TestCase):
    def test_reads_the_published_digest(self):
        pub = Publisher()
        self.addCleanup(pub.stop)
        self.assertEqual(fetch_sha256(pub.url + "/ffmpeg.zip.sha256", timeout=10), pub.digest)

    def test_missing_checksum_file_aborts_the_install(self):
        pub = Publisher(sha_missing=True)
        self.addCleanup(pub.stop)
        with self.assertRaises(ChecksumError) as caught:
            fetch_sha256(pub.url + "/ffmpeg.zip.sha256", timeout=10)
        self.assertIn("not installed", str(caught.exception))

    def test_unreachable_host_aborts_the_install(self):
        with self.assertRaises(ChecksumError):
            fetch_sha256("https://127.0.0.1:1/nope.sha256", timeout=2)


class TestExtractTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.target = self.dir / "tools"
        self.target.mkdir()

    def _archive(self, data: bytes) -> Path:
        path = self.dir / "a.zip"
        path.write_bytes(data)
        return path

    def test_takes_only_the_two_executables(self):
        written = extract_tools(self._archive(REAL_ZIP), self.target)
        self.assertEqual(
            sorted(p.name for p in written), ["ffmpeg.exe", "ffprobe.exe"]
        )
        self.assertEqual(
            sorted(p.name for p in self.target.iterdir()), ["ffmpeg.exe", "ffprobe.exe"]
        )

    def test_path_traversal_members_cannot_escape_the_target(self):
        # Both members carry a wanted base name, so only the path could escape.
        hostile = build_zip({
            "../../../../tmp/ffmpeg.exe": b"escaped",
            "..\\..\\windows\\ffprobe.exe": b"escaped too",
        })
        extract_tools(self._archive(hostile), self.target)
        self.assertEqual(
            sorted(p.name for p in self.target.iterdir()), ["ffmpeg.exe", "ffprobe.exe"]
        )
        self.assertEqual((self.target / "ffmpeg.exe").read_bytes(), b"escaped")
        # Nothing was written outside the target directory.
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()), ["a.zip", "tools"]
        )
        self.assertFalse(Path("/tmp/ffmpeg.exe").exists())

    def test_other_members_are_never_written(self):
        archive = build_zip({
            "bin/ffmpeg.exe": b"good",
            "bin/setup.exe": b"unwanted",
            "bin/evil.dll": b"unwanted",
            "doc/readme.txt": b"unwanted",
        })
        extract_tools(self._archive(archive), self.target)
        self.assertEqual([p.name for p in self.target.iterdir()], ["ffmpeg.exe"])

    def test_a_corrupt_archive_is_reported_clearly(self):
        with self.assertRaises(FfmpegError) as caught:
            extract_tools(self._archive(b"this is not a zip"), self.target)
        self.assertIn("not a valid zip", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
