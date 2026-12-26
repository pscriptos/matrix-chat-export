import asyncio
import json
from zoneinfo import ZoneInfo

import pytest

from app.exporter import Busy, Exporter
from app.storage import Storage
from tests.conftest import ROOM
from tests.fake_matrix import image_event, text_event

NAME = "raum_example_org"


@pytest.fixture
def exporter(tmp_path, connected):
    return Exporter(Storage(tmp_path / "exports"), connected, ZoneInfo("Europe/Berlin"))


async def run(exporter):
    return [e async for e in exporter.export(ROOM)]


def ids(exporter):
    return [e["event_id"] for e in exporter.storage.load_events(exporter.storage.room_dir(NAME))]


def state(exporter):
    return exporter.storage.load_state(exporter.storage.room_dir(NAME))


async def test_full_then_fast_update(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(95)]
    assert (await run(exporter))[-1]["type"] == "done"
    assert ids(exporter) == [f"${n}" for n in range(95)]
    assert state(exporter)["history_complete"] is True
    assert matrix.count("/messages") == 10

    matrix.requests.clear()
    matrix.rooms[ROOM] += [text_event(n) for n in range(95, 98)]
    last = (await run(exporter))[-1]
    assert last["type"] == "done" and last["new"] == 3
    assert ids(exporter) == [f"${n}" for n in range(98)]
    assert matrix.count("/messages") == 2


async def test_interrupted_first_export_is_completed_later(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(50)]
    matrix.fail_from_page = 2
    last = (await run(exporter))[-1]
    assert last["type"] == "error" and "unvollständig" in last["message"]
    assert len(ids(exporter)) == 20 and state(exporter)["history_complete"] is False
    matrix.fail_from_page = None
    await run(exporter)
    assert len(ids(exporter)) == 50 and state(exporter)["history_complete"] is True


async def test_interrupted_update_leaves_no_gap(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(20)]
    await run(exporter)
    matrix.rooms[ROOM] += [text_event(n) for n in range(20, 70)]
    matrix.fail_from_page = 2
    await run(exporter)
    matrix.fail_from_page = None
    await run(exporter)
    assert ids(exporter) == [f"${n}" for n in range(70)]


async def test_token_expires_during_export(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(50)]
    matrix.expire_from_page = 3
    last = (await run(exporter))[-1]
    assert last["type"] == "error" and "abgelaufen" in last["message"]
    assert len(ids(exporter)) == 30 and state(exporter)["history_complete"] is False


async def test_old_export_without_marker_gets_one_full_run(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(50)]
    await run(exporter)
    d = exporter.storage.room_dir(NAME)
    events = exporter.storage.load_events(d)
    exporter.storage.save_events(d, events[:10] + events[20:])
    old = state(exporter)
    del old["history_complete"]
    exporter.storage.save_state(d, old)
    await run(exporter)
    assert len(ids(exporter)) == 50


async def test_events_purged_on_server_stay_in_export(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(30)]
    await run(exporter)
    matrix.rooms[ROOM] = [text_event(n) for n in range(25, 35)]
    await run(exporter)
    assert len(ids(exporter)) == 35


async def test_empty_page_with_token_does_not_stop(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(15)]
    matrix.empty_first_page = True
    await run(exporter)
    assert len(ids(exporter)) == 15


async def test_encrypted_events_are_retried_after_key_import(exporter, matrix, key_export):
    encrypt, path = key_export
    matrix.rooms[ROOM] = [encrypt(text_event(1, "geheimer Text"))]
    await run(exporter)
    d = exporter.storage.room_dir(NAME)
    assert exporter.storage.load_events(d)[0]["type"] == "m.room.encrypted"
    await exporter.session.import_keys(path, "passwort")
    await run(exporter)
    [event] = exporter.storage.load_events(d)
    assert event["content"]["body"] == "geheimer Text" and event["event_id"] == "$1"
    assert "geheimer Text" in (d / "chat.html").read_text(encoding="utf-8")


