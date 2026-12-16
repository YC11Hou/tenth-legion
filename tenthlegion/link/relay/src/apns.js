// SPDX-License-Identifier: MIT
// APNs token-based push from the relay (PROTOCOL.md 6.3): ES256 JWT via WebCrypto, one POST per device token.

import { b64u } from "./crypto.js";

const enc = new TextEncoder();
export const JWT_TTL_MS = 50 * 60 * 1000;

export function apnsConfigured(env) {
  return Boolean(env.APNS_KEY_P8 && env.APNS_KEY_ID && env.APNS_TEAM_ID && env.APNS_TOPIC);
}

// Accepts a full.p8 PEM, one with literal "\n", or just its base64 body.
export async function importP8(p8) {
  const body = String(p8).replace(/\\n/g, "\n").replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
  const der = Uint8Array.from(atob(body), (c) => c.charCodeAt(0));
  return crypto.subtle.importKey("pkcs8", der, { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
}

export async function makeJwt(env, nowMs) {
  const head = b64u(enc.encode(JSON.stringify({ alg: "ES256", kid: env.APNS_KEY_ID })));
  const claims = b64u(enc.encode(JSON.stringify({ iss: env.APNS_TEAM_ID, iat: Math.floor(nowMs / 1000) })));
  const key = await importP8(env.APNS_KEY_P8);
  const sig = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, key, enc.encode(`${head}.${claims}`)));
  return `${head}.${claims}.${b64u(sig)}`;
}

export function apnsOrigin(env, tokenEnv) {
  if (env.APNS_ORIGIN) return env.APNS_ORIGIN;
  return tokenEnv === "sandbox" ? "https://api.sandbox.push.apple.com" : "https://api.push.apple.com";
}

export function notice(kind, since, env = {}) {
  // Wording from the Worker's vars (wrangler.toml HOST_OFFLINE_TEXT / HOST_BACK_TEXT), English by default.
  const body = kind === "host_offline" ? (env.HOST_OFFLINE_TEXT || "Tenth Legion's Mac is offline")
    : (env.HOST_BACK_TEXT || "Tenth Legion's Mac is back online");
  return { aps: { alert: { title: "Tenth Legion", body }, "mutable-content": 1 }, k: kind, since };
}

// Returns the HTTP status (0 on a network error) and APNs' reason, if any.
export async function sendPush(env, jwt, tok, payload) {
  try {
    const res = await fetch(`${apnsOrigin(env, tok.env)}/3/device/${tok.token}`, {
      method: "POST",
      headers: {
        authorization: `bearer ${jwt}`,
        "apns-topic": env.APNS_TOPIC,
        "apns-push-type": "alert",
        "apns-priority": "10",
        "apns-collapse-id": "tenthlegion-host",
        "content-type": "application/json",
      },
      body: JSON.stringify(payload),
    });
    let reason = "";
    if (res.status !== 200) {
      try {
        reason = (await res.json()).reason || "";
      } catch {
        reason = "";
      }
    } else {
      await res.body?.cancel();
    }
    return { status: res.status, reason };
  } catch {
    return { status: 0, reason: "network" };
  }
}

export function deadToken(r) {
  return r.status === 410 || (r.status === 400 && (r.reason === "BadDeviceToken" || r.reason === "DeviceTokenNotForTopic"));
}
