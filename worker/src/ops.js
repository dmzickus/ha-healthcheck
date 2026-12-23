import { visitTotals, CHANNELS } from "./visits.js";
// Running Caretaker hands-off: kill switch, circuit breaker, events, ops digest, key recovery,
// terms/privacy pages.
//
// KV (REPORTS):
//   cfg:policy                    { paused, reason, disabled_types[], min_version, updated, by }
//   evt:<YYYYMMDD>:<ms>:<rand>    { k: kind, ... }  (15-day TTL) kinds: signup, cancel, checkin, fix, recover, email_fail, breaker
//   subemail:<sha256(email)>      <sub hash>
//   rlr:<sha256(email)>           recovery rate limit
// Vars: OPS_EMAIL (where alerts + digest go), DIGEST_HOUR_UTC (default 13 = 8am ET), STRIPE_PORTAL_LINK

const EVT_TTL = 60 * 60 * 24 * 15;
export const FIX_TYPES = ["create_backup", "reload_integration", "remove_orphans", "disable_dead_entities", "restart_container", "retry_immich_jobs", "run_jellyfin_task", "arr_backup", "prune_images"];
// Breaker: a fix type trips when, over the last 24h, it was tried at least this often and failed this share of the time.
export const BREAKER = { minAttempts: 3, failRate: 0.34 };
const rand = (n = 8) => [...crypto.getRandomValues(new Uint8Array(n))].map((x) => x.toString(16).padStart(2, "0")).join("");
const day = (ms) => new Date(ms).toISOString().slice(0, 10).replace(/-/g, "");

// ---------- policy (kill switch) ----------
export async function getPolicy(env) {
  try {
    const p = JSON.parse((await env.REPORTS.get("cfg:policy")) || "{}");
    return {
      paused: !!p.paused,
      reason: p.reason ? String(p.reason).slice(0, 200) : null,
      disabled_types: Array.isArray(p.disabled_types) ? p.disabled_types.filter((t) => FIX_TYPES.includes(t)) : [],
      min_version: typeof p.min_version === "string" && /^\d+\.\d+\.\d+$/.test(p.min_version) ? p.min_version : null,
      min_stack_version: typeof p.min_stack_version === "string" && /^\d+\.\d+\.\d+$/.test(p.min_stack_version) ? p.min_stack_version : null,
    };
  } catch {
    return { paused: true, reason: "Caretaker fixes are paused for maintenance", disabled_types: [], min_version: null, min_stack_version: null }; // fail closed
  }
}

export async function setPolicy(env, p, by = "admin") {
  const clean = {
    paused: !!p.paused,
    reason: p.reason ? String(p.reason).slice(0, 200) : null,
    disabled_types: [...new Set((p.disabled_types || []).filter((t) => FIX_TYPES.includes(t)))],
    min_version: typeof p.min_version === "string" && /^\d+\.\d+\.\d+$/.test(p.min_version) ? p.min_version : null,
    min_stack_version: typeof p.min_stack_version === "string" && /^\d+\.\d+\.\d+$/.test(p.min_stack_version) ? p.min_stack_version : null,
    updated: Date.now(), by,
  };
  await env.REPORTS.put("cfg:policy", JSON.stringify(clean));
  return clean;
}

export const semver = (v) => (String(v || "0.0.0").match(/^(\d+)\.(\d+)\.(\d+)/) || [0, 0, 0, 0]).slice(1).map(Number);
export function versionTooOld(policy, addonVersion) {
  if (!policy.min_version) return false;
  const a = semver(addonVersion), b = semver(policy.min_version);
  for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return a[i] < b[i];
  return false;
}

// ---------- events ----------
export async function event(env, k, data = {}, now = Date.now()) {
  try {
    await env.REPORTS.put(`evt:${day(now)}:${now}:${rand()}`, JSON.stringify({ k, at: now, ...data }), { expirationTtl: EVT_TTL });
  } catch (e) {
    console.error("event", e);
  }
}

