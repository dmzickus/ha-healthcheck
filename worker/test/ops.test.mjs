// Hands-off operations: kill switch, breaker, digest, key recovery, pages.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker from "../src/index.js";
import { createSub } from "../src/caretaker.js";
import { event, runBreaker, digest, scheduled, getPolicy, setPolicy, versionTooOld } from "../src/ops.js";

const payload = JSON.parse(readFileSync(new URL("../../tests/payload.json", import.meta.url)));
const ADMIN = "adm-0123456789abcdef";
const A = (id, type = "remove_orphans") => ({ id, type, title: `Fix ${id}`, why: "w", risk: "low", reversible: false });

function env(extra = {}) {
  const store = new Map(), meta = new Map();
  const mails = [];
  const e = {
    REPORTS: {
      get: async (k) => store.get(k) ?? null,
      put: async (k, v, o) => { store.set(k, v); if (o?.metadata) meta.set(k, o.metadata); },
      delete: async (k) => { store.delete(k); meta.delete(k); },
      list: async ({ prefix = "", cursor } = {}) => {
        const all = [...store.keys()].filter((k) => k.startsWith(prefix)).sort();
        const start = cursor ? +cursor : 0, page = all.slice(start, start + 2); // tiny pages to exercise pagination
        return { keys: page.map((name) => ({ name, metadata: meta.get(name) })), list_complete: start + 2 >= all.length, cursor: String(start + 2) };
      },
    },
    ADMIN_TOKEN: ADMIN, STRIPE_WEBHOOK_SECRET: "whsec_test", FREE_MODE: "0", RESEND_API_KEY: "re_x", OPS_EMAIL: "ops@example.com",
    _store: store, _mails: mails, ...extra,
  };
  return e;
}
// Capture outgoing email instead of calling Resend.
const realFetch = globalThis.fetch;
function captureMail(e) {
  globalThis.fetch = async (u, o) => { if (String(u).includes("resend")) e._mails.push(JSON.parse(o.body)); return new Response("{}"); };
}
test.afterEach(() => { globalThis.fetch = realFetch; });
const ctx = () => { const p = []; return { waitUntil: (x) => p.push(x), all: () => Promise.allSettled(p) }; };
const call = (e, c, path, { method = "GET", body, headers = {} } = {}) =>
  worker.fetch(new Request("https://check.test" + path, { method, body: typeof body === "string" || body instanceof URLSearchParams ? body : body && JSON.stringify(body), headers }), e, c);
const auth = (k, v = "0.4.0") => ({ Authorization: `Bearer ${k}`, "X-Addon-Version": v });
const admin = { Authorization: `Bearer ${ADMIN}` };
async function checkin(e, c, key, actions, v) {
  const r = await call(e, c, "/api/caretaker/checkin", { method: "POST", body: { ...payload, actions }, headers: auth(key, v) });
  await c.all();
  return { status: r.status, ...(await r.json()) };
}
const freshRL = (e) => [...e._store.keys()].filter((k) => k.startsWith("rlc:")).forEach((k) => e._store.delete(k));
const linkTokens = (html) => [...html.matchAll(/\/a\/([0-9a-f]{32})/g)].map((m) => m[1]);

// ---------- policy ----------
test("policy: defaults open, admin-only, sanitized, fails closed on corrupt config", async () => {
  const e = env(), c = ctx();
  assert.deepEqual(await getPolicy(e), { paused: false, reason: null, disabled_types: [], min_version: null, min_stack_version: null });
  assert.equal((await call(e, c, "/api/admin/policy", { method: "POST", body: { paused: true } })).status, 401);
  const r = await (await call(e, c, "/api/admin/policy", { method: "POST", body: { paused: 1, reason: "x".repeat(500), disabled_types: ["remove_orphans", "rm -rf", "remove_orphans"], min_version: "1.0" }, headers: admin })).json();
  assert.equal(r.paused, true);
  assert.equal(r.reason.length, 200);
  assert.deepEqual(r.disabled_types, ["remove_orphans"]);
  assert.equal(r.min_version, null, "only full x.y.z accepted");
  assert.deepEqual(await (await call(e, c, "/api/admin/policy", { headers: admin })).json(), await getPolicy(e));
  e._store.set("cfg:policy", "{corrupt");
  assert.equal((await getPolicy(e)).paused, true, "fail closed");
});

