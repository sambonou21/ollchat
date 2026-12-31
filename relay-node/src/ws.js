"use strict";

const crypto = require("crypto");
const { EventEmitter } = require("events");

// Minimal RFC 6455 server-side connection on a raw net.Socket.
// No extensions are negotiated (no permessage-deflate), client frames must be masked.
const WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

const OP_CONT = 0x0;
const OP_TEXT = 0x1;
const OP_BINARY = 0x2;
const OP_CLOSE = 0x8;
const OP_PING = 0x9;
const OP_PONG = 0xa;

const utf8Decoder = new TextDecoder("utf-8", { fatal: true });

function acceptKey(clientKey) {
  return crypto
    .createHash("sha1")
    .update(String(clientKey) + WS_GUID)
    .digest("base64");
}

function buildFrame(opcode, payload) {
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.allocUnsafe(2);
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.allocUnsafe(4);
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.allocUnsafe(10);
    header[1] = 127;
    header.writeUInt32BE(0, 2);
    header.writeUInt32BE(len, 6);
  }
  header[0] = 0x80 | opcode;
  return Buffer.concat([header, payload]);
}

class WsConnection extends EventEmitter {
  constructor(socket, opts = {}) {
    super();
    this.socket = socket;
    this.maxPayload = opts.maxPayload || 4 * 1024 * 1024;
    this.pingInterval = opts.pingInterval === undefined ? 20000 : opts.pingInterval;
    this.pingTimeout = opts.pingTimeout === undefined ? 20000 : opts.pingTimeout;
    this.buffer = Buffer.alloc(0);
    this.fragments = null;
    this.closed = false;
    this.finished = false;
    this.closeSent = false;
    this.closeCode = 0;
    this._timers = [];

    socket.setNoDelay(true);
    socket.on("data", (chunk) => this._onData(chunk));
    socket.on("close", () => this._finish());
    socket.on("end", () => this._finish());
    socket.on("error", () => this._finish());

    if (opts.initialData && opts.initialData.length) {
      this._onData(opts.initialData);
    }
    this._startHeartbeat();
  }

  // ---------------------------------------------------------------- outgoing
  _writeFrame(opcode, payload) {
    if (this.closed || this.socket.destroyed) {
      return false;
    }
    try {
      this.socket.write(buildFrame(opcode, payload));
      return true;
    } catch {
      this._finish();
      return false;
    }
  }

  sendText(text) {
    return this._writeFrame(OP_TEXT, Buffer.from(String(text), "utf8"));
  }

  sendBinary(data) {
    return this._writeFrame(OP_BINARY, Buffer.isBuffer(data) ? data : Buffer.from(data));
  }

  ping() {
    return this._writeFrame(OP_PING, Buffer.alloc(0));
  }

  pong(data) {
    return this._writeFrame(OP_PONG, data || Buffer.alloc(0));
  }

  _closePayload(code, reason) {
    if (!code) {
      return Buffer.alloc(0);
    }
    const text = Buffer.from(String(reason || ""), "utf8").subarray(0, 123);
    const payload = Buffer.allocUnsafe(2 + text.length);
    payload.writeUInt16BE(code, 0);
    text.copy(payload, 2);
    return payload;
  }

  _sendClose(code, reason) {
    if (this.closeSent || this.closed) {
      return;
    }
    this.closeSent = true;
    this.closeCode = code || 0;
    const frame = buildFrame(OP_CLOSE, this._closePayload(code, reason));
    try {
      this.socket.write(frame);
    } catch {
      /* socket gone */
    }
  }

  close(code = 1000, reason = "") {
    if (this.closed) {
      return;
    }
    this._sendClose(code, reason);
    try {
      this.socket.end();
    } catch {
      /* ignore */
    }
    const timer = setTimeout(() => {
      try {
        this.socket.destroy();
      } catch {
        /* ignore */
      }
    }, 1000);
    if (timer.unref) {
      timer.unref();
    }
    this._timers.push(timer);
  }

  _fail(code, reason = "") {
    if (this.closed) {
      return;
    }
    this._sendClose(code, reason);
    try {
      this.socket.end();
    } catch {
      /* ignore */
    }
    const timer = setTimeout(() => {
      try {
        this.socket.destroy();
      } catch {
        /* ignore */
      }
    }, 200);
    if (timer.unref) {
      timer.unref();
    }
    this._timers.push(timer);
  }

  terminate() {
    try {
      this.socket.destroy();
    } catch {
      /* ignore */
    }
  }

  // ---------------------------------------------------------------- heartbeat
  _startHeartbeat() {
    if (!this.pingInterval || this.pingInterval <= 0) {
      return;
    }
    const timer = setInterval(() => {
      if (this.closed) {
        return;
      }
      this.ping();
      const guard = setTimeout(() => {
        // No pong arrived in time: drop the peer so stale sessions do not linger.
        this.terminate();
      }, this.pingTimeout);
      if (guard.unref) {
        guard.unref();
      }
      this._pongGuard = guard;
    }, this.pingInterval);
    if (timer.unref) {
      timer.unref();
    }
    this._pingTimer = timer;
  }

