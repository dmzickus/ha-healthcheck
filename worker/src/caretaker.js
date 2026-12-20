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
// Secrets: RESEND_API_KEY, ADMIN_TOKEN.  Vars: EMAIL_FROM, BUILDS_EMAIL, STRIPE_LINK_CARE, STRIPE_LINK_CARE_PLUS, STRIPE_PORTAL_LINK
// Kill switch, breaker, digest, key recovery: ops.js

import { validate, esc } from "./index.js";
import { getPolicy, setPolicy, versionTooOld, event, digest, subCounts, termsPage, privacyPage, keyPage } from "./ops.js";

const CHECK_TTL = 60 * 60 * 24 * 60;
const TYPES = new Set(["create_backup", "reload_integration", "remove_orphans", "disable_dead_entities",
  "restart_container", "retry_immich_jobs", "run_jellyfin_task", "arr_backup", "prune_images"]);
const where = (chk) => (chk?.analysis?.kind === "stack" ? { thing: "stack", app: "Stack Check" } : { thing: "Home Assistant", app: "add-on" });
// Stack Check sends X-Stack-Version and has its own (optional) minimum, so the add-on's gate doesn't lock it out.
const tooOld = (policy, req) => req.headers.get("X-Stack-Version")
  ? versionTooOld({ min_version: policy.min_stack_version }, req.headers.get("X-Stack-Version"))
  : versionTooOld(policy, req.headers.get("X-Addon-Version"));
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
  if (p === "/api/admin/policy") return adminPolicy(req, env);
  if (p === "/api/admin/stats" && req.method === "GET") return adminStats(req, env);
  if (p === "/terms" && req.method === "GET") return html(termsPage(env));
  if (p === "/privacy" && req.method === "GET") return html(privacyPage(env));
  if (p === "/key" && req.method === "GET") return html(keyPage());
  if (p === "/key" && req.method === "POST") return recover(req, env, ctx, url);
  const m = p.match(/^\/a\/([0-9a-f]{32})$/);
  if (m) return req.method === "POST" ? approve(m[1], env) : confirmPage(m[1], env);
  return null;
}

// ---------- keys ----------
export async function putSub(env, h, sub) {
  // metadata lets the digest count subscribers from a list() without reading every record
  await env.REPORTS.put(`sub:${h}`, JSON.stringify(sub), { metadata: { status: sub.status, plan: sub.plan } });
}

export async function createSub(env, { plan, email, sub_id = null, extra = {} }) {
  const key = `ct_${rand(16)}`;
  const h = await sha256(key);
  await putSub(env, h, { plan, email, status: "active", created: Date.now(), sub_id, last_score: null, ...extra });
  if (sub_id) await env.REPORTS.put(`subid:${sub_id}`, h);
  await env.REPORTS.put(`subemail:${await sha256(String(email).trim().toLowerCase())}`, h);
  return key;
}

async function auth(req, env) {
  const key = (req.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!/^ct_[0-9a-f]{32}$/.test(key)) return [null, null];
  const h = await sha256(key);
  return [h, await get(env, `sub:${h}`)];
}

export async function isAdmin(req, env) {
  const given = await sha256(req.headers.get("Authorization") || "");
  const want = await sha256(`Bearer ${env.ADMIN_TOKEN || ""}`);
  let diff = 0;
  for (let i = 0; i < want.length; i++) diff |= want.charCodeAt(i) ^ given.charCodeAt(i);
  return !!env.ADMIN_TOKEN && env.ADMIN_TOKEN.length >= 16 && !diff;
}

async function adminPolicy(req, env) {
  if (!(await isAdmin(req, env))) return json({ error: "no" }, 401);
  if (req.method === "GET") return json(await getPolicy(env));
  if (req.method !== "POST") return json({ error: "method" }, 405);
  const b = await req.json().catch(() => null);
  if (!b || typeof b !== "object") return json({ error: "JSON body required" }, 400);
  return json(await setPolicy(env, b, "admin"));
}

async function adminStats(req, env) {
  if (!(await isAdmin(req, env))) return json({ error: "no" }, 401);
  const d = await digest(env);
  return json({ policy: await getPolicy(env), subs: d.subs, fixes: d.stats, last24h: d.counts, attention: d.attention });
}