async def test_media_downloaded_once_and_purged_media_not_requested_again(exporter, matrix):
    matrix.media["bild1"] = b"png"
    matrix.rooms[ROOM] = [image_event(1, "bild1"), image_event(2, "weg")]
    await run(exporter)
    d = exporter.storage.room_dir(NAME)
    assert (d / "media" / "bild1.png").read_bytes() == b"png"
    matrix.requests.clear()
    await run(exporter)
    assert matrix.count("/media/") == 0


async def test_forbidden_room_creates_nothing(exporter):
    out = [e async for e in exporter.export("!fremd:example.org")]
    assert out[-1]["type"] == "error"
    assert list(exporter.storage.root.iterdir()) == []


async def test_corrupt_export_is_not_overwritten(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(1)]
    await run(exporter)
    f = exporter.storage.room_dir(NAME) / "events.jsonl"
    f.write_text("{kaputt\n", encoding="utf-8")
    assert (await run(exporter))[-1]["type"] == "error"
    assert f.read_text(encoding="utf-8") == "{kaputt\n"


async def test_old_html_is_rebuilt_without_matrix(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(1, "Hallo Archiv")]
    await run(exporter)
    d = exporter.storage.room_dir(NAME)
    exporter.storage.save_state(d, {"room_id": ROOM, "room_name": "Alt"})
    (d / "chat.html").write_text("alt", encoding="utf-8")
    await matrix.server.close()
    await exporter.ensure_current(NAME)
    html = (d / "chat.html").read_text(encoding="utf-8")
    assert "Hallo Archiv" in html and '"Alt"' in html


async def test_legacy_view_keeps_own_side_and_names_without_session(tmp_path, session):
    storage = Storage(tmp_path / "exports")
    d = storage.create("alt")
    mine = text_event(1, "Von mir")
    mine["sender"] = "@ich:example.org"
    storage.save_events(d, [mine, text_event(2, "Von Anna")])
    storage.save_state(d, {"room_id": ROOM, "room_name": "Alt"})
    data = {"roomName": "Alt", "messages": [
        {"t": "date", "text": "x"},
        {"t": "msg", "s": "@ich:example.org", "n": "Ich selbst", "o": True, "b": "x"},
        {"t": "msg", "s": "@anna:example.org", "n": "Anna Muster", "o": False, "b": ""}]}
    (d / "chat.html").write_text("<script>\nvar D = " + json.dumps(data) + ";\n\nvar CHUNK = 200;</script>",
                                 encoding="utf-8")
    await Exporter(storage, session, ZoneInfo("Europe/Berlin")).ensure_current("alt")
    html = (d / "chat.html").read_text(encoding="utf-8")
    new = json.loads(html.split('id="data">')[1].split("</script>")[0])
    msgs = [m for m in new["messages"] if m["t"] == "msg"]
    assert [(m["n"], m["o"]) for m in msgs] == [("Ich selbst", True), ("Anna Muster", False)]
    assert storage.load_state(d)["own_user"] == "@ich:example.org"


async def test_unknown_owner_is_not_marked_as_final(tmp_path, session):
    storage = Storage(tmp_path / "exports")
    d = storage.create("alt")
    storage.save_events(d, [text_event(1)])
    (d / "chat.html").write_text("ohne Daten", encoding="utf-8")
    await Exporter(storage, session, ZoneInfo("Europe/Berlin")).ensure_current("alt")
    assert "render_version" not in storage.load_state(d)


async def test_running_export_does_not_block_other_views(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(n) for n in range(5)]
    await run(exporter)
    other = exporter.storage.create("andere")
    exporter.storage.save_events(other, [text_event(1, "Andere")])
    (other / "chat.html").write_text("alt", encoding="utf-8")
    stale = state(exporter) | {"render_version": 1}
    exporter.storage.save_state(exporter.storage.room_dir(NAME), stale)

    running = exporter.export(ROOM)
    await anext(running)
    await asyncio.wait_for(exporter.ensure_current("andere"), 2)
    with pytest.raises(Busy):
        await asyncio.wait_for(exporter.ensure_current(NAME), 2)
    with pytest.raises(Busy):
        await exporter.delete(NAME)
    async for _ in running:
        pass
    await exporter.ensure_current(NAME)


