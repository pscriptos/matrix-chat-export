import asyncio

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from tests.conftest import ROOM
from tests.fake_matrix import image_event, text_event


@pytest.fixture
async def web(tmp_path, matrix):
    app = create_app(Settings(data=tmp_path, app_password="richtig"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
            client.app = app
            yield client


@pytest.fixture
async def user(web):
    assert (await web.post("/api/login", json={"password": "richtig"})).status_code == 200
    return web


async def finished(client):
    for _ in range(200):
        jobs = (await client.get("/api/jobs")).json()
        if all(j["state"] not in ("waiting", "running") for j in jobs):
            return jobs
        await asyncio.sleep(0.02)
    raise AssertionError(jobs)


async def connect(client, matrix):
    r = await client.post("/api/connect", json={"method": "token", "homeserver": matrix.url, "token": "tok"})
    assert r.status_code == 200


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/jobs"), ("GET", "/api/log"), ("GET", "/api/news"), ("GET", "/api/preferences"), ("POST", "/api/preferences"),
    ("POST", "/api/export/cancel"), ("POST", "/api/forget-backup"),
    ("GET", "/api/session"), ("GET", "/api/rooms/stream"), ("GET", "/api/exports"),
    ("POST", "/api/export"), ("POST", "/api/connect"), ("POST", "/api/import-keys"), ("POST", "/api/restore-backup"),
    ("DELETE", "/api/exports/x"), ("GET", "/api/exports/x/zip"), ("GET", "/exports/x/chat.html"),
    ("GET", "/api/sso/callback"), ("GET", "/exports/x/media/y"), ("GET", "/%61pi/exports"),
])
async def test_everything_needs_login(web, method, path):
    assert (await web.request(method, path)).status_code == 401


async def test_start_page_redirects_to_login(web):
    r = await web.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert (await web.get("/login")).status_code == 200
    assert (await web.get("/health")).json() == {"ok": True}
    assert (await web.get("/openapi.json")).status_code != 200


