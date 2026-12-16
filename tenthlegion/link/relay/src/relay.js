// SPDX-License-Identifier: MIT
// One Durable Object per host id (PROTOCOL.md 3): sockets, presence, mailbox, revocation, pairing, offline push.
// Everything survives hibernation: socket roles live in attachments, the rest in this object's SQLite storage.

import { DurableObject } from "cloudflare:workers";
import { b64u, tryB64u, keyId, verify, challengeMsg, checkCert, checkRevocation, randomB64u } from "./crypto.js";
import { apnsConfigured, makeJwt, sendPush, notice, deadToken, JWT_TTL_MS } from "./apns.js";
import { RoomQuota, admitNewHost, quotaResponse, QUOTA_CODE, QUOTA_REASON, QUOTA_FRAME } from "./quota.js";

const MIB = 1024 * 1024;
const AUTH_MS = 10_000;
const PAIR_MS = 120_000;
const PAIR_MAX = 5;
const MAIL_MAX = 500;
const MAIL_TTL_MS = 7 * 24 * 3600 * 1000;
const TOKENS_MAX = 20;
const OPEN = 1;

export class Relay extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.quota = new RoomQuota(this.sql, env);
    this.tables = this.sql.exec("SELECT count(*) AS n FROM sqlite_master WHERE name IN ('kv','mail')").one().n === 2;
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  // ------------------------------------------------------------ storage

  init() {
    if (this.tables) return;
    this.sql.exec("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS mail (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, src TEXT NOT NULL, d TEXT NOT NULL)");
    this.tables = true;
  }

  get(k, dflt) {
    if (!this.tables) return dflt;
    const rows = this.sql.exec("SELECT v FROM kv WHERE k = ?", k).toArray();
    return rows.length ? JSON.parse(rows[0].v) : dflt;
  }

  put(k, v) {
    this.init();
    this.sql.exec("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", k, JSON.stringify(v));
  }

  del(k) {
    if (this.tables) this.sql.exec("DELETE FROM kv WHERE k = ?", k);
  }

  num(name, dflt) {
    const n = Number(this.env[name]);
    return Number.isFinite(n) && n > 0 ? n : dflt;
  }

  get hostTimeout() {
    return this.num("HOST_TIMEOUT_MS", 90_000);
  }

  state() {
    return this.get("state", { online: false, since: 0 });
  }

  mailCount() {
    return this.tables ? this.sql.exec("SELECT count(*) AS n FROM mail").one().n : 0;
  }

  expireMail(now) {
    if (this.tables) this.sql.exec("DELETE FROM mail WHERE ts < ?", now - MAIL_TTL_MS);
  }

  // ------------------------------------------------------------ sockets

  att(ws) {
    return ws.deserializeAttachment() || {};
  }

  live(role) {
    return this.ctx.getWebSockets().filter((ws) => {
      if (ws.readyState !== OPEN) return false;
      const a = this.att(ws);
      return !a.gone && (!role || a.role === role);
    });
  }

  hostSocket() {
    return this.live("host")[0] || null;
  }

  devices(dev) {
    return this.live("device").filter((ws) => !dev || this.att(ws).dev === dev);
  }

  send(ws, frame) {
    try {
      ws.send(typeof frame === "string" ? frame : JSON.stringify(frame));
    } catch {
      /* socket already gone */
    }
  }

  // Close without running the "dropped" bookkeeping (replaced, revoked, refused before auth).
  quiet(ws, code, reason) {
    ws.serializeAttachment({ ...this.att(ws), gone: true });
    try {
      ws.close(code, reason);
    } catch {
      /* already closed */
    }
  }

  // Refused sockets are plain (non-hibernatable) ones: a hibernatable socket closed before the 101 never tells the client.
  refuse(client, server, code, reason, frame) {
    server.accept();
    if (frame) this.send(server, frame);
    server.close(code, reason);
    return new Response(null, { status: 101, webSocket: client });
  }

  shut(ws, code, reason, since) {
    const a = this.att(ws);
    this.quiet(ws, code, reason);
    if (!a.gone) this.dropped(a, code, since);
  }

  dropped(a, code, since) {
    if (a.role === "host") {
      const at = since ?? (code === 1000 || code === 1001 ? Date.now() : a.seen || a.at);
      if (!this.hostSocket()) this.goOffline(at);
    } else if (a.role === "device" && a.dev && !this.devices(a.dev).length) {
      const h = this.hostSocket();
      if (h) this.send(h, { t: "presence", dev: a.dev, online: false });
    }
    this.schedule();
  }

  lastAlive(ws) {
    const a = this.att(ws);
    const auto = this.ctx.getWebSocketAutoResponseTimestamp(ws);
    return Math.max(a.at || 0, a.seen || 0, auto ? auto.getTime() : 0);
  }

  // Host liveness: time out a silent host, and repair "online" left over from a restart that dropped sockets.
  refresh() {
    const st = this.state();
    const h = this.hostSocket();
    if (h) {
      const last = this.lastAlive(h);
      if (Date.now() - last > this.hostTimeout) this.shut(h, 1001, "heartbeat timeout", last);
      else if (last - (st.seen || 0) > 30_000) this.put("state", { ...st, seen: last });
    } else if (st.online) {
      this.goOffline(st.seen || st.since);
    }
    return this.state();
  }

  goOffline(since) {
    this.put("state", { online: false, since });
    for (const d of this.live("device")) this.send(d, { t: "host", online: false, since });
    for (const p of this.live("pair")) {
      this.send(p, { t: "pair_no", why: "host_offline" });
      this.quiet(p, 1000, "host offline");
    }
    if (apnsConfigured(this.env) && this.get("tokens", []).length) {
      this.put("push", { due: since + this.num("OFFLINE_PUSH_MS", 300_000), sent: false, since });
    } else {
      this.del("push");
    }
    this.schedule();
  }

  // One alarm covers every deadline: auth 10 s, pairing 2 min, host heartbeat, offline push, mailbox expiry.
  schedule() {
    const due = [];
    for (const ws of this.live()) {
      const a = this.att(ws);
      if (a.role === "auth") due.push(a.at + AUTH_MS);
      else if (a.role === "pair") due.push(a.at + PAIR_MS);
      else if (a.role === "host") due.push(this.lastAlive(ws) + this.hostTimeout + 50);
    }
    const push = this.get("push", null);
    if (push && !push.sent) due.push(push.due);
    if (this.tables) {
      const oldest = this.sql.exec("SELECT min(ts) AS t FROM mail").one().t;
      if (oldest) due.push(oldest + MAIL_TTL_MS);
    }
    if (due.length) this.ctx.storage.setAlarm(Math.max(Math.min(...due), Date.now() + 10));
    else this.ctx.storage.deleteAlarm();
  }

  async alarm() {
    const now = Date.now();
    this.refresh();
    this.expireMail(now);
    for (const ws of this.live()) {
      const a = this.att(ws);
      if (a.role === "auth" && now - a.at > AUTH_MS) this.quiet(ws, 4401, "auth timeout");
      else if (a.role === "pair" && now - a.at > PAIR_MS) {
        this.send(ws, { t: "pair_no", why: "timeout" });
        this.quiet(ws, 1000, "timeout");
      }
    }
    const push = this.get("push", null);
    if (push && !push.sent && now >= push.due && !this.state().online) {
      this.put("push", { ...push, sent: true });
      await this.pushAll("host_offline", this.state().since);
    }
    this.schedule();
  }

  async apnsJwt() {
    const now = Date.now();
    const cached = this.get("apns_jwt", null);
    if (cached && now - cached.at < JWT_TTL_MS) return cached.jwt;
    const jwt = await makeJwt(this.env, now);
    this.put("apns_jwt", { jwt, at: now });
    return jwt;
  }

  async pushAll(kind, since) {
    const tokens = this.get("tokens", []);
    if (!apnsConfigured(this.env) || !tokens.length) return;
    let jwt;
    try {
      jwt = await this.apnsJwt();
    } catch {
      return;
    }
    const dead = new Set();
    for (const tok of tokens) {
      const r = await sendPush(this.env, jwt, tok, notice(kind, since, this.env));
      if (deadToken(r)) dead.add(tok.token);
      if (r.status === 403 && r.reason === "ExpiredProviderToken") this.del("apns_jwt");
    }
    if (dead.size) this.put("tokens", this.get("tokens", []).filter((t) => !dead.has(t.token)));
  }

  // ------------------------------------------------------------ HTTP / upgrade

  async fetch(request) {
    const [, , kind, hostId] = new URL(request.url).pathname.split("/");
    const over = this.quota.spend();
    if (kind === "status") {
      if (over) return quotaResponse();
      const st = this.refresh();
      return new Response(JSON.stringify({ online: st.online, since: st.since }), {
        headers: { "content-type": "application/json", "cache-control": "no-store", "access-control-allow-origin": "*" },
      });
    }
    const [client, server] = Object.values(new WebSocketPair());
    if (over) return this.refuse(client, server, QUOTA_CODE, QUOTA_REASON, QUOTA_FRAME);
    if (kind === "host" && !this.get("host_pub", null) && !(await admitNewHost(this.env, hostId))) {
      return this.refuse(client, server, QUOTA_CODE, QUOTA_REASON, QUOTA_FRAME);
    }
    if (kind === "pair" && this.live("pair").length >= PAIR_MAX) return this.refuse(client, server, 4429, "too many pairing sockets");
    if (kind === "device" && !this.get("host_pub", null)) return this.refuse(client, server, 4404, "unknown host");
    this.ctx.acceptWebSocket(server);
    const now = Date.now();
    if (kind === "pair") {
      server.serializeAttachment({ role: "pair", hostId, at: now });
    } else {
      const n = randomB64u(16);
      server.serializeAttachment({ role: "auth", want: kind, hostId, n, at: now });
      this.send(server, { t: "challenge", n });
    }
    this.schedule();
    return new Response(null, { status: 101, webSocket: client });
  }

  // ------------------------------------------------------------ frames

  async webSocketMessage(ws, msg) {
    const a = this.att(ws);
    if (a.gone) return;
    if (this.quota.spend()) return this.exhausted();
    if (typeof msg !== "string") return this.shut(ws, 4400, "binary frame");
    if (msg.length > MIB / 3 && new TextEncoder().encode(msg).length > MIB) return this.shut(ws, 4413, "frame too large");
    let f;
    try {
      f = JSON.parse(msg);
    } catch {
      return this.shut(ws, 4400, "bad json");
    }
    if (!f || typeof f !== "object" || Array.isArray(f) || typeof f.t !== "string") return this.shut(ws, 4400, "bad frame");
    if (a.role === "auth") return this.onAuth(ws, a, f);
    if (a.role === "host") return this.onHost(ws, a, f, msg);
    if (a.role === "device") return this.onDevice(ws, a, f);
    if (a.role === "pair") return this.onPair(ws, a, f);
  }

  // Daily quota used up: every socket in the room gets the quota frame and close 4429, the host is marked offline.
  exhausted() {
    const wasOnline = this.state().online;
    for (const ws of this.live()) {
      this.send(ws, QUOTA_FRAME);
      this.quiet(ws, QUOTA_CODE, QUOTA_REASON);
    }
    if (wasOnline) this.goOffline(Date.now());
    else this.schedule();
  }

  async webSocketClose(ws, code) {
    const a = this.att(ws);
    if (!a.gone) {
      ws.serializeAttachment({ ...a, gone: true });
      this.dropped(a, code);
    }
    try {
      ws.close(1000, "bye");
    } catch {
      /* already closed */
    }
  }

  async webSocketError(ws) {
    await this.webSocketClose(ws, 1006);
  }

  async onAuth(ws, a, f) {
    if (f.t !== "auth" || Date.now() - a.at > AUTH_MS) return this.quiet(ws, 4401, "auth failed");
    if (a.want === "host") return this.authHost(ws, a, f);
    return this.authDevice(ws, a, f);
  }

  async authHost(ws, a, f) {
    const pub = tryB64u(f.pub), sig = tryB64u(f.sig);
    const ok = pub && sig && (await keyId(pub)) === a.hostId && (await verify(pub, challengeMsg("host", a.hostId, a.n), sig));
    if (!ok || this.att(ws).gone) return this.quiet(ws, 4401, "auth failed");
    this.put("id", a.hostId);
    this.put("host_pub", b64u(pub));
    for (const old of this.live("host")) this.quiet(old, 4409, "replaced");
    const now = Date.now();
    ws.serializeAttachment({ role: "host", hostId: a.hostId, at: now, seen: now });
    const prev = this.state();
    if (prev.online) {
      this.put("state", { ...prev, seen: now });
    } else {
      this.put("state", { online: true, since: now, seen: now });
      for (const d of this.live("device")) this.send(d, { t: "host", online: true, since: now });
    }
    const push = this.get("push", null);
    this.del("push");
    this.expireMail(now);
    const devs = [...new Set(this.devices().map((d) => this.att(d).dev))];
    this.send(ws, { t: "ready", devices: devs, mail: this.mailCount() });
    if (this.tables) {
      for (const row of this.sql.exec("SELECT id, src, d FROM mail ORDER BY id")) {
        this.send(ws, { t: "msg", from: row.src, id: row.id, d: row.d });
      }
    }
    this.schedule();
    if (push && push.sent && !prev.online) await this.pushAll("host_back", now);
  }

  async authDevice(ws, a, f) {
    const hp = this.get("host_pub", null);
    if (!hp) return this.quiet(ws, 4404, "unknown host");
    const cert = await checkCert(tryB64u(hp), a.hostId, f.cert);
    if (!cert) return this.quiet(ws, 4401, "auth failed");
    if (this.get("revoked", { ids: [] }).ids.includes(cert.dev)) return this.quiet(ws, 4403, "revoked");
    const sig = tryB64u(f.sig);
    if (!sig || !(await verify(cert.spubRaw, challengeMsg("device", a.hostId, a.n), sig)) || this.att(ws).gone) {
      return this.quiet(ws, 4401, "auth failed");
    }
    if (this.get("revoked", { ids: [] }).ids.includes(cert.dev)) return this.quiet(ws, 4403, "revoked");
    const older = this.devices(cert.dev);
    for (const old of older) this.quiet(old, 4409, "replaced");
    ws.serializeAttachment({ role: "device", hostId: a.hostId, dev: cert.dev, at: Date.now() });
    const st = this.refresh();
    this.send(ws, { t: "ready", dev: cert.dev, host: { online: st.online, since: st.since } });
    const h = this.hostSocket();
    if (h && !older.length) this.send(h, { t: "presence", dev: cert.dev, online: true });
    this.schedule();
  }

  async onHost(ws, a, f, raw) {
    const now = Date.now();
    if (now - (a.seen || 0) > 5000) ws.serializeAttachment({ ...a, seen: now });
    switch (f.t) {
      case "msg":
        if (typeof f.to !== "string" || typeof f.d !== "string") return this.shut(ws, 4400, "bad msg");
        for (const d of this.devices(f.to)) this.send(d, { t: "msg", d: f.d });
        return;
      case "ack":
        if (!Number.isInteger(f.id)) return this.shut(ws, 4400, "bad ack");
        if (this.tables) this.sql.exec("DELETE FROM mail WHERE id = ?", f.id);
        return this.schedule();
      case "revoked":
        return this.onRevoked(f.list);
      case "push":
        return this.onTokens(ws, f.tokens);
      case "erase":
        return this.erase(ws);
      case "pair_ok":
      case "pair_no": {
        if (typeof f.sid !== "string") return this.shut(ws, 4400, "bad pair answer");
        const p = this.live("pair").find((s) => this.att(s).sid === f.sid);
        if (p) {
          this.send(p, raw);
          this.quiet(p, 1000, "done");
          this.schedule();
        }
        return;
      }
      default:
        return;
    }
  }

  // The Mac deleted its data: forget the room as if it had never connected (today's request count of a limited relay stays).
  async erase(ws) {
    for (const d of this.live("device")) this.quiet(d, 4403, "revoked");
    for (const p of this.live("pair")) {
      this.send(p, { t: "pair_no", why: "host_offline" });
      this.quiet(p, 1000, "host offline");
    }
    if (this.quota.cap) {
      this.sql.exec("DROP TABLE IF EXISTS kv");
      this.sql.exec("DROP TABLE IF EXISTS mail");
    } else {
      await this.ctx.storage.deleteAll();
    }
    this.tables = false;
    await this.ctx.storage.deleteAlarm();
    this.send(ws, { t: "erased" });
    this.quiet(ws, 1000, "erased");
  }

  async onRevoked(list) {
    const hp = this.get("host_pub", null);
    const r = hp && (await checkRevocation(tryB64u(hp), this.get("id", ""), list));
    if (!r || r.ver <= this.get("revoked", { ver: 0 }).ver) return;
    this.put("revoked", { ver: r.ver, ids: r.ids, doc: list });
    const gone = new Set(r.ids);
    for (const d of this.live("device")) {
      if (gone.has(this.att(d).dev)) this.shut(d, 4403, "revoked");
    }
  }

  onTokens(ws, tokens) {
    if (!Array.isArray(tokens)) return this.shut(ws, 4400, "bad push");
    const ok = tokens
      .filter((t) => t && typeof t.dev === "string" && typeof t.token === "string" && /^[0-9a-fA-F]{16,200}$/.test(t.token))
      .filter((t) => t.env === "sandbox" || t.env === "production")
      .slice(0, TOKENS_MAX)
      .map((t) => ({ dev: t.dev, token: t.token.toLowerCase(), env: t.env }));
    this.put("tokens", ok);
  }

  onDevice(ws, a, f) {
    if (f.t !== "msg") return;
    if (typeof f.d !== "string") return this.shut(ws, 4400, "bad msg");
    const st = this.refresh();
    const h = this.hostSocket();
    if (h && st.online) return this.send(h, { t: "msg", from: a.dev, d: f.d });
    const now = Date.now();
    this.expireMail(now);
    if (this.mailCount() >= MAIL_MAX) return this.send(ws, { t: "queue_full" });
    this.init();
    this.sql.exec("INSERT INTO mail (ts, src, d) VALUES (?, ?, ?)", now, a.dev, f.d);
    this.send(ws, { t: "queued" });
    this.schedule();
  }

  onPair(ws, a, f) {
    if (f.t !== "pair_req" || a.sid) return this.shut(ws, 4400, "bad pair frame");
    const fields = ["spub", "kpub", "name", "model", "proof"];
    if (!fields.every((k) => typeof f[k] === "string" && f[k].length <= 200)) return this.shut(ws, 4400, "bad pair_req");
    const st = this.refresh();
    const h = this.hostSocket();
    if (!h || !st.online) {
      this.send(ws, { t: "pair_no", why: "host_offline" });
      return this.quiet(ws, 1000, "host offline");
    }
    const sid = randomB64u(9);
    ws.serializeAttachment({ ...a, sid });
    const out = { t: "pair_req", sid };
    for (const k of fields) out[k] = f[k];
    this.send(h, out);
  }
}
