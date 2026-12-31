"""Client-side message and file cryptography for OllChat (mode B hybride).

Everything here runs locally: the relay only receives AES-GCM envelopes and
encrypted file chunks, so it can route but never read.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from typing import Any, Callable

import crypto_core as cc

OVERHEAD = cc.OVERHEAD  # nonce (12) + GCM tag (16) added to every encrypted file


def new_client_id() -> str:
    return secrets.token_hex(12)


def dm_key(priv: bytes, my_pub: bytes, peer_pub: bytes) -> bytes:
    return cc.pair_key(priv, peer_pub, my_pub)


def seal_payload(key: bytes, payload: dict) -> tuple[str, str]:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return cc.seal(key, raw, cc.AAD_MSG)


def open_payload(key: bytes, nonce: str, ct: str) -> dict | None:
    try:
        raw = cc.open_seal(key, nonce, ct, cc.AAD_MSG)
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def text_payload(text: str, sent_at: float | None = None) -> dict:
    return {"type": "text", "text": text, "sent_at": sent_at or time.time()}


def system_payload(text: str, sent_at: float | None = None) -> dict:
    return {"type": "system", "text": text, "sent_at": sent_at or time.time()}


def fingerprint(pub_key_hex: str) -> str:
    """Short human-verifiable fingerprint of a contact's identity key."""
    try:
        raw = bytes.fromhex(pub_key_hex)
    except Exception:
        return "—"
    digest = hashlib.sha256(raw).hexdigest()[:16].upper()
    return " ".join(digest[i:i + 4] for i in range(0, 16, 4))


def encrypt_file(plain: bytes) -> tuple[bytes, bytes]:
    """Return (cipher_blob, file_key); blob = nonce || AES-GCM(plain)."""
    key = os.urandom(32)
    blob = cc.seal_raw(key, plain, cc.AAD_MSG)
    return blob, key


def decrypt_file(blob: bytes, key_b64: str) -> bytes:
    return cc.open_raw(cc.b64d(key_b64), blob, cc.AAD_MSG)


def upload_encrypted(conn: Any, to_kind: str, to_target: str, path: str,
                     progress: Callable[[int, int], None] | None = None,
                     name: str | None = None) -> dict:
    """Encrypt then upload a local file; returns the file payload to send in a message."""
    with open(path, "rb") as fh:
        plain = fh.read()
    return upload_bytes(conn, to_kind, to_target, plain, name or os.path.basename(path), progress)


def upload_bytes(conn: Any, to_kind: str, to_target: str, plain: bytes, name: str,
                 progress: Callable[[int, int], None] | None = None) -> dict:
    cipher, key = encrypt_file(plain)
    sha_plain = hashlib.sha256(plain).hexdigest()
    sha_cipher = hashlib.sha256(cipher).hexdigest()
    begin = conn.request("file_begin", name=name, size=len(cipher), sha256=sha_cipher,
                         to_kind=to_kind, to_target=to_target)
    fid = begin["file_id"]
    cs = int(begin["chunk_size"])
    total = int(begin["chunks"])
    for idx in range(total):
        chunk = cipher[idx * cs:(idx + 1) * cs]
        conn.request("file_chunk", file_id=fid, index=idx, data=base64.b64encode(chunk).decode("ascii"))
        if progress:
            progress(idx + 1, total)
    conn.request("file_complete", file_id=fid)
    return {
        "type": "file",
        "file_id": fid,
        "name": name,
        "size": len(plain),
        "cipher_size": len(cipher),
        "sha256": sha_plain,
        "key": cc.b64e(key),
        "chunks": total,
        "chunk_size": cs,
        "sent_at": time.time(),
    }


def download_decrypted(conn: Any, payload: dict, dest_path: str,
                       progress: Callable[[int, int], None] | None = None) -> str:
    """Fetch all chunks, decrypt, verify SHA-256 and write atomically."""
    fid = payload["file_id"]
    chunks = int(payload.get("chunks", 0))
    parts: list[bytes] = []
    for idx in range(chunks):
        res = conn.request("file_get", file_id=fid, index=idx)
        parts.append(base64.b64decode(res["data"]))
        if progress:
            progress(idx + 1, chunks)
    blob = b"".join(parts)
    plain = decrypt_file(blob, payload["key"])
    if hashlib.sha256(plain).hexdigest() != payload.get("sha256"):
        raise ValueError("empreinte SHA-256 incorrecte après déchiffrement")
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)) or ".", exist_ok=True)
    tmp = dest_path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(plain)
    os.replace(tmp, dest_path)
    return dest_path


def unique_path(directory: str, filename: str) -> str:
    base = os.path.basename(filename or "fichier")
    base = "".join(c for c in base if c not in '<>:"/\\|?\r\n').strip() or "fichier"
    os.makedirs(directory, exist_ok=True)
    stem, ext = os.path.splitext(base)
    candidate = os.path.join(directory, base)
    n = 1
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem} ({n}){ext}")
        n += 1
    return candidate
