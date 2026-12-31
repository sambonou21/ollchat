"use strict";

const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");

const { RelayApp } = require("./app");
const { RelayCore } = require("./store");
const { connect } = require("./wsclient");
const { APP_VERSION, CHUNK_RAW, MAX_FRAME_BYTES, PROTO_VERSION, now } = require("./protocol");

// Built-in scenario: mirrors relay/server.py self-test checks alongside Node
// transport checks (health endpoint, fragmentation, ping/pong, malformed frames).

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ---------------------------------------------------------------- test crypto
function newIdentity() {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("x25519");
  return { priv: privateKey, pub: publicKey };
}

function pubHex(identity) {
  const der = identity.pub.export({ type: "spki", format: "der" });
  return der.subarray(der.length - 32).toString("hex");
}

function pairKey(privKey, pubKey) {
  return crypto.diffieHellman({ privateKey: privKey, publicKey: pubKey });
}

function wrapKey(shared) {
  return crypto.createHash("sha256").update(shared).digest();
}

function seal(key, plaintext, aad = null) {
  const nonce = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv("aes-256-gcm", key, nonce);
  if (aad) {
    cipher.setAAD(Buffer.from(aad, "utf8"));
  }
  const ct = Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()]);
  return { nonce, ct, nonceB64: nonce.toString("base64"), ctB64: ct.toString("base64") };
}

function openSeal(key, nonceB64, ctB64, aad = null) {
  const nonce = Buffer.from(nonceB64, "base64");
  const data = Buffer.from(ctB64, "base64");
  if (data.length < 17) {
    return null;
  }
  const tag = data.subarray(data.length - 16);
  const body = data.subarray(0, data.length - 16);
  const decipher = crypto.createDecipheriv("aes-256-gcm", key, nonce);
  if (aad) {
    decipher.setAAD(Buffer.from(aad, "utf8"));
  }
  decipher.setAuthTag(tag);
  try {
    return Buffer.concat([decipher.update(body), decipher.final()]);
  } catch {
    return null;
  }
}

function wrapPrivate(identity, password) {
  const salt = crypto.randomBytes(16);
  const key = crypto.scryptSync(Buffer.from(password, "utf8"), salt, 32, {
    N: 16384,
    r: 8,
    p: 1,
    maxmem: 64 * 1024 * 1024,
  });
  const raw = identity.priv.export({ type: "pkcs8", format: "der" });
  const sealed = seal(key, raw);
  return {
    salt: salt.toString("base64"),
    nonce: sealed.nonceB64,
    ct: sealed.ctB64,
  };
}

function unwrapPrivate(wrapped, password) {
  const salt = Buffer.from(wrapped.salt, "base64");
  const key = crypto.scryptSync(Buffer.from(password, "utf8"), salt, 32, {
    N: 16384,
    r: 8,
    p: 1,
    maxmem: 64 * 1024 * 1024,
  });
  return openSeal(key, wrapped.nonce, wrapped.ct);
}

function wrapKeyFor(sender, recipientPub, gkey) {
  const shared = pairKey(sender.priv, recipientPub);
  return (() => {
    const sealed = seal(wrapKey(shared), gkey);
    return { nonce: sealed.nonceB64, ct: sealed.ctB64 };
  })();
}

function unwrapKeyFrom(recipient, senderPub, wrapped) {
  const shared = pairKey(recipient.priv, senderPub);
  return openSeal(wrapKey(shared), wrapped.nonce, wrapped.ct);
}

function aesEncrypt(key, nonce, plaintext, aad) {
  const cipher = crypto.createCipheriv("aes-256-gcm", key, nonce);
  if (aad) {
    cipher.setAAD(Buffer.from(aad, "utf8"));
  }
  return Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()]);
}

function aesDecrypt(key, nonce, data, aad) {
  const tag = data.subarray(data.length - 16);
  const body = data.subarray(0, data.length - 16);
  const decipher = crypto.createDecipheriv("aes-256-gcm", key, nonce);
  if (aad) {
    decipher.setAAD(Buffer.from(aad, "utf8"));
  }
  decipher.setAuthTag(tag);
  try {
    return Buffer.concat([decipher.update(body), decipher.final()]);
  } catch {
    return null;
  }
}

function sha256Hex(data) {
  return crypto.createHash("sha256").update(data).digest("hex");
}

