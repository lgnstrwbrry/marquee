"""Icons for devices and activities: the built-in set, per-type defaults, and
custom image uploads.

Built-in icons are SVG symbols in web/index.html (id ``a-<name>``). Custom icons
are images the user uploads; they're referenced as ``custom:<file>`` and served
from ``/icons/<file>``. Only PNG, JPEG and WebP are accepted (checked by their
content, not the file name), so an upload can't smuggle in script.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

ICON_SET: list[dict[str, str]] = [
    # Watching
    {"name": "play", "label": "Play", "group": "Watching"},
    {"name": "film", "label": "Movie", "group": "Watching"},
    {"name": "popcorn", "label": "Popcorn", "group": "Watching"},
    {"name": "ticket", "label": "Ticket", "group": "Watching"},
    {"name": "star", "label": "Favorite", "group": "Watching"},
    {"name": "antenna", "label": "Live TV", "group": "Watching"},
    {"name": "sports", "label": "Sports", "group": "Watching"},
    {"name": "game", "label": "Games", "group": "Watching"},
    {"name": "kids", "label": "Kids", "group": "Watching"},
    {"name": "cast", "label": "Cast", "group": "Watching"},
    # Listening & mood
    {"name": "music", "label": "Music", "group": "Listening & mood"},
    {"name": "vinyl", "label": "Vinyl", "group": "Listening & mood"},
    {"name": "radio", "label": "Radio", "group": "Listening & mood"},
    {"name": "mic", "label": "Karaoke", "group": "Listening & mood"},
    {"name": "headphones", "label": "Headphones", "group": "Listening & mood"},
    {"name": "party", "label": "Party", "group": "Listening & mood"},
    {"name": "moon", "label": "Late night", "group": "Listening & mood"},
    {"name": "sun", "label": "Daytime", "group": "Listening & mood"},
    {"name": "sparkle", "label": "Scene", "group": "Listening & mood"},
    {"name": "couch", "label": "Lounge", "group": "Listening & mood"},
    # Gear
    {"name": "projector", "label": "Projector", "group": "Gear"},
    {"name": "tv", "label": "TV", "group": "Gear"},
    {"name": "screen", "label": "Screen", "group": "Gear"},
    {"name": "receiver", "label": "Receiver", "group": "Gear"},
    {"name": "speaker", "label": "Speaker", "group": "Gear"},
    {"name": "soundbar", "label": "Soundbar", "group": "Gear"},
    {"name": "disc", "label": "Disc player", "group": "Gear"},
    {"name": "streamer", "label": "Streamer", "group": "Gear"},
    {"name": "stick", "label": "Streaming stick", "group": "Gear"},
    {"name": "remote", "label": "Remote", "group": "Gear"},
    {"name": "ir", "label": "IR blaster", "group": "Gear"},
    {"name": "bulb", "label": "Lights", "group": "Gear"},
    {"name": "curtains", "label": "Curtains", "group": "Gear"},
    {"name": "plug", "label": "Smart plug", "group": "Gear"},
    {"name": "chip", "label": "Serial / custom", "group": "Gear"},
    {"name": "power", "label": "Power", "group": "Gear"},
    {"name": "home", "label": "Home", "group": "Gear"},
]
ICON_NAMES = {i["name"] for i in ICON_SET}

DEFAULT_DEVICE_ICONS: dict[str, str] = {
    **dict.fromkeys(("pjlink", "jvc", "epson", "sony_projector", "benq", "optoma"), "projector"),
    **dict.fromkeys(("webos", "lg", "samsung", "sony_bravia"), "tv"),
    **dict.fromkeys(("denon", "marantz", "integra", "onkyo", "pioneer", "yamaha", "anthem", "nad"), "receiver"),
    **dict.fromkeys(("panasonic_bd", "oppo"), "disc"),
    **dict.fromkeys(("appletv", "androidtv", "roku", "zidoo", "kodi"), "streamer"),
    "firetv": "stick",
    **dict.fromkeys(("hue", "govee"), "bulb"),
    **dict.fromkeys(("broadlink_ir", "globalcache_ir"), "ir"),
    "generic_tcp": "chip",
    "generic_http": "plug",
    "bluetooth": "headphones",
    "mock": "remote",
}

CUSTOM_RE = re.compile(r"^[0-9a-f]{16}\.(png|jpg|webp)$")
MAX_ICON_BYTES = 512 * 1024
_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


class IconError(ValueError):
    pass


def default_icon(device_type: str) -> str:
    return DEFAULT_DEVICE_ICONS.get(device_type, "remote")


def sniff(data: bytes) -> str | None:
    """Image type from magic bytes (never from the name or Content-Type)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


class IconStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.dir = Path(data_dir) / "icons"

    def save(self, data: bytes) -> str:
        if not data:
            raise IconError("empty upload")
        if len(data) > MAX_ICON_BYTES:
            raise IconError("icon images must be 512 KB or smaller")
        ext = sniff(data)
        if ext is None:
            raise IconError("icons must be PNG, JPEG or WebP images")
        name = f"{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / name).write_bytes(data)
        return name

    def list(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        files = [p for p in self.dir.iterdir() if CUSTOM_RE.match(p.name)]
        return [p.name for p in sorted(files, key=lambda p: p.stat().st_mtime)]

    def path(self, name: str) -> Path:
        if not CUSTOM_RE.match(name):
            raise IconError("bad icon name")
        p = self.dir / name
        if not p.is_file():
            raise FileNotFoundError(name)
        return p

    def delete(self, name: str) -> None:
        self.path(name).unlink()

    @staticmethod
    def media_type(name: str) -> str:
        return _TYPES[name.rsplit(".", 1)[1]]