test("versionTooOld", () => {
  const p = { min_version: "0.4.2" };
  assert.equal(versionTooOld(p, "0.4.1"), true);
  assert.equal(versionTooOld(p, "0.4.2"), false);
  assert.equal(versionTooOld(p, "0.10.0"), false);
  assert.equal(versionTooOld(p, null), true);
  assert.equal(versionTooOld({ min_version: null }, null), false);
});

test("kill switch: paused -> no approve links, notice in email, approved [] even if approved before", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const r1 = await checkin(e, c, key, [A("aaaaaaaaaaaa"), A("bbbbbbbbbbbb", "create_backup")]);
  const toks = linkTokens(e._mails.at(-1).html);
  await call(e, c, `/a/${toks[0]}`, { method: "POST" });
  await setPolicy(e, { paused: true, reason: "HA 2027.1 changed something, checking" });
  const poll = await (await call(e, c, `/api/caretaker/approved?check=${r1.check_id}`, { headers: auth(key) })).json();
  assert.deepEqual(poll.approved, []);
  assert.equal(poll.policy.paused, true);
  freshRL(e);
  const r2 = await checkin(e, c, key, [A("aaaaaaaaaaaa")]);
  assert.equal(r2.policy.paused, true);
  const mail = e._mails.at(-1).html;
  assert.equal(linkTokens(mail).length, 0);
  assert.ok(mail.includes("HA 2027.1 changed something"));
});

test("kill switch: disabled type gets no link and is filtered from approvals", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const { check_id } = await checkin(e, c, key, [A("aaaaaaaaaaaa", "remove_orphans"), A("bbbbbbbbbbbb", "create_backup")]);
  for (const t of linkTokens(e._mails.at(-1).html)) await call(e, c, `/a/${t}`, { method: "POST" });
  await setPolicy(e, { disabled_types: ["remove_orphans"] });
  const poll = await (await call(e, c, `/api/caretaker/approved?check=${check_id}`, { headers: auth(key) })).json();
  assert.deepEqual(poll.approved, ["bbbbbbbbbbbb"]);
  freshRL(e);
  await checkin(e, c, key, [A("aaaaaaaaaaaa", "remove_orphans"), A("bbbbbbbbbbbb", "create_backup")]);
  const mail = e._mails.at(-1).html;
  assert.equal(linkTokens(mail).length, 1, "only the allowed fix gets a link (no approve-all for one)");
  assert.ok(mail.includes("temporarily turned off") && !mail.includes("Fix aaaaaaaaaaaa"));
});

test("min add-on version: old add-ons get no links and no approvals", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  await setPolicy(e, { min_version: "0.4.1" });
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  const { check_id } = await checkin(e, c, key, [A("aaaaaaaaaaaa")], "0.4.0");
  assert.equal(linkTokens(e._mails.at(-1).html).length, 0);
  assert.ok(e._mails.at(-1).html.includes("Update the HA Health Check add-on to 0.4.1"));
  const poll = await (await call(e, c, `/api/caretaker/approved?check=${check_id}`, { headers: auth(key, "0.4.0") })).json();
  assert.deepEqual(poll.approved, []);
});

test("canceled subscription: polls get nothing and a paused policy explaining why", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  const key = await createSub(e, { plan: "care", email: "a@b.co", sub_id: "s1" });
  const { check_id } = await checkin(e, c, key, [A("aaaaaaaaaaaa")]);
  await call(e, c, `/a/${linkTokens(e._mails.at(-1).html)[0]}`, { method: "POST" });
  const h = e._store.get("subid:s1");
  e._store.set(`sub:${h}`, JSON.stringify({ ...JSON.parse(e._store.get(`sub:${h}`)), status: "canceled" }));
  const poll = await (await call(e, c, `/api/caretaker/approved?check=${check_id}`, { headers: auth(key) })).json();
  assert.deepEqual(poll.approved, []);
  assert.match(poll.policy.reason, /isn't active/);
});

