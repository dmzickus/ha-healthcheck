// HA Health Check backend (Cloudflare Worker).
// Receives findings only (never tokens or raw state), shows a free summary,
// and writes the full report with Gemini or Claude (writer.js) once paid (or in FREE_MODE).
//
// Bindings: KV namespace REPORTS
// Secrets:  GEMINI_API_KEY and/or ANTHROPIC_API_KEY, STRIPE_WEBHOOK_SECRET, RESEND_API_KEY, ADMIN_TOKEN
// Vars:     STRIPE_PAYMENT_LINK, REPORT_MODEL ("gemini" = Gemini first), GEMINI_MODEL, MODEL (Claude),
//           FREE_MODE ("1" = skip payment, for beta),
//           STRIPE_LINK_CARE, STRIPE_LINK_CARE_PLUS, EMAIL_FROM, BUILDS_EMAIL,
//           RADAR_REPO_ID, RADAR_OWNER_ID, RADAR_OIDC_AUD (update-radar publishes release data, see publish.js)
// Caretaker (subscriptions + approvals) lives in caretaker.js.

import { route as caretakerRoute, stripeEvent, PLANS } from "./caretaker.js";
import { scheduled as opsScheduled, event } from "./ops.js";
import { publishBundle, publishProjects, projectsJson, publishBugs, bugsJson, validateBundle, vcmp } from "./publish.js";
import { writeReport } from "./writer.js";
import { betaOpen, betaForm, betaRequest } from "./beta.js";
import { step as agentStep, notify as agentNotify } from "./agent.js";

import { visitRoute, homeChannel, count } from "./visits.js";
import { verdicts, renderRadar, updatesPage } from "./radar.js";
// Built-in copy of update-radar's site/radar-bundle.json (release-note data only); KV or URL copies win.
import BUILTIN_BUNDLE from "./radar-bundle.js";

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
      if (req.method === "GET" && url.pathname === "/") return html(landing(env, homeChannel(req, env, ctx, url)));
      const vis = visitRoute(req, env, ctx, url, INSTALL_URL);
      if (vis) return vis;
      if (req.method === "POST" && url.pathname === "/api/agent/step") return await agentStep(req, env, ctx);
      if (req.method === "POST" && url.pathname === "/api/agent/notify") return await agentNotify(req, env, ctx);
      const care = await caretakerRoute(req, env, ctx, url);
      if (care) return care;
      if (req.method === "POST" && url.pathname === "/api/beta") return await betaRequest(req, env, ctx, page, esc, count);
      if (req.method === "POST" && url.pathname === "/api/submit") return await submit(req, env, ctx, url);
      if (req.method === "POST" && url.pathname === "/api/stripe-webhook") return await webhook(req, env, ctx, url);
      if (url.pathname === "/api/radar/bundle") {
        if (req.method === "POST") return await publishBundle(req, env);
        if (req.method === "GET") return await bundleJson(env);
      }
      if (url.pathname === "/api/radar/bugs") {
        if (req.method === "POST") return await publishBugs(req, env);
        if (req.method === "GET") return await bugsJson(env);
      }
      if (url.pathname === "/api/radar/projects") {
        if (req.method === "POST") return await publishProjects(req, env);
        if (req.method === "GET") return await projectsJson(env);
      }
      if (req.method === "GET" && url.pathname === "/robots.txt") return text(ROBOTS);
      if (req.method === "GET" && url.pathname === "/sitemap.xml") return await sitemap(env);
      const up = url.pathname.match(/^\/updates(?:\/(\d{4}\.\d{1,2}))?\/?$/);
      if (req.method === "GET" && up) {
        const pg = updatesPage(await radarBundle(env), up[1], esc);
        if (!pg) return new Response("Not found", { status: 404 });
        const head = `<meta name="description" content="${esc(pg.description)}"><link rel="canonical" href="${SITE}/updates/${esc(pg.version)}">`;
        return html(page(pg.title, pg.body, false, head));
      }
      const m = url.pathname.match(/^\/r\/([0-9a-f-]{36})$/);
      if (req.method === "GET" && m) {
        const res = await view(m[1], env);
        res.headers.set("x-robots-tag", "noindex");   // reports are private; keep them out of search
        return res;
      }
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
  const rec = a.kind === "stack"
    ? { analysis: a, stack_radar: stackRadar(body.stack_radar), created: Date.now(), paid: env.FREE_MODE === "1", report: null }
    : { analysis: a, update_radar: radarSection(body.update_radar), created: Date.now(), paid: env.FREE_MODE === "1", report: null };
  await env.REPORTS.put(`r:${id}`, JSON.stringify(rec), { expirationTtl: TTL });
  ctx.waitUntil(event(env, "check", { kind: a.kind === "stack" ? "stack" : "ha", score: Math.round(a.score) }).catch(() => {}));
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
  if (!body || body.schema !== 1 || !body.analysis || typeof body.analysis !== "object") return null;
  const a = body.analysis;
  if (typeof a.score !== "number" || !Array.isArray(a.findings) || a.findings.length > 200) return null;
  const str = (v, n) => String(v ?? "").slice(0, n);
  const findings = a.findings
    .filter((f) => f && SEV[f.severity] !== undefined)
    .map((f) => ({ severity: f.severity, title: str(f.title, 200), detail: str(f.detail, 600), fix: str(f.fix, 600), area: str(f.area, 40) }))
    .sort((x, y) => SEV[x.severity] - SEV[y.severity]);
  const score = Math.max(0, Math.min(100, Math.round(a.score)));
  if (body.kind === "stack") {
    const services = {};
    if (a.services && typeof a.services === "object")
      for (const [k, v] of Object.entries(a.services).slice(0, 20)) if (RADAR_APPS.has(k)) services[k] = str(v, 40);
    return {
      kind: "stack", score, findings, services, docker_version: str(a.docker_version, 20),
      container_count: +a.container_count || 0, running_count: +a.running_count || 0, unhealthy_count: +a.unhealthy_count || 0,
    };
  }
  return {
    version: str(a.version, 20),
    score,
    entity_count: +a.entity_count || 0,
    unavailable_count: +a.unavailable_count || 0,
    integration_count: +a.integration_count || 0,
    automation_count: +a.automation_count || 0,
    findings,
  };
}

