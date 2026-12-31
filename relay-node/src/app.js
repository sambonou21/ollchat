"use strict";

const http = require("http");
const { WsConnection, acceptKey } = require("./ws");
const {
  APP_VERSION,
  CHUNK_RATE_CAPACITY,
  CHUNK_RATE_REFILL,
  ERROR_MESSAGES,
  MAX_FRAME_BYTES,
  PROTO_VERSION,
  ProtocolError,
  RATE_CAPACITY,
  RATE_REFILL,
  isPlainObject,
  now,
} = require("./protocol");

const KEY_RE = /^[A-Za-z0-9+/]{22}==$/;

function monoNow() {
  return Number(process.hrtime.bigint()) / 1e9;
}

class Conn {
  constructor(ws) {
    this.ws = ws;
    this.username = null;
    this.token = null;
    this.first = true;
    this.tokens = RATE_CAPACITY;
    this.lastRefill = monoNow();
    this.chunkTokens = CHUNK_RATE_CAPACITY;
    this.chunkLast = monoNow();
  }

  send(payload) {
    this.ws.sendText(JSON.stringify(payload));
  }

  allow() {
    const t = monoNow();
    this.tokens = Math.min(RATE_CAPACITY, this.tokens + (t - this.lastRefill) * RATE_REFILL);
    this.lastRefill = t;
    if (this.tokens < 1) {
      return false;
    }
    this.tokens -= 1;
    return true;
  }

  allowChunk() {
    const t = monoNow();
    this.chunkTokens = Math.min(
      CHUNK_RATE_CAPACITY,
      this.chunkTokens + (t - this.chunkLast) * CHUNK_RATE_REFILL
    );
    this.chunkLast = t;
    if (this.chunkTokens < 1) {
      return false;
    }
    this.chunkTokens -= 1;
    return true;
  }
}

class RelayApp {
  constructor(core, opts = {}) {
    this.core = core;
    this.host = opts.host || "127.0.0.1";
    this.port = opts.port === undefined ? 8787 : opts.port;
    this.pingInterval = opts.pingInterval === undefined ? 20000 : opts.pingInterval;
    this.pingTimeout = opts.pingTimeout === undefined ? 20000 : opts.pingTimeout;
    this.cleanupInterval = opts.cleanupInterval === undefined ? 300000 : opts.cleanupInterval;
    this.online = new Map(); // username -> Set<Conn>
    this.connections = new Set();
    this.stats = { connections: 0, requests: 0, errors: 0 };
    this.httpServer = null;
    this._cleanupTimer = null;
  }

  // ---------------------------------------------------------------- delivery
  isOnline(username) {
    const set = this.online.get(username);
    return Boolean(set && set.size);
  }

  _onlineSet() {
    return new Set(this.online.keys());
  }

  sendTo(username, payload) {
    const conns = this.online.get(username);
    if (!conns) {
      return 0;
    }
    let sent = 0;
    for (const c of [...conns]) {
      try {
        c.send(payload);
        sent += 1;
      } catch {
        conns.delete(c);
      }
    }
    return sent;
  }

  broadcastMany(usernames, payload) {
    for (const u of usernames) {
      this.sendTo(u, payload);
    }
  }

  friendUsernames(me) {
    return this.core.friendsList(me).map((f) => f.username);
  }

  groupMemberNames(groupId) {
    return this.core.groupMemberNames(groupId);
  }