export async function events(env, sinceMs, now = Date.now()) {
  const out = [];
  for (let t = sinceMs - (sinceMs % 86400000); t <= now; t += 86400000) {
    let cursor;
    do {
      const page = await env.REPORTS.list({ prefix: `evt:${day(t)}:`, cursor });
      for (const k of page.keys) {
        const ms = +k.name.split(":")[2];
        if (ms >= sinceMs && ms <= now) {
          const v = await env.REPORTS.get(k.name);
          if (v) out.push(JSON.parse(v));
        }
      }
      cursor = page.list_complete ? null : page.cursor;
    } while (cursor);
  }
  return out;
}

// ---------- breaker ----------
export function fixStats(evts) {
  const s = {};
  for (const e of evts) {
    if (e.k !== "fix" || !FIX_TYPES.includes(e.t)) continue;
    if (e.error === "no longer needed") continue; // a correct skip, not a failure
    const x = (s[e.t] ||= { tried: 0, ok: 0, failed: 0, changed: 0, errors: {} });
    x.tried++;
    if (e.ok) { x.ok++; x.changed += e.changed || 0; } else { x.failed++; const m = String(e.error || "unknown").slice(0, 80); x.errors[m] = (x.errors[m] || 0) + 1; }
  }
  return s;
}

export async function runBreaker(env, ctx, now = Date.now()) {
  const evts = await events(env, now - 86400000, now);
  const stats = fixStats(evts);
  const policy = await getPolicy(env);
  const tripped = [];
  for (const [t, x] of Object.entries(stats)) {
    if (policy.disabled_types.includes(t)) continue;
    if (x.tried >= BREAKER.minAttempts && x.failed / x.tried >= BREAKER.failRate) tripped.push([t, x]);
  }
  if (!tripped.length) return { tripped: [] };
  await setPolicy(env, { ...policy, disabled_types: [...policy.disabled_types, ...tripped.map(([t]) => t)] }, "breaker");
  for (const [t, x] of tripped) await event(env, "breaker", { t, tried: x.tried, failed: x.failed }, now);
  const { sendEmail } = await import("./caretaker.js");
  const body = tripped.map(([t, x]) => `<li><b>${t}</b>: ${x.failed}/${x.tried} failed in 24h. Top errors: ${Object.entries(x.errors).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([m, n]) => `${escHtml(m)} (${n})`).join("; ")}</li>`).join("");
  if (env.OPS_EMAIL) {
    await sendEmail(env, env.OPS_EMAIL, `⚠ Caretaker breaker: turned off ${tripped.map(([t]) => t).join(", ")}`,
      `<p>The circuit breaker turned these fix types off for every customer:</p><ul>${body}</ul>
       <p>Add-ons stop applying them on their next poll (≤15 min). Turn back on with <code>POST /api/admin/policy</code> once fixed.</p>`).catch((e) => console.error("alert", e));
  }
  return { tripped: tripped.map(([t]) => t) };
}

// ---------- digest ----------
export async function subCounts(env) {
  const c = { active: 0, canceled: 0, care: 0, care_plus: 0, mrr: 0 };
  let cursor;
  do {
    const page = await env.REPORTS.list({ prefix: "sub:", cursor });
    for (const k of page.keys) {
      const m = k.metadata || JSON.parse((await env.REPORTS.get(k.name)) || "{}");
      if (m.status === "active" && m.comp) {
        c.comp = (c.comp || 0) + 1;   // free owner/test keys: not revenue
      } else if (m.status === "active") {
        c.active++;
        c[m.plan] = (c[m.plan] || 0) + 1;
        c.mrr += m.plan === "care_plus" ? 29 : 12;
      } else c.canceled++;
    }
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor);
  return c;
}

