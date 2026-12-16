// SPDX-License-Identifier: MIT
// End-to-end test of the relay under local `wrangler dev` (workerd), plus vectors.json through the worker's crypto.
// Run: node test/relay_test.mjs (from tenthlegion/link/relay, after npm install)

import { spawn } from "node:child_process";
import { generateKeyPairSync as genKeys } from "node:crypto";
import http from "node:http";
import net from "node:net";
import { readFileSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { b64u, unb64u, keyId, verify, readDoc, checkCert, checkRevocation, challengeMsg } from "../src/crypto.js";

const DIR = join(dirname(fileURLToPath(import.meta.url)), "..");
const VEC = JSON.parse(readFileSync(join(DIR, "..", "vectors.json"), "utf8"));
const MIB = 1024 * 1024;
const HOST_TIMEOUT_MS = 2500;
const OFFLINE_PUSH_MS = 3000;
const enc = new TextEncoder();
const OFFLINE = (f) => f.t === "host" && f.online === false;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let passed = 0, failed = 0;
function check(name, cond, extra) {
  if (cond) passed++;
  else {
    failed++;
    console.log(`  FAIL ${name}${extra !== undefined ? " :: " + JSON.stringify(extra) : ""}`);
  }
}

// ------------------------------------------------------------ keys and documents

const P256 = { name: "ECDSA", namedCurve: "P-256" };
async function importPriv(d, pubB64) {
  const pub = unb64u(pubB64);
  const jwk = { kty: "EC", crv: "P-256", d, x: b64u(pub.slice(1, 33)), y: b64u(pub.slice(33)) };
  return { priv: await crypto.subtle.importKey("jwk", jwk, P256, false, ["sign"]), pub, id: await keyId(pub) };
}
async function newKey() {
  const kp = await crypto.subtle.generateKey(P256, true, ["sign", "verify"]);
  const pub = new Uint8Array(await crypto.subtle.exportKey("raw", kp.publicKey));
  return { priv: kp.privateKey, pub, id: await keyId(pub) };
}
async function sign(priv, bytes) {
  return new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, priv, bytes));
}
function canon(obj) {
  const o = {};
  for (const k of Object.keys(obj).sort()) o[k] = obj[k];
  return JSON.stringify(o);
}
async function signedDoc(priv, body) {
  const raw = enc.encode(canon(body));
  return { c: b64u(raw), s: b64u(await sign(priv, raw)) };
}
async function makeCert(host, dev, hostField) {
  const kpub = (await newKey()).pub;
  return signedDoc(host.priv, { v: 1, host: hostField || host.id, dev: dev.id, spub: b64u(dev.pub), kpub: b64u(kpub), name: "Test", model: "Test1,1", role: "owner", iat: 1 });
}

// ------------------------------------------------------------ local relay + fake APNs

async function freePort() {
  return new Promise((res) => {
    const s = net.createServer().listen(0, "127.0.0.1", () => {
      const p = s.address().port;
      s.close(() => res(p));
    });
  });
}

const apnsHits = [];
const apnsKeys = genKeys("ec", { namedCurve: "P-256" });
const apnsServer = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    const token = req.url.split("/").pop();
    apnsHits.push({ path: req.url, headers: req.headers, body: JSON.parse(body || "{}"), token });
    if (token.startsWith("dead")) {
      res.writeHead(410, { "content-type": "application/json" });
      res.end(JSON.stringify({ reason: "Unregistered" }));
    } else {
      res.writeHead(200);
      res.end();
    }
  });
});

let PORT, BASE, WSBASE, wrangler, apnsPort, wlog = "";