async def test_login_cookie(web):
    r = await web.post("/api/login", json={"password": "richtig"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert (await web.get("/api/session")).json()["status"] == "none"


async def test_forged_and_logged_out_cookies(web, tmp_path):
    web.cookies.set("mce_session", "9999999999.abc")
    assert (await web.get("/api/session")).status_code == 401


async def test_cookie_expires(user, monkeypatch):
    import app.auth
    now = app.auth.time.time()
    monkeypatch.setattr(app.auth.time, "time", lambda: now + 31 * 24 * 3600)
    assert (await user.get("/api/exports")).status_code == 401


async def test_cookie_invalid_after_password_change(user, tmp_path):
    other = create_app(Settings(data=tmp_path, app_password="neu"))
    value = user.cookies["mce_session"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other), base_url="http://app",
                                 cookies={"mce_session": value}) as c:
        assert (await c.get("/api/exports")).status_code == 401


async def test_brute_force_is_slowed_down(web):
    for _ in range(5):
        assert (await web.post("/api/login", json={"password": "x"})).status_code == 401
    assert (await web.post("/api/login", json={"password": "richtig"})).status_code == 429


async def test_foreign_origin_is_rejected(user):
    r = await user.post("/api/disconnect", headers={"Origin": "http://boese.example"})
    assert r.status_code == 403
    assert (await user.post("/api/disconnect", headers={"Origin": "http://app"})).status_code == 200


async def test_delete_cannot_leave_export_folder(user, tmp_path):
    (tmp_path / "store" / "wichtig").write_text("x")
    for path in ("/api/exports/%2e%2e", "/api/exports/%2E%2E", "/api/exports/..%5cstore"):
        assert (await user.delete(path)).status_code in (400, 404, 405)
    assert (tmp_path / "store" / "wichtig").exists() and (tmp_path / "exports").exists()


async def test_full_run_over_http(user, matrix):
    matrix.media["bild1"] = b"png"
    matrix.rooms[ROOM] = [text_event(1), image_event(2, "bild1")]
    r = await user.post("/api/connect", json={"method": "token", "homeserver": matrix.url, "token": "tok"})
    assert r.status_code == 200 and r.json()["status"] == "connected"
    assert (await user.post("/api/export", json={"room_ids": [ROOM]})).json() == {"started": [ROOM]}
    [job] = await finished(user)
    assert job["state"] == "done" and job["new"] == 2 and job["room_name"] == "Testraum"

    page = await user.get("/exports/raum_example_org/chat.html")
    csp = page.headers["content-security-policy"]
    assert "Nachricht 1" in page.text and "default-src 'none'" in csp and "'sha256-" in csp
    assert "script-src 'unsafe-inline'" not in csp
    img = await user.get("/exports/raum_example_org/media/bild1.png")
    assert img.content == b"png" and img.headers["x-content-type-options"] == "nosniff"
    for path in ("events.jsonl", ".state.json", "media/..%2fevents.jsonl", "media/..%5cevents.jsonl"):
        assert (await user.get(f"/exports/raum_example_org/{path}")).status_code == 404
    assert (await user.get("/api/exports/raum_example_org/zip")).content[:2] == b"PK"
    assert (await user.delete("/api/exports/raum_example_org")).status_code == 200
    assert (await user.get("/api/exports")).json() == [] and (await user.get("/api/jobs")).json() == []


async def test_non_media_files_are_downloaded_not_shown(user, tmp_path):
    d = tmp_path / "exports" / "r" / "media"
    d.mkdir(parents=True)
    (d / "abc").write_text("<script>alert(1)</script>")
    r = await user.get("/exports/r/media/abc")
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["content-type"] == "application/octet-stream"


async def test_expired_session_is_reported(user, matrix):
    await user.post("/api/connect", json={"method": "token", "homeserver": matrix.url, "token": "tok"})
    matrix.tokens.clear()
    r = await user.get("/api/rooms/stream")
    assert "abgelaufen" in r.text and '"done"' not in r.text
    assert (await user.get("/api/session")).json()["status"] == "expired"


@pytest.mark.parametrize("body", [b"kein json", b"[]", b"{}", b'{"homeserver": 5}'])
async def test_bad_input_is_no_server_error(user, body):
    for path in ("/api/connect", "/api/restore-backup", "/api/export", "/api/login", "/api/sso/start",
                 "/api/preferences", "/api/export/cancel"):
        assert (await user.post(path, content=body)).status_code < 500


async def test_key_import_over_http(user, matrix, key_export, tmp_path):
    await user.post("/api/connect", json={"method": "token", "homeserver": matrix.url, "token": "tok"})
    content = key_export[1].read_bytes()

    async def upload(files, **data):
        return await user.post("/api/import-keys", files=files, data=data)

    keys = {"file": ("element-keys.txt", content, "text/plain")}
    for r in (await upload(keys, passphrase=""), await upload(keys)):
        assert r.status_code == 400 and "Passphrase" in r.json()["detail"]
    r = await upload(keys, passphrase="falsch")
    assert r.status_code == 400 and "Passphrase" in r.json()["detail"]
    r = await upload({"other": ("x", b"x")}, passphrase="passwort")
    assert r.status_code == 400 and isinstance(r.json()["detail"], str)
    r = await upload(keys, passphrase="passwort")
    assert r.status_code == 200 and r.json()["imported"] == 1
    assert list((tmp_path / "store").glob("imported_keys*")) == []


async def test_queue_shows_every_chat_and_can_be_cancelled(user, matrix):
    await connect(user, matrix)
    other = "!zwei:example.org"
    matrix.rooms[ROOM] = [text_event(n) for n in range(300)]
    matrix.rooms[other] = [text_event(1)]
    await user.post("/api/export", json={"room_ids": [ROOM, other, ROOM]})
    jobs = {j["room_id"]: j for j in (await user.get("/api/jobs")).json()}
    assert set(jobs) == {ROOM, other} and jobs[other]["state"] == "waiting"
    assert (await user.post("/api/export", json={"room_ids": [other]})).json() == {"started": []}
    assert (await user.post("/api/disconnect")).status_code == 409
    await user.post("/api/export/cancel", json={"room_id": ROOM})
    jobs = {j["room_id"]: j["state"] for j in await finished(user)}
    assert jobs == {ROOM: "cancelled", other: "done"}
    assert [e["room_id"] for e in (await user.get("/api/exports")).json()] == [other]


async def test_log_keeps_every_message(user, matrix, tmp_path):
    await connect(user, matrix)
    other = "!zwei:example.org"
    matrix.rooms[ROOM] = [text_event(n) for n in range(60)] + [image_event(100, "fehlt")]
    matrix.rooms[other] = [text_event(1)]
    await user.post("/api/export", json={"room_ids": [ROOM, other]})
    running = (await user.get("/api/log?running=true")).json()
    assert {run["room_id"] for run in running} == {ROOM, other} and all(run["finished"] is None for run in running)
    await finished(user)
    assert (await user.get("/api/log?running=true")).json() == []
    runs = {run["room_id"]: run for run in (await user.get("/api/log")).json()}
    run = runs[ROOM]
    assert len(runs) == 2 and run["name"] == "Testraum" and run["state"] == "done" and run["origin"] == "web"
    texts = [line["text"] for line in run["lines"]]
    assert texts[0].startswith("Starte") and texts[-1].startswith("Fertig") and any("auf dem Server nicht mehr" in t for t in texts)
    assert sum("Ereignisse geladen" in t for t in texts) == 1  # a counter, not one line per page
    # A deleted chat leaves no trace in the log
    await user.delete("/api/exports/raum_example_org")
    assert [run["room_id"] for run in (await user.get("/api/log")).json()] == [other]


async def test_log_lines_do_not_share_a_class_with_the_progress_bar(user):
    page = (await user.get("/")).text
    assert '"line-" + line.kind' in page and ".progress { position: absolute" in page


async def test_damaged_log_is_no_problem(user, tmp_path):
    for content in ("kaputt", "{}", '["x", 1]'):
        (tmp_path / "store" / "export_log.json").write_text(content)
        assert (await user.get("/api/log")).json() == []


def test_log_is_limited(tmp_path):
    from app.exportlog import KEEP, ExportLog
    log = ExportLog(tmp_path / "log.json")
    for n in range(KEEP + 5):
        log.add({"n": n})
    assert len(log.load()) == KEEP and log.load()[0] == {"n": KEEP + 4}


@pytest.mark.parametrize("body", [{}, {"room_ids": []}, {"room_ids": "!a:b"}, {"room_ids": ["raum_ordner"]}])
async def test_export_needs_room_ids(user, matrix, body):
    await connect(user, matrix)
    assert (await user.post("/api/export", json=body)).status_code == 400


async def test_overview_and_news(user, matrix):
    await connect(user, matrix)
    matrix.media["da"] = b"png"
    matrix.rooms[ROOM] = [text_event(1), image_event(2, "da"), image_event(3, "weg")]
    await user.post("/api/export", json={"room_ids": [ROOM]})
    await finished(user)
    [chat] = (await user.get("/api/exports")).json()
    assert chat["months"] == {"2023-11": [3, 1, 1]} and chat["messages"] == 3 and chat["missing_media"] == 1
    assert (await user.get("/api/news")).json() == {ROOM: {"new": 0, "more": False}}

    reaction = text_event(4) | {"type": "m.reaction"}
    matrix.rooms[ROOM] += [reaction, text_event(5), text_event(6)]
    assert (await user.get("/api/news")).json() == {ROOM: {"new": 2, "more": False}}
    matrix.rooms[ROOM] += [text_event(n) for n in range(10, 30)]
    assert (await user.get("/api/news")).json()[ROOM]["more"] is True
    await user.post("/api/export", json={"room_ids": [ROOM]})
    await finished(user)
    assert (await user.get("/api/news")).json()[ROOM]["new"] == 0  # the cache notices the export
    assert (await user.get("/api/exports")).json()[0]["messages"] == 25


async def test_damaged_export_does_not_hide_the_others(user, matrix, tmp_path):
    await connect(user, matrix)
    d = tmp_path / "exports" / "kaputt"
    (d / "media").mkdir(parents=True)
    (d / "chat.html").write_text("x")
    (d / "events.jsonl").write_text("{kaputt")
    matrix.rooms[ROOM] = [text_event(1)]
    await user.post("/api/export", json={"room_ids": [ROOM]})
    await finished(user)
    exports = {e["dir_name"]: e for e in (await user.get("/api/exports")).json()}
    assert "beschädigt" in exports["kaputt"]["error"] and exports["raum_example_org"]["messages"] == 1


async def test_room_list_is_cached(user, matrix):
    await connect(user, matrix)
    first = (await user.get("/api/rooms/stream")).text
    calls = matrix.count("/state")
    assert (await user.get("/api/rooms/stream")).text == first and matrix.count("/state") == calls
    await user.get("/api/rooms/stream?refresh=true")
    assert matrix.count("/state") > calls


async def test_preferences(user):
    assert (await user.get("/api/preferences")).json()["media_days"] == 0
    await user.post("/api/preferences", json={"media_days": 365})
    await user.post("/api/preferences", json={"favorites": [ROOM, 5]})
    data = (await user.post("/api/preferences", json={"media_days": -1, "disk_free": 1, "x": 1})).json()
    assert data["favorites"] == [ROOM] and data["media_days"] == 0 and data["disk_free"] > 1 and "x" not in data


async def test_page_scripts_are_pinned_by_hash(user):
    for path in ("/", "/login"):
        r = await user.get(path)
        csp = r.headers["content-security-policy"]
        assert "script-src 'sha256-" in csp and "unsafe-inline" not in csp.split("style-src")[0]
        assert r.text.count("<script") == 1


async def test_automatic_export_runs_in_the_app(user, matrix, tmp_path, monkeypatch):
    import json, time
    from app import schedule
    await connect(user, matrix)
    matrix.rooms[ROOM] = [text_event(1)]
    await user.post("/api/export", json={"room_ids": [ROOM]})
    await finished(user)
    data = (await user.post("/api/preferences", json={"schedule": {"on": True, "every": "day", "time": "00:00"}})).json()
    assert data["auto"]["next"] and data["auto"]["last"] is None
    file = tmp_path / "store" / "schedule.json"
    matrix.rooms[ROOM].append(text_event(2))
    file.write_text(json.dumps({"handled": time.time() - 3 * 86400}))
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 0.02)
    async with user.app.router.lifespan_context(user.app):  # like a restart after a missed run
        for _ in range(200):
            last = (await user.get("/api/preferences")).json()["auto"]["last"]
            if last and last["ok"]:
                break
            await asyncio.sleep(0.02)
        assert last["ok"] and "1 neue" in last["text"]
        assert [run["origin"] for run in (await user.get("/api/log")).json()] == ["auto", "web"]


async def test_wrong_schedule_falls_back(user):
    data = (await user.post("/api/preferences", json={"schedule": {"on": "ja", "every": "x", "time": "25:00"}})).json()
    assert data["schedule"] == {"on": False, "every": "month", "time": "03:15"} and data["cli"] is False
