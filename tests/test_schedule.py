import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.schedule import Scheduler, last_slot, next_slot

TZ = ZoneInfo("Europe/Berlin")


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


@pytest.mark.parametrize("every,now,last,following", [
    ("day", "2026-12-26T03:14", "2026-12-25T03:15", "2026-12-26T03:15"),
    ("day", "2026-12-26T03:15", "2026-12-26T03:15", "2026-12-27T03:15"),
    ("week", "2026-12-26T12:00", "2026-12-21T03:15", "2026-12-28T03:15"),
    ("month", "2026-12-26T12:00", "2026-12-01T03:15", "2027-01-01T03:15"),
    ("month", "2027-01-01T01:00", "2026-12-01T03:15", "2027-01-01T03:15"),
    ("quarter", "2026-12-26T12:00", "2026-10-01T03:15", "2027-01-01T03:15"),
    ("halfyear", "2026-07-01T01:00", "2026-01-01T03:15", "2026-07-01T03:15"),
])
def test_slots(every, now, last, following):
    assert last_slot(at(now), every, "03:15") == at(last)
    assert next_slot(at(now), every, "03:15") == at(following)


class FakeJobs:
    def __init__(self):
        self.started, self.state, self.attention, self.notes = [], "done", False, []

    def note(self, message):
        self.notes.append(message)

    def start(self, rooms, origin):
        assert origin == "auto"
        self.started.append(rooms)

    async def wait(self, rooms):
        return [{"room_id": r, "room_name": "Lena", "state": self.state, "attention": self.attention, "new": 2} for r in rooms]


@pytest.fixture
def auto(tmp_path):
    jobs, plan = FakeJobs(), {"on": True, "every": "day", "time": "03:15"}
    session = {"status": "connected"}

    async def status():
        return session

    s = Scheduler(tmp_path / "schedule.json", TZ, jobs, lambda: plan, lambda: ["!a:x"], status)
    s.clock = at("2026-12-26T12:00")
    s._now = lambda: s.clock
    s.jobs_fake, s.plan, s.session = jobs, plan, session
    s._save(handled=s.clock.timestamp())
    return s


async def test_runs_once_per_slot(auto):
    await auto.check()
    assert auto.jobs_fake.started == []
    auto.clock = at("2026-12-27T03:15")
    await auto.check()
    await auto.check()
    assert auto.jobs_fake.started == [["!a:x"]]
    assert auto.info()["last"]["ok"] and "2 neue" in auto.info()["last"]["text"]


async def test_missed_run_is_made_up_once(auto):
    auto.clock = at("2026-12-30T10:00")
    await auto.check()
    await auto.check()
    assert len(auto.jobs_fake.started) == 1


async def test_switched_off_or_new_does_not_run(auto):
    auto.clock = at("2026-12-30T10:00")
    auto.plan["on"] = False
    await auto.check()
    assert auto.info()["next"] is None
    auto.plan["on"] = True
    auto.path.unlink()  # first start: nothing to make up for
    await auto.check()
    await auto.check()
    assert auto.jobs_fake.started == []


async def test_problems_are_reported(auto):
    auto.clock = at("2026-12-27T03:15")
    auto.jobs_fake.attention = True
    await auto.check()
    last = auto.info()["last"]
    assert not last["ok"] and "Lena" in last["text"]
    auto.clock, auto.session["status"] = at("2026-12-28T03:15"), "expired"
    await auto.check()
    assert "abgelaufen" in auto.info()["last"]["text"] and len(auto.jobs_fake.started) == 1
    assert len(auto.jobs_fake.notes) == 1 and "abgelaufen" in auto.jobs_fake.notes[0]


async def test_unreachable_server_is_tried_again(auto):
    auto.clock, auto.session["status"] = at("2026-12-27T03:15"), "unreachable"
    await auto.check()
    assert auto.info()["last"] is None
    auto.clock, auto.session["status"] = at("2026-12-27T03:30"), "connected"
    await auto.check()
    assert auto.info()["last"]["ok"]
    auto.clock, auto.session["status"] = at("2026-12-28T10:00"), "unreachable"
    await auto.check()
    assert "nicht erreichbar" in auto.info()["last"]["text"]


async def test_running_export_is_no_problem_but_a_crash_is(auto):
    auto._save(last={"ok": True, "text": "alt", "time": "x"})
    auto.clock = at("2026-12-27T03:15")
    seen, wait = [], auto.jobs_fake.wait

    async def watch(rooms):
        seen.append((auto.info()["last"]["ok"], auto._load()["running"]))
        return await wait(rooms)

    auto.jobs_fake.wait = watch
    await auto.check()
    assert seen[0][0] is True and seen[0][1]
    assert auto.info()["last"]["ok"] and auto._load()["running"] is None
    auto._save(running="2026-12-28T03:15:00+01:00")
    auto.start()
    await auto.close()
    assert "unterbrochen" in auto.info()["last"]["text"] and auto.info()["last"]["time"].startswith("2026-12-28")