// extra: more --var values; env: a wrangler.toml environment (the trial relay's quota run uses "trial").
async function startRelay(extra = {}, env) {
  PORT = await freePort();
  if (!apnsServer.listening) {
    apnsPort = await freePort();
    await new Promise((r) => apnsServer.listen(apnsPort, "127.0.0.1", r));
  }
  BASE = `http://127.0.0.1:${PORT}`;
  WSBASE = `ws://127.0.0.1:${PORT}`;
  const state = join(DIR, ".wrangler", "test-state");
  rmSync(state, { recursive: true, force: true });
  const p8 = apnsKeys.privateKey.export({ type: "pkcs8", format: "der" }).toString("base64");
  const vars = {
    HOST_TIMEOUT_MS: String(HOST_TIMEOUT_MS), OFFLINE_PUSH_MS: String(OFFLINE_PUSH_MS),
    APNS_KEY_P8: p8, APNS_KEY_ID: "TESTKEYID1", APNS_TEAM_ID: "TESTTEAM01", APNS_TOPIC: "test.example.tenthlegion",
    APNS_ORIGIN: `http://127.0.0.1:${apnsPort}`, HOST_OFFLINE_TEXT: "Mac offline (test)", ...extra,
  };
  const args = ["dev", "--local", "--ip", "127.0.0.1", "--port", String(PORT), "--persist-to", state, "--show-interactive-dev-session=false"];
  if (env) args.push("--env", env);
  for (const [k, v] of Object.entries(vars)) args.push("--var", `${k}:${v}`);
  wrangler = spawn(join(DIR, "node_modules", ".bin", "wrangler"), args, {
    cwd: DIR, detached: true, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, WRANGLER_SEND_METRICS: "false" },
  });
  wrangler.stdout.on("data", (d) => (wlog += d));
  wrangler.stderr.on("data", (d) => (wlog += d));
  for (let i = 0; i < 180; i++) {
    try {
      const r = await fetch(`${BASE}/v1/status/aaaaaaaaaaaaaaaa`);
      if (r.status === 200) return;
    } catch {
      /* not up yet */
    }
    await sleep(500);
  }
  throw new Error("wrangler dev did not start:\n" + wlog);
}

async function stopRelay(final = true) {
  if (wrangler && wrangler.exitCode === null && wrangler.signalCode === null) {
    const gone = new Promise((r) => wrangler.once("exit", r));
    try {
      process.kill(-wrangler.pid, "SIGTERM");
    } catch {
      /* already gone */
    }
    await Promise.race([gone, sleep(5000)]);
  }
  if (final) apnsServer.close();
}

// ------------------------------------------------------------ socket client

class Client {
  constructor(path) {
    this.q = [];
    this.w = [];
    this.code = null;
    this.ws = new WebSocket(WSBASE + path);
    this.closed = new Promise((r) => this.ws.addEventListener("close", (e) => ((this.reason = e.reason), r((this.code = e.code)))));
    this.ws.addEventListener("error", () => {});
    this.ws.addEventListener("message", (e) => {
      const raw = String(e.data);
      if (raw === "pong") return void (this.pongs = (this.pongs || 0) + 1);
      let f;
      try {
        f = JSON.parse(raw);
      } catch {
        f = { t: "_raw", raw };
      }
      this.q.push(f);
      this.pump();
    });
  }
  pump() {
    for (const w of [...this.w]) {
      const i = this.q.findIndex(w.pred);
      if (i >= 0) {
        const [f] = this.q.splice(i, 1);
        this.w.splice(this.w.indexOf(w), 1);
        clearTimeout(w.timer);
        w.res(f);
      }
    }
  }
  next(t, ms = 5000) {
    const pred = typeof t === "function" ? t : (f) => f.t === t;
    return new Promise((res, rej) => {
      const w = { pred, res };
      w.timer = setTimeout(() => {
        this.w.splice(this.w.indexOf(w), 1);
        rej(new Error(`timeout waiting for ${t}; queue ${JSON.stringify(this.q).slice(0, 300)}; close ${this.code}`));
      }, ms);
      this.w.push(w);
      this.pump();
    });
  }
  async none(t, ms = 700) {
    await sleep(ms);
    return !this.q.some((f) => f.t === t);
  }
  send(o) {
    this.ws.send(typeof o === "string" ? o : JSON.stringify(o));
  }
  async closeCode(ms = 5000) {
    return Promise.race([this.closed, sleep(ms).then(() => "timeout")]);
  }
  ping(every = 400) {
    this.send("ping");
    this.pinger = setInterval(() => this.ws.readyState === 1 && this.send("ping"), every);
  }
  stop() {
    clearInterval(this.pinger);
  }
  close() {
    this.stop();
    if (this.ws.readyState <= 1) this.ws.close(1000);
    return this.closeCode();
  }
}

async function hostConn(host, { ping = true, authKey } = {}) {
  const c = new Client(`/v1/host/${host.id}`);
  const ch = await c.next("challenge");
  const k = authKey || host;
  c.send({ t: "auth", pub: b64u(k.pub), sig: b64u(await sign(k.priv, challengeMsg("host", host.id, ch.n))) });
  c.ready = await c.next("ready");
  if (ping) c.ping();
  return c;
}

