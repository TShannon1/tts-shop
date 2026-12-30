// Order & quote relay for shop.tonystechsupport.com.au (Cloudflare Worker).
// The shop posts orders and quote requests here. This worker passes them on to your Tech Automation
// webhooks, which stay secret in the worker's settings and never appear on the public website.
//
// Secrets/variables (Workers → Settings → Variables and Secrets):
//   ORDER_WEBHOOK  (Secret)  Tech Automation inbound webhook for "Shop order alert" (texts you)
//   QUOTE_WEBHOOK  (Secret)  Tech Automation inbound webhook for "Shop quote request email"
//   SHOP_URL       (Text)    https://shop.tonystechsupport.com.au
//   WEBHOOK_AUTH_HEADER (Text, optional)  header name Tech Automation asks for when its webhook
//                                         Authorization is set to "API Key"
//   WEBHOOK_AUTH_KEY    (Secret, optional) the key value for that header. With these set, the
//                                         webhook links alone are useless to anyone else.
// v1.1 · 30 Dec 2026: optional API key header for the Tech Automation webhooks.

const MAX_BYTES = 30000;
const hits = new Map(); // best-effort per-visitor limit; add a Cloudflare rate-limiting rule for a hard one

function reply(status, text, origin) {
  return new Response(text, { status, headers: { "Access-Control-Allow-Origin": origin || "null", "Vary": "Origin", "Content-Type": "text/plain" } });
}

export default {
  async fetch(req, env) {
    const shop = (env.SHOP_URL || "").replace(/\/$/, "");
    const origin = req.headers.get("Origin") || "";
    if (req.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: { "Access-Control-Allow-Origin": origin === shop ? origin : "null", "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "86400", "Vary": "Origin" } });
    }
    if (req.method !== "POST") return reply(405, "POST only", "");
    if (!shop || origin !== shop) return reply(403, "Not allowed", "");
    const path = new URL(req.url).pathname.replace(/\/$/, "");
    const hook = path === "/order" ? env.ORDER_WEBHOOK : path === "/quote" ? env.QUOTE_WEBHOOK : "";
    if (!hook) return reply(404, "Not found", origin);

    // 10 requests a minute per visitor
    const ip = req.headers.get("CF-Connecting-IP") || "?";
    const now = Date.now();
    const recent = (hits.get(ip) || []).filter((t) => now - t < 60000);
    if (recent.length >= 10) return reply(429, "Too many requests", origin);
    recent.push(now); hits.set(ip, recent);
    if (hits.size > 5000) hits.clear();

    const raw = await req.text();
    if (raw.length > MAX_BYTES) return reply(413, "Too large", origin);
    let data;
    try {
      data = (req.headers.get("Content-Type") || "").includes("json") ? JSON.parse(raw) : Object.fromEntries(new URLSearchParams(raw));
    } catch (e) { return reply(400, "Bad request", origin); }
    if (!data || typeof data !== "object" || !data.ref || !data.name || !(data.phone || data.email)) return reply(400, "Missing details", origin);
    if (path === "/quote" && data.type !== "custom-quote") return reply(400, "Wrong type", origin);

    const headers = { "Content-Type": "application/json" };
    if (env.WEBHOOK_AUTH_HEADER && env.WEBHOOK_AUTH_KEY) headers[env.WEBHOOK_AUTH_HEADER] = env.WEBHOOK_AUTH_KEY;
    let out;
    try {
      out = await fetch(hook, { method: "POST", headers, body: JSON.stringify(data), signal: AbortSignal.timeout(10000) });
    } catch (e) { return reply(504, "Upstream timeout", origin); }
    return reply(out.ok ? 200 : 502, out.ok ? "OK" : "Upstream error", origin);
  },
};
