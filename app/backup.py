"""Server-side key backup, opened with the recovery key ("Es…") from Element.

The recovery key opens the secret storage in the account data. That contains the
private key of the backup. Older accounts use the recovery key for the backup directly.
"""

import hmac
import json
from hashlib import sha256

import vodozemac
from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import HKDF
from Crypto.Util import Counter
from unpaddedbase64 import decode_base64

from app.media import as_dict

BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
STORAGE_ALGORITHM = "m.secret_storage.v1.aes-hmac-sha2"
BACKUP_ALGORITHM = "m.megolm_backup.v1.curve25519-aes-sha2"
BACKUP_SECRET = "m.megolm_backup.v1"


class BadKey(ValueError):
    pass


def decode_recovery_key(text: str) -> bytes:
    number = 0
    for char in "".join(text.split()):
        digit = BASE58.find(char)
        if digit < 0:
            raise BadKey
        number = number * 58 + digit
    try:
        raw = number.to_bytes(35, "big")
    except OverflowError:
        raise BadKey from None
    parity = 0
    for byte in raw:
        parity ^= byte
    if raw[:2] != b"\x8b\x01" or parity != 0:
        raise BadKey
    return raw[2:34]


def _derive(key: bytes, name: str) -> tuple[bytes, bytes]:
    return HKDF(key, 32, b"\0" * 32, SHA256, 2, name.encode())


def _aes_ctr(key: bytes, iv: bytes, data: bytes) -> bytes:
    counter = Counter.new(128, initial_value=int.from_bytes(iv, "big"))
    return AES.new(key, AES.MODE_CTR, counter=counter).encrypt(data)


def key_matches(key: bytes, description: dict) -> bool:
    """Check against the key description, if the server has the optional check values."""
    iv, mac = description.get("iv"), description.get("mac")
    if not isinstance(iv, str) or not isinstance(mac, str):
        return True
    aes_key, mac_key = _derive(key, "")
    encrypted = _aes_ctr(aes_key, decode_base64(iv), b"\0" * 32)
    return hmac.compare_digest(hmac.digest(mac_key, encrypted, sha256), decode_base64(mac))


def decrypt_secret(key: bytes, name: str, data: dict) -> str:
    aes_key, mac_key = _derive(key, name)
    encrypted = decode_base64(data["ciphertext"])
    if not hmac.compare_digest(hmac.digest(mac_key, encrypted, sha256), decode_base64(data["mac"])):
        raise BadKey
    return _aes_ctr(aes_key, decode_base64(data["iv"]), encrypted).decode()


def opens_backup(private_key: bytes, version: dict) -> bool:
    public = vodozemac.Curve25519SecretKey.from_bytes(private_key).public_key().to_base64()
    expected = as_dict(version.get("auth_data")).get("public_key")
    return isinstance(expected, str) and public.rstrip("=") == expected.rstrip("=")


def decrypt_sessions(private_key: bytes, rooms: dict) -> tuple[list[dict], int]:
    """Decrypted sessions in the format of a key export, and the number of unreadable ones."""
    decryption = vodozemac.PkDecryption.from_key(vodozemac.Curve25519SecretKey.from_bytes(private_key))
    sessions, failed = [], 0
    for room_id, room in as_dict(rooms).items():
        for entry in as_dict(as_dict(room).get("sessions")).values():
            try:
                data = entry["session_data"]
                message = vodozemac.Message.from_base64(data["ciphertext"], data["mac"], data["ephemeral"])
                session = json.loads(decryption.decrypt(message))
                sessions.append({
                    "room_id": room_id,
                    "session_key": session["session_key"],
                    "sender_key": session["sender_key"],
                    "ed25519": session["sender_claimed_keys"]["ed25519"],
                    "chain": session.get("forwarding_curve25519_key_chain") or [],
                })
            except Exception:  # vodozemac raises several types for damaged entries
                failed += 1
    return sessions, failed