async def test_archive_keeps_what_the_retention_policy_removed(exporter, matrix):
    """An export of version 1 is continued after the server deleted old messages and media."""
    matrix.media |= {"alt": b"alt", "neu": b"neu"}
    matrix.rooms[ROOM] = [text_event(1, "Ein Jahr alt"), image_event(2, "alt"), text_event(3, "Inhalt")]
    await run(exporter)
    d = exporter.storage.room_dir(NAME)
    exporter.storage.save_state(d, {"room_id": ROOM, "room_name": "Alt", "last_token": "x"})
    before = exporter.storage.load_events(d)

    del matrix.media["alt"]
    emptied = text_event(3) | {"content": {}, "unsigned": {"redacted_because": {}}}
    matrix.rooms[ROOM] = [emptied, image_event(4, "neu")]
    for _ in range(2):
        assert (await run(exporter))[-1]["type"] == "done"
        assert exporter.storage.load_events(d)[:3] == before
        assert {p.name: p.read_bytes() for p in (d / "media").iterdir()} == {"alt.png": b"alt", "neu.png": b"neu"}
        html = (d / "chat.html").read_text(encoding="utf-8")
        assert all(x in html for x in ("Ein Jahr alt", "Inhalt", "alt.png", "neu.png"))


async def test_cancel_keeps_the_stored_export(exporter, matrix):
    matrix.rooms[ROOM] = [text_event(1)]
    await run(exporter)
    before = exporter.storage.load_events(exporter.storage.room_dir(NAME)), state(exporter)
    matrix.rooms[ROOM] += [text_event(n) for n in range(2, 60)]
    stop, log = asyncio.Event(), []
    async for entry in exporter.export(ROOM, stop):
        log.append(entry)
        stop.set()
    assert log[-1]["type"] == "cancelled"
    assert (exporter.storage.load_events(exporter.storage.room_dir(NAME)), state(exporter)) == before
    assert (await run(exporter))[-1]["type"] == "done"
    assert len(ids(exporter)) == 59


async def test_cancel_during_media_leaves_a_usable_export(exporter, matrix):
    matrix.media |= {f"b{n}": b"x" for n in range(40)}
    matrix.rooms[ROOM] = [image_event(n, f"b{n}") for n in range(40)]
    stop, log = asyncio.Event(), []
    async for entry in exporter.export(ROOM, stop):
        log.append(entry)
        if "Medien:" in entry["message"]:
            stop.set()
    assert log[-1]["type"] == "cancelled"
    media = exporter.storage.room_dir(NAME) / "media"
    assert 0 < len(list(media.iterdir())) < 40
    assert (await run(exporter))[-1]["type"] == "done"
    assert len(list(media.iterdir())) == 40


async def test_unreadable_new_messages_need_attention_only_once(exporter, matrix, key_export):
    matrix.rooms[ROOM] = [key_export[0](text_event(1))]
    assert any(e.get("attention") for e in await run(exporter))
    log = await run(exporter)
    assert not any(e.get("attention") for e in log) and any("nicht lesbar" in e["message"] for e in log)


async def test_unreachable_media_alarms_once_and_is_still_retried(exporter, matrix):
    matrix.broken_media, matrix.media = {"fremd"}, {"fremd": b"x"}
    matrix.rooms[ROOM] = [image_event(1, "fremd")]
    assert [e["message"] for e in await run(exporter) if e.get("attention")]
    calls = matrix.count("/fremd")
    log = await run(exporter)
    assert matrix.count("/fremd") == calls + 1 and not any(e.get("attention") for e in log)
    assert any("1 Medium konnte nicht geladen" in e["message"] for e in log)
    matrix.broken_media = set()
    await run(exporter)
    assert (exporter.storage.room_dir(NAME) / "media" / "fremd.png").exists()
    assert state(exporter)["failed_media"] == {}
