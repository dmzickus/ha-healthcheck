// HA Health Check backend (Cloudflare Worker).
// Receives findings only (never tokens or raw state), shows a free summary,
// and writes the full report with Claude once paid (or in FREE_MODE).
//
// Bindings: KV namespace REPORTS
// Secrets:  ANTHROPIC_API_KEY, STRIPE_WEBHOOK_SECRET, RESEND_API_KEY, ADMIN_TOKEN
// Vars:     STRIPE_PAYMENT_LINK, MODEL, FREE_MODE ("1" = skip payment, for beta),
//           STRIPE_LINK_CARE, STRIPE_LINK_CARE_PLUS, EMAIL_FROM, BUILDS_EMAIL
// Caretaker (subscriptions + approvals) lives in caretaker.js.

import { route as caretakerRoute, stripeEvent, PLANS } from "./caretaker.js";
import { scheduled as opsScheduled } from "./ops.js";

import { verdicts, renderRadar } from "./radar.js";

const TTL = 60 * 60 * 24 * 30; // keep reports 30 days
const MAX_BODY = 256 * 1024;
const SEV = { critical: 0, high: 1, medium: 2, low: 3 };

export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(opsScheduled(env, ctx, controller.scheduledTime || Date.now()));
  },
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    try {
      if (req.method === "GET" && url.pathname === "/") return html(landing(env));
      const care = await caretakerRoute(req, env, ctx, url);
      if (care) return care;
      if (req.method === "POST" && url.pathname === "/api/submit") return await submit(req, env, ctx, url);
      if (req.method === "POST" && url.pathname === "/api/stripe-webhook") return await webhook(req, env, ctx, url);
      const m = url.pathname.match(/^\/r\/([0-9a-f-]{36})$/);
      if (req.method === "GET" && m) return await view(m[1], env);
      return new Response("Not found", { status: 404 });
    } catch (e) {
      console.error(e);
      return json({ error: "Server error" }, 500);
    }
  },
};

// ---------- submit ----------
async function submit(req, env, ctx, url) {
  const ip = req.headers.get("CF-Connecting-IP") || "unknown";
  const rlKey = `rl:${ip}:${new Date().toISOString().slice(0, 13)}`;
  const count = parseInt((await env.REPORTS.get(rlKey)) || "0", 10);
  if (count >= 10) return json({ error: "Too many checks this hour, try again later." }, 429);
  ctx.waitUntil(env.REPORTS.put(rlKey, String(count + 1), { expirationTtl: 3700 }));

  const text = await req.text();
  if (text.length > MAX_BODY) return json({ error: "Payload too large" }, 413);
  let body;
  try { body = JSON.parse(text); } catch { return json({ error: "Invalid JSON" }, 400); }
  const a = validate(body);
  if (!a) return json({ error: "Unrecognised payload" }, 400);

  const id = crypto.randomUUID();
  const rec = { analysis: a, update_radar: radarSection(body.update_radar), created: Date.now(), paid: env.FREE_MODE === "1", report: null };
  await env.REPORTS.put(`r:${id}`, JSON.stringify(rec), { expirationTtl: TTL });
  if (rec.paid) ctx.waitUntil(generate(id, env));

  return json({
    id,
    url: `${url.origin}/r/${id}`,
    summary: summary(a),
    checkout: rec.paid ? null : checkoutUrl(env, id),
  });
}

// Update Radar section: anonymous facts + config-check findings. Keep only known
// keys with bounded sizes; drop it entirely if it isn't the expected shape.
const FACT_KEYS = ["ha_version", "integrations", "install_type", "country", "entity_counts", "device_classes",
  "multi_output_devices", "custom_integrations", "non_admin_users", "apps", "yaml_config"];