async function adminKey(req, env) {
  if (!(await isAdmin(req, env))) return json({ error: "no" }, 401);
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
  const policy = await getPolicy(env);
  const old = tooOld(policy, req);
  // Only fixes the policy allows get approve links; the rest are stored but not offered.
  const offer = policy.paused || old ? [] : actions.filter((a) => !policy.disabled_types.includes(a.type));
  const notice = policy.paused ? (policy.reason || "Fixes are paused for maintenance this week.")
    : old ? (analysis.kind === "stack" ? `Update Stack Check to ${policy.min_stack_version} or newer to get fixes.` : `Update the HA Health Check add-on to ${policy.min_version} or newer to get fixes.`)
    : offer.length < actions.length ? "Some kinds of fixes are temporarily turned off." : null;
  const tokens = {};
  for (const a of offer) tokens[a.id] = rand(16);
  const all = offer.length > 1 ? rand(16) : null;
  await put(env, `chk:${check_id}`, { sub: h, created: Date.now(), analysis, actions }, CHECK_TTL);
  for (const a of offer) await put(env, `ap:${tokens[a.id]}`, { check: check_id, ids: [a.id] }, CHECK_TTL);
  if (all) await put(env, `ap:${all}`, { check: check_id, ids: offer.map((a) => a.id) }, CHECK_TTL);
  sub.last_score = analysis.score;
  sub.last_check = Date.now();
  await putSub(env, h, sub);
  await env.REPORTS.put(rl, "1", { expirationTtl: 120 });
  await event(env, "checkin", { actions: actions.length });

  const mail = weeklyEmail(env, url.origin, sub, analysis, prev, offer, tokens, all, notice);
  ctx.waitUntil(sendEmail(env, sub.email, mail.subject, mail.html).catch((e) => { console.error("email", e); return event(env, "email_fail", { what: "weekly" }); }));
  return json({ check_id, actions: actions.length, policy });
}

async function approved(req, env, url) {
  const [h, sub] = await auth(req, env);
  if (!sub) return json({ error: "Unknown Caretaker key" }, 401);
  const policy = await getPolicy(env);
  if (sub.status !== "active") return json({ approved: [], policy: { ...policy, paused: true, reason: "Your Caretaker subscription isn't active" } });
  if (policy.paused || tooOld(policy, req)) return json({ approved: [], policy });
  const check = url.searchParams.get("check") || "";
  const chk = /^[0-9a-f]{32}$/.test(check) && (await get(env, `chk:${check}`));
  if (!chk || chk.sub !== h) return json({ approved: [], policy });
  const out = [];
  for (const a of chk.actions) {
    if (policy.disabled_types.includes(a.type)) continue;
    if (!(await env.REPORTS.get(`apd:${check}:${a.id}`))) continue;
    const r = await get(env, `res:${check}:${a.id}`);
    if (!r?.ok) out.push(a.id);
  }
  return json({ approved: out, policy });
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
      const rec = { ok: !!r.ok, changed: Math.max(0, Math.min(+r.changed || 0, 1000)), error: String(r.error ?? "").slice(0, 200), at: Date.now() };
      await put(env, `res:${check}:${r.id}`, rec, CHECK_TTL);
      await event(env, "fix", { t: chk.actions.find((a) => a.id === r.id).type, ok: rec.ok, changed: rec.changed, error: rec.error || undefined });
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
  const w = where(chk);
  const list = acts.map((a) => `<li><b>${esc(a.title)}</b><br>${esc(a.why)}<br><small>${a.reversible ? `Can be undone from the ${w.app}` : "Permanent"}</small></li>`).join("");
  const btn = already ? `<p><b>Already approved.</b> Your ${w.thing} applies approved fixes within 15 minutes.</p>`
    : `<form method="post"><button>Approve ${acts.length > 1 ? `all ${acts.length} fixes` : "this fix"}</button></form>`;
  return html(page("Approve fix", `<h1>Approve ${acts.length > 1 ? "these fixes" : "this fix"}?</h1><ul>${list}</ul>${btn}
    <p><small>${w.app === "add-on" ? "Your add-on" : "Stack Check"} re-checks each fix right before applying it and skips anything that's no longer needed.</small></p>`));
}

