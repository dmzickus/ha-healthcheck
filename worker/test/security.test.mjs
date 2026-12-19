// D. Worker security and correctness.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker from "../src/index.js";
import { createSub } from "../src/caretaker.js";

const payload = JSON.parse(readFileSync(new URL("../../tests/payload.json", import.meta.url)));
const A = (id, extra = {}) => ({ id, type: "remove_orphans", title: "Remove 2", why: "w", risk: "low", reversible: false, ...extra });

function env(extra = {}) {
  const store = new Map();
  const ttl = new Map();
  return {
    REPORTS: {
      get: async (k) => store.get(k) ?? null,
      put: async (k, v, o) => { store.set(k, v); if (o?.expirationTtl) ttl.set(k, o.expirationTtl); },
      delete: async (k) => store.delete(k),
    },
    ADMIN_TOKEN: "adm-0123456789abcdef", STRIPE_WEBHOOK_SECRET: "whsec_test", FREE_MODE: "0", _store: store, _ttl: ttl, ...extra,
  };
}
const ctx = () => { const p = []; return { waitUntil: (x) => p.push(x), all: () => Promise.allSettled(p) }; };
const call = (e, c, path, { method = "GET", body, headers = {} } = {}) =>
  worker.fetch(new Request("https://check.test" + path, { method, body: typeof body === "string" ? body : body && JSON.stringify(body), headers }), e, c);
const auth = (k) => ({ Authorization: `Bearer ${k}` });
const tokensFor = (e, check) => [...e._store.entries()].filter(([k, v]) => k.startsWith("ap:") && JSON.parse(v).check === check).map(([k, v]) => ({ t: k.slice(3), ids: JSON.parse(v).ids }));
async function checkin(e, c, key, actions = [A("aaaaaaaaaaaa"), A("bbbbbbbbbbbb")]) {
  const r = await call(e, c, "/api/caretaker/checkin", { method: "POST", body: { ...payload, actions }, headers: auth(key) });
  return { status: r.status, ...(await r.json()) };
}
async function sign(body, secret = "whsec_test", t = Math.floor(Date.now() / 1000)) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = Buffer.from(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(`${t}.${body}`))).toString("hex");
  return { "Stripe-Signature": `t=${t},v1=${sig}` };
}
const hook = async (e, c, obj, opts) => { const b = JSON.stringify(obj); return call(e, c, "/api/stripe-webhook", { method: "POST", body: b, headers: await sign(b, ...(opts || [])) }); };

// ---------- 1. auth ----------
test("auth: missing, malformed, unknown, lowercase bearer, canceled", async () => {
  const e = env(), c = ctx();
  for (const h of [{}, auth(""), auth("ct_"), auth("ct_" + "g".repeat(32)), auth("ct_" + "a".repeat(31)), auth("ct_" + "a".repeat(32) + "x"),
    auth("ct_" + "a".repeat(32)), { Authorization: "Basic xyz" }, auth("adm-0123456789abcdef")]) {
    const r = await call(e, c, "/api/caretaker/checkin", { method: "POST", body: { ...payload, actions: [] }, headers: h });
    assert.equal(r.status, 401, JSON.stringify(h));
  }
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  assert.equal((await checkin(e, c, key)).status, 200);
  const h = [...e._store.keys()].find((k) => k.startsWith("sub:"));
  e._store.set(h, JSON.stringify({ ...JSON.parse(e._store.get(h)), status: "canceled" }));
  e._store.delete([...e._store.keys()].find((k) => k.startsWith("rlc:")));
  assert.equal((await checkin(e, c, key)).status, 402);
});

test("keys are never stored in plaintext", async () => {
  const e = env();
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  for (const [k, v] of e._store) assert.ok(!k.includes(key) && !v.includes(key));
});

// ---------- 2. tenant isolation ----------
test("customer B can't read, approve-poll or post results for A's check", async () => {
  const e = env(), c = ctx();
  const ka = await createSub(e, { plan: "care", email: "a@b.co" });
  const kb = await createSub(e, { plan: "care", email: "b@b.co" });
  const { check_id } = await checkin(e, c, ka);
  const [tok] = tokensFor(e, check_id);
  await call(e, c, `/a/${tok.t}`, { method: "POST" });
  const peek = await (await call(e, c, `/api/caretaker/approved?check=${check_id}`, { headers: auth(kb) })).json();
  assert.deepEqual(peek.approved, []);
  const r = await call(e, c, "/api/caretaker/result", { method: "POST", body: { check_id, results: [{ id: tok.ids[0], ok: true }] }, headers: auth(kb) });
  assert.equal(r.status, 404);
  assert.equal([...e._store.keys()].filter((k) => k.startsWith(`res:${check_id}`)).length, 0);
});

