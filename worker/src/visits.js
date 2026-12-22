// Which channel brings people here? Short links for bios: /yt /ig /tt /ha -> home page.
// We keep daily totals per channel only: no cookies, no IPs, no user agents, nothing per person.
//
// KV: vis:<YYYY-MM-DD>:<channel>:<kind> = number. kind: visit (opened the short link),
// install (clicked "Add to Home Assistant"), beta (sent the beta form).
// Counts are exact up to 50 a day, then estimated, so a busy day can't use up the KV write limit.
// Two hits in the same instant can count as one. Good enough to compare channels.

export const CHANNELS = { yt: "YouTube", ig: "Instagram", tt: "TikTok", ha: "HA forum", site: "No channel link" };
const TTL = 400 * 86400;
const MAX = 20000;
const BOT = /bot|crawl|spider|slurp|preview|facebookexternalhit|facebookcatalog|embedly|curl|wget|python|headless|monitor|^$/i;

export const channel = (v) => (v && v !== "site" && Object.hasOwn(CHANNELS, v) ? v : null);
export const step = (n) => (n < 50 ? 1 : n < 500 ? 10 : 100);

export async function bump(env, ch, kind, now = Date.now(), rnd = Math.random()) {
  const k = `vis:${new Date(now).toISOString().slice(0, 10)}:${ch}:${kind}`;
  const n = parseInt((await env.REPORTS.get(k)) || "0", 10) || 0;
  const s = step(n);
  if (n >= MAX || rnd >= 1 / s) return;
  await env.REPORTS.put(k, String(n + s), { expirationTtl: TTL, metadata: { n: n + s } });   // metadata: one list() reads every total
}

// Counting must never slow down or break a page.
export function count(req, env, ctx, ch, kind) {
  if (BOT.test(req.headers.get("user-agent") || "")) return;
  ctx.waitUntil(bump(env, ch, kind).catch((e) => console.error("visits", e)));
}

const go = (to) => new Response(null, { status: 302, headers: { location: to, "cache-control": "no-store", "x-robots-tag": "noindex" } });

export function visitRoute(req, env, ctx, url, installUrl) {
  if (req.method !== "GET") return null;
  const ch = channel(url.pathname.slice(1).replace(/\/$/, "").toLowerCase());
  if (ch) { count(req, env, ctx, ch, "visit"); return go(`/?from=${ch}`); }
  if (url.pathname === "/go/install") { count(req, env, ctx, channel(url.searchParams.get("from")) || "site", "install"); return go(installUrl); }
  return null;
}

export async function visitTotals(env, day) {
  const out = {};
  const page = await env.REPORTS.list({ prefix: `vis:${day}:` });
  for (const { name } of page.keys) {
    const [, , ch, kind] = name.split(":");
    (out[ch] ||= {})[kind] = parseInt((await env.REPORTS.get(name)) || "0", 10) || 0;
  }
  return out;
}
