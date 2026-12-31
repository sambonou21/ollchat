"""WebSocket transport for OllChat: one background asyncio loop, Qt signal bridge.

The UI thread calls request(op, **fields) from short-lived worker threads or
uses call_async(); server events arrive on NetBridge.event (queued to the GUI
thread automatically because the bridge lives in the main thread).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from protocol import ERROR_MESSAGES, MAX_FRAME_BYTES


class RelayError(Exception):
    def __init__(self, code: str, message: str | None = None):
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, f"Erreur relais ({code}).")
        super().__init__(self.message)


class NetBridge(QObject):
    event = Signal(dict)
    state = Signal(str, str)


class RelayConnection:
    def __init__(self) -> None:
        self.bridge = NetBridge()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="ollchat-net", daemon=True)
        self._ws: Any = None
        self._pending: dict[int, asyncio.Future] = {}
        self._rid = 0
        self._connect_task: asyncio.Task | None = None
        self._closed = False
        self._started = False
        self.auth_result: dict | None = None
        self._state = "idle"

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if not self._started:
            self._started = True
            self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            self._loop.close()

    def stop(self) -> None:
        if not self._started or self._closed:
            return
        self._closed = True
        try:
            fut = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
            fut.result(timeout=3)
        except Exception:
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass

    async def _shutdown(self) -> None:
        if self._connect_task and not self._connect_task.done():
            self._connect_task.cancel()
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RelayError("offline", "Déconnecté."))
        self._pending.clear()

    @property
    def state(self) -> str:
        return self._state

    @property
    def connected(self) -> bool:
        return self._state == "connected" and self._ws is not None

    def _emit_state(self, name: str, detail: str = "") -> None:
        self._state = name
        try:
            self.bridge.state.emit(name, detail)
        except RuntimeError:
            pass

    def _emit_event(self, payload: dict) -> None:
        try:
            self.bridge.event.emit(payload)
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ connect
    def connect(self, url: str, auth_frame: dict[str, Any]) -> None:
        """Start a connection attempt. auth_frame = {'op': 'login'|'register'|'auth', ...fields}."""
        self.start()
        if self._closed:
            return
        self._emit_state("connecting")

        async def runner() -> None:
            if self._connect_task and not self._connect_task.done() and self._connect_task is not asyncio.current_task():
                self._connect_task.cancel()
                try:
                    await self._connect_task
                except Exception:
                    pass
            self._connect_task = asyncio.current_task()
            await self._connect_once(url, auth_frame)

        asyncio.run_coroutine_threadsafe(runner(), self._loop)

    async def _connect_once(self, url: str, auth_frame: dict[str, Any]) -> None:
        from websockets.asyncio.client import connect

        ws_old, self._ws = self._ws, None
        if ws_old is not None:
            try:
                await ws_old.close()
            except Exception:
                pass
        try:
            ws = await connect(url, max_size=MAX_FRAME_BYTES, ping_interval=20, ping_timeout=20, open_timeout=12)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit_state("error", f"Connexion impossible : {exc}")
            return
        self._ws = ws
        reader = asyncio.create_task(self._reader(ws))
        fields = {k: v for k, v in auth_frame.items() if k != "op"}
        try:
            res = await self._request_async(auth_frame["op"], fields, timeout=30)
        except asyncio.CancelledError:
            reader.cancel()
            raise
        except Exception as exc:
            try:
                await ws.close()
            except Exception:
                pass
            if self._ws is ws:
                self._ws = None
            reader.cancel()
            if isinstance(exc, RelayError):
                self._emit_state("error", exc.message)
            else:
                self._emit_state("error", f"Connexion impossible : {exc}")
            return
        self.auth_result = res
        if self._ws is ws:
            self._emit_state("connected", json.dumps(res.get("profile", {}), ensure_ascii=False))

    async def _reader(self, ws: Any) -> None:
        try:
            async for raw in ws:
                if not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "event" in msg:
                    self._emit_event(msg)
                    continue
                rid = msg.get("id")
                fut = self._pending.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        finally:
            if self._ws is ws:
                self._ws = None
                for fut in list(self._pending.values()):
                    if not fut.done():
                        fut.set_exception(RelayError("offline", "Connexion perdue."))
                self._pending.clear()
                if not self._closed:
                    self._emit_state("disconnected", "Connexion perdue.")

    def disconnect(self) -> None:
        async def do() -> None:
            ws, self._ws = self._ws, None
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass
            self._state = "idle"
            try:
                self.bridge.state.emit("disconnected", "")
            except RuntimeError:
                pass

        if self._started and not self._closed:
            asyncio.run_coroutine_threadsafe(do(), self._loop)

    # ------------------------------------------------------------------ requests
    async def _request_async(self, op: str, fields: dict[str, Any], timeout: float = 30.0) -> dict:
        ws = self._ws
        if ws is None:
            raise RelayError("offline", "Relais injoignable.")
        self._rid += 1
        rid = self._rid
        fut: asyncio.Future = self._loop.create_future()
        self._pending[rid] = fut
        frame = {"id": rid, "op": op}
        frame.update(fields)
        try:
            await ws.send(json.dumps(frame, separators=(",", ":"), ensure_ascii=False))
        except Exception:
            self._pending.pop(rid, None)
            raise RelayError("offline", "Envoi impossible : relais injoignable.")
        try:
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(rid, None)
            raise RelayError("timeout", "Le relais n'a pas répondu à temps.")
        if not msg.get("ok"):
            raise RelayError(msg.get("error", "server_error"), msg.get("message"))
        return msg

    def request(self, op: str, timeout: float = 30.0, **fields: Any) -> dict:
        """Blocking request, safe to call from any non-loop thread."""
        if self._closed or not self._started:
            raise RelayError("offline", "Connexion non démarrée.")
        coro = self._request_async(op, fields, timeout)
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout + 5)
        except RelayError:
            raise
        except TimeoutError:
            raise RelayError("timeout", "Le relais n'a pas répondu à temps.")
        except Exception as exc:
            raise RelayError("offline", str(exc) or "Connexion perdue.")

    def call_async(self, op: str, fields: dict[str, Any], callback: Callable[[dict | None, str | None], None],
                   timeout: float = 30.0) -> None:
        """Run request() on a daemon worker and invoke callback(result, error) from that worker."""
        def work() -> None:
            try:
                res = self.request(op, timeout=timeout, **fields)
            except RelayError as exc:
                callback(None, exc.message)
            except Exception as exc:  # noqa: BLE001
                callback(None, str(exc))
            else:
                callback(res, None)

        threading.Thread(target=work, name=f"req-{op}", daemon=True).start()