async function devConn(host, dev, cert, { expectReady = true, nonceOverride } = {}) {
  const c = new Client(`/v1/device/${host.id}`);
  const ch = await Promise.race([c.next("challenge"), c.closed.then(() => null)]);
  if (!ch) return c;
  c.send({ t: "auth", cert, sig: b64u(await sign(dev.priv, challengeMsg("device", host.id, nonceOverride || ch.n))) });
  if (expectReady) c.ready = await c.next("ready");
  c.ping(1000);
  return c;
}

async function status(id) {
  return (await fetch(`${BASE}/v1/status/${id}`)).json();
}

// ------------------------------------------------------------ scenarios

async function testVectors() {
  const hostPub = unb64u(VEC.host.pub), spub = unb64u(VEC.dev_sign.pub);
  check("vec host key_id", (await keyId(hostPub)) === VEC.host.id);
  check("vec dev key_id", (await keyId(spub)) === VEC.dev_sign.id);
  const cert = await checkCert(hostPub, VEC.host.id, VEC.cert);
  check("vec cert verifies", cert && cert.dev === VEC.dev_sign.id && cert.kpub === VEC.dev_agree.pub && cert.iat === 1765170000);
  check("vec cert wrong host id", (await checkCert(hostPub, "aaaaaaaaaaaaaaaa", VEC.cert)) === null);
  check("vec cert wrong signer", (await readDoc(spub, VEC.cert)) === null);
  const bad = { ...VEC.cert, s: VEC.cert.s.slice(0, -2) + (VEC.cert.s.endsWith("AA") ? "AB" : "AA") };
  check("vec cert tampered sig", (await readDoc(hostPub, bad)) === null);
  const msg = challengeMsg("device", VEC.host.id, "bm9uY2U");
  check("vec challenge string", new TextDecoder().decode(msg) === VEC.challenge.msg);
  check("vec challenge sig", await verify(spub, msg, unb64u(VEC.challenge.sig)));
  check("vec challenge sig wrong msg", !(await verify(spub, challengeMsg("host", VEC.host.id, "bm9uY2U"), unb64u(VEC.challenge.sig))));
  const host = await importPriv(VEC.host.d, VEC.host.pub);
  const rl = await signedDoc(host.priv, { v: 1, host: host.id, ver: 3, ids: ["x"], iat: 1 });
  check("revocation doc verifies", (await checkRevocation(hostPub, host.id, rl))?.ver === 3);
}

async function testUnknownHost() {
  const h = await newKey();
  const st = await status(h.id);
  check("unknown status offline", st.online === false && st.since === 0, st);
  const dev = await newKey();
  const d = new Client(`/v1/device/${h.id}`);
  check("unknown host device 4404", (await d.closeCode()) === 4404, d.code);
  const p = new Client(`/v1/pair/${h.id}`);
  await new Promise((r) => p.ws.addEventListener("open", r));
  p.send({ t: "pair_req", spub: b64u(dev.pub), kpub: "k", name: "n", model: "m", proof: "p" });
  const no = await p.next("pair_no");
  check("unknown host pair_no host_offline", no.why === "host_offline");
  check("unknown host pair socket closed", (await p.closeCode()) === 1000);
  check("bad route 404", (await fetch(`${BASE}/v1/nope/${h.id}`)).status === 404);
}

async function testHostAuth() {
  const h = await newKey(), other = await newKey();
  const bad = new Client(`/v1/host/${h.id}`);
  const ch = await bad.next("challenge");
  check("challenge nonce 16 bytes", unb64u(ch.n).length === 16);
  bad.send({ t: "auth", pub: b64u(h.pub), sig: b64u(await sign(h.priv, challengeMsg("host", h.id, "wrong"))) });
  check("host bad sig 4401", (await bad.closeCode()) === 4401);
  const wrong = new Client(`/v1/host/${h.id}`);
  const ch2 = await wrong.next("challenge");
  wrong.send({ t: "auth", pub: b64u(other.pub), sig: b64u(await sign(other.priv, challengeMsg("host", h.id, ch2.n))) });
  check("host wrong id 4401", (await wrong.closeCode()) === 4401);
  const early = new Client(`/v1/host/${h.id}`);
  await early.next("challenge");
  early.send({ t: "msg", to: "x", d: "y" });
  check("host frame before auth 4401", (await early.closeCode()) === 4401);
  check("status still offline", (await status(h.id)).online === false);

  const t0 = Date.now();
  const host = await hostConn(h);
  const t1 = Date.now();
  check("host ready", host.ready.mail === 0 && Array.isArray(host.ready.devices) && host.ready.devices.length === 0, host.ready);
  const st = await status(h.id);
  check("status online since auth", st.online === true && st.since >= t0 - 5 && st.since <= t1 + 5, st);
  await sleep(300);
  check("ping auto-answered pong", host.pongs >= 1);
  host.send("not json");
  check("bad frame 4400", (await host.closeCode()) === 4400);
}

