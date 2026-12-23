// Release data publishing. update-radar's Action POSTs site/radar-bundle.json to /api/radar/bundle
// after every run, so /updates and every report's "Safe to update?" stay current with no deploy.
//
// Auth is GitHub Actions OIDC: GitHub signs a short-lived token naming the repo and branch, and we
// check it against GitHub's public keys. There is no shared secret to leak or rotate.
// Vars: RADAR_REPO_ID + RADAR_OWNER_ID (numeric GitHub ids, which survive renames), RADAR_OIDC_AUD.
import { vkey } from "./radar.js";

export const ISSUER = "https://token.actions.githubusercontent.com";
const JWKS_URL = `${ISSUER}/.well-known/jwks`;
export const MAX_BUNDLE = 1_500_000;
const VER = /^\d{4}\.\d{1,2}$/;
const KINDS = new Set(["breaking", "narrow", "cosmetic", "no_action", ""]);
const PR = /^https:\/\/github\.com\/home-assistant\/[\w.-]+\/pull\/\d+$/;

export const vcmp = (a, b) => { const x = vkey(a), y = vkey(b); return x[0] - y[0] || x[1] - y[1]; };

const b64u = (s) => {
  const t = s.replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(t + "===".slice((t.length + 3) % 4)), (c) => c.charCodeAt(0));
};
const jsonPart = (s) => JSON.parse(new TextDecoder().decode(b64u(s)));

let jwks = { at: 0, keys: null };
export function resetJwksCache() { jwks = { at: 0, keys: null }; }

async function keyFor(kid, fetchImpl, now) {
  let jwk = jwks.keys && now - jwks.at < 3600_000 ? jwks.keys.find((k) => k.kid === kid) : null;
  // Unknown or stale: GitHub may have rotated keys. Refetch, at most once a minute.
  if (!jwk && (!jwks.keys || now - jwks.at > 60_000)) {
    const res = await fetchImpl(JWKS_URL);
    if (!res.ok) throw new Error(`jwks http ${res.status}`);
    const body = await res.json();
    if (!body || !Array.isArray(body.keys)) throw new Error("jwks shape");
    jwks = { at: now, keys: body.keys };
    jwk = body.keys.find((k) => k.kid === kid);
  }
  if (!jwk || jwk.kty !== "RSA" || !jwk.n || !jwk.e) throw new Error("unknown signing key");
  return crypto.subtle.importKey("jwk", { kty: "RSA", n: jwk.n, e: jwk.e },
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
}

// Returns the token's claims, or throws. `want` = { aud, repoId, ownerId }; branch is always main.
export async function verifyGithubOidc(token, want, { now = Date.now(), fetchImpl = fetch } = {}) {
  if (!want || !want.aud || !want.repoId || !want.ownerId) throw new Error("not configured");
  const parts = String(token || "").split(".");
  if (parts.length !== 3) throw new Error("malformed");
  let header, claims, sig;
  try { header = jsonPart(parts[0]); claims = jsonPart(parts[1]); sig = b64u(parts[2]); }
  catch { throw new Error("malformed"); }
  if (!header || header.alg !== "RS256" || typeof header.kid !== "string") throw new Error("alg");
  const key = await keyFor(header.kid, fetchImpl, now);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, sig, new TextEncoder().encode(`${parts[0]}.${parts[1]}`));
  if (!ok) throw new Error("signature");
  if (!claims || typeof claims !== "object") throw new Error("claims");
  const t = Math.floor(now / 1000), skew = 60;
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== ISSUER) throw new Error("iss");
  if (!aud.includes(want.aud)) throw new Error("aud");
  if (typeof claims.exp !== "number" || claims.exp < t - skew) throw new Error("expired");
  if (typeof claims.nbf === "number" && claims.nbf > t + skew) throw new Error("not yet valid");
  if (typeof claims.iat === "number" && claims.iat > t + skew) throw new Error("issued in the future");
  if (String(claims.repository_id) !== String(want.repoId)) throw new Error("repository");
  if (String(claims.repository_owner_id) !== String(want.ownerId)) throw new Error("owner");
  if (claims.ref !== "refs/heads/main") throw new Error("ref");
  return claims;
}

