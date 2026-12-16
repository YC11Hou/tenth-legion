// SPDX-License-Identifier: MIT
// Optional abuse limits for a public trial relay (README 2.9). Every limit is off unless its var is a positive number,
// so a relay deployed without QUOTA_* vars behaves exactly as before.

import { DurableObject } from "cloudflare:workers";

export const QUOTA_CODE = 4429;
export const QUOTA_REASON = "quota";
export const QUOTA_FRAME = { t: "quota" };

export function limit(env, name) {
  const n = Number(env[name]);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
}

const dayKey = (now) => "day:" + new Date(now).toISOString().slice(0, 10);
const hourKey = (now) => new Date(now).toISOString().slice(0, 13);

export function quotaResponse() {
  return new Response(JSON.stringify({ error: QUOTA_REASON }), {
    status: 429,
    headers: { "content-type": "application/json", "cache-control": "no-store", "access-control-allow-origin": "*" },
  });
}

// Per host room: requests counted in the room's own SQLite under the UTC day, so hibernation never loses them.
export class RoomQuota {
  constructor(sql, env) {
    this.sql = sql;
    this.cap = limit(env, "QUOTA_DAILY_REQ");
    this.ready = false;
  }

  // Count one request; true once today's count is past the cap.
  spend(now = Date.now()) {
    if (!this.cap) return false;
    if (!this.ready) {
      this.sql.exec("CREATE TABLE IF NOT EXISTS quota (k TEXT PRIMARY KEY, n INTEGER NOT NULL)");
      this.ready = true;
    }
    const k = dayKey(now);
    const n = this.sql.exec("INSERT INTO quota (k, n) VALUES (?, 1) ON CONFLICT(k) DO UPDATE SET n = n + 1 RETURNING n", k).one().n;
    if (n === 1) this.sql.exec("DELETE FROM quota WHERE k <> ?", k);
    return n > this.cap;
  }
}

// May a host id that never registered here open a room? Asks the single global Quota object; off without var or binding.
export async function admitNewHost(env, hostId) {
  const cap = limit(env, "QUOTA_NEW_HOSTS_PER_HOUR");
  if (!cap || !env.QUOTA) return true;
  try {
    return await env.QUOTA.get(env.QUOTA.idFromName("global")).admit(hostId, cap);
  } catch {
    return true;
  }
}

// One global instance: host ids admitted in the current UTC hour (the same id again is free within the hour).
export class Quota extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS hosts (hour TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (hour, id))");
  }

  admit(hostId, cap) {
    const hour = hourKey(Date.now());
    this.sql.exec("DELETE FROM hosts WHERE hour <> ?", hour);
    if (this.sql.exec("SELECT 1 FROM hosts WHERE hour = ? AND id = ?", hour, hostId).toArray().length) return true;
    if (this.sql.exec("SELECT count(*) AS n FROM hosts WHERE hour = ?", hour).one().n >= cap) return false;
    this.sql.exec("INSERT INTO hosts (hour, id) VALUES (?, ?)", hour, hostId);
    return true;
  }
}
