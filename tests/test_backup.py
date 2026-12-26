import base64
import hashlib
import hmac
import json

import pytest
import vodozemac
from Crypto.Cipher import AES
from Crypto.Util import Counter

from app.backup import BASE58, BadKey, decode_recovery_key
from app.matrix import MatrixError
from tests.conftest import ROOM
from tests.fake_matrix import text_event

# Published test vector from the Matrix SDKs, the key is the one from RFC 7748, section 6.1
VECTOR = "EsTc LW2K PGiF wKEA 3As5 g5c4 BXwk qeeJ ZJV8 Q9fu gUMN UE4d"
VECTOR_KEY = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")


def b64(data):
    return base64.b64encode(data).decode().rstrip("=")


def hkdf(key, info):
    """RFC 5869 by hand, independent of the implementation."""
    prk = hmac.digest(b"\0" * 32, key, hashlib.sha256)
    a = hmac.digest(prk, info + b"\1", hashlib.sha256)
    return a, hmac.digest(prk, a + info + b"\2", hashlib.sha256)


def seal(key, name, plain):
    aes, mac = hkdf(key, name.encode())
    iv = bytes(range(16))
    data = AES.new(aes, AES.MODE_CTR, counter=Counter.new(128, initial_value=int.from_bytes(iv, "big"))).encrypt(plain)
    return {"iv": b64(iv), "ciphertext": b64(data), "mac": b64(hmac.digest(mac, data, hashlib.sha256))}


