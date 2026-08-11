"""Minimal Audiobookshelf API client (only what this app needs).

Authentication notes
--------------------
* Credentials are only ever sent in the ``Authorization`` header, never as a
  URL query parameter, so they cannot end up in server or proxy access logs.
* An address without a scheme becomes ``https://``. Plain HTTP is only used
  when the user types it explicitly - there is deliberately no automatic
  downgrade, because that is exactly how a password gets sent in the clear.
* Two ways to authenticate: a long-lived **API key** created in Audiobookshelf
  (preferred - revocable, and no password is ever stored), or a username and
  password login. Since Audiobookshelf 2.26 a login returns a short-lived
  access token plus a refresh token, so expired access tokens are renewed
  automatically via ``POST /auth/refresh``.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Callable, Iterable, Optional, Tuple
from urllib.parse import urlsplit

import requests

DEFAULT_SCHEME = "https"


class AbsError(Exception):
    """Any error while talking to the Audiobookshelf server."""


class AuthError(AbsError):
    """The server rejected our credentials and they could not be renewed."""


def normalize_url(url: str) -> str:
    """Clean up a server address. Without a scheme, HTTPS is assumed."""
    url = (url or "").strip().rstrip("/")
    if not url:
        raise AbsError("Please enter the Audiobookshelf server address.")
    if "://" not in url:
        url = f"{DEFAULT_SCHEME}://{url}"
    return url


def is_plaintext(url: str) -> bool:
    """True if credentials sent to this address would travel unencrypted."""
    try:
        return urlsplit(url).scheme.lower() == "http"
    except ValueError:
        return False


def _short(text: str, limit: int = 120) -> str:
    """Condense a server error body for display - never dump raw response text."""
    return re.sub(r"\s+", " ", (text or "")).strip()[:limit]


def _extract_tokens(data: dict) -> Tuple[str, str]:
    """Pull (access token, refresh token) out of a login/refresh response."""
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    access = (
        user.get("accessToken")
        or data.get("accessToken")
        # Pre-2.26 servers returned a single long-lived token.
        or user.get("token")
        or data.get("token")
        or ""
    )
    refresh = user.get("refreshToken") or data.get("refreshToken") or ""
    return access, refresh


class AbsClient:
    def __init__(
        self,
        base_url: str,
        token: str = "",
        refresh_token: str = "",
        api_key: str = "",
        ca_bundle: str = "",
        timeout: int = 30,
        on_tokens: Optional[Callable[[str, str], None]] = None,
    ):
        self.base_url = normalize_url(base_url)
        self.token = token or ""
        self.refresh_token = refresh_token or ""
        self.api_key = api_key or ""
        # requests verifies certificates by default; a CA bundle path lets
        # people use a private CA without turning verification off.
        self.verify = ca_bundle or True
        self.timeout = timeout
        self.on_tokens = on_tokens
        self.session = requests.Session()

    @property
    def uses_plaintext(self) -> bool:
        return is_plaintext(self.base_url)

    @property
    def has_credentials(self) -> bool:
        return bool(self.api_key or self.token)

    # ------------------------------------------------------------------ http

    def _headers(self, extra: Optional[dict] = None) -> dict:
        headers = {"Accept": "application/json"}
        credential = self.api_key or self.token
        if credential:
            headers["Authorization"] = f"Bearer {credential}"
        if extra:
            headers.update(extra)
        return headers

    def _refresh_access_token(self) -> bool:
        """Swap the refresh token for a new access token. Tokens rotate."""
        if not self.refresh_token or self.api_key:
            return False
        try:
            resp = self.session.post(
                self.base_url + "/auth/refresh",
                headers={
                    "Accept": "application/json",
                    "x-refresh-token": self.refresh_token,
                },
                timeout=self.timeout,
                verify=self.verify,
            )
        except requests.RequestException:
            return False
        if resp.status_code >= 400:
            return False
        try:
            access, refresh = _extract_tokens(resp.json())
        except ValueError:
            return False
        if not access:
            return False
        self.token = access
        if refresh:
            self.refresh_token = refresh
        if self.on_tokens:
            self.on_tokens(self.token, self.refresh_token)
        return True

    def _request(self, method: str, path: str, _retry: bool = True, **kwargs):
        url = self.base_url + path
        try:
            resp = self.session.request(
                method,
                url,
                headers=self._headers(),
                timeout=self.timeout,
                verify=self.verify,
                **kwargs,
            )
        except requests.exceptions.SSLError as exc:
            raise AbsError(
                f"The certificate of {self.base_url} could not be verified: {exc}\n\n"
                "If your server uses a private or self-signed certificate, point "
                "Tools > Server certificate... at its CA file."
            ) from exc
        except requests.RequestException as exc:
            raise AbsError(f"Cannot reach {self.base_url}: {exc}") from exc

        if resp.status_code == 401 and _retry and self._refresh_access_token():
            return self._request(method, path, _retry=False, **kwargs)
        if resp.status_code in (401, 403):
            raise AuthError(
                "The server rejected the credentials (HTTP %d). "
                "Sign in again, or check that the API key is still valid."
                % resp.status_code
            )
        if resp.status_code == 404:
            raise AbsError(f"Not found: {path}")
        if resp.status_code >= 400:
            raise AbsError(f"HTTP {resp.status_code} for {path}: {_short(resp.text)}")
        return resp

    def _get_json(self, path: str, params: Optional[dict] = None) -> dict:
        resp = self._request("GET", path, params=params)
        try:
            return resp.json()
        except ValueError as exc:
            raise AbsError(f"Unexpected (non-JSON) answer from {path}") from exc

    # ------------------------------------------------------------------ auth

    def login(self, username: str, password: str) -> str:
        """Log in with username/password and keep the returned tokens."""
        url = self.base_url + "/login"
        try:
            resp = self.session.post(
                url,
                json={"username": username, "password": password},
                # Ask for the refresh token in the body: this is a desktop app
                # and does not keep a cookie jar between runs.
                headers={"Accept": "application/json", "x-return-tokens": "true"},
                timeout=self.timeout,
                verify=self.verify,
            )
        except requests.exceptions.SSLError as exc:
            raise AbsError(
                f"The certificate of {self.base_url} could not be verified: {exc}"
            ) from exc
        except requests.RequestException as exc:
            raise AbsError(f"Cannot reach {self.base_url}: {exc}") from exc
        if resp.status_code == 401:
            raise AuthError("Wrong username or password.")
        if resp.status_code >= 400:
            raise AbsError(f"Login failed (HTTP {resp.status_code}): {_short(resp.text)}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise AbsError(
                "Login did not return JSON - is this really an Audiobookshelf server?"
            ) from exc

        access, refresh = _extract_tokens(data)
        if not access:
            raise AbsError("Login succeeded but the server returned no access token.")
        self.api_key = ""
        self.token = access
        self.refresh_token = refresh
        if self.on_tokens:
            self.on_tokens(self.token, self.refresh_token)
        return access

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
        _retry: bool = True,
    ) -> Path:
        url = self.base_url + path
        tmp = dest.with_suffix(dest.suffix + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.session.get(
                url,
                headers=self._headers(),
                stream=True,
                timeout=self.timeout,
                verify=self.verify,
            ) as resp:
                if resp.status_code == 401 and _retry and self._refresh_access_token():
                    return self._stream_to_file(path, dest, on_bytes, cancel, _retry=False)
                if resp.status_code in (401, 403):
                    raise AuthError(
                        "The server rejected the credentials while downloading "
                        f"(HTTP {resp.status_code}). Sign in again."
                    )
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
