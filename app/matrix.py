"""Matrix account: login, stored session, encryption keys and HTTP requests."""

import asyncio
import base64
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import AsyncGenerator
from urllib.parse import quote, urlencode, urlsplit

import aiohttp
from nio import AsyncClient, AsyncClientConfig, Event, MegolmEvent
from nio.crypto import Olm
from nio.exceptions import EncryptionError

from app import backup
from app.media import as_dict, split_mxc
from app.storage import atomic_write

logger = logging.getLogger(__name__)

ATTEMPTS = 3
RETRY_DELAY = 2.0
STATUS_TTL = 60
SSO_TTL = 600
DEVICE_NAME = "Matrix Chat Export"
API = "/_matrix/client/v3"


class MatrixError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class BackupChanged(MatrixError):
    """The key opens no current backup."""


class AuthExpired(MatrixError):
    def __init__(self):
        super().__init__("Die Matrix-Anmeldung ist abgelaufen. Bitte neu verbinden.", 401)


def normalize_homeserver(value) -> str:
    url = value.strip().rstrip("/") if isinstance(value, str) else ""
    if url and "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise MatrixError("Die Homeserver-URL fehlt oder ist ungültig")
    return url


class MatrixSession:
    def __init__(self, store: Path):
        self.store = Path(store)
        self.nio_store = self.store / "nio_store"
        self.nio_store.mkdir(parents=True, exist_ok=True)
        self.credentials_file = self.store / "credentials.json"
        self.device_file = self.store / "last_device.json"
        self.backup_file = self.store / "backup_key.json"
        self.credentials: dict | None = None
        self.olm: Olm | None = None
        self.key_count = 0  # cached, the store itself changes while decrypting in a thread
        self.pending_sso: dict[str, tuple[str, float]] = {}
        self._http: aiohttp.ClientSession | None = None
        self._status: tuple[str, float] = ("none", 0.0)
        self._key_lock = asyncio.Lock()
        self._backup_seen: tuple | None = None  # state of the backup after the last complete fetch

    @property
    def user_id(self) -> str:
        return (self.credentials or {}).get("user_id", "")

    @property
    def http(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, connect=15, sock_read=90))
        return self._http

    async def close(self):
        if self._http:
            await self._http.close()

    # --- HTTP ---

    async def request(self, method: str, path: str, *, params=None, body=None, homeserver="", token=None,
                      raw=False, attempts=0):
        """One API call with retries. Raises MatrixError, or AuthExpired for a dead token."""
        own_token = token is None and not homeserver
        if own_token:
            if not self.credentials:
                raise MatrixError("Nicht mit Matrix verbunden")
            homeserver, token = self.credentials["homeserver"], self.credentials["access_token"]
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        error = MatrixError("Keine Antwort vom Matrix-Server")

        attempts = attempts or ATTEMPTS
        for attempt in range(attempts):
            delay = RETRY_DELAY * 2 ** attempt
            try:
                async with self.http.request(method, homeserver + path, params=params, json=body,
                                             headers=headers) as r:
                    if r.status == 200:
                        if raw:
                            return await r.read()
                        return as_dict_or_list(await r.json(content_type=None))
                    try:
                        info = as_dict(await r.json(content_type=None))
                    except ValueError:
                        info = {}
                    if own_token and r.status == 401 and token == (self.credentials or {}).get("access_token"):
                        self._status = ("expired", time.monotonic())
                        raise AuthExpired()
                    error = MatrixError(f"{info.get('error') or 'Fehler vom Matrix-Server'} (HTTP {r.status})", r.status)
                    if r.status == 429:
                        wait = info.get("retry_after_ms")
                        delay = min(wait / 1000 if isinstance(wait, (int, float)) else delay, 60)
                    elif r.status < 500:
                        raise error
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                logger.info("Matrix-Anfrage fehlgeschlagen (%s): %s", path.split("?")[0], type(e).__name__)
                error = MatrixError("Der Matrix-Server ist nicht erreichbar")
            if attempt < attempts - 1:
                await asyncio.sleep(delay)
        raise error

    # --- session ---

    def restore(self) -> None:
        """Load the saved login. Called once on startup."""
        try:
            creds = json.loads(self.credentials_file.read_text(encoding="utf-8"))
            self._open(creds)
        except FileNotFoundError:
            return
        except Exception:
            logger.exception("Gespeicherte Matrix-Anmeldung ist nicht lesbar")

    def _load_olm(self, user_id: str, device_id: str) -> Olm:
        name = f"{user_id}_{device_id}.db"
        if os.name == "nt":  # ":" is not allowed there, only relevant for development
            name = name.replace(":", "_")
        client = AsyncClient("http://unused", user_id, store_path=str(self.nio_store),
                             config=AsyncClientConfig(encryption_enabled=True, store_name=name))
        client.restore_login(user_id, device_id, "unused")
        return client.olm

    @staticmethod
    def _close_olm(olm: Olm | None) -> None:
        if olm:
            olm.store.database.close()

    def _open(self, creds: dict) -> None:
        olm = self._load_olm(creds["user_id"], creds["device_id"])
        self._close_olm(self.olm)
        self.olm, self.credentials = olm, creds
        self._backup_seen = None
        self.key_count = sum(1 for _ in olm.inbound_group_store)
        self._status = ("unknown", 0.0)

    def _last_device(self, homeserver: str) -> dict:
        for path in (self.credentials_file, self.device_file):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data["homeserver"] == homeserver:
                    return {"user_id": data["user_id"], "device_id": data["device_id"]}
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return {}

    async def _adopt(self, homeserver: str, user_id: str, device_id: str, token: str, own_login: bool) -> dict:
        previous = self._last_device(homeserver)
        if previous.get("user_id") == user_id and previous["device_id"] != device_id:
            await asyncio.to_thread(self._copy_keys, user_id, previous["device_id"], device_id)
        creds = {"homeserver": homeserver, "user_id": user_id, "device_id": device_id,
                 "access_token": token, "own_login": own_login}
        self._open(creds)
        if not self.backup_remembered:
            self.forget_backup()  # belongs to another account
        atomic_write(self.credentials_file, [json.dumps(creds, indent=2)])
        self._status = ("connected", time.monotonic())
        return await self.status()

    def _copy_keys(self, user_id: str, old_device: str, new_device: str) -> None:
        old, new = self._load_olm(user_id, old_device), self._load_olm(user_id, new_device)
        try:
            count = self._add_sessions(new, list(old.inbound_group_store))
            logger.info("%d Schlüssel in die neue Sitzung übernommen", count)
        finally:
            self._close_olm(old)
            self._close_olm(new)

    @staticmethod
    def _add_sessions(olm: Olm, sessions: list) -> int:
        count = 0
        with olm.store.database.atomic():
            for session in sessions:
                known = olm.inbound_group_store.get(session.room_id, session.sender_key, session.id)
                # A session only decrypts from its first index on, so the lower one is better.
                if known and known.first_known_index <= session.first_known_index:
                    continue
                olm.inbound_group_store.add(session)
                olm.store.save_inbound_group_session(session)
                count += 1
        return count

    async def login_token(self, homeserver, token: str) -> dict:
        homeserver = normalize_homeserver(homeserver)
        try:
            me = as_dict(await self.request("GET", f"{API}/account/whoami", homeserver=homeserver, token=token))
        except MatrixError as e:
            raise MatrixError("Der Access Token ist ungültig", 401) if e.status == 401 else e
        return await self._adopt(homeserver, me["user_id"], me.get("device_id") or "EXPORT", token, False)

    async def login_password(self, homeserver, username: str, password: str) -> dict:
        return await self._login(homeserver, {
            "type": "m.login.password", "password": password,
            "identifier": {"type": "m.id.user", "user": username}})

    async def _login(self, homeserver, body: dict) -> dict:
        homeserver = normalize_homeserver(homeserver)
        body["initial_device_display_name"] = DEVICE_NAME
        previous = self._last_device(homeserver)
        user = as_dict(body.get("identifier")).get("user")
        # Keep the device, so that no pile of old sessions builds up in the account.
        if previous and (user is None or user.lstrip("@").split(":")[0] ==
                         previous["user_id"].lstrip("@").split(":")[0]):
            body["device_id"] = previous["device_id"]
        try:
            result = as_dict(await self.request("POST", f"{API}/login", homeserver=homeserver, body=body))
        except MatrixError as e:
            raise MatrixError("Anmeldung abgelehnt. Stimmen Benutzername und Passwort?", 403) \
                if e.status in (401, 403) else e
        return await self._adopt(homeserver, result["user_id"], result["device_id"], result["access_token"], True)

    async def sso_start(self, homeserver, callback: str) -> str:
        homeserver = normalize_homeserver(homeserver)
        flows = as_dict(await self.request("GET", f"{API}/login", homeserver=homeserver)).get("flows") or []
        if not any(as_dict(f).get("type") == "m.login.sso" for f in flows):
            raise MatrixError("Dieser Homeserver bietet keine Anmeldung über den Browser an")
        now = time.monotonic()
        self.pending_sso = {k: v for k, v in self.pending_sso.items() if v[1] > now}
        state = secrets.token_urlsafe(24)
        self.pending_sso[state] = (homeserver, now + SSO_TTL)
        return f"{homeserver}{API}/login/sso/redirect?" + urlencode({"redirectUrl": f"{callback}?state={state}"})

    async def sso_finish(self, state: str, login_token: str) -> dict:
        homeserver, expires = self.pending_sso.pop(state, ("", 0.0))
        if not homeserver or expires < time.monotonic() or not login_token:
            raise MatrixError("Die Anmeldung ist abgelaufen oder ungültig. Bitte neu starten.")
        return await self._login(homeserver, {"type": "m.login.token", "token": login_token})

    async def disconnect(self) -> None:
        creds = self.credentials
        if creds:
            atomic_write(self.device_file, [json.dumps(
                {k: creds[k] for k in ("homeserver", "user_id", "device_id")}, indent=2)])
            if creds.get("own_login"):
                try:
                    await self.request("POST", f"{API}/logout", body={})
                except MatrixError as e:
                    logger.info("Abmelden am Matrix-Server nicht möglich: %s", e)
        self.credentials_file.unlink(missing_ok=True)
        self.forget_backup()
        self._close_olm(self.olm)
        self.olm = self.credentials = None
        self._status = ("none", 0.0)

    async def status(self, force: bool = False) -> dict:
        """Status none, connected, expired or unreachable."""
        if self.credentials and (force or time.monotonic() - self._status[1] > STATUS_TTL
                                 or self._status[0] in ("unknown", "unreachable")):
            try:
                await self.request("GET", f"{API}/account/whoami", attempts=1)
                self._status = ("connected", time.monotonic())
            except AuthExpired:
                pass
            except MatrixError:
                self._status = ("unreachable", time.monotonic())
        if not self.credentials:
            return {"status": "none", **self._remembered(), "keys": 0, "backup_remembered": False}
        return {"status": self._status[0], "user_id": self.user_id,
                "homeserver": self.credentials["homeserver"],
                "keys": self.key_count, "backup_remembered": self.backup_remembered,
                "own_login": bool(self.credentials.get("own_login"))}

    def _remembered(self) -> dict:
        try:
            return {"homeserver": json.loads(self.device_file.read_text(encoding="utf-8"))["homeserver"]}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    # --- keys ---

    async def import_keys(self, path: Path, passphrase: str) -> int:
        """Import an Element key export. Returns the number of new keys."""
        if not self.olm:
            raise MatrixError("Nicht mit Matrix verbunden")
        async with self._key_lock:
            try:
                sessions = await asyncio.to_thread(Olm.import_keys_static, str(path), passphrase)
            except (EncryptionError, ValueError, KeyError, TypeError) as e:
                logger.info("Schlüsselimport fehlgeschlagen: %s", type(e).__name__)
                raise MatrixError("Import nicht möglich. Datei oder Passphrase stimmt nicht.") from e
            return await self._save_sessions(sessions)

    async def _save_sessions(self, sessions: list) -> int:
        count = await asyncio.to_thread(self._add_sessions, self.olm, sessions)
        self.key_count = sum(1 for _ in self.olm.inbound_group_store)
        return count

    async def _get_optional(self, path: str, **kwargs) -> dict:
        try:
            return as_dict(await self.request("GET", path, **kwargs))
        except MatrixError as e:
            if e.status == 404:
                return {}
            raise

    async def restore_backup(self, recovery_key: str, remember: bool = False) -> dict:
        """Fetch all keys from the backup on the server.

        The recovery key itself is never stored, it opens more than the messages. On
        request the key of the message backup is kept, so that exports can fetch new keys.
        """
        if not self.olm:
            raise MatrixError("Nicht mit Matrix verbunden")
        try:
            key = backup.decode_recovery_key(recovery_key)
        except backup.BadKey:
            raise MatrixError("Der Schlüssel ist unvollständig oder enthält einen Tippfehler. "
                              "Er beginnt mit „Es“ und besteht meist aus 12 Vierergruppen.") from None
        async with self._key_lock:
            version = await self._backup_version()
            private_key = await self._backup_key(key, version)
            result = await self._fetch_backup(private_key, version)
            if remember:
                atomic_write(self.backup_file, [json.dumps({
                    "homeserver": self.credentials["homeserver"], "user_id": self.user_id,
                    "key": base64.b64encode(private_key).decode()})])
        return result

    def _remembered_backup_key(self) -> bytes | None:
        try:
            data = json.loads(self.backup_file.read_text(encoding="utf-8"))
            if self.credentials and all(data[k] == self.credentials[k] for k in ("homeserver", "user_id")):
                key = base64.b64decode(data["key"], validate=True)
                return key if len(key) == 32 else None
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    @property
    def backup_remembered(self) -> bool:
        return self._remembered_backup_key() is not None

    def forget_backup(self) -> None:
        self.backup_file.unlink(missing_ok=True)

    async def refresh_keys(self) -> int:
        """Fetch new keys with the remembered backup key. Does nothing if the backup is unchanged."""
        key = self._remembered_backup_key()
        if not self.olm or key is None:
            return 0
        async with self._key_lock:
            version = await self._backup_version()
            if not backup.opens_backup(key, version):
                raise BackupChanged("Das Schlüssel-Backup deines Kontos wurde erneuert. Bitte gib in den Einstellungen "
                                    "deinen aktuellen Wiederherstellungsschlüssel ein.")
            if self._backup_state(version) == self._backup_seen:
                return 0
            return (await self._fetch_backup(key, version))["imported"]

    @staticmethod
    def _backup_state(version: dict) -> tuple | None:
        return (str(version["version"]), version["etag"]) if version.get("etag") is not None else None

    async def _backup_version(self) -> dict:
        version = await self._get_optional(f"{API}/room_keys/version")
        if version.get("algorithm") != backup.BACKUP_ALGORITHM or not version.get("version"):
            raise MatrixError("Auf deinem Matrix-Server liegt kein Schlüssel-Backup. "
                              "Du kannst es in Element in den Einstellungen einschalten.")
        return version

    async def _fetch_backup(self, private_key: bytes, version: dict) -> dict:
        data = as_dict(await self.request("GET", f"{API}/room_keys/keys",
                                          params={"version": str(version["version"])}))
        entries, failed = await asyncio.to_thread(backup.decrypt_sessions, private_key, data.get("rooms"))

        def convert() -> list:
            return [Olm._import_group_session(e["session_key"], e["ed25519"], e["sender_key"], e["room_id"],
                                              e["chain"]) for e in entries]
        converted = await asyncio.to_thread(convert)
        sessions = [s for s in converted if s]
        imported = await self._save_sessions(sessions)
        self._backup_seen = self._backup_state(version)
        total, failed = len(converted) + failed, failed + len(converted) - len(sessions)
        logger.info("Schlüssel-Backup: %d neu, %d gesamt, %d nicht lesbar", imported, total, failed)
        return {"imported": imported, "total": total, "failed": failed}

    async def _backup_key(self, key: bytes, version: dict) -> bytes:
        if backup.opens_backup(key, version):
            return key
        wrong = BackupChanged("Dieser Schlüssel gehört nicht zum aktuellen Schlüssel-Backup deines Kontos")
        account = f"{API}/user/{quote(self.user_id, safe='')}/account_data/"
        encrypted = as_dict((await self._get_optional(account + backup.BACKUP_SECRET)).get("encrypted"))
        default = (await self._get_optional(account + "m.secret_storage.default_key")).get("key")
        for key_id in sorted(encrypted, key=lambda k: k != default):
            description = await self._get_optional(account + quote(f"m.secret_storage.key.{key_id}", safe=""))
            try:
                if not backup.key_matches(key, description):
                    continue
                secret = backup.decrypt_secret(key, backup.BACKUP_SECRET, as_dict(encrypted[key_id]))
                private_key = backup.decode_base64(secret)
                if len(private_key) == 32 and backup.opens_backup(private_key, version):
                    return private_key
            except (ValueError, KeyError, TypeError):
                continue
        raise wrong

    def decrypt(self, event: dict, room_id: str) -> dict | None:
        """Decrypted copy of a stored m.room.encrypted event, or None."""
        if not self.olm:
            return None
        try:
            parsed = Event.parse_encrypted_event(event)
            if not isinstance(parsed, MegolmEvent):
                return None
            parsed.room_id = room_id
            source = self.olm.decrypt_megolm_event(parsed).source
        except Exception:  # nio raises many types for malformed events
            return None
        if not isinstance(source, dict) or not source.get("type"):
            return None
        return {**source, "event_id": event.get("event_id"), "sender": event.get("sender"),
                "origin_server_ts": event.get("origin_server_ts"),
                **({"unsigned": event["unsigned"]} if event.get("unsigned") else {})}

    # --- rooms ---

    async def room_state(self, room_id: str) -> dict:
        states = await self.request("GET", f"{API}/rooms/{quote(room_id, safe='')}/state")
        name = topic = alias = ""
        encrypted = False
        members: dict[str, str] = {}
        for st in states if isinstance(states, list) else []:
            st = as_dict(st)
            content, kind = as_dict(st.get("content")), st.get("type")
            if kind == "m.room.name":
                name = content.get("name") or ""
            elif kind == "m.room.canonical_alias":
                alias = content.get("alias") or ""
            elif kind == "m.room.topic":
                topic = content.get("topic") or ""
            elif kind == "m.room.encryption":
                encrypted = True
            elif kind == "m.room.member" and content.get("membership") == "join":
                uid = str(st.get("state_key"))
                members[uid] = str(content.get("displayname") or uid.split(":")[0].lstrip("@"))
        others = [n for uid, n in members.items() if uid != self.user_id]
        if not name:
            name = alias or ", ".join(others[:3]) + (f" +{len(others) - 3}" if len(others) > 3 else "") or room_id
        return {"room_id": room_id, "name": str(name), "topic": str(topic), "encrypted": encrypted,
                "member_count": len(members), "members": members}

    async def rooms(self) -> AsyncGenerator[dict, None]:
        """First {"total": n}, then one entry per room as soon as it is loaded."""
        joined = as_dict(await self.request("GET", f"{API}/joined_rooms")).get("joined_rooms") or []
        yield {"total": len(joined)}
        limit = asyncio.Semaphore(8)

        async def load(room_id: str) -> dict | None:
            async with limit:
                try:
                    room = await self.room_state(room_id)
                except AuthExpired:
                    raise
                except MatrixError as e:
                    logger.warning("Rauminfo nicht ladbar: %s", e)
                    return {"room_id": room_id, "name": room_id, "topic": "", "encrypted": False, "member_count": 0}
                room.pop("members")
                return room

        tasks = [asyncio.create_task(load(r)) for r in joined]
        try:
            for task in asyncio.as_completed(tasks):
                yield await task
        finally:
            for task in tasks:
                task.cancel()

    async def messages(self, room_id: str, token: str | None) -> dict:
        params = {"dir": "b", "limit": "200"} | ({"from": token} if token else {})
        return as_dict(await self.request("GET", f"{API}/rooms/{quote(room_id, safe='')}/messages", params=params))

    async def download(self, mxc: str, attempts: int = 0) -> bytes:
        server, media_id = split_mxc(mxc)
        path = f"{quote(server, safe='')}/{quote(media_id, safe='')}"
        try:
            return await self.request("GET", f"/_matrix/client/v1/media/download/{path}", raw=True, attempts=attempts)
        except MatrixError as e:
            if e.status not in (400, 404, 405):
                raise
        return await self.request("GET", f"/_matrix/media/v3/download/{path}", raw=True, attempts=attempts)


def as_dict_or_list(value):
    return value if isinstance(value, (dict, list)) else {}