def encode(raw):
    raw = b"\x8b\x01" + raw
    parity = 0
    for b in raw:
        parity ^= b
    n, out = int.from_bytes(raw + bytes([parity]), "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = BASE58[r] + out
    return out


@pytest.fixture
def backup(matrix):
    """A backup with one Megolm session, opened by VECTOR through the secret storage."""
    private = bytes(range(1, 33))
    secret = vodozemac.Curve25519SecretKey.from_bytes(private)
    public = vodozemac.PkDecryption.from_key(secret).public_key
    group = vodozemac.GroupSession()
    inbound = vodozemac.InboundGroupSession(group.session_key)

    def entry(index=0):
        plain = json.dumps({
            "algorithm": "m.megolm.v1.aes-sha2", "sender_key": "A" * 43, "forwarding_curve25519_key_chain": [],
            "sender_claimed_keys": {"ed25519": "B" * 43}, "session_key": inbound.export_at(index).to_base64()})
        e, m, c = vodozemac.PkEncryption.from_key(public).encrypt(plain.encode()).to_base64()
        return {"first_message_index": index, "forwarded_count": 0, "is_verified": True,
                "session_data": {"ciphertext": c, "mac": m, "ephemeral": e}}

    def encrypt(event):
        plain = json.dumps({"type": event["type"], "content": event["content"], "room_id": ROOM})
        return {**event, "type": "m.room.encrypted", "content": {
            "algorithm": "m.megolm.v1.aes-sha2", "sender_key": "A" * 43, "device_id": "X",
            "session_id": group.session_id, "ciphertext": group.encrypt(plain.encode()).to_base64()}}

    check = seal(VECTOR_KEY, "", b"\0" * 32)
    matrix.account_data = {
        "m.secret_storage.default_key": {"key": "id1"},
        "m.secret_storage.key.id1": {"algorithm": "m.secret_storage.v1.aes-hmac-sha2",
                                     "iv": check["iv"], "mac": check["mac"]},
        "m.megolm_backup.v1": {"encrypted": {"id1": seal(VECTOR_KEY, "m.megolm_backup.v1", b64(private).encode())}},
    }
    matrix.backup = {"version": "3", "algorithm": "m.megolm_backup.v1.curve25519-aes-sha2",
                     "auth_data": {"public_key": public.to_base64()}, "count": 1, "etag": "1"}
    matrix.backup_rooms = {ROOM: {"sessions": {group.session_id: entry()}}}
    matrix.make_entry, matrix.private, matrix.session_id = entry, private, group.session_id
    return encrypt


def test_recovery_key_vector():
    assert decode_recovery_key(VECTOR) == VECTOR_KEY
    assert decode_recovery_key("\n " + VECTOR.replace(" ", "") + "\r\n") == VECTOR_KEY
    assert encode(VECTOR_KEY) == VECTOR.replace(" ", "")


@pytest.mark.parametrize("text", ["", "Es", VECTOR[:-1], VECTOR[:-1] + "e", VECTOR + "x", "0OIl", "ä" * 48, "z" * 500])
def test_bad_recovery_keys(text):
    with pytest.raises(BadKey):
        decode_recovery_key(text)


async def test_restore_makes_messages_readable(connected, backup):
    event = backup(text_event(1, "geheim"))
    assert connected.decrypt(event, ROOM) is None
    assert await connected.restore_backup(VECTOR) == {"imported": 1, "total": 1, "failed": 0}
    assert connected.decrypt(event, ROOM)["content"]["body"] == "geheim"
    assert (await connected.status())["keys"] == 1
    assert (await connected.restore_backup(VECTOR))["imported"] == 0


async def test_old_accounts_use_the_key_directly(connected, matrix, backup):
    matrix.account_data = {}
    assert (await connected.restore_backup(encode(matrix.private)))["imported"] == 1


async def test_wrong_but_valid_key(connected, backup):
    with pytest.raises(MatrixError, match="gehört nicht"):
        await connected.restore_backup(encode(bytes(32)))


async def test_typo(connected, backup):
    with pytest.raises(MatrixError, match="Tippfehler"):
        await connected.restore_backup(VECTOR[:-1] + "e")


async def test_no_backup_on_server(connected, matrix, backup):
    matrix.backup = None
    with pytest.raises(MatrixError, match="kein Schlüssel-Backup"):
        await connected.restore_backup(VECTOR)


async def test_backup_was_replaced(connected, matrix, backup):
    matrix.backup["auth_data"]["public_key"] = "C" * 43
    with pytest.raises(MatrixError, match="gehört nicht"):
        await connected.restore_backup(VECTOR)


async def test_damaged_entries_are_counted(connected, matrix, backup):
    matrix.backup_rooms[ROOM]["sessions"]["kaputt"] = {"session_data": {"ciphertext": "x"}}
    assert await connected.restore_backup(VECTOR) == {"imported": 1, "total": 2, "failed": 1}


async def test_better_key_is_not_replaced_by_a_worse_one(connected, matrix, backup):
    first = backup(text_event(1, "erste"))
    await connected.restore_backup(VECTOR)
    matrix.backup_rooms[ROOM]["sessions"][matrix.session_id] = matrix.make_entry(1)
    assert (await connected.restore_backup(VECTOR))["imported"] == 0
    assert connected.decrypt(first, ROOM)["content"]["body"] == "erste"


async def test_better_key_replaces_a_worse_one(connected, matrix, backup):
    first = backup(text_event(1, "erste"))
    matrix.backup_rooms[ROOM]["sessions"][matrix.session_id] = matrix.make_entry(1)
    await connected.restore_backup(VECTOR)
    assert connected.decrypt(first, ROOM) is None
    matrix.backup_rooms[ROOM]["sessions"][matrix.session_id] = matrix.make_entry(0)
    await connected.restore_backup(VECTOR)
    assert connected.decrypt(first, ROOM)["content"]["body"] == "erste"
    assert (await connected.status())["keys"] == 1


async def test_recovery_key_is_never_stored(connected, backup, tmp_path):
    await connected.restore_backup(VECTOR)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert VECTOR.replace(" ", "").encode() not in data and VECTOR_KEY not in data


def test_vector_matches_rfc7748_public_key():
    public = vodozemac.Curve25519SecretKey.from_bytes(decode_recovery_key(VECTOR)).public_key()
    assert public.to_bytes().hex() == "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