  // ---------------------------------------------------------------- connection
  _handleText(conn, raw) {
    this.stats.requests += 1;
    if (raw.length > MAX_FRAME_BYTES) {
      conn.send({ ok: false, error: "bad_request", message: "Trame trop grande." });
      return;
    }
    let frame;
    try {
      frame = JSON.parse(raw);
      if (!isPlainObject(frame)) {
        throw new Error("frame must be an object");
      }
    } catch {
      conn.send({ ok: false, error: "bad_request", message: "JSON invalide." });
      this.stats.errors += 1;
      return;
    }
    const reqId = frame.id === undefined ? null : frame.id;
    const op = frame.op;
    if (typeof op !== "string" || op.length > 40) {
      conn.send({ id: reqId, ok: false, error: "bad_request", message: "Opération invalide." });
      return;
    }
    if (!conn.allow()) {
      conn.send({
        id: reqId,
        ok: false,
        error: "rate_limited",
        message: ERROR_MESSAGES.rate_limited,
      });
      return;
    }
    try {
      const result = this.dispatch(conn, op, frame, conn.first);
      conn.first = false;
      if (result !== null && result !== undefined) {
        const extra = isPlainObject(result) ? result : { result };
        conn.send({ id: reqId, ok: true, ...extra });
      }
    } catch (err) {
      this.stats.errors += 1;
      if (err instanceof ProtocolError || (err && err.name === "ProtocolError")) {
        conn.send({ id: reqId, ok: false, error: err.code, message: err.message });
      } else {
        conn.send({ id: reqId, ok: false, error: "server_error", message: ERROR_MESSAGES.server_error });
        if (process.env.OLLCHAT_DEBUG) {
          console.error("[relay] erreur interne:", err && err.stack ? err.stack : err);
        }
      }
    }
  }

  _onDisconnect(conn) {
    const u = conn.username;
    if (!u) {
      return;
    }
    const conns = this.online.get(u);
    if (conns) {
      conns.delete(conn);
      if (!conns.size) {
        this.online.delete(u);
        const ts = now();
        try {
          this.core.setLastSeen(u, ts);
        } catch {
          /* best effort */
        }
        this.broadcastMany(this.friendUsernames(u), {
          event: "presence",
          username: u,
          online: false,
          last_seen: ts,
        });
      }
    }
  }

  _bind(conn, username, token) {
    const wasOffline = !this.isOnline(username);
    conn.username = username;
    conn.token = token;
    if (!this.online.has(username)) {
      this.online.set(username, new Set());
    }
    this.online.get(username).add(conn);
    return wasOffline;
  }

  afterConnect(conn, username) {
    this.broadcastMany(this.friendUsernames(username), {
      event: "presence",
      username,
      online: true,
      last_seen: now(),
    });
    const pending = this.core.sync(username);
    if (pending.messages.length) {
      conn.send({ event: "sync", messages: pending.messages });
    }
  }

