"use strict";

const crypto = require("crypto");
const net = require("net");
const { EventEmitter } = require("events");
const { acceptKey } = require("./ws");

// Tiny RFC 6455 client used by the built-in self-test (masked frames, text only,
// ping/pong/close handled). It is NOT part of the server runtime path.

function buildClientFrame(opcode, payload, fin = true) {
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.allocUnsafe(6);
    header[1] = 0x80 | len;
    header.writeUInt32BE(crypto.randomBytes(4).readUInt32BE(0), 2);
  } else if (len < 65536) {
    header = Buffer.allocUnsafe(8);
    header[1] = 0x80 | 126;
    header.writeUInt16BE(len, 2);
    crypto.randomBytes(4).copy(header, 4);
  } else {
    header = Buffer.allocUnsafe(14);
    header[1] = 0x80 | 127;
    header.writeUInt32BE(0, 2);
    header.writeUInt32BE(len, 6);
    crypto.randomBytes(4).copy(header, 10);
  }
  header[0] = (fin ? 0x80 : 0x00) | opcode;
  const mask = header.subarray(header.length - 4);
  const body = Buffer.allocUnsafe(len);
  for (let i = 0; i < len; i += 1) {
    body[i] = payload[i] ^ mask[i & 3];
  }
  return Buffer.concat([header, body]);
}

const utf8Decoder = new TextDecoder("utf-8", { fatal: true });

class WsClient extends EventEmitter {
  constructor(socket, leftover) {
    super();
    this.socket = socket;
    this.buffer = leftover && leftover.length ? leftover : Buffer.alloc(0);
    this.closed = false;
    this.closeCode = 0;
    this.pongs = 0;
    this.events = [];
    this.all = [];
    this.n = 0;
    this.pending = new Map();
    this.waiters = [];
    this.fragments = null;
    socket.on("data", (chunk) => {
      this.buffer = this.buffer.length ? Buffer.concat([this.buffer, chunk]) : chunk;
      try {
        this._parse();
      } catch {
        this.destroy();
      }
    });
    socket.on("close", () => this._onClose());
    socket.on("error", () => this._onClose());
    if (this.buffer.length) {
      this._parse();
    }
  }

  _onClose() {
    if (this.closed) {
      return;
    }
    this.closed = true;
    for (const p of this.pending.values()) {
      clearTimeout(p.timer);
      p.reject(new Error("connexion fermée"));
    }
    this.pending.clear();
    this.emit("close");
  }

  destroy() {
    try {
      this.socket.destroy();
    } catch {
      /* ignore */
    }
    this._onClose();
  }

  _parse() {
    while (!this.closed) {
      if (this.buffer.length < 2) {
        return;
      }
      const b0 = this.buffer[0];
      const b1 = this.buffer[1];
      const fin = (b0 & 0x80) !== 0;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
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
        len = this.buffer.readUInt32BE(2) * 0x100000000 + this.buffer.readUInt32BE(6);
        offset = 10;
      }
      if (len > 16 * 1024 * 1024) {
        throw new Error("trame serveur trop grande");
      }
      const maskLen = masked ? 4 : 0;
      if (this.buffer.length < offset + maskLen + len) {
        return;
      }
      const mask = masked ? this.buffer.subarray(offset, offset + 4) : null;
      const body = this.buffer.subarray(offset + maskLen, offset + maskLen + len);
      const payload = Buffer.allocUnsafe(len);
      for (let i = 0; i < len; i += 1) {
        payload[i] = mask ? body[i] ^ mask[i & 3] : body[i];
      }
      this.buffer = this.buffer.subarray(offset + maskLen + len);
      this._handleFrame(fin, opcode, payload);
    }
  }

  _sendFrame(opcode, payload, fin = true) {
    if (this.closed || this.socket.destroyed) {
      return;
    }
    this.socket.write(buildClientFrame(opcode, payload, fin));
  }

  _handleFrame(fin, opcode, payload) {
    if (opcode === 0x8) {
      this.closeCode = payload.length >= 2 ? payload.readUInt16BE(0) : 0;
      if (!this.closed) {
        this._sendFrame(0x8, payload.subarray(0, 2));
        this.socket.end();
      }
      this.emit("closeframe", this.closeCode);
      return;
    }
    if (opcode === 0x9) {
      this._sendFrame(0xa, payload);
      return;
    }
    if (opcode === 0xa) {
      this.pongs += 1;
      return;
    }
    if (opcode === 0x1 || opcode === 0x2) {
      if (fin) {
        this._deliver(opcode, payload);
      } else {
        this.fragments = { opcode, chunks: [payload] };
      }
      return;
    }
    if (opcode === 0x0 && this.fragments) {
      this.fragments.chunks.push(payload);
      if (fin) {
        const { opcode: base, chunks } = this.fragments;
        this.fragments = null;
        this._deliver(base, Buffer.concat(chunks));
      }
    }
  }

  _deliver(opcode, payload) {
    if (opcode !== 0x1) {
      return;
    }
    let text;
    try {
      text = utf8Decoder.decode(payload);
    } catch {
      return;
    }
    let msg;
    try {
      msg = JSON.parse(text);
    } catch {
      return;
    }
    this._onMessage(msg);
  }

  _onMessage(msg) {
    this.all.push(msg);
    if (msg && msg.event) {
      this.events.push(msg);
    }
    if (msg && msg.id !== undefined && this.pending.has(msg.id)) {
      const p = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      clearTimeout(p.timer);
      p.resolve(msg);
    }
    for (const w of [...this.waiters]) {
      let ok = false;
      try {
        ok = w.pred(msg);
      } catch {
        ok = false;
      }
      if (ok) {
        clearTimeout(w.timer);
        this.waiters = this.waiters.filter((x) => x !== w);
        w.resolve(msg);
      }
    }
  }

  sendText(text) {
    this._sendFrame(0x1, Buffer.from(text, "utf8"));
  }

  sendFragmentedText(text, splitAt) {
    const buf = Buffer.from(text, "utf8");
    const cut = Math.max(1, Math.min(splitAt, buf.length - 1));
    this._sendFrame(0x1, buf.subarray(0, cut), false);
    this._sendFrame(0x9, Buffer.from("mid", "utf8"), true);
    this._sendFrame(0x0, buf.subarray(cut), true);
  }

  sendPing() {
    this._sendFrame(0x9, Buffer.from("ping", "utf8"));
  }

  sendBinary(data) {
    this._sendFrame(0x2, Buffer.from(data));
  }

  sendJson(obj) {
    this.sendText(JSON.stringify(obj));
  }

  call(op, fields = {}) {
    this.n += 1;
    const id = this.n;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`timeout sur ${op}`));
      }, 20000);
      if (timer.unref) {
        timer.unref();
      }
      this.pending.set(id, { resolve, reject, timer });
      this.sendJson({ id, op, ...fields });
    });
  }

  clearEvents() {
    this.events = [];
  }

  waitEvent(name, timeoutMs = 4000, pred = null) {
    const match = (m) => m && m.event === name && (!pred || pred(m));
    const existing = this.events.find(match);
    if (existing) {
      return Promise.resolve(existing);
    }
    return this.waitNext(match, timeoutMs);
  }

  waitNext(pred, timeoutMs = 4000) {
    return new Promise((resolve) => {
      const entry = { pred, resolve: null, timer: null };
      entry.timer = setTimeout(() => {
        this.waiters = this.waiters.filter((x) => x !== entry);
        resolve(null);
      }, timeoutMs);
      if (entry.timer.unref) {
        entry.timer.unref();
      }
      entry.resolve = (msg) => resolve(msg);
      this.waiters.push(entry);
    });
  }

  close() {
    if (this.closed) {
      return;
    }
    try {
      const payload = Buffer.alloc(2);
      payload.writeUInt16BE(1000, 0);
      this._sendFrame(0x8, payload);
      this.socket.end();
    } catch {
      /* ignore */
    }
  }
}