// Stack Radar: public release-note facts per known app. Bounded, known keys only.
export const RADAR_APPS = new Set(["immich", "jellyfin", "sonarr", "radarr", "lidarr", "prowlarr", "readarr"]);
const VERDICTS = new Set(["current", "behind", "read_first", "unknown"]);
export function stackRadar(sr) {
  if (!sr || typeof sr !== "object" || Array.isArray(sr)) return null;
  const s = (v, n) => String(v ?? "").slice(0, n);
  const out = {};
  for (const [app, r] of Object.entries(sr).slice(0, 10)) {
    if (!RADAR_APPS.has(app) || !r || typeof r !== "object" || !VERDICTS.has(r.verdict)) continue;
    const notes = {};
    if (r.notes && typeof r.notes === "object")
      for (const [v, ns] of Object.entries(r.notes).slice(0, 6)) if (Array.isArray(ns)) notes[s(v, 40)] = ns.slice(0, 5).map((n) => s(n, 240));
    out[app] = {
      verdict: r.verdict, running: s(r.running, 40), latest: s(r.latest, 40), behind: Number.isInteger(r.behind) ? r.behind : 0,
      breaking_in: Array.isArray(r.breaking_in) ? r.breaking_in.slice(0, 10).map((v) => s(v, 40)) : [],
      notes, url: typeof r.url === "string" && r.url.startsWith("https://github.com/") ? s(r.url, 120) : null,
    };
  }
  return out;
}