async function testDevicesAndMessages() {
  const h = await importPriv(VEC.host.d, VEC.host.pub);
  const dev = await importPriv(VEC.dev_sign.d, VEC.dev_sign.pub);
  const host = await hostConn(h);

  const forged = await signedDoc((await newKey()).priv, JSON.parse(new TextDecoder().decode(unb64u(VEC.cert.c))));
  const f1 = await devConn(h, dev, forged, { expectReady: false });
  check("device forged cert 4401", (await f1.closeCode()) === 4401);
  const f2 = await devConn(h, dev, VEC.cert, { expectReady: false, nonceOverride: "bm9uY2U" });
  check("device bad challenge sig 4401", (await f2.closeCode()) === 4401);
  const f3 = await devConn(h, dev, await makeCert(h, dev, "aaaaaaaaaaaaaaaa"), { expectReady: false });
  check("device cert other host 4401", (await f3.closeCode()) === 4401);

  const d = await devConn(h, dev, VEC.cert);
  check("device ready", d.ready.dev === VEC.dev_sign.id && d.ready.host.online === true && d.ready.host.since > 0, d.ready);
  const pres = await host.next("presence");
  check("presence online", pres.dev === dev.id && pres.online === true, pres);

  d.send({ t: "msg", d: "AQID" });
  const m = await host.next("msg");
  check("device→host msg with from, no id", m.from === dev.id && m.d === "AQID" && m.id === undefined, m);
  host.send({ t: "msg", to: dev.id, d: "BAUG" });
  const back = await d.next("msg");
  check("host→device msg", back.d === "BAUG" && back.from === undefined, back);
  host.send({ t: "msg", to: "nobodyxxxxxxxxxx", d: "x" });

  const d2 = await devConn(h, dev, VEC.cert);
  check("device replaced 4409", (await d.closeCode()) === 4409);
  check("replacement: no presence offline", await host.none("presence"));

  const h2 = await hostConn(h);
  check("host replaced 4409", (await host.closeCode()) === 4409);
  check("new host sees device", h2.ready.devices.includes(dev.id), h2.ready);
  check("device not told host offline on replace", await d2.none("host"));
  check("status online after replace", (await status(h.id)).online === true);

  await d2.close();
  const off = await h2.next("presence");
  check("presence offline", off.dev === dev.id && off.online === false, off);

  const d3 = await devConn(h, dev, VEC.cert);
  await h2.next("presence");
  d3.send({ t: "msg", d: "x".repeat(MIB + 16) });
  check("oversize frame 4413", (await d3.closeCode()) === 4413, d3.code);
  await h2.close();
}