function parseWsUrl(url) {
  const m = /^ws:\/\/([^/:]+|\[[^\]]+\])(?::(\d+))?(\/.*)?$/i.exec(String(url));
  if (!m) {
    throw new Error(`URL ws:// invalide : ${url}`);
  }
  const host = m[1].replace(/^\[|\]$/g, "");
  const port = m[2] ? Number(m[2]) : 80;
  const p = m[3] || "/";
  return { host, port, path: p };
}

function connect(url, opts = {}) {
  const { host, port, path } = parseWsUrl(url);
  const timeoutMs = opts.timeoutMs || 10000;
  return new Promise((resolve, reject) => {
    const key = crypto.randomBytes(16).toString("base64");
    const socket = net.connect({ host, port });
    let buf = Buffer.alloc(0);
    let done = false;
    const timer = setTimeout(() => {
      if (!done) {
        done = true;
        socket.destroy();
        reject(new Error("timeout handshake websocket"));
      }
    }, timeoutMs);
    if (timer.unref) {
      timer.unref();
    }
    const fail = (err) => {
      if (done) {
        return;
      }
      done = true;
      clearTimeout(timer);
      socket.destroy();
      reject(err);
    };
    socket.on("error", fail);
    socket.on("connect", () => {
      socket.write(
        [
          `GET ${path} HTTP/1.1`,
          `Host: ${host}:${port}`,
          "Upgrade: websocket",
          "Connection: Upgrade",
          `Sec-WebSocket-Key: ${key}`,
          "Sec-WebSocket-Version: 13",
          "",
          "",
        ].join("\r\n")
      );
    });
    const onData = (chunk) => {
      buf = buf.length ? Buffer.concat([buf, chunk]) : chunk;
      const idx = buf.indexOf("\r\n\r\n");
      if (idx === -1) {
        if (buf.length > 65536) {
          fail(new Error("réponse handshake trop grande"));
        }
        return;
      }
      const head = buf.subarray(0, idx).toString("latin1");
      const rest = buf.subarray(idx + 4);
      const lines = head.split("\r\n");
      if (!/^HTTP\/1\.1 101\b/.test(lines[0] || "")) {
        fail(new Error(`handshake refusé : ${lines[0]}`));
        return;
      }
      const headers = {};
      for (const line of lines.slice(1)) {
        const c = line.indexOf(":");
        if (c > 0) {
          headers[line.slice(0, c).trim().toLowerCase()] = line.slice(c + 1).trim();
        }
      }
      if (headers["sec-websocket-accept"] !== acceptKey(key)) {
        fail(new Error("Sec-WebSocket-Accept invalide"));
        return;
      }
      done = true;
      clearTimeout(timer);
      socket.removeListener("data", onData);
      socket.removeListener("error", fail);
      resolve(new WsClient(socket, rest));
    };
    socket.on("data", onData);
  });
}

module.exports = { connect, parseWsUrl, WsClient, buildClientFrame };
