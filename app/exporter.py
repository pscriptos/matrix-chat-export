"""One export run: load messages, decrypt, fetch media, write chat.html."""

import asyncio
import json
import logging
import time
from datetime import datetime, tzinfo
from pathlib import Path
from typing import AsyncGenerator

from nio.crypto.attachments import decrypt_attachment

from app.matrix import AuthExpired, MatrixError, MatrixSession
from app.media import media_map, media_name, media_ref
from app.render import RENDER_VERSION, render_html
from app.storage import CorruptExport, Storage, atomic_write

logger = logging.getLogger(__name__)

MEDIA_PARALLEL = 4
RETRY_MISSING_AFTER = 30 * 24 * 3600


def _log(kind: str, message: str, progress: int = 0, **extra) -> dict:
    return {"type": kind, "message": message, "progress": progress, **extra}


class Cancelled(Exception):
    pass


class Busy(Exception):
    def __init__(self):
        super().__init__("Dieser Chat wird gerade exportiert. Bitte kurz warten.")


class Exporter:
    def __init__(self, storage: Storage, session: MatrixSession, tz: tzinfo):
        self.storage, self.session, self.tz = storage, session, tz
        self.lock = asyncio.Lock()  # one export at a time
        self._rooms: dict[str, asyncio.Lock] = {}  # protects the files of one export

    def _room_lock(self, name: str) -> asyncio.Lock:
        return self._rooms.setdefault(name, asyncio.Lock())

    async def export(self, room_id: str, stop: asyncio.Event | None = None) -> AsyncGenerator[dict, None]:
        stop = stop or asyncio.Event()
        if self.lock.locked():
            yield _log("info", "Warte auf den laufenden Export …")
        async with self.lock:
            try:
                if stop.is_set():
                    raise Cancelled("Abgebrochen")
                async with self._room_lock(self.storage.name_for_room(room_id)):
                    async for entry in self._export(room_id, stop):
                        yield entry
            except Cancelled as e:
                yield _log("cancelled", str(e))
            except (MatrixError, CorruptExport) as e:
                yield _log("error", str(e))
            except Exception as e:
                logger.exception("Export fehlgeschlagen")
                yield _log("error", f"Unerwarteter Fehler ({type(e).__name__}), Details stehen im Log")

    async def _export(self, room_id: str, stop: asyncio.Event) -> AsyncGenerator[dict, None]:
        name = self.storage.name_for_room(room_id)
        room_dir = self.storage.room_dir(name)
        yield _log("info", "Starte Export …", 1)
        events = await asyncio.to_thread(self.storage.load_events, room_dir)
        state = self.storage.load_state(room_dir)
        if events:
            yield _log("info", f"{len(events)} Ereignisse sind schon gespeichert", 3)

        room = await self.session.room_state(room_id)
        yield _log("info", "Lade Nachrichten …", 4, room_name=room["name"])
        try:
            if count := await self.session.refresh_keys():
                yield _log("info", f"{count} neue Schlüssel aus dem Backup geholt", 4)
        except AuthExpired:
            raise
        except MatrixError as e:
            yield _log("warning", f"Neue Schlüssel konnten nicht geholt werden: {e}", 4, attention=True)

        # --- messages, newest first ---
        # Only a complete history may end early at known events. After an error it
        # is marked incomplete, otherwise the gap would never be filled.
        known = {e.get("event_id") for e in events}
        may_stop_early = bool(events) and state.get("history_complete") is True
        fresh: list[dict] = []
        token, page, problem = None, 0, None
        while True:
            page += 1
            if stop.is_set():
                raise Cancelled("Abgebrochen, der gespeicherte Stand ist unverändert")
            try:
                data = await self.session.messages(room_id, token)
            except MatrixError as e:
                if page == 1:
                    raise
                problem = e
                break
            chunk = [e for e in data.get("chunk") or [] if isinstance(e, dict) and e.get("event_id")]
            before = len(fresh)
            for event in chunk:
                if event["event_id"] not in known:
                    known.add(event["event_id"])
                    fresh.append(event)
            if chunk and len(fresh) == before and may_stop_early:
                break
            following = data.get("end")
            if not following or following == token:
                break
            token = following
            if page % 3 == 0:
                yield _log("progress", f"{len(fresh)} neue Ereignisse geladen", min(5 + page, 40))

        events = sorted(events + fresh[::-1], key=_timestamp)
        decrypted, locked = await asyncio.to_thread(self._decrypt_all, events, room_id)
        fresh_ids = {e["event_id"] for e in fresh}
        fresh_locked = sum(_is_locked(e) and e["event_id"] in fresh_ids for e in events)

        self.storage.create(name)
        state |= {
            "room_id": room_id, "room_name": room["name"], "own_user": self.session.user_id,
            "members": (state.get("members") or {}) | room["members"],
            "history_complete": problem is None, "total_events": len(events),
        }
        # State first: should the app die in between, the next run loads everything.
        self.storage.save_state(room_dir, state | {"history_complete": False})
        await asyncio.to_thread(self.storage.save_events, room_dir, events)
        self.storage.save_state(room_dir, state)
        yield _log("info", f"{len(fresh)} neue Ereignisse, {len(events)} insgesamt", 45)
        if decrypted:
            yield _log("info", f"{decrypted} Nachrichten entschlüsselt", 45)
        if locked:
            yield _log("warning", f"{locked} Nachrichten nicht lesbar, dafür fehlen die Schlüssel", 45,
                       attention=fresh_locked > 0)

        # --- media ---
        if not isinstance(problem, AuthExpired):
            try:
                async for entry in self._load_media(events, room_dir / "media", state, stop):
                    yield entry
            except AuthExpired as e:
                problem = e

        yield _log("info", "Erzeuge die Ansicht …", 92)
        await asyncio.to_thread(self._write_html, room_dir, events, state)
        state["last_export"] = datetime.now(self.tz).isoformat(timespec="seconds")
        self.storage.save_state(room_dir, state)

        links = {"html_path": f"/exports/{name}/chat.html", "zip_path": f"/api/exports/{name}/zip",
                 "new": len(fresh)}
        if problem:
            yield _log("error", f"Der Export ist unvollständig: {problem} Bisher Geladenes ist gespeichert, "
                                "der nächste Export holt den Rest.", 100, **links)
        elif stop.is_set():
            yield _log("cancelled", "Abgebrochen. Die Nachrichten sind gespeichert, "
                                    "fehlende Medien holt der nächste Export.", 100, **links)
        else:
            yield _log("done", f"Fertig: {len(fresh)} neue Ereignisse, {state['total_media']} Medien", 100, **links)

    def _decrypt_all(self, events: list[dict], room_id: str) -> tuple[int, int]:
        decrypted = locked = 0
        for i, event in enumerate(events):
            if not _is_locked(event):
                continue
            if plain := self.session.decrypt(event, room_id):
                events[i] = plain
                decrypted += 1
            else:
                locked += 1
        return decrypted, locked

    async def _load_media(self, events: list[dict], media_dir: Path, state: dict,
                          stop: asyncio.Event) -> AsyncGenerator[dict, None]:
        missing: dict[str, float] = state.setdefault("missing_media", {})
        # Failed before, mostly files on other servers that no longer answer. They are tried
        # again every time, but only once and without raising the alarm again.
        failed: dict[str, float] = state.setdefault("failed_media", {})
        new_failures = 0
        now = time.time()
        present = {p.name for p in media_dir.iterdir()}
        wanted = {}
        for event in events:
            ref = media_ref(event)
            if not ref:
                continue
            name = media_name(ref.mxc, ref.mimetype)
            if name not in present and now - missing.get(ref.mxc, 0) > RETRY_MISSING_AFTER:
                wanted[name] = ref
        if not wanted:
            return
        yield _log("info", f"Lade {len(wanted)} Mediendateien …", 46)

        limit = asyncio.Semaphore(MEDIA_PARALLEL)
        counts = {"ok": 0, "missing": 0, "failed": 0}

        def failure(mxc):
            nonlocal new_failures
            counts["failed"] += 1
            if mxc not in failed:
                failed[mxc] = now
                new_failures += 1

        async def load(name, ref):
            async with limit:
                try:
                    data = await self.session.download(ref.mxc, attempts=1 if ref.mxc in failed else 0)
                    if ref.file_info:
                        info = ref.file_info
                        data = await asyncio.to_thread(decrypt_attachment, data, info["key"]["k"],
                                                       info["hashes"]["sha256"], info["iv"])
                    await asyncio.to_thread(_write_file, media_dir / name, data)
                    missing.pop(ref.mxc, None)
                    failed.pop(ref.mxc, None)
                    counts["ok"] += 1
                except AuthExpired:
                    raise
                except MatrixError as e:
                    if e.status == 404:
                        missing[ref.mxc] = now
                        failed.pop(ref.mxc, None)
                        counts["missing"] += 1
                    else:
                        failure(ref.mxc)
                except OSError:
                    raise
                except Exception as e:  # broken key data or checksum
                    logger.warning("Mediendatei nicht entschlüsselbar: %s", type(e).__name__)
                    failure(ref.mxc)

        tasks = [asyncio.create_task(load(n, r)) for n, r in wanted.items()]
        try:
            for i, task in enumerate(asyncio.as_completed(tasks), 1):
                await task
                if stop.is_set():
                    break
                if i % 10 == 0:
                    yield _log("progress", f"Medien: {i} von {len(tasks)}", 46 + 44 * i // len(tasks))
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        yield _log("info", f"{counts['ok']} Medien geladen", 90)
        if counts["missing"]:
            yield _log("warning", f"{counts['missing']} Medien gibt es auf dem Server nicht mehr", 90)
        if counts["failed"]:
            yield _log("warning", f"{counts['failed']} {'Medium konnte' if counts['failed'] == 1 else 'Medien konnten'} nicht geladen werden, "
                                  "der nächste Export versucht es erneut", 90, attention=new_failures > 0)

    # --- view ---

    def _write_html(self, room_dir: Path, events: list[dict], state: dict) -> None:
        media = media_map(events, room_dir / "media")
        html = render_html(events, media, state.get("own_user") or self.session.user_id,
                           state.get("room_name") or room_dir.name, self.tz, state.get("members"))
        atomic_write(room_dir / "chat.html", [html])
        state["total_media"] = len(media)
        state["render_version"] = RENDER_VERSION

    def exporting(self, name: str) -> bool:
        return self.lock.locked() and self._room_lock(name).locked()

    async def delete(self, name: str) -> bool:
        if self.exporting(name):
            raise Busy()
        async with self._room_lock(name):
            return await asyncio.to_thread(self.storage.delete, name)

    async def ensure_current(self, name: str) -> Path:
        """Path of chat.html. Views from older versions are rebuilt from the stored events."""
        room_dir = self.storage.room_dir(name)
        page = room_dir / "chat.html"
        if not page.exists():
            raise FileNotFoundError(name)
        if self.storage.load_state(room_dir).get("render_version") == RENDER_VERSION:
            return page
        if self.exporting(name):
            raise Busy()
        async with self._room_lock(name):
            state = self.storage.load_state(room_dir)
            if state.get("render_version") != RENDER_VERSION:
                await asyncio.to_thread(self._rebuild, room_dir, state)
        return page

    def _rebuild(self, room_dir: Path, state: dict) -> None:
        if not (room_dir / "events.jsonl").exists():
            raise CorruptExport("Zu diesem Export fehlen die gespeicherten Nachrichten")
        if not state.get("own_user") or not state.get("members"):
            owner, names = _legacy_people(room_dir / "chat.html")
            state["own_user"] = state.get("own_user") or owner or self.session.user_id
            state["members"] = state.get("members") or names
        self._write_html(room_dir, self.storage.load_events(room_dir), state)
        if not state["own_user"]:
            del state["render_version"]  # try again once the account is known
        self.storage.save_state(room_dir, state)


def _legacy_people(page: Path) -> tuple[str, dict[str, str]]:
    """Own user id and display names from a page written by version 1."""
    owner, names = "", {}
    _, found, rest = page.read_text(encoding="utf-8").partition("var D = ")
    if found:
        try:
            for m in json.JSONDecoder().raw_decode(rest)[0]["messages"]:
                if m.get("t") == "msg":
                    names[m["s"]] = m["n"]
                    if m["o"]:
                        owner = m["s"]
        except (ValueError, KeyError, TypeError, AttributeError):
            logger.warning("Alte Ansicht ist nicht lesbar, Namen kommen aus den Ereignissen")
    return owner, names


def _is_locked(event: dict) -> bool:
    return event.get("type") == "m.room.encrypted" and bool(event.get("content"))  # empty: deleted message


def _timestamp(event: dict) -> int:
    ts = event.get("origin_server_ts")
    return ts if isinstance(ts, int) else 0


def _write_file(path: Path, data: bytes) -> None:
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    part.replace(path)