async function testMailbox() {
  const h = await newKey(), dev = await newKey();
  const cert = await makeCert(h, dev);
  let host = await hostConn(h);
  const d = await devConn(h, dev, cert);
  await host.next("presence");
  const t0 = Date.now();
  await host.close();
  const t1 = Date.now();
  const off = await d.next(OFFLINE);
  check("device told host offline", off.online === false && off.since >= t0 - 5 && off.since <= t1 + 50, off);
  const st = await status(h.id);
  check("status offline with since", st.online === false && st.since === off.since, st);

  d.send({ t: "msg", d: "m1" });
  check("queued 1", (await d.next("queued")).t === "queued");
  d.send({ t: "msg", d: "m2" });
  check("queued 2", (await d.next("queued")).t === "queued");

  host = await hostConn(h);
  check("ready mail 2 + device listed", host.ready.mail === 2 && host.ready.devices.includes(dev.id), host.ready);
  const a = await host.next("msg"), b = await host.next("msg");
  check("mail delivered in order with id/from", a.d === "m1" && b.d === "m2" && a.from === dev.id && Number.isInteger(a.id) && b.id > a.id, [a, b]);
  const on = await d.next((f) => f.t === "host" && f.online);
  check("device told host back", on.online === true && on.since >= t1, on);
  host.send({ t: "ack", id: a.id });
  await sleep(200);
  await host.close();
  await d.next(OFFLINE);

  host = await hostConn(h);
  check("unacked redelivered only", host.ready.mail === 1, host.ready);
  const again = await host.next("msg");
  check("redelivered same id", again.id === b.id && again.d === "m2", again);
  host.send({ t: "ack", id: again.id });
  await sleep(200);
  await host.close();
  await d.next(OFFLINE);

  host = await hostConn(h);
  check("acked mail gone", host.ready.mail === 0, host.ready);
  check("no redelivery after ack", await host.none("msg"));
  await host.close();
  await d.next(OFFLINE);

  for (let i = 0; i < 500; i++) {
    d.send({ t: "msg", d: `q${i}` });
    await d.next("queued");
  }
  d.send({ t: "msg", d: "q500" });
  check("mailbox cap 500 → queue_full", (await d.next((f) => f.t === "queue_full" || f.t === "queued")).t === "queue_full");
  host = await hostConn(h);
  check("ready mail 500", host.ready.mail === 500, host.ready.mail);
  await host.close();
  await d.close();
}

async function testHeartbeat() {
  const h = await newKey(), dev = await newKey();
  const alive = await hostConn(h);
  await sleep(HOST_TIMEOUT_MS + 1500);
  const stAlive = await status(h.id);
  check("pinging host stays online", stAlive.online === true, { stAlive, code: alive.code, pongs: alive.pongs });
  check("pinging host socket open", alive.code === null);
  await alive.close();

  const d0 = Date.now();
  const silent = await hostConn(h, { ping: false });
  const d1 = Date.now();
  const d = await devConn(h, dev, await makeCert(h, dev));
  check("device sees host online", d.ready.host.online === true);
  const off = await d.next(OFFLINE, HOST_TIMEOUT_MS + 4000);
  check("silent host → offline", off.online === false, off);
  check("offline since = last alive (auth)", off.since >= d0 - 5 && off.since <= d1 + 5, { off, d0, d1 });
  check("silent host socket closed by relay", (await silent.closeCode()) !== "timeout");
  const st = await status(h.id);
  check("status offline after timeout", st.online === false && st.since === off.since, st);
  await d.close();
}

async function testRevocation() {
  const h = await newKey(), a = await newKey(), b = await newKey();
  const host = await hostConn(h);
  const ca = await makeCert(h, a), cb = await makeCert(h, b);
  const da = await devConn(h, a, ca), db = await devConn(h, b, cb);
  await host.next("presence");
  await host.next("presence");
  host.send({ t: "revoked", list: await signedDoc(h.priv, { v: 1, host: h.id, ver: 1, ids: [b.id], iat: 1 }) });
  check("revoked device closed 4403", (await db.closeCode()) === 4403);
  const p = await host.next("presence");
  check("revoked → presence offline", p.dev === b.id && p.online === false, p);
  const db2 = await devConn(h, b, cb, { expectReady: false });
  check("revoked device refused 4403", (await db2.closeCode()) === 4403);

  host.send({ t: "revoked", list: await signedDoc(h.priv, { v: 1, host: h.id, ver: 1, ids: [a.id], iat: 2 }) });
  host.send({ t: "revoked", list: await signedDoc((await newKey()).priv, { v: 1, host: h.id, ver: 9, ids: [a.id], iat: 3 }) });
  host.send({ t: "revoked", list: await signedDoc(h.priv, { v: 1, host: "aaaaaaaaaaaaaaaa", ver: 9, ids: [a.id], iat: 3 }) });
  await sleep(500);
  check("same ver / forged / other-host lists ignored", da.code === null);
  da.send({ t: "msg", d: "still" });
  check("unrevoked device still works", (await host.next("msg")).d === "still");
  host.send({ t: "revoked", list: await signedDoc(h.priv, { v: 1, host: h.id, ver: 2, ids: [], iat: 4 }) });
  await sleep(200);
  const db3 = await devConn(h, b, cb);
  check("higher ver replaces (unrevoked)", db3.ready?.dev === b.id);
  await db3.close();
  await da.close();
  await host.close();
}