async function approve(token, env) {
  const ap = await get(env, `ap:${token}`);
  const chk = ap && (await get(env, `chk:${ap.check}`));
  if (!chk) return html(page("Link expired", "<p>This approval link has expired.</p>"), 404);
  for (const id of ap.ids) await env.REPORTS.put(`apd:${ap.check}:${id}`, "1", { expirationTtl: CHECK_TTL });
  return html(page("Approved", where(chk).thing === "stack"
    ? "<h1>Approved ✓</h1><p>Stack Check will apply it within 15 minutes. You'll see it under <b>Recent changes</b> in its web page.</p>"
    : "<h1>Approved ✓</h1><p>Your Home Assistant will apply it within 15 minutes. You'll see it under <b>Recent changes</b> in the Health Check sidebar.</p>"));
}

// ---------- email ----------
function footer(env, origin) {
  const manage = env.STRIPE_PORTAL_LINK ? `<a href="${esc(env.STRIPE_PORTAL_LINK)}">Manage or cancel your subscription</a> · ` : "";
  return `<p style="color:#666;font-size:12px;margin-top:24px">${manage}<a href="${origin}/key">Lost your key?</a> · <a href="${origin}/terms">Terms</a> · <a href="${origin}/privacy">Privacy</a></p>`;
}

export function weeklyEmail(env, origin, sub, a, prev, actions, tokens, all, notice = null) {
  const trend = prev == null ? "" : a.score > prev ? ` (up from ${prev})` : a.score < prev ? ` (down from ${prev})` : " (no change)";
  const builds = env.BUILDS_EMAIL || "builds@spotty-connection.fun";
  const btn = (href, label) => `<a href="${href}" style="display:inline-block;background:#0b6bcb;color:#fff;padding:8px 14px;border-radius:6px;text-decoration:none">${label}</a>`;
  const stack = a.kind === "stack";
  let body = `<h2 style="margin:0">Your ${stack ? "stack" : "Home Assistant"}: ${a.score}/100${esc(trend)}</h2>`;
  const top = a.findings.filter((f) => f.severity === "critical" || f.severity === "high").slice(0, 5);
  if (top.length) body += `<p><b>Needs attention</b></p><ul>${top.map((f) => `<li>${esc(f.title)}</li>`).join("")}</ul>`;
  if (notice) body += `<p style="background:#fff4e5;padding:8px;border-radius:6px">${esc(notice)}</p>`;
  if (actions.length) {
    body += `<p><b>Fixes I can apply for you</b></p>`;
    for (const x of actions) {
      body += `<div style="border:1px solid #ddd;border-radius:8px;padding:10px;margin:8px 0"><b>${esc(x.title)}</b><br>${esc(x.why)}<br>
        <small>${x.reversible ? "Can be undone" : "Permanent"} · risk: ${x.risk}</small><br><br>${btn(`${origin}/a/${tokens[x.id]}`, "Review &amp; approve")}</div>`;
    }
    if (all) body += `<p>${btn(`${origin}/a/${all}`, `Approve all ${actions.length}`)}</p>`;
  } else if (!notice) {
    body += `<p>Nothing for me to fix this week.</p>`;
  }
  body += sub.plan === "care_plus"
    ? `<p>Ask Caretaker anything, or have it build something, from the chat in the Health Check sidebar. Want a person to do it? Hands-on help is quoted separately: <a href="mailto:${builds}">${builds}</a>.</p>`
    : `<p>Caretaker+ adds chat and custom builds (automations, scripts, dashboard views). Want a person to do it? Hands-on help is quoted separately: <a href="mailto:${builds}">${builds}</a>.</p>`;
  const tag = stack ? "Stack" : "HA";
  const subject = actions.length ? `${actions.length} fix${actions.length > 1 ? "es" : ""} ready · ${tag} score ${a.score}` : `Weekly ${tag} check · score ${a.score}`;
  return { subject, html: `<div style="font-family:system-ui,sans-serif;max-width:600px;line-height:1.5">${body}${footer(env, origin)}</div>` };
}

