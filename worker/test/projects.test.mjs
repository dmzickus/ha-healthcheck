// The public list for custom integrations and cards: who may publish, what's kept, what's served.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { validateBugs, validateProjects, resetJwksCache, ISSUER } from "../src/publish.js";

const AUD = "https://check.spotty-connection.fun";
const b64u = (x) => Buffer.from(typeof x === "string" ? x : JSON.stringify(x)).toString("base64url");
let KP;
beforeEach(async () => {
  resetJwksCache();
  if (!KP) {
    const k = await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
    const pub = await crypto.subtle.exportKey("jwk", k.publicKey);
    KP = { priv: k.privateKey, jwk: { kty: "RSA", n: pub.n, e: pub.e, kid: "k1", use: "sig", alg: "RS256" } };
  }
  globalThis.fetch = async () => new Response(JSON.stringify({ keys: [KP.jwk] }));
});
async function token(extra = {}) {
  const t = Math.floor(Date.now() / 1000);
  const h = b64u({ typ: "JWT", alg: "RS256", kid: "k1" });
  const p = b64u({ iss: ISSUER, aud: AUD, repository_id: "1502670056", repository_owner_id: "179752925", ref: "refs/heads/main", iat: t, nbf: t - 5, exp: t + 300, ...extra });
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", KP.priv, new TextEncoder().encode(`${h}.${p}`));
  return `${h}.${p}.${Buffer.from(sig).toString("base64url")}`;
}
const env = (extra = {}) => {
  const store = new Map();
  return { RADAR_REPO_ID: "1502670056", RADAR_OWNER_ID: "179752925", RADAR_OIDC_AUD: AUD, _store: store,
    REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v) }, ...extra };
};
const ctx = { waitUntil() {} };
const post = (e, body, tok) => worker.fetch(new Request(`${AUD}/api/radar/projects`, { method: "POST", headers: tok ? { authorization: `Bearer ${tok}` } : {}, body: typeof body === "string" ? body : JSON.stringify(body) }), e, ctx);
const get = (e) => worker.fetch(new Request(`${AUD}/api/radar/projects`), e, ctx);
const v = (x = {}) => ({ v: "1.1.0", published: "2026-12-22T19:17:19Z", usable: true, breaking: false, security: false, min_ha: null, summary: "Fixes the login loop.", ...x });
const list = (x) => ({ schema: 1, generated: "now", projects: { "a/one": { versions: [v(x)] } } });

test("publish then read: same list for everyone, split off unless switched on", async () => {
  const e = env();
  assert.equal((await get(e)).status, 404);
  assert.equal((await post(e, list(), await token())).status, 200);
  const got = await (await get(e)).json();
  assert.equal(got.paid_split, false);
  assert.deepEqual(got.projects["a/one"].versions[0], v());
  assert.equal((await (await get({ ...e, UPDATE_RADAR_PAID: "1" })).json()).paid_split, true);
});

test("only update-radar's Action on main can publish", async () => {
  const e = env();
  assert.equal((await post(e, list())).status, 401);
  assert.equal((await post(e, list(), await token({ repository_id: "1" }))).status, 401);
  assert.equal((await post(e, list(), await token({ ref: "refs/heads/x" }))).status, 401);
  assert.equal((await post(env({ RADAR_REPO_ID: "" }), list(), await token())).status, 503);
  assert.equal(e._store.size, 0);
});

test("bad lists are refused and change nothing", async () => {
  const e = env(), t = await token();
  for (const bad of ["{nope", "[]", { projects: {} }, { projects: { "../x": { versions: [] } } }, { projects: { "a/b": { versions: [{}] } } }, { projects: { "a/b": { versions: [null] } } }, "x".repeat(1_200_001)])
    assert.ok([400, 413].includes((await post(e, bad, t)).status));
  assert.equal(e._store.size, 0);
});

test("markup, links and odd types don't get through", () => {
  const clean = (x) => validateProjects(list(x)).projects["a/one"].versions[0];
  assert.equal(clean({ summary: "<script>alert(1)</script>" }).summary, "");
  assert.equal(clean({ summary: "see https://evil.example" }).summary, "");
  assert.equal(clean({ summary: { a: 1 } }).summary, "");
  assert.equal(clean({ usable: "true", breaking: 1 }).usable, false);
  assert.equal(clean({ min_ha: "2026.12\"><b>" }).min_ha, null);
  assert.equal(clean({ published: "soon" }).published, null);
  assert.deepEqual(Object.keys(clean({ evil: 1 })).sort(), ["breaking", "min_ha", "published", "security", "summary", "usable", "v"]);
});

test("ESPHome changes: kept clean, refused when the shape is wrong", () => {
  const ok = validateProjects({ ...list(), esphome: { "2026.12": [{ c: ["wifi", "bad one", 5], t: "Add <b>x</b>", evil: 1 }, null, { c: "wifi", t: "x" }] } });
  assert.deepEqual(ok.esphome, { "2026.12": [{ c: ["wifi"], t: "Add bx/b" }] });
  for (const bad of [null, [], { "12": [] }, { "2026.12": {} }]) assert.equal(validateProjects({ ...list(), esphome: bad }), null);
  assert.deepEqual(validateProjects(list()).esphome, {});
});

const bug = (x = {}) => ({ n: 198681, title: "HEOS fails to load", version: "2026.12.2", regression: true, ...x });
const bugs = (x, d = "heos") => ({ schema: 1, generated: "now", versions: { "2026.12": { [d]: { open: [bug(x)], total: 1, regressions: 1, closed: 0 } } } });
const bugReq = (body, tok) => new Request(`${AUD}/api/radar/bugs`, body ? { method: "POST", headers: tok ? { authorization: `Bearer ${tok}` } : {}, body: JSON.stringify(body) } : {});

test("known bugs: only our Action may publish, everyone reads the same list", async () => {
  const e = env();
  assert.equal((await worker.fetch(bugReq(), e, ctx)).status, 404);
  assert.equal((await worker.fetch(bugReq(bugs()), e, ctx)).status, 401);
  assert.equal((await worker.fetch(bugReq(bugs(), await token({ repository_id: "1" })), e, ctx)).status, 401);
  assert.equal((await worker.fetch(bugReq(bugs(), await token()), e, ctx)).status, 200);
  assert.deepEqual((await (await worker.fetch(bugReq(), e, ctx)).json()).versions["2026.12"].heos.open[0], bug());
  assert.equal((await worker.fetch(bugReq({ versions: {} }, await token()), e, ctx)).status, 400);
});

test("known bugs: markup, links and odd shapes don't get through", () => {
  const t = (x) => validateBugs(bugs(x)).versions["2026.12"].heos.open[0];
  assert.equal(t({ title: "<img src=x>" }).title, "Issue 198681");
  assert.equal(t({ title: "see https://evil.example" }).title, "Issue 198681");
  assert.equal(t({ version: "\"><b>" }).version, "2026.12");
  assert.equal("extra" in t({ extra: 1 }), false);
  assert.throws(() => validateBugs(bugs({ n: "1/../../evil" })));
  assert.equal(validateBugs(bugs({}, "../x")), null);
});
