// Caretaker: subscriptions, weekly check-ins, one-tap approvals.
// The add-on proposes fixes and keeps their targets local. This side only stores titles,
// sends the email, and records which proposed action ids the owner approved.
//
// KV (REPORTS):
//   sub:<sha256(key)>   { plan, email, status, created, sub_id, last_score }
//   subid:<stripe sub>  <sha256(key)>
//   chk:<check_id>      { sub, created, analysis, actions, approved[], results[] }
//   ap:<token>          { check, ids[] }
//   apd:<check>:<id>    "1"  approval (own key per action: KV has no transactions, so never read-modify-write)
//   res:<check>:<id>    { ok, changed, error, at }
// Secrets: RESEND_API_KEY, ADMIN_TOKEN.  Vars: EMAIL_FROM, BUILDS_EMAIL, STRIPE_LINK_CARE, STRIPE_LINK_CARE_PLUS

import { validate, esc } from "./index.js";

const CHECK_TTL = 60 * 60 * 24 * 60;
const TYPES = new Set(["create_backup", "reload_integration", "remove_orphans", "disable_dead_entities"]);
export const PLANS = {
  care: { name: "Caretaker", price: 12 },
  care_plus: { name: "Caretaker+", price: 29 },
};

export async function sha256(s) {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
}
const rand = (n = 16) => [...crypto.getRandomValues(new Uint8Array(n))].map((x) => x.toString(16).padStart(2, "0")).join("");
const get = async (env, k) => JSON.parse((await env.REPORTS.get(k)) || "null");
const put = (env, k, v, ttl) => env.REPORTS.put(k, JSON.stringify(v), ttl ? { expirationTtl: ttl } : undefined);

export async function route(req, env, ctx, url) {
  const p = url.pathname;
  if (p === "/api/caretaker/checkin" && req.method === "POST") return checkin(req, env, ctx, url);
  if (p === "/api/caretaker/approved" && req.method === "GET") return approved(req, env, url);
  if (p === "/api/caretaker/result" && req.method === "POST") return result(req, env);
  if (p === "/api/admin/keys" && req.method === "POST") return adminKey(req, env);
  const m = p.match(/^\/a\/([0-9a-f]{32})$/);
  if (m) return req.method === "POST" ? approve(m[1], env) : confirmPage(m[1], env);
  return null;
}

// ---------- keys ----------
export async function createSub(env, { plan, email, sub_id = null }) {
  const key = `ct_${rand(16)}`;
  const h = await sha256(key);
  await put(env, `sub:${h}`, { plan, email, status: "active", created: Date.now(), sub_id, last_score: null });
  if (sub_id) await env.REPORTS.put(`subid:${sub_id}`, h);
  return key;
}

async function auth(req, env) {
  const key = (req.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!/^ct_[0-9a-f]{32}$/.test(key)) return [null, null];
  const h = await sha256(key);
  return [h, await get(env, `sub:${h}`)];
}

async function adminKey(req, env) {
  const given = await sha256(req.headers.get("Authorization") || "");
  const want = await sha256(`Bearer ${env.ADMIN_TOKEN || ""}`);
  let diff = 0;
  for (let i = 0; i < want.length; i++) diff |= want.charCodeAt(i) ^ given.charCodeAt(i);
  if (!env.ADMIN_TOKEN || env.ADMIN_TOKEN.length < 16 || diff) return json({ error: "no" }, 401);
  const b = await req.json().catch(() => ({}));
  const plan = PLANS[b.plan] ? b.plan : "care";
  if (!/^[^@\s]+@[^@\s]+$/.test(b.email || "")) return json({ error: "email required" }, 400);
  return json({ key: await createSub(env, { plan, email: b.email }), plan });
}