export function radarSection(ur) {
  if (!ur || typeof ur !== "object" || typeof ur.facts !== "object" || !ur.facts) return null;
  const s = (v, n = 80) => String(v).slice(0, n);
  const list = (v) => (Array.isArray(v) ? v.slice(0, 300).map((x) => s(x)) : null);
  const facts = {};
  for (const k of FACT_KEYS) {
    const v = ur.facts[k];
    if (v === null || v === undefined) facts[k] = null;
    else if (typeof v === "boolean") facts[k] = v;
    else if (Array.isArray(v)) facts[k] = list(v);
    else if (k === "entity_counts" && typeof v === "object")
      facts[k] = Object.fromEntries(Object.entries(v).slice(0, 200).map(([d, n]) => [s(d, 60), +n || 0]));
    else facts[k] = s(v, 40);
  }
  let checks = null;
  if (ur.config_checks && typeof ur.config_checks === "object") {
    checks = {};
    for (const [key, fs] of Object.entries(ur.config_checks).slice(0, 100)) {
      if (!Array.isArray(fs)) continue;
      checks[s(key, 120)] = fs.slice(0, 50).map((f) => ({
        file: s(f?.file ?? "", 120), line: Number.isInteger(f?.line) ? f.line : null, detail: s(f?.detail ?? "", 300),
      }));
    }
  }
  return { facts, config_checks: checks };
}

export function validate(body) {
  if (!body || body.schema !== 1 || typeof body.analysis !== "object") return null;
  const a = body.analysis;
  if (typeof a.score !== "number" || !Array.isArray(a.findings) || a.findings.length > 200) return null;
  const str = (v, n) => String(v ?? "").slice(0, n);
  return {
    version: str(a.version, 20),
    score: Math.max(0, Math.min(100, Math.round(a.score))),
    entity_count: +a.entity_count || 0,
    unavailable_count: +a.unavailable_count || 0,
    integration_count: +a.integration_count || 0,
    automation_count: +a.automation_count || 0,
    findings: a.findings
      .filter((f) => f && SEV[f.severity] !== undefined)
      .map((f) => ({ severity: f.severity, title: str(f.title, 200), detail: str(f.detail, 600), fix: str(f.fix, 600), area: str(f.area, 40) }))
      .sort((x, y) => SEV[x.severity] - SEV[y.severity]),
  };
}

export function summary(a) {
  const counts = { critical: 0, high: 0, medium: 0, low: 0 };
  a.findings.forEach((f) => counts[f.severity]++);
  return { score: a.score, counts, top: a.findings.slice(0, 3).map((f) => ({ severity: f.severity, title: f.title })) };
}

function checkoutUrl(env, id) {
  if (!env.STRIPE_PAYMENT_LINK) return null;
  return `${env.STRIPE_PAYMENT_LINK}?client_reference_id=${id}`;
}

// ---------- Stripe ----------
async function webhook(req, env, ctx, url) {
  const raw = await req.text();
  if (!(await verifyStripe(raw, req.headers.get("Stripe-Signature"), env.STRIPE_WEBHOOK_SECRET))) {
    return new Response("Bad signature", { status: 400 });
  }
  const evt = JSON.parse(raw);
  if (await stripeEvent(evt, env, ctx, url.origin)) return json({ received: true });
  if (evt.type === "checkout.session.completed") {
    const id = evt.data?.object?.client_reference_id;
    const key = `r:${id}`;
    const rec = id && JSON.parse((await env.REPORTS.get(key)) || "null");
    if (rec && !rec.paid) {
      rec.paid = true;
      rec.paid_at = Date.now();
      await env.REPORTS.put(key, JSON.stringify(rec), { expirationTtl: TTL });
      ctx.waitUntil(generate(id, env));
    }
  }
  return json({ received: true });
}

