import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker from "../src/index.js";
import { sendEmail, weeklyEmail } from "../src/caretaker.js";

const payload = JSON.parse(readFileSync(new URL("../../tests/payload.json", import.meta.url)));
const actions = [
  { id: "aaaaaaaaaaaa", type: "remove_orphans", title: "Remove 3 leftover entities", why: "gone", risk: "low", reversible: false, target: { entity_ids: ["x"] } },
  { id: "bbbbbbbbbbbb", type: "create_backup", title: "Make a backup now", why: "old", risk: "none", reversible: false },
  { id: "cccccccccccc", type: "rm_rf", title: "evil", why: "" },
];

function env(extra = {}) {
  const store = new Map();
  return {
    REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v) },
    ADMIN_TOKEN: "adm-0123456789abcdef", STRIPE_WEBHOOK_SECRET: "whsec_test", FREE_MODE: "0", _store: store, ...extra,
  };
}
const ctx = () => { const p = []; return { waitUntil: (x) => p.push(x), all: () => Promise.all(p) }; };
const req = (path, { method = "GET", body, headers = {} } = {}) =>
  new Request("https://check.test" + path, { method, body: body && JSON.stringify(body), headers });

async function signup(e, c, plan = "care") {
  const r = await worker.fetch(req("/api/admin/keys", { method: "POST", body: { plan, email: "a@b.co" }, headers: { Authorization: "Bearer adm-0123456789abcdef" } }), e, c);
  return (await r.json()).key;
}

test("admin keys need the admin token", async () => {
  const e = env(), c = ctx();
  const r = await worker.fetch(req("/api/admin/keys", { method: "POST", body: { email: "a@b.co" }, headers: { Authorization: "Bearer nope" } }), e, c);
  assert.equal(r.status, 401);
  assert.match(await signup(e, c), /^ct_[0-9a-f]{32}$/);
});

test("full flow: checkin -> email links -> confirm page -> approve -> add-on polls -> result", async () => {
  const e = env(), c = ctx();
  const key = await signup(e, c);
  const auth = { Authorization: `Bearer ${key}` };
  assert.equal((await worker.fetch(req("/api/caretaker/checkin", { method: "POST", body: { ...payload, actions } }), e, c)).status, 401);

  const r = await worker.fetch(req("/api/caretaker/checkin", { method: "POST", body: { ...payload, actions }, headers: auth }), e, c);
  const { check_id, actions: n } = await r.json();
  assert.equal(n, 2, "unknown action type dropped");
  const chk = JSON.parse(e._store.get(`chk:${check_id}`));
  assert.ok(!JSON.stringify(chk).includes("\"target\""), "targets never stored");

  // rate limit
  assert.equal((await worker.fetch(req("/api/caretaker/checkin", { method: "POST", body: { ...payload, actions }, headers: auth }), e, c)).status, 429);

  const tok = [...e._store.entries()].find(([k, v]) => k.startsWith("ap:") && JSON.parse(v).ids.length === 1 && JSON.parse(v).ids[0] === "aaaaaaaaaaaa")[0].slice(3);
  // GET only shows the page (link scanners can't approve)
  const page = await (await worker.fetch(req(`/a/${tok}`), e, c)).text();
  assert.ok(page.includes("Remove 3 leftover entities") && page.includes("<form method=\"post\">"));
  let poll = await (await worker.fetch(req(`/api/caretaker/approved?check=${check_id}`, { headers: auth }), e, c)).json();
  assert.deepEqual(poll.approved, []);

  await worker.fetch(req(`/a/${tok}`, { method: "POST" }), e, c);
  poll = await (await worker.fetch(req(`/api/caretaker/approved?check=${check_id}`, { headers: auth }), e, c)).json();
  assert.deepEqual(poll.approved, ["aaaaaaaaaaaa"]);

  // another subscriber can't read this check
  const other = await signup(e, c);
  const leak = await (await worker.fetch(req(`/api/caretaker/approved?check=${check_id}`, { headers: { Authorization: `Bearer ${other}` } }), e, c)).json();
  assert.deepEqual(leak.approved, []);

  await worker.fetch(req("/api/caretaker/result", { method: "POST", body: { check_id, results: [{ id: "aaaaaaaaaaaa", ok: true, changed: 3 }] }, headers: auth }), e, c);
  poll = await (await worker.fetch(req(`/api/caretaker/approved?check=${check_id}`, { headers: auth }), e, c)).json();
  assert.deepEqual(poll.approved, [], "applied actions aren't handed out again");
});

test("stripe subscription creates a key; cancel deactivates it", async () => {
  const e = env(), c = ctx();
  const sign = async (evt) => {
    const t = Math.floor(Date.now() / 1000);
    const k = await crypto.subtle.importKey("raw", new TextEncoder().encode("whsec_test"), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    const sig = Buffer.from(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(`${t}.${evt}`))).toString("hex");
    return { "Stripe-Signature": `t=${t},v1=${sig}` };
  };
  const hook = async (o) => { const evt = JSON.stringify(o); return worker.fetch(new Request("https://check.test/api/stripe-webhook", { method: "POST", body: evt, headers: await sign(evt) }), e, c); };
  await hook({ type: "checkout.session.completed", data: { object: { mode: "subscription", subscription: "sub_1", amount_total: 2900, customer_details: { email: "x@y.co" } } } });
  await hook({ type: "checkout.session.completed", data: { object: { mode: "subscription", subscription: "sub_1", amount_total: 2900, customer_details: { email: "x@y.co" } } } });
  const subs = [...e._store.keys()].filter((k) => k.startsWith("sub:"));
  assert.equal(subs.length, 1, "retried webhook doesn't make a second key");
  assert.equal(JSON.parse(e._store.get(subs[0])).plan, "care_plus");
  await hook({ type: "customer.subscription.deleted", data: { object: { id: "sub_1", status: "canceled" } } });
  assert.equal(JSON.parse(e._store.get(subs[0])).status, "canceled");
});

test("emails: escaping, plan-specific footer, resend call", async () => {
  const a = { score: 60, findings: [{ severity: "high", title: "<b>bad</b>" }] };
  const m = weeklyEmail({}, "https://o", { plan: "care" }, a, 52, [{ id: "a", title: "T", why: "W", risk: "low", reversible: true }], { a: "t1" }, null);
  assert.ok(m.html.includes("&lt;b&gt;bad") && m.html.includes("up from 52") && m.html.includes("https://o/a/t1") && m.html.includes("Caretaker+ adds"));
  let sent;
  await sendEmail({ RESEND_API_KEY: "re_x" }, "a@b.co", "s", "h", async (u, o) => { sent = [u, JSON.parse(o.body)]; return new Response("{}"); });
  assert.equal(sent[0], "https://api.resend.com/emails");
  assert.equal(sent[1].reply_to, "builds@spotty-connection.fun");
});

test("landing shows plans and builds email", async () => {
  const t = await (await worker.fetch(req("/"), env({ STRIPE_LINK_CARE: "https://buy.stripe.com/c" }), ctx())).text();
  assert.ok(t.includes("$12/mo") && t.includes("$29/mo") && t.includes("builds@spotty-connection.fun") && t.includes("https://buy.stripe.com/c"));
});