// ---------- check-in ----------
export function validateActions(list) {
  if (!Array.isArray(list) || list.length > 20) return null;
  const s = (v, n) => String(v ?? "").slice(0, n);
  return list
    .filter((a) => a && /^[0-9a-f]{12}$/.test(a.id) && TYPES.has(a.type))
    .map((a) => ({ id: a.id, type: a.type, title: s(a.title, 160), why: s(a.why, 400), risk: a.risk === "none" ? "none" : "low", reversible: !!a.reversible }));
}

async function checkin(req, env, ctx, url) {
  const [h, sub] = await auth(req, env);
  if (!sub) return json({ error: "Unknown Caretaker key" }, 401);
  if (sub.status !== "active") return json({ error: "Subscription inactive" }, 402);
  const rl = `rlc:${h}`;
  if (await env.REPORTS.get(rl)) return json({ error: "Checked in too recently" }, 429);
  const text = await req.text();
  if (text.length > 256 * 1024) return json({ error: "Payload too large" }, 413);
  let body;
  try { body = JSON.parse(text); } catch { return json({ error: "Invalid JSON" }, 400); }
  const analysis = validate(body);
  const actions = validateActions(body.actions ?? []);
  if (!analysis || !actions) return json({ error: "Unrecognised payload" }, 400);

  const check_id = rand(16);
  const prev = sub.last_score;
  const tokens = {};
  for (const a of actions) tokens[a.id] = rand(16);
  const all = actions.length > 1 ? rand(16) : null;
  await put(env, `chk:${check_id}`, { sub: h, created: Date.now(), analysis, actions }, CHECK_TTL);
  for (const a of actions) await put(env, `ap:${tokens[a.id]}`, { check: check_id, ids: [a.id] }, CHECK_TTL);
  if (all) await put(env, `ap:${all}`, { check: check_id, ids: actions.map((a) => a.id) }, CHECK_TTL);
  sub.last_score = analysis.score;
  sub.last_check = Date.now();
  await put(env, `sub:${h}`, sub);
  await env.REPORTS.put(rl, "1", { expirationTtl: 120 });

  const mail = weeklyEmail(env, url.origin, sub, analysis, prev, actions, tokens, all);
  ctx.waitUntil(sendEmail(env, sub.email, mail.subject, mail.html).catch((e) => console.error("email", e)));
  return json({ check_id, actions: actions.length });
}

async function approved(req, env, url) {
  const [h, sub] = await auth(req, env);
  if (!sub) return json({ error: "Unknown Caretaker key" }, 401);
  const check = url.searchParams.get("check") || "";
  const chk = /^[0-9a-f]{32}$/.test(check) && (await get(env, `chk:${check}`));
  if (!chk || chk.sub !== h) return json({ approved: [] });
  const out = [];
  for (const a of chk.actions) {
    if (!(await env.REPORTS.get(`apd:${check}:${a.id}`))) continue;
    const r = await get(env, `res:${check}:${a.id}`);
    if (!r?.ok) out.push(a.id);
  }
  return json({ approved: out });
}

async function isApproved(env, check, id) {
  return !!(await env.REPORTS.get(`apd:${check}:${id}`));
}

async function result(req, env) {
  const [h, sub] = await auth(req, env);
  if (!sub) return json({ error: "Unknown Caretaker key" }, 401);
  const b = await req.json().catch(() => ({}));
  const check = typeof b.check_id === "string" && /^[0-9a-f]{32}$/.test(b.check_id) ? b.check_id : null;
  const chk = check && (await get(env, `chk:${check}`));
  if (!chk || chk.sub !== h || !Array.isArray(b.results)) return json({ error: "unknown check" }, 404);
  const ids = new Set(chk.actions.map((a) => a.id));
  for (const r of b.results.slice(0, 20)) {
    if (r && ids.has(r.id)) {
      await put(env, `res:${check}:${r.id}`, { ok: !!r.ok, changed: +r.changed || 0, error: String(r.error ?? "").slice(0, 200), at: Date.now() }, CHECK_TTL);
    }
  }
  return json({ ok: true });
}

