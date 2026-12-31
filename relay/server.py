"""OllChat relay server: WebSocket relay for accounts, friends, groups, DMs and files.

The relay never reads message text or file bytes: envelopes are AES-GCM sealed
by the clients (mode B hybride), the server only authenticates, routes, stores
what must wait (offline mailbox, chunks) and enforces plans/quotas.

Run:
    python relay/server.py --host 0.0.0.0 --port 8787 --db relay.db
    python relay/server.py --self-test report.txt
    python relay/server.py --set-plan alice pro --db relay.db
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from protocol import (  # noqa: E402
    APP_VERSION, CODE_PREFIX, DEFAULT_HOST, DEFAULT_RELAY_PORT, ERROR_MESSAGES,
    MAX_CHUNKS, MAX_FRAME_BYTES, MAX_TEXT_BYTES, PASSWORD_MAX, PASSWORD_MIN,
    PLANS, PROTO_VERSION, make_friend_code, plan_limits, valid_code,
    valid_username,
)
import crypto_core as cc  # noqa: E402

SESSION_TTL = 30 * 86400
RATE_CAPACITY = 180.0
RATE_REFILL = 30.0
CHUNK_RATE_CAPACITY = 120.0
CHUNK_RATE_REFILL = 25.0
MAX_GROUPS_HARD = 1000
NAME_MAX = 60
GROUP_NAME_RE = re.compile(r"^[^\x00-\x1f]{1,60}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    salt BLOB NOT NULL,
    password_hash BLOB NOT NULL,
    pub_key TEXT NOT NULL,
    priv_wrapped TEXT NOT NULL,
    friend_code TEXT NOT NULL UNIQUE,
    plan TEXT NOT NULL DEFAULT 'free',
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    banned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    device_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS friends (
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS friend_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_user TEXT NOT NULL,
    to_user TEXT NOT NULL,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS idx_fr_to ON friend_requests(to_user, status);
CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS group_members (
    group_id TEXT NOT NULL,
    username TEXT NOT NULL,
    joined_at REAL NOT NULL,
    PRIMARY KEY (group_id, username)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    sender TEXT NOT NULL,
    target TEXT NOT NULL,
    client_id TEXT NOT NULL,
    nonce TEXT NOT NULL,
    ct TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (sender, client_id)
);
CREATE INDEX IF NOT EXISTS idx_msg_dm ON messages(kind, sender, target, id);
CREATE INDEX IF NOT EXISTS idx_msg_group ON messages(kind, target, id);
CREATE TABLE IF NOT EXISTS deliveries (
    msg_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (msg_id, username)
);
CREATE INDEX IF NOT EXISTS idx_del_user ON deliveries(username, delivered);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    uploader TEXT NOT NULL,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    chunk_size INTEGER NOT NULL,
    chunks INTEGER NOT NULL,
    to_kind TEXT NOT NULL,
    to_target TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_files_uploader ON files(uploader);
CREATE TABLE IF NOT EXISTS file_chunks (
    file_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (file_id, idx)
);
"""


class ProtocolError(Exception):
    def __init__(self, code: str, message: str | None = None):
        super().__init__(code)
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, code)


def now() -> float:
    return time.time()