export function welcomeEmail(env, origin, plan, key) {
  return {
    subject: `Your ${PLANS[plan].name} key`,
    html: `<div style="font-family:system-ui,sans-serif;max-width:600px;line-height:1.5"><h2>Welcome to ${PLANS[plan].name}</h2>
<p>Your key: <code style="font-size:1.1em">${esc(key)}</code></p><ol>
<li>In Home Assistant: Settings &gt; Apps &gt; App store &gt; ⋮ &gt; Repositories, add <code>https://github.com/dmzickus/ha-healthcheck</code></li>
<li>Install <b>HA Health Check</b>, paste the key into its Configuration tab, and start it.</li>
<li>Your first check runs right away. After that it runs weekly and emails you here.</li></ol>
<p>Running Immich, Jellyfin or the *arr apps in Docker? The same key works in <b>Stack Check</b>: set <code>CARETAKER_KEY</code> in its <code>.env</code>
(<a href="https://github.com/dmzickus/ha-healthcheck/tree/main/stack_check">setup</a>).</p>
<p>Nothing changes in your home unless you press Approve.</p>${footer(env, origin)}</div>`,
  };
}

export function goodbyeEmail(env, origin) {
  return {
    subject: "Your Caretaker subscription has ended",
    html: `<div style="font-family:system-ui,sans-serif;max-width:600px;line-height:1.5"><p>Your Caretaker subscription has ended, so weekly checks and fixes have stopped. Nothing else in your Home Assistant changes.</p>
<p>You can keep the add-on for one-off Health Checks, or uninstall it from Settings &gt; Apps. Thanks for trying Caretaker.</p>${footer(env, origin)}</div>`,
  };
}

// ---------- lost key: rotate and email a new one (no account enumeration) ----------
async function recover(req, env, ctx, url) {
  const form = await req.formData().catch(() => null);
  const email = String(form?.get("email") || "").trim().toLowerCase().slice(0, 254);
  const msg = "If that email has a Caretaker subscription, a new key is on its way. Check spam too.";
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return html(keyPage("Enter a valid email."), 400);
  const eh = await sha256(email);
  if (await env.REPORTS.get(`rlr:${eh}`)) return html(keyPage(msg));
  await env.REPORTS.put(`rlr:${eh}`, "1", { expirationTtl: 600 });
  const h = await env.REPORTS.get(`subemail:${eh}`);
  const sub = h && (await get(env, `sub:${h}`));
  if (sub && sub.status === "active") {
    const key = await createSub(env, { plan: sub.plan, email: sub.email, sub_id: sub.sub_id, extra: { created: sub.created, last_score: sub.last_score, rotated: Date.now() } });
    await env.REPORTS.delete(`sub:${h}`);  // old key stops working
    await event(env, "recover");
    const m = welcomeEmail(env, url.origin, sub.plan, key);
    m.subject = `Your new ${PLANS[sub.plan].name} key`;
    m.html = m.html.replace(/<h2>.*?<\/h2>/, "<h2>Here's your new key</h2><p>Your old key no longer works. Paste this one into the add-on's Configuration tab and restart it.</p>");
    ctx.waitUntil(sendEmail(env, sub.email, m.subject, m.html).catch((e) => { console.error("email", e); return event(env, "email_fail", { what: "recover" }); }));
  }
  return html(keyPage(msg));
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
    body: JSON.stringify({ from: env.EMAIL_FROM || "Caretaker <care@mail.spotty-connection.fun>", to: [to], subject, html,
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
    await event(env, "signup", { plan });
    const m = welcomeEmail(env, origin, plan, key);
    ctx.waitUntil(sendEmail(env, email, m.subject, m.html).catch((e) => { console.error("email", e); return event(env, "email_fail", { what: "welcome" }); }));
    return true;
  }
  if (evt.type === "customer.subscription.deleted" || evt.type === "customer.subscription.updated") {
    const h = await env.REPORTS.get(`subid:${o.id}`);
    const sub = h && (await get(env, `sub:${h}`));
    if (sub) {
      const was = sub.status;
      sub.status = evt.type.endsWith("deleted") || !["active", "trialing", "past_due"].includes(o.status) ? "canceled" : "active";
      await putSub(env, h, sub);
      if (was === "active" && sub.status === "canceled") {
        await event(env, "cancel", { plan: sub.plan });
        const m = goodbyeEmail(env, origin);
        ctx.waitUntil(sendEmail(env, sub.email, m.subject, m.html).catch((e) => console.error("email", e)));
      }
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
