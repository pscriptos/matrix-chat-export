"""What the start page shows about each stored chat: months, media, new messages."""

import asyncio
import threading
from datetime import datetime, tzinfo
from pathlib import Path

from app.matrix import AuthExpired, MatrixError, MatrixSession
from app.media import media_name, media_ref
from app.storage import CorruptExport, Storage

RECENT = 1000
MESSAGES = ("m.room.message", "m.room.encrypted", "m.sticker")


def is_message(event: dict) -> bool:
    return event.get("type") in MESSAGES and bool(event.get("content"))


def _mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


class Overview:
    def __init__(self, storage: Storage, session: MatrixSession, tz: tzinfo):
        self.storage, self.session, self.tz = storage, session, tz
        self._cache: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def exports(self) -> list[dict]:
        with self._lock:  # called from several threads, each chat is only read once
            names = self.storage.names()
            self._cache = {n: v for n, v in self._cache.items() if n in names}
            return [self.storage.describe(n) | self._summary(n)[0] for n in names]

    def _known(self, name: str) -> set[str]:
        with self._lock:
            return self._summary(name)[1]

    def _summary(self, name: str) -> tuple[dict, set[str]]:
        room_dir = self.storage.room_dir(name)
        key = tuple(_mtime(room_dir / f) for f in ("events.jsonl", ".state.json", "chat.html", "media"))
        if name not in self._cache or self._cache[name][0] != key:
            self._cache[name] = (key, self._summarize(room_dir))
        return self._cache[name][1]

    def _summarize(self, room_dir: Path) -> tuple[dict, set[str]]:
        try:
            events = self.storage.load_events(room_dir)
        except CorruptExport as e:
            return {"error": str(e), "months": {}, "messages": 0, "missing_media": 0,
                    "size": self.storage.size(room_dir)}, set()
        media = room_dir / "media"
        present = {p.name for p in media.iterdir()} if media.is_dir() else set()
        months: dict[str, list[int]] = {}  # month: messages, stored media, missing media
        for event in events:
            ts, ref = event.get("origin_server_ts"), media_ref(event)
            if not isinstance(ts, int) or not (is_message(event) or ref):
                continue
            try:
                month = months.setdefault(f"{datetime.fromtimestamp(ts / 1000, self.tz):%Y-%m}", [0, 0, 0])
            except (ValueError, OSError, OverflowError):
                continue
            month[0] += is_message(event)
            if ref:
                month[1 if media_name(ref.mxc, ref.mimetype) in present else 2] += 1
        return {
            "months": dict(sorted(months.items())),
            "messages": sum(m[0] for m in months.values()),
            "missing_media": sum(m[2] for m in months.values()),
            "size": self.storage.size(room_dir),
        }, {e.get("event_id") for e in events[-RECENT:]}

    async def news(self) -> dict:
        """New messages per chat. Only one page is read, so "more" means: at least this many."""
        exports = [e for e in await asyncio.to_thread(self.exports) if e["room_id"].startswith("!")]
        limit = asyncio.Semaphore(4)

        async def check(export: dict) -> tuple[str, dict]:
            async with limit:
                try:
                    data = await self.session.messages(export["room_id"], None)
                except AuthExpired:
                    raise
                except MatrixError as e:
                    return export["room_id"], {"error": str(e)}
            known = await asyncio.to_thread(self._known, export["dir_name"])
            chunk = [e for e in data.get("chunk") or [] if isinstance(e, dict)]
            fresh = [e for e in chunk if e.get("event_id") not in known]
            return export["room_id"], {
                "new": sum(map(is_message, fresh)),
                "more": bool(chunk) and len(fresh) == len(chunk) and bool(data.get("end"))}

        return dict(await asyncio.gather(*map(check, exports)))
