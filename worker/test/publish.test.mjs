// Release-data publishing: GitHub OIDC verification, bundle validation, the publish/read endpoints,
// SEO pages, and the digest's stale-data alarm.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { verifyGithubOidc, validateBundle, resetJwksCache, ISSUER } from "../src/publish.js";
import { digest } from "../src/ops.js";
import BUILTIN from "../src/radar-bundle.js";

const AUD = "https://check.spotty-connection.fun";
const WANT = { aud: AUD, repoId: "1502670056", ownerId: "179752925" };
const ENV_VARS = { RADAR_REPO_ID: WANT.repoId, RADAR_OWNER_ID: WANT.ownerId, RADAR_OIDC_AUD: AUD };

const b64u = (x) => Buffer.from(typeof x === "string" ? x : JSON.stringify(x)).toString("base64url");
const ALG = { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" };

async function keypair(kid) {
  const k = await crypto.subtle.generateKey(ALG, true, ["sign", "verify"]);
  const pub = await crypto.subtle.exportKey("jwk", k.publicKey);
  return { kid, priv: k.privateKey, jwk: { kty: "RSA", n: pub.n, e: pub.e, kid, use: "sig", alg: "RS256", x5t: "ignored" } };
}
async function sign(kp, claims, header = {}) {
  const h = b64u({ typ: "JWT", alg: "RS256", kid: kp.kid, ...header }), p = b64u(claims);
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", kp.priv, new TextEncoder().encode(`${h}.${p}`));
  return `${h}.${p}.${Buffer.from(sig).toString("base64url")}`;
}
const now = () => Math.floor(Date.now() / 1000);
const goodClaims = (extra = {}) => ({
  iss: ISSUER, aud: AUD, repository: "dmzickus/update-radar", repository_id: WANT.repoId, repository_owner_id: WANT.ownerId,
  ref: "refs/heads/main", sha: "abc123", run_id: "42", event_name: "schedule", iat: now(), nbf: now() - 5, exp: now() + 300, ...extra,
});
const jwksFetch = (...kps) => { let calls = 0; const f = async () => { calls++; return new Response(JSON.stringify({ keys: kps.map((k) => k.jwk) })); }; f.calls = () => calls; return f; };

let KP, OTHER;
beforeEach(async () => { resetJwksCache(); KP ??= await keypair("k1"); OTHER ??= await keypair("k2"); });

// ---------- OIDC ----------
test("valid GitHub token for update-radar on main is accepted", async () => {
  const c = await verifyGithubOidc(await sign(KP, goodClaims()), WANT, { fetchImpl: jwksFetch(KP) });
  assert.equal(c.repository, "dmzickus/update-radar");
  assert.equal(c.sha, "abc123");
});

test("every wrong claim is rejected", async () => {
  const f = jwksFetch(KP);
  const bad = {
    aud: { aud: "https://evil.example" }, repo: { repository_id: "999" }, owner: { repository_owner_id: "1" },
    branch: { ref: "refs/heads/dev" }, pr: { ref: "refs/pull/3/merge" }, iss: { iss: "https://evil.example" },
    expired: { exp: now() - 3600 }, noexp: { exp: undefined }, future_nbf: { nbf: now() + 3600 }, future_iat: { iat: now() + 3600 },
  };
  for (const [name, extra] of Object.entries(bad)) {
    await assert.rejects(verifyGithubOidc(await sign(KP, goodClaims(extra)), WANT, { fetchImpl: f }), undefined, name);
  }
});

test("forged, tampered, unsigned and malformed tokens are rejected", async () => {
  const f = jwksFetch(KP);
  // Signed by a key GitHub doesn't publish, but claiming GitHub's kid.
  await assert.rejects(verifyGithubOidc(await sign({ ...OTHER, kid: "k1" }, goodClaims()), WANT, { fetchImpl: f }), /signature/);
  // Payload swapped after signing.
  const [h, , s] = (await sign(KP, goodClaims({ repository_id: "999" }))).split(".");
  await assert.rejects(verifyGithubOidc(`${h}.${b64u(goodClaims())}.${s}`, WANT, { fetchImpl: f }), /signature/);
  // alg=none / HS256 tricks.
  await assert.rejects(verifyGithubOidc(`${b64u({ alg: "none", kid: "k1" })}.${b64u(goodClaims())}.`, WANT, { fetchImpl: f }), /alg/);
  await assert.rejects(verifyGithubOidc(await sign(KP, goodClaims(), { alg: "HS256" }), WANT, { fetchImpl: f }), /alg/);
  for (const t of [undefined, "", "a.b", "a.b.c.d", "!!!.###.$$$"]) await assert.rejects(verifyGithubOidc(t, WANT, { fetchImpl: f }));
  // Not configured: never accept.
  await assert.rejects(verifyGithubOidc(await sign(KP, goodClaims()), { aud: AUD }, { fetchImpl: f }), /not configured/);
});

test("JWKS is cached, refetched for a rotated key, but not hammered", async () => {
  const f = jwksFetch(KP);
  const t0 = Date.now();
  await verifyGithubOidc(await sign(KP, goodClaims()), WANT, { fetchImpl: f, now: t0 });
  await verifyGithubOidc(await sign(KP, goodClaims()), WANT, { fetchImpl: f, now: t0 + 1000 });
  assert.equal(f.calls(), 1, "second verify uses the cache");
  // Unknown kid within a minute of the last fetch: no refetch, rejected.
  const rotated = jwksFetch(KP, OTHER);
  await assert.rejects(verifyGithubOidc(await sign(OTHER, goodClaims()), WANT, { fetchImpl: rotated, now: t0 + 2000 }), /unknown signing key/);
  assert.equal(rotated.calls(), 0);
  // Later: refetch picks up the new key.
  await verifyGithubOidc(await sign(OTHER, goodClaims()), WANT, { fetchImpl: rotated, now: t0 + 61_000 });
  assert.equal(rotated.calls(), 1);
});

// ---------- bundle validation ----------
test("validateBundle keeps today's real bundle exactly (no data loss)", () => {
  assert.deepEqual(validateBundle(BUILTIN), BUILTIN);
});

test("validateBundle drops unsafe links and rejects wrong shapes", () => {
  const one = (c) => ({ latest: "2027.1", versions: { "2027.1": { channel: "stable", changes: [{ title: "X", ...c }] } } });
  assert.equal(validateBundle(one({ pr: "javascript:alert(1)" })).versions["2027.1"].changes[0].pr, null);
  assert.equal(validateBundle(one({ pr: "https://evil.example/home-assistant/core/pull/1" })).versions["2027.1"].changes[0].pr, null);
  assert.equal(validateBundle(one({ pr: "https://github.com/home-assistant/core/pull/1" })).versions["2027.1"].changes[0].pr, "https://github.com/home-assistant/core/pull/1");
  assert.equal(validateBundle(one({ kind: "<script>" })).versions["2027.1"].changes[0].kind, "");
  assert.equal(validateBundle(one({ no_action: "yes" })).versions["2027.1"].changes[0].no_action, false);
  for (const bad of [null, [], "x", {}, { versions: {} }, { versions: { "27.1": { changes: [] } } }, { versions: { "2027.1": { changes: "x" } } },
    { versions: { "2027.1": { changes: [{ title: "" }] } } }, { versions: { "2027.1": { changes: [null] } } }])
    assert.equal(validateBundle(bad), null, JSON.stringify(bad));
  // latest must exist; otherwise the newest version wins.
  assert.equal(validateBundle({ latest: "2099.1", versions: { "2026.12": { changes: [] }, "2027.1": { changes: [] } } }).latest, "2027.1");
});

// ---------- endpoints ----------
function env(extra = {}) {
  const store = new Map();
  return { REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v), list: async () => ({ keys: [], list_complete: true }) },
    _store: store, ...ENV_VARS, ...extra };
}
const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });
const ctx = { waitUntil() {} };
const post = async (e, body, token, headers = {}) => worker.fetch(new Request("https://check.test/api/radar/bundle", {
  method: "POST", body: typeof body === "string" ? body : JSON.stringify(body),
  headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}), ...headers },
}), e, ctx);
const get = (e, path) => worker.fetch(new Request("https://check.test" + path), e, ctx);
const next = (b, v, extra = {}) => ({ ...b, latest: v, versions: { ...b.versions, [v]: { channel: "stable", changes: [{ title: "New thing", domains: ["zha"], summary: "Changed.", kind: "breaking", applies_if: [] }] } }, ...extra });