export async function verifyStripe(payload, header, secret, now = Date.now()) {
  if (!header || !secret) return false;
  const parts = Object.fromEntries(header.split(",").map((p) => p.split("=")));
  const t = parseInt(parts.t, 10);
  if (!t || Math.abs(now / 1000 - t) > 300) return false;
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${t}.${payload}`));
  const hex = [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
  const given = header.split(",").filter((p) => p.startsWith("v1=")).map((p) => p.slice(3));
  return given.some((g) => timingSafeEqual(g, hex));
}

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

// ---------- report generation ----------
const PROMPT = `You are a senior Home Assistant consultant writing a paid health report.
Below are machine-generated findings (JSON) about the customer's installation. Write a clear Markdown report:
1. A 2-3 sentence summary with the score and the single most important thing to do.
2. "Fix first" (critical/high), "Worth fixing" (medium), "Housekeeping" (low): for each, what's wrong, why it matters,
   and exact steps in the current Home Assistant UI. Group related findings.
3. "What's in good shape": only things the data supports.
Be specific and practical. Never invent problems that aren't in the findings. No filler.

FINDINGS:
`;

export async function generate(id, env, fetchImpl = fetch) {
  const key = `r:${id}`;
  const rec = JSON.parse((await env.REPORTS.get(key)) || "null");
  if (!rec || rec.report) return;
  const res = await fetchImpl("https://api.anthropic.com/v1/messages", {
    method: "POST",
    headers: { "x-api-key": env.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json" },
    body: JSON.stringify({
      model: env.MODEL || "claude-sonnet-5-5",
      max_tokens: 4000,
      messages: [{ role: "user", content: PROMPT + JSON.stringify(rec.analysis) }],
    }),
  });
  if (!res.ok) {
    rec.error = `Report generation failed (${res.status}). We'll retry when you reload.`;
  } else {
    const data = await res.json();
    rec.report = data.content.filter((b) => b.type === "text").map((b) => b.text).join("");
    delete rec.error;
  }
  await env.REPORTS.put(key, JSON.stringify(rec), { expirationTtl: TTL });
}

// ---------- pages ----------
// Public release bundle from update-radar (release notes only), cached in KV for 6 hours.
export async function radarBundle(env, fetchImpl = fetch) {
  if (!env.RADAR_BUNDLE_URL) return null;
  const cached = await env.REPORTS.get("radar:bundle");
  if (cached) return JSON.parse(cached);
  try {
    const res = await fetchImpl(env.RADAR_BUNDLE_URL);
    if (!res.ok) return null;
    const b = await res.json();
    await env.REPORTS.put("radar:bundle", JSON.stringify(b), { expirationTtl: 6 * 3600 });
    return b;
  } catch { return null; }
}

async function view(id, env) {
  const rec = JSON.parse((await env.REPORTS.get(`r:${id}`)) || "null");
  if (!rec) return html(page("Not found", "<p>This report doesn't exist or has expired.</p>"), 404);
  const s = summary(rec.analysis);
  // Free part of every report: is it safe to update? (code-only verdicts, no AI)
  const radar = rec.update_radar ? renderRadar(verdicts(rec.update_radar, await radarBundle(env)), esc) : "";
  const head = `<h1>Score ${s.score}/100</h1>
    <p>${s.counts.critical + s.counts.high} to fix first · ${s.counts.medium} worth fixing · ${s.counts.low} housekeeping</p>${radar}`;
  if (rec.report) return html(page("Your Health Report", head + `<article>${markdown(rec.report)}</article>`));
  const top = `<h2>Top issues</h2><ul>${s.top.map((t) => `<li><b>${esc(t.severity)}</b> · ${esc(t.title)}</li>`).join("")}</ul>`;
  if (rec.paid) {
    if (rec.error) { await generate(id, env); }
    return html(page("Writing your report…", head + top + `<p>Writing your full report, usually under a minute. This page refreshes on its own.</p>`, true));
  }
  const pay = checkoutUrl(env, id);
  const cta = pay ? `<p><a class="btn" href="${esc(pay)}">Get the full report with step-by-step fixes</a></p>` : `<p>Payments aren't set up yet.</p>`;
  return html(page("Your Health Check", head + top + cta));
}

