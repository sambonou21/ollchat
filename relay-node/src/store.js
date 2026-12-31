"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const {
  CHUNK_RAW,
  MAX_CHUNKS,
  PASSWORD_MAX,
  PASSWORD_MIN,
  PLANS,
  SESSION_TTL,
  ProtocolError,
  b64dStrict,
  b64e,
  charLength,
  isHex,
  isPlainObject,
  makeFriendCode,
  now,
  planLimits,
  randomHex,
  toInt,
  validCode,
  validUsername,
} = require("./protocol");

// scrypt parameters must stay aligned with crypto_core.py if a store is ever migrated.
const SCRYPT_OPTS = { N: 16384, r: 8, p: 1, maxmem: 64 * 1024 * 1024 };
const SCRYPT_KEYLEN = 64;

function passwordHash(password, salt) {
  return crypto.scryptSync(Buffer.from(password, "utf8"), salt, SCRYPT_KEYLEN, SCRYPT_OPTS);
}

function verifyPassword(password, saltB64, expectedB64) {
  try {
    const salt = Buffer.from(saltB64, "base64");
    const expected = Buffer.from(expectedB64, "base64");
    const actual = passwordHash(password, salt);
    return actual.length === expected.length && crypto.timingSafeEqual(actual, expected);
  } catch {
    return false;
  }
}

function sortedPair(a, b) {
  return a < b ? [a, b] : [b, a];
}

function copyJson(value) {
  return JSON.parse(JSON.stringify(value));
}

class RelayCore {
  constructor(dbPath) {
    this.dbPath = path.resolve(dbPath);
    this.dataDir = path.dirname(this.dbPath);
    this.chunksDir = path.join(this.dataDir, "files");
    fs.mkdirSync(this.dataDir, { recursive: true });
    fs.mkdirSync(this.chunksDir, { recursive: true });

    this.users = new Map();
    this.sessions = new Map();
    this.friends = []; // [a, b, created_at]
    this.friendRequests = []; // { id, from_user, to_user, created_at, status }
    this.groups = new Map();
    this.groupMembers = []; // { group_id, username, joined_at }
    this.messages = []; // { id, kind, sender, target, client_id, nonce, ct, created_at }
    this.deliveries = []; // { msg_id, username, delivered }
    this.files = new Map();
    this.nextRequestId = 1;
    this.nextMessageId = 1;

    this._load();
  }

  _load() {
    if (!fs.existsSync(this.dbPath)) {
      return;
    }
    const raw = JSON.parse(fs.readFileSync(this.dbPath, "utf8"));
    if (!isPlainObject(raw)) {
      throw new Error(`OllChat relay store invalide : ${this.dbPath}`);
    }
    for (const u of raw.users || []) {
      if (u && typeof u.username === "string") {
        this.users.set(u.username, u);
      }
    }
    for (const s of raw.sessions || []) {
      if (s && typeof s.token_hash === "string") {
        this.sessions.set(s.token_hash, s);
      }
    }
    this.friends = Array.isArray(raw.friends) ? raw.friends : [];
    this.friendRequests = Array.isArray(raw.friendRequests) ? raw.friendRequests : [];
    for (const g of raw.groups || []) {
      if (g && typeof g.id === "string") {
        this.groups.set(g.id, g);
      }
    }
    this.groupMembers = Array.isArray(raw.groupMembers) ? raw.groupMembers : [];
    this.messages = Array.isArray(raw.messages) ? raw.messages : [];
    this.deliveries = Array.isArray(raw.deliveries) ? raw.deliveries : [];
    for (const f of raw.files || []) {
      if (f && typeof f.id === "string") {
        f.stored = Array.isArray(f.stored) ? f.stored : [];
        this.files.set(f.id, f);
      }
    }
    this.nextRequestId = Number.isInteger(raw.nextRequestId) ? raw.nextRequestId : 1;
    this.nextMessageId = Number.isInteger(raw.nextMessageId) ? raw.nextMessageId : 1;
  }

  toJSON() {
    return {
      version: 1,
      nextRequestId: this.nextRequestId,
      nextMessageId: this.nextMessageId,
      users: [...this.users.values()],
      sessions: [...this.sessions.values()],
      friends: this.friends,
      friendRequests: this.friendRequests,
      groups: [...this.groups.values()],
      groupMembers: this.groupMembers,
      messages: this.messages,
      deliveries: this.deliveries,
      files: [...this.files.values()],
    };
  }