export async function digest(env, now = Date.now()) {
  const evts = await events(env, now - 86400000, now);
  const n = (k) => evts.filter((e) => e.k === k).length;
  const subs = await subCounts(env);
  const stats = fixStats(evts);
  const policy = await getPolicy(env);
  const fixRows = FIX_TYPES.map((t) => { const x = stats[t] || { tried: 0, ok: 0, failed: 0, changed: 0 }; return `<tr><td>${t}</td><td>${x.ok}</td><td>${x.failed}</td><td>${x.changed}</td></tr>`; }).join("");
  const attention = [];
  if (policy.paused) attention.push(`Fixes are PAUSED: ${escHtml(policy.reason || "")}`);
  if (policy.disabled_types.length) attention.push(`Turned off: ${policy.disabled_types.join(", ")}`);
  if (n("breaker")) attention.push(`Breaker tripped ${n("breaker")}x`);
  if (n("email_fail")) attention.push(`${n("email_fail")} emails failed to send (check Resend)`);
  if (n("report_fail")) attention.push(`${n("report_fail")} paid reports failed to write (check GEMINI_API_KEY / ANTHROPIC_API_KEY)`);
  const fellBack = evts.filter((e) => e.k === "report" && e.fallback).length;
  // AI spend: every report and agent step logs tokens and an estimated cost.
  const ai = evts.filter((e) => (e.k === "report" || e.k === "agent_step") && e.usage);
  const aiCost = ai.reduce((s, e) => s + (e.cost_usd || 0), 0);
  const aiTokens = ai.reduce((s, e) => s + (e.usage.in || 0) + (e.usage.out || 0), 0);
  if (String(env.AI_BILLING || "").toLowerCase() !== "on")
    attention.push("AI runs on a free tier (Google may use free-tier prompts). Turn on Gemini billing or add Anthropic credits, then set the AI_BILLING var to on");
  if (fellBack) attention.push(`${fellBack} reports needed the backup AI (the first choice failed; see Worker logs)`);
  // Release data: update-radar's Action publishes every ~12h, so >36h of silence means it's failing.
  const radar = JSON.parse((await env.REPORTS.get("radar:meta")) || "null");
  const radarAge = radar && radar.published ? Math.round((now - radar.published) / 3600000) : null;
  if (env.RADAR_REPO_ID && (radarAge === null || radarAge > 36))
    attention.push(radarAge === null ? "Release data has never been published (check update-radar's Release watch Action)"
      : `Release data is ${radarAge}h old (check update-radar's Release watch Action)`);
  const betaRows = evts.filter((e) => e.k === "beta").map((e) => `<li>${escHtml(e.email || "")}${e.note ? `: ${escHtml(e.note)}` : ""}</li>`).join("");
  if (n("report_capped")) attention.push(`${n("report_capped")} reports hit the daily cap (raise DAILY_REPORTS if this is real traffic)`);
  const vday = new Date(now - 86400000).toISOString().slice(0, 10);
  const vis = await visitTotals(env, vday).catch(() => ({}));
  const visRow = Object.keys(CHANNELS).filter((c) => vis[c]).map((c) =>
    `${CHANNELS[c]}: ${c === "site" ? "" : `${vis[c].visit || 0} visits, `}${vis[c].install || 0} install clicks${vis[c].beta ? `, ${vis[c].beta} beta` : ""}`).join(" · ");
  const html = `<div style="font-family:system-ui,sans-serif;line-height:1.5">
<h2 style="margin:0">Caretaker, last 24h</h2>
${attention.length ? `<p style="color:#b00"><b>Needs you:</b><br>${attention.join("<br>")}</p>` : "<p>Nothing needs you.</p>"}
<p><b>${subs.active}</b> active (${subs.care || 0} Caretaker, ${subs.care_plus || 0} Caretaker+) · ~$${subs.mrr}/mo · ${n("signup")} new · ${n("cancel")} canceled · ${n("checkin")} check-ins · ${n("recover")} key recoveries</p>
<table border="1" cellpadding="4" style="border-collapse:collapse"><tr><th>Fix</th><th>Applied</th><th>Failed</th><th>Entities changed</th></tr>${fixRows}</table>
<p>AI: ${ai.length} calls, ${Math.round(aiTokens / 1000)}k tokens, ~$${aiCost.toFixed(3)}${subs.comp ? ` · ${subs.comp} free owner key(s) not counted` : ""}</p>
<p><b>Launch:</b> ${n("check")} health checks run · ${n("report")} AI reports written${n("report_capped") ? ` · <b>${n("report_capped")} hit the daily report cap</b>` : ""} · ${n("beta")} beta requests${betaRows ? `</p><ul>${betaRows}</ul><p style="margin:0">` : ""}</p>
<p><b>Channels, ${vday}:</b> ${visRow || "no visits from bio links"}</p>
<p>Update Radar data: ${radar ? `${escHtml(radar.latest)}, published ${radarAge}h ago` : "built-in copy (not published yet)"}</p></div>`;
  const subject = `${attention.length ? "⚠ " : ""}Caretaker: ${n("check")} checks, ${n("beta")} beta requests, ${subs.active} active`;
  return { subject, html, attention, subs, stats, ai: { calls: ai.length, tokens: aiTokens, cost_usd: aiCost }, counts: { signup: n("signup"), cancel: n("cancel"), checkin: n("checkin") } };
}

