"""Automatic exports inside the app, set up in the web interface."""

import asyncio
import json
import logging
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Callable

from app.jobs import Jobs
from app.storage import atomic_write

logger = logging.getLogger(__name__)

EVERY = ("day", "week", "month", "quarter", "halfyear")
MONTH_STEPS = {"month": 1, "quarter": 3, "halfyear": 6}
CHECK_SECONDS = 30
PATIENCE = 6 * 3600  # keep trying that long when the Matrix server does not answer


def parse_time(value) -> tuple[int, int] | None:
    try:
        moment = datetime.strptime(value, "%H:%M")
    except (TypeError, ValueError):
        return None
    return moment.hour, moment.minute


def _slot(now: datetime, every: str, at: str, offset: int) -> datetime:
    """Start of the period around now, moved by offset periods: daily, Mondays, or the 1st of the month."""
    hour, minute = parse_time(at)
    day = now.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    if every == "day":
        return day + timedelta(days=offset)
    if every == "week":
        return day + timedelta(days=7 * offset - day.weekday())
    step = MONTH_STEPS[every]
    months = day.year * 12 + (day.month - 1) // step * step + offset * step
    return day.replace(year=months // 12, month=months % 12 + 1, day=1)


def last_slot(now: datetime, every: str, at: str) -> datetime:
    slot = _slot(now, every, at, 0)
    return slot if slot <= now else _slot(now, every, at, -1)


def next_slot(now: datetime, every: str, at: str) -> datetime:
    slot = _slot(now, every, at, 0)
    return slot if slot > now else _slot(now, every, at, 1)


class Scheduler:
    def __init__(self, path: Path, tz: tzinfo, jobs: Jobs, settings: Callable[[], dict],
                 room_ids: Callable[[], list[str]], status):
        self.path, self.tz, self.jobs = path, tz, jobs
        self.settings, self.room_ids, self.status = settings, room_ids, status
        self._task: asyncio.Task | None = None

    def _now(self) -> datetime:
        return datetime.now(self.tz)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _save(self, **changes) -> None:
        atomic_write(self.path, [json.dumps(self._load() | changes, ensure_ascii=False, indent=2)])

    def changed(self) -> None:
        """New settings count from now on, a date in the past is not made up for."""
        self._save(handled=self._now().timestamp())

    def info(self) -> dict:
        plan = self.settings()
        return {"next": next_slot(self._now(), plan["every"], plan["time"]).isoformat() if plan["on"] else None,
                "last": self._load().get("last")}

    def start(self) -> None:
        if started := self._load().get("running"):  # the app stopped during the last run
            self._result(False, "Der Export wurde unterbrochen", started)
            self.jobs.note("Die App wurde während des automatischen Exports beendet")
        self._task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                logger.exception("Automatischer Export fehlgeschlagen")
            await asyncio.sleep(CHECK_SECONDS)

    async def check(self) -> None:
        plan = self.settings()
        if not plan["on"]:
            return
        now = self._now()
        due = last_slot(now, plan["every"], plan["time"]).timestamp()
        handled = self._load().get("handled")
        if not isinstance(handled, (int, float)):
            return self.changed()
        if due <= handled:
            return
        status = (await self.status())["status"]
        if status == "unreachable" and now.timestamp() - max(due, handled) < PATIENCE:
            return  # next check tries again
        # Noted before the start: a crash must not lead to an endless loop
        self._save(handled=now.timestamp())
        problem = {"none": "Nicht mit Matrix verbunden", "expired": "Die Matrix-Anmeldung ist abgelaufen",
                   "unreachable": "Der Matrix-Server war nicht erreichbar"}.get(status)
        rooms = [] if problem else await asyncio.to_thread(self.room_ids)
        if problem or not rooms:
            problem = problem or "Es gibt noch keine gesicherten Chats"
            self.jobs.note(problem)
            return self._result(False, problem)
        self._save(running=now.isoformat(timespec="seconds"))
        logger.info("Automatischer Export von %d Chats", len(rooms))
        self.jobs.start(rooms, "auto")
        results = await self.jobs.wait(rooms)
        bad = [job for job in results if job["state"] != "done" or job["attention"]]
        if len(results) < len(rooms) or bad:
            names = ", ".join(str(job.get("room_name") or job["room_id"]) for job in bad)
            self._result(False, f"{len(rooms) - len(bad)} von {len(rooms)} Chats ohne Probleme gesichert. "
                                f"Bitte prüfen: {names or 'gelöschte Chats'}")
        else:
            new = sum(job["new"] for job in results)
            self._result(True, f"{len(rooms)} Chats gesichert, {new} neue Ereignisse")

    def _result(self, ok: bool, text: str, moment: str = "") -> None:
        if not ok:
            logger.warning("Automatischer Export: %s", text)
        self._save(running=None, last={"time": moment or self._now().isoformat(timespec="seconds"), "ok": ok, "text": text})
