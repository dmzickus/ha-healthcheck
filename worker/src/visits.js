// Which channel brings people here? Short links for bios: /yt /ig /tt /ha -> home page.
// We keep daily totals per channel only: no cookies, no IPs, no user agents, nothing per person.
//
// D1 table visits(day, channel, kind, n), one atomic +1 per hit (KV reads can be a minute old, so it miscounts).
// kind: visit (opened the short link, or came from that channel), install (clicked "Add to Home Assistant"), beta (sent the beta form).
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

// People who open the plain address from a channel's app or site: tell the channel from the referring site
// or the app's built-in browser. Only the channel's name is counted; neither header is stored.
const REF = { yt: /(^|\.)youtube\.com$|^youtu\.be$|^com\.google\.android\.youtube$/, ig: /(^|\.)instagram\.com$|^com\.instagram\.android$/,
  tt: /(^|\.)tiktok\.com$/, ha: /^community\.home-assistant\.io$/ };
export function guess(req) {
  let host = "";
  try { host = new URL(req.headers.get("referer") || "").hostname.toLowerCase(); } catch { /* none */ }
  for (const ch of Object.keys(REF)) if (REF[ch].test(host)) return ch;
  const ua = req.headers.get("user-agent") || "";
  return /\bInstagram \d/.test(ua) ? "ig" : /musical_ly|BytedanceWebview|\btrill_\d|TikTok/i.test(ua) ? "tt" : null;
}

// The home page. /?from=yt was already counted by /yt.
export function homeChannel(req, env, ctx, url) {
  const from = channel(url.searchParams.get("from"));
  if (from) return from;
  const ch = guess(req);
  if (ch) count(req, env, ctx, ch, "visit");
  return ch;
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