  // ---------------------------------------------------------------- dispatch
  dispatch(conn, op, f, first) {
    const core = this.core;
    if (op === "ping") {
      return { pong: true, time: now(), version: APP_VERSION, protocol: PROTO_VERSION };
    }
    if (op === "register") {
      const res = core.register(f.username, f.password, f.pub_key, f.priv_wrapped);
      const firstConn = this._bind(conn, res.profile.username, res.token);
      if (firstConn) {
        this.afterConnect(conn, res.profile.username);
      }
      return res;
    }
    if (op === "login") {
      const device = f.device_id === undefined ? "" : String(f.device_id);
      const res = core.login(f.username, f.password, device);
      const firstConn = this._bind(conn, res.profile.username, res.token);
      if (firstConn) {
        this.afterConnect(conn, res.profile.username);
      }
      return res;
    }
    if (op === "auth") {
      const res = core.auth(f.token);
      const firstConn = this._bind(conn, res.profile.username, f.token);
      if (firstConn) {
        this.afterConnect(conn, res.profile.username);
      }
      return res;
    }
    // ------------------------------------------------------------------ authed
    if (conn.username === null) {
      throw new ProtocolError("unauthorized");
    }
    const me = conn.username;
    const online = this._onlineSet();
    if (op === "logout") {
      if (conn.token) {
        core.logout(conn.token);
      }
      return { bye: true };
    }
    if (op === "me") {
      return { profile: core.profile(me) };
    }
    if (op === "lookup_code") {
      return { user: core.lookupCode(f.code) };
    }
    if (op === "friend_request") {
      const res = core.friendRequest(me, f.code);
      if (res.auto_accepted) {
        this._notifyFriendAccepted(me, res.friendship.username);
        res.friends = core.friendsList(me, this._onlineSet());
      } else {
        this.sendTo(res.to, { event: "friend_request", request: res.request });
      }
      return res;
    }
    if (op === "friend_respond") {
      const row = core.getRequest(f.request_id);
      if (!row || row.to_user !== me || row.status !== "pending") {
        throw new ProtocolError("request_not_found");
      }
      const fromUser = row.from_user;
      const accept = Boolean(f.accept);
      const res = core.friendRespond(me, f.request_id, accept);
      if (accept) {
        this._notifyFriendAccepted(me, fromUser);
        res.friends = core.friendsList(me, this._onlineSet());
      } else {
        this.sendTo(fromUser, { event: "friend_declined", username: me });
      }
      return res;
    }
    if (op === "friends_list") {
      return { friends: core.friendsList(me, this._onlineSet()) };
    }
    if (op === "requests_list") {
      return { requests: core.requestsList(me) };
    }
    if (op === "friend_remove") {
      const other = f.username === undefined ? null : f.username;
      core.friendRemove(me, other);
      if (typeof other === "string") {
        this.sendTo(other, { event: "friend_removed", username: me });
      }
      return { removed: other };
    }
    if (op === "send") {
      const res = core.sendMessage(me, f.kind, f.target, f.client_id, f.nonce, f.ct);
      if (!res.duplicate) {
        const msg = {
          seq: res.seq,
          kind: f.kind,
          sender: me,
          target: f.target,
          client_id: f.client_id,
          nonce: f.nonce,
          ct: f.ct,
          created_at: res.created_at,
        };
        this.broadcastMany(res.recipients || [], { event: "message", message: msg });
      }
      return { seq: res.seq, created_at: res.created_at, duplicate: Boolean(res.duplicate) };
    }
    if (op === "sync") {
      return core.sync(me, f.limit === undefined ? 500 : f.limit);
    }
    if (op === "ack") {
      return { acked: core.ack(me, f.ids) };
    }
    if (op === "history") {
      return {
        messages: core.history(
          me,
          f.kind,
          f.target,
          f.before === undefined ? null : f.before,
          f.limit === undefined ? 50 : f.limit
        ),
      };
    }
    if (op === "typing") {
      this._relayEphemeral(me, f, {
        event: "typing",
        from: me,
        to_kind: f.to_kind === undefined ? null : f.to_kind,
        to: f.to === undefined ? null : f.to,
      });
      return { sent: true };
    }
    if (op === "read") {
      this._relayEphemeral(me, f, {
        event: "read",
        from: me,
        to_kind: f.peer_kind === undefined ? null : f.peer_kind,
        peer: f.peer === undefined ? null : f.peer,
        up_to: f.up_to === undefined ? null : f.up_to,
      });
      return { sent: true };
    }
    if (op === "group_create") {
      const res = core.groupCreate(me, f.name, f.members, f.keys);
      const g = res.group;
      for (const m of g.members) {
        if (m.username === me) {
          continue;
        }
        const k = res.keys[m.username];
        this.sendTo(m.username, { event: "group_added", group: g, key: k === undefined ? null : k });
      }
      return res;
    }
    if (op === "group_add") {
      const res = core.groupAdd(me, f.group_id, f.members, f.keys);
      const g = res.group;
      for (const m of res.added) {
        this.sendTo(m, { event: "group_added", group: g, key: res.keys[m] });
      }
      for (const m of g.members) {
        if (m.username !== me && !res.added.includes(m.username)) {
          this.sendTo(m.username, { event: "group_update", group: g });
        }
      }
      return res;
    }
    if (op === "group_remove") {
      const res = core.groupRemove(me, f.group_id, f.username);
      this.sendTo(res.removed, { event: "group_removed", group_id: f.group_id });
      for (const m of res.group.members) {
        if (m.username !== me) {
          this.sendTo(m.username, { event: "group_update", group: res.group });
        }
      }
      return res;
    }
    if (op === "group_leave") {
      const gid = f.group_id === undefined ? null : f.group_id;
      const membersBefore = typeof gid === "string" ? this.groupMemberNames(gid) : [];
      const res = core.groupLeave(me, gid);
      for (const m of membersBefore) {
        if (m === me) {
          continue;
        }
        if (res.deleted) {
          this.sendTo(m, { event: "group_removed", group_id: gid });
        } else {
          this.sendTo(m, { event: "group_update", group: res.group });
        }
      }
      return res;
    }
    if (op === "group_rename") {
      const res = core.groupRename(me, f.group_id, f.name);
      for (const m of res.group.members) {
        if (m.username !== me) {
          this.sendTo(m.username, { event: "group_update", group: res.group });
        }
      }
      return res;
    }
    if (op === "groups_list") {
      return { groups: core.groupsList(me) };
    }
    if (op === "file_begin") {
      return core.fileBegin(me, f.name, f.size, f.sha256, f.to_kind, f.to_target);
    }
    if (op === "file_chunk") {
      if (!conn.allowChunk()) {
        throw new ProtocolError("rate_limited");
      }
      return core.fileChunk(me, f.file_id, f.index, f.data);
    }
    if (op === "file_complete") {
      return core.fileComplete(me, f.file_id);
    }
    if (op === "file_get") {
      return core.fileGet(me, f.file_id, f.index);
    }
    if (op === "file_info") {
      const row = core.files.get(f.file_id);
      if (!row || row.expires_at <= now()) {
        throw new ProtocolError("file_not_found");
      }
      if (!core._canAccessFile(me, row)) {
        throw new ProtocolError("file_forbidden");
      }
      return { file: core.fileMeta(f.file_id) };
    }
    if (op === "delete_account") {
      if (typeof conn.username === "string") {
        const oldFriends = this.friendUsernames(me);
        const oldGroups = core.groupsList(me).map((g) => g.id);
        core.deleteAccount(me, f.password);
        for (const u of oldFriends) {
          this.sendTo(u, { event: "friend_removed", username: me });
        }
        for (const gid of oldGroups) {
          for (const m of this.groupMemberNames(gid)) {
            this.sendTo(m, { event: "group_removed", group_id: gid });
          }
        }
        return { deleted: true };
      }
    }
    throw new ProtocolError("bad_request", `Opération inconnue : ${op}`);
  }