// ---------- 3. XSS ----------
test("HTML in titles is escaped everywhere it's shown", async () => {
  let mail;
  const e = env({ RESEND_API_KEY: "re_x" }), c = ctx();
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (u, o) => { mail = JSON.parse(o.body); return new Response("{}"); };
  try {
    const key = await createSub(e, { plan: "care", email: "a@b.co" });
    const evil = '<img src=x onerror=alert(1)>"\'><script>x</script>';
    const { check_id } = await checkin(e, c, key, [A("aaaaaaaaaaaa", { title: evil, why: evil })]);
    await c.all();
    assert.ok(!mail.html.includes("<script>") && !mail.html.includes("<img"), "email escaped");
    const [tok] = tokensFor(e, check_id);
    const page = await (await call(e, c, `/a/${tok.t}`)).text();
    assert.ok(!page.includes("<script>x") && !page.includes("<img src=x") && page.includes("&lt;script&gt;"));
  } finally { globalThis.fetch = realFetch; }
});

// ---------- 4. approvals ----------
test("approve: GET/HEAD never approve, POST is idempotent, bad tokens 404, tokens are 128-bit", async () => {
  const e = env(), c = ctx();
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const { check_id } = await checkin(e, c, key);
  const toks = tokensFor(e, check_id);
  assert.equal(toks.length, 3, "one per action + approve-all");
  for (const t of toks) assert.match(t.t, /^[0-9a-f]{32}$/);
  assert.equal(new Set(toks.map((t) => t.t)).size, 3);
  const one = toks.find((t) => t.ids.length === 1);
  await call(e, c, `/a/${one.t}`);
  await call(e, c, `/a/${one.t}`, { method: "HEAD" });
  const approvedKeys = () => [...e._store.keys()].filter((k) => k.startsWith(`apd:${check_id}:`)).map((k) => k.split(":")[2]).sort();
  assert.deepEqual(approvedKeys(), []);
  for (let i = 0; i < 3; i++) await call(e, c, `/a/${one.t}`, { method: "POST" });
  assert.deepEqual(approvedKeys(), one.ids);
  assert.ok((await (await call(e, c, `/a/${one.t}`)).text()).includes("Already approved"));
  for (const bad of ["0".repeat(32), "zz", "../../etc/passwd", one.t.toUpperCase(), one.t + "0"]) {
    const r = await call(e, c, `/a/${bad}`, { method: "POST" });
    assert.ok([404].includes(r.status), bad);
  }
  const all = toks.find((t) => t.ids.length === 2);
  await call(e, c, `/a/${all.t}`, { method: "POST" });
  assert.deepEqual(approvedKeys(), ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]);
});

test("check records and tokens expire (TTL set)", async () => {
  const e = env(), c = ctx();
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const { check_id } = await checkin(e, c, key);
  assert.ok(e._ttl.get(`chk:${check_id}`) > 0);
  for (const t of tokensFor(e, check_id)) assert.ok(e._ttl.get(`ap:${t.t}`) > 0);
  e._store.delete(`chk:${check_id}`);
  const [tok] = tokensFor(e, check_id);
  assert.equal((await call(e, c, `/a/${tok.t}`, { method: "POST" })).status, 404);
});

// ---------- 5. results ----------
test("results: foreign ids ignored, capped at 20, junk tolerated", async () => {
  const e = env(), c = ctx();
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const { check_id } = await checkin(e, c, key);
  const many = Array.from({ length: 50 }, () => ({ id: "aaaaaaaaaaaa", ok: true, error: "x".repeat(5000) }));
  await call(e, c, "/api/caretaker/result", { method: "POST", body: { check_id, results: [{ id: "ffffffffffff", ok: true }, ...many] }, headers: auth(key) });
  const res = [...e._store].filter(([k]) => k.startsWith(`res:${check_id}:`));
  assert.deepEqual(res.map(([k]) => k.split(":")[2]), ["aaaaaaaaaaaa"]);
  assert.ok(JSON.parse(res[0][1]).error.length <= 200);
  for (const junk of ["nope", "{}", JSON.stringify({ check_id, results: "x" }), JSON.stringify({ check_id: null })]) {
    const r = await call(e, c, "/api/caretaker/result", { method: "POST", body: junk, headers: auth(key) });
    assert.ok(r.status < 500, junk);
  }
});

