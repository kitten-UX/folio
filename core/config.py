"""Paths and user settings.

Everything lives under ``$FORUM_HOME`` (``~/.forum`` by default).  The
directory is created with mode 0700 because it eventually holds a keystore.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

MAX_CONTENT_HARD_LIMIT = 20000
MAX_CACHE_EVENTS_HARD_LIMIT = 50000
MAX_CACHE_MB_HARD_LIMIT = 2048
DEFAULT_RELAY = "ws://56.10.14.116:7700"


def default_home() -> Path:
    raw = os.environ.get("FORUM_HOME") or "~/.forum"
    return Path(raw).expanduser()


def _clamp_int(value: object, default: int, low: int, high: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _str_list(value: object, limit: int = 200) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        if isinstance(item, str) and item.strip():
            text = item.strip()
            if text not in out:
                out.append(text)
    return out


def _bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _protect_servers(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    out: list[dict] = []
    for item in value[:20]:
        if not isinstance(item, dict):
            continue
        host = str(item.get("host", "")).strip().strip("/")
        port = item.get("port", 80)
        key = str(item.get("key", "")).strip()
        note = str(item.get("note", "")).strip()
        if not host or not isinstance(port, int) or not 1 <= port <= 65535:
            continue
        if len(key) > 500 or len(note) > 200:
            continue
        out.append({"host": host[:200], "port": port, "key": key[:500], "note": note[:200]})
    return out


@dataclass
class Settings:
    """User-editable settings, persisted as JSON with mode 0600."""

    max_content_chars: int = 5000
    cache_max_events: int = 300
    cache_max_mb: int = 20
    relay_urls: list[str] = field(default_factory=lambda: [DEFAULT_RELAY])
    known_relays: list[str] = field(default_factory=list)  # discovered via relay gossip
    follow: list[str] = field(default_factory=list)  # pubkeys (hex)
    blacklist: list[str] = field(default_factory=list)  # pubkeys (hex)
    keywords: list[str] = field(default_factory=list)
    filter_lists: list[str] = field(default_factory=list)  # filenames in filters/
    rebroadcast_per_sec: float = 3.0
    vault_timeout: int = 900  # seconds of inactivity before auto-lock
    ai_filter_enabled: bool = False
    ai_filter_endpoint: str = ""
    ai_filter_model: str = ""
    ai_filter_api_key: str = ""
    node_name: str = ""
    listen_host: str = ""  # direct-exchange listener bind host ("" = 0.0.0.0)
    listen_port: int = 0  # 0 = direct exchange disabled
    protect_servers: list[dict] = field(default_factory=list)
    auto_protect_enabled: bool = False
    auto_protect_interval_minutes: int = 60

    # ------------------------------------------------------------------ load
    @classmethod
    def load(cls, path: Path) -> "Settings":
        settings = cls()
        if not path.exists():
            return settings
        try:
            raw = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return settings
        if not isinstance(raw, dict):
            return settings
        settings.apply(raw, partial=False)
        return settings

    def apply(self, patch: dict, partial: bool = True) -> None:
        """Validate and merge a patch.  Never raises on user input."""
        if not isinstance(patch, dict):
            return
        for f in fields(self):
            if f.name not in patch:
                continue
            value = patch[f.name]
            current = getattr(self, f.name)
            if f.name == "max_content_chars":
                setattr(self, f.name, _clamp_int(value, current, 100, MAX_CONTENT_HARD_LIMIT))
            elif f.name == "cache_max_events":
                setattr(self, f.name, _clamp_int(value, current, 1, MAX_CACHE_EVENTS_HARD_LIMIT))
            elif f.name == "cache_max_mb":
                setattr(self, f.name, _clamp_int(value, current, 1, MAX_CACHE_MB_HARD_LIMIT))
            elif f.name == "vault_timeout":
                setattr(self, f.name, _clamp_int(value, current, 30, 86400))
            elif f.name == "rebroadcast_per_sec":
                try:
                    rate = float(value)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    rate = float(current)
                setattr(self, f.name, max(0.2, min(50.0, rate)))
            elif f.name in ("follow", "blacklist", "keywords", "filter_lists", "relay_urls", "known_relays"):
                items = _str_list(value)
                if f.name in ("relay_urls", "known_relays"):
                    items = [u for u in items if u.startswith(("ws://", "wss://"))][:20]
                    if f.name == "relay_urls" and not items:
                        continue
                setattr(self, f.name, items)
            elif f.name == "auto_protect_enabled":
                setattr(self, f.name, _bool(value))
            elif f.name == "auto_protect_interval_minutes":
                setattr(self, f.name, _clamp_int(value, current, 5, 1440))
            elif f.name == "listen_port":
                setattr(self, f.name, _clamp_int(value, current, 0, 65535))
            elif f.name == "listen_host":
                setattr(self, f.name, str(value)[:200] if isinstance(value, str) else "")
            elif f.name == "protect_servers":
                setattr(self, f.name, _protect_servers(value))
            elif f.name == "ai_filter_enabled":
                setattr(self, f.name, _bool(value))
            elif f.name in ("node_name",):
                setattr(self, f.name, str(value)[:64] if isinstance(value, str) else "")
            elif f.name in ("ai_filter_endpoint", "ai_filter_model"):
                setattr(self, f.name, str(value)[:500] if isinstance(value, str) else "")
            elif f.name == "ai_filter_api_key":
                setattr(self, f.name, str(value)[:500] if isinstance(value, str) else "")
        # A partial patch never resets omitted fields.
        _ = partial

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
        os.chmod(path, 0o600)


DEVICE_ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
DEVICE_ID_LENGTH = 8


def generate_device_id() -> str:
    return "".join(secrets.choice(DEVICE_ID_ALPHABET) for _ in range(DEVICE_ID_LENGTH))


class Paths:
    """All files belonging to one forum node / user."""

    def __init__(self, home: Path | str | None = None) -> None:
        self.home = Path(home).expanduser() if home else default_home()

    @property
    def device_id(self) -> Path:
        return self.home / "device_id"

    @property
    def keystore(self) -> Path:
        return self.home / "keystore.json"

    @property
    def db(self) -> Path:
        return self.home / "forum.db"

    @property
    def config(self) -> Path:
        return self.home / "config.json"

    @property
    def filters(self) -> Path:
        return self.home / "filters"

    @property
    def token(self) -> Path:
        return self.home / "server_token"

    @property
    def relay_db(self) -> Path:
        return self.home / "relay.db"

    def ensure(self) -> "Paths":
        self.home.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass
        self.filters.mkdir(exist_ok=True)
        try:
            raw = self.device_id.read_text("utf-8").strip() if self.device_id.exists() else ""
            if not 4 <= len(raw) <= 24 or any(ch not in DEVICE_ID_ALPHABET for ch in raw):
                raw = generate_device_id()
                fd = os.open(self.device_id, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(raw + "\n")
        except OSError:
            pass
        return self


def load_device_id(paths: Paths) -> str:
    try:
        raw = paths.device_id.read_text("utf-8").strip()
        if 4 <= len(raw) <= 24 and all(ch in DEVICE_ID_ALPHABET for ch in raw):
            return raw
    except OSError:
        pass
    value = generate_device_id()
    try:
        paths.device_id.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(paths.device_id, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(value + "\n")
    except OSError:
        pass
    return value


_settings_lock = threading.Lock()


def load_settings(paths: Paths) -> Settings:
    with _settings_lock:
        return Settings.load(paths.config)


def save_settings(paths: Paths, settings: Settings) -> None:
    with _settings_lock:
        settings.save(paths.config)
