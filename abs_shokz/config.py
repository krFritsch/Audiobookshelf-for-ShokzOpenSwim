"""Persistent settings and application directories.

The settings file holds access credentials, so it is created private to the
current user (0600) instead of with the default umask.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

APP_DIR_NAME = "AbsShokz"


def _roaming_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base)


def _local_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
    return Path(base)


def _private_dir(path: Path) -> Path:
    """Create a directory that only the current user can enter."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        # Windows ignores POSIX modes; %APPDATA% is already user-scoped there.
        pass
    return path


def config_dir() -> Path:
    return _private_dir(_roaming_root() / APP_DIR_NAME)


def cache_dir() -> Path:
    return _private_dir(_local_root() / APP_DIR_NAME / "cache")


def tools_dir() -> Path:
    path = _local_root() / APP_DIR_NAME / "tools"
    path.mkdir(parents=True, exist_ok=True)
    return path


def resource_path(*parts: str) -> Path:
    """Locate a bundled file, both from source and inside a frozen build.

    PyInstaller unpacks --add-data files into a temporary folder named by
    sys._MEIPASS, which is not the folder holding the executable.
    """
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    else:
        base = Path(__file__).resolve().parent.parent
    return base.joinpath(*parts)


def default_output_dir() -> str:
    return str(Path.home() / "Music" / "Shokz")


CONFIG_FILE = "settings.json"


def write_private(path: Path, text: str) -> None:
    """Write a file that only the current user can read."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    try:
        os.chmod(path, 0o600)  # in case the file already existed with wider rights
    except OSError:
        pass


@dataclass
class Config:
    server_url: str = ""
    username: str = ""
    # Credentials. `api_key` is a long-lived key created in Audiobookshelf;
    # `token`/`refresh_token` come from a username+password login.
    api_key: str = ""
    token: str = ""
    refresh_token: str = ""
    # Path to a CA bundle for servers with a private/self-signed certificate.
    ca_bundle: str = ""
    # Set once the user has accepted sending credentials over plain HTTP.
    allow_plaintext_http: bool = False
    # "System", "Light" or "Dark".
    appearance: str = "System"
    output_dir: str = ""
    hours: float = 2.0
    # Bring every book to the same perceived loudness (EBU R128, in LUFS).
    normalize_loudness: bool = True
    loudness_target: float = -16.0
    bitrate: int = 64
    mono: bool = True
    trim_current_chapter: bool = False
    book_subfolder: bool = True
    clear_output: bool = False
    ffmpeg_path: str = ""
    last_item_id: str = ""

    @classmethod
    def load(cls) -> "Config":
        path = config_dir() / CONFIG_FILE
        cfg = cls()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            known = {f for f in cls.__dataclass_fields__}
            for key, value in raw.items():
                if key in known:
                    setattr(cfg, key, value)
        if not cfg.output_dir:
            cfg.output_dir = default_output_dir()
        return cfg

    def save(self) -> None:
        path = config_dir() / CONFIG_FILE
        try:
            write_private(path, json.dumps(asdict(self), indent=2))
        except OSError:
            pass

    def forget_credentials(self) -> None:
        self.api_key = ""
        self.token = ""
        self.refresh_token = ""
