// SPDX-License-Identifier: MIT
// Worker entry (PROTOCOL.md 3): route each host id to its own Durable Object.

export { Relay } from "./relay.js";
export { Quota } from "./quota.js";

const ROUTE = /^\/v1\/(host|device|pair|status)\/([a-z2-7]{16})$/;

export default {
  async fetch(request, env) {
    const m = new URL(request.url).pathname.match(ROUTE);
    if (!m) return new Response("not found", { status: 404 });
    if (m[1] === "status") {
      if (request.method !== "GET") return new Response("method not allowed", { status: 405 });
    } else if ((request.headers.get("Upgrade") || "").toLowerCase() !== "websocket") {
      return new Response("websocket expected", { status: 426 });
    }
    const stub = env.RELAY.get(env.RELAY.idFromName(m[2]));
    return stub.fetch(request);
  },
};
