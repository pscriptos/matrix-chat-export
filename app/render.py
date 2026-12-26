"""Turns stored Matrix events into the self-contained chat.html."""

import base64
import hashlib
import json
import re
from datetime import datetime, tzinfo
from functools import lru_cache
from pathlib import Path

import nh3

from app.media import as_dict

TEMPLATE = Path(__file__).parent / "templates" / "chat_export.html"

SENDER_COLORS = [
    "#ff6b6b", "#ffa502", "#7bed9f", "#70a1ff", "#5352ed", "#ff6348",
    "#2ed573", "#1e90ff", "#ff4757", "#eccc68", "#a29bfe", "#fd79a8",
    "#00cec9", "#e17055", "#6c5ce7", "#fab1a0",
]
MEDIA_TYPES = {"m.image", "m.video", "m.audio", "m.file"}
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]

# Formatting that the Matrix specification allows in messages, without images.
ALLOWED_TAGS = {
    "del", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "p", "a", "ul", "ol", "sup", "sub",
    "li", "b", "i", "u", "strong", "em", "s", "code", "hr", "br", "div", "table", "thead", "tbody",
    "tr", "th", "td", "caption", "pre", "span", "details", "summary",
}


def sanitize(html: str) -> str:
    return nh3.clean(html, tags=ALLOWED_TAGS, attributes={"a": {"href"}, "ol": {"start"}},
                     url_schemes={"http", "https", "mailto", "matrix"}, link_rel="noopener noreferrer",
                     set_tag_attribute_values={"a": {"target": "_blank"}})


