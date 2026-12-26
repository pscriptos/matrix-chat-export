"""Finding media in Matrix events and mapping it to safe local file names."""

import hashlib
import re
from pathlib import Path
from typing import NamedTuple

EXT_MAP = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "video/mp4": ".mp4", "video/webm": ".webm",
    "video/quicktime": ".mov", "audio/ogg": ".ogg", "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a", "audio/webm": ".weba", "audio/aac": ".aac",
    "application/pdf": ".pdf",
}

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")


class MediaRef(NamedTuple):
    mxc: str
    mimetype: str
    file_info: dict | None  # set for encrypted attachments


def as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def split_mxc(mxc) -> tuple[str, str] | None:
    if not isinstance(mxc, str) or not mxc.startswith("mxc://"):
        return None
    server, _, media_id = mxc[6:].partition("/")
    return (server, media_id) if server and media_id else None


def media_name(mxc, mimetype) -> str | None:
    """Local file name. Ids that are unusual as a file name are replaced by a hash."""
    parts = split_mxc(mxc)
    if not parts:
        return None
    media_id = parts[1]
    if not _SAFE_ID.fullmatch(media_id):
        media_id = hashlib.sha256(mxc.encode()).hexdigest()
    return media_id + (EXT_MAP.get(mimetype, "") if isinstance(mimetype, str) else "")


def media_ref(event: dict) -> MediaRef | None:
    content = as_dict(event.get("content"))
    mimetype = as_dict(content.get("info")).get("mimetype") or ""
    file_info = as_dict(content.get("file"))
    if split_mxc(file_info.get("url")):
        return MediaRef(file_info["url"], mimetype, file_info)
    if split_mxc(content.get("url")):
        return MediaRef(content["url"], mimetype, None)
    if event.get("type") == "m.room.member" and split_mxc(content.get("avatar_url")):
        prev = as_dict(as_dict(event.get("unsigned")).get("prev_content"))
        if content["avatar_url"] != prev.get("avatar_url"):
            return MediaRef(content["avatar_url"], mimetype, None)
    return None


def media_map(events: list[dict], media_dir: Path) -> dict[str, str]:
    """event_id -> file name, for all media that is present on disk."""
    present = {p.name for p in media_dir.iterdir()} if media_dir.is_dir() else set()
    result = {}
    for event in events:
        ref = media_ref(event)
        name = media_name(ref.mxc, ref.mimetype) if ref else None
        if name in present and event.get("event_id"):
            result[event["event_id"]] = name
    return result


def sniff_type(path: Path) -> str | None:
    """Type of a file without a known ending, from its first bytes. Only harmless media."""
    with open(path, "rb") as f:
        head = f.read(12)
    for start, kind in ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG", "image/png"), (b"GIF8", "image/gif"),
                        (b"OggS", "audio/ogg")):
        if head.startswith(start):
            return kind
    if head[:4] == b"RIFF" and head[8:] == b"WEBP":
        return "image/webp"
    return "video/mp4" if head[4:8] == b"ftyp" else None