// ---------- 6. input limits ----------
test("check-in: rate limit, oversized, malformed, >20 actions, bad ids", async () => {
  const e = env(), c = ctx();
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const fresh = () => e._store.delete([...e._store.keys()].find((k) => k.startsWith("rlc:")));
  assert.equal((await checkin(e, c, key)).status, 200);
  assert.equal((await checkin(e, c, key)).status, 429);
  fresh();
  const r1 = await call(e, c, "/api/caretaker/checkin", { method: "POST", body: "x".repeat(300000), headers: auth(key) });
  assert.equal(r1.status, 413);
  assert.equal((await call(e, c, "/api/caretaker/checkin", { method: "POST", body: "{bad", headers: auth(key) })).status, 400);
  assert.equal((await checkin(e, c, key, Array.from({ length: 21 }, (_, i) => A(i.toString(16).padStart(12, "0"))))).status, 400);
  const r = await checkin(e, c, key, [A("AAAAAAAAAAAA"), A("short"), A("aaaaaaaaaaaa", { type: "exec" }), { id: "bbbbbbbbbbbb" }, null, 5]);
  assert.equal(r.status, 200);
  assert.equal(r.actions, 0, "all junk actions dropped");
});

// ---------- 7. Stripe ----------
test("stripe: bad/old/wrong-secret signatures rejected", async () => {
  const e = env(), c = ctx();
  const b = JSON.stringify({ type: "checkout.session.completed", data: { object: { mode: "subscription", subscription: "s", customer_details: { email: "a@b.co" } } } });
  for (const h of [{}, { "Stripe-Signature": "t=1,v1=00" }, await sign(b, "whsec_other"), await sign(b, "whsec_test", Math.floor(Date.now() / 1000) - 600)]) {
    assert.equal((await call(e, c, "/api/stripe-webhook", { method: "POST", body: b, headers: h })).status, 400);
  }
  assert.equal([...e._store.keys()].filter((k) => k.startsWith("sub:")).length, 0);
});

test("stripe: metadata plan beats amount, retries dedupe, status transitions, missing email, unknown events", async () => {
  const e = env(), c = ctx();
  const sess = (sub, extra) => ({ type: "checkout.session.completed", data: { object: { mode: "subscription", subscription: sub, amount_total: 1200, customer_details: { email: "a@b.co" }, ...extra } } });
  await hook(e, c, sess("s1", { metadata: { plan: "care_plus" } }));
  await hook(e, c, sess("s1", { metadata: { plan: "care_plus" } }));
  await hook(e, c, sess("s2", { metadata: { plan: "admin" } }));
  await hook(e, c, sess("s3", { customer_details: {} }));
  await hook(e, c, { type: "invoice.paid", data: { object: {} } });
  const subs = Object.fromEntries([...e._store].filter(([k]) => k.startsWith("subid:")).map(([k, h]) => [k.slice(6), JSON.parse(e._store.get(`sub:${h}`))]));
  assert.deepEqual(Object.keys(subs).sort(), ["s1", "s2"]);
  assert.equal(subs.s1.plan, "care_plus");
  assert.equal(subs.s2.plan, "care", "unknown metadata plan falls back by amount");
  const status = async (s) => { await hook(e, c, { type: "customer.subscription.updated", data: { object: { id: "s1", status: s } } }); return JSON.parse(e._store.get(`sub:${e._store.get("subid:s1")}`)).status; };
  assert.equal(await status("past_due"), "active");
  assert.equal(await status("unpaid"), "canceled");
  assert.equal(await status("active"), "active");
  await hook(e, c, { type: "customer.subscription.deleted", data: { object: { id: "s1", status: "canceled" } } });
  assert.equal(JSON.parse(e._store.get(`sub:${e._store.get("subid:s1")}`)).status, "canceled");
  await hook(e, c, { type: "customer.subscription.deleted", data: { object: { id: "never" } } });
});

