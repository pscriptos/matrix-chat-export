"""A tiny in-memory Matrix homeserver with invented data."""

import json

from aiohttp import web
from aiohttp.test_utils import TestServer


class FakeMatrix:
    def __init__(self):
        self.user = "@ich:example.org"
        self.password = "geheim"
        self.tokens: set[str] = {"tok"}
        self.device = "DEV1"
        self.force_device: str | None = None
        self.rooms: dict[str, list[dict]] = {}
        self.state: dict[str, list[dict]] = {}
        self.media: dict[str, bytes] = {}
        self.broken_media: set[str] = set()
        self.fail_from_page: int | None = None
        self.expire_from_page: int | None = None
        self.empty_first_page = False
        self.account_data: dict[str, dict] = {}
        self.backup: dict | None = None
        self.backup_rooms: dict = {}
        self.requests: list[str] = []
        self.logins: list[dict] = []
        self.server: TestServer | None = None

    async def start(self):
        app = web.Application()
        p = "/_matrix/client/v3"
        app.router.add_get(p + "/login", self.flows)
        app.router.add_post(p + "/login", self.login)
        app.router.add_post(p + "/logout", self.logout)
        app.router.add_get(p + "/account/whoami", self.whoami)
        app.router.add_get(p + "/joined_rooms", self.joined)
        app.router.add_get(p + "/rooms/{room}/state", self.get_state)
        app.router.add_get(p + "/rooms/{room}/messages", self.messages)
        app.router.add_get(p + "/user/{user}/account_data/{type}", self.get_account_data)
        app.router.add_get(p + "/room_keys/version", self.backup_version)
        app.router.add_get(p + "/room_keys/keys", self.backup_keys)
        app.router.add_get("/_matrix/client/v1/media/download/{server}/{id}", self.download)
        self.server = TestServer(app)
        await self.server.start_server()
        self.url = str(self.server.make_url("")).rstrip("/")

    def count(self, part: str) -> int:
        return sum(part in r for r in self.requests)

    def _auth(self, request):
        self.requests.append(request.path)
        if request.headers.get("Authorization", "").removeprefix("Bearer ") not in self.tokens:
            raise web.HTTPUnauthorized(text=json.dumps({"errcode": "M_UNKNOWN_TOKEN", "error": "Token is not active"}),
                                       content_type="application/json")

    async def flows(self, request):
        return web.json_response({"flows": [{"type": "m.login.password"}, {"type": "m.login.sso"}]})

    async def login(self, request):
        data = await request.json()
        self.logins.append(data)
        ok = (data["type"] == "m.login.password" and data["password"] == self.password) or \
             (data["type"] == "m.login.token" and data["token"] == "sso-token")
        if not ok:
            return web.json_response({"errcode": "M_FORBIDDEN", "error": "Invalid"}, status=403)
        token = f"tok{len(self.logins)}"
        self.tokens.add(token)
        self.device = self.force_device or data.get("device_id") or "NEWDEV"
        return web.json_response({"user_id": self.user, "device_id": self.device, "access_token": token})

    async def logout(self, request):
        self._auth(request)
        self.tokens.discard(request.headers["Authorization"].removeprefix("Bearer "))
        return web.json_response({})

    async def whoami(self, request):
        self._auth(request)
        return web.json_response({"user_id": self.user, "device_id": self.device})

    async def joined(self, request):
        self._auth(request)
        return web.json_response({"joined_rooms": list(self.rooms)})

    async def get_state(self, request):
        self._auth(request)
        return web.json_response(self.state.get(request.match_info["room"], []))

    async def messages(self, request):
        self._auth(request)
        room = request.match_info["room"]
        if room not in self.rooms:
            return web.json_response({"errcode": "M_FORBIDDEN", "error": "Not in room"}, status=403)
        start = int(request.query.get("from", "0"))
        page = start // 10
        if self.fail_from_page is not None and page >= self.fail_from_page:
            return web.json_response({"errcode": "M_UNKNOWN", "error": "kaputt"}, status=500)
        if self.expire_from_page is not None and page >= self.expire_from_page:
            self.tokens.clear()
            self._auth(request)
        if self.empty_first_page and "from" not in request.query:
            self.empty_first_page = False
            return web.json_response({"chunk": [], "start": "x", "end": "0"})
        newest_first = self.rooms[room][::-1]
        body = {"chunk": newest_first[start:start + 10], "start": str(start)}
        if start + 10 < len(newest_first):
            body["end"] = str(start + 10)
        return web.json_response(body)

    def _found(self, data):
        if data is None:
            return web.json_response({"errcode": "M_NOT_FOUND", "error": "Not found"}, status=404)
        return web.json_response(data)

    async def get_account_data(self, request):
        self._auth(request)
        assert request.match_info["user"] == self.user
        return self._found(self.account_data.get(request.match_info["type"]))

    async def backup_version(self, request):
        self._auth(request)
        return self._found(self.backup)

    async def backup_keys(self, request):
        self._auth(request)
        assert request.query["version"] == self.backup["version"]
        return self._found({"rooms": self.backup_rooms})

    async def download(self, request):
        self._auth(request)
        if request.match_info["id"] in self.broken_media:
            return web.json_response({"errcode": "M_UNKNOWN", "error": "Failed to fetch remote media"}, status=502)
        data = self.media.get(request.match_info["id"])
        if data is None:
            return web.json_response({"errcode": "M_NOT_FOUND"}, status=404)
        return web.Response(body=data)


def text_event(n: int, body: str | None = None) -> dict:
    return {"type": "m.room.message", "event_id": f"${n}", "sender": "@anna:example.org",
            "origin_server_ts": 1_700_000_000_000 + n * 1000,
            "content": {"msgtype": "m.text", "body": body or f"Nachricht {n}"}}


def image_event(n: int, media_id: str) -> dict:
    ev = text_event(n)
    ev["content"] = {"msgtype": "m.image", "body": "bild.png", "url": f"mxc://example.org/{media_id}",
                     "info": {"mimetype": "image/png"}}
    return ev
