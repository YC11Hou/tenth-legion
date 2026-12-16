// SPDX-License-Identifier: MIT
// Link crypto for the relay (PROTOCOL.md 1-2): pure WebCrypto, shared by the worker and the node test.

const enc = new TextEncoder();
const B32 = "abcdefghijklmnopqrstuvwxyz234567";
const P256 = { name: "ECDSA", namedCurve: "P-256" };
const ES256 = { name: "ECDSA", hash: "SHA-256" };

export const RELAY_TAG = "tenthlegion-relay-v1";

export function b64u(bytes) {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function unb64u(s) {
  if (typeof s !== "string" || !/^[A-Za-z0-9_-]*$/.test(s) || s.length % 4 === 1) throw new Error("bad b64u");
  const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (s.length % 4)) % 4));
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

export function tryB64u(s) {
  try {
    return unb64u(s);
  } catch {
    return null;
  }
}

function base32(bytes) {
  let bits = 0, val = 0, out = "";
  for (const b of bytes) {
    val = (val << 8) | b;
    bits += 8;
    while (bits >= 5) {
      out += B32[(val >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) out += B32[(val << (5 - bits)) & 31];
  return out;
}

export async function keyId(pubRaw) {
  const h = new Uint8Array(await crypto.subtle.digest("SHA-256", pubRaw));
  return base32(h.slice(0, 10));
}

export function challengeMsg(role, hostId, nonce) {
  return enc.encode(`${RELAY_TAG}|${role}|${hostId}|${nonce}`);
}

// ECDSA P-256 / SHA-256 over raw r||s; false on any malformed input.
export async function verify(pubRaw, msg, sig) {
  if (!(pubRaw instanceof Uint8Array) || pubRaw.length !== 65 || pubRaw[0] !== 4) return false;
  if (!(sig instanceof Uint8Array) || sig.length !== 64) return false;
  try {
    const key = await crypto.subtle.importKey("raw", pubRaw, P256, false, ["verify"]);
    return await crypto.subtle.verify(ES256, key, sig, msg);
  } catch {
    return false;
  }
}

// Signed document {c,s}: verify the exact bytes, then parse; null when anything is off.
export async function readDoc(signerPub, doc) {
  if (!doc || typeof doc !== "object") return null;
  const raw = tryB64u(doc.c), sig = tryB64u(doc.s);
  if (!raw || !sig || !(await verify(signerPub, raw, sig))) return null;
  try {
    const body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw));
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

export async function checkCert(hostPub, hostId, doc) {
  const c = await readDoc(hostPub, doc);
  if (!c || c.v !== 1 || c.host !== hostId || typeof c.dev !== "string") return null;
  const spub = tryB64u(c.spub);
  if (!spub || spub.length !== 65 || (await keyId(spub)) !== c.dev) return null;
  return { ...c, spubRaw: spub };
}

export async function checkRevocation(hostPub, hostId, doc) {
  const r = await readDoc(hostPub, doc);
  if (!r || r.v !== 1 || r.host !== hostId || !Number.isInteger(r.ver) || !Array.isArray(r.ids)) return null;
  if (!r.ids.every((x) => typeof x === "string")) return null;
  return r;
}

export function randomB64u(n) {
  return b64u(crypto.getRandomValues(new Uint8Array(n)));
}