function httpGet(port, urlPath) {
  return new Promise((resolve, reject) => {
    const req = http.get({ host: "127.0.0.1", port, path: urlPath }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => {
        resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString("utf8") });
      });
    });
    req.on("error", reject);
    req.setTimeout(5000, () => {
      req.destroy(new Error("timeout http"));
    });
  });
}

async function runSelfTest(reportPath) {
  const tmpdir = fs.mkdtempSync(path.join(os.tmpdir(), "ollchat-node-selftest-"));
  const dbPath = path.join(tmpdir, "relay.json");
  const lines = [];
  const results = [];

  function check(name, ok, detail = "") {
    results.push([name, Boolean(ok), detail]);
    lines.push(`[${ok ? "OK" : "FAIL"}] ${name}${detail ? ` - ${detail}` : ""}`);
  }

  const core = new RelayCore(dbPath);
  const app = new RelayApp(core, { host: "127.0.0.1", port: 0, pingInterval: 0 });
  const addr = await app.listen(0, "127.0.0.1");
  const port = addr.port;
  const url = `ws://127.0.0.1:${port}`;
  const created = [];
  const open = async () => {
    const c = await connect(url);
    created.push(c);
    return c;
  };

  try {
    // --- crypto primitives (client side) -----------------------------
    const idA = newIdentity();
    const idB = newIdentity();
    const idC = newIdentity();
    const ka = pairKey(idA.priv, idB.pub);
    const kb = pairKey(idB.priv, idA.pub);
    check("crypto pair key matches", ka.equals(kb) && ka.length === 32);
    const wrapped = wrapPrivate(idA, "motdepasse-test");
    const rawPrivA = idA.priv.export({ type: "pkcs8", format: "der" });
    check("private key wrap roundtrip", unwrapPrivate(wrapped, "motdepasse-test").equals(rawPrivA));
    const sealedTest = seal(ka, Buffer.from("bonjour chiffre", "utf8"));
    check(
      "AEAD roundtrip",
      openSeal(kb, sealedTest.nonceB64, sealedTest.ctB64).toString("utf8") === "bonjour chiffre"
    );

    // --- registration / login ----------------------------------------
    const alice = await open();
    let r = await alice.call("register", {
      username: "alice",
      password: "motdepasse-alice",
      pub_key: pubHex(idA),
      priv_wrapped: wrapped,
    });
    check(
      "register alice",
      r.ok === true && r.profile && r.profile.username === "alice",
      String(r.error || "")
    );
    const aliceToken = r.token || "";
    const aliceCode = r.profile.friend_code;
    check(
      "friend code format",
      aliceCode.startsWith("SWBS-") && aliceCode.length === 14,
      aliceCode
    );

    r = await alice.call("register", {
      username: "alice",
      password: "motdepasse-alice",
      pub_key: pubHex(idA),
      priv_wrapped: wrapped,
    });
    check("duplicate username refused", r.error === "username_taken");

    const bob = await open();
    r = await bob.call("register", {
      username: "bob",
      password: "motdepasse-bob",
      pub_key: pubHex(idB),
      priv_wrapped: wrapped,
    });
    const bobToken = r.token || "";
    check("register bob", r.ok === true);

    const bad = await open();
    r = await bad.call("login", { username: "alice", password: "mauvais" });
    check("bad password refused", r.error === "bad_credentials");
    r = await bad.call("friends_list");
    check("unauthenticated refused", r.error === "unauthorized");
    bad.close();

    // --- friends ------------------------------------------------------
    r = await bob.call("lookup_code", { code: aliceCode });
    check("lookup friend code", r.ok === true && r.user.username === "alice");
    r = await bob.call("friend_request", { code: "SWBS-0000-0000" });
    check("unknown code refused", r.error === "code_not_found");
    r = await bob.call("friend_request", { code: aliceCode });
    check("bob sends friend request", r.ok === true && r.auto_accepted === false);
    let ev = await alice.waitEvent("friend_request");
    check(
      "alice receives friend_request event",
      ev !== null && ev.request.from === "bob"
    );
    const reqId = ev ? ev.request.id : 0;
    r = await alice.call("friend_respond", { request_id: reqId, accept: true });
    check(
      "alice accepts request",
      r.ok === true && r.friend && r.friend.username === "bob"
    );
    ev = await bob.waitEvent("friend_accepted");
    check("bob receives friend_accepted event", ev !== null && ev.username === "alice");
    r = await alice.call("friends_list");
    const onlineMap = Object.fromEntries((r.friends || []).map((x) => [x.username, x]));
    check(
      "friends list includes bob online",
      "bob" in onlineMap && onlineMap.bob.online === true
    );
    r = await bob.call("friend_request", { code: aliceCode });
    check("double friend refused", r.error === "already_friend");

    // --- presence / typing -------------------------------------------
    alice.clearEvents();
    bob.clearEvents();
    const third = await open();
    r = await third.call("register", {
      username: "carol",
      password: "motdepasse-carol",
      pub_key: pubHex(idC),
      priv_wrapped: wrapped,
    });
    const carolCode = r.profile.friend_code;
    void carolCode;
    r = await bob.call("typing", { to_kind: "dm", to: "alice" });
    ev = await alice.waitEvent("typing");
    check("typing event relayed", ev !== null && ev.from === "bob");

    // --- offline DM: alice disconnects, bob sends, alice reconnects --
    alice.close();
    await sleep(400);
    r = await bob.call("friends_list");
    const st = Object.fromEntries((r.friends || []).map((x) => [x.username, x]));
    check("presence offline visible", st.alice && st.alice.online === false);
    const clientId = crypto.randomBytes(8).toString("hex");
    const offlinePayload = Buffer.from(
      JSON.stringify({ type: "text", text: "message hors ligne", sent_at: now() }),
      "utf8"
    );
    const off = seal(ka, offlinePayload);
    const n1 = off.nonceB64;
    const c1 = off.ctB64;
    r = await bob.call("send", {
      kind: "dm",
      target: "alice",
      client_id: clientId,
      nonce: n1,
      ct: c1,
    });
    check("offline send stored", r.ok === true && r.duplicate === false);
    const offlineSeq = r.seq;
    r = await bob.call("send", {
      kind: "dm",
      target: "alice",
      client_id: clientId,
      nonce: n1,
      ct: c1,
    });
    check(
      "duplicate send idempotent",
      r.ok === true && r.duplicate === true && r.seq === offlineSeq
    );

    const alice2 = await open();
    r = await alice2.call("auth", { token: aliceToken });
    check(
      "auth with token",
      r.ok === true && r.profile && r.profile.username === "alice"
    );
    let msgs = [];
    ev = await alice2.waitEvent("sync", 1500);
    if (ev) {
      msgs = ev.messages;
    }
    if (!msgs.length) {
      r = await alice2.call("sync");
      msgs = r.messages || [];
    }
    check(
      "offline message delivered on reconnect",
      msgs.length === 1 && msgs[0].client_id === clientId,
      `${msgs.length} message(s)`
    );
    if (msgs.length) {
      const opened = openSeal(ka, msgs[0].nonce, msgs[0].ct);
      check(
        "offline message decrypts",
        opened !== null && JSON.parse(opened.toString("utf8")).text === "message hors ligne"
      );
      r = await alice2.call("ack", { ids: [msgs[0].seq] });
      check("ack marks delivered", r.acked === 1);
      r = await alice2.call("sync");
      check("no message after ack", Array.isArray(r.messages) && r.messages.length === 0);
    }

    // --- online DM ----------------------------------------------------
    alice2.clearEvents();
    bob.clearEvents();
    const cid2 = crypto.randomBytes(8).toString("hex");
    const onlineSealed = seal(ka, Buffer.from(JSON.stringify({ type: "text", text: "salut en direct" }), "utf8"));
    r = await alice2.call("send", {
      kind: "dm",
      target: "bob",
      client_id: cid2,
      nonce: onlineSealed.nonceB64,
      ct: onlineSealed.ctB64,
    });
    check("online send accepted", r.ok === true);
    ev = await bob.waitEvent("message");
    check(
      "online DM pushed",
      ev !== null && ev.message.sender === "alice" && ev.message.client_id === cid2
    );
    if (ev) {
      check(
        "online DM decrypts",
        openSeal(kb, ev.message.nonce, ev.message.ct) !== null
      );
      await bob.call("ack", { ids: [ev.message.seq] });
    }
    r = await alice2.call("history", { kind: "dm", target: "bob", limit: 50 });
    check("dm history has 2 messages", (r.messages || []).length === 2);
    r = await third.call("send", {
      kind: "dm",
      target: "alice",
      client_id: "x1",
      nonce: n1,
      ct: c1,
    });
    check("non-friend DM refused", r.error === "not_friend");

    // --- groups -------------------------------------------------------
    const gkey = crypto.randomBytes(32);
    const gw = wrapKeyFor(idA, idB.pub, gkey);
    r = await alice2.call("group_create", {
      name: "Atelier SWBS",
      members: ["bob"],
      keys: { bob: gw },
    });
    check(
      "group create",
      r.ok === true && r.group && r.group.members.length === 2,
      String(r.error || "")
    );
    const gid = r.group.id;
    ev = await bob.waitEvent("group_added");
    check(
      "bob receives group_added with key",
      ev !== null && ev.group.id === gid && Boolean(ev.key)
    );
    if (ev) {
      const unwrapped = unwrapKeyFrom(idB, idA.pub, ev.key);
      check("group key unwraps", unwrapped !== null && unwrapped.equals(gkey));
    }
    bob.clearEvents();
    alice2.clearEvents();
    const cid3 = crypto.randomBytes(8).toString("hex");
    const gsealed = seal(
      gkey,
      Buffer.from(JSON.stringify({ type: "text", text: "salut le groupe" }), "utf8"),
      "ollchat-msg"
    );
    const n3 = gsealed.nonceB64;
    const c3 = gsealed.ctB64;
    r = await bob.call("send", {
      kind: "group",
      target: gid,
      client_id: cid3,
      nonce: n3,
      ct: c3,
    });
    check("group message accepted", r.ok === true);
    ev = await alice2.waitEvent("message");
    check("group message pushed to member", ev !== null && ev.message.target === gid);
    r = await third.call("send", {
      kind: "group",
      target: gid,
      client_id: "x2",
      nonce: n3,
      ct: c3,
    });
    check("non-member group send refused", r.error === "group_not_found");
    r = await third.call("history", { kind: "group", target: gid });
    check("non-member group history refused", r.error === "group_not_found");
    r = await third.call("friend_request", { code: aliceCode });
    check("carol sends friend request to alice", r.ok === true, String(r.error || ""));
    ev = await alice2.waitEvent("friend_request");
    check("alice receives carol request", ev !== null && ev.request.from === "carol");
    if (ev) {
      r = await alice2.call("friend_respond", { request_id: ev.request.id, accept: true });
      check("alice accepts carol", r.ok === true);
    }
    r = await alice2.call("group_add", {
      group_id: gid,
      members: ["carol"],
      keys: { carol: wrapKeyFor(idA, idC.pub, gkey) },
    });
    check(
      "group_add member",
      r.ok === true && r.group && r.group.members.length === 3,
      String(r.error || "")
    );
    ev = await third.waitEvent("group_added");
    check("carol receives group_added", ev !== null && ev.group.id === gid);
    r = await third.call("group_leave", { group_id: gid });
    check("carol leaves group", r.ok === true && r.deleted === false);
    r = await third.call("send", {
      kind: "group",
      target: gid,
      client_id: "x3",
      nonce: n3,
      ct: c3,
    });
    check("left member can no longer send", r.error === "group_not_found");
    r = await alice2.call("groups_list");
    check(
      "groups_list for alice",
      (r.groups || []).length === 1 && r.groups[0].name === "Atelier SWBS"
    );

    // --- files --------------------------------------------------------
    const blob = crypto.randomBytes(CHUNK_RAW + 1234); // 2 chunks
    const fkey = crypto.randomBytes(32);
    const fnonce = crypto.randomBytes(12);
    const cipher = aesEncrypt(fkey, fnonce, blob, "ollchat-msg");
    const sha = sha256Hex(blob);
    const csha = sha256Hex(cipher);
    r = await alice2.call("file_begin", {
      name: "rapport.bin",
      size: cipher.length,
      sha256: csha,
      to_kind: "dm",
      to_target: "bob",
    });
    check("file_begin", r.ok === true && r.chunks === 2, String(r.error || ""));
    const fid = r.file_id || "";
    const cs = r.chunk_size || CHUNK_RAW;
    const chunks = [];
    for (let i = 0; i < cipher.length; i += cs) {
      chunks.push(cipher.subarray(i, i + cs));
    }
    let okc = true;
    for (let i = 0; i < chunks.length; i += 1) {
      const rr = await alice2.call("file_chunk", {
        file_id: fid,
        index: i,
        data: chunks[i].toString("base64"),
      });
      okc = okc && rr.ok === true;
    }
    check("file chunks uploaded", okc, `${chunks.length} chunks`);
    r = await alice2.call("file_complete", { file_id: fid });
    check("file_complete", r.ok === true && r.file.completed === true);
    let got = Buffer.alloc(0);
    r = await bob.call("file_get", { file_id: fid, index: 0 });
    check("bob downloads chunk 0", r.ok === true);
    got = Buffer.concat([got, Buffer.from(r.data || "", "base64")]);
    r = await bob.call("file_get", { file_id: fid, index: 1 });
    got = Buffer.concat([got, Buffer.from(r.data || "", "base64")]);
    check("downloaded ciphertext matches", got.equals(cipher));
    const plain = aesDecrypt(fkey, fnonce, got, "ollchat-msg");
    check(
      "downloaded file decrypts + sha matches",
      plain !== null && plain.equals(blob) && sha256Hex(plain) === sha
    );
    r = await third.call("file_get", { file_id: fid, index: 0 });
    check("third user forbidden on file", r.error === "file_forbidden");
    r = await alice2.call("file_begin", {
      name: "trop-gros.bin",
      size: 25 * 1024 * 1024 + 1,
      sha256: sha,
      to_kind: "dm",
      to_target: "bob",
    });
    check("free plan file size limit", r.error === "file_too_large");
    r = await alice2.call("file_begin", {
      name: "groupe.bin",
      size: cipher.length,
      sha256: csha,
      to_kind: "group",
      to_target: gid,
    });
    check("group file_begin", r.ok === true);
    const gfid = r.file_id || "";
    for (let i = 0; i < chunks.length; i += 1) {
      await alice2.call("file_chunk", {
        file_id: gfid,
        index: i,
        data: chunks[i].toString("base64"),
      });
    }
    await alice2.call("file_complete", { file_id: gfid });
    r = await bob.call("file_get", { file_id: gfid, index: 0 });
    check("group member can download group file", r.ok === true);
    r = await third.call("file_get", { file_id: gfid, index: 0 });
    check("non-member cannot download group file", r.error === "file_forbidden");

    // --- plan / quota -------------------------------------------------
    r = await third.call("register", {
      username: "dave",
      password: "motdepasse-dave",
      pub_key: pubHex(newIdentity()),
      priv_wrapped: wrapped,
    });
    core.setPlan("alice", "pro");
    r = await alice2.call("me");
    check(
      "pro plan reflected",
      r.profile.plan === "pro" && r.profile.limits.max_file === 2 * 1024 ** 3
    );
    r = await alice2.call("file_begin", {
      name: "gros-pro.bin",
      size: 40 * 1024 * 1024,
      sha256: sha,
      to_kind: "dm",
      to_target: "bob",
    });
    check("pro plan accepts 40 Mo file_begin", r.ok === true, String(r.error || ""));
    r = await third.call("file_begin", {
      name: "q1.bin",
      size: 20 * 1024 * 1024,
      sha256: sha,
      to_kind: "dm",
      to_target: "alice",
    });
    check("non-friend file refused", r.error === "not_friend", String(r.error || ""));
    core.setPlan("alice", "free");
    await alice2.call("file_begin", {
      name: "q2.bin",
      size: 20 * 1024 * 1024,
      sha256: sha,
      to_kind: "dm",
      to_target: "bob",
    });
    await alice2.call("file_begin", {
      name: "q3.bin",
      size: 20 * 1024 * 1024,
      sha256: sha,
      to_kind: "dm",
      to_target: "bob",
    });
    r = await alice2.call("file_begin", {
      name: "q4.bin",
      size: 19 * 1024 * 1024,
      sha256: sha,
      to_kind: "dm",
      to_target: "bob",
    });
    check("quota accepts up to 100 Mo", r.ok === true, String(r.error || ""));
    r = await alice2.call("file_begin", {
      name: "q5.bin",
      size: 20 * 1024 * 1024,
      sha256: sha,
      to_kind: "dm",
      to_target: "bob",
    });
    check("storage quota enforced (free 100 Mo)", r.error === "storage_full", String(r.error || ""));

    // --- cleanup / logout / delete ------------------------------------
    const purged = core.purgeExpired();
    check("purge_expired runs", Number.isInteger(purged.files));
    r = await bob.call("logout");
    check("logout", r.ok === true);
    const bob2 = await open();
    r = await bob2.call("auth", { token: bobToken });
    check("token invalid after logout", r.error === "unauthorized");
    r = await third.call("delete_account", { password: "motdepasse-dave" });
    check("delete_account", r.ok === true);
    r = await third.call("login", { username: "dave", password: "motdepasse-dave" });
    check("deleted account cannot login", r.error === "bad_credentials");

    // --- Node transport extras ----------------------------------------
    const health = await httpGet(port, "/health");
    let healthJson = null;
    try {
      healthJson = JSON.parse(health.body);
    } catch {
      healthJson = null;
    }
    check(
      "http health endpoint",
      health.status === 200 &&
        healthJson !== null &&
        healthJson.ok === true &&
        healthJson.service === "ollchat-relay-node" &&
        healthJson.protocol === PROTO_VERSION,
      `${health.status}`
    );
    const missing = await httpGet(port, "/nope");
    check("http unknown path 404", missing.status === 404);

    const extra = await open();
    r = await extra.call("ping");
    check(
      "protocol ping op",
      r.ok === true && r.pong === true && r.version === APP_VERSION && r.protocol === PROTO_VERSION
    );
    await extra.call("auth", { token: aliceToken });
    r = await extra.call("operation_inconnue");
    check(
      "unknown op refused",
      r.error === "bad_request" && String(r.message || "").includes("Opération inconnue")
    );
    extra.sendText("{not json");
    const badJson = await extra.waitNext(
      (m) => m && m.ok === false && m.error === "bad_request" && m.message === "JSON invalide.",
      2000
    );
    check("invalid JSON refused", badJson !== null);

    const frag = await open();
    const fragPromise = frag.waitNext((m) => m && m.id === 1, 2000);
    frag.sendFragmentedText(JSON.stringify({ id: 1, op: "ping" }), 7);
    const fragResp = await fragPromise;
    check(
      "fragmented frame reassembled (ping in between)",
      fragResp !== null && fragResp.ok === true && fragResp.pong === true
    );

    const beforePongs = frag.pongs;
    frag.sendPing();
    const pingDeadline = Date.now() + 1500;
    while (frag.pongs === beforePongs && Date.now() < pingDeadline) {
      await sleep(25);
    }
    check("websocket ping answered with pong", frag.pongs > beforePongs);

    // A frame larger than MAX_FRAME_BYTES must close the socket with 1009.
    const big = await open();
    const closeCodePromise = new Promise((resolve) => {
      big.once("closeframe", (code) => resolve(code));
      setTimeout(() => resolve(0), 2000);
    });
    const huge = Buffer.alloc(64);
    huge[0] = 0x81; // FIN + text
    huge[1] = 0x80 | 127; // masked, 64-bit length
    huge.writeUInt32BE(0, 2);
    huge.writeUInt32BE(MAX_FRAME_BYTES + 1, 6);
    crypto.randomBytes(4).copy(huge, 10);
    big.socket.write(huge);
    const closeCode = await closeCodePromise;
    check("oversize frame closed with 1009", closeCode === 1009, `code ${closeCode}`);
    big.destroy();
  } catch (err) {
    check("unexpected exception", false, `${err && err.name ? err.name : "Error"}: ${err && err.message ? err.message : err}`);
    lines.push(err && err.stack ? err.stack : String(err));
  } finally {
    for (const c of created) {
      try {
        c.destroy();
      } catch {
        /* ignore */
      }
    }
    await app.close();
    core.close();
    try {
      fs.rmSync(tmpdir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }

  const failures = results.filter((x) => !x[1]);
  lines.push("");
  lines.push(`RESULTAT: ${failures.length ? "ECHEC" : "OK"} (${results.length - failures.length}/${results.length})`);
  const body = `${lines.join("\n")}\n`;
  if (reportPath) {
    fs.writeFileSync(reportPath, body, "utf8");
    console.log(lines.slice(-4).join("\n"));
  } else {
    console.log(body);
  }
  return failures.length ? 1 : 0;
}

module.exports = { runSelfTest };