// ---------- breaker ----------
test("breaker: trips on repeated failures, ignores 'no longer needed', alerts once", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  const now = Date.now();
  for (let i = 0; i < 2; i++) await event(e, "fix", { t: "remove_orphans", ok: false, error: "Unauthorized" }, now - 1000 * i);
  await event(e, "fix", { t: "remove_orphans", ok: true, changed: 3 }, now);
  for (let i = 0; i < 5; i++) await event(e, "fix", { t: "reload_integration", ok: false, error: "no longer needed" }, now);
  await event(e, "fix", { t: "create_backup", ok: false, error: "x" }, now - 3 * 86400000); // too old
  const r = await runBreaker(e, c, now);
  assert.deepEqual(r.tripped, ["remove_orphans"]);
  assert.deepEqual((await getPolicy(e)).disabled_types, ["remove_orphans"]);
  assert.equal(e._mails.length, 1);
  assert.equal(e._mails[0].to[0], "ops@example.com");
  assert.ok(e._mails[0].html.includes("Unauthorized (2)"));
  assert.deepEqual((await runBreaker(e, c, now)).tripped, [], "already off: no second alert");
  assert.equal(e._mails.length, 1);
});

test("breaker: below threshold does nothing", async () => {
  const e = env(), c = ctx();
  const now = Date.now();
  await event(e, "fix", { t: "create_backup", ok: false, error: "x" }, now);
  await event(e, "fix", { t: "create_backup", ok: false, error: "x" }, now);
  for (let i = 0; i < 6; i++) await event(e, "fix", { t: "disable_dead_entities", ok: i > 1 }, now); // 2/6 = 33%
  assert.deepEqual((await runBreaker(e, c, now)).tripped, []);
});

test("results from add-ons feed the breaker end to end", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  for (let n = 0; n < 3; n++) {
    const key = await createSub(e, { plan: "care", email: `u${n}@b.co` });
    const { check_id } = await checkin(e, c, key, [A("aaaaaaaaaaaa", "disable_dead_entities")]);
    await call(e, c, "/api/caretaker/result", { method: "POST", body: { check_id, results: [{ id: "aaaaaaaaaaaa", ok: false, error: "boom" }] }, headers: auth(key) });
  }
  assert.deepEqual((await runBreaker(e, c)).tripped, ["disable_dead_entities"]);
});

// ---------- digest / cron ----------
test("digest counts subs from metadata and flags attention", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  await createSub(e, { plan: "care", email: "a@b.co" });
  await createSub(e, { plan: "care_plus", email: "b@b.co" });
  const k3 = await createSub(e, { plan: "care", email: "c@b.co", sub_id: "s3" });
  await event(e, "signup", { plan: "care" });
  await event(e, "email_fail", { what: "weekly" });
  let d = await digest(e);
  assert.equal(d.subs.active, 3);
  assert.equal(d.subs.mrr, 12 + 29 + 12);
  assert.ok(d.subject.startsWith("⚠") && d.html.includes("emails failed"));
  await setPolicy(e, { paused: true, reason: "maintenance" });
  d = await digest(e);
  assert.ok(d.html.includes("PAUSED"));
  assert.ok(k3);
});

test("cron: breaker every hour, digest only at the digest hour", async () => {
  const e = env({ DIGEST_HOUR_UTC: "13" }), c = ctx();
  captureMail(e);
  const at = (h) => Date.UTC(2026, 11, 19, h, 17);
  assert.equal((await scheduled(e, c, at(12))).digest, undefined);
  assert.equal(e._mails.length, 0);
  const r = await scheduled(e, c, at(13));
  assert.ok(r.digest);
  assert.equal(e._mails.length, 1);
  const noOps = env({ OPS_EMAIL: "" });
  assert.equal((await scheduled(noOps, c, at(13))).digest, undefined);
});

test("admin stats endpoint", async () => {
  const e = env(), c = ctx();
  assert.equal((await call(e, c, "/api/admin/stats")).status, 401);
  const s = await (await call(e, c, "/api/admin/stats", { headers: admin })).json();
  assert.ok("policy" in s && "subs" in s && "fixes" in s);
});

// ---------- lost key ----------
const form = (email) => ({ method: "POST", body: new URLSearchParams({ email }), headers: { "Content-Type": "application/x-www-form-urlencoded" } });

