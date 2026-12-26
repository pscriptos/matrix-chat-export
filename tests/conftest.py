import json

import pytest

import app.matrix
from app.matrix import MatrixSession
from tests.fake_matrix import FakeMatrix

ROOM = "!raum:example.org"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(app.matrix, "RETRY_DELAY", 0)


@pytest.fixture
async def matrix():
    fake = FakeMatrix()
    await fake.start()
    fake.rooms[ROOM] = []
    fake.state[ROOM] = [{"type": "m.room.name", "content": {"name": "Testraum"}}]
    yield fake
    await fake.server.close()


@pytest.fixture
async def session(tmp_path, matrix):
    s = MatrixSession(tmp_path / "store")
    yield s
    await s.close()


@pytest.fixture
async def connected(session, matrix):
    await session.login_token(matrix.url, "tok")
    return session


@pytest.fixture
def key_export(tmp_path):
    """Creates a Megolm session. Returns a function that encrypts events, and the key file."""
    import vodozemac
    from nio.crypto.key_export import encrypt_and_save

    group = vodozemac.GroupSession()
    inbound = vodozemac.InboundGroupSession(group.session_key)
    path = tmp_path / "keys.txt"
    encrypt_and_save(json.dumps([{
        "algorithm": "m.megolm.v1.aes-sha2", "forwarding_curve25519_key_chain": [],
        "room_id": ROOM, "sender_key": "A" * 43, "sender_claimed_keys": {"ed25519": "B" * 43},
        "session_id": group.session_id, "session_key": inbound.export_at(0).to_base64(),
    }]).encode(), str(path), "passwort", count=1000)

    def encrypt(event: dict) -> dict:
        plain = json.dumps({"type": event["type"], "content": event["content"], "room_id": ROOM})
        return {**event, "type": "m.room.encrypted", "content": {
            "algorithm": "m.megolm.v1.aes-sha2", "sender_key": "A" * 43, "device_id": "X",
            "session_id": group.session_id, "ciphertext": group.encrypt(plain.encode()).to_base64()}}

    return encrypt, path