function stackRadarHtml(sr) {
  if (!sr || !Object.keys(sr).length) return "";
  const rows = Object.entries(sr).map(([app, r]) => {
    const link = (t) => (r.url ? `<a href="${esc(r.url)}">${t}</a>` : t);
    if (r.verdict === "current") return `<li><b>${esc(app)}</b> ${esc(r.running)}: up to date</li>`;
    if (r.verdict === "behind") return `<li><b>${esc(app)}</b> ${esc(r.running)} → ${link(esc(r.latest))}: ${r.behind} behind, safe to pull</li>`;
    if (r.verdict === "read_first") {
      const notes = Object.entries(r.notes).map(([v, ns]) => `<li>${esc(v)}<ul>${ns.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></li>`).join("");
      return `<li><b>${esc(app)}</b> ${esc(r.running)} → ${link(esc(r.latest))}: <b>read first</b><ul>${notes}</ul></li>`;
    }
    return `<li><b>${esc(app)}</b> ${esc(r.running)}: couldn't check releases</li>`;
  }).join("");
  return `<h2>Stack Radar: safe to update?</h2><ul>${rows}</ul>`;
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
const PROMPT = `You are a senior Home Assistant consultant writing a health report for a busy owner.
Below are machine-generated findings (JSON) about their installation. Write a clear Markdown report:
1. A 2-3 sentence summary with the score (always written as N/100; the score is out of 100).
2. "## Your top 3 fixes": the three changes that matter most, ranked by impact on a working home (broken
   automations, failing integrations, missing backups first; cosmetic things never). For each: what's wrong
   in one sentence, why it matters, and numbered steps in the current Home Assistant UI. If there are fewer
   than three real problems, list fewer.
3. "## Everything else": the remaining findings, grouped, one line each with the fix.
4. "## In good shape": only what the data supports.
Don't just repeat what Home Assistant's own repairs list or integration health dialog already say: explain
the cause and the order to fix things. Never invent problems that aren't in the findings. No filler.

FINDINGS:
`;

const STACK_PROMPT = `You are a senior self-hosting consultant writing a paid health report for someone's Docker host
(Immich, Jellyfin, the *arr apps and friends). Below are machine-generated findings and "Stack Radar" release facts (JSON).
Write a clear Markdown report:
1. A 2-3 sentence summary with the score (always written as N/100; the score is out of 100) and the single most important thing to do.
2. "Fix first" (critical/high), "Worth fixing" (medium), "Housekeeping" (low): what's wrong, why it matters, and exact steps
   (docker compose snippets or the app's current UI path). Group related findings.
3. "Updating safely": for each app in Stack Radar that's behind, say whether to pull now or what to read first, using only the notes given.
4. "What's in good shape": only things the data supports.
Be specific and practical. Never invent problems or release notes that aren't in the data. Never ask for or mention media titles,
indexers or trackers. No filler.

DATA:
`;

const MAX_TRIES = 3, RETRY_GAP_MS = 5 * 60 * 1000;
const dailyReports = (env) => Number(env.DAILY_REPORTS) || 150;   // free AI reports per day, everyone combined

export async function generate(id, env, fetchImpl = fetch) {
  const key = `r:${id}`;
  const rec = JSON.parse((await env.REPORTS.get(key)) || "null");
  if (!rec || rec.report) return;
  // Retries: at most 3 tries per report, and not more than once every 5 minutes (the page auto-refreshes).
  const now = Date.now();
  if ((rec.tries || 0) >= MAX_TRIES || (rec.last_try && now - rec.last_try < RETRY_GAP_MS)) return;
  // Global daily budget for AI reports, whoever asks (many IPs can't drain the model quota).
  const day = new Date(now).toISOString().slice(0, 10);
  const used = Number(await env.REPORTS.get(`gen:${day}`)) || 0;
  if (used >= dailyReports(env)) {
    rec.error = "Too many reports today. Your score and top issues are above; the full write-up will be ready tomorrow (reload then).";
    rec.last_try = now;
    await env.REPORTS.put(key, JSON.stringify(rec), { expirationTtl: TTL });
    await event(env, "report_capped");
    return;
  }
  await env.REPORTS.put(`gen:${day}`, String(used + 1), { expirationTtl: 3 * 86400 });
  rec.tries = (rec.tries || 0) + 1;
  rec.last_try = now;
  const prompt = rec.analysis.kind === "stack"
    ? STACK_PROMPT + JSON.stringify({ findings: rec.analysis, stack_radar: rec.stack_radar })
    : PROMPT + JSON.stringify(rec.analysis);
  try {
    const out = await writeReport(prompt, env, fetchImpl);   // Gemini or Claude, each the other's backup
    // Models sometimes invent a denominator ("45/105"); the score is always out of 100.
    rec.report = out.text.replace(new RegExp(`\\b${Math.round(rec.analysis.score)}\\s*/\\s*\\d{2,3}\\b`, "g"), `${Math.round(rec.analysis.score)}/100`);
    rec.report_by = out.by;
    delete rec.error;
    if (out.errors.length) console.warn(`report ${id}: written by ${out.by} after ${out.errors.join(" | ")}`);
    await event(env, "report", { by: out.by, usage: out.usage, cost_usd: out.cost_usd, fallback: out.errors.length > 0 });
  } catch (e) {
    console.error(`report ${id} failed: ${e.message}`);
    rec.error = rec.tries >= MAX_TRIES ? "The full write-up couldn't be written. Your score and top issues above are complete; run a new check later." : "Report generation failed. It will retry in a few minutes.";
    await event(env, "report_fail");
  }
  await env.REPORTS.put(key, JSON.stringify(rec), { expirationTtl: TTL });
}

// ---------- pages ----------
// Public release bundle from update-radar (release notes only).
// KV key radar:bundle holds it: published by update-radar's Action after every run (publish.js, no TTL),
// or cached for 6 hours from RADAR_BUNDLE_URL. Falls back to the built-in copy.
export async function radarBundle(env, fetchImpl = fetch, builtin = BUILTIN_BUNDLE) {
  const cached = await env.REPORTS.get("radar:bundle");
  if (cached) return JSON.parse(cached);
  if (!env.RADAR_BUNDLE_URL) return builtin || null;
  try {
    const res = await fetchImpl(env.RADAR_BUNDLE_URL);
    if (!res.ok) return builtin || null;
    const b = validateBundle(await res.json());
    if (!b) return builtin || null;
    await env.REPORTS.put("radar:bundle", JSON.stringify(b), { expirationTtl: 6 * 3600 });
    return b;
  } catch { return builtin || null; }
}

// GET /api/radar/bundle: the public release data (no customer data). The add-on's release alerts read
// this and match it on the customer's own machine. caretaker_open tells it whether to mention Caretaker.
async function bundleJson(env) {
  const b = await radarBundle(env);
  if (!b) return json({ error: "No release data yet" }, 404);
  return new Response(JSON.stringify({ ...b, caretaker_open: !!env.STRIPE_LINK_CARE }), {
    headers: { "content-type": "application/json", "cache-control": "public, max-age=900" },
  });
}

const SITE = "https://check.spotty-connection.fun";
const ROBOTS = `User-agent: *\nDisallow: /r/\nDisallow: /api/\nDisallow: /key\nDisallow: /go/\nSitemap: ${SITE}/sitemap.xml\n`;

async function sitemap(env) {
  const b = await radarBundle(env);
  const versions = b && b.versions ? Object.keys(b.versions).sort(vcmp).reverse() : [];
  const urls = ["/", ...versions.map((v) => `/updates/${v}`), "/terms", "/privacy"];
  const body = `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n` +
    urls.map((u) => `<url><loc>${esc(SITE + u)}</loc></url>`).join("\n") + "\n</urlset>\n";
  return new Response(body, { headers: { "content-type": "application/xml; charset=utf-8" } });
}

// One-click install: adds the repository and opens the add-on page in the visitor's own Home Assistant.
// The slug prefix is sha1(repository URL)[:8], the same for every install.
const REPO_URL = "https://github.com/dmzickus/ha-healthcheck";
const INSTALL_URL = `https://my.home-assistant.io/redirect/supervisor_addon/?addon=991a8bc5_ha_healthcheck&repository_url=${encodeURIComponent(REPO_URL)}`;

async function view(id, env) {
  const rec = JSON.parse((await env.REPORTS.get(`r:${id}`)) || "null");
  if (!rec) return html(page("Not found", "<p>This report doesn't exist or has expired.</p>"), 404);
  const s = summary(rec.analysis);
  // Free part of every report: is it safe to update? (code-only verdicts, no AI)
  const stack = rec.analysis.kind === "stack";
  const radar = stack ? stackRadarHtml(rec.stack_radar)
    : rec.update_radar ? renderRadar(verdicts(rec.update_radar, await radarBundle(env)), esc) : "";
  const head = `<h1>${stack ? "Stack score" : "Score"} ${s.score}/100</h1>
    <p>${s.counts.critical + s.counts.high} to fix first · ${s.counts.medium} worth fixing · ${s.counts.low} housekeeping</p>${radar}`;
  if (rec.report) return html(page(stack ? "Your Stack Report" : "Your Health Report", head + `<article>${markdown(rec.report)}</article>`));
  const top = `<h2>Top issues</h2><ul>${s.top.map((t) => `<li><b>${esc(t.severity)}</b> · ${esc(t.title)}</li>`).join("")}</ul>`;
  if (rec.paid) {
    if (rec.error) {
      await generate(id, env);
      const r2 = JSON.parse((await env.REPORTS.get(`r:${id}`)) || "null") || rec;
      if (r2.report) return html(page(stack ? "Your Stack Report" : "Your Health Report", head + `<article>${markdown(r2.report)}</article>`));
      if (r2.error) return html(page(stack ? "Your Stack Check" : "Your Health Check", head + top + `<p>${esc(r2.error)}</p>`));
    }
    return html(page("Writing your report…", head + top + `<p>Writing your full report, usually under a minute. This page refreshes on its own.</p>`, true));
  }
  const pay = checkoutUrl(env, id);
  const cta = pay ? `<p><a class="btn" href="${esc(pay)}">Get the full report with step-by-step fixes</a></p>` : `<p>Payments aren't set up yet.</p>`;
  return html(page(stack ? "Your Stack Check" : "Your Health Check", head + top + cta));
}

function landing(env = {}, from = null) {
  const builds = env.BUILDS_EMAIL || "builds@spotty-connection.fun";
  const beta = betaOpen(env);
  const buy = (link, label) => link ? `<a class="btn" href="${esc(link)}">${label}</a>` : `<small><a href="#beta">Free during the beta</a></small>`;
  const price = (n) => beta ? `<p class="price">Free beta</p><small>$${n}/mo after the beta</small>` : `<p class="price">$${n}/mo</p>`;
  const pricing = `<h2 id="pricing">Plans</h2>
  <div class="plans">
  <div class="plan"><h3>Health Check</h3><p class="price">Free</p><p>Score, your top 3 fixes with step-by-step instructions, and Update Radar: release alerts for Home Assistant, plus Safe, Read this first or Wait for every update waiting: apps, custom integrations, cards, ESPHome and device firmware.</p><small>Install the add-on and run a check.</small></div>
  <div class="plan" id="caretaker"><h3>${PLANS.care.name}</h3>${price(PLANS.care.price)}<p>Weekly look-over and hourly problem alerts. Plans fixes and safe updates (Update Radar, backup first, health check after) that you approve. Every change is checked and undone if it doesn't work.</p>${buy(env.STRIPE_LINK_CARE, "Subscribe")}</div>
  <div class="plan"><h3>${PLANS.care_plus.name}</h3>${price(PLANS.care_plus.price)}<p>Everything in Caretaker, plus chat: ask why something happens, or have it build automations, scripts and dashboard views, shown as a diff before anything changes.</p>${buy(env.STRIPE_LINK_CARE_PLUS, "Subscribe")}</div>
  </div>
  ${beta ? `<h3 id="beta">Try Caretaker free during the beta</h3><p>Caretaker and Caretaker+ are free while I test them with a small group. Ask for a key and I'll send one by hand. If you stay after the beta, you'll get a heads-up before any charge.</p>${betaForm(from)}` : ""}
  <p><b>Want a person to do it?</b> Hands-on fixes and custom builds (ESP32 devices, bigger projects) are quoted separately: email <a href="mailto:${builds}">${builds}</a>.</p>
  <p><small>${env.STRIPE_PORTAL_LINK ? `<a href="${esc(env.STRIPE_PORTAL_LINK)}">Manage subscription</a> · ` : ""}<a href="/key">Lost your key?</a> · <a href="/terms">Terms</a> · <a href="/privacy">Privacy</a></small></p>
  <p><small>Short HA tips: <a href="https://www.youtube.com/@spottyconnection">YouTube</a> · <a href="https://www.instagram.com/spottyconnection.fun/">Instagram</a> · <a href="https://www.tiktok.com/@spottyconnection">TikTok</a></small></p>`;
  return landingBase(from).replace("<!--pricing-->", () => pricing);
}

function landingBase(from) {
  return page("Caretaker for Home Assistant", `
  <h1>An AI caretaker for Home Assistant that asks before it touches anything.</h1>
  <p>It looks over your setup, finds what's broken, and makes a plan. You approve it, step by step if you like.
  It backs up first, checks every change actually worked, and undoes it if it didn't.</p>
  <p><a class="btn" href="/go/install${from ? `?from=${from}` : ""}">Add to Home Assistant</a> <small>Free health check, no account needed.</small></p>
  <p><small>Or add this repository by hand under Settings › Apps › App store › ⋮ › Repositories: <code>${REPO_URL}</code></small></p>
  <h2>Why not just point an AI at it?</h2>
  <p>You can: Home Assistant now lets AI apps change things directly, without asking first. Caretaker is the careful version:</p>
  <ul><li><b>Nothing changes until you approve the plan</b>, and each step shows exactly what will change (a diff for automations and dashboards).</li>
  <li><b>Backups and undo.</b> A backup before risky steps, a check after every step, automatic undo when a check fails, and an Undo button afterwards.</li>
  <li><b>Safe updates.</b> Update Radar matches each Home Assistant release's breaking changes to <i>your</i> setup, so fixes happen before the update, not after. Every other update gets a verdict too, and it won't install one marked Wait unless you say so.</li>
  <li><b>It watches while you're away.</b> Hourly checks for integrations that stop working, devices dropping off, missed backups and full disks.</li></ul>
  <h2>Your names and addresses stay home</h2>
  <ul><li>Caretaker runs <b>inside your network</b> as an add-on. Home Assistant grants it access, so there's no token to create or paste.</li>
  <li>The AI only ever sees placeholders: "<code>light.&lt;person1&gt;_s_lamp</code>", "<code>&lt;ip2&gt;</code>". The real names and IPs stay in the add-on and are swapped back in only when a step you approved runs.</li>
  <li>The free check shows <b>exactly what will be sent</b> before anything leaves. The add-on is <a href="https://github.com/dmzickus/ha-healthcheck">open source</a>.</li></ul>
  <p>Updating soon? <a href="/updates">Every breaking change in the newest Home Assistant release, one sentence each</a>.</p>
  <h2>Self-host Immich or Jellyfin in Docker?</h2>
  <p><b>Stack Check</b> is a free, open-source check for your Docker host: crash-looping containers, failed Immich jobs and
  missing database backups, broken Jellyfin plugins, open database ports, and whether the next image update has breaking changes.
  <a href="https://github.com/dmzickus/ha-healthcheck/tree/main/stack_check">Set it up →</a></p><!--pricing-->`, false, `<link rel="canonical" href="${SITE}/">`);
}

function page(title, body, refresh = false, head = "") {
  return `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
${refresh ? '<meta http-equiv="refresh" content="10">' : ""}<title>${esc(title)}</title>${head}<style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.6;color:#1d1d1f}
a.btn,button.btn{border:0;font-size:1rem;cursor:pointer;display:inline-block;background:#0b6bcb;color:#fff;padding:.7rem 1.2rem;border-radius:8px;text-decoration:none}
form.beta{display:grid;gap:.6rem;max-width:480px;margin:1rem 0;position:relative}form.beta label{display:grid;gap:.25rem}form.beta input,form.beta textarea{font:inherit;padding:.5rem;border:1px solid #ccc;border-radius:8px}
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
const text = (s, status = 200) => new Response(s, { status, headers: { "content-type": "text/plain; charset=utf-8" } });
