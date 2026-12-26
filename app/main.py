import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from app.auth import COOKIE, LIFETIME, Auth, AuthMiddleware
from app.cli import USER_AGENT
from app.config import Settings
from app.exporter import Busy, Exporter
from app.exportlog import ExportLog
from app.jobs import Jobs
from app.matrix import AuthExpired, MatrixError, MatrixSession
from app.media import sniff_type
from app.overview import Overview
from app.preferences import Preferences
from app.render import script_hash
from app.schedule import Scheduler
from app.storage import CorruptExport, InvalidName, Storage

TEMPLATES = Path(__file__).parent / "templates"
MAX_KEY_FILE = 200 * 1024 * 1024
ROOMS_TTL = 3600

PAGE_CSP = ("default-src 'none'; script-src 'sha256-{hash}'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
INLINE_TYPES = {
    ".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".weba": "audio/webm", ".aac": "audio/aac",
}


async def json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise HTTPException(400, "Ungültige Anfrage")
    return data


def required(data: dict, key: str, label: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(400, f"{label} fehlt")
    return value


def event_stream(source) -> StreamingResponse:
    async def lines():
        async for item in source:
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
    return StreamingResponse(lines(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def create_app(settings: Settings | None = None) -> FastAPI:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("nio").setLevel(logging.ERROR)  # logs every missing key otherwise
    settings = settings or Settings.from_env()
    store = settings.data / "store"
    store.mkdir(parents=True, exist_ok=True)

    storage = Storage(settings.data / "exports")
    session = MatrixSession(store)
    exporter = Exporter(storage, session, settings.tz)
    auth = Auth(settings.app_password, store / "app_secret")
    jobs = Jobs(exporter, ExportLog(store / "export_log.json"))
    overview = Overview(storage, session, settings.tz)
    preferences = Preferences(store / "preferences.json")
    scheduler = Scheduler(store / "schedule.json", settings.tz, jobs, lambda: preferences.load()["schedule"],
                          lambda: [e["room_id"] for e in overview.exports() if e["room_id"].startswith("!")],
                          session.status)
    rooms_cache: dict[str, tuple[float, list[dict]]] = {}

    @asynccontextmanager
    async def lifespan(_app):
        await asyncio.to_thread(session.restore)
        scheduler.start()
        yield
        await scheduler.close()
        await jobs.close()
        await session.close()

    app = FastAPI(title="Matrix Chat Export", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(AuthMiddleware, auth=auth, public_url=settings.public_url)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _e):
        return JSONResponse({"detail": "Die Anfrage ist unvollständig"}, 400)

    @app.exception_handler(MatrixError)
    async def matrix_error(_request, e: MatrixError):
        return JSONResponse({"detail": str(e)}, 400)

    @app.exception_handler(InvalidName)
    async def invalid_name(_request, _e):
        return JSONResponse({"detail": "Ungültiger Name"}, 400)

    @app.exception_handler(FileNotFoundError)
    async def not_found(_request, _e):
        return JSONResponse({"detail": "Nicht gefunden"}, 404)

    @app.exception_handler(CorruptExport)
    async def corrupt(_request, e: CorruptExport):
        return JSONResponse({"detail": str(e)}, 500)

    @app.exception_handler(Busy)
    async def is_busy(_request, e: Busy):
        return JSONResponse({"detail": str(e)}, 409)

    def page(name: str) -> HTMLResponse:
        html = (TEMPLATES / name).read_text(encoding="utf-8")
        script = re.search(r"<script>(.*?)</script>", html, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        return HTMLResponse(html, headers={
            "Content-Security-Policy": PAGE_CSP.replace("{hash}", digest), "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"})

    # --- pages and app login ---

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/")
    async def index():
        return page("index.html")

    @app.get("/login")
    async def login_page():
        return page("login.html")

    @app.post("/api/login")
    async def login(request: Request):
        address = request.client.host if request.client else "?"
        if auth.locked(address):
            raise HTTPException(429, "Zu viele Versuche. Bitte eine Minute warten.")
        data = await json_body(request)
        if not auth.check_password(address, data.get("password")):
            raise HTTPException(401, "Das Passwort stimmt nicht")
        if request.headers.get("user-agent") == USER_AGENT and not preferences.load()["cli"]:
            raise HTTPException(403, "Die Kommandozeile ist ausgeschaltet. "
                                     "Einschalten kannst du sie in der Weboberfläche unter „Automatik“.")
        response = JSONResponse({"ok": True})
        secure = request.url.scheme == "https" or settings.public_url.startswith("https://")
        response.set_cookie(COOKIE, auth.new_cookie(), max_age=LIFETIME, httponly=True, samesite="lax", secure=secure)
        return response

    @app.post("/api/logout")
    async def logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    # --- Matrix account ---

    def not_while_exporting():
        if jobs.active():
            raise HTTPException(409, "Während eines Exports nicht möglich")

    @app.get("/api/session")
    async def get_session():
        return await session.status()

    @app.post("/api/connect")
    async def connect(request: Request):
        data = await json_body(request)
        homeserver = required(data, "homeserver", "Die Homeserver-URL")
        not_while_exporting()
        if data.get("method") == "password":
            return await session.login_password(homeserver, required(data, "username", "Der Benutzername").strip(),
                                                required(data, "password", "Das Passwort"))
        return await session.login_token(homeserver, required(data, "token", "Der Access Token").strip())

    @app.post("/api/sso/start")
    async def sso_start(request: Request):
        homeserver = required(await json_body(request), "homeserver", "Die Homeserver-URL")
        base = settings.public_url or str(request.base_url).rstrip("/")
        return {"url": await session.sso_start(homeserver, f"{base}/api/sso/callback")}

    @app.get("/api/sso/callback")
    async def sso_callback(state: str = "", loginToken: str = ""):
        try:
            not_while_exporting()
            await session.sso_finish(state, loginToken)
        except (MatrixError, HTTPException) as e:
            return RedirectResponse("/#fehler=" + quote(str(getattr(e, "detail", e))), 303)
        return RedirectResponse("/", 303)

    @app.post("/api/disconnect")
    async def disconnect():
        not_while_exporting()
        await session.disconnect()
        return {"ok": True}

    @app.post("/api/import-keys")
    async def import_keys(file: UploadFile = File(...), passphrase: str = Form("")):
        if not passphrase:
            raise HTTPException(400, "Bitte die Passphrase eingeben, die du beim Schlüsselexport in Element vergeben hast")
        not_while_exporting()
        if (file.size or 0) > MAX_KEY_FILE:
            raise HTTPException(413, "Die Datei ist zu groß")
        fd, name = tempfile.mkstemp(dir=store, prefix="imported_keys")
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(await file.read())
            count = await session.import_keys(path, passphrase)
        finally:
            path.unlink(missing_ok=True)
        text = f"{count} neue Schlüssel importiert" if count else "Alle Schlüssel aus der Datei waren schon vorhanden"
        return {"imported": count, "message": text}

    @app.post("/api/restore-backup")
    async def restore_backup(request: Request):
        data = await json_body(request)
        recovery_key = required(data, "recovery_key", "Der Wiederherstellungsschlüssel")
        not_while_exporting()
        result = await session.restore_backup(recovery_key, remember=data.get("remember") is True)
        text = f"{result['imported']} neue Schlüssel geholt, {session.key_count} sind jetzt vorhanden"
        if result["failed"]:
            text += f". {result['failed']} im Backup waren nicht lesbar"
        return {**result, "message": text}

    @app.post("/api/forget-backup")
    async def forget_backup():
        session.forget_backup()
        return {"ok": True}

    # --- rooms and export ---

    @app.get("/api/rooms/stream")
    async def rooms_stream(refresh: bool = False):
        async def items():
            user, now = session.user_id, time.monotonic()
            cached = rooms_cache.get(user)
            if user and cached and not refresh and now - cached[0] < ROOMS_TTL:
                yield {"type": "total", "count": len(cached[1])}
                for room in cached[1]:
                    yield {"type": "room", "data": room}
                yield {"type": "done"}
                return
            rooms = []
            try:
                async for room in session.rooms():
                    if "total" in room:
                        yield {"type": "total", "count": room["total"]}
                    else:
                        rooms.append(room)
                        yield {"type": "room", "data": room}
                rooms_cache.clear()
                rooms_cache[user] = (now, rooms)
                yield {"type": "done"}
            except MatrixError as e:
                yield {"type": "error", "message": str(e), "expired": isinstance(e, AuthExpired)}
        return event_stream(items())

    @app.post("/api/export")
    async def start_export(request: Request):
        room_ids = (await json_body(request)).get("room_ids")
        if not isinstance(room_ids, list) or not room_ids or \
                not all(isinstance(r, str) and r.startswith("!") for r in room_ids):
            raise HTTPException(400, "Bitte mindestens einen Chat auswählen")
        if not session.credentials:
            raise HTTPException(400, "Nicht mit Matrix verbunden")
        cli = request.headers.get("user-agent") == USER_AGENT
        return {"started": jobs.start(room_ids, "cli" if cli else "web")}

    @app.post("/api/export/cancel")
    async def cancel_export(request: Request):
        room_id = (await json_body(request)).get("room_id")
        jobs.cancel(room_id if isinstance(room_id, str) else None)
        return {"ok": True}

    @app.get("/api/jobs")
    async def list_jobs():
        return jobs.snapshot()

    @app.get("/api/log")
    async def export_log(running: bool = False):
        """Exports with their messages, newest first. Those still running come first."""
        return jobs.running_log() + ([] if running else jobs.log.load())  # in one step, so that no export is listed twice

    @app.get("/api/news")
    async def news():
        return await overview.news()

    # --- preferences ---

    def preferences_with_disk() -> dict:
        return preferences.load() | {"disk_free": shutil.disk_usage(storage.root).free, "auto": scheduler.info()}

    @app.get("/api/preferences")
    async def get_preferences():
        return preferences_with_disk()

    @app.post("/api/preferences")
    async def set_preferences(request: Request):
        before = preferences.load()["schedule"]
        if preferences.update(await json_body(request))["schedule"] != before:
            scheduler.changed()
        return preferences_with_disk()

    # --- stored exports ---

    @app.get("/api/exports")
    async def list_exports():
        return await asyncio.to_thread(overview.exports)

    @app.delete("/api/exports/{name}")
    async def delete_export(name: str):
        if not await exporter.delete(name):
            raise FileNotFoundError(name)
        jobs.forget(name)
        return {"ok": True}

    @app.get("/api/exports/{name}/zip")
    async def download_zip(name: str):
        await exporter.ensure_current(name)
        room_name = str(storage.load_state(storage.room_dir(name)).get("room_name") or name)
        safe = "".join(c for c in room_name if c.isalnum() or c in " -_").strip() or name
        return StreamingResponse(storage.zip_stream(name), media_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'Chat-Export {safe}.zip')}"})

    @app.get("/exports/{name}/chat.html")
    async def view_export(name: str):
        return FileResponse(await exporter.ensure_current(name), media_type="text/html", headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'sha256-{script_hash()}'; style-src 'unsafe-inline'; "
                "img-src 'self' data:; media-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"})

    @app.get("/exports/{name}/media/{file}")
    async def view_media(name: str, file: str):
        media_dir = storage.room_dir(name) / "media"
        path = media_dir / file
        if path.resolve().parent != media_dir.resolve() or not path.is_file():
            raise FileNotFoundError(file)
        kind = INLINE_TYPES.get(path.suffix) or (None if path.suffix else sniff_type(path))
        return FileResponse(path, media_type=kind or "application/octet-stream",
                            content_disposition_type="inline" if kind else "attachment", filename=file,
                            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})

    return app
