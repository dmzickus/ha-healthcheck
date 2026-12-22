// Which channel brings people here? Short links for bios: /yt /ig /tt /ha -> home page.
// We keep daily totals per channel only: no cookies, no IPs, no user agents, nothing per person.
//
// D1 table visits(day, channel, kind, n), one atomic +1 per hit (KV reads can be a minute old, so it miscounts).
// kind: visit (opened the short link), install (clicked "Add to Home Assistant"), beta (sent the beta form).
// CREATE TABLE visits (day TEXT NOT NULL, channel TEXT NOT NULL, kind TEXT NOT NULL,
//   n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, channel, kind)) WITHOUT ROWID;

export const CHANNELS = { yt: "YouTube", ig: "Instagram", tt: "TikTok", ha: "HA forum", site: "No channel link" };
const BOT = /bot|crawl|spider|slurp|preview|facebookexternalhit|facebookcatalog|embedly|curl|wget|python|headless|monitor|^$/i;

export const channel = (v) => (v && v !== "site" && Object.hasOwn(CHANNELS, v) ? v : null);

export async function bump(env, ch, kind, now = Date.now()) {
  if (!env.VISITS) return;
  await env.VISITS.prepare("INSERT INTO visits (day, channel, kind, n) VALUES (?1, ?2, ?3, 1) ON CONFLICT (day, channel, kind) DO UPDATE SET n = n + 1")
    .bind(new Date(now).toISOString().slice(0, 10), ch, kind).run();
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
  if (!env.VISITS) return out;
  const { results } = await env.VISITS.prepare("SELECT channel, kind, n FROM visits WHERE day = ?1").bind(day).all();
  for (const r of results) (out[r.channel] ||= {})[r.kind] = r.n;
  return out;
}