class RelayCore:
    """Synchronous data layer + business rules; no I/O to sockets here."""

    def __init__(self, db_path: str):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.db.close()

    # ---------------------------------------------------------------- helpers
    def _user(self, username: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()

    def _require_user(self, username: str) -> sqlite3.Row:
        row = self._user(username)
        if row is None:
            raise ProtocolError("unauthorized")
        if row["banned"]:
            raise ProtocolError("banned")
        return row

    def profile(self, username: str) -> dict:
        row = self._require_user(username)
        lim = plan_limits(row["plan"])
        used = self.db.execute(
            "SELECT COALESCE(SUM(size),0) FROM files WHERE uploader=? AND expires_at>?",
            (username, now()),
        ).fetchone()[0]
        return {
            "username": row["username"],
            "pub_key": row["pub_key"],
            "friend_code": row["friend_code"],
            "plan": row["plan"],
            "plan_label": lim["label"],
            "storage_used": int(used),
            "limits": lim,
        }

    def _are_friends(self, a: str, b: str) -> bool:
        x, y = sorted((a, b))
        return self.db.execute("SELECT 1 FROM friends WHERE a=? AND b=?", (x, y)).fetchone() is not None

    def _is_member(self, group_id: str, username: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM group_members WHERE group_id=? AND username=?", (group_id, username)
        ).fetchone() is not None

    def _group(self, group_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
        if row is None:
            raise ProtocolError("group_not_found")
        return row

    def group_payload(self, group_id: str, viewer: str | None = None) -> dict:
        g = self._group(group_id)
        members = self.db.execute(
            "SELECT gm.username, u.pub_key FROM group_members gm JOIN users u ON u.username=gm.username "
            "WHERE gm.group_id=? ORDER BY gm.joined_at, gm.username",
            (group_id,),
        ).fetchall()
        out = {
            "id": g["id"],
            "name": g["name"],
            "owner": g["owner"],
            "created_at": g["created_at"],
            "members": [{"username": m["username"], "pub_key": m["pub_key"]} for m in members],
        }
        if viewer is not None:
            out["is_member"] = any(m["username"] == viewer for m in members)
        return out

    def _clean_name(self, name: object) -> str:
        if not isinstance(name, str) or not GROUP_NAME_RE.match(name.strip()):
            raise ProtocolError("bad_request", "Nom de groupe invalide (1 à 60 caractères).")
        return name.strip()

    # ---------------------------------------------------------------- accounts
    def register(self, username: object, password: object, pub_key: object, priv_wrapped: object) -> dict:
        if not valid_username(username):
            raise ProtocolError("username_invalid")
        if not isinstance(password, str) or not (PASSWORD_MIN <= len(password) <= PASSWORD_MAX):
            raise ProtocolError("password_weak")
        if not cc.is_hex(str(pub_key or ""), 64):
            raise ProtocolError("bad_request", "Clé publique invalide.")
        if not isinstance(priv_wrapped, dict) or not all(k in priv_wrapped for k in ("salt", "nonce", "ct")):
            raise ProtocolError("bad_request", "Blob de clé invalide.")
        if self._user(username) is not None:
            raise ProtocolError("username_taken")
        salt = os.urandom(16)
        pw_hash = cc.password_hash(password, salt)
        code = make_friend_code()
        while self.db.execute("SELECT 1 FROM users WHERE friend_code=?", (code,)).fetchone():
            code = make_friend_code()
        ts = now()
        try:
            self.db.execute(
                "INSERT INTO users (username, salt, password_hash, pub_key, priv_wrapped, friend_code, plan, created_at, last_seen) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (username, salt, pw_hash, pub_key, json.dumps(priv_wrapped), code, "free", ts, ts),
            )
            self.db.commit()
        except sqlite3.IntegrityError:
            raise ProtocolError("username_taken")
        return self._new_session(username, "")

    def _new_session(self, username: str, device_id: str) -> dict:
        token = secrets.token_hex(32)
        ts = now()
        self.db.execute(
            "INSERT INTO sessions (token_hash, username, created_at, last_seen, device_id) VALUES (?,?,?,?,?)",
            (cc.sha256_hex(token.encode()), username, ts, ts, str(device_id or "")[:64]),
        )
        self.db.commit()
        row = self._require_user(username)
        return {
            "token": token,
            "profile": self.profile(username),
            "priv_wrapped": json.loads(row["priv_wrapped"]),
        }

    def login(self, username: object, password: object, device_id: str = "") -> dict:
        row = self._user(username) if isinstance(username, str) else None
        if row is None or not isinstance(password, str) or not cc.verify_password(password, row["salt"], row["password_hash"]):
            raise ProtocolError("bad_credentials")
        if row["banned"]:
            raise ProtocolError("banned")
        self.db.execute("UPDATE users SET last_seen=? WHERE username=?", (now(), username))
        return self._new_session(username, device_id)

    def auth(self, token: object) -> dict:
        if not isinstance(token, str) or len(token) < 32:
            raise ProtocolError("unauthorized")
        th = cc.sha256_hex(token.encode())
        s = self.db.execute("SELECT * FROM sessions WHERE token_hash=?", (th,)).fetchone()
        if s is None or now() - s["created_at"] > SESSION_TTL:
            raise ProtocolError("unauthorized")
        row = self._require_user(s["username"])
        self.db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now(), th))
        self.db.execute("UPDATE users SET last_seen=? WHERE username=?", (now(), row["username"]))
        self.db.commit()
        return {
            "profile": self.profile(row["username"]),
            "priv_wrapped": json.loads(row["priv_wrapped"]),
        }

    def logout(self, token: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE token_hash=?", (cc.sha256_hex(token.encode()),))
        self.db.commit()

    def delete_account(self, username: str, password: object) -> None:
        row = self._require_user(username)
        if not isinstance(password, str) or not cc.verify_password(password, row["salt"], row["password_hash"]):
            raise ProtocolError("bad_credentials")
        self._purge_files("uploader=?", (username,))
        self.db.execute("DELETE FROM sessions WHERE username=?", (username,))
        self.db.execute("DELETE FROM friends WHERE a=? OR b=?", (username, username))
        self.db.execute("DELETE FROM friend_requests WHERE from_user=? OR to_user=?", (username, username))
        gids = [r["group_id"] for r in self.db.execute(
            "SELECT group_id FROM group_members WHERE username=?", (username,)).fetchall()]
        for gid in gids:
            self.db.execute("DELETE FROM group_members WHERE group_id=? AND username=?", (gid, username))
            rest = self.db.execute(
                "SELECT username FROM group_members WHERE group_id=? ORDER BY joined_at LIMIT 1", (gid,)).fetchone()
            if rest is None:
                self.db.execute("DELETE FROM groups WHERE id=?", (gid,))
            else:
                self.db.execute("UPDATE groups SET owner=? WHERE id=? AND owner=?", (rest["username"], gid, username))
        self.db.execute("DELETE FROM deliveries WHERE username=?", (username,))
        self.db.execute("DELETE FROM users WHERE username=?", (username,))
        self.db.commit()

    # ---------------------------------------------------------------- friends
    def lookup_code(self, code: object) -> dict:
        if not valid_code(code):
            raise ProtocolError("code_not_found")
        row = self.db.execute("SELECT username, friend_code, pub_key FROM users WHERE friend_code=?", (code,)).fetchone()
        if row is None:
            raise ProtocolError("code_not_found")
        return {"username": row["username"], "friend_code": row["friend_code"], "pub_key": row["pub_key"]}

    def friend_request(self, me: str, code: object) -> dict:
        self._require_user(me)
        target = self.lookup_code(code)
        other = target["username"]
        if other == me:
            raise ProtocolError("self_request")
        if self._are_friends(me, other):
            raise ProtocolError("already_friend")
        pend = self.db.execute(
            "SELECT * FROM friend_requests WHERE status='pending' AND ((from_user=? AND to_user=?) OR (from_user=? AND to_user=?))",
            (me, other, other, me),
        ).fetchone()
        if pend is not None:
            if pend["from_user"] == other:
                return self._accept_request(other, me, int(pend["id"]), notify=False) | {"auto_accepted": True}
            raise ProtocolError("request_pending")
        cur = self.db.execute(
            "INSERT INTO friend_requests (from_user, to_user, created_at, status) VALUES (?,?,?, 'pending')",
            (me, other, now()),
        )
        self.db.commit()
        return {"auto_accepted": False, "request_id": int(cur.lastrowid), "to": other,
                "request": {"id": int(cur.lastrowid), "from": me, "pub_key": self._user(me)["pub_key"], "created_at": now()}}

    def _accept_request(self, me: str, other: str, req_id: int, notify: bool = True) -> dict:
        row = self.db.execute("SELECT * FROM friend_requests WHERE id=?", (req_id,)).fetchone()
        if row is None or row["status"] != "pending":
            raise ProtocolError("request_not_found")
        if row["to_user"] != me:
            raise ProtocolError("request_not_found")
        x, y = sorted((me, other))
        ts = now()
        self.db.execute("INSERT OR IGNORE INTO friends (a,b,created_at) VALUES (?,?,?)", (x, y, ts))
        self.db.execute("UPDATE friend_requests SET status='accepted' WHERE id=?", (req_id,))
        self.db.commit()
        fr = self.friend_payload(me, other)
        return {"friend": fr, "friendship": {"username": other, "pub_key": self._user(other)["pub_key"]}}

    def friend_respond(self, me: str, request_id: object, accept: object) -> dict:
        self._require_user(me)
        try:
            rid = int(request_id)
        except (TypeError, ValueError):
            raise ProtocolError("request_not_found")
        row = self.db.execute("SELECT * FROM friend_requests WHERE id=?", (rid,)).fetchone()
        if row is None or row["status"] != "pending" or row["to_user"] != me:
            raise ProtocolError("request_not_found")
        if not accept:
            self.db.execute("UPDATE friend_requests SET status='declined' WHERE id=?", (rid,))
            self.db.commit()
            return {"declined": True, "to": row["from_user"]}
        out = self._accept_request(me, row["from_user"], rid)
        return out

    def friend_payload(self, me: str, other: str, online: set[str] | None = None) -> dict:
        u = self._user(other)
        if u is None:
            raise ProtocolError("code_not_found")
        return {"username": other, "pub_key": u["pub_key"], "last_seen": u["last_seen"], "plan": u["plan"],
                "online": bool(online and other in online)}

    def friends_list(self, me: str, online: set[str] | None = None) -> list[dict]:
        rows = self.db.execute(
            "SELECT CASE WHEN a=? THEN b ELSE a END AS other FROM friends WHERE a=? OR b=?", (me, me, me)
        ).fetchall()
        out = []
        for r in rows:
            u = self._user(r["other"])
            if u is not None:
                out.append({"username": u["username"], "pub_key": u["pub_key"], "last_seen": u["last_seen"],
                            "plan": u["plan"], "online": bool(online and u["username"] in online)})
        return sorted(out, key=lambda x: x["username"])

    def requests_list(self, me: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT r.id, r.from_user, r.created_at, u.pub_key FROM friend_requests r JOIN users u ON u.username=r.from_user "
            "WHERE r.to_user=? AND r.status='pending' ORDER BY r.id DESC", (me,)).fetchall()
        return [{"id": r["id"], "from": r["from_user"], "pub_key": r["pub_key"], "created_at": r["created_at"]} for r in rows]

    def friend_remove(self, me: str, other: object) -> None:
        if not isinstance(other, str):
            raise ProtocolError("bad_request")
        x, y = sorted((me, other))
        self.db.execute("DELETE FROM friends WHERE a=? AND b=?", (x, y))
        self.db.commit()

    # ---------------------------------------------------------------- messages
    def send_message(self, me: str, kind: object, target: object, client_id: object, nonce: object, ct: object,
                     sent_at: object = None) -> dict:
        self._require_user(me)
        if kind not in ("dm", "group"):
            raise ProtocolError("bad_request", "Type de message invalide.")
        if not isinstance(target, str) or not target:
            raise ProtocolError("bad_request", "Destinataire manquant.")
        if not isinstance(client_id, str) or not (1 <= len(client_id) <= 64):
            raise ProtocolError("bad_request", "Identifiant client invalide.")
        if not isinstance(nonce, str) or not isinstance(ct, str) or not nonce or not ct:
            raise ProtocolError("invalid_payload")
        if len(nonce) > 64 or len(ct) > 200_000:
            raise ProtocolError("invalid_payload")
        try:
            cc.b64d(nonce)
            raw = cc.b64d(ct)
        except Exception:
            raise ProtocolError("invalid_payload")
        if len(raw) < cc.TAG_LEN:
            raise ProtocolError("invalid_payload")
        if kind == "dm":
            if target == me or not self._are_friends(me, target):
                raise ProtocolError("not_friend")
            recipients = [target]
        else:
            self._group(target)
            if not self._is_member(target, me):
                raise ProtocolError("group_not_found")
            recipients = [r["username"] for r in self.db.execute(
                "SELECT username FROM group_members WHERE group_id=? AND username<>?", (target, me)).fetchall()]
        dup = self.db.execute("SELECT * FROM messages WHERE sender=? AND client_id=?", (me, client_id)).fetchone()
        if dup is not None:
            return {"seq": dup["id"], "created_at": dup["created_at"], "duplicate": True}
        ts = now()
        cur = self.db.execute(
            "INSERT INTO messages (kind, sender, target, client_id, nonce, ct, created_at) VALUES (?,?,?,?,?,?,?)",
            (kind, me, target, client_id, nonce, ct, ts),
        )
        msg_id = int(cur.lastrowid)
        for r in recipients:
            self.db.execute("INSERT OR IGNORE INTO deliveries (msg_id, username, delivered) VALUES (?,?,0)", (msg_id, r))
        self.db.commit()
        return {"seq": msg_id, "created_at": ts, "recipients": recipients, "duplicate": False}

    def message_row(self, row: sqlite3.Row) -> dict:
        return {"seq": row["id"], "kind": row["kind"], "sender": row["sender"], "target": row["target"],
                "client_id": row["client_id"], "nonce": row["nonce"], "ct": row["ct"], "created_at": row["created_at"]}

    def sync(self, me: str, limit: int = 500) -> dict:
        rows = self.db.execute(
            "SELECT m.* FROM deliveries d JOIN messages m ON m.id=d.msg_id "
            "WHERE d.username=? AND d.delivered=0 ORDER BY m.id LIMIT ?", (me, max(1, min(int(limit), 2000)))).fetchall()
        return {"messages": [self.message_row(r) for r in rows]}

    def ack(self, me: str, ids: object) -> int:
        if not isinstance(ids, list) or len(ids) > 5000:
            raise ProtocolError("bad_request")
        n = 0
        for i in ids:
            try:
                mid = int(i)
            except (TypeError, ValueError):
                continue
            cur = self.db.execute("UPDATE deliveries SET delivered=1 WHERE msg_id=? AND username=?", (mid, me))
            n += cur.rowcount
        self.db.commit()
        return n

    def history(self, me: str, kind: str, target: str, before: int | None = None, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        before = int(before) if before else 2 ** 62
        if kind == "dm":
            rows = self.db.execute(
                "SELECT * FROM messages WHERE kind='dm' AND id<? AND ((sender=? AND target=?) OR (sender=? AND target=?)) "
                "ORDER BY id DESC LIMIT ?", (before, me, target, target, me, limit)).fetchall()
        elif kind == "group":
            if not self._is_member(target, me):
                raise ProtocolError("group_not_found")
            rows = self.db.execute(
                "SELECT * FROM messages WHERE kind='group' AND target=? AND id<? ORDER BY id DESC LIMIT ?",
                (target, before, limit)).fetchall()
        else:
            raise ProtocolError("bad_request")
        return [self.message_row(r) for r in reversed(rows)]

    def mark_delivered_for(self, me: str, msg_ids: list[int]) -> None:
        for mid in msg_ids:
            self.db.execute("UPDATE deliveries SET delivered=1 WHERE msg_id=? AND username=?", (mid, me))
        self.db.commit()

    # ---------------------------------------------------------------- groups
    def _member_count(self, me: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM group_members WHERE username=?", (me,)).fetchone()[0]

    def _group_limit(self, owner: str) -> tuple[int, int]:
        lim = plan_limits(self._user(owner)["plan"] if self._user(owner) else "free")
        return int(lim["max_groups"]), int(lim["max_group_members"])

    def group_create(self, me: str, name: object, members: object, keys: object) -> dict:
        self._require_user(me)
        clean = self._clean_name(name)
        if not isinstance(members, list) or not isinstance(keys, dict):
            raise ProtocolError("bad_request")
        others = [m for m in members if m != me]
        if len(set(others)) != len(others):
            raise ProtocolError("group_members_invalid")
        for m in others:
            if not isinstance(m, str) or not self._are_friends(me, m):
                raise ProtocolError("group_members_invalid")
            k = keys.get(m)
            if not isinstance(k, dict) or not k.get("nonce") or not k.get("ct"):
                raise ProtocolError("group_members_invalid")
            try:
                cc.b64d(k["nonce"]); cc.b64d(k["ct"])
            except Exception:
                raise ProtocolError("group_members_invalid")
        max_groups, max_members = self._group_limit(me)
        if self._member_count(me) >= max_groups:
            raise ProtocolError("group_limit")
        if 1 + len(others) > max_members:
            raise ProtocolError("group_full")
        gid = secrets.token_hex(8)
        ts = now()
        self.db.execute("INSERT INTO groups (id, name, owner, created_at) VALUES (?,?,?,?)", (gid, clean, me, ts))
        self.db.execute("INSERT INTO group_members (group_id, username, joined_at) VALUES (?,?,?)", (gid, me, ts))
        for i, m in enumerate(others, start=1):
            self.db.execute("INSERT INTO group_members (group_id, username, joined_at) VALUES (?,?,?)", (gid, m, ts + i * 1e-6))
        self.db.commit()
        return {"group": self.group_payload(gid, me), "keys": {m: keys[m] for m in others}}

    def _group_owner_or_raise(self, me: str, group_id: str) -> sqlite3.Row:
        g = self._group(group_id)
        if g["owner"] != me:
            raise ProtocolError("group_not_found")
        return g

    def group_add(self, me: str, group_id: str, members: object, keys: object) -> dict:
        self._require_user(me)
        self._group_owner_or_raise(me, group_id)
        if not isinstance(members, list) or not isinstance(keys, dict) or not members:
            raise ProtocolError("group_members_invalid")
        max_groups, max_members = self._group_limit(me)
        current = {r["username"] for r in self.db.execute(
            "SELECT username FROM group_members WHERE group_id=?", (group_id,)).fetchall()}
        new = [m for m in members if m not in current]
        if not new or len(new) != len(members):
            raise ProtocolError("group_members_invalid")
        for m in new:
            if not isinstance(m, str) or not self._are_friends(me, m):
                raise ProtocolError("group_members_invalid")
            k = keys.get(m)
            if not isinstance(k, dict) or not k.get("nonce") or not k.get("ct"):
                raise ProtocolError("group_members_invalid")
        if len(current) + len(new) > max_members:
            raise ProtocolError("group_full")
        ts = now()
        for i, m in enumerate(new):
            if self._member_count(m) >= max_groups:
                raise ProtocolError("group_limit", f"{m} a atteint sa limite de groupes.")
            self.db.execute("INSERT INTO group_members (group_id, username, joined_at) VALUES (?,?,?)", (group_id, m, ts + i * 1e-6))
        self.db.commit()
        return {"added": new, "group": self.group_payload(group_id, me), "keys": {m: keys[m] for m in new}}

    def group_remove(self, me: str, group_id: str, username: object) -> dict:
        self._require_user(me)
        self._group_owner_or_raise(me, group_id)
        if username == me or not isinstance(username, str) or not self._is_member(group_id, username):
            raise ProtocolError("group_members_invalid")
        self.db.execute("DELETE FROM group_members WHERE group_id=? AND username=?", (group_id, username))
        self.db.commit()
        return {"removed": username, "group": self.group_payload(group_id, me)}

    def group_leave(self, me: str, group_id: str) -> dict:
        self._require_user(me)
        g = self._group(group_id)
        if not self._is_member(group_id, me):
            raise ProtocolError("group_not_found")
        self.db.execute("DELETE FROM group_members WHERE group_id=? AND username=?", (group_id, me))
        rest = self.db.execute(
            "SELECT username FROM group_members WHERE group_id=? ORDER BY joined_at LIMIT 1", (group_id,)).fetchone()
        if rest is None:
            self.db.execute("DELETE FROM groups WHERE id=?", (group_id,))
            self.db.execute("DELETE FROM messages WHERE kind='group' AND target=?", (group_id,))
            self.db.execute("DELETE FROM files WHERE to_kind='group' AND to_target=?", (group_id,))
            self.db.commit()
            return {"deleted": True, "group_id": group_id}
        if g["owner"] == me:
            self.db.execute("UPDATE groups SET owner=? WHERE id=?", (rest["username"], group_id))
        self.db.commit()
        return {"deleted": False, "group_id": group_id, "group": self.group_payload(group_id, rest["username"])}

    def group_rename(self, me: str, group_id: str, name: object) -> dict:
        self._require_user(me)
        self._group_owner_or_raise(me, group_id)
        clean = self._clean_name(name)
        self.db.execute("UPDATE groups SET name=? WHERE id=?", (clean, group_id))
        self.db.commit()
        return {"group": self.group_payload(group_id, me)}

    def groups_list(self, me: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT g.id FROM groups g JOIN group_members gm ON gm.group_id=g.id WHERE gm.username=? ORDER BY g.created_at",
            (me,)).fetchall()
        out = []
        for r in rows:
            p = self.group_payload(r["id"], me)
            out.append(p)
        return out

    # ---------------------------------------------------------------- files
    def purge_expired(self) -> dict:
        ts = now()
        rows = self.db.execute("SELECT id, uploader, size FROM files WHERE expires_at<=?", (ts,)).fetchall()
        for r in rows:
            self.db.execute("DELETE FROM file_chunks WHERE file_id=?", (r["id"],))
            self.db.execute("DELETE FROM files WHERE id=?", (r["id"],))
        self.db.execute("DELETE FROM sessions WHERE created_at<?", (ts - SESSION_TTL,))
        self.db.commit()
        return {"files": len(rows), "bytes": sum(r["size"] for r in rows)}

    def _purge_files(self, where: str, args: tuple) -> None:
        rows = self.db.execute(f"SELECT id FROM files WHERE {where}", args).fetchall()
        for r in rows:
            self.db.execute("DELETE FROM file_chunks WHERE file_id=?", (r["id"],))
            self.db.execute("DELETE FROM files WHERE id=?", (r["id"],))
        self.db.commit()

    def _can_access_file(self, me: str, f: sqlite3.Row) -> bool:
        if f["uploader"] == me:
            return True
        if f["to_kind"] == "dm":
            return f["to_target"] == me
        if f["to_kind"] == "group":
            return self._is_member(f["to_target"], me)
        return False

    def file_begin(self, me: str, name: object, size: object, sha256: object, to_kind: object, to_target: object) -> dict:
        user = self._require_user(me)
        lim = plan_limits(user["plan"])
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise ProtocolError("bad_request", "Nom de fichier invalide.")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ProtocolError("bad_request", "Taille de fichier invalide.")
        if size > int(lim["max_file"]):
            raise ProtocolError("file_too_large")
        if not cc.is_hex(str(sha256 or ""), 64):
            raise ProtocolError("bad_request", "Empreinte SHA-256 invalide.")
        if to_kind == "dm":
            if not isinstance(to_target, str) or not self._are_friends(me, to_target):
                raise ProtocolError("not_friend")
        elif to_kind == "group":
            if not isinstance(to_target, str) or not self._is_member(to_target, me):
                raise ProtocolError("group_not_found")
        else:
            raise ProtocolError("bad_request", "Destinataire de fichier invalide.")
        chunks = (size + cc_chunk_size() - 1) // cc_chunk_size()
        if chunks > MAX_CHUNKS:
            raise ProtocolError("file_too_large", "Fichier trop découpé, réduis la taille.")
        used = self.db.execute("SELECT COALESCE(SUM(size),0) FROM files WHERE uploader=? AND expires_at>?", (me, now())).fetchone()[0]
        if int(used) + size > int(lim["max_storage"]):
            raise ProtocolError("storage_full")
        fid = secrets.token_hex(12)
        ts = now()
        expires = ts + int(lim["file_days"]) * 86400
        self.db.execute(
            "INSERT INTO files (id, uploader, name, size, sha256, chunk_size, chunks, to_kind, to_target, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (fid, me, os.path.basename(name.strip()), size, sha256, cc_chunk_size(), chunks, to_kind, to_target, ts, expires),
        )
        self.db.commit()
        return {"file_id": fid, "chunk_size": cc_chunk_size(), "chunks": chunks, "expires_at": expires}

    def file_chunk(self, me: str, file_id: object, index: object, data: object) -> dict:
        f = self.db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if f is None or f["uploader"] != me:
            raise ProtocolError("file_not_found")
        if f["completed"]:
            raise ProtocolError("bad_request", "Fichier déjà terminé.")
        try:
            idx = int(index)
            raw = cc.b64d(data)
        except Exception:
            raise ProtocolError("bad_request", "Morceau invalide.")
        if idx < 0 or idx >= f["chunks"] or len(raw) > f["chunk_size"]:
            raise ProtocolError("bad_request", "Morceau hors limites.")
        if idx == f["chunks"] - 1:
            expected = f["size"] - idx * f["chunk_size"]
        else:
            expected = f["chunk_size"]
        if len(raw) != expected:
            raise ProtocolError("bad_request", "Taille de morceau incorrecte.")
        self.db.execute("INSERT OR REPLACE INTO file_chunks (file_id, idx, data) VALUES (?,?,?)", (f["id"], idx, raw))
        self.db.commit()
        got = self.db.execute("SELECT COUNT(*) FROM file_chunks WHERE file_id=?", (f["id"],)).fetchone()[0]
        return {"received": got, "chunks": f["chunks"]}

    def file_complete(self, me: str, file_id: object) -> dict:
        f = self.db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if f is None or f["uploader"] != me:
            raise ProtocolError("file_not_found")
        got = self.db.execute("SELECT COUNT(*) FROM file_chunks WHERE file_id=?", (f["id"],)).fetchone()[0]
        if got != f["chunks"]:
            raise ProtocolError("bad_request", f"Fichier incomplet ({got}/{f['chunks']} morceaux).")
        self.db.execute("UPDATE files SET completed=1 WHERE id=?", (f["id"],))
        self.db.commit()
        return {"file": self.file_meta(f["id"])}

    def file_meta(self, file_id: str) -> dict:
        f = self.db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if f is None:
            raise ProtocolError("file_not_found")
        return {"file_id": f["id"], "name": f["name"], "size": f["size"], "sha256": f["sha256"],
                "chunks": f["chunks"], "chunk_size": f["chunk_size"], "uploader": f["uploader"],
                "to_kind": f["to_kind"], "to_target": f["to_target"], "completed": bool(f["completed"]),
                "expires_at": f["expires_at"]}

    def file_get(self, me: str, file_id: object, index: object) -> dict:
        self._require_user(me)
        f = self.db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if f is None or f["expires_at"] <= now():
            raise ProtocolError("file_not_found")
        if not self._can_access_file(me, f):
            raise ProtocolError("file_forbidden")
        if not f["completed"]:
            raise ProtocolError("file_not_found")
        try:
            idx = int(index)
        except (TypeError, ValueError):
            raise ProtocolError("bad_request")
        if idx < 0 or idx >= f["chunks"]:
            raise ProtocolError("file_not_found")
        row = self.db.execute("SELECT data FROM file_chunks WHERE file_id=? AND idx=?", (file_id, idx)).fetchone()
        if row is None:
            raise ProtocolError("file_not_found")
        return {"index": idx, "data": base64.b64encode(row["data"]).decode("ascii"), "chunks": f["chunks"]}

    # ---------------------------------------------------------------- admin
    def set_plan(self, username: str, plan: str) -> bool:
        if plan not in PLANS:
            raise ProtocolError("bad_request", "Offre inconnue (free|pro).")
        cur = self.db.execute("UPDATE users SET plan=? WHERE username=?", (plan, username))
        self.db.commit()
        return cur.rowcount > 0

    def stats(self) -> dict:
        def one(q: str) -> int:
            return int(self.db.execute(q).fetchone()[0])
        return {
            "users": one("SELECT COUNT(*) FROM users"),
            "friendships": one("SELECT COUNT(*) FROM friends"),
            "groups": one("SELECT COUNT(*) FROM groups"),
            "messages": one("SELECT COUNT(*) FROM messages"),
            "pending_deliveries": one("SELECT COUNT(*) FROM deliveries WHERE delivered=0"),
            "files": one("SELECT COUNT(*) FROM files"),
            "file_bytes": one("SELECT COALESCE(SUM(size),0) FROM files"),
        }


def cc_chunk_size() -> int:
    from protocol import CHUNK_RAW
    return CHUNK_RAW


# ======================================================================
# Async transport
# ======================================================================

class Conn:
    """One authenticated (or not yet) WebSocket connection."""

    def __init__(self, ws: Any):
        self.ws = ws
        self.username: str | None = None
        self.token: str | None = None
        self.send_lock = asyncio.Lock()
        self.tokens = RATE_CAPACITY
        self.last_refill = time.monotonic()
        self.chunk_tokens = CHUNK_RATE_CAPACITY
        self.chunk_last = time.monotonic()

    async def send(self, payload: dict) -> None:
        async with self.send_lock:
            await self.ws.send(json.dumps(payload, separators=(",", ":")))

    def allow(self, cost: float = 1.0) -> bool:
        t = time.monotonic()
        self.tokens = min(RATE_CAPACITY, self.tokens + (t - self.last_refill) * RATE_REFILL)
        self.last_refill = t
        if self.tokens < cost:
            return False
        self.tokens -= cost
        return True

    def allow_chunk(self) -> bool:
        t = time.monotonic()
        self.chunk_tokens = min(CHUNK_RATE_CAPACITY, self.chunk_tokens + (t - self.chunk_last) * CHUNK_RATE_REFILL)
        self.chunk_last = t
        if self.chunk_tokens < 1:
            return False
        self.chunk_tokens -= 1
        return True


class RelayApp:
    def __init__(self, core: RelayCore, host: str = DEFAULT_HOST, port: int = DEFAULT_RELAY_PORT):
        self.core = core
        self.host = host
        self.port = port
        self.online: dict[str, set[Conn]] = {}
        self._cleanup_task: asyncio.Task | None = None
        self.stats = {"connections": 0, "requests": 0, "errors": 0}

    # ---------------------------------------------------------------- delivery
    def is_online(self, username: str) -> bool:
        return bool(self.online.get(username))

    async def send_to(self, username: str, payload: dict) -> int:
        conns = list(self.online.get(username, ()))
        sent = 0
        for c in conns:
            try:
                await c.send(payload)
                sent += 1
            except Exception:
                self.online.get(username, set()).discard(c)
        return sent

    async def broadcast_many(self, usernames: list[str], payload: dict) -> None:
        for u in usernames:
            await self.send_to(u, payload)

    def friend_usernames(self, me: str) -> list[str]:
        return [f["username"] for f in self.core.friends_list(me)]

    def group_member_names(self, group_id: str) -> list[str]:
        return [r["username"] for r in self.core.db.execute(
            "SELECT username FROM group_members WHERE group_id=?", (group_id,)).fetchall()]

    # ---------------------------------------------------------------- connection
    async def handler(self, ws: Any) -> None:
        conn = Conn(ws)
        self.stats["connections"] += 1
        first = True
        try:
            async for raw in ws:
                self.stats["requests"] += 1
                if not isinstance(raw, str):
                    continue
                if len(raw) > MAX_FRAME_BYTES:
                    await conn.send({"ok": False, "error": "bad_request", "message": "Trame trop grande."})
                    continue
                try:
                    frame = json.loads(raw)
                    if not isinstance(frame, dict):
                        raise ValueError
                except Exception:
                    await conn.send({"ok": False, "error": "bad_request", "message": "JSON invalide."})
                    self.stats["errors"] += 1
                    continue
                req_id = frame.get("id")
                op = frame.get("op")
                if not isinstance(op, str) or len(op) > 40:
                    await conn.send({"id": req_id, "ok": False, "error": "bad_request", "message": "Opération invalide."})
                    continue
                if not conn.allow():
                    payload = {"id": req_id, "ok": False, "error": "rate_limited", "message": ERROR_MESSAGES["rate_limited"]}
                    if op == "file_chunk":
                        await conn.send(payload)
                    else:
                        await conn.send(payload)
                    continue
                try:
                    result = await self.dispatch(conn, op, frame, first)
                    first = False
                except ProtocolError as e:
                    self.stats["errors"] += 1
                    await conn.send({"id": req_id, "ok": False, "error": e.code, "message": e.message})
                except Exception as e:  # pragma: no cover - defensive
                    self.stats["errors"] += 1
                    await conn.send({"id": req_id, "ok": False, "error": "server_error", "message": ERROR_MESSAGES["server_error"]})
                    if os.environ.get("OLLCHAT_DEBUG"):
                        import traceback
                        traceback.print_exc()
                else:
                    if result is not None:
                        await conn.send({"id": req_id, "ok": True, **(result if isinstance(result, dict) else {"result": result})})
        except Exception:
            pass
        finally:
            await self.on_disconnect(conn)

    async def on_disconnect(self, conn: Conn) -> None:
        u = conn.username
        if not u:
            return
        conns = self.online.get(u)
        if conns is not None:
            conns.discard(conn)
            if not conns:
                self.online.pop(u, None)
                ts = now()
                with contextlib.suppress(Exception):
                    self.core.db.execute("UPDATE users SET last_seen=? WHERE username=?", (ts, u))
                    self.core.db.commit()
                await self.broadcast_many(self.friend_usernames(u), {"event": "presence", "username": u, "online": False, "last_seen": ts})

    def _bind(self, conn: Conn, username: str, token: str | None) -> bool:
        """Attach connection to a user; return True when this is the first live connection."""
        was_offline = not self.is_online(username)
        conn.username = username
        conn.token = token
        self.online.setdefault(username, set()).add(conn)
        return was_offline

    async def after_connect(self, conn: Conn, username: str) -> None:
        await self.broadcast_many(self.friend_usernames(username), {"event": "presence", "username": username, "online": True, "last_seen": now()})
        # Deliver anything waiting right away so the client does not need to poll.
        pending = self.core.sync(username)
        if pending["messages"]:
            await conn.send({"event": "sync", "messages": pending["messages"]})
        # Presence/requests refresh for this connection is done by the client calling friends_list.

    # ---------------------------------------------------------------- dispatch
    async def dispatch(self, conn: Conn, op: str, f: dict, first: bool) -> Any:
        core = self.core
        if op == "ping":
            return {"pong": True, "time": now(), "version": APP_VERSION, "protocol": PROTO_VERSION}
        if op == "register":
            res = await asyncio.to_thread(core.register, f.get("username"), f.get("password"), f.get("pub_key"), f.get("priv_wrapped"))
            first_conn = self._bind(conn, res["profile"]["username"], res["token"])
            if first_conn:
                await self.after_connect(conn, res["profile"]["username"])
            return res
        if op == "login":
            res = await asyncio.to_thread(core.login, f.get("username"), f.get("password"), str(f.get("device_id", "")))
            first_conn = self._bind(conn, res["profile"]["username"], res["token"])
            if first_conn:
                await self.after_connect(conn, res["profile"]["username"])
            return res
        if op == "auth":
            res = await asyncio.to_thread(core.auth, f.get("token"))
            first_conn = self._bind(conn, res["profile"]["username"], f.get("token"))
            if first_conn:
                await self.after_connect(conn, res["profile"]["username"])
            return res
        # ------------------------------------------------------------------ authed
        if conn.username is None:
            raise ProtocolError("unauthorized")
        me = conn.username
        online = set(self.online.keys())
        if op == "logout":
            if conn.token:
                core.logout(conn.token)
            return {"bye": True}
        if op == "me":
            return {"profile": core.profile(me)}
        if op == "lookup_code":
            return {"user": core.lookup_code(f.get("code"))}
        if op == "friend_request":
            res = await asyncio.to_thread(core.friend_request, me, f.get("code"))
            if res.get("auto_accepted"):
                await self._notify_friend_accepted(me, res["friendship"]["username"], res.get("request_id"))
                res["friends"] = core.friends_list(me, set(self.online.keys()))
            else:
                await self.send_to(res["to"], {"event": "friend_request", "request": res["request"]})
            return res
        if op == "friend_respond":
            row = core.db.execute("SELECT * FROM friend_requests WHERE id=?", (int(f.get("request_id", 0)) if str(f.get("request_id", "")).lstrip("-").isdigit() else -1,)).fetchone()
            if row is None or row["to_user"] != me or row["status"] != "pending":
                raise ProtocolError("request_not_found")
            from_user = row["from_user"]
            accept = bool(f.get("accept"))
            res = await asyncio.to_thread(core.friend_respond, me, f.get("request_id"), accept)
            if accept:
                await self._notify_friend_accepted(me, from_user)
                res["friends"] = core.friends_list(me, set(self.online.keys()))
            else:
                await self.send_to(from_user, {"event": "friend_declined", "username": me})
            return res
        if op == "friends_list":
            return {"friends": core.friends_list(me, set(self.online.keys()))}
        if op == "requests_list":
            return {"requests": core.requests_list(me)}
        if op == "friend_remove":
            other = f.get("username")
            await asyncio.to_thread(core.friend_remove, me, other)
            if isinstance(other, str):
                await self.send_to(other, {"event": "friend_removed", "username": me})
            return {"removed": other}
        if op == "send":
            res = await asyncio.to_thread(core.send_message, me, f.get("kind"), f.get("target"), f.get("client_id"),
                                          f.get("nonce"), f.get("ct"))
            if not res.get("duplicate"):
                msg = {"seq": res["seq"], "kind": f.get("kind"), "sender": me, "target": f.get("target"),
                       "client_id": f.get("client_id"), "nonce": f.get("nonce"), "ct": f.get("ct"),
                       "created_at": res["created_at"]}
                await self.broadcast_many(res.get("recipients", []), {"event": "message", "message": msg})
            return {"seq": res["seq"], "created_at": res["created_at"], "duplicate": res.get("duplicate", False)}
        if op == "sync":
            return core.sync(me, f.get("limit", 500))
        if op == "ack":
            return {"acked": core.ack(me, f.get("ids"))}
        if op == "history":
            return {"messages": core.history(me, f.get("kind"), f.get("target"), f.get("before"), f.get("limit", 50))}
        if op == "typing":
            await self._relay_ephemeral(me, f, {"event": "typing", "from": me, "to_kind": f.get("to_kind"), "to": f.get("to")})
            return {"sent": True}
        if op == "read":
            await self._relay_ephemeral(me, f, {"event": "read", "from": me, "to_kind": f.get("peer_kind"),
                                                 "peer": f.get("peer"), "up_to": f.get("up_to")})
            return {"sent": True}
        if op == "group_create":
            res = await asyncio.to_thread(core.group_create, me, f.get("name"), f.get("members"), f.get("keys"))
            g = res["group"]
            for m in g["members"]:
                if m["username"] == me:
                    continue
                k = res["keys"].get(m["username"])
                await self.send_to(m["username"], {"event": "group_added", "group": g, "key": k})
            return res
        if op == "group_add":
            res = await asyncio.to_thread(core.group_add, me, f.get("group_id"), f.get("members"), f.get("keys"))
            g = res["group"]
            for m in res["added"]:
                await self.send_to(m, {"event": "group_added", "group": g, "key": res["keys"][m]})
            for m in g["members"]:
                if m["username"] != me and m["username"] not in res["added"]:
                    await self.send_to(m["username"], {"event": "group_update", "group": g})
            return res
        if op == "group_remove":
            res = await asyncio.to_thread(core.group_remove, me, f.get("group_id"), f.get("username"))
            await self.send_to(res["removed"], {"event": "group_removed", "group_id": f.get("group_id")})
            for m in res["group"]["members"]:
                if m["username"] != me:
                    await self.send_to(m["username"], {"event": "group_update", "group": res["group"]})
            return res
        if op == "group_leave":
            gid = f.get("group_id")
            members_before = self.group_member_names(gid) if isinstance(gid, str) else []
            res = await asyncio.to_thread(core.group_leave, me, gid)
            for m in members_before:
                if m == me:
                    continue
                if res.get("deleted"):
                    await self.send_to(m, {"event": "group_removed", "group_id": gid})
                else:
                    await self.send_to(m, {"event": "group_update", "group": res["group"]})
            return res
        if op == "group_rename":
            res = await asyncio.to_thread(core.group_rename, me, f.get("group_id"), f.get("name"))
            for m in res["group"]["members"]:
                if m["username"] != me:
                    await self.send_to(m["username"], {"event": "group_update", "group": res["group"]})
            return res
        if op == "groups_list":
            return {"groups": core.groups_list(me)}
        if op == "file_begin":
            return await asyncio.to_thread(core.file_begin, me, f.get("name"), f.get("size"), f.get("sha256"),
                                           f.get("to_kind"), f.get("to_target"))
        if op == "file_chunk":
            if not conn.allow_chunk():
                raise ProtocolError("rate_limited")
            return await asyncio.to_thread(core.file_chunk, me, f.get("file_id"), f.get("index"), f.get("data"))
        if op == "file_complete":
            return await asyncio.to_thread(core.file_complete, me, f.get("file_id"))
        if op == "file_get":
            return await asyncio.to_thread(core.file_get, me, f.get("file_id"), f.get("index"))
        if op == "file_info":
            frow = core.db.execute("SELECT * FROM files WHERE id=?", (f.get("file_id"),)).fetchone()
            if frow is None or frow["expires_at"] <= now():
                raise ProtocolError("file_not_found")
            if not core._can_access_file(me, frow):
                raise ProtocolError("file_forbidden")
            return {"file": core.file_meta(f["file_id"])}
        if op == "delete_account":
            if isinstance(conn.username, str):
                old_friends = self.friend_usernames(me)
                old_groups = [g["id"] for g in core.groups_list(me)]
                await asyncio.to_thread(core.delete_account, me, f.get("password"))
                for u in old_friends:
                    await self.send_to(u, {"event": "friend_removed", "username": me})
                for gid in old_groups:
                    for m in self.group_member_names(gid):
                        await self.send_to(m, {"event": "group_removed", "group_id": gid})
                return {"deleted": True}
        raise ProtocolError("bad_request", f"Opération inconnue : {op}")

    async def _notify_friend_accepted(self, me: str, other: str, req_id: int | None = None) -> None:
        core = self.core
        payload_me = {"event": "friend_accepted", "username": other, "pub_key": core._user(other)["pub_key"]}
        payload_other = {"event": "friend_accepted", "username": me, "pub_key": core._user(me)["pub_key"]}
        await self.send_to(other, payload_other)
        await self.send_to(me, payload_me)

    async def _relay_ephemeral(self, me: str, f: dict, payload: dict) -> None:
        kind = f.get("to_kind") if "to_kind" in f else f.get("peer_kind")
        target = f.get("to") if "to" in f else f.get("peer")
        if kind == "dm":
            if isinstance(target, str) and self.core._are_friends(me, target):
                await self.send_to(target, payload)
        elif kind == "group":
            if isinstance(target, str) and self.core._is_member(target, me):
                for m in self.group_member_names(target):
                    if m != me:
                        await self.send_to(m, payload)

    # ---------------------------------------------------------------- lifecycle
    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(300)
            with contextlib.suppress(Exception):
                self.core.purge_expired()

    async def serve(self) -> None:
        from websockets.asyncio.server import serve
        async with serve(self.handler, self.host, self.port, max_size=MAX_FRAME_BYTES, ping_interval=20, ping_timeout=20):
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            await asyncio.Future()


# ======================================================================
# Self-test
# ======================================================================

def run_self_test(report_path: str | None) -> int:
    """Boot an in-process relay on an ephemeral port and run a full scenario."""
    import tempfile
    import threading
    from websockets.sync.client import connect as sconnect

    tmpdir = tempfile.mkdtemp(prefix="ollchat-selftest-")
    db_path = os.path.join(tmpdir, "relay.db")
    lines: list[str] = []
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))
        lines.append(f"[{'OK' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))

    holder: dict[str, Any] = {}

    def runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        core = RelayCore(db_path)
        app = RelayApp(core, "127.0.0.1", 0)
        holder["loop"], holder["core"], holder["app"] = loop, core, app

        async def main() -> None:
            from websockets.asyncio.server import serve
            async with serve(app.handler, "127.0.0.1", 0, max_size=MAX_FRAME_BYTES) as server:
                holder["port"] = server.sockets[0].getsockname()[1]
                holder["ready"].set()
                while not holder["stop"].is_set():
                    await asyncio.sleep(0.1)

        try:
            loop.run_until_complete(main())
        finally:
            loop.close()

    holder["ready"] = threading.Event()
    holder["stop"] = threading.Event()
    th = threading.Thread(target=runner, daemon=True)
    th.start()
    if not holder["ready"].wait(15):
        check("relay boot", False, "timeout")
        _write_report(report_path, lines, results)
        return 1
    port = holder["port"]
    url = f"ws://127.0.0.1:{port}"

    class C:
        def __init__(self) -> None:
            self.ws = sconnect(url, max_size=MAX_FRAME_BYTES, open_timeout=10, legacy=True)
            self.n = 0
            self.events: list[dict] = []

        def call(self, op: str, **kw: Any) -> dict:
            self.n += 1
            rid = self.n
            self.ws.send(json.dumps({"id": rid, "op": op, **kw}))
            while True:
                msg = json.loads(self.ws.recv(timeout=20))
                if msg.get("event"):
                    self.events.append(msg)
                elif msg.get("id") == rid:
                    return msg

        def drain(self, wait: float = 0.35) -> list[dict]:
            import time as _t
            end = _t.time() + wait
            while _t.time() < end:
                try:
                    msg = json.loads(self.ws.recv(timeout=0.05))
                except TimeoutError:
                    break
                except Exception:
                    break
                if msg.get("event"):
                    self.events.append(msg)
            return self.events

        def wait_event(self, name: str, timeout: float = 4.0) -> dict | None:
            import time as _t
            end = _t.time() + timeout
            while _t.time() < end:
                for ev in self.events:
                    if ev.get("event") == name:
                        return ev
                try:
                    msg = json.loads(self.ws.recv(timeout=0.2))
                except TimeoutError:
                    continue
                except Exception:
                    break
                if msg.get("event"):
                    self.events.append(msg)
            for ev in self.events:
                if ev.get("event") == name:
                    return ev
            return None

        def close(self) -> None:
            with contextlib.suppress(Exception):
                self.ws.close()

    created: list[C] = []
    try:
        # --- crypto primitives (client side) -----------------------------
        priv_a, pub_a = cc.new_identity()
        priv_b, pub_b = cc.new_identity()
        ka = cc.pair_key(priv_a, pub_b, pub_a)
        kb = cc.pair_key(priv_b, pub_a, pub_b)
        check("crypto pair key matches", ka == kb and len(ka) == 32)
        wrapped = cc.wrap_private(priv_a, "motdepasse-test")
        check("private key wrap roundtrip", cc.unwrap_private(wrapped, "motdepasse-test") == priv_a)
        nonce, ct = cc.seal(ka, b"bonjour chiffre")
        check("AEAD roundtrip", cc.open_seal(kb, nonce, ct) == b"bonjour chiffre")

        # --- registration / login ----------------------------------------
        alice = C(); created.append(alice)
        r = alice.call("register", username="alice", password="motdepasse-alice",
                       pub_key=pub_a.hex(), priv_wrapped=wrapped)
        check("register alice", r.get("ok") is True and r["profile"]["username"] == "alice",
              str(r.get("error", "")))
        alice_token = r.get("token", "")
        alice_code = r["profile"]["friend_code"]
        check("friend code format", alice_code.startswith("SWBS-") and len(alice_code) == 14, alice_code)

        r = alice.call("register", username="alice", password="motdepasse-alice",
                       pub_key=pub_a.hex(), priv_wrapped=wrapped)
        check("duplicate username refused", r.get("error") == "username_taken")

        bob = C(); created.append(bob)
        r = bob.call("register", username="bob", password="motdepasse-bob",
                     pub_key=pub_b.hex(), priv_wrapped=wrapped)
        bob_token = r.get("token", "")
        bob_code = r["profile"]["friend_code"]
        check("register bob", r.get("ok") is True)

        bad = C(); created.append(bad)
        r = bad.call("login", username="alice", password="mauvais")
        check("bad password refused", r.get("error") == "bad_credentials")
        r = bad.call("friends_list")
        check("unauthenticated refused", r.get("error") == "unauthorized")
        bad.close()

        # --- friends ------------------------------------------------------
        r = bob.call("lookup_code", code=alice_code)
        check("lookup friend code", r.get("ok") is True and r["user"]["username"] == "alice")
        r = bob.call("friend_request", code="SWBS-0000-0000")
        check("unknown code refused", r.get("error") == "code_not_found")
        r = bob.call("friend_request", code=alice_code)
        check("bob sends friend request", r.get("ok") is True and r.get("auto_accepted") is False)
        ev = alice.wait_event("friend_request")
        check("alice receives friend_request event", ev is not None and ev["request"]["from"] == "bob")
        req_id = ev["request"]["id"] if ev else 0
        r = alice.call("friend_respond", request_id=req_id, accept=True)
        check("alice accepts request", r.get("ok") is True and r["friend"]["username"] == "bob")
        ev = bob.wait_event("friend_accepted")
        check("bob receives friend_accepted event", ev is not None and ev["username"] == "alice")
        r = alice.call("friends_list")
        online_map = {x["username"]: x for x in r["friends"]}
        check("friends list includes bob online", "bob" in online_map and online_map["bob"]["online"] is True)
        r = bob.call("friend_request", code=alice_code)
        check("double friend refused", r.get("error") == "already_friend")

        # --- presence / typing -------------------------------------------
        alice.events.clear(); bob.events.clear()
        third = C(); created.append(third)
        tpriv, tpub = cc.new_identity()
        r = third.call("register", username="carol", password="motdepasse-carol",
                       pub_key=tpub.hex(), priv_wrapped=wrapped)
        carol_code = r["profile"]["friend_code"]
        r = bob.call("typing", to_kind="dm", to="alice")
        ev = alice.wait_event("typing")
        check("typing event relayed", ev is not None and ev["from"] == "bob")

        # --- offline DM: alice disconnects, bob sends, alice reconnects --
        alice.close()
        import time as _t
        _t.sleep(0.4)
        ev = bob.wait_event("presence")
        # presence may have been consumed; verify via friends_list instead
        r = bob.call("friends_list")
        st = {x["username"]: x for x in r["friends"]}
        check("presence offline visible", st.get("alice", {}).get("online") is False)
        client_id = secrets.token_hex(8)
        payload = json.dumps({"type": "text", "text": "message hors ligne", "sent_at": now()}).encode()
        n1, c1 = cc.seal(ka, payload)
        r = bob.call("send", kind="dm", target="alice", client_id=client_id, nonce=n1, ct=c1)
        check("offline send stored", r.get("ok") is True and r.get("duplicate") is False)
        offline_seq = r.get("seq")
        r = bob.call("send", kind="dm", target="alice", client_id=client_id, nonce=n1, ct=c1)
        check("duplicate send idempotent", r.get("ok") is True and r.get("duplicate") is True and r.get("seq") == offline_seq)

        alice2 = C(); created.append(alice2)
        r = alice2.call("auth", token=alice_token)
        check("auth with token", r.get("ok") is True and r["profile"]["username"] == "alice")
        # sync either arrives as event or via explicit call
        msgs = []
        ev = alice2.wait_event("sync", timeout=1.5)
        if ev:
            msgs = ev["messages"]
        if not msgs:
            r = alice2.call("sync")
            msgs = r.get("messages", [])
        check("offline message delivered on reconnect", len(msgs) == 1 and msgs[0]["client_id"] == client_id,
              f"{len(msgs)} message(s)")
        if msgs:
            opened = cc.open_seal(ka, msgs[0]["nonce"], msgs[0]["ct"])
            check("offline message decrypts", json.loads(opened)["text"] == "message hors ligne")
            r = alice2.call("ack", ids=[msgs[0]["seq"]])
            check("ack marks delivered", r.get("acked") == 1)
            r = alice2.call("sync")
            check("no message after ack", r.get("messages") == [])

        # --- online DM ----------------------------------------------------
        alice2.events.clear(); bob.events.clear()
        cid2 = secrets.token_hex(8)
        n2, c2 = cc.seal(ka, json.dumps({"type": "text", "text": "salut en direct"}).encode())
        r = alice2.call("send", kind="dm", target="bob", client_id=cid2, nonce=n2, ct=c2)
        check("online send accepted", r.get("ok") is True)
        ev = bob.wait_event("message")
        check("online DM pushed", ev is not None and ev["message"]["sender"] == "alice" and ev["message"]["client_id"] == cid2)
        if ev:
            check("online DM decrypts", cc.open_seal(kb, ev["message"]["nonce"], ev["message"]["ct"]) is not None)
            bob.call("ack", ids=[ev["message"]["seq"]])
        r = alice2.call("history", kind="dm", target="bob", limit=50)
        check("dm history has 2 messages", len(r.get("messages", [])) == 2)
        r = third.call("send", kind="dm", target="alice", client_id="x1", nonce=n1, ct=c1)
        check("non-friend DM refused", r.get("error") == "not_friend")

        # --- groups -------------------------------------------------------
        gkey = os.urandom(32)
        gw = cc.wrap_key_for(priv_a, pub_a, pub_b, gkey)
        r = alice2.call("group_create", name="Atelier SWBS", members=["bob"], keys={"bob": gw})
        check("group create", r.get("ok") is True and len(r["group"]["members"]) == 2, str(r.get("error", "")))
        gid = r["group"]["id"]
        ev = bob.wait_event("group_added")
        check("bob receives group_added with key", ev is not None and ev["group"]["id"] == gid and ev.get("key"))
        if ev:
            unwrapped = cc.unwrap_key_from(priv_b, pub_b, pub_a, ev["key"]["nonce"], ev["key"]["ct"])
            check("group key unwraps", unwrapped == gkey)
        bob.events.clear(); alice2.events.clear()
        cid3 = secrets.token_hex(8)
        n3, c3 = cc.seal(gkey, json.dumps({"type": "text", "text": "salut le groupe"}).encode(), cc.AAD_MSG)
        r = bob.call("send", kind="group", target=gid, client_id=cid3, nonce=n3, ct=c3)
        check("group message accepted", r.get("ok") is True)
        ev = alice2.wait_event("message")
        check("group message pushed to member", ev is not None and ev["message"]["target"] == gid)
        r = third.call("send", kind="group", target=gid, client_id="x2", nonce=n3, ct=c3)
        check("non-member group send refused", r.get("error") == "group_not_found")
        r = third.call("history", kind="group", target=gid)
        check("non-member group history refused", r.get("error") == "group_not_found")
        # alice and carol become friends first (group_add requires the owner to know the new member)
        r = third.call("friend_request", code=alice_code)
        check("carol sends friend request to alice", r.get("ok") is True, str(r.get("error", "")))
        ev = alice2.wait_event("friend_request")
        check("alice receives carol request", ev is not None and ev["request"]["from"] == "carol")
        if ev:
            r = alice2.call("friend_respond", request_id=ev["request"]["id"], accept=True)
            check("alice accepts carol", r.get("ok") is True)
        r = alice2.call("group_add", group_id=gid, members=["carol"], keys={"carol": cc.wrap_key_for(priv_a, pub_a, tpub, gkey)})
        check("group_add member", r.get("ok") is True and len(r["group"]["members"]) == 3, str(r.get("error", "")))
        ev = third.wait_event("group_added")
        check("carol receives group_added", ev is not None and ev["group"]["id"] == gid)
        r = third.call("group_leave", group_id=gid)
        check("carol leaves group", r.get("ok") is True and r.get("deleted") is False)
        r = third.call("send", kind="group", target=gid, client_id="x3", nonce=n3, ct=c3)
        check("left member can no longer send", r.get("error") == "group_not_found")
        r = alice2.call("groups_list")
        check("groups_list for alice", len(r.get("groups", [])) == 1 and r["groups"][0]["name"] == "Atelier SWBS")

        # --- files --------------------------------------------------------
        blob = os.urandom(int(cc_chunk_size()) + 1234)  # 2 chunks
        fkey = os.urandom(32)
        fnonce = os.urandom(12)
        cipher = cc.AESGCM(fkey).encrypt(fnonce, blob, cc.AAD_MSG)
        sha = cc.sha256_hex(blob)
        csha = cc.sha256_hex(cipher)
        r = alice2.call("file_begin", name="rapport.bin", size=len(cipher), sha256=csha, to_kind="dm", to_target="bob")
        check("file_begin", r.get("ok") is True and r.get("chunks") == 2, str(r.get("error", "")))
        fid = r.get("file_id", "")
        cs = r.get("chunk_size", cc_chunk_size())
        chunks = [cipher[i:i + cs] for i in range(0, len(cipher), cs)]
        okc = True
        for i, ch in enumerate(chunks):
            rr = alice2.call("file_chunk", file_id=fid, index=i, data=base64.b64encode(ch).decode())
            okc = okc and rr.get("ok") is True
        check("file chunks uploaded", okc, f"{len(chunks)} chunks")
        r = alice2.call("file_complete", file_id=fid)
        check("file_complete", r.get("ok") is True and r["file"]["completed"] is True)
        got = b""
        r = bob.call("file_get", file_id=fid, index=0)
        check("bob downloads chunk 0", r.get("ok") is True)
        got += base64.b64decode(r.get("data", ""))
        r = bob.call("file_get", file_id=fid, index=1)
        got += base64.b64decode(r.get("data", ""))
        check("downloaded ciphertext matches", got == cipher)
        plain = cc.AESGCM(fkey).decrypt(fnonce, got, cc.AAD_MSG)
        check("downloaded file decrypts + sha matches", plain == blob and cc.sha256_hex(plain) == sha)
        r = third.call("file_get", file_id=fid, index=0)
        check("third user forbidden on file", r.get("error") == "file_forbidden")
        r = alice2.call("file_begin", name="trop-gros.bin", size=25 * 1024 * 1024 + 1, sha256=sha,
                        to_kind="dm", to_target="bob")
        check("free plan file size limit", r.get("error") == "file_too_large")
        r = alice2.call("file_begin", name="groupe.bin", size=len(cipher), sha256=csha, to_kind="group", to_target=gid)
        check("group file_begin", r.get("ok") is True)
        gfid = r.get("file_id", "")
        for i, ch in enumerate(chunks):
            alice2.call("file_chunk", file_id=gfid, index=i, data=base64.b64encode(ch).decode())
        alice2.call("file_complete", file_id=gfid)
        r = bob.call("file_get", file_id=gfid, index=0)
        check("group member can download group file", r.get("ok") is True)
        r = third.call("file_get", file_id=gfid, index=0)
        check("non-member cannot download group file", r.get("error") == "file_forbidden")

        # --- plan / quota -------------------------------------------------
        r = third.call("register", username="dave", password="motdepasse-dave",
                       pub_key=cc.new_identity()[1].hex(), priv_wrapped=wrapped)
        holder["core"].set_plan("alice", "pro")
        r = alice2.call("me")
        check("pro plan reflected", r["profile"]["plan"] == "pro" and r["profile"]["limits"]["max_file"] == 2 * 1024 ** 3)
        r = alice2.call("file_begin", name="gros-pro.bin", size=40 * 1024 * 1024, sha256=sha, to_kind="dm", to_target="bob")
        check("pro plan accepts 40 Mo file_begin", r.get("ok") is True, str(r.get("error", "")))
        # storage quota on dave/free: small 100 MiB cap -> two 20 MiB begins should hit storage_full
        r = third.call("file_begin", name="q1.bin", size=20 * 1024 * 1024, sha256=sha, to_kind="dm", to_target="alice")
        # dave/third is not friend with alice: expect not_friend, so test quota through alice free-> set back
        check("non-friend file refused", r.get("error") == "not_friend", str(r.get("error")))
        holder["core"].set_plan("alice", "free")
        r = alice2.call("file_begin", name="q2.bin", size=20 * 1024 * 1024, sha256=sha, to_kind="dm", to_target="bob")
        r = alice2.call("file_begin", name="q3.bin", size=20 * 1024 * 1024, sha256=sha, to_kind="dm", to_target="bob")
        r = alice2.call("file_begin", name="q4.bin", size=19 * 1024 * 1024, sha256=sha, to_kind="dm", to_target="bob")
        check("quota accepts up to 100 Mo", r.get("ok") is True, str(r.get("error", "")))
        r = alice2.call("file_begin", name="q5.bin", size=20 * 1024 * 1024, sha256=sha, to_kind="dm", to_target="bob")
        check("storage quota enforced (free 100 Mo)", r.get("error") == "storage_full", str(r.get("error")))

        # --- cleanup / logout / delete ------------------------------------
        purged = holder["core"].purge_expired()
        check("purge_expired runs", isinstance(purged["files"], int))
        r = bob.call("logout")
        check("logout", r.get("ok") is True)
        r = bob.call("me")
        # session token still valid on already-authenticated socket by design; logout kills token for new auth
        bob2 = C(); created.append(bob2)
        r = bob2.call("auth", token=bob_token)
        check("token invalid after logout", r.get("error") == "unauthorized")
        r = third.call("delete_account", password="motdepasse-dave")
        check("delete_account", r.get("ok") is True)
        r = third.call("login", username="dave", password="motdepasse-dave")
        check("deleted account cannot login", r.get("error") == "bad_credentials")
    except Exception as exc:  # pragma: no cover
        import traceback
        check("unexpected exception", False, f"{type(exc).__name__}: {exc}")
        lines.append(traceback.format_exc())
    finally:
        for c in created:
            c.close()
        holder["stop"].set()
        th.join(timeout=5)

    failures = [r for r in results if not r[1]]
    lines.append("")
    lines.append(f"RESULTAT: {'OK' if not failures else 'ECHEC'} ({len(results) - len(failures)}/{len(results)})")
    _write_report(report_path, lines, results)
    print("\n".join(lines[-4:]))
    return 0 if not failures else 1


def _write_report(path: str | None, lines: list[str], results: list[tuple[str, bool, str]]) -> None:
    body = "\n".join(lines) + "\n"
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
    else:
        print(body)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="OllChat relay server")
    ap.add_argument("--host", default=os.environ.get("OLLCHAT_HOST", DEFAULT_HOST))
    ap.add_argument("--port", type=int, default=int(os.environ.get("OLLCHAT_PORT", str(DEFAULT_RELAY_PORT))))
    ap.add_argument("--db", default=os.environ.get("OLLCHAT_DB", os.path.join(os.getcwd(), "ollchat-relay.db")))
    ap.add_argument("--self-test", nargs="?", const="", default=None, metavar="FILE")
    ap.add_argument("--set-plan", nargs=2, metavar=("USER", "PLAN"))
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args(argv)

    if args.self_test is not None:
        return run_self_test(args.self_test or None)
    core = RelayCore(args.db)
    if args.set_plan:
        ok = core.set_plan(args.set_plan[0], args.set_plan[1])
        print(f"plan {'mis a jour' if ok else 'utilisateur introuvable'}: {args.set_plan[0]} -> {args.set_plan[1]}")
        return 0 if ok else 1
    if args.stats:
        print(json.dumps(core.stats(), indent=2))
        return 0
    print(f"OllChat relay {APP_VERSION} sur ws://{args.host}:{args.port} (db: {args.db})")
    try:
        asyncio.run(RelayApp(core, args.host, args.port).serve())
    except KeyboardInterrupt:
        print("arret du relais")
    finally:
        core.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