  _save() {
    const tmp = `${this.dbPath}.tmp-${process.pid}`;
    fs.writeFileSync(tmp, JSON.stringify(this.toJSON()), "utf8");
    try {
      fs.renameSync(tmp, this.dbPath);
    } catch {
      // Windows can refuse an atomic rename while another handle is open.
      fs.copyFileSync(tmp, this.dbPath);
      try {
        fs.unlinkSync(tmp);
      } catch {
        /* ignore */
      }
    }
  }

  close() {
    try {
      if (fs.existsSync(this.dbPath)) {
        this._save();
      }
    } catch {
      /* best effort */
    }
  }

  // ---------------------------------------------------------------- helpers
  _user(username) {
    return this.users.get(username) || null;
  }

  user(username) {
    return this._user(username);
  }

  _requireUser(username) {
    const row = this._user(username);
    if (row === null) {
      throw new ProtocolError("unauthorized");
    }
    if (row.banned) {
      throw new ProtocolError("banned");
    }
    return row;
  }

  profile(username) {
    const row = this._requireUser(username);
    const lim = planLimits(row.plan);
    const ts = now();
    let used = 0;
    for (const f of this.files.values()) {
      if (f.uploader === username && f.expires_at > ts) {
        used += Number(f.size) || 0;
      }
    }
    return {
      username: row.username,
      pub_key: row.pub_key,
      friend_code: row.friend_code,
      plan: row.plan,
      plan_label: lim.label,
      storage_used: used,
      limits: copyJson(lim),
    };
  }

  _areFriends(a, b) {
    const [x, y] = sortedPair(a, b);
    return this.friends.some((row) => row[0] === x && row[1] === y);
  }

  _isMember(groupId, username) {
    return this.groupMembers.some((gm) => gm.group_id === groupId && gm.username === username);
  }

  _group(groupId) {
    const row = typeof groupId === "string" ? this.groups.get(groupId) : null;
    if (!row) {
      throw new ProtocolError("group_not_found");
    }
    return row;
  }

  _membersOf(groupId) {
    return this.groupMembers
      .filter((gm) => gm.group_id === groupId && this.users.has(gm.username))
      .sort((a, b) => {
        if (a.joined_at !== b.joined_at) {
          return a.joined_at - b.joined_at;
        }
        return a.username < b.username ? -1 : a.username > b.username ? 1 : 0;
      });
  }

  groupMemberNames(groupId) {
    return this.groupMembers.filter((gm) => gm.group_id === groupId).map((gm) => gm.username);
  }

  groupPayload(groupId, viewer = null) {
    const g = this._group(groupId);
    const members = this._membersOf(groupId);
    const out = {
      id: g.id,
      name: g.name,
      owner: g.owner,
      created_at: g.created_at,
      members: members.map((m) => ({
        username: m.username,
        pub_key: this._user(m.username) ? this._user(m.username).pub_key : "",
      })),
    };
    if (viewer !== null && viewer !== undefined) {
      out.is_member = members.some((m) => m.username === viewer);
    }
    return out;
  }

  _cleanName(name) {
    if (typeof name !== "string") {
      throw new ProtocolError("bad_request", "Nom de groupe invalide (1 à 60 caractères).");
    }
    const clean = name.trim();
    const len = charLength(clean);
    if (len < 1 || len > 60 || /[\x00-\x1f]/.test(clean)) {
      throw new ProtocolError("bad_request", "Nom de groupe invalide (1 à 60 caractères).");
    }
    return clean;
  }

  // ---------------------------------------------------------------- accounts
  register(username, password, pubKey, privWrapped) {
    if (!validUsername(username)) {
      throw new ProtocolError("username_invalid");
    }
    if (typeof password !== "string" || charLength(password) < PASSWORD_MIN || charLength(password) > PASSWORD_MAX) {
      throw new ProtocolError("password_weak");
    }
    if (!isHex(String(pubKey || ""), 64)) {
      throw new ProtocolError("bad_request", "Clé publique invalide.");
    }
    if (!isPlainObject(privWrapped) || !("salt" in privWrapped) || !("nonce" in privWrapped) || !("ct" in privWrapped)) {
      throw new ProtocolError("bad_request", "Blob de clé invalide.");
    }
    if (this._user(username) !== null) {
      throw new ProtocolError("username_taken");
    }
    const salt = crypto.randomBytes(16);
    const hash = passwordHash(password, salt);
    let code = makeFriendCode();
    while ([...this.users.values()].some((u) => u.friend_code === code)) {
      code = makeFriendCode();
    }
    const ts = now();
    const row = {
      username,
      salt: b64e(salt),
      password_hash: b64e(hash),
      pub_key: String(pubKey),
      priv_wrapped: privWrapped,
      friend_code: code,
      plan: "free",
      created_at: ts,
      last_seen: ts,
      banned: 0,
    };
    this.users.set(username, row);
    const session = this._newSession(username, "");
    this._save();
    return session;
  }