// Strict copy of a release bundle: known keys only, bounded sizes, PR links only to home-assistant repos
// (they end up in href attributes). Returns null if the shape is wrong anywhere.
export function validateBundle(b) {
  if (!b || typeof b !== "object" || Array.isArray(b) || !b.versions || typeof b.versions !== "object") return null;
  const entries = Object.entries(b.versions);
  if (!entries.length || entries.length > 60) return null;
  const s = (x, n) => (typeof x === "string" ? x.slice(0, n) : "");
  const strs = (x, n, m) => (Array.isArray(x) ? x.filter((y) => typeof y === "string").slice(0, n).map((y) => y.slice(0, m)) : []);
  const versions = {};
  for (const [v, rel] of entries) {
    if (!VER.test(v) || !rel || typeof rel !== "object" || !Array.isArray(rel.changes) || rel.changes.length > 400) return null;
    const changes = [];
    for (const c of rel.changes) {
      if (!c || typeof c !== "object" || typeof c.title !== "string" || !c.title.trim()) return null;
      changes.push({
        title: s(c.title, 200), domains: strs(c.domains, 40, 64), no_action: c.no_action === true,
        pr: typeof c.pr === "string" && PR.test(c.pr) ? c.pr : null,
        summary: s(c.summary, 600), affects: s(c.affects, 400), action: s(c.action, 400),
        kind: KINDS.has(c.kind) ? c.kind : "", applies_if: strs(c.applies_if, 12, 80),
      });
    }
    versions[v] = { channel: rel.channel === "beta" ? "beta" : "stable", changes };
  }
  const sorted = Object.keys(versions).sort(vcmp);
  const latest = typeof b.latest === "string" && versions[b.latest] ? b.latest : sorted[sorted.length - 1];
  return { latest, versions, checked: strs(b.checked, 1000, 260) };
}

const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });

// Custom integrations and cards (update-radar radar/projects.py): same auth, its own key.
export const MAX_PROJECTS = 1_200_000;
const REPO = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
const HA_VER = /^20\d\d\.\d{1,2}(\.\d{1,2})?$/;
const DATE = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;

export function validateProjects(b) {
  if (!b || typeof b !== "object" || Array.isArray(b) || !b.projects || typeof b.projects !== "object" || Array.isArray(b.projects)) return null;
  const entries = Object.entries(b.projects);
  if (!entries.length || entries.length > 2000) return null;
  const projects = {};
  for (const [repo, p] of entries) {
    if (!REPO.test(repo) || !p || !Array.isArray(p.versions) || p.versions.length > 12) return null;
    projects[repo] = { versions: p.versions.map((v) => {
      if (!v || typeof v.v !== "string" || !v.v) throw new Error("version");
      // Shown as text on people's own Home Assistant. No markup or links, whatever the notes said.
      const summary = typeof v.summary === "string" && !/[<>]|https?:|www\./i.test(v.summary) ? v.summary.slice(0, 240) : "";
      return { v: v.v.slice(0, 60), published: DATE.test(v.published || "") ? v.published : null, usable: v.usable === true,
        breaking: v.breaking === true, security: v.security === true, min_ha: HA_VER.test(v.min_ha || "") ? v.min_ha : null, summary };
    }) };
  }
  // ESPHome's breaking changes per month, each with the components it touches. Matched on people's own machines.
  const esphome = {};
  if (b.esphome !== undefined) {
    if (!b.esphome || typeof b.esphome !== "object" || Array.isArray(b.esphome) || Object.keys(b.esphome).length > 60) return null;
    for (const [month, items] of Object.entries(b.esphome)) {
      if (!/^20\d\d\.\d{1,2}$/.test(month) || !Array.isArray(items) || items.length > 200) return null;
      esphome[month] = items.filter((x) => x && Array.isArray(x.c) && typeof x.t === "string").map((x) => ({
        c: x.c.filter((c) => typeof c === "string" && /^[\w-]{1,60}$/.test(c)).slice(0, 20), t: x.t.replace(/[<>]/g, "").slice(0, 160) }));
    }
  }
  return { schema: 1, generated: typeof b.generated === "string" ? b.generated.slice(0, 40) : "", projects, esphome };
}

async function authorized(req, env, opts) {
  const m = (req.headers.get("authorization") || "").match(/^Bearer (\S+)$/);
  try {
    return await verifyGithubOidc(m && m[1], {
      aud: env.RADAR_OIDC_AUD || "https://check.spotty-connection.fun", repoId: env.RADAR_REPO_ID, ownerId: env.RADAR_OWNER_ID,
    }, opts);
  } catch (e) {
    console.warn("radar publish rejected:", e.message);
    return null;
  }
}

// POST /api/radar/projects
export async function publishProjects(req, env, opts = {}) {
  if (!env.RADAR_REPO_ID || !env.RADAR_OWNER_ID) return json({ error: "Publishing isn't configured" }, 503);
  if (!(await authorized(req, env, opts))) return json({ error: "Unauthorized" }, 401);
  if (Number(req.headers.get("content-length") || 0) > MAX_PROJECTS) return json({ error: "Too large" }, 413);
  const text = await req.text();
  if (text.length > MAX_PROJECTS) return json({ error: "Too large" }, 413);
  let list = null;
  try { list = validateProjects(JSON.parse(text)); } catch { /* bad JSON or a bad version */ }
  if (!list) return json({ error: "Bad list" }, 400);
  await env.REPORTS.put("radar:projects", JSON.stringify(list));
  return json({ ok: true, projects: Object.keys(list.projects).length });
}

// Known bugs (update-radar radar/known_bugs.py): counts and cleaned titles of public home-assistant/core issues.
export const MAX_BUGS = 1_000_000;
const DOMAIN = /^[a-z][a-z0-9_]{1,60}$/;

