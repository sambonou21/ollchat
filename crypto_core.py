"""Shared cryptography for OllChat client and relay (mode B hybride).

Identity keys are X25519. A conversation key is derived from the two identity
keys (static-static ECDH + HKDF-SHA256); messages, group keys and file chunks
are AES-256-GCM. The relay only ever sees opaque envelopes and routing
metadata: it cannot read message text or file bytes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

NONCE_LEN = 12
KEY_LEN = 32
TAG_LEN = 16
OVERHEAD = NONCE_LEN + TAG_LEN

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1

AAD_KEY = b"ollchat:key:v1"
AAD_MSG = b"ollchat:msg:v1"
AAD_GKEY = b"ollchat:gkey:v1"


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(text: str | bytes) -> bytes:
    return base64.b64decode(text.encode("ascii") if isinstance(text, str) else text, validate=True)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def new_identity() -> tuple[bytes, bytes]:
    """Return (private_bytes, public_bytes) for a fresh X25519 identity."""
    priv = X25519PrivateKey.generate()
    priv_raw = priv.private_bytes_raw()
    pub_raw = priv.public_key().public_bytes_raw()
    return priv_raw, pub_raw


def pub_from_priv(priv: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(priv).public_key().public_bytes_raw()


def _scrypt(password: str, salt: bytes, length: int = KEY_LEN) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R,
                          p=SCRYPT_P, maxmem=0, dklen=length)


def password_hash(password: str, salt: bytes) -> bytes:
    return _scrypt(password, salt, 64)


def verify_password(password: str, salt: bytes, expected: bytes) -> bool:
    return hmac.compare_digest(password_hash(password, salt), expected)


def wrap_private(priv: bytes, password: str) -> dict:
    """Encrypt the identity private key with a password-derived key.

    The resulting blob is stored on the relay so a new device can restore the
    same identity after a normal password login. The relay cannot open it.
    """
    salt = os.urandom(16)
    key = _scrypt(password, salt)
    nonce = os.urandom(NONCE_LEN)
    ct = AESGCM(key).encrypt(nonce, priv, AAD_KEY)
    return {"salt": b64e(salt), "nonce": b64e(nonce), "ct": b64e(ct)}


def unwrap_private(blob: dict, password: str) -> bytes:
    salt = b64d(blob["salt"])
    key = _scrypt(password, salt)
    return AESGCM(key).decrypt(b64d(blob["nonce"]), b64d(blob["ct"]), AAD_KEY)


def pair_key(priv_a: bytes, pub_b: bytes, pub_a: bytes) -> bytes:
    """Static-static ECDH conversation key; both peers derive the same bytes."""
    shared = X25519PrivateKey.from_private_bytes(priv_a).exchange(X25519PublicKey.from_public_bytes(pub_b))
    order = sorted((pub_a.hex(), pub_b.hex()))
    info = ("ollchat-v1:" + order[0] + ":" + order[1]).encode("ascii")
    return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=None, info=info).derive(shared)


def seal(key: bytes, plaintext: bytes, aad: bytes = AAD_MSG) -> tuple[str, str]:
    nonce = os.urandom(NONCE_LEN)
    ct = AESGCM(key).encrypt(nonce, plaintext, aad)
    return b64e(nonce), b64e(ct)


def open_seal(key: bytes, nonce_b64: str, ct_b64: str, aad: bytes = AAD_MSG) -> bytes:
    return AESGCM(key).decrypt(b64d(nonce_b64), b64d(ct_b64), aad)


def seal_raw(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def open_raw(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < OVERHEAD:
        raise ValueError("chiffre trop court")
    return AESGCM(key).decrypt(blob[:NONCE_LEN], blob[NONCE_LEN:], aad)


def chunk_aad(index: int) -> bytes:
    return b"ollchat:file:v1:" + str(index).encode("ascii")


def wrap_key_for(owner_priv: bytes, owner_pub: bytes, member_pub: bytes, key: bytes) -> dict:
    """Wrap a 32-byte group key for one member (AES-GCM under the pair key)."""
    k = pair_key(owner_priv, member_pub, owner_pub)
    nonce, ct = seal(k, key, AAD_GKEY)
    return {"nonce": nonce, "ct": ct}


def unwrap_key_from(member_priv: bytes, member_pub: bytes, owner_pub: bytes, nonce_b64: str, ct_b64: str) -> bytes:
    k = pair_key(member_priv, owner_pub, member_pub)
    return open_seal(k, nonce_b64, ct_b64, AAD_GKEY)


def is_hex(value: str, length: int) -> bool:
    if not isinstance(value, str) or len(value) != length:
        return False
    return all(c in "0123456789abcdef" for c in value)