  _newSession(username, deviceId) {
    const token = randomHex(32);
    const ts = now();
    const tokenHash = crypto.createHash("sha256").update(Buffer.from(token, "utf8")).digest("hex");
    this.sessions.set(tokenHash, {
      token_hash: tokenHash,
      username,
      created_at: ts,
      last_seen: ts,
      device_id: String(deviceId || "").slice(0, 64),
    });
    this._save();
    const row = this._requireUser(username);
    return {
      token,
      profile: this.profile(username),
      priv_wrapped: copyJson(row.priv_wrapped),
    };
  }

  login(username, password, deviceId = "") {
    const row = typeof username === "string" ? this._user(username) : null;
    if (row === null || typeof password !== "string" || !verifyPassword(password, row.salt, row.password_hash)) {
      throw new ProtocolError("bad_credentials");
    }
    if (row.banned) {
      throw new ProtocolError("banned");
    }
    row.last_seen = now();
    return this._newSession(username, deviceId);
  }

  auth(token) {
    if (typeof token !== "string" || token.length < 32) {
      throw new ProtocolError("unauthorized");
    }
    const th = crypto.createHash("sha256").update(Buffer.from(token, "utf8")).digest("hex");
    const s = this.sessions.get(th);
    if (!s || now() - s.created_at > SESSION_TTL) {
      throw new ProtocolError("unauthorized");
    }
    const row = this._requireUser(s.username);
    s.last_seen = now();
    row.last_seen = now();
    this._save();
    return {
      profile: this.profile(row.username),
      priv_wrapped: copyJson(row.priv_wrapped),
    };
  }

  logout(token) {
    if (typeof token !== "string") {
      return;
    }
    const th = crypto.createHash("sha256").update(Buffer.from(token, "utf8")).digest("hex");
    this.sessions.delete(th);
    this._save();
  }

