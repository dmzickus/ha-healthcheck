import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker, { validate, stackRadar, generate } from "../src/index.js";
import { validateActions, weeklyEmail } from "../src/caretaker.js";

const payload = JSON.parse(readFileSync(new URL("../../tests/stack-payload.json", import.meta.url)));

function env(extra = {}) {
  const store = new Map();
  return { REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v) },
    STRIPE_PAYMENT_LINK: "https://buy.stripe.com/test", ANTHROPIC_API_KEY: "sk-test", FREE_MODE: "0", _store: store, ...extra };
}
const ctx = () => { const p = []; return { waitUntil: (x) => p.push(x), all: () => Promise.all(p) }; };
const post = (path, body) => new Request("https://check.test" + path, { method: "POST", body });

test("stack payload validates as kind=stack", () => {
  const a = validate(payload);
  assert.equal(a.kind, "stack");
  assert.equal(a.container_count, 11);
  assert.equal(a.services.immich, "2.1.0");
  assert.ok(a.findings.length > 10);
  assert.equal(validate({ ...payload, kind: undefined }).kind, undefined);
});

test("stack radar is bounded and drops junk", () => {
  const r = stackRadar(payload.stack_radar);
  assert.equal(r.immich.verdict, "read_first");
  assert.ok(r.immich.notes["3.0.0"][0].includes("IMMICH_MACHINE_LEARNING_URL"));
  const junk = stackRadar({ evil: { verdict: "current" }, immich: { verdict: "pwned" },
    jellyfin: { verdict: "behind", running: "x".repeat(500), url: "https://evil.example/" } });
  assert.deepEqual(Object.keys(junk), ["jellyfin"]);
  assert.equal(junk.jellyfin.running.length, 40);
  assert.equal(junk.jellyfin.url, null);
  assert.equal(stackRadar("nope"), null);
});

test("submit -> free page shows stack score and Stack Radar; paid report uses the stack prompt", async () => {
  const e = env(), c = ctx();
  const r = await worker.fetch(post("/api/submit", JSON.stringify(payload)), e, c);
  const j = await r.json();
  const page = await (await worker.fetch(new Request(j.url), e, c)).text();
  assert.match(page, /Stack score \d+\/100/);
  assert.match(page, /Stack Radar/);
  assert.match(page, /read first/);
  // paid -> generate
  const rec = JSON.parse(e._store.get(`r:${j.id}`)); rec.paid = true; e._store.set(`r:${j.id}`, JSON.stringify(rec));
  let sent;
  await generate(j.id, e, async (_u, init) => { sent = JSON.parse(init.body); return { ok: true, json: async () => ({ content: [{ type: "text", text: "# Done" }] }) }; });
  const prompt = sent.messages[0].content;
  assert.match(prompt, /self-hosting consultant/);
  assert.match(prompt, /stack_radar/);
  assert.equal(JSON.parse(e._store.get(`r:${j.id}`)).report, "# Done");
});

test("caretaker accepts stack fix types and words the email for a stack", () => {
  const acts = validateActions([{ id: "a1b2c3d4e5f6", type: "restart_container", title: "Restart Radarr", why: "unhealthy", risk: "none" },
    { id: "a1b2c3d4e5f7", type: "rm_rf", title: "x", why: "y" }]);
  assert.equal(acts.length, 1);
  const m = weeklyEmail({}, "https://check.test", { plan: "care" }, validate(payload), 50, acts, { a1b2c3d4e5f6: "t" }, null);
  assert.match(m.subject, /Stack score/);
  assert.match(m.html, /Your stack:/);
});

test("stack check-ins aren't blocked by the add-on's min_version, and get stack fix links", async () => {
  const { createSub } = await import("../src/caretaker.js");
  const { setPolicy } = await import("../src/ops.js");
  const e = env(), c = ctx();
  const key = await createSub(e, { plan: "care", email: "a@b.c" });
  await setPolicy(e, { min_version: "9.9.9" });
  const acts = [{ id: "a1b2c3d4e5f6", type: "restart_container", title: "Restart Radarr", why: "unhealthy", risk: "none" }];
  const r = await worker.fetch(new Request("https://check.test/api/caretaker/checkin", { method: "POST",
    headers: { Authorization: `Bearer ${key}`, "X-Stack-Version": "0.1.0" }, body: JSON.stringify({ ...payload, actions: acts }) }), e, c);
  assert.equal(r.status, 200);
  const keys = [...e._store.keys()];
  assert.ok(keys.some((k) => k.startsWith("ap:")), "approve link created for the stack fix");
  // Same HA-style check-in without a stack header is gated.
  [...e._store.keys()].filter((k) => k.startsWith("rlc:") || k.startsWith("ap:")).forEach((k) => e._store.delete(k));
  await worker.fetch(new Request("https://check.test/api/caretaker/checkin", { method: "POST",
    headers: { Authorization: `Bearer ${key}`, "X-Addon-Version": "0.4.0" }, body: JSON.stringify({ ...payload, actions: acts }) }), e, c);
  assert.ok(![...e._store.keys()].some((k) => k.startsWith("ap:")));
});