  _clearPongGuard() {
    if (this._pongGuard) {
      clearTimeout(this._pongGuard);
      this._pongGuard = null;
    }
  }

  // ---------------------------------------------------------------- incoming
  _onData(chunk) {
    if (this.closed) {
      return;
    }
    this.buffer = this.buffer.length ? Buffer.concat([this.buffer, chunk]) : chunk;
    try {
      this._parse();
    } catch {
      this._fail(1011);
    }
  }

  _parse() {
    while (!this.closed) {
      if (this.buffer.length < 2) {
        return;
      }
      const b0 = this.buffer[0];
      const b1 = this.buffer[1];
      const fin = (b0 & 0x80) !== 0;
      const rsv = b0 & 0x70;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      if (rsv !== 0) {
        this._fail(1002, "reserved bits");
        return;
      }
      if (!masked) {
        this._fail(1002, "client frames must be masked");
        return;
      }
      let len = b1 & 0x7f;
      let offset = 2;
      if (len === 126) {
        if (this.buffer.length < 4) {
          return;
        }
        len = this.buffer.readUInt16BE(2);
        offset = 4;
      } else if (len === 127) {
        if (this.buffer.length < 10) {
          return;
        }
        const hi = this.buffer.readUInt32BE(2);
        const lo = this.buffer.readUInt32BE(6);
        if (hi !== 0 || lo > 0x7fffffff) {
          this._fail(1009, "frame too large");
          return;
        }
        len = hi * 0x100000000 + lo;
        offset = 10;
      }
      const isControl = opcode >= 0x8;
      if (isControl) {
        if (!fin || len > 125) {
          this._fail(1002, "invalid control frame");
          return;
        }
      } else if (opcode !== OP_CONT && opcode !== OP_TEXT && opcode !== OP_BINARY) {
        this._fail(1002, "unknown opcode");
        return;
      }
      if (len > this.maxPayload) {
        this._fail(1009, "message too big");
        return;
      }
      if (this.buffer.length < offset + 4 + len) {
        return;
      }
      const mask = this.buffer.subarray(offset, offset + 4);
      const body = this.buffer.subarray(offset + 4, offset + 4 + len);
      const payload = Buffer.allocUnsafe(len);
      for (let i = 0; i < len; i += 1) {
        payload[i] = body[i] ^ mask[i & 3];
      }
      this.buffer = this.buffer.subarray(offset + 4 + len);
      this._handleFrame(fin, opcode, payload);
    }
  }

  _handleFrame(fin, opcode, payload) {
    if (opcode === OP_CLOSE) {
      const code = payload.length >= 2 ? payload.readUInt16BE(0) : 0;
      if (!this.closeSent) {
        this._sendClose(code || 1000, "");
      }
      try {
        this.socket.end();
      } catch {
        /* ignore */
      }
      const timer = setTimeout(() => this.terminate(), 500);
      if (timer.unref) {
        timer.unref();
      }
      return;
    }
    if (opcode === OP_PING) {
      this._writeFrame(OP_PONG, payload);
      return;
    }
    if (opcode === OP_PONG) {
      this._clearPongGuard();
      return;
    }
    if (opcode === OP_TEXT || opcode === OP_BINARY) {
      if (this.fragments) {
        this._fail(1002, "expected continuation frame");
        return;
      }
      if (fin) {
        this._deliver(opcode, payload);
      } else {
        this.fragments = { opcode, chunks: [payload], size: payload.length };
      }
      return;
    }
    if (opcode === OP_CONT) {
      if (!this.fragments) {
        this._fail(1002, "unexpected continuation frame");
        return;
      }
      this.fragments.size += payload.length;
      if (this.fragments.size > this.maxPayload) {
        this._fail(1009, "message too big");
        return;
      }
      this.fragments.chunks.push(payload);
      if (fin) {
        const { opcode: baseOpcode, chunks } = this.fragments;
        this.fragments = null;
        this._deliver(baseOpcode, Buffer.concat(chunks));
      }
    }
  }

  _deliver(opcode, payload) {
    if (opcode === OP_BINARY) {
      this.emit("message", payload, true);
      return;
    }
    let text;
    try {
      text = utf8Decoder.decode(payload);
    } catch {
      this._fail(1007, "invalid utf-8");
      return;
    }
    this.emit("message", text, false);
  }

  // ---------------------------------------------------------------- teardown
  _finish() {
    if (this.finished) {
      return;
    }
    this.finished = true;
    this.closed = true;
    this.buffer = Buffer.alloc(0);
    this.fragments = null;
    this._clearPongGuard();
    if (this._pingTimer) {
      clearInterval(this._pingTimer);
      this._pingTimer = null;
    }
    for (const timer of this._timers) {
      clearTimeout(timer);
    }
    this._timers = [];
    this.emit("close");
  }
}

module.exports = { WsConnection, acceptKey, buildFrame };