export async function scheduled(env, ctx, now = Date.now()) {
  const out = { breaker: await runBreaker(env, ctx, now) };
  const hour = new Date(now).getUTCHours();
  if (env.OPS_EMAIL && hour === Number(env.DIGEST_HOUR_UTC ?? 13)) {
    const d = await digest(env, now);
    const { sendEmail } = await import("./caretaker.js");
    await sendEmail(env, env.OPS_EMAIL, d.subject, d.html).catch((e) => console.error("digest", e));
    out.digest = d.subject;
  }
  return out;
}

// ---------- pages ----------
export function escHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
export function shell(title, body) {
  return `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escHtml(title)}</title>
<style>body{font-family:system-ui,sans-serif;max-width:680px;margin:2rem auto;padding:0 1rem;line-height:1.6}input,button{font-size:1rem;padding:.6rem}
button{border:0;border-radius:8px;background:#0b6bcb;color:#fff;cursor:pointer}h2{margin-top:1.6rem}</style></head><body>${body}
<p style="margin-top:2rem"><small><a href="/">Home</a> · <a href="/terms">Terms</a> · <a href="/privacy">Privacy</a> · <a href="/key">Lost your key?</a></small></p></body></html>`;
}

export function termsPage(env) {
  const builds = env.BUILDS_EMAIL || "builds@spotty-connection.fun";
  return shell("Terms", `<h1>Terms of Service</h1><p><small>Last updated 2026-12-21</small></p>
<p>HA Health Check, Caretaker and Stack Check are operated by Dylan Zickus (Spotty Connection), Massachusetts, USA ("we"). You must be 18 or older to subscribe.</p>
<h2>What you get</h2><p>HA Health Check reports on your Home Assistant setup. Caretaker ($12/month) is software that looks over your setup every week and every hour for new problems, and plans fixes and safe updates for you to approve. Caretaker+ ($29/month) adds chat and custom builds (automations, scripts, dashboard views) made by the same software. Both are fully automated software services; neither includes work by a person. Hands-on help and custom projects by a person are quoted and billed separately.</p>
<h2>Changes only happen when you approve them</h2><p>Caretaker never changes your system on its own. It shows you a plan, and each step runs only after you approve it in the add-on (a setting, <code>auto_safe</code>, lets plans made only of backups and reloads run on their own). For Home Assistant, steps are limited to: making a backup, reloading an integration, changing entity settings (disable, hide, rename, area), removing entities that no longer exist and nothing uses, creating or editing automations, scripts and dashboard views (shown as a diff), and installing an update with a backup first. It refuses to disable or remove anything still in use. An AI model proposes the plans and can be wrong, so read each step before approving it. Every step is re-checked right before it runs and checked after; a step that fails its check is undone where possible and the plan stops. For Stack Check (Docker), they are limited to: restarting a container that is unhealthy or stopped with an error, retrying failed Immich jobs, re-running failed Jellyfin tasks, taking an *arr app's built-in backup, and, only if you turn it on, deleting unused images. Both re-check each fix right before it runs and skip anything that's no longer needed.</p>
<h2>Your responsibilities</h2><p>Keep your own backups. Read a fix before approving it. Anyone who can open your approval emails can approve fixes, so don't forward them. One subscription covers one Home Assistant installation and one Docker host.</p>
<h2>No warranty; limited liability</h2><p>The service is provided "as is", without warranties of any kind. To the extent the law allows, we are not liable for indirect or consequential damages, including lost data or device downtime, and our total liability is limited to what you paid in the 3 months before the claim.</p>
<h2>Billing and cancelling</h2><p>Billed monthly through Stripe. Cancel anytime from the "Manage subscription" link in any email${env.STRIPE_PORTAL_LINK ? ` or <a href="${escHtml(env.STRIPE_PORTAL_LINK)}">here</a>` : ""}; you keep access until the end of the paid month. No refunds for partial months, except where the law requires them.</p>
<h2>Changes and contact</h2><p>We may pause fixes for everyone at any time (for example, if a Home Assistant release changes something). We'll email you before changing these terms. These terms are governed by the laws of the Commonwealth of Massachusetts. Questions: <a href="mailto:${builds}">${builds}</a>.</p>`);
}

