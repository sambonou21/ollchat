"""Local SQLite store for OllChat: friends, groups, decrypted message cache and settings.

The relay never sees anything stored here in clear: messages are kept decrypted
only on this machine, so the UI can render history instantly and offline.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any

APP_NAME = "OllChat"
HISTORY_KEEP = 5000


def config_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def config_path() -> str:
    return os.path.join(config_dir(), "config.json")


def default_download_dir() -> str:
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.isdir(downloads):
        downloads = os.path.expanduser("~")
    return os.path.join(downloads, "OllChat")


DEFAULTS: dict[str, Any] = {
    "relay_url": "ws://127.0.0.1:8787",
    "download_dir": default_download_dir(),
    "notifications": True,
    "auto_download": False,
    "last_username": "",
}


def load_config() -> dict[str, Any]:
    data = dict(DEFAULTS)
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for k in DEFAULTS:
                if k in raw:
                    data[k] = raw[k]
    except Exception:
        pass
    if not isinstance(data.get("relay_url"), str) or not data["relay_url"].strip():
        data["relay_url"] = DEFAULTS["relay_url"]
    return data


def save_config(data: dict[str, Any]) -> None:
    clean = {k: data.get(k, DEFAULTS[k]) for k in DEFAULTS}
    tmp = config_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, config_path())


SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS friends (
    username TEXT PRIMARY KEY,
    pub_key TEXT NOT NULL,
    last_seen REAL DEFAULT 0,
    plan TEXT DEFAULT 'free',
    online INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    members TEXT NOT NULL,
    gkey TEXT NOT NULL,
    created_at REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_seq INTEGER UNIQUE,
    client_id TEXT UNIQUE,
    kind TEXT NOT NULL,
    peer TEXT NOT NULL,
    sender TEXT NOT NULL,
    ts REAL NOT NULL,
    payload TEXT NOT NULL,
    direction TEXT NOT NULL,
    read INTEGER DEFAULT 0,
    delivered INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_msg_peer ON messages(kind, peer, ts, id);
CREATE INDEX IF NOT EXISTS idx_msg_unread ON messages(kind, peer, read, direction);
"""


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(config_dir(), "store.db")
        os.makedirs(os.path.dirname(os.path.abspath(self.path)) or ".", exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        try:
            self.db.commit()
            self.db.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ kv
    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default

    def set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))
        self.db.commit()

    def delete(self, key: str) -> None:
        self.db.execute("DELETE FROM kv WHERE key=?", (key,))
        self.db.commit()

    # ------------------------------------------------------------------ profile / identity
    def save_profile(self, profile: dict) -> None:
        self.set("profile", profile)

    def profile(self) -> dict:
        return self.get("profile", {}) or {}

    def save_priv(self, priv: bytes) -> None:
        import dpapi
        self.set("priv_protected", dpapi.protect_b64(priv))

    def load_priv(self) -> bytes | None:
        import dpapi
        raw = self.get("priv_protected")
        if not raw:
            return None
        try:
            return dpapi.unprotect_b64(raw)
        except Exception:
            return None

    def clear_session(self) -> None:
        for k in ("profile", "priv_protected", "token", "last_sync"):
            self.delete(k)

    def token(self) -> str:
        return self.get("token", "") or ""

    def save_token(self, token: str) -> None:
        self.set("token", token)

    # ------------------------------------------------------------------ friends
    def upsert_friend(self, username: str, pub_key: str, last_seen: float = 0.0, plan: str = "free",
                      online: bool | None = None) -> None:
        cur = self.db.execute("SELECT online, last_seen FROM friends WHERE username=?", (username,)).fetchone()
        if cur is None:
            self.db.execute(
                "INSERT INTO friends (username, pub_key, last_seen, plan, online) VALUES (?,?,?,?,?)",
                (username, pub_key, last_seen, plan, 1 if online else 0),
            )
        else:
            self.db.execute(
                "UPDATE friends SET pub_key=?, last_seen=COALESCE(NULLIF(?,0), last_seen), plan=?, online=COALESCE(?, online) WHERE username=?",
                (pub_key, last_seen, plan, None if online is None else (1 if online else 0), username),
            )
        self.db.commit()

    def get_friend(self, username: str) -> dict | None:
        row = self.db.execute("SELECT * FROM friends WHERE username=?", (username,)).fetchone()
        return dict(row) if row else None

    def friends(self) -> list[dict]:
        rows = self.db.execute("SELECT * FROM friends ORDER BY username").fetchall()
        return [dict(r) for r in rows]

    def remove_friend(self, username: str) -> None:
        self.db.execute("DELETE FROM friends WHERE username=?", (username,))
        self.db.commit()

    def set_presence(self, username: str, online: bool, last_seen: float | None = None) -> None:
        if last_seen is not None:
            self.db.execute("UPDATE friends SET online=?, last_seen=? WHERE username=?", (1 if online else 0, last_seen, username))
        else:
            self.db.execute("UPDATE friends SET online=? WHERE username=?", (1 if online else 0, username))
        self.db.commit()

    # ------------------------------------------------------------------ groups
    def upsert_group(self, group: dict, gkey_b64: str | None = None) -> None:
        cur = self.db.execute("SELECT gkey FROM groups WHERE id=?", (group["id"],)).fetchone()
        key = gkey_b64 or (cur["gkey"] if cur else "")
        if not key:
            return
        self.db.execute(
            "INSERT OR REPLACE INTO groups (id, name, owner, members, gkey, created_at) VALUES (?,?,?,?,?,?)",
            (group["id"], group.get("name", "Groupe"), group.get("owner", ""),
             json.dumps(group.get("members", []), ensure_ascii=False), key, float(group.get("created_at", 0) or 0)),
        )
        self.db.commit()

    def get_group(self, gid: str) -> dict | None:
        row = self.db.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        try:
            d["members"] = json.loads(d.get("members") or "[]")
        except Exception:
            d["members"] = []
        return d

    def groups(self) -> list[dict]:
        rows = self.db.execute("SELECT id FROM groups ORDER BY created_at").fetchall()
        out = []
        for r in rows:
            g = self.get_group(r["id"])
            if g:
                out.append(g)
        return out

    def remove_group(self, gid: str) -> None:
        self.db.execute("DELETE FROM groups WHERE id=?", (gid,))
        self.db.commit()

    # ------------------------------------------------------------------ messages
    @staticmethod
    def _peer_for(kind: str, sender: str, target: str, me: str) -> str:
        if kind == "dm":
            return target if sender == me else sender
        return target

    def add_message(self, kind: str, peer: str, sender: str, direction: str, ts: float, payload: dict,
                    client_id: str | None = None, server_seq: int | None = None, read: int = 0) -> int:
        body = json.dumps(payload, ensure_ascii=False)
        cur = self.db.execute(
            "INSERT OR IGNORE INTO messages (server_seq, client_id, kind, peer, sender, ts, payload, direction, read, delivered) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (server_seq, client_id, kind, peer, sender, float(ts), body, direction, read, 1 if server_seq else 0),
        )
        self.db.commit()
        if cur.lastrowid:
            return int(cur.lastrowid)
        row = None
        if client_id:
            row = self.db.execute("SELECT id FROM messages WHERE client_id=?", (client_id,)).fetchone()
        if row is None and server_seq:
            row = self.db.execute("SELECT id FROM messages WHERE server_seq=?", (server_seq,)).fetchone()
        return int(row["id"]) if row else 0

    def confirm_outgoing(self, client_id: str, server_seq: int, ts: float | None = None) -> None:
        if ts is not None:
            self.db.execute("UPDATE messages SET server_seq=?, delivered=1, ts=? WHERE client_id=?", (server_seq, float(ts), client_id))
        else:
            self.db.execute("UPDATE messages SET server_seq=?, delivered=1 WHERE client_id=?", (server_seq, client_id))
        self.db.commit()

    def update_payload(self, local_id: int, payload: dict) -> None:
        self.db.execute("UPDATE messages SET payload=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), local_id))
        self.db.commit()

    def get_message(self, local_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM messages WHERE id=?", (local_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        try:
            d["payload"] = json.loads(d["payload"])
        except Exception:
            d["payload"] = {"type": "system", "text": "[message illisible]"}
        return d

    def delete_message(self, local_id: int) -> None:
        self.db.execute("DELETE FROM messages WHERE id=?", (local_id,))
        self.db.commit()

    def messages(self, kind: str, peer: str, limit: int = 300) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM messages WHERE kind=? AND peer=? ORDER BY ts DESC, id DESC LIMIT ?", (kind, peer, limit)).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            try:
                d["payload"] = json.loads(d["payload"])
            except Exception:
                d["payload"] = {"type": "text", "text": "[message illisible]"}
            out.append(d)
        return out

    def last_ts(self) -> float:
        val = self.get("last_ts", 0.0)
        try:
            return float(val or 0.0)
        except Exception:
            return 0.0

    def note_ts(self, ts: float) -> None:
        if ts and ts > self.last_ts():
            self.set("last_ts", float(ts))

    def unread_count(self, kind: str, peer: str) -> int:
        return int(self.db.execute(
            "SELECT COUNT(*) FROM messages WHERE kind=? AND peer=? AND direction='in' AND read=0", (kind, peer)).fetchone()[0])

    def total_unread(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM messages WHERE direction='in' AND read=0").fetchone()[0])

    def mark_read(self, kind: str, peer: str) -> None:
        self.db.execute("UPDATE messages SET read=1 WHERE kind=? AND peer=? AND direction='in' AND read=0", (kind, peer))
        self.db.commit()

    def mark_out_read(self, kind: str, peer: str, up_to: int) -> None:
        self.db.execute(
            "UPDATE messages SET read=1 WHERE kind=? AND peer=? AND direction='out' AND server_seq IS NOT NULL AND server_seq<=?",
            (kind, peer, int(up_to)))
        self.db.commit()

    def max_in_seq(self, kind: str, peer: str) -> int:
        row = self.db.execute(
            "SELECT COALESCE(MAX(server_seq),0) FROM messages WHERE kind=? AND peer=? AND direction='in'", (kind, peer)).fetchone()
        return int(row[0] or 0)

    def conversations(self) -> list[dict]:
        """All known conversations (friends + groups) sorted by last activity, with preview + unread."""
        out: list[dict] = []
        for f in self.friends():
            out.append({"kind": "dm", "peer": f["username"], "title": f["username"], "online": bool(f["online"])})
        for g in self.groups():
            out.append({"kind": "group", "peer": g["id"], "title": g["name"], "online": None,
                        "members": len(g.get("members", [])), "owner": g["owner"]})
        for c in out:
            row = self.db.execute(
                "SELECT * FROM messages WHERE kind=? AND peer=? ORDER BY ts DESC, id DESC LIMIT 1", (c["kind"], c["peer"])).fetchone()
            c["unread"] = self.unread_count(c["kind"], c["peer"])
            if row:
                try:
                    payload = json.loads(row["payload"])
                except Exception:
                    payload = {"type": "text", "text": "…"}
                c["preview"] = preview_payload(payload, row["direction"])
                c["last_ts"] = float(row["ts"])
            else:
                c["preview"] = "Aucun message" if c["kind"] == "dm" else "Groupe créé — commence la discussion"
                c["last_ts"] = 0.0
        out.sort(key=lambda c: c["last_ts"], reverse=True)
        return out

    def trim(self) -> None:
        count = int(self.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        if count > HISTORY_KEEP:
            self.db.execute("DELETE FROM messages WHERE id IN (SELECT id FROM messages ORDER BY id LIMIT ?)", (count - HISTORY_KEEP,))
            self.db.commit()


def preview_payload(payload: dict, direction: str) -> str:
    prefix = "Vous : " if direction == "out" else ""
    if not isinstance(payload, dict):
        return prefix + "…"
    kind = payload.get("type")
    if kind == "file":
        return prefix + "Fichier · " + str(payload.get("name", "fichier"))
    if kind == "system":
        return str(payload.get("text", ""))
    text = str(payload.get("text", "")).replace("\n", " ").strip()
    if len(text) > 48:
        text = text[:47] + "…"
    return prefix + text