test("publish: GitHub-signed bundle goes live on /updates and the JSON endpoint", async () => {
  globalThis.fetch = jwksFetch(KP);
  const e = env();
  const r = await post(e, next(BUILTIN, "2027.1"), await sign(KP, goodClaims()));
  assert.equal(r.status, 200, await r.clone().text());
  const meta = JSON.parse(e._store.get("radar:meta"));
  assert.equal(meta.latest, "2027.1"); assert.equal(meta.sha, "abc123");
  assert.match(await (await get(e, "/updates")).text(), /Before you update to Home Assistant 2027\.1/);
  const j = await (await get(e, "/api/radar/bundle")).json();
  assert.equal(j.latest, "2027.1"); assert.equal(j.caretaker_open, false);
  assert.equal((await (await get(env({ STRIPE_LINK_CARE: "https://buy.stripe.com/x" }), "/api/radar/bundle")).json()).caretaker_open, true);
});

test("publish: refuses missing auth, bad data, older data, huge bodies; 503 until configured", async () => {
  globalThis.fetch = jwksFetch(KP);
  const e = env(), tok = await sign(KP, goodClaims());
  assert.equal((await post(e, BUILTIN)).status, 401);
  assert.equal((await post(e, BUILTIN, await sign(KP, goodClaims({ repository_id: "1" })))).status, 401);
  assert.equal((await post(e, "{nope", tok)).status, 400);
  assert.equal((await post(e, { versions: { bad: 1 } }, tok)).status, 400);
  assert.equal((await post(e, next(BUILTIN, "2027.2"), tok)).status, 200);
  assert.equal((await post(e, next(BUILTIN, "2027.1"), tok)).status, 409, "never goes backwards");
  assert.equal(JSON.parse(e._store.get("radar:bundle")).latest, "2027.2");
  assert.equal((await post(e, "x".repeat(10), tok, { "content-length": "9999999" })).status, 413);
  assert.equal((await post(env({ RADAR_REPO_ID: "" }), BUILTIN, tok)).status, 503);
  assert.equal(e._store.has("radar:bundle") && JSON.parse(e._store.get("radar:bundle")).latest, "2027.2", "rejected posts change nothing");
});