async function testErase() {
  const h = await newKey(), a = await newKey(), b = await newKey(), other = await newKey();
  const host = await hostConn(h), far = await hostConn(other);
  const ca = await makeCert(h, a), cb = await makeCert(h, b);
  const da = await devConn(h, a, ca);
  host.send({ t: "push", tokens: [{ dev: a.id, token: "ab".repeat(32), env: "sandbox" }] });
  host.send({ t: "revoked", list: await signedDoc(h.priv, { v: 1, host: h.id, ver: 5, ids: [b.id], iat: 1 }) });
  await host.close();
  da.send({ t: "msg", d: "left in the mailbox" });
  await da.next("queued");
  const back = await hostConn(h);
  const pair = new Client(`/v1/pair/${h.id}`);
  await pair.ws.readyState === 1 || (await new Promise((r) => pair.ws.addEventListener("open", r)));
  da.send({ t: "erase" });
  await sleep(200);
  check("a device cannot erase the room", (await status(h.id)).online === true && da.code === null);
  back.send({ t: "erase" });
  check("erase answered and socket closed", (await back.next("erased")).t === "erased" && (await back.closeCode()) === 1000);
  check("erase closes its devices 4403", (await da.closeCode()) === 4403);
  check("erase ends a waiting pairing", (await pair.next("pair_no")).why === "host_offline");
  const st = await status(h.id);
  check("erased room reads as never seen", st.online === false && st.since === 0, st);
  const late = new Client(`/v1/device/${h.id}`);
  check("device of an erased room 4404", (await late.closeCode()) === 4404);
  check("other room untouched", (await status(other.id)).online === true && far.code === null);
  const again = await hostConn(h);
  check("same Mac may start over, mailbox empty", again.ready.mail === 0 && again.ready.devices.length === 0, again.ready);
  const db = await devConn(h, b, cb);
  check("old revocation list is gone", db.ready?.dev === b.id);
  for (const c of [db, again, far]) await c.close();
}

async function testPairing() {
  const h = await newKey(), dev = await newKey();
  const host = await hostConn(h);
  const req = { t: "pair_req", spub: b64u(dev.pub), kpub: "KPUB", name: "Phone", model: "M1", proof: "PROOF" };
  const p = new Client(`/v1/pair/${h.id}`);
  await new Promise((r) => p.ws.addEventListener("open", r));
  p.send(req);
  const fwd = await host.next("pair_req");
  check("pair_req forwarded with sid", typeof fwd.sid === "string" && fwd.sid.length > 0 && fwd.spub === req.spub && fwd.proof === "PROOF" && fwd.name === "Phone", fwd);
  host.send({ t: "pair_ok", sid: fwd.sid, cert: { c: "Y2VydA", s: "c2ln" } });
  const ok = await p.next("pair_ok");
  check("pair_ok routed back", ok.sid === fwd.sid && ok.cert.c === "Y2VydA", ok);
  check("pair socket closed after pair_ok", (await p.closeCode()) === 1000);

  const p2 = new Client(`/v1/pair/${h.id}`);
  await new Promise((r) => p2.ws.addEventListener("open", r));
  p2.send(req);
  const fwd2 = await host.next("pair_req");
  check("sids differ", fwd2.sid !== fwd.sid);
  host.send({ t: "pair_no", sid: fwd2.sid, why: "denied" });
  check("pair_no routed back", (await p2.next("pair_no")).why === "denied");

  const idle = [];
  for (let i = 0; i < 5; i++) {
    const c = new Client(`/v1/pair/${h.id}`);
    await new Promise((r) => c.ws.addEventListener("open", r));
    idle.push(c);
  }
  const sixth = new Client(`/v1/pair/${h.id}`);
  check("6th pairing socket 4429", (await sixth.closeCode()) === 4429, sixth.code);
  idle[0].send({ t: "pair_req", spub: 1 });
  check("malformed pair_req 4400", (await idle[0].closeCode()) === 4400);
  idle[1].send(req);
  await host.next("pair_req");
  await host.close();
  const why = await idle[1].next("pair_no");
  check("pending pair told host_offline", why.why === "host_offline");
  for (const c of idle) await c.close();

  const p3 = new Client(`/v1/pair/${h.id}`);
  await new Promise((r) => p3.ws.addEventListener("open", r));
  p3.send(req);
  check("pair when host offline → pair_no host_offline", (await p3.next("pair_no")).why === "host_offline");
}