  _notifyFriendAccepted(me, other) {
    const core = this.core;
    const payloadMe = {
      event: "friend_accepted",
      username: other,
      pub_key: core.user(other).pub_key,
    };
    const payloadOther = {
      event: "friend_accepted",
      username: me,
      pub_key: core.user(me).pub_key,
    };
    this.sendTo(other, payloadOther);
    this.sendTo(me, payloadMe);
  }

  _relayEphemeral(me, f, payload) {
    const kind = "to_kind" in f ? f.to_kind : f.peer_kind;
    const target = "to" in f ? f.to : f.peer;
    if (kind === "dm") {
      if (typeof target === "string" && this.core._areFriends(me, target)) {
        this.sendTo(target, payload);
      }
    } else if (kind === "group") {
      if (typeof target === "string" && this.core._isMember(target, me)) {
        for (const m of this.groupMemberNames(target)) {
          if (m !== me) {
            this.sendTo(m, payload);
          }
        }
      }
    }
  }

  // ---------------------------------------------------------------- http + ws
  _healthPayload() {
    return {
      ok: true,
      service: "ollchat-relay-node",
      version: APP_VERSION,
      protocol: PROTO_VERSION,
      time: now(),
      connections: this.stats.connections,
      online: this.online.size,
      stats: this.core.stats(),
    };
  }

  _handleHttp(req, res) {
    const method = req.method || "GET";
    let pathname = "/";
    try {
      pathname = new URL(req.url || "/", "http://localhost").pathname;
    } catch {
      pathname = "/";
    }
    const isHealth =
      pathname === "/" || pathname === "/health" || pathname.endsWith("/health");
    const headers = {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "Access-Control-Allow-Origin": "*",
    };
    if (isHealth && (method === "GET" || method === "HEAD")) {
      const body = JSON.stringify(this._healthPayload());
      headers["Content-Length"] = Buffer.byteLength(body);
      res.writeHead(200, headers);
      res.end(method === "HEAD" ? undefined : body);
      return;
    }
    if (isHealth) {
      const body = JSON.stringify({ ok: false, error: "method_not_allowed" });
      headers["Content-Length"] = Buffer.byteLength(body);
      res.writeHead(405, headers);
      res.end(body);
      return;
    }
    const body = JSON.stringify({
      ok: false,
      error: "not_found",
      message: "Relais OllChat : santé sur /health, WebSocket sur n'importe quel chemin.",
    });
    headers["Content-Length"] = Buffer.byteLength(body);
    res.writeHead(404, headers);
    res.end(body);
  }

