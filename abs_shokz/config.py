"""Persistent settings and application directories."""

from __future__ import annotations

import json
import os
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


def config_dir() -> Path:
    path = _roaming_root() / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    path = _local_root() / APP_DIR_NAME / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def tools_dir() -> Path:
    path = _local_root() / APP_DIR_NAME / "tools"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_output_dir() -> str:
    return str(Path.home() / "Music" / "Shokz")


CONFIG_FILE = "settings.json"


@dataclass
class Config:
    server_url: str = ""
    username: str = ""
    token: str = ""
    output_dir: str = ""
    hours: float = 2.0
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
            path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        except OSError:
            pass
