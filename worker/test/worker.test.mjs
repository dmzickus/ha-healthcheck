import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker, { verifyStripe, markdown, generate, radarSection } from "../src/index.js";

const payload = JSON.parse(readFileSync(new URL("../../tests/payload.json", import.meta.url)));

function env(extra = {}) {
  const store = new Map();
  return {
    REPORTS: {
      get: async (k) => store.get(k) ?? null,
      put: async (k, v) => void store.set(k, v),
    },
    STRIPE_PAYMENT_LINK: "https://buy.stripe.com/test",
    STRIPE_WEBHOOK_SECRET: "whsec_test",
    ANTHROPIC_API_KEY: "sk-test",
    FREE_MODE: "0",
    _store: store,
    ...extra,
  };
}
const ctx = () => { const p = []; return { waitUntil: (x) => p.push(x), all: () => Promise.all(p) }; };
const post = (path, body, headers = {}) => new Request("https://check.test" + path, { method: "POST", body, headers });

test("submit stores findings and returns summary + checkout", async () => {
  const e = env(), c = ctx();
  const r = await worker.fetch(post("/api/submit", JSON.stringify(payload)), e, c);
  assert.equal(r.status, 200);
  const j = await r.json();
  assert.match(j.url, /\/r\/[0-9a-f-]{36}$/);
  assert.equal(j.summary.score, payload.analysis.score);
  assert.equal(j.summary.top.length, 3);
  assert.ok(j.checkout.includes(`client_reference_id=${j.id}`));
  const page = await (await worker.fetch(new Request(j.url), e, c)).text();
  assert.ok(page.includes("Get the full report"));
});

test("rejects garbage and oversized payloads", async () => {
  const e = env(), c = ctx();
  assert.equal((await worker.fetch(post("/api/submit", "{nope"), e, c)).status, 400);
  assert.equal((await worker.fetch(post("/api/submit", JSON.stringify({ schema: 9 })), e, c)).status, 400);
  assert.equal((await worker.fetch(post("/api/submit", "x".repeat(300000)), e, c)).status, 413);
});

test("stripe signature verification", async () => {
  const body = '{"a":1}', t = Math.floor(Date.now() / 1000);
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode("whsec_test"), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = Buffer.from(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${t}.${body}`))).toString("hex");
  assert.equal(await verifyStripe(body, `t=${t},v1=${sig}`, "whsec_test"), true);
  assert.equal(await verifyStripe(body + " ", `t=${t},v1=${sig}`, "whsec_test"), false);
  assert.equal(await verifyStripe(body, `t=${t - 1000},v1=${sig}`, "whsec_test"), false);
});

test("paid webhook marks record paid; generate writes report", async () => {
  const e = env(), c = ctx();
  const { id } = await (await worker.fetch(post("/api/submit", JSON.stringify(payload)), e, c)).json();
  const evt = JSON.stringify({ type: "checkout.session.completed", data: { object: { client_reference_id: id } } });
  const t = Math.floor(Date.now() / 1000);
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode("whsec_test"), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = Buffer.from(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${t}.${evt}`))).toString("hex");
  // Don't hit the real API: the webhook's own generate() call will fail auth harmlessly; test generate with a fake.
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("{}", { status: 401 });
  const r = await worker.fetch(post("/api/stripe-webhook", evt, { "Stripe-Signature": `t=${t},v1=${sig}` }), e, c);
  await c.all();
  globalThis.fetch = realFetch;
  assert.equal(r.status, 200);
  assert.equal(JSON.parse(e._store.get(`r:${id}`)).paid, true);

  const fake = async () => new Response(JSON.stringify({ content: [{ type: "text", text: "## Fix first\n- **Roku** down" }] }));
  await generate(id, e, fake);
  const page = await (await worker.fetch(new Request(`https://check.test/r/${id}`), e, c)).text();
  assert.ok(page.includes("<h2>Fix first</h2>") && page.includes("<b>Roku</b>"));
});

test("markdown escapes HTML", () => {
  assert.equal(markdown("<script>x</script>"), "<p>&lt;script&gt;x&lt;/script&gt;</p>");
});

test("update_radar section is kept, bounded, and junk dropped", async () => {
  const ur = {
    facts: { install_type: "os", non_admin_users: true, integrations: ["zha", "mqtt"], entity_counts: { light: 3 },
             evil: "x", country: "US".repeat(100) },
    config_checks: { "2026.11|Alert card": [{ file: "dashboards/a.json", line: 4, detail: "Alert card uses `color`", extra: 1 }], bad: "no" },
  };
  const r = radarSection(ur);
  assert.equal(r.facts.install_type, "os");
  assert.equal(r.facts.non_admin_users, true);
  assert.equal(r.facts.evil, undefined);
  assert.equal(r.facts.country.length, 40);
  assert.deepEqual(r.config_checks["2026.11|Alert card"][0], { file: "dashboards/a.json", line: 4, detail: "Alert card uses `color`" });
  assert.equal(r.config_checks.bad, undefined);
  assert.equal(radarSection(null), null);
  assert.equal(radarSection({ facts: "nope" }), null);

  const e = env(), c = ctx();
  const res = await worker.fetch(post("/api/submit", JSON.stringify({ ...payload, update_radar: ur })), e, c);
  const { id } = await res.json();
  const rec = JSON.parse(e._store.get(`r:${id}`));
  assert.equal(rec.update_radar.facts.install_type, "os");
});

test("report always shows the score out of 100", async () => {
  const e = env(), c = ctx();
  const { id } = await (await worker.fetch(post("/api/submit", JSON.stringify(payload)), e, c)).json();
  const rec = JSON.parse(e._store.get(`r:${id}`));
  rec.paid = true;
  e._store.set(`r:${id}`, JSON.stringify(rec));
  const s = Math.round(rec.analysis.score);
  const fake = async () => new Response(JSON.stringify({ content: [{ type: "text", text: `You scored ${s}/105 today.` }] }));
  await generate(id, e, fake);
  assert.ok(JSON.parse(e._store.get(`r:${id}`)).report.includes(`${s}/100`));
});