test("one-time Health Check payments still work next to subscriptions", async () => {
  const e = env(), c = ctx();
  const { id } = await (await call(e, c, "/api/submit", { method: "POST", body: payload })).json();
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("{}", { status: 401 });
  await hook(e, c, { type: "checkout.session.completed", data: { object: { mode: "payment", client_reference_id: id } } });
  await c.all();
  globalThis.fetch = realFetch;
  assert.equal(JSON.parse(e._store.get(`r:${id}`)).paid, true);
  assert.equal([...e._store.keys()].filter((k) => k.startsWith("sub:")).length, 0);
});

// ---------- 8. email failure ----------
test("Resend outage doesn't fail the check-in", async () => {
  const e = env({ RESEND_API_KEY: "re_x" }), c = ctx();
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("rate limited", { status: 429 });
  try {
    const key = await createSub(e, { plan: "care", email: "a@b.co" });
    const r = await checkin(e, c, key);
    const settled = await c.all();
    assert.equal(r.status, 200);
    assert.ok(settled.every((s) => s.status === "fulfilled"), "email error is caught");
  } finally { globalThis.fetch = realFetch; }
});

// ---------- misc ----------
test("admin endpoint: wrong token, bad email, unknown plan", async () => {
  const e = env(), c = ctx();
  const post = (h, b) => call(e, c, "/api/admin/keys", { method: "POST", body: b, headers: h });
  assert.equal((await post({}, { email: "a@b.co" })).status, 401);
  assert.equal((await post(auth("adm-0123456789abcdef"), { email: "nope" })).status, 400);
  assert.equal((await (await post(auth("adm-0123456789abcdef"), { email: "a@b.co", plan: "god" })).json()).plan, "care");
  const noAdmin = env({ ADMIN_TOKEN: "" });
  assert.equal((await worker.fetch(new Request("https://check.test/api/admin/keys", { method: "POST", body: "{}", headers: auth("") }), noAdmin, ctx())).status, 401);
});

test("unknown routes and methods 404, never 500", async () => {
  const e = env(), c = ctx();
  for (const [m, p] of [["GET", "/api/caretaker/checkin"], ["POST", "/api/caretaker/approved"], ["DELETE", "/a/" + "0".repeat(32)], ["GET", "/admin"], ["PUT", "/"]]) {
    const r = await call(e, c, p, { method: m, body: m === "GET" || m === "DELETE" ? undefined : "{}" });
    assert.ok(r.status === 404 || r.status === 405, `${m} ${p} -> ${r.status}`);
  }
});

// ---------- races (KV has no transactions) ----------
test("concurrent approvals and results never lose an approval", async () => {
  const e = env(), c = ctx();
  // Slow KV: every get/put yields, so read-modify-write races show up.
  const g = e.REPORTS.get, p = e.REPORTS.put;
  e.REPORTS.get = async (k) => { await new Promise((r) => setTimeout(r, Math.random() * 5)); return g(k); };
  e.REPORTS.put = async (k, v, o) => { await new Promise((r) => setTimeout(r, Math.random() * 5)); return p(k, v, o); };
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const ids = Array.from({ length: 8 }, (_, i) => `${i}`.repeat(12));
  const { check_id } = await checkin(e, c, key, ids.map((i) => A(i)));
  const toks = tokensFor(e, check_id).filter((t) => t.ids.length === 1);
  await Promise.all([
    ...toks.map((t) => call(e, c, `/a/${t.t}`, { method: "POST" })),
    call(e, c, "/api/caretaker/result", { method: "POST", body: { check_id, results: [{ id: ids[0], ok: false, error: "x" }] }, headers: auth(key) }),
  ]);
  const got = await (await call(e, c, `/api/caretaker/approved?check=${check_id}`, { headers: auth(key) })).json();
  assert.deepEqual(got.approved.sort(), ids.sort());
});

test("short admin tokens are refused even when they match", async () => {
  const e = env({ ADMIN_TOKEN: "short" }), c = ctx();
  const r = await call(e, c, "/api/admin/keys", { method: "POST", body: { email: "a@b.co" }, headers: auth("short") });
  assert.equal(r.status, 401);
});
