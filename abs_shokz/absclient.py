"""Minimal Audiobookshelf API client (only what this app needs)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Iterable, Optional

import requests


class AbsError(Exception):
    """Any error while talking to the Audiobookshelf server."""


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        raise AbsError("Please enter the Audiobookshelf server address.")
    if "://" not in url:
        url = "http://" + url
    return url


class AbsClient:
    def __init__(self, base_url: str, token: str = "", timeout: int = 30):
        self.base_url = normalize_url(base_url)
        self.token = token or ""
        self.timeout = timeout
        self.session = requests.Session()

    # ------------------------------------------------------------------ http

    def _headers(self) -> dict:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request(self, method: str, path: str, **kwargs):
        url = self.base_url + path
        try:
            resp = self.session.request(
                method,
                url,
                headers=self._headers(),
                timeout=self.timeout,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise AbsError(f"Cannot reach {self.base_url}: {exc}") from exc
        if resp.status_code in (401, 403):
            raise AbsError(
                "Server rejected the credentials (HTTP %d). "
                "Log in again to refresh the token." % resp.status_code
            )
        if resp.status_code == 404:
            raise AbsError(f"Not found: {path}")
        if resp.status_code >= 400:
            raise AbsError(f"HTTP {resp.status_code} for {path}: {resp.text[:200]}")
        return resp

    def _get_json(self, path: str, params: Optional[dict] = None) -> dict:
        resp = self._request("GET", path, params=params)
        try:
            return resp.json()
        except ValueError as exc:
            raise AbsError(f"Unexpected (non-JSON) answer from {path}") from exc

    # ------------------------------------------------------------------ auth

    def login(self, username: str, password: str) -> str:
        """Log in with username/password and store the returned access token."""
        url = self.base_url + "/login"
        try:
            resp = self.session.post(
                url,
                json={"username": username, "password": password},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AbsError(f"Cannot reach {self.base_url}: {exc}") from exc
        if resp.status_code == 401:
            raise AbsError("Wrong username or password.")
        if resp.status_code >= 400:
            raise AbsError(f"Login failed (HTTP {resp.status_code}): {resp.text[:200]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise AbsError(
                "Login did not return JSON - is this really an Audiobookshelf server?"
            ) from exc
        user = data.get("user") or {}
        # Newer servers return `accessToken`, older ones `token`.
        token = user.get("accessToken") or user.get("token") or data.get("accessToken")
        if not token:
            raise AbsError("Login succeeded but the server returned no API token.")
        self.token = token
        return token

    def me(self) -> dict:
        return self._get_json("/api/me")

    # ----------------------------------------------------------------- books

    def items_in_progress(self) -> list:
        data = self._get_json("/api/me/items-in-progress")
        return data.get("libraryItems") or []

    def libraries(self) -> list:
        data = self._get_json("/api/libraries")
        return data.get("libraries") or []

    def search_books(self, query: str, limit: int = 25) -> list:
        """Search every book library and return matching library items."""
        results: list = []
        seen: set = set()
        for library in self.libraries():
            if library.get("mediaType") not in (None, "book"):
                continue
            data = self._get_json(
                f"/api/libraries/{library['id']}/search",
                params={"q": query, "limit": limit},
            )
            for entry in data.get("book") or []:
                item = entry.get("libraryItem") or entry
                item_id = item.get("id")
                if item_id and item_id not in seen:
                    seen.add(item_id)
                    results.append(item)
        return results

    def item(self, item_id: str) -> dict:
        return self._get_json(
            f"/api/items/{item_id}", params={"expanded": 1, "include": "progress"}
        )

    def progress(self, item_id: str) -> dict:
        try:
            return self._get_json(f"/api/me/progress/{item_id}")
        except AbsError:
            return {}

    # -------------------------------------------------------------- download

    def download_file(
        self,
        item_id: str,
        ino: str,
        dest: Path,
        on_bytes: Optional[Callable[[int], None]] = None,
        cancel: Optional[threading.Event] = None,
    ) -> Path:
        """Download one audio file of a library item to `dest`."""
        candidates: Iterable[str] = (
            f"/api/items/{item_id}/file/{ino}/download",
            f"/api/items/{item_id}/file/{ino}",
        )
        last_error: Optional[Exception] = None
        for path in candidates:
            try:
                return self._stream_to_file(path, dest, on_bytes, cancel)
            except AbsError as exc:
                last_error = exc
        raise AbsError(f"Could not download file {ino}: {last_error}")

    def _stream_to_file(
        self,
        path: str,
        dest: Path,
        on_bytes: Optional[Callable[[int], None]],
        cancel: Optional[threading.Event],
    ) -> Path:
        url = self.base_url + path
        tmp = dest.with_suffix(dest.suffix + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.session.get(
                url, headers=self._headers(), stream=True, timeout=self.timeout
            ) as resp:
                if resp.status_code >= 400:
                    raise AbsError(f"HTTP {resp.status_code} for {path}")
                with open(tmp, "wb") as handle:
                    for chunk in resp.iter_content(chunk_size=1024 * 256):
                        if cancel is not None and cancel.is_set():
                            raise AbsError("Cancelled.")
                        if not chunk:
                            continue
                        handle.write(chunk)
                        if on_bytes:
                            on_bytes(len(chunk))
        except requests.RequestException as exc:
            tmp.unlink(missing_ok=True)
            raise AbsError(f"Download failed: {exc}") from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(dest)
        return dest