test("published HTML in a summary is escaped on the public page", async () => {
  globalThis.fetch = jwksFetch(KP);
  const e = env();
  const evil = next(BUILTIN, "2027.1");
  evil.versions["2027.1"].changes[0].summary = `<script>alert(1)</script>`;
  evil.versions["2027.1"].changes[0].pr = `javascript:alert(1)`;
  assert.equal((await post(e, evil, await sign(KP, goodClaims()))).status, 200);
  const page = await (await get(e, "/updates/2027.1")).text();
  assert.ok(!page.includes("<script>alert(1)</script>"));
  assert.ok(!page.includes("javascript:"));
});

// ---------- SEO ----------
test("robots, sitemap, titles, canonical, install button, private reports noindex", async () => {
  const e = env();
  const robots = await (await get(e, "/robots.txt")).text();
  assert.match(robots, /Disallow: \/r\//); assert.match(robots, /Sitemap: https:\/\/check\.spotty-connection\.fun\/sitemap\.xml/);
  const sm = await (await get(e, "/sitemap.xml")).text();
  for (const v of Object.keys(BUILTIN.versions)) assert.ok(sm.includes(`/updates/${v}</loc>`), v);
  assert.ok(!sm.includes("/r/"));
  const up = await (await get(e, "/updates")).text();
  assert.match(up, /<title>Home Assistant 2026\.12 breaking changes: what will break\?<\/title>/);
  assert.match(up, /<link rel="canonical" href="https:\/\/check\.spotty-connection\.fun\/updates\/2026\.12">/);
  assert.match(up, /<meta name="description" content="All \d+ backward-incompatible changes in Home Assistant 2026\.12/);
  const home = await (await get(e, "/")).text();
  // The button goes through /go/install (counts the click), which opens the add-on page in the visitor's own HA.
  assert.ok(home.includes('class="btn" href="/go/install"'));
  const inst = await worker.fetch(new Request("https://check.spotty-connection.fun/go/install"), env(), { waitUntil() {} });
  assert.equal(inst.headers.get("location"), "https://my.home-assistant.io/redirect/supervisor_addon/?addon=991a8bc5_ha_healthcheck&repository_url=https%3A%2F%2Fgithub.com%2Fdmzickus%2Fha-healthcheck");
  assert.ok(home.includes('href="/updates"'));
  assert.ok(home.includes('id="caretaker"'));
  const rep = await get(e, "/r/00000000-0000-0000-0000-000000000000");
  assert.equal(rep.headers.get("x-robots-tag"), "noindex");
});

// ---------- digest alarm ----------
test("digest flags release data that stopped updating", async () => {
  const t = Date.UTC(2027, 0, 10, 13);
  let d = await digest(env(), t);
  assert.ok(d.attention.some((a) => /never been published/.test(a)));
  const fresh = env(); fresh._store.set("radar:meta", JSON.stringify({ published: t - 5 * 3600000, latest: "2027.1" }));
  d = await digest(fresh, t);
  assert.ok(!d.attention.some((a) => /Release data/.test(a))); assert.match(d.html, /2027\.1, published 5h ago/);
  const stale = env(); stale._store.set("radar:meta", JSON.stringify({ published: t - 40 * 3600000, latest: "2027.1" }));
  assert.ok((await digest(stale, t)).attention.some((a) => /40h old/.test(a)));
  // Not configured (old deploys): no alarm.
  assert.ok(!(await digest(env({ RADAR_REPO_ID: "" }), t)).attention.some((a) => /Release data/.test(a)));
});
