import asyncio
import socket
import threading

import pytest
import uvicorn

from app import cli
from app.config import Settings
from app.main import create_app
from tests.conftest import ROOM
from tests.fake_matrix import image_event, text_event

OTHER = "!zwei:example.org"


@pytest.fixture
async def mce(tmp_path, matrix, monkeypatch, capsys):
    """The real server on a real port. Returns a function that runs the command line."""
    monkeypatch.setenv("APP_PASSWORD", "richtig")
    monkeypatch.setattr(cli, "POLL_SECONDS", 0.02)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(Settings(data=tmp_path, app_password="richtig")),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        await asyncio.sleep(0.01)
    matrix.state[OTHER] = [{"type": "m.room.name", "content": {"name": "Zweitraum"}}]
    matrix.rooms[ROOM], matrix.rooms[OTHER] = [text_event(1)], [text_event(1)]

    async def run(*args):
        capsys.readouterr()
        code = await asyncio.to_thread(cli.main, ["--url", f"http://127.0.0.1:{port}", *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    def connect():
        switch(True)
        client = cli.Client(f"http://127.0.0.1:{port}", "richtig")
        client.login()
        client.call("/api/connect", {"method": "token", "homeserver": matrix.url, "token": "tok"})

    def switch(on):
        monkeypatch.setattr(cli, "USER_AGENT", "browser")  # the switch is in the web interface
        client = cli.Client(f"http://127.0.0.1:{port}", "richtig")
        client.login()
        client.call("/api/preferences", {"cli": on})
        monkeypatch.setattr(cli, "USER_AGENT", original)

    original = cli.USER_AGENT
    run.switch = lambda on: asyncio.to_thread(switch, on)
    run.connect = lambda: asyncio.to_thread(connect)
    yield run
    server.should_exit = True
    await asyncio.to_thread(thread.join)


async def test_switched_off_by_default(mce):
    code, out, err = await mce("list")
    assert code == 2 and "ausgeschaltet" in err and out == ""
    await mce.switch(True)
    assert (await mce("list"))[0] == 0
    await mce.switch(False)
    assert (await mce("list"))[0] == 2


async def test_not_connected(mce):
    await mce.switch(True)
    for args in (["status"], ["export", "--all"]):
        code, out, err = await mce(*args)
        assert code == 2 and "Nicht mit Matrix verbunden" in err and out == ""


async def test_export_by_name_then_all(mce, matrix):
    await mce.connect()
    code, _, err = await mce("export", "--all")
    assert code == 2 and "noch keine" in err
    code, out, _ = await mce("export", "testraum")
    assert code == 0 and "1 von 1" in out
    matrix.rooms[ROOM].append(text_event(2))
    code, out, err = await mce("export", "--all")  # only stored chats, never every room of the account
    assert code == 0 and "1 neue Ereignisse" in out and "Zweitraum" not in out and err == ""
    code, out, _ = await mce("list")
    assert code == 0 and out.startswith("Testraum: ") and "2 Nachrichten" in out
    assert "Zweitraum" in (await mce("list", "--rooms"))[1]


async def test_quiet_prints_problems_only(mce, matrix):
    await mce.connect()
    assert await mce("export", "-q", ROOM, "Zweitraum") == (0, "", "")
    matrix.rooms.pop(OTHER)
    code, out, err = await mce("export", "-q", "--all")
    assert code == 1 and out == "" and err.startswith("Zweitraum: ") and "Testraum" not in err


async def test_incomplete_export_is_a_problem(mce, matrix):
    await mce.connect()
    matrix.rooms[ROOM] = [text_event(n) for n in range(60)]
    matrix.fail_from_page = 3
    code, _, err = await mce("export", "-q", ROOM)
    assert code == 1 and "unvollständig" in err


async def test_media_gone_on_the_server_is_no_problem(mce, matrix):
    await mce.connect()
    matrix.rooms[ROOM] = [image_event(1, "weg")]
    code, out, err = await mce("export", ROOM)
    assert code == 0 and "nicht mehr" in out and err == ""


async def test_expired_login(mce, matrix):
    await mce.connect()
    await mce("export", ROOM)
    matrix.tokens.clear()
    code, _, err = await mce("export", "-q", "--all")
    assert code in (1, 2) and "abgelaufen" in err


async def test_wrong_names(mce):
    await mce.connect()
    code, _, err = await mce("export", "gibtsnicht")
    assert code == 2 and "Kein Chat" in err
    code, _, err = await mce("export", "raum")
    assert code == 2 and "nicht eindeutig" in err
    with pytest.raises(SystemExit):
        await mce("export")


async def test_wrong_password_and_dead_server(mce, monkeypatch, capsys):
    monkeypatch.setenv("APP_PASSWORD", "falsch")
    assert (await mce("status"))[0] == 2
    assert cli.main(["--url", "http://127.0.0.1:1", "status"]) == 2
    assert "antwortet nicht" in capsys.readouterr().err