async function testPush() {
  const h = await newKey();
  let host = await hostConn(h);
  host.send({ t: "push", tokens: [
    { dev: "d1", token: "abcdef0123456789abcdef", env: "sandbox" },
    { dev: "d2", token: "dead0123456789abcdef", env: "production" },
    { dev: "d3", token: "not hex!", env: "sandbox" },
  ] });
  await sleep(200);

  await host.close();
  await sleep(500);
  host = await hostConn(h);
  await sleep(OFFLINE_PUSH_MS + 1000);
  check("short outage → no push", apnsHits.length === 0, apnsHits.length);

  const t0 = Date.now();
  await host.close();
  for (let i = 0; i < 40 && apnsHits.length < 2; i++) await sleep(250);
  const dt = Date.now() - t0;
  check("offline push to both valid tokens", apnsHits.length === 2, apnsHits.map((x) => x.token));
  check("offline push waited OFFLINE_PUSH_MS", dt >= OFFLINE_PUSH_MS - 300, dt);
  const hit = apnsHits[0];
  check("push payload host_offline", hit && hit.body.k === "host_offline" && hit.body.aps.alert.body === "Mac offline (test)" && hit.body.aps["mutable-content"] === 1 && hit.body.since > 0, hit?.body);
  check("push headers", hit && hit.headers["apns-topic"] === "test.example.tenthlegion" && hit.headers["apns-push-type"] === "alert", hit?.headers);
  const [hd, cl, sg] = hit.headers.authorization.replace(/^bearer /, "").split(".");
  const head = JSON.parse(new TextDecoder().decode(unb64u(hd))), claims = JSON.parse(new TextDecoder().decode(unb64u(cl)));
  const spki = apnsKeys.publicKey.export({ type: "spki", format: "der" });
  const vk = await crypto.subtle.importKey("spki", spki, P256, false, ["verify"]);
  const jwtOk = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, vk, unb64u(sg), enc.encode(`${hd}.${cl}`));
  check("JWT ES256 verifies with the .p8 public key", jwtOk && head.alg === "ES256" && head.kid === "TESTKEYID1" && claims.iss === "TESTTEAM01", { head, claims });

  apnsHits.length = 0;
  host = await hostConn(h);
  for (let i = 0; i < 20 && apnsHits.length < 1; i++) await sleep(250);
  await sleep(300);
  check("host_back push only to live token (410 dropped)", apnsHits.length === 1 && apnsHits[0].token === "abcdef0123456789abcdef" && apnsHits[0].body.k === "host_back", apnsHits.map((x) => [x.token, x.body.k]));
  await host.close();
}

// ------------------------------------------------------------ quotas (README 2.9)

const QUOTA_DAILY = 12, QUOTA_HOSTS = 2;
const quotaHosts = {};
const statusCode = async (id) => (await fetch(`${BASE}/v1/status/${id}`)).status;

async function quotaRefused(c, name) {
  const frame = await c.next("quota").catch(() => null);
  check(`${name} gets quota frame`, frame?.t === "quota", c.q);
  check(`${name} closed 4429 quota`, (await c.closeCode()) === 4429 && c.reason === "quota", [c.code, c.reason]);
}

// Default relay, no QUOTA_* vars: well past the trial caps nothing is refused.
async function testQuotaOff() {
  const hosts = [];
  for (let i = 0; i < QUOTA_HOSTS + 2; i++) hosts.push(await hostConn(await newKey()));
  check("quota off: every new host connects", hosts.every((c) => c.ready && c.code === null), hosts.map((c) => c.code));
  const h = await newKey(), dev = await newKey();
  const host = await hostConn(h);
  const d = await devConn(h, dev, await makeCert(h, dev));
  const codes = [];
  for (let i = 0; i < QUOTA_DAILY * 2; i++) codes.push(await statusCode(h.id));
  check("quota off: status never 429", codes.every((c) => c === 200), codes);
  for (let i = 0; i < QUOTA_DAILY * 2; i++) d.send({ t: "msg", d: "q" + i });
  let got = 0;
  for (let i = 0; i < QUOTA_DAILY * 2; i++) if ((await host.next("msg")).d === "q" + i) got++;
  check("quota off: every message forwarded", got === QUOTA_DAILY * 2 && host.code === null && d.code === null, [got, host.code, d.code]);
  await d.close();
  await host.close();
  for (const c of hosts) await c.close();
}