function landing(env = {}) {
  const builds = env.BUILDS_EMAIL || "builds@spotty-connection.fun";
  const buy = (link, label) => link ? `<a class="btn" href="${esc(link)}">${label}</a>` : `<small>Opening soon</small>`;
  const pricing = `<h2 id="pricing">Plans</h2>
  <div class="plans">
  <div class="plan"><h3>Health Check</h3><p class="price">One-time</p><p>Full report with step-by-step fixes.</p><small>Install the add-on and run a check.</small></div>
  <div class="plan"><h3>${PLANS.care.name}</h3><p class="price">$${PLANS.care.price}/mo</p><p>Weekly check by email. One-tap fixes: backups, stuck integrations, leftover and dead entities. Nothing changes until you approve it.</p>${buy(env.STRIPE_LINK_CARE, "Subscribe")}</div>
  <div class="plan"><h3>${PLANS.care_plus.name}</h3><p class="price">$${PLANS.care_plus.price}/mo</p><p>Everything in Caretaker, plus one human fix a month for the things buttons can't fix.</p>${buy(env.STRIPE_LINK_CARE_PLUS, "Subscribe")}</div>
  </div>
  <p><b>Custom builds</b> (new automations, dashboards, ESP32 devices): email <a href="mailto:${builds}">${builds}</a> for a quote.</p>
  <p><small>${env.STRIPE_PORTAL_LINK ? `<a href="${esc(env.STRIPE_PORTAL_LINK)}">Manage subscription</a> · ` : ""}<a href="/key">Lost your key?</a> · <a href="/terms">Terms</a> · <a href="/privacy">Privacy</a></small></p>`;
  return landingBase().replace("<!--pricing-->", pricing);
}

function landingBase() {
  return page("HA Health Check", `
  <h1>Find what's broken in your Home Assistant.</h1>
  <p>A read-only check that finds failing integrations, dead devices, broken automations, log spam and risky backups,
  then explains exactly how to fix each one.</p>
  <h2>Your token never leaves your house</h2>
  <ul><li>The check runs <b>inside your network</b> as an add-on. Home Assistant grants it access, so there's no token to create or paste.</li>
  <li>You see <b>exactly what will be sent</b> before anything leaves, and secrets, IPs, emails and locations are stripped first.</li>
  <li>The collector is <a href="https://github.com/dmzickus/ha-healthcheck">open source</a>. Read it before you run it.</li></ul>
  <h2>How it works</h2><ol><li>Add the repository and install the add-on.</li><li>Run the check and review the preview.</li>
  <li>Get a free score and top issues. Unlock the full report with fixes.</li></ol><!--pricing-->`);
}

function page(title, body, refresh = false) {
  return `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
${refresh ? '<meta http-equiv="refresh" content="10">' : ""}<title>${esc(title)}</title><style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.6;color:#1d1d1f}
a.btn{display:inline-block;background:#0b6bcb;color:#fff;padding:.7rem 1.2rem;border-radius:8px;text-decoration:none}
code{background:#f5f5f7;padding:0 .3rem;border-radius:4px}h3{margin-bottom:.2rem}
.plans{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:1rem}.plan{border:1px solid #ddd;border-radius:10px;padding:1rem}
.price{font-size:1.4rem;font-weight:600;margin:.2rem 0}
</style></head><body>${body}</body></html>`;
}

export function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

// Minimal, safe Markdown: escape first, then format.
export function markdown(md) {
  const inline = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
  const out = [];
  let list = null;
  const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
  for (const line of md.split("\n")) {
    let m;
    if ((m = line.match(/^(#{1,4})\s+(.*)/))) { close(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); }
    else if ((m = line.match(/^\s*[-*]\s+(.*)/))) { if (list !== "ul") { close(); out.push("<ul>"); list = "ul"; } out.push(`<li>${inline(m[1])}</li>`); }
    else if ((m = line.match(/^\s*\d+\.\s+(.*)/))) { if (list !== "ol") { close(); out.push("<ol>"); list = "ol"; } out.push(`<li>${inline(m[1])}</li>`); }
    else if (/^-{3,}$/.test(line.trim())) { close(); out.push("<hr>"); }
    else if (line.trim() === "") { close(); }
    else { close(); out.push(`<p>${inline(line)}</p>`); }
  }
  close();
  return out.join("\n");
}

const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });
const html = (s, status = 200) => new Response(s, { status, headers: { "content-type": "text/html; charset=utf-8" } });