export function validateBugs(b) {
  if (!b || typeof b !== "object" || !b.versions || typeof b.versions !== "object" || Array.isArray(b.versions)) return null;
  const vs = Object.entries(b.versions);
  if (!vs.length || vs.length > 4) return null;
  const count = (x) => (Number.isInteger(x) && x >= 0 && x < 100000 ? x : 0);
  const versions = {};
  for (const [v, doms] of vs) {
    if (!VER.test(v) || !doms || typeof doms !== "object" || Array.isArray(doms)) return null;
    const rows = Object.entries(doms);
    if (rows.length > 1500) return null;
    versions[v] = {};
    for (const [d, r] of rows) {
      if (!DOMAIN.test(d) || !r || !Array.isArray(r.open) || r.open.length > 10) return null;
      versions[v][d] = { total: count(r.total), regressions: count(r.regressions), closed: count(r.closed), open: r.open.map((x) => {
        if (!x || !Number.isInteger(x.n) || x.n < 1) throw new Error("issue");
        // Shown on people's own Home Assistant next to a link we build from the number.
        const title = typeof x.title === "string" && !/[<>]|https?:|www\./i.test(x.title) ? x.title.slice(0, 140) : `Issue ${x.n}`;
        return { n: x.n, title, version: HA_VER.test(x.version || "") ? x.version : v, regression: x.regression === true };
      }) };
    }
  }
  return { schema: 1, generated: typeof b.generated === "string" ? b.generated.slice(0, 40) : "", versions };
}

// POST /api/radar/bugs
export async function publishBugs(req, env, opts = {}) {
  if (!env.RADAR_REPO_ID || !env.RADAR_OWNER_ID) return json({ error: "Publishing isn't configured" }, 503);
  if (!(await authorized(req, env, opts))) return json({ error: "Unauthorized" }, 401);
  if (Number(req.headers.get("content-length") || 0) > MAX_BUGS) return json({ error: "Too large" }, 413);
  const text = await req.text();
  if (text.length > MAX_BUGS) return json({ error: "Too large" }, 413);
  let list = null;
  try { list = validateBugs(JSON.parse(text)); } catch { /* bad JSON or a bad issue */ }
  if (!list) return json({ error: "Bad list" }, 400);
  await env.REPORTS.put("radar:bugs", JSON.stringify(list));
  return json({ ok: true, versions: Object.keys(list.versions) });
}

// GET /api/radar/bugs: the same for everyone; matched to a setup on the owner's own machine.
export async function bugsJson(env) {
  const stored = await env.REPORTS.get("radar:bugs");
  if (!stored) return json({ error: "No reports yet" }, 404);
  return new Response(stored, { headers: { "content-type": "application/json", "cache-control": "public, max-age=3600" } });
}

// GET /api/radar/projects: the whole list, the same for everyone. Nobody has to say what they run.
// UPDATE_RADAR_PAID="1" turns the free/paid split on in the add-on; empty = everything free (beta).
export async function projectsJson(env) {
  const stored = await env.REPORTS.get("radar:projects");
  if (!stored) return json({ error: "No project data yet" }, 404);
  const body = `{"paid_split":${env.UPDATE_RADAR_PAID === "1"},${stored.slice(1)}`;   // stored text starts with "{"
  return new Response(body, { headers: { "content-type": "application/json", "cache-control": "public, max-age=3600" } });
}

// POST /api/radar/bundle
export async function publishBundle(req, env, opts = {}) {
  if (!env.RADAR_REPO_ID || !env.RADAR_OWNER_ID) return json({ error: "Publishing isn't configured" }, 503);
  const m = (req.headers.get("authorization") || "").match(/^Bearer (\S+)$/);
  let claims;
  try {
    claims = await verifyGithubOidc(m && m[1], {
      aud: env.RADAR_OIDC_AUD || "https://check.spotty-connection.fun", repoId: env.RADAR_REPO_ID, ownerId: env.RADAR_OWNER_ID,
    }, opts);
  } catch (e) {
    console.warn("radar publish rejected:", e.message);
    return json({ error: "Unauthorized" }, 401);
  }
  if (Number(req.headers.get("content-length") || 0) > MAX_BUNDLE) return json({ error: "Too large" }, 413);
  const text = await req.text();
  if (text.length > MAX_BUNDLE) return json({ error: "Too large" }, 413);
  let raw;
  try { raw = JSON.parse(text); } catch { return json({ error: "Bad JSON" }, 400); }
  const bundle = validateBundle(raw);
  if (!bundle) return json({ error: "Bad bundle" }, 400);
  const cur = JSON.parse((await env.REPORTS.get("radar:bundle")) || "null");
  if (cur && cur.latest && vcmp(bundle.latest, cur.latest) < 0)
    return json({ error: `Refusing to replace ${cur.latest} with older ${bundle.latest}` }, 409);
  await env.REPORTS.put("radar:bundle", JSON.stringify(bundle));
  const meta = {
    published: opts.now || Date.now(), latest: bundle.latest, versions: Object.keys(bundle.versions).length,
    sha: String(claims.sha || "").slice(0, 40), run: String(claims.run_id || "").slice(0, 20),
  };
  await env.REPORTS.put("radar:meta", JSON.stringify(meta));
  return json({ ok: true, ...meta });
}