// Trial relay, QUOTA_NEW_HOSTS_PER_HOUR=2: the third new host id this hour is refused, a registered one still connects.
async function testQuotaNewHosts() {
  const a = await newKey(), b = await newKey(), c = await newKey();
  const ca = await hostConn(a);
  const cb = await hostConn(b);
  check("trial: first two new hosts connect", ca.ready && cb.ready && ca.code === null && cb.code === null);
  await quotaRefused(new Client(`/v1/host/${c.id}`), "trial: third new host");
  await ca.close();
  const again = await hostConn(a);
  check("trial: registered host reconnects past the new-host cap", again.ready && again.code === null);
  await quotaRefused(new Client(`/v1/host/${c.id}`), "trial: third new host retry");
  await again.close();
  await cb.close();
  Object.assign(quotaHosts, { a, b });
}

// Trial relay, QUOTA_DAILY_REQ=12 on host b's room: b used 2 (upgrade + auth) above, here 4 more, then 6 status GETs.
async function testQuotaDaily() {
  const { a, b } = quotaHosts, dev = await newKey();
  const host = await hostConn(b);
  const d = await devConn(b, dev, await makeCert(b, dev));
  const codes = [];
  for (let i = 0; i < QUOTA_DAILY - 6; i++) codes.push(await statusCode(b.id));
  check("trial: requests up to the daily cap pass", codes.every((c) => c === 200), codes);
  const r = await fetch(`${BASE}/v1/status/${b.id}`);
  check("trial: status past the cap 429 quota", r.status === 429 && (await r.json()).error === "quota", r.status);
  d.send({ t: "msg", d: "over" });
  await quotaRefused(host, "trial: host past the cap");
  await quotaRefused(d, "trial: device past the cap");
  check("trial: host not forwarded the over-cap msg", !host.q.some((f) => f.t === "msg"), host.q);
  await quotaRefused(new Client(`/v1/host/${b.id}`), "trial: host upgrade past the cap");
  await quotaRefused(new Client(`/v1/device/${b.id}`), "trial: device upgrade past the cap");
  check("trial: other room unaffected", (await statusCode(a.id)) === 200);
  const other = await hostConn(a);
  check("trial: other room host connects", other.ready && other.code === null);
  other.send({ t: "erase" });
  check("trial: erase works on a limited relay", (await other.next("erased")).t === "erased" && (await statusCode(a.id)) === 200);
  const spent = await hostConn(a);
  for (let i = 0; i < QUOTA_DAILY; i++) await statusCode(a.id);
  check("trial: erasing does not buy a fresh day", (await statusCode(a.id)) === 429);
  await spent.close();
}

// ------------------------------------------------------------ main

const scenarios = [testVectors, testUnknownHost, testHostAuth, testDevicesAndMessages, testMailbox, testHeartbeat, testRevocation, testErase, testPairing, testPush, testQuotaOff];
const trialScenarios = [testQuotaNewHosts, testQuotaDaily];
let code = 0;
async function runAll(list) {
  for (const s of list) {
    const before = failed;
    try {
      await s();
    } catch (e) {
      failed++;
      console.log(`  FAIL ${s.name} threw: ${e.message}`);
    }
    console.log(`${failed === before ? "ok  " : "FAIL"} ${s.name}`);
  }
}
try {
  await testVectors();
  await startRelay();
  await runAll(scenarios.slice(1));
  await stopRelay(false);
  await startRelay({ QUOTA_DAILY_REQ: String(QUOTA_DAILY), QUOTA_NEW_HOSTS_PER_HOUR: String(QUOTA_HOSTS) }, "trial");
  await runAll(trialScenarios);
} catch (e) {
  failed++;
  console.log("setup failed:", e.message);
} finally {
  await stopRelay();
}
console.log(`\n${passed} passed, ${failed} failed`);
if (failed) {
  code = 1;
  if (process.env.RELAY_TEST_LOG) console.log(wlog);
}
process.exit(code);