// ---------- approval pages (GET shows, POST approves, so email link scanners can't approve) ----------
async function confirmPage(token, env) {
  const ap = await get(env, `ap:${token}`);
  const chk = ap && (await get(env, `chk:${ap.check}`));
  if (!chk) return html(page("Link expired", "<p>This approval link has expired. Run a new check from the add-on.</p>"), 404);
  const acts = chk.actions.filter((a) => ap.ids.includes(a.id));
  let already = true;
  for (const a of acts) already = already && (await isApproved(env, ap.check, a.id));
  const list = acts.map((a) => `<li><b>${esc(a.title)}</b><br>${esc(a.why)}<br><small>${a.reversible ? "Can be undone from the add-on" : "Permanent"}</small></li>`).join("");
  const btn = already ? "<p><b>Already approved.</b> Your Home Assistant applies approved fixes within 15 minutes.</p>"
    : `<form method="post"><button>Approve ${acts.length > 1 ? `all ${acts.length} fixes` : "this fix"}</button></form>`;
  return html(page("Approve fix", `<h1>Approve ${acts.length > 1 ? "these fixes" : "this fix"}?</h1><ul>${list}</ul>${btn}
    <p><small>Your add-on re-checks each fix right before applying it and skips anything that's no longer needed.</small></p>`));
}

async function approve(token, env) {
  const ap = await get(env, `ap:${token}`);
  const chk = ap && (await get(env, `chk:${ap.check}`));
  if (!chk) return html(page("Link expired", "<p>This approval link has expired.</p>"), 404);
  for (const id of ap.ids) await env.REPORTS.put(`apd:${ap.check}:${id}`, "1", { expirationTtl: CHECK_TTL });
  return html(page("Approved", "<h1>Approved ✓</h1><p>Your Home Assistant will apply it within 15 minutes. You'll see it under <b>Recent changes</b> in the Health Check sidebar.</p>"));
}

// ---------- email ----------
export function weeklyEmail(env, origin, sub, a, prev, actions, tokens, all) {
  const trend = prev == null ? "" : a.score > prev ? ` (up from ${prev})` : a.score < prev ? ` (down from ${prev})` : " (no change)";
  const builds = env.BUILDS_EMAIL || "builds@spotty-connection.fun";
  const btn = (href, label) => `<a href="${href}" style="display:inline-block;background:#0b6bcb;color:#fff;padding:8px 14px;border-radius:6px;text-decoration:none">${label}</a>`;
  let body = `<h2 style="margin:0">Your Home Assistant: ${a.score}/100${esc(trend)}</h2>`;
  const top = a.findings.filter((f) => f.severity === "critical" || f.severity === "high").slice(0, 5);
  if (top.length) body += `<p><b>Needs attention</b></p><ul>${top.map((f) => `<li>${esc(f.title)}</li>`).join("")}</ul>`;
  if (actions.length) {
    body += `<p><b>Fixes I can apply for you</b></p>`;
    for (const x of actions) {
      body += `<div style="border:1px solid #ddd;border-radius:8px;padding:10px;margin:8px 0"><b>${esc(x.title)}</b><br>${esc(x.why)}<br>
        <small>${x.reversible ? "Can be undone" : "Permanent"} · risk: ${x.risk}</small><br><br>${btn(`${origin}/a/${tokens[x.id]}`, "Review &amp; approve")}</div>`;
    }
    if (all) body += `<p>${btn(`${origin}/a/${all}`, `Approve all ${actions.length}`)}</p>`;
  } else {
    body += `<p>Nothing for me to fix this week.</p>`;
  }
  body += sub.plan === "care_plus"
    ? `<p>Something the buttons can't fix? Your plan includes one human fix a month: reply to <a href="mailto:${builds}?subject=Caretaker%2B%20fix">${builds}</a>.</p>`
    : `<p>Want a person to fix the rest? Caretaker+ adds one human fix a month. Custom builds: <a href="mailto:${builds}">${builds}</a>.</p>`;
  const subject = actions.length ? `${actions.length} fix${actions.length > 1 ? "es" : ""} ready · HA score ${a.score}` : `Weekly HA check · score ${a.score}`;
  return { subject, html: `<div style="font-family:system-ui,sans-serif;max-width:600px;line-height:1.5">${body}</div>` };
}

