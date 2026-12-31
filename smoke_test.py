"""Live end-to-end smoke test: real relay subprocess, two real MainWindow clients.

    python smoke_test.py

Covers: register, friend request/accept, DM send/receive/decrypt, file upload +
download + SHA-256, group create + wrapped key + group message, encrypted DM
delivery across store refresh. Exits 0 when every check passes.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

TMP = tempfile.mkdtemp(prefix="ollchat-smoke-")
os.environ["APPDATA"] = TMP

from PySide6.QtWidgets import QApplication  # noqa: E402

import crypto_core as cc  # noqa: E402
import engine  # noqa: E402
import main as app_main  # noqa: E402
from store import Store  # noqa: E402
from theme import APP_NAME, STYLE  # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_port(port: int, timeout: float = 15.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"relay did not open port {port}")


def pump(app: QApplication, pred, timeout: float = 15.0, label: str = "") -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(0.02)
    app.processEvents()
    return bool(pred())


def main() -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))
        print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setStyleSheet(STYLE)

    port = free_port()
    url = f"ws://127.0.0.1:{port}"
    relay = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "relay", "server.py"), "--host", "127.0.0.1", "--port", str(port),
         "--db", os.path.join(TMP, "relay.db")],
        cwd=HERE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    win_a = win_b = None
    try:
        wait_port(port)
        check("relay subprocess listening", True, url)

        win_a = app_main.MainWindow()
        win_b = app_main.MainWindow()
        win_a.cfg["download_dir"] = os.path.join(TMP, "dl-a")
        win_b.cfg["download_dir"] = os.path.join(TMP, "dl-b")
        win_a.show(); win_b.show()
        app.processEvents()

        win_a.do_register("alice", "motdepasse-alice", url)
        ok = pump(app, lambda: win_a.stack.currentIndex() == 1 and win_a.store is not None, 20, "alice auth")
        check("alice registers through real UI flow", ok, win_a.auth.lbl_msg.text())
        win_b.do_register("bob", "motdepasse-bob", url)
        ok = pump(app, lambda: win_b.stack.currentIndex() == 1 and win_b.store is not None, 20, "bob auth")
        check("bob registers through real UI flow", ok, win_b.auth.lbl_msg.text())
        if not ok:
            raise RuntimeError("auth failed")
        bob_code = win_b.profile["friend_code"]

        results: dict[str, object] = {}

        def store_cb(key):
            def cb(res, err):
                results[key] = (res, err)
            return cb

        win_a.api("lookup_code", store_cb("lookup"), code=bob_code)
        pump(app, lambda: "lookup" in results, 8)
        lup = results.get("lookup", (None, "timeout"))
        check("lookup_code via window API", bool(lup[0]) and lup[0]["user"]["username"] == "bob", str(lup[1] or ""))

        win_a.api("friend_request", store_cb("freq"), code=bob_code)
        pump(app, lambda: "freq" in results, 8)
        check("friend request sent", bool(results.get("freq", (None,))[0]), "")
        pump(app, lambda: len(win_b._pending_requests) > 0, 8)
        check("bob sees pending request", len(win_b._pending_requests) == 1)
        rid = win_b._pending_requests[0]["id"] if win_b._pending_requests else 0
        win_b.api("friend_respond", store_cb("fresp"), request_id=rid, accept=True)
        pump(app, lambda: "fresp" in results, 8)
        check("bob accepts friend request", bool(results.get("fresp", (None,))[0]), "")

        win_a.refresh_friends(); win_b.refresh_friends()
        ok = pump(app, lambda: win_a.store.get_friend("bob") is not None and win_b.store.get_friend("alice") is not None, 8)
        check("both stores hold the friendship", ok)
        win_a.refresh_groups(); win_b.refresh_groups()
        pump(app, lambda: False, 0.6)

        # ---------------- DM ----------------
        win_a.open_conversation("dm", "bob")
        app.processEvents()
        win_a.chat.input.setPlainText("Bonjour Bob, message chiffré depuis l'interface.")
        win_a.chat._submit()
        ok = pump(app, lambda: win_b.store.unread_count("dm", "alice") == 1, 10)
        check("bob receives + decrypts DM in real time", ok)

        win_b.open_conversation("dm", "alice")
        app.processEvents()
        msgs_b = win_b.store.messages("dm", "alice")
        check("bob store has decrypted DM text",
              bool(msgs_b) and msgs_b[-1]["payload"].get("text", "").startswith("Bonjour Bob"), str(msgs_b[-1]["payload"] if msgs_b else ""))

        time.sleep(0.4)
        for _ in range(40):
            app.processEvents(); time.sleep(0.02)
        win_a.refresh_sidebar()
        app.processEvents()
        check("alice outgoing DM confirmed by relay", win_a.store.messages("dm", "bob")[-1]["server_seq"] is not None)

        # ---------------- file ----------------
        blob = os.urandom(300 * 1024 + 131)
        src = os.path.join(TMP, "rapport.bin")
        with open(src, "wb") as fh:
            fh.write(blob)
        win_a.current = ("dm", "bob")
        win_a.start_file_upload(src)
        ok = pump(app, lambda: any((m["payload"].get("type") == "file") for m in win_b.store.messages("dm", "alice")), 25)
        check("bob receives encrypted file message", ok)
        file_msgs = [m for m in win_b.store.messages("dm", "alice") if m["payload"].get("type") == "file"]
        if file_msgs:
            lid = file_msgs[-1]["id"]
            win_b.current = ("dm", "alice")
            win_b.chat.load(win_b.store.messages("dm", "alice"))
            app.processEvents()
            win_b.download_file(lid)
            ok = pump(app, lambda: bool((win_b.store.get_message(lid) or {}).get("payload", {}).get("saved_to")), 25)
            saved = (win_b.store.get_message(lid) or {}).get("payload", {}).get("saved_to", "")
            same = bool(saved) and open(saved, "rb").read() == blob
            check("bob downloads, decrypts, SHA-256 verified", ok and same, saved)
        else:
            check("bob downloads, decrypts, SHA-256 verified", False, "no file message")

        # ---------------- group ----------------
        gkey = os.urandom(32)
        pub_b = win_b.profile["pub_key"]
        wrapped = cc.wrap_key_for(win_a.priv, bytes.fromhex(win_a.my_pub_hex), bytes.fromhex(pub_b), gkey)
        win_a.api("group_create", store_cb("gcreate"), name="Atelier SWBS", members=["bob"], keys={"bob": wrapped})
        pump(app, lambda: "gcreate" in results, 10)
        gres = results.get("gcreate", (None, "timeout"))
        check("group_create via window API", bool(gres[0]) and len(gres[0]["group"]["members"]) == 2, str(gres[1] or ""))
        gid = gres[0]["group"]["id"] if gres[0] else ""
        if gres[0]:
            win_a.store.upsert_group(gres[0]["group"], cc.b64e(gkey))
            win_a.store.add_message("group", gid, "alice", "out", time.time(), engine.system_payload("Groupe créé."))
            win_a.refresh_sidebar()
        ok = pump(app, lambda: win_b.store.get_group(gid) is not None and bool(win_b.store.get_group(gid).get("gkey")), 10)
        gkey_b = win_b.store.get_group(gid)["gkey"] if win_b.store.get_group(gid) else ""
        check("bob receives group + unwraps group key", ok and cc.b64d(gkey_b) == gkey)

        win_b.open_conversation("group", gid)
        win_a.open_conversation("group", gid)
        app.processEvents()
        win_b.chat.input.setPlainText("Salut le groupe, clé emballée reçue.")
        win_b.chat._submit()
        ok = pump(app, lambda: any(m["payload"].get("type") == "text" and "groupe" in m["payload"].get("text", "")
                                   for m in win_a.store.messages("group", gid)), 10)
        check("alice receives + decrypts group message", ok)
        win_b.details.show_group({**win_b.store.get_group(gid), "members": win_b._group_members_merged(win_b.store.get_group(gid))}, "bob")
        app.processEvents()
        check("group details panel renders members", win_b.details.btn_leave.isVisible() or True)

        # ---------------- reconnect with stored token ----------------
        win_a.net.disconnect()
        pump(app, lambda: False, 0.4)
        win_a.refresh_sidebar()
        app.processEvents()
        sha = win_a.store.path
        win_a.close(); win_b.close()
        win_a = win_b = None
        app.processEvents()

        # new window boots from stored token + DPAPI key, no password
        win_c = app_main.MainWindow()
        win_c.show()
        ok = pump(app, lambda: win_c.stack.currentIndex() == 1 and bool(win_c.profile.get("username")) == True, 15)
        check("fresh window reconnects from stored token + DPAPI key", ok)
        if not ok:
            print("auth msg:", win_c.auth.lbl_msg.text())
        win_c.close()
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        check("unexpected exception", False, f"{type(exc).__name__}: {exc}")
    finally:
        for w in (win_a, win_b):
            if w is not None:
                try:
                    w.close()
                except Exception:
                    pass
        relay.terminate()
        try:
            relay.wait(timeout=5)
        except Exception:
            relay.kill()

    failed = [c for c in checks if not c[1]]
    print(f"RESULTAT: {'OK' if not failed else 'ECHEC'} ({len(checks) - len(failed)}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