  _handleUpgrade(req, socket, head) {
    socket.on("error", () => {});
    const upgrade = String(req.headers.upgrade || "").toLowerCase();
    const key = req.headers["sec-websocket-key"];
    if (upgrade !== "websocket" || typeof key !== "string" || !KEY_RE.test(key)) {
      try {
        socket.write("HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n");
      } catch {
        /* ignore */
      }
      socket.destroy();
      return;
    }
    const response = [
      "HTTP/1.1 101 Switching Protocols",
      "Upgrade: websocket",
      "Connection: Upgrade",
      `Sec-WebSocket-Accept: ${acceptKey(key)}`,
      "",
      "",
    ].join("\r\n");
    try {
      socket.write(response);
    } catch {
      socket.destroy();
      return;
    }
    const ws = new WsConnection(socket, {
      maxPayload: MAX_FRAME_BYTES,
      pingInterval: this.pingInterval,
      pingTimeout: this.pingTimeout,
    });
    const conn = new Conn(ws);
    this.stats.connections += 1;
    this.connections.add(conn);
    ws.on("message", (data, isBinary) => {
      if (isBinary) {
        return;
      }
      this._handleText(conn, data);
    });
    ws.on("close", () => {
      this.connections.delete(conn);
      this._onDisconnect(conn);
    });
    if (head && head.length) {
      ws._onData(head);
    }
  }

  createHttpServer() {
    const server = http.createServer((req, res) => this._handleHttp(req, res));
    server.on("upgrade", (req, socket, head) => this._handleUpgrade(req, socket, head));
    return server;
  }

  _startCleanup() {
    if (!this.cleanupInterval || this.cleanupInterval <= 0 || this._cleanupTimer) {
      return;
    }
    this._cleanupTimer = setInterval(() => {
      try {
        this.core.purgeExpired();
      } catch {
        /* best effort */
      }
    }, this.cleanupInterval);
    if (this._cleanupTimer.unref) {
      this._cleanupTimer.unref();
    }
  }

  listen(port = this.port, host = this.host) {
    this.httpServer = this.createHttpServer();
    return new Promise((resolve, reject) => {
      const onError = (err) => {
        this.httpServer.removeListener("listening", onListening);
        reject(err);
      };
      const onListening = () => {
        this.httpServer.removeListener("error", onError);
        this.httpServer.on("error", (err) => {
          if (process.env.OLLCHAT_DEBUG) {
            console.error("[relay] erreur http:", err && err.stack ? err.stack : err);
          }
        });
        const addr = this.httpServer.address();
        if (addr && typeof addr === "object") {
          this.port = addr.port;
          this.host = addr.address;
        } else if (typeof addr === "string") {
          this.port = addr;
        }
        this._startCleanup();
        resolve(addr);
      };
      this.httpServer.once("error", onError);
      this.httpServer.once("listening", onListening);
      if (typeof port === "string" && !/^\d+$/.test(port)) {
        // Passenger may hand a Unix socket path (or named pipe on Windows) via PORT.
        this.httpServer.listen(port);
      } else {
        this.httpServer.listen(Number(port), host);
      }
    });
  }

  async close() {
    if (this._cleanupTimer) {
      clearInterval(this._cleanupTimer);
      this._cleanupTimer = null;
    }
    for (const c of [...this.connections]) {
      try {
        c.ws.terminate();
      } catch {
        /* ignore */
      }
    }
    this.connections.clear();
    this.online.clear();
    const server = this.httpServer;
    this.httpServer = null;
    if (server) {
      await new Promise((resolve) => {
        server.close(() => resolve());
        if (typeof server.closeAllConnections === "function") {
          server.closeAllConnections();
        }
      });
    }
  }
}

module.exports = { RelayApp, Conn };
