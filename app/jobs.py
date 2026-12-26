"""Export queue. Web interface and command line use the same one."""

import asyncio
import time

from app.exporter import Exporter

ACTIVE = ("waiting", "running")


class Jobs:
    def __init__(self, exporter: Exporter):
        self.exporter = exporter
        self._jobs: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._stops: dict[str, asyncio.Event] = {}

    def active(self, room_id: str | None = None) -> bool:
        jobs = self._jobs.values() if room_id is None else [self._jobs.get(room_id, {})]
        return any(job.get("state") in ACTIVE for job in jobs)

    def start(self, room_ids: list[str]) -> list[str]:
        """Queue rooms. Rooms that are already queued stay as they are."""
        started = [r for r in dict.fromkeys(room_ids) if not self.active(r)]
        for room_id in started:
            job = self._jobs[room_id] = {
                "room_id": room_id, "state": "waiting", "message": "Wartet", "progress": 0,
                "new": 0, "warnings": [], "attention": False, "finished": None}
            stop = self._stops[room_id] = asyncio.Event()
            self._tasks[room_id] = asyncio.create_task(self._run(room_id, job, stop))
        return started

    async def _run(self, room_id: str, job: dict, stop: asyncio.Event) -> None:
        try:
            async for entry in self.exporter.export(room_id, stop):
                kind = entry["type"]
                if kind == "warning":
                    job["warnings"].append(entry["message"])
                    job["attention"] = job["attention"] or entry.get("attention", False)
                job["message"] = entry["message"]
                job["progress"] = max(job["progress"], entry["progress"])
                job |= {k: entry[k] for k in ("new", "room_name") if k in entry}
                if kind in ("done", "error", "cancelled"):
                    job |= {"state": kind, "finished": time.time()}
                elif entry["progress"]:
                    job["state"] = "running"
        finally:
            if job["state"] in ACTIVE:
                job |= {"state": "error", "message": "Der Export wurde unterbrochen", "finished": time.time()}

    async def wait(self, room_ids: list[str]) -> list[dict]:
        """Results of the given rooms, as soon as all of them are finished."""
        await asyncio.gather(*(self._tasks[r] for r in room_ids if r in self._tasks), return_exceptions=True)
        return [self._jobs[r] for r in room_ids if r in self._jobs]

    def cancel(self, room_id: str | None = None) -> None:
        """Ends exports at the next safe point, nothing is left half written."""
        for rid, stop in self._stops.items():
            if room_id in (None, rid):
                stop.set()

    def forget(self, export_name: str) -> None:
        """Drop the result of a deleted export."""
        for room_id in list(self._jobs):
            if self.exporter.storage.name_for_room(room_id) == export_name and not self.active(room_id):
                for entries in (self._jobs, self._tasks, self._stops):
                    del entries[room_id]

    def snapshot(self) -> list[dict]:
        return list(self._jobs.values())

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
