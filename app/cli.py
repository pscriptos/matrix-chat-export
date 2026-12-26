"""Command line for automatic exports, e.g. from cron.

It talks to the running app instead of touching the files itself. So the web interface and
the command line share one queue and can never write to the same chat at the same time.

Exit codes: 0 all good, 1 an export needs attention, 2 nothing could be started.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.cookiejar import CookieJar

USER_AGENT = "mce-cli"  # the app refuses it while the command line is switched off
POLL_SECONDS = 1.0
LOST_AFTER = 120  # seconds without an answer until a running export counts as lost


class CliError(Exception):
    pass


class Client:
    def __init__(self, url: str, password: str):
        self.url, self.password = url.rstrip("/"), password
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def open(self, path: str, body: dict | None = None):
        request = urllib.request.Request(self.url + path, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                                         data=None if body is None else json.dumps(body).encode())
        try:
            return self.opener.open(request, timeout=300)
        except urllib.error.HTTPError as e:
            try:
                detail = json.load(e)["detail"]
            except (ValueError, KeyError, TypeError):
                detail = f"HTTP {e.code}"
            raise CliError(detail) from None
        except OSError as e:
            raise ConnectionError(f"Die App unter {self.url} antwortet nicht. Läuft der Container?") from e

    def call(self, path: str, body: dict | None = None):
        with self.open(path, body) as r:
            return json.load(r)

    def login(self) -> None:
        if not self.password:
            raise CliError("APP_PASSWORD ist nicht gesetzt")
        self.call("/api/login", {"password": self.password})

    def rooms(self) -> list[dict]:
        rooms = []
        with self.open("/api/rooms/stream") as r:
            for line in r:
                if line.startswith(b"data: "):
                    item = json.loads(line[6:])
                    if item["type"] == "room":
                        rooms.append(item["data"])
                    elif item["type"] == "error":
                        raise CliError(item["message"])
        return rooms


def when(value) -> str:
    try:
        return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        return "unbekannt"


def size(count: int) -> str:
    return f"{count / 1e9:.1f} GB" if count >= 1e9 else f"{count / 1e6:.0f} MB"


def check_session(client: Client) -> dict:
    session = client.call("/api/session")
    message = {
        "none": "Nicht mit Matrix verbunden. Bitte einmal in der Weboberfläche anmelden.",
        "expired": "Die Matrix-Anmeldung ist abgelaufen. Bitte in der Weboberfläche neu anmelden.",
        "unreachable": "Der Matrix-Server ist nicht erreichbar.",
    }.get(session["status"])
    if message:
        raise CliError(message)
    return session


def cmd_status(client: Client, args) -> int:
    session = client.call("/api/session")
    if args.json:
        print(json.dumps(session, ensure_ascii=False, indent=2))
        return 0 if session["status"] == "connected" else 2
    check_session(client)
    print(f"Verbunden als {session['user_id']}, {session['keys']} Schlüssel vorhanden")
    print("Neue Schlüssel holt jeder Export selbst" if session["backup_remembered"] else
          "Der Zugang zum Schlüssel-Backup ist nicht gespeichert, neue Nachrichten bleiben eventuell unlesbar")
    return 0


def cmd_list(client: Client, args) -> int:
    chats = client.rooms() if args.rooms else client.call("/api/exports")
    if args.json:
        print(json.dumps(chats, ensure_ascii=False, indent=2))
    elif args.rooms:
        for room in sorted(chats, key=lambda r: r["name"].casefold()):
            print(f"{room['room_id']}  {room['name']}")
    else:
        for chat in chats:
            print(f"{chat['room_name']}: Stand {when(chat['last_export'])}, {chat['messages']} Nachrichten, "
                  f"{chat['total_media']} Medien, {size(chat['size'])}")
    return 0


def find(chats: list[tuple[str, str]], wanted: str) -> str | None:
    """Room id for an id or a name. The name may be shortened as long as it is unambiguous."""
    names = {rid: name for rid, name in chats}
    if wanted in names:
        return wanted
    text = wanted.casefold()
    for matches in ([r for r, n in names.items() if n.casefold() == text],
                    [r for r, n in names.items() if text in n.casefold()]):
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise CliError(f"„{wanted}“ ist nicht eindeutig: " + ", ".join(f"{names[r]} ({r})" for r in matches[:5]))
    return None


def choose(client: Client, args) -> dict[str, str]:
    saved = [(e["room_id"], e["room_name"]) for e in client.call("/api/exports") if e["room_id"].startswith("!")]
    if args.all:
        if not saved:
            raise CliError("Es gibt noch keine gesicherten Chats")
        return dict(saved)
    chosen, rooms = {}, None
    for wanted in args.chat:
        room_id, source = find(saved, wanted), saved
        if not room_id:
            rooms = source = rooms or [(r["room_id"], r["name"]) for r in client.rooms()]
            room_id = find(rooms, wanted)
        if not room_id:
            raise CliError(f"Kein Chat passt zu „{wanted}“")
        chosen[room_id] = dict(source)[room_id]
    return chosen


def cmd_export(client: Client, args) -> int:
    session = check_session(client)
    names = choose(client, args)
    say = (lambda *_: None) if args.quiet else (lambda text: print(text, flush=True))
    if not session["backup_remembered"]:
        say("Hinweis: Der Zugang zum Schlüssel-Backup ist nicht gespeichert.")
    client.call("/api/export", {"room_ids": list(names)})

    waiting, shown, failed, answered = set(names), {}, 0, time.monotonic()
    while waiting:
        time.sleep(POLL_SECONDS)
        try:
            jobs = {j["room_id"]: j for j in client.call("/api/jobs")}
            answered = time.monotonic()
        except ConnectionError:
            if time.monotonic() - answered > LOST_AFTER:
                raise
            continue
        for room_id in [r for r in names if r in waiting]:
            job, name = jobs.get(room_id), names[room_id]
            if job is None:
                raise CliError("Die App wurde während des Exports neu gestartet. Bitte noch einmal starten.")
            if job["state"] in ("waiting", "running"):
                if job["state"] == "running" and shown.get(room_id) != job["message"]:
                    shown[room_id] = job["message"]
                    say(f"{name}: {job['message']}")
                continue
            waiting.discard(room_id)
            bad = job["state"] != "done" or job["attention"]
            failed += bad
            if bad:
                print("\n".join([f"{name}: {job['message']}"] + [f"  {w}" for w in job["warnings"]]),
                      file=sys.stderr, flush=True)
            else:
                say("\n".join([f"{name}: {job['message']}"] + [f"  {w}" for w in job["warnings"]]))
    say(f"{len(names) - failed} von {len(names)} Chats ohne Probleme gesichert")
    return 1 if failed else 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mce", description="Matrix Chat Export auf der Kommandozeile")
    p.add_argument("--url", default=os.environ.get("MCE_URL", "http://127.0.0.1:8080"), help="Adresse der App")
    sub = p.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="Anmeldung und Schlüssel prüfen")
    status.add_argument("--json", action="store_true")
    status.set_defaults(run=cmd_status)

    show = sub.add_parser("list", help="gesicherte Chats anzeigen")
    show.add_argument("--rooms", action="store_true", help="stattdessen alle Räume des Kontos")
    show.add_argument("--json", action="store_true")
    show.set_defaults(run=cmd_list)

    export = sub.add_parser("export", help="Chats sichern")
    what = export.add_mutually_exclusive_group(required=True)
    what.add_argument("chat", nargs="*", default=[], help="Name oder Raum-ID, auch mehrere")
    what.add_argument("--all", action="store_true", help="alle bereits gesicherten Chats aktualisieren")
    export.add_argument("-q", "--quiet", action="store_true", help="nur Probleme ausgeben, passend für cron")
    export.set_defaults(run=cmd_export)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    client = Client(args.url, os.environ.get("APP_PASSWORD", ""))
    try:
        client.login()
        return args.run(client, args)
    except (CliError, ConnectionError) as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Beendet. Der Export läuft in der App weiter.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