test("key recovery: rotates, old key dies, new key works, no enumeration, rate limited", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  const old = await createSub(e, { plan: "care_plus", email: "Me@Example.com", sub_id: "s9" });
  const unknown = await (await call(e, c, "/key", form("nobody@example.com"))).text();
  const known = await (await call(e, c, "/key", form("me@example.com"))).text();
  await c.all();
  const strip = (s) => s.replace(/<[^>]+>/g, "");
  assert.equal(strip(unknown).includes("If that email"), true);
  assert.equal(strip(unknown), strip(known), "same answer either way");
  assert.equal(e._mails.length, 1);
  const newKey = e._mails[0].html.match(/ct_[0-9a-f]{32}/)[0];
  assert.notEqual(newKey, old);
  freshRL(e);
  assert.equal((await checkin(e, c, old, [])).status, 401, "old key dead");
  freshRL(e);
  assert.equal((await checkin(e, c, newKey, [])).status, 200, "new key works");
  const h = e._store.get("subid:s9");
  assert.equal(JSON.parse(e._store.get(`sub:${h}`)).plan, "care_plus", "plan + stripe link kept");
  await call(e, c, "/key", form("me@example.com"));
  await c.all();
  assert.equal(e._mails.filter((m) => m.subject.startsWith("Your new")).length, 1, "rate limited");
  assert.equal((await call(e, c, "/key", form("not-an-email"))).status, 400);
});

test("key recovery: canceled subscriptions don't get keys", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  await createSub(e, { plan: "care", email: "gone@example.com", sub_id: "sx", extra: { status: "canceled" } });
  await call(e, c, "/key", form("gone@example.com"));
  await c.all();
  assert.equal(e._mails.length, 0);
});

// ---------- lifecycle emails + pages ----------
test("cancel sends one goodbye email; reactivation doesn't", async () => {
  const e = env(), c = ctx();
  captureMail(e);
  await createSub(e, { plan: "care", email: "a@b.co", sub_id: "s1" });
  const hook = async (o) => {
    const b = JSON.stringify(o), t = Math.floor(Date.now() / 1000);
    const k = await crypto.subtle.importKey("raw", new TextEncoder().encode("whsec_test"), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    const sig = Buffer.from(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(`${t}.${b}`))).toString("hex");
    await call(e, c, "/api/stripe-webhook", { method: "POST", body: b, headers: { "Stripe-Signature": `t=${t},v1=${sig}` } });
    await c.all();
  };
  await hook({ type: "customer.subscription.updated", data: { object: { id: "s1", status: "unpaid" } } });
  await hook({ type: "customer.subscription.deleted", data: { object: { id: "s1", status: "canceled" } } });
  await hook({ type: "customer.subscription.updated", data: { object: { id: "s1", status: "active" } } });
  assert.deepEqual(e._mails.map((m) => m.subject), ["Your Caretaker subscription has ended"]);
});

test("pages: terms, privacy, key, landing links; emails carry manage link", async () => {
  const e = env({ STRIPE_PORTAL_LINK: "https://billing.stripe.com/p/login/x" }), c = ctx();
  captureMail(e);
  for (const p of ["/terms", "/privacy", "/key"]) {
    const r = await call(e, c, p);
    assert.equal(r.status, 200, p);
  }
  const terms = await (await call(e, c, "/terms")).text();
  assert.ok(terms.includes("as is") && terms.includes("3 months") && terms.includes("only after you approve") && terms.includes("Dylan Zickus") && terms.includes("fully automated") && terms.includes("Massachusetts"));
  const land = await (await call(e, c, "/")).text();
  assert.ok(land.includes('href="/terms"') && land.includes("billing.stripe.com"));
  const key = await createSub(e, { plan: "care", email: "a@b.co" });
  await checkin(e, c, key, []);
  assert.ok(e._mails.at(-1).html.includes("Manage or cancel"));
});

test("digest: launch line counts checks, reports, cap hits and lists beta requests (escaped)", async () => {
  const e = env(); const now = Date.now();
  await event(e, "check", { kind: "ha", score: 80 }, now - 1000);
  await event(e, "check", { kind: "ha", score: 60 }, now - 900);
  await event(e, "report_capped", {}, now - 800);
  await event(e, "beta", { email: "fan@example.com", note: "<i>zigbee</i>" }, now - 700);
  const d = await digest(e, now);
  assert.match(d.html, /2 health checks run/); assert.match(d.html, /1 beta requests/);
  assert.match(d.html, /fan@example\.com: &lt;i&gt;zigbee/);
  assert.ok(d.attention.some((a) => /daily cap/.test(a)));
  assert.match(d.subject, /2 checks, 1 beta requests/);
});
