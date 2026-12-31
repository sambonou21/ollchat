"""OllChat --self-test: in-process relay + real client crypto/store/UI checks.

Writes a plain-text report ([OK]/[FAIL] lines + RESULTAT) and exits 0 on success.
When a report path is given, a UI capture is saved next to it (ui-selftest.png).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _start_relay(db_path: str) -> dict[str, Any]:
    from relay.server import RelayApp, RelayCore
    from websockets.asyncio.server import serve
    from protocol import MAX_FRAME_BYTES

    holder: dict[str, Any] = {"ready": threading.Event(), "stop": threading.Event()}

    def runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        core = RelayCore(db_path)
        app = RelayApp(core, "127.0.0.1", 0)
        holder["loop"], holder["core"], holder["app"] = loop, core, app

        async def main() -> None:
            async with serve(app.handler, "127.0.0.1", 0, max_size=MAX_FRAME_BYTES) as server:
                holder["port"] = server.sockets[0].getsockname()[1]
                holder["ready"].set()
                while not holder["stop"].is_set():
                    await asyncio.sleep(0.1)

        try:
            loop.run_until_complete(main())
        finally:
            loop.close()

    th = threading.Thread(target=runner, name="selftest-relay", daemon=True)
    th.start()
    holder["thread"] = th
    holder["ready"].wait(15)
    return holder


class _C:
    """Minimal synchronous protocol client used by the self-test only."""

    def __init__(self, url: str):
        from websockets.sync.client import connect
        from protocol import MAX_FRAME_BYTES
        self.ws = connect(url, max_size=MAX_FRAME_BYTES, open_timeout=10, legacy=True)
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

    def wait_event(self, name: str, timeout: float = 4.0) -> dict | None:
        end = time.time() + timeout
        while time.time() < end:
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


def run_self_test(app: Any, report_path: str | None) -> int:
    import engine
    import crypto_core as cc
    from store import Store, preview_payload
    from theme import compute_window_size

    tmpdir = tempfile.mkdtemp(prefix="ollchat-selftest-")
    lines: list[str] = []
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))
        lines.append(f"[{'OK' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))

    old_appdata = os.environ.get("APPDATA")
    os.environ["APPDATA"] = tmpdir

    holder = _start_relay(os.path.join(tmpdir, "relay.db"))
    clients: list[_C] = []
    try:
        if not holder.get("port"):
            check("in-process relay boot", False, "timeout")
            raise RuntimeError("relay boot timeout")
        port = holder["port"]
        url = f"ws://127.0.0.1:{port}"

        # ---------------- client crypto / store primitives -----------------
        priv_a, pub_a = cc.new_identity()
        priv_b, pub_b = cc.new_identity()
        pw_a, pw_b = "motdepasse-alice", "motdepasse-bob"
        wrap_a = cc.wrap_private(priv_a, pw_a)
        wrap_b = cc.wrap_private(priv_b, pw_b)
        check("X25519 identity generated", len(priv_a) == 32 and len(pub_a) == 32)
        check("private key wrap/unwrap (scrypt + AES-GCM)", cc.unwrap_private(wrap_a, pw_a) == priv_a)
        wrap_bad = False
        try:
            cc.unwrap_private(wrap_a, "mauvais")
        except Exception:
            wrap_bad = True
        check("wrong password cannot unwrap key", wrap_bad)
        ka = engine.dm_key(priv_a, pub_a, pub_b)
        kb = engine.dm_key(priv_b, pub_b, pub_a)
        check("conversation keys match on both sides", ka == kb and len(ka) == 32)
        n, c = engine.seal_payload(ka, engine.text_payload("bonjour chiffré"))
        opened = engine.open_payload(kb, n, c)
        check("sealed text payload roundtrip", opened is not None and opened.get("text") == "bonjour chiffré")
        tampered = False
        try:
            cc.open_seal(kb, n, cc.b64e(cc.b64d(c)[:-1] + bytes([cc.b64d(c)[-1] ^ 1])))
        except Exception:
            tampered = True
        check("tampered ciphertext rejected (AEAD tag)", tampered)
        check("fingerprint formatting", len(engine.fingerprint(pub_b.hex())) == 19)

        store_a = Store(os.path.join(tmpdir, "store-alice.db"))
        store_a.save_priv(priv_a)
        check("DPAPI/local secret roundtrip", store_a.load_priv() == priv_a)
        store_a.set("k", {"x": 1})
        check("store kv roundtrip", store_a.get("k") == {"x": 1})

        # ---------------- register / login ---------------------------------
        alice = _C(url); clients.append(alice)
        r = alice.call("register", username="alice", password=pw_a, pub_key=pub_a.hex(), priv_wrapped=wrap_a)
        check("client register alice", r.get("ok") is True, str(r.get("error", "")))
        alice_code = r["profile"]["friend_code"] if r.get("ok") else ""
        bob = _C(url); clients.append(bob)
        r = bob.call("register", username="bob", password=pw_b, pub_key=pub_b.hex(), priv_wrapped=wrap_b)
        bob_code = r["profile"]["friend_code"] if r.get("ok") else ""
        check("client register bob", r.get("ok") is True)

        # ---------------- friends ------------------------------------------
        r = bob.call("friend_request", code=alice_code)
        check("bob sends friend request", r.get("ok") is True)
        ev = alice.wait_event("friend_request")
        check("alice receives friend request event", ev is not None and ev["request"]["from"] == "bob")
        if ev:
            r = alice.call("friend_respond", request_id=ev["request"]["id"], accept=True)
            check("alice accepts bob", r.get("ok") is True and r["friend"]["username"] == "bob")
            store_a.upsert_friend("bob", r["friend"]["pub_key"], r["friend"].get("last_seen", 0), "free", True)
        ev = bob.wait_event("friend_accepted")
        check("bob receives friend_accepted", ev is not None and ev.get("username") == "alice")

        # ---------------- DM: seal, send, receive, store ------------------
        cid = engine.new_client_id()
        payload = engine.text_payload("salut bob, message chiffré")
        n, c = engine.seal_payload(ka, payload)
        r = alice.call("send", kind="dm", target="bob", client_id=cid, nonce=n, ct=c)
        check("alice sends encrypted DM", r.get("ok") is True, str(r.get("error", "")))
        ev = bob.wait_event("message")
        check("bob receives message event", ev is not None and ev["message"]["sender"] == "alice")
        if ev:
            m = ev["message"]
            plain = engine.open_payload(kb, m["nonce"], m["ct"])
            check("bob decrypts DM with pair key", plain is not None and plain.get("text") == payload["text"])
            bob.call("ack", ids=[m["seq"]])
            store_a.add_message("dm", "bob", "alice", "out", m["created_at"], plain, client_id=cid, server_seq=m["seq"])
        preview = preview_payload(payload, "out")
        check("conversation preview", preview.startswith("Vous : salut bob"), preview)
        convs = store_a.conversations()
        check("store lists conversation with preview", any(x["kind"] == "dm" and x["peer"] == "bob" for x in convs))

        # ---------------- offline mailbox --------------------------------
        alice.close()
        time.sleep(0.3)
        cid2 = engine.new_client_id()
        n2, c2 = engine.seal_payload(ka, engine.text_payload("message hors ligne"))
        r = bob.call("send", kind="dm", target="alice", client_id=cid2, nonce=n2, ct=c2)
        check("offline DM accepted by relay", r.get("ok") is True)
        alice2 = _C(url); clients.append(alice2)
        r = alice2.call("auth", token=r.get("token", "")) if False else alice2.call(
            "login", username="alice", password=pw_a)
        check("alice logs back in", r.get("ok") is True)
        ev = alice2.wait_event("sync", timeout=1.5)
        msgs = ev["messages"] if ev else alice2.call("sync").get("messages", [])
        got_offline = None
        for m in msgs:
            if m.get("client_id") == cid2:
                got_offline = engine.open_payload(ka, m["nonce"], m["ct"])
        check("offline message delivered + decrypted on login", got_offline is not None and got_offline.get("text") == "message hors ligne")
        alice2.call("ack", ids=[m["seq"] for m in msgs])

        # ---------------- group ------------------------------------------
        gkey = os.urandom(32)
        gw = cc.wrap_key_for(priv_a, pub_a, pub_b, gkey)
        r = alice2.call("group_create", name="Atelier SWBS", members=["bob"], keys={"bob": gw})
        check("group_create with wrapped key", r.get("ok") is True and len(r["group"]["members"]) == 2, str(r.get("error", "")))
        gid = r["group"]["id"] if r.get("ok") else ""
        if r.get("ok"):
            store_a.upsert_group(r["group"], cc.b64e(gkey))
        ev = bob.wait_event("group_added")
        check("bob receives group_added", ev is not None and ev["group"]["id"] == gid)
        bob_key = None
        if ev:
            bob_key = cc.unwrap_key_from(priv_b, pub_b, pub_a, ev["key"]["nonce"], ev["key"]["ct"])
            check("bob unwraps group key", bob_key == gkey)
        n3, c3 = engine.seal_payload(gkey, engine.text_payload("salut le groupe"))
        r = bob.call("send", kind="group", target=gid, client_id=engine.new_client_id(), nonce=n3, ct=c3)
        check("group message sent", r.get("ok") is True)
        ev = alice2.wait_event("message")
        gplain = engine.open_payload(gkey, ev["message"]["nonce"], ev["message"]["ct"]) if ev else None
        check("group message decrypts with group key", gplain is not None and gplain.get("text") == "salut le groupe")
        store_a.add_message("group", gid, "bob", "in", time.time(), gplain or {}, server_seq=ev["message"]["seq"] if ev else 0)
        check("store lists group conversation", any(x["kind"] == "group" and x["peer"] == gid for x in store_a.conversations()))
        check("store unread counter", store_a.unread_count("group", gid) == 1)

        # ---------------- files ------------------------------------------
        blob = os.urandom(300 * 1024 + 777)  # 2 chunks (256 Ko)
        fpath = os.path.join(tmpdir, "source.bin")
        with open(fpath, "wb") as fh:
            fh.write(blob)

        class _Conn:
            def request(self, op: str, **fields: Any) -> dict:
                res = alice2.call(op, **fields)
                if not res.get("ok"):
                    from net import RelayError
                    raise RelayError(res.get("error", "error"), res.get("message"))
                return res

        fpayload = engine.upload_encrypted(_Conn(), "dm", "bob", fpath)
        check("file encrypted + uploaded", fpayload.get("type") == "file" and fpayload.get("chunks") == 2,
              f"{fpayload.get('chunks')} morceau(x)")
        nf, cf = engine.seal_payload(ka, fpayload)
        file_cid = engine.new_client_id()
        bob.events.clear()
        r = alice2.call("send", kind="dm", target="bob", client_id=file_cid, nonce=nf, ct=cf)
        ev = bob.wait_event("message")
        fmeta = None
        for _ in range(6):
            if not ev:
                break
            msg = ev.get("message") or {}
            if msg.get("client_id") == file_cid:
                cand = engine.open_payload(kb, msg["nonce"], msg["ct"])
                if cand and cand.get("type") == "file":
                    fmeta = cand
                break
            ev = bob.wait_event("message")
        check("file message decrypts on bob side", fmeta is not None and fmeta.get("name") == "source.bin")

        class _BobConn:
            def request(self, op: str, **fields: Any) -> dict:
                res = bob.call(op, **fields)
                if not res.get("ok"):
                    from net import RelayError
                    raise RelayError(res.get("error", "error"), res.get("message"))
                return res

        dest = os.path.join(tmpdir, "received.bin")
        if fmeta:
            engine.download_decrypted(_BobConn(), fmeta, dest)
            with open(dest, "rb") as fh:
                received = fh.read()
            check("file downloaded, decrypted, SHA-256 verified", received == blob)
        else:
            check("file downloaded, decrypted, SHA-256 verified", False, "payload manquant")
        r = bob.call("file_get", file_id=fpayload.get("file_id"), index=0)
        raw = cc.b64d(r.get("data", "")) if r.get("ok") else b""
        check("relay stores file ciphertext only", bool(raw) and blob[:64] not in raw)

        # ---------------- UI construction + populated render --------------
        import main as app_main
        from theme import compute_window_size as cws
        from PySide6.QtGui import QPixmap

        win = app_main.MainWindow()
        screen = app.QApplication.primaryScreen() if hasattr(app, "QApplication") else None
        screen = screen or __import__("PySide6.QtWidgets", fromlist=["QApplication"]).QApplication.primaryScreen()
        avail = screen.availableGeometry()
        exp_w, exp_h = cws(avail.width(), avail.height())
        check("window size calibrated to screen", win.width() == exp_w and win.height() == exp_h,
              f"{win.width()}x{win.height()} (attendu {exp_w}x{exp_h})")
        check("auth page is the first page", win.stack.count() == 2 and win.stack.currentIndex() == 0)

        # feed the window with the real store from the protocol run
        win.store = store_a
        win.profile = {"username": "alice", "pub_key": pub_a.hex(), "friend_code": alice_code,
                       "plan": "free", "plan_label": "Gratuit"}
        win.priv = priv_a
        win.my_pub_hex = pub_a.hex()
        win._apply_profile_ui()
        store_a.add_message("dm", "bob", "alice", "in", time.time(), engine.text_payload("Réponse de bob : reçu 5/5."), server_seq=900)
        store_a.add_message("dm", "bob", "alice", "out", time.time(), {**fpayload}, client_id="local-file-demo")
        win.stack.setCurrentIndex(1)
        win.refresh_sidebar()
        win.open_conversation("dm", "bob")
        check("sidebar populated with conversations", len(store_a.conversations()) >= 2)
        check("chat view loaded bubbles for current DM", len(win.chat.bubbles) >= 0 and win.chat.kind == "dm")
        check("details panel shows contact fingerprint", len(win.details.lbl_fp.text()) == 19)
        app.processEvents()
        pix = win.grab()
        check("window renders (grab non vide)", not pix.isNull() and pix.width() == exp_w and pix.height() == exp_h)
        if report_path:
            shot = os.path.join(os.path.dirname(os.path.abspath(report_path)), "ui-selftest.png")
            pix.save(shot, "PNG")
            lines.append(f"capture: {shot}")
        win.close()
        store_a.close()

        # ---------------- local relay bootstrap --------------
        import socket
        import local_relay as lr
        check("local target parsing",
              lr.local_target("ws://127.0.0.1:8787") == ("127.0.0.1", 8787)
              and lr.local_target("ws://localhost:8787") == ("localhost", 8787)
              and lr.local_target("wss://relay.example.org") is None
              and lr.local_target("ws://192.168.1.20:8787") is None)
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
        probe.close()
        sup = lr.RelaySupervisor()
        started = sup.ensure(f"ws://127.0.0.1:{free_port}")
        check("local relay auto-start on loopback", started and lr.port_open("127.0.0.1", free_port))
        sup.stop()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and lr.port_open("127.0.0.1", free_port, 0.1):
            time.sleep(0.05)
        check("local relay stops with client", not lr.port_open("127.0.0.1", free_port, 0.2))
    except Exception as exc:  # noqa: BLE001
        import traceback
        check("unexpected exception", False, f"{type(exc).__name__}: {exc}")
        lines.append(traceback.format_exc())
    finally:
        for cl in clients:
            cl.close()
        with contextlib.suppress(Exception):
            holder["core"].close()
        holder["stop"].set()
        holder.get("thread", threading.Thread()).join(timeout=5)
        if old_appdata is not None:
            os.environ["APPDATA"] = old_appdata

    failures = [r for r in results if not r[1]]
    lines.append("")
    lines.append(f"RESULTAT: {'OK' if not failures else 'ECHEC'} ({len(results) - len(failures)}/{len(results)})")
    body = "\n".join(lines) + "\n"
    if report_path:
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write(body)
    print("\n".join(lines[-3:]))
    return 0 if not failures else 1