export function privacyPage(env) {
  return shell("Privacy", `<h1>Privacy</h1>
<p>The free check only reads your setup. It sends a <b>scrubbed summary</b>: counts, built-in integration names, versions and findings. Which custom integrations you have isn't part of it, only whether you have any (one can still be named in a finding if it has a problem). It never sends your access token, IP addresses, locations, names of people or anything from your camera or history. You can preview exactly what's sent in the add-on before anything leaves your network.</p>
<p><b>"Will an update break my setup?"</b> is worked out on your own machine. The add-on downloads one public list of release summaries, the same for everyone, when you open it and a few times a day for update alerts, and never says what you have. ESPHome files are read on your machine and never sent. <b>Known problems</b> works the same way, with one public list of bug reports. <b>Ideas for your setup</b> are worked out on your machine and nothing is sent unless you ask Caretaker to build one. We see your IP address and the add-on version, as with any web request.</p>
<p><b>Stack Check</b> (Docker) works the same way: your API keys stay in your own <code>.env</code>, and it sends counts, versions and findings only. Media titles, library names, indexers, download clients, file paths, hostnames and usernames are dropped before anything is sent.</p>
<p><b>Caretaker's agent</b> sends the AI what it reads while investigating (entity ids, states, settings, log lines, automation configs, and the names of your integrations and waiting updates, including custom ones), with people's names, IPs, emails, MACs and URLs replaced by placeholders like <code>&lt;person1&gt;</code> first; the table that maps placeholders back stays in the add-on. Secrets are dropped. We don't store these conversations, only counts and costs. <b>Alert emails</b> say what kind of problem happened, never which device.</p>
<p><b>AI providers:</b> reports and the agent use Google's Gemini API, with Anthropic's API as the backup. ${String(env.AI_BILLING || "").toLowerCase() === "on" ? "We use their paid APIs, which don't use what's sent to train models." : "While we're on Gemini's free tier, Google may use what's sent to improve its products, and its reviewers may read it. That's why everything is scrubbed first."}</p>
<p><b>What we keep:</b> your email and subscription status (for as long as you subscribe), check results and fix outcomes (60 days), and Stripe's billing records. If you ask for a beta key, we keep that email and your note until the beta ends, only to reply to you. We don't sell data. <b>On this website</b> we count how many people arrive from each of our social channels and click install, as daily totals. The channel comes from the link, the referring site or the app you opened it in. No cookies, and nothing about you is stored for this. Emails are sent through Resend; payments go through Stripe.</p>
<p><b>Delete your data:</b> cancel and email ${escHtml(env.BUILDS_EMAIL || "builds@spotty-connection.fun")}; we delete it within 30 days.</p>`);
}

export function keyPage(msg = "") {
  return shell("Lost your key", `<h1>Lost your Caretaker key?</h1>
<p>Enter the email you subscribed with. We'll send a new key, and the old one stops working.</p>
<form method="post" action="/key"><input name="email" type="email" required placeholder="you@example.com" autocomplete="email"> <button>Send new key</button></form>
${msg ? `<p><b>${escHtml(msg)}</b></p>` : ""}`);
}
