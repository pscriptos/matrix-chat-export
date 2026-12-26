import pytest

from app.matrix import AuthExpired, MatrixError, MatrixSession
from tests.conftest import ROOM


async def test_no_session(session):
    assert (await session.status())["status"] == "none"


async def test_restore_and_detect_expired_token(tmp_path, matrix, connected):
    again = MatrixSession(tmp_path / "store")
    again.restore()
    assert (await again.status())["status"] == "connected"
    matrix.tokens.clear()
    assert (await again.status(force=True))["status"] == "expired"
    with pytest.raises(AuthExpired):
        [r async for r in again.rooms()]
    await again.close()


async def test_unreachable_server_is_not_reported_as_expired(matrix, connected):
    await matrix.server.close()
    assert (await connected.status(force=True))["status"] == "unreachable"


async def test_wrong_password(session, matrix):
    with pytest.raises(MatrixError):
        await session.login_password(matrix.url, "ich", "falsch")
    assert (await session.status())["status"] == "none"


async def test_failed_login_keeps_existing_session(connected, matrix):
    with pytest.raises(MatrixError):
        await connected.login_password(matrix.url, "ich", "falsch")
    assert (await connected.status(force=True))["status"] == "connected"


async def test_sso_flow_needs_matching_state(session, matrix):
    url = await session.sso_start(matrix.url, "http://app/api/sso/callback")
    assert url.startswith(matrix.url + "/_matrix/client/v3/login/sso/redirect?redirectUrl=")
    [state] = session.pending_sso
    with pytest.raises(MatrixError):
        await session.sso_finish("falsch", "sso-token")
    await session.sso_finish(state, "sso-token")
    assert (await session.status())["status"] == "connected"
    with pytest.raises(MatrixError):
        await session.sso_finish(state, "sso-token")


async def test_relogin_reuses_device(connected, matrix):
    await connected.login_password(matrix.url, "ich", "geheim")
    assert matrix.logins[-1]["device_id"] == "DEV1"


async def test_keys_survive_new_device(connected, matrix, key_export):
    _, path = key_export
    assert await connected.import_keys(path, "passwort") == 1
    matrix.force_device = "OTHER"
    await connected.login_password(matrix.url, "ich", "geheim")
    assert (await connected.status())["keys"] == 1


async def test_keys_survive_disconnect(connected, matrix, key_export):
    _, path = key_export
    await connected.import_keys(path, "passwort")
    await connected.disconnect()
    assert (await connected.status())["status"] == "none"
    matrix.force_device = "OTHER"
    await connected.login_password(matrix.url, "ich", "geheim")
    assert (await connected.status())["keys"] == 1


async def test_disconnect_logs_out_only_own_logins(connected, matrix):
    await connected.disconnect()
    assert "tok" in matrix.tokens  # pasted from another client, must stay valid
    await connected.login_password(matrix.url, "ich", "geheim")
    await connected.disconnect()
    assert matrix.tokens == {"tok"}


async def test_wrong_key_passphrase(connected, key_export):
    with pytest.raises(MatrixError, match="Passphrase"):
        await connected.import_keys(key_export[1], "falsch")


async def test_rooms(connected, matrix):
    matrix.rooms["!direkt:example.org"] = []
    matrix.state["!direkt:example.org"] = [
        {"type": "m.room.member", "state_key": "@anna:example.org", "content": {"membership": "join", "displayname": "Anna"}},
        {"type": "m.room.member", "state_key": "@ich:example.org", "content": {"membership": "join"}},
        {"type": "m.room.encryption", "content": {}}]
    rooms = {r["room_id"]: r async for r in connected.rooms() if "room_id" in r}
    assert rooms[ROOM]["name"] == "Testraum"
    assert rooms["!direkt:example.org"]["name"] == "Anna"
    assert rooms["!direkt:example.org"]["encrypted"] is True