  _deleteFileChunks(fileId) {
    try {
      fs.rmSync(path.join(this.chunksDir, fileId), { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }

  _purgeFilesWhere(predicate) {
    for (const [fid, f] of [...this.files.entries()]) {
      if (predicate(f)) {
        this._deleteFileChunks(fid);
        this.files.delete(fid);
      }
    }
  }

  deleteAccount(username, password) {
    const row = this._requireUser(username);
    if (typeof password !== "string" || !verifyPassword(password, row.salt, row.password_hash)) {
      throw new ProtocolError("bad_credentials");
    }
    this._purgeFilesWhere((f) => f.uploader === username);
    for (const [th, s] of [...this.sessions.entries()]) {
      if (s.username === username) {
        this.sessions.delete(th);
      }
    }
    this.friends = this.friends.filter(([a, b]) => a !== username && b !== username);
    this.friendRequests = this.friendRequests.filter((r) => r.from_user !== username && r.to_user !== username);

    const gids = this.groupMembers.filter((gm) => gm.username === username).map((gm) => gm.group_id);
    for (const gid of gids) {
      this.groupMembers = this.groupMembers.filter((gm) => !(gm.group_id === gid && gm.username === username));
      const rest = this._membersOf(gid)[0];
      const g = this.groups.get(gid);
      if (!g) {
        continue;
      }
      if (!rest) {
        this.groups.delete(gid);
      } else if (g.owner === username) {
        g.owner = rest.username;
      }
    }
    this.deliveries = this.deliveries.filter((d) => d.username !== username);
    this.users.delete(username);
    this._save();
  }

  // ---------------------------------------------------------------- friends
  lookupCode(code) {
    if (!validCode(code)) {
      throw new ProtocolError("code_not_found");
    }
    const row = [...this.users.values()].find((u) => u.friend_code === code);
    if (!row) {
      throw new ProtocolError("code_not_found");
    }
    return { username: row.username, friend_code: row.friend_code, pub_key: row.pub_key };
  }

  friendRequest(me, code) {
    this._requireUser(me);
    const target = this.lookupCode(code);
    const other = target.username;
    if (other === me) {
      throw new ProtocolError("self_request");
    }
    if (this._areFriends(me, other)) {
      throw new ProtocolError("already_friend");
    }
    const pend = this.friendRequests.find(
      (r) =>
        r.status === "pending" &&
        ((r.from_user === me && r.to_user === other) || (r.from_user === other && r.to_user === me))
    );
    if (pend) {
      if (pend.from_user === other) {
        const accepted = this._acceptRequest(me, other, pend.id);
        return { ...accepted, auto_accepted: true };
      }
      throw new ProtocolError("request_pending");
    }
    const id = this.nextRequestId;
    this.nextRequestId += 1;
    const ts = now();
    this.friendRequests.push({
      id,
      from_user: me,
      to_user: other,
      created_at: ts,
      status: "pending",
    });
    this._save();
    return {
      auto_accepted: false,
      request_id: id,
      to: other,
      request: { id, from: me, pub_key: this._requireUser(me).pub_key, created_at: ts },
    };
  }

  _acceptRequest(me, other, reqId) {
    const row = this.friendRequests.find((r) => r.id === reqId);
    if (!row || row.status !== "pending" || row.to_user !== me || row.from_user !== other) {
      throw new ProtocolError("request_not_found");
    }
    const [x, y] = sortedPair(me, other);
    if (!this.friends.some((r) => r[0] === x && r[1] === y)) {
      this.friends.push([x, y, now()]);
    }
    row.status = "accepted";
    this._save();
    return {
      friend: this.friendPayload(me, other),
      friendship: { username: other, pub_key: this._requireUser(other).pub_key },
    };
  }

  friendRespond(me, requestId, accept) {
    this._requireUser(me);
    const rid = toInt(requestId);
    if (rid === null) {
      throw new ProtocolError("request_not_found");
    }
    const row = this.friendRequests.find((r) => r.id === rid);
    if (!row || row.status !== "pending" || row.to_user !== me) {
      throw new ProtocolError("request_not_found");
    }
    if (!accept) {
      row.status = "declined";
      this._save();
      return { declined: true, to: row.from_user };
    }
    return this._acceptRequest(me, row.from_user, rid);
  }

  friendPayload(me, other, online = null) {
    const u = this._user(other);
    if (!u) {
      throw new ProtocolError("code_not_found");
    }
    return {
      username: other,
      pub_key: u.pub_key,
      last_seen: u.last_seen,
      plan: u.plan,
      online: Boolean(online && online.has(other)),
    };
  }

  friendsList(me, online = null) {
    const out = [];
    for (const [a, b] of this.friends) {
      let other = null;
      if (a === me) {
        other = b;
      } else if (b === me) {
        other = a;
      } else {
        continue;
      }
      const u = this._user(other);
      if (u) {
        out.push({
          username: u.username,
          pub_key: u.pub_key,
          last_seen: u.last_seen,
          plan: u.plan,
          online: Boolean(online && online.has(u.username)),
        });
      }
    }
    return out.sort((x, y) => (x.username < y.username ? -1 : x.username > y.username ? 1 : 0));
  }

  requestsList(me) {
    return this.friendRequests
      .filter((r) => r.to_user === me && r.status === "pending")
      .sort((a, b) => b.id - a.id)
      .map((r) => ({
        id: r.id,
        from: r.from_user,
        pub_key: this._user(r.from_user) ? this._user(r.from_user).pub_key : "",
        created_at: r.created_at,
      }));
  }

  friendRemove(me, other) {
    if (typeof other !== "string") {
      throw new ProtocolError("bad_request");
    }
    const [x, y] = sortedPair(me, other);
    this.friends = this.friends.filter((r) => !(r[0] === x && r[1] === y));
    this._save();
  }

  // ---------------------------------------------------------------- messages
  sendMessage(me, kind, target, clientId, nonce, ct) {
    this._requireUser(me);
    if (kind !== "dm" && kind !== "group") {
      throw new ProtocolError("bad_request", "Type de message invalide.");
    }
    if (typeof target !== "string" || !target) {
      throw new ProtocolError("bad_request", "Destinataire manquant.");
    }
    if (typeof clientId !== "string" || clientId.length < 1 || clientId.length > 64) {
      throw new ProtocolError("bad_request", "Identifiant client invalide.");
    }
    if (typeof nonce !== "string" || typeof ct !== "string" || !nonce || !ct) {
      throw new ProtocolError("invalid_payload");
    }
    if (nonce.length > 64 || ct.length > 200000) {
      throw new ProtocolError("invalid_payload");
    }
    try {
      b64dStrict(nonce);
      const raw = b64dStrict(ct);
      if (raw.length < 16) {
        throw new Error("short");
      }
    } catch {
      throw new ProtocolError("invalid_payload");
    }
    let recipients;
    if (kind === "dm") {
      if (target === me || !this._areFriends(me, target)) {
        throw new ProtocolError("not_friend");
      }
      recipients = [target];
    } else {
      this._group(target);
      if (!this._isMember(target, me)) {
        throw new ProtocolError("group_not_found");
      }
      recipients = this.groupMembers
        .filter((gm) => gm.group_id === target && gm.username !== me)
        .map((gm) => gm.username);
    }
    const dup = this.messages.find((m) => m.sender === me && m.client_id === clientId);
    if (dup) {
      return { seq: dup.id, created_at: dup.created_at, duplicate: true };
    }
    const ts = now();
    const id = this.nextMessageId;
    this.nextMessageId += 1;
    this.messages.push({
      id,
      kind,
      sender: me,
      target,
      client_id: clientId,
      nonce,
      ct,
      created_at: ts,
    });
    for (const r of recipients) {
      if (!this.deliveries.some((d) => d.msg_id === id && d.username === r)) {
        this.deliveries.push({ msg_id: id, username: r, delivered: 0 });
      }
    }
    this._save();
    return { seq: id, created_at: ts, recipients, duplicate: false };
  }

  messageRow(row) {
    return {
      seq: row.id,
      kind: row.kind,
      sender: row.sender,
      target: row.target,
      client_id: row.client_id,
      nonce: row.nonce,
      ct: row.ct,
      created_at: row.created_at,
    };
  }

  sync(me, limit = 500) {
    let lim = toInt(limit);
    if (lim === null) {
      lim = 500;
    }
    lim = Math.max(1, Math.min(lim, 2000));
    const rows = this.deliveries
      .filter((d) => d.username === me && !d.delivered)
      .map((d) => this.messages.find((m) => m.id === d.msg_id))
      .filter(Boolean)
      .sort((a, b) => a.id - b.id)
      .slice(0, lim);
    return { messages: rows.map((r) => this.messageRow(r)) };
  }

  ack(me, ids) {
    if (!Array.isArray(ids) || ids.length > 5000) {
      throw new ProtocolError("bad_request");
    }
    let n = 0;
    for (const rawId of ids) {
      const mid = toInt(rawId);
      if (mid === null) {
        continue;
      }
      for (const d of this.deliveries) {
        if (d.msg_id === mid && d.username === me) {
          d.delivered = 1;
          n += 1;
        }
      }
    }
    this._save();
    return n;
  }

  history(me, kind, target, before = null, limit = 50) {
    let lim = toInt(limit);
    if (lim === null) {
      lim = 50;
    }
    lim = Math.max(1, Math.min(lim, 200));
    let beforeId = 2 ** 62;
    if (before) {
      const parsed = toInt(before);
      if (parsed === null) {
        throw new ProtocolError("bad_request");
      }
      beforeId = parsed;
    }
    let rows;
    if (kind === "dm") {
      rows = this.messages.filter(
        (m) =>
          m.kind === "dm" &&
          m.id < beforeId &&
          ((m.sender === me && m.target === target) || (m.sender === target && m.target === me))
      );
    } else if (kind === "group") {
      if (!this._isMember(target, me)) {
        throw new ProtocolError("group_not_found");
      }
      rows = this.messages.filter((m) => m.kind === "group" && m.target === target && m.id < beforeId);
    } else {
      throw new ProtocolError("bad_request");
    }
    rows.sort((a, b) => b.id - a.id);
    rows = rows.slice(0, lim).reverse();
    return rows.map((r) => this.messageRow(r));
  }

  markDeliveredFor(me, msgIds) {
    for (const mid of msgIds) {
      for (const d of this.deliveries) {
        if (d.msg_id === mid && d.username === me) {
          d.delivered = 1;
        }
      }
    }
    this._save();
  }

  // ---------------------------------------------------------------- groups
  _memberCount(me) {
    return this.groupMembers.filter((gm) => gm.username === me).length;
  }

  _groupLimit(owner) {
    const u = this._user(owner);
    const lim = planLimits(u ? u.plan : "free");
    return [Number(lim.max_groups), Number(lim.max_group_members)];
  }

  _validateKey(k) {
    if (!isPlainObject(k) || !k.nonce || !k.ct) {
      throw new ProtocolError("group_members_invalid");
    }
    try {
      b64dStrict(k.nonce);
      b64dStrict(k.ct);
    } catch {
      throw new ProtocolError("group_members_invalid");
    }
  }

  groupCreate(me, name, members, keys) {
    this._requireUser(me);
    const clean = this._cleanName(name);
    if (!Array.isArray(members) || !isPlainObject(keys)) {
      throw new ProtocolError("bad_request");
    }
    const others = members.filter((m) => m !== me);
    if (new Set(others).size !== others.length) {
      throw new ProtocolError("group_members_invalid");
    }
    for (const m of others) {
      if (typeof m !== "string" || !this._areFriends(me, m)) {
        throw new ProtocolError("group_members_invalid");
      }
      if (!Object.prototype.hasOwnProperty.call(keys, m)) {
        throw new ProtocolError("group_members_invalid");
      }
      this._validateKey(keys[m]);
    }
    const [maxGroups, maxMembers] = this._groupLimit(me);
    if (this._memberCount(me) >= maxGroups) {
      throw new ProtocolError("group_limit");
    }
    if (1 + others.length > maxMembers) {
      throw new ProtocolError("group_full");
    }
    const gid = randomHex(8);
    const ts = now();
    this.groups.set(gid, { id: gid, name: clean, owner: me, created_at: ts });
    this.groupMembers.push({ group_id: gid, username: me, joined_at: ts });
    let i = 1;
    for (const m of others) {
      this.groupMembers.push({ group_id: gid, username: m, joined_at: ts + i * 1e-6 });
      i += 1;
    }
    this._save();
    const outKeys = {};
    for (const m of others) {
      outKeys[m] = keys[m];
    }
    return { group: this.groupPayload(gid, me), keys: outKeys };
  }

  _groupOwnerOrRaise(me, groupId) {
    const g = this._group(groupId);
    if (g.owner !== me) {
      throw new ProtocolError("group_not_found");
    }
    return g;
  }

  groupAdd(me, groupId, members, keys) {
    this._requireUser(me);
    this._groupOwnerOrRaise(me, groupId);
    if (!Array.isArray(members) || !isPlainObject(keys) || members.length === 0) {
      throw new ProtocolError("group_members_invalid");
    }
    const [maxGroups, maxMembers] = this._groupLimit(me);
    const current = new Set(this.groupMembers.filter((gm) => gm.group_id === groupId).map((gm) => gm.username));
    const fresh = members.filter((m) => !current.has(m));
    if (fresh.length === 0 || fresh.length !== members.length || new Set(fresh).size !== fresh.length) {
      throw new ProtocolError("group_members_invalid");
    }
    for (const m of fresh) {
      if (typeof m !== "string" || !this._areFriends(me, m)) {
        throw new ProtocolError("group_members_invalid");
      }
      if (!Object.prototype.hasOwnProperty.call(keys, m)) {
        throw new ProtocolError("group_members_invalid");
      }
      this._validateKey(keys[m]);
    }
    if (current.size + fresh.length > maxMembers) {
      throw new ProtocolError("group_full");
    }
    for (const m of fresh) {
      if (this._memberCount(m) >= maxGroups) {
        throw new ProtocolError("group_limit", `${m} a atteint sa limite de groupes.`);
      }
    }
    const ts = now();
    fresh.forEach((m, idx) => {
      this.groupMembers.push({ group_id: groupId, username: m, joined_at: ts + idx * 1e-6 });
    });
    this._save();
    const outKeys = {};
    for (const m of fresh) {
      outKeys[m] = keys[m];
    }
    return { added: fresh, group: this.groupPayload(groupId, me), keys: outKeys };
  }

  groupRemove(me, groupId, username) {
    this._requireUser(me);
    this._groupOwnerOrRaise(me, groupId);
    if (username === me || typeof username !== "string" || !this._isMember(groupId, username)) {
      throw new ProtocolError("group_members_invalid");
    }
    this.groupMembers = this.groupMembers.filter((gm) => !(gm.group_id === groupId && gm.username === username));
    this._save();
    return { removed: username, group: this.groupPayload(groupId, me) };
  }

  groupLeave(me, groupId) {
    this._requireUser(me);
    const g = this._group(groupId);
    if (!this._isMember(groupId, me)) {
      throw new ProtocolError("group_not_found");
    }
    this.groupMembers = this.groupMembers.filter((gm) => !(gm.group_id === groupId && gm.username === me));
    const rest = this._membersOf(groupId)[0];
    if (!rest) {
      this.groups.delete(groupId);
      this.messages = this.messages.filter((m) => !(m.kind === "group" && m.target === groupId));
      this._purgeFilesWhere((f) => f.to_kind === "group" && f.to_target === groupId);
      const alive = new Set(this.messages.map((m) => m.id));
      this.deliveries = this.deliveries.filter((d) => alive.has(d.msg_id));
      this._save();
      return { deleted: true, group_id: groupId };
    }
    if (g.owner === me) {
      g.owner = rest.username;
    }
    this._save();
    return { deleted: false, group_id: groupId, group: this.groupPayload(groupId, rest.username) };
  }

  groupRename(me, groupId, name) {
    this._requireUser(me);
    this._groupOwnerOrRaise(me, groupId);
    const clean = this._cleanName(name);
    this.groups.get(groupId).name = clean;
    this._save();
    return { group: this.groupPayload(groupId, me) };
  }

  groupsList(me) {
    const gids = this.groupMembers
      .filter((gm) => gm.username === me)
      .map((gm) => gm.group_id)
      .filter((gid, idx, arr) => arr.indexOf(gid) === idx);
    const rows = gids
      .map((gid) => this.groups.get(gid))
      .filter(Boolean)
      .sort((a, b) => a.created_at - b.created_at);
    return rows.map((g) => this.groupPayload(g.id, me));
  }

  // ---------------------------------------------------------------- files
  purgeExpired() {
    const ts = now();
    const expired = [...this.files.values()].filter((f) => f.expires_at <= ts);
    for (const f of expired) {
      this._deleteFileChunks(f.id);
      this.files.delete(f.id);
    }
    for (const [th, s] of [...this.sessions.entries()]) {
      if (s.created_at < ts - SESSION_TTL) {
        this.sessions.delete(th);
      }
    }
    this._save();
    return { files: expired.length, bytes: expired.reduce((sum, f) => sum + (Number(f.size) || 0), 0) };
  }

  _canAccessFile(me, f) {
    if (f.uploader === me) {
      return true;
    }
    if (f.to_kind === "dm") {
      return f.to_target === me;
    }
    if (f.to_kind === "group") {
      return this._isMember(f.to_target, me);
    }
    return false;
  }

  fileBegin(me, name, size, sha256, toKind, toTarget) {
    const user = this._requireUser(me);
    const lim = planLimits(user.plan);
    if (typeof name !== "string" || !name.trim() || charLength(name) > 200) {
      throw new ProtocolError("bad_request", "Nom de fichier invalide.");
    }
    if (typeof size !== "number" || !Number.isInteger(size) || size <= 0) {
      throw new ProtocolError("bad_request", "Taille de fichier invalide.");
    }
    if (size > Number(lim.max_file)) {
      throw new ProtocolError("file_too_large");
    }
    if (!isHex(String(sha256 || ""), 64)) {
      throw new ProtocolError("bad_request", "Empreinte SHA-256 invalide.");
    }
    if (toKind === "dm") {
      if (typeof toTarget !== "string" || !this._areFriends(me, toTarget)) {
        throw new ProtocolError("not_friend");
      }
    } else if (toKind === "group") {
      if (typeof toTarget !== "string" || !this._isMember(toTarget, me)) {
        throw new ProtocolError("group_not_found");
      }
    } else {
      throw new ProtocolError("bad_request", "Destinataire de fichier invalide.");
    }
    const chunks = Math.ceil(size / CHUNK_RAW);
    if (chunks > MAX_CHUNKS) {
      throw new ProtocolError("file_too_large", "Fichier trop découpé, réduis la taille.");
    }
    const ts = now();
    let used = 0;
    for (const f of this.files.values()) {
      if (f.uploader === me && f.expires_at > ts) {
        used += Number(f.size) || 0;
      }
    }
    if (used + size > Number(lim.max_storage)) {
      throw new ProtocolError("storage_full");
    }
    const fid = randomHex(12);
    const expires = ts + Number(lim.file_days) * 86400;
    const parts = name.trim().split(/[\\/]/);
    const base = parts[parts.length - 1];
    this.files.set(fid, {
      id: fid,
      uploader: me,
      name: base,
      size,
      sha256,
      chunk_size: CHUNK_RAW,
      chunks,
      to_kind: toKind,
      to_target: toTarget,
      created_at: ts,
      expires_at: expires,
      completed: 0,
      stored: [],
    });
    this._save();
    return { file_id: fid, chunk_size: CHUNK_RAW, chunks, expires_at: expires };
  }

  _chunkPath(fileId, idx) {
    return path.join(this.chunksDir, fileId, `${idx}.bin`);
  }

  fileChunk(me, fileId, index, data) {
    const f = this.files.get(fileId);
    if (!f || f.uploader !== me) {
      throw new ProtocolError("file_not_found");
    }
    if (f.completed) {
      throw new ProtocolError("bad_request", "Fichier déjà terminé.");
    }
    let idx;
    let raw;
    try {
      idx = toInt(index);
      if (idx === null) {
        throw new Error("index");
      }
      raw = b64dStrict(data);
    } catch {
      throw new ProtocolError("bad_request", "Morceau invalide.");
    }
    if (idx < 0 || idx >= f.chunks || raw.length > f.chunk_size) {
      throw new ProtocolError("bad_request", "Morceau hors limites.");
    }
    const expected = idx === f.chunks - 1 ? f.size - idx * f.chunk_size : f.chunk_size;
    if (raw.length !== expected) {
      throw new ProtocolError("bad_request", "Taille de morceau incorrecte.");
    }
    const target = this._chunkPath(f.id, idx);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, raw);
    if (!f.stored.includes(idx)) {
      f.stored.push(idx);
    }
    this._save();
    return { received: f.stored.length, chunks: f.chunks };
  }

  fileComplete(me, fileId) {
    const f = this.files.get(fileId);
    if (!f || f.uploader !== me) {
      throw new ProtocolError("file_not_found");
    }
    const got = f.stored.length;
    if (got !== f.chunks) {
      throw new ProtocolError("bad_request", `Fichier incomplet (${got}/${f.chunks} morceaux).`);
    }
    f.completed = 1;
    this._save();
    return { file: this.fileMeta(f.id) };
  }

  fileMeta(fileId) {
    const f = this.files.get(fileId);
    if (!f) {
      throw new ProtocolError("file_not_found");
    }
    return {
      file_id: f.id,
      name: f.name,
      size: f.size,
      sha256: f.sha256,
      chunks: f.chunks,
      chunk_size: f.chunk_size,
      uploader: f.uploader,
      to_kind: f.to_kind,
      to_target: f.to_target,
      completed: Boolean(f.completed),
      expires_at: f.expires_at,
    };
  }

  fileInfo(me, fileId) {
    this._requireUser(me);
    const f = this.files.get(fileId);
    if (!f || f.expires_at <= now()) {
      throw new ProtocolError("file_not_found");
    }
    if (!this._canAccessFile(me, f)) {
      throw new ProtocolError("file_forbidden");
    }
    return { file: this.fileMeta(f.id) };
  }

  fileGet(me, fileId, index) {
    this._requireUser(me);
    const f = this.files.get(fileId);
    if (!f || f.expires_at <= now()) {
      throw new ProtocolError("file_not_found");
    }
    if (!this._canAccessFile(me, f)) {
      throw new ProtocolError("file_forbidden");
    }
    if (!f.completed) {
      throw new ProtocolError("file_not_found");
    }
    const idx = toInt(index);
    if (idx === null) {
      throw new ProtocolError("bad_request");
    }
    if (idx < 0 || idx >= f.chunks) {
      throw new ProtocolError("file_not_found");
    }
    if (!f.stored.includes(idx)) {
      throw new ProtocolError("file_not_found");
    }
    let raw;
    try {
      raw = fs.readFileSync(this._chunkPath(f.id, idx));
    } catch {
      throw new ProtocolError("file_not_found");
    }
    return { index: idx, data: b64e(raw), chunks: f.chunks };
  }

  // ---------------------------------------------------------------- presence / lookup
  setLastSeen(username, ts) {
    const row = this._user(username);
    if (!row) {
      return;
    }
    row.last_seen = ts;
    this._save();
  }

  getRequest(requestId) {
    const rid = toInt(requestId);
    if (rid === null) {
      return null;
    }
    return this.friendRequests.find((r) => r.id === rid) || null;
  }

  // ---------------------------------------------------------------- admin
  setPlan(username, plan) {
    if (!Object.prototype.hasOwnProperty.call(PLANS, plan)) {
      throw new ProtocolError("bad_request", "Offre inconnue (free|pro).");
    }
    const u = this._user(username);
    if (!u) {
      return false;
    }
    u.plan = plan;
    this._save();
    return true;
  }

  stats() {
    return {
      users: this.users.size,
      friendships: this.friends.length,
      groups: this.groups.size,
      messages: this.messages.length,
      pending_deliveries: this.deliveries.filter((d) => !d.delivered).length,
      files: this.files.size,
      file_bytes: [...this.files.values()].reduce((sum, f) => sum + (Number(f.size) || 0), 0),
    };
  }
}

module.exports = { RelayCore, passwordHash, verifyPassword };