export function welcomeEmail(env, origin, plan, key) {
  return {
    subject: `Your ${PLANS[plan].name} key`,
    html: `<div style="font-family:system-ui,sans-serif;max-width:600px;line-height:1.5"><h2>Welcome to ${PLANS[plan].name}</h2>
<p>Your key: <code style="font-size:1.1em">${esc(key)}</code></p><ol>
<li>In Home Assistant: Settings &gt; Apps &gt; App store &gt; ⋮ &gt; Repositories, add <code>https://github.com/dmzickus/ha-healthcheck</code></li>
<li>Install <b>HA Health Check</b>, paste the key into its Configuration tab, and start it.</li>
<li>Your first check runs right away. After that it runs weekly and emails you here.</li></ol>
<p>Nothing changes in your home unless you press Approve.</p></div>`,
  };
}

export async function sendEmail(env, to, subject, html, fetchImpl = fetch) {
  if (!env.RESEND_API_KEY) {
    console.log("email (no RESEND_API_KEY)", to, subject);
    if (env.DEV_EMAIL_LOG === "1") console.log("EMAIL_HTML " + html.replace(/\s+/g, " "));  // local dev only
    return;
  }
  const r = await fetchImpl("https://api.resend.com/emails", {
    method: "POST",
    headers: { Authorization: `Bearer ${env.RESEND_API_KEY}`, "Content-Type": "application/json" },
    body: JSON.stringify({ from: env.EMAIL_FROM || "Caretaker <care@spotty-connection.fun>", to: [to], subject, html,
      reply_to: env.BUILDS_EMAIL || "builds@spotty-connection.fun" }),
  });
  if (!r.ok) throw new Error(`resend ${r.status}: ${await r.text()}`);
}

// ---------- Stripe subscription events (called from the main webhook after signature check) ----------
export async function stripeEvent(evt, env, ctx, origin) {
  const o = evt.data?.object || {};
  if (evt.type === "checkout.session.completed" && o.mode === "subscription") {
    if (o.subscription && (await env.REPORTS.get(`subid:${o.subscription}`))) return true; // retry
    const plan = o.metadata?.plan in PLANS ? o.metadata.plan : (o.amount_total || 0) >= 2900 ? "care_plus" : "care";
    const email = o.customer_details?.email || o.customer_email;
    if (!email) return true;
    const key = await createSub(env, { plan, email, sub_id: o.subscription || null });
    const m = welcomeEmail(env, origin, plan, key);
    ctx.waitUntil(sendEmail(env, email, m.subject, m.html).catch((e) => console.error("email", e)));
    return true;
  }
  if (evt.type === "customer.subscription.deleted" || evt.type === "customer.subscription.updated") {
    const h = await env.REPORTS.get(`subid:${o.id}`);
    const sub = h && (await get(env, `sub:${h}`));
    if (sub) {
      sub.status = evt.type.endsWith("deleted") || !["active", "trialing", "past_due"].includes(o.status) ? "canceled" : "active";
      await put(env, `sub:${h}`, sub);
    }
    return true;
  }
  return false;
}

// ---------- helpers ----------
function page(title, body) {
  return `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)}</title>
<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem;line-height:1.6}li{margin:.6rem 0}
button{font-size:1rem;padding:.7rem 1.2rem;border:0;border-radius:8px;background:#0b6bcb;color:#fff;cursor:pointer}</style></head><body>${body}</body></html>`;
}
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });
const html = (s, status = 200) => new Response(s, { status, headers: { "content-type": "text/html; charset=utf-8" } });