def _text(value, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _local(ts, tz: tzinfo) -> datetime:
    try:
        return datetime.fromtimestamp(ts / 1000, tz=tz)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.fromtimestamp(0, tz=tz)


def _color(user_id: str) -> str:
    return SENDER_COLORS[int(hashlib.md5(user_id.encode()).hexdigest()[:8], 16) % len(SENDER_COLORS)]


def _localpart(user_id: str) -> str:
    return user_id.split(":")[0].lstrip("@") or "?"


def format_size(size) -> str:
    if not isinstance(size, (int, float)) or size < 0:
        return ""
    if size > 1_048_576:
        return f"{size / 1_048_576:.1f} MB".replace(".", ",")
    return f"{size / 1024:.0f} KB" if size > 1024 else f"{size:.0f} B"


def member_names(events: list[dict]) -> dict[str, str]:
    """Latest known display name of everybody who was ever in the room."""
    names = {}
    for event in events:
        if event.get("type") != "m.room.member":
            continue
        name = _text(as_dict(event.get("content")).get("displayname"))
        uid = _text(event.get("state_key"))
        if name and uid:
            names[uid] = name
    return names


def _member_text(event: dict, content: dict, name: str) -> tuple[str, bool] | None:
    """Text for a membership change and whether it is about the avatar."""
    prev = as_dict(as_dict(event.get("unsigned")).get("prev_content"))
    membership = content.get("membership")
    if membership == "join" and prev.get("membership") == "join":
        old, new = _text(prev.get("displayname")), _text(content.get("displayname"))
        if old != new and new:
            return f"{old or _text(event.get('state_key'), '?')} heißt jetzt {new}", False
        if (prev.get("avatar_url") or "") != (content.get("avatar_url") or ""):
            verb = "geändert" if content.get("avatar_url") else "entfernt"
            return f"{name} hat das Profilbild {verb}", True
        return None
    if membership == "join":
        return f"{name} ist beigetreten", False
    if membership == "leave":
        left = event.get("sender") == event.get("state_key")
        return f"{name} hat den Raum verlassen" if left else f"{name} wurde entfernt", False
    if membership == "invite":
        return f"{name} wurde eingeladen", False
    if membership == "ban":
        return f"{name} wurde gebannt", False
    return None


def _message(event: dict, content: dict, media: str, names: dict, own_user: str, time: str) -> dict:
    sender = _text(event.get("sender"))
    msgtype = _text(content.get("msgtype"), "m.text")
    msg = {
        "t": "msg", "s": sender, "n": names.get(sender) or _localpart(sender), "o": sender == own_user,
        "ts": time, "mt": msgtype, "b": _text(content.get("body")), "c": _color(sender),
    }
    if formatted := _text(content.get("formatted_body")):
        msg["fb"] = sanitize(formatted)
    if media:
        msg["m"] = media
    if as_dict(event.get("unsigned")).get("redacted_because"):
        msg["del"] = True
    if msgtype == "m.audio" and ("org.matrix.msc3245.voice" in content or "org.matrix.msc1767.audio" in content):
        msg["voice"] = True
    if msgtype in MEDIA_TYPES:
        info = as_dict(content.get("info"))
        filename = _text(content.get("filename"))
        if filename and filename != msg["b"]:  # then the body is a caption
            msg |= {"file": filename, "cap": True}
        elif not filename:
            msg.pop("fb", None)
        width, height = info.get("w"), info.get("h")
        if all(isinstance(n, int) and n > 0 for n in (width, height)):
            msg |= {"w": width, "h": height}
    if msgtype == "m.file":
        msg["fs"] = format_size(as_dict(content.get("info")).get("size"))
    if msgtype == "m.location":
        geo = re.match(r"geo:(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)", _text(content.get("geo_uri")))
        if geo:
            msg["geo"] = list(geo.groups())
    return msg


def preprocess(events: list[dict], media: dict[str, str], own_user: str, tz: tzinfo,
               known_names: dict[str, str] | None = None) -> list[dict]:
    names = member_names(events) | (known_names or {})
    out: list[dict] = []
    last_date = None

    for event in events:
        content = as_dict(event.get("content"))
        etype = event.get("type")
        sender = _text(event.get("sender"))
        file = media.get(event.get("event_id"), "")
        moment = _local(event.get("origin_server_ts"), tz)
        time = moment.strftime("%H:%M")
        entry = None

        if etype == "m.room.message":
            entry = _message(event, content, file, names, own_user, time)
        elif etype == "m.room.encrypted":
            if as_dict(event.get("unsigned")).get("redacted_because"):
                entry = _message(event, content, "", names, own_user, time)
            else:
                entry = {"t": "enc", "o": sender == own_user, "ts": time}
        elif etype == "m.sticker" and file:
            entry = {"t": "sticker", "o": sender == own_user, "ts": time,
                     "b": _text(content.get("body"), "Sticker"), "m": file}
        elif etype == "m.room.member":
            uid = _text(event.get("state_key"))
            name = _text(content.get("displayname")) or names.get(uid) or _localpart(uid)
            if result := _member_text(event, content, name):
                text, is_avatar = result
                entry = {"t": "avatar", "text": text, "m": file} if is_avatar else {"t": "sys", "text": text}
        elif etype == "m.room.topic":
            topic = _text(content.get("topic"))
            entry = {"t": "sys", "text": f"Thema geändert: {topic}" if topic else "Thema entfernt"}
        elif etype == "m.room.name" and _text(content.get("name")):
            entry = {"t": "sys", "text": f"Raumname geändert zu: {content['name']}"}
        elif etype == "m.room.avatar":
            entry = {"t": "avatar", "text": "Raumbild wurde geändert", "m": file}

        if entry is None:
            continue
        if moment.date() != last_date:
            last_date = moment.date()
            out.append({"t": "date", "text": f"{WEEKDAYS[moment.weekday()]}, {moment.day}. "
                                             f"{MONTHS[moment.month - 1]} {moment.year}"})
        out.append(entry)
    return out


def render_html(events: list[dict], media: dict[str, str], own_user: str, room_name: str, tz: tzinfo,
                known_names: dict[str, str] | None = None) -> str:
    stamps = [e["origin_server_ts"] for e in events if isinstance(e.get("origin_server_ts"), int)]
    messages = preprocess(events, media, own_user, tz, known_names)
    data = {
        "roomName": room_name,
        "total": sum(m["t"] in ("msg", "enc", "sticker") for m in messages),
        "firstDate": _local(min(stamps), tz).strftime("%d.%m.%Y") if stamps else "",
        "lastDate": _local(max(stamps), tz).strftime("%d.%m.%Y") if stamps else "",
        "exportDate": datetime.now(tz).strftime("%d.%m.%Y %H:%M"),
        "messages": messages,
    }
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    before, after = _template().split("__DATA__")
    return before + payload + after


@lru_cache
def _template() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


@lru_cache
def script_hash() -> str:
    """CSP hash of the only script in the template."""
    code = re.search(r"<script>(.*?)</script>", _template(), re.S).group(1)
    return base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()


# Raise the number when the data for the template changes. Exports with a different
# version are rebuilt when opened, a changed template script counts as well.
RENDER_VERSION = f"3-{script_hash()[:8]}"
