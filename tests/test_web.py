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


@pytest.mark.parametrize("method,path", [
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
    assert (await user.post("/api/export", json={"room_id": ROOM})).status_code == 200
    r = await user.get(f"/api/export/progress/{ROOM}")
    assert '"done"' in r.text and "stream_end" in r.text

    page = await user.get("/exports/raum_example_org/chat.html")
    csp = page.headers["content-security-policy"]
    assert "Nachricht 1" in page.text and "default-src 'none'" in csp and "'sha256-" in csp
    assert "script-src 'unsafe-inline'" not in csp
    img = await user.get("/exports/raum_example_org/media/bild1.png")
    assert img.content == b"png" and img.headers["x-content-type-options"] == "nosniff"
    for path in ("events.jsonl", ".state.json", "media/..%2fevents.jsonl", "media/..%5cevents.jsonl"):
        assert (await user.get(f"/exports/raum_example_org/{path}")).status_code == 404
    assert (await user.get("/api/exports/raum_example_org/zip")).content[:2] == b"PK"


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


async def test_progress_of_unknown_room(user):
    assert (await user.get("/api/export/progress/!x:y")).status_code == 404


@pytest.mark.parametrize("body", [b"kein json", b"[]", b"{}", b'{"homeserver": 5}'])
async def test_bad_input_is_no_server_error(user, body):
    for path in ("/api/connect", "/api/restore-backup", "/api/export", "/api/login", "/api/sso/start"):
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
