import { test } from "node:test";
import assert from "node:assert/strict";
import { step, parseMove, cleanMove, buildPrompt, DAILY_STEPS } from "../src/agent.js";
import { sha256 } from "../src/caretaker.js";

const KEY = "ct_" + "a".repeat(32);

async function env(sub = { plan: "care", status: "active" }, extra = {}) {
  const store = new Map();
  if (sub) store.set(`sub:${await sha256(KEY)}`, JSON.stringify(sub));
  return {
    REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v), list: async () => ({ keys: [] }) },
    GEMINI_API_KEY: "g", REPORT_MODEL: "gemini", _store: store, ...extra,
  };
}
const ctx = () => ({ waitUntil: () => {} });
const req = (body, key = KEY, headers = {}) => new Request("https://check.test/api/agent/step", {
  method: "POST", body: typeof body === "string" ? body : JSON.stringify(body),
  headers: { Authorization: `Bearer ${key}`, "X-Addon-Version": "0.6.0", ...headers } });
const gem = (text, seen = []) => async (_u, init) => {
  seen.push(JSON.parse(init.body).contents[0].parts[0].text);
  return new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text }] }, finishReason: "STOP" }] }));
};
const BODY = { messages: [{ role: "user", content: "overview" }], tools: { read: { get_entity: { about: "x", args: { entity_id: "str" } } },
  write: { set_entity: { about: "y", risk: "low", args: {} }, rm_rf: { about: "evil", risk: "none" } } }, reads_left: 5 };

test("needs an active Caretaker key", async () => {
  assert.equal((await step(req(BODY, "nope"), await env(), ctx())).status, 401);
  assert.equal((await step(req(BODY), await env(null), ctx())).status, 403);
  assert.equal((await step(req(BODY), await env({ plan: "care", status: "canceled" }), ctx())).status, 403);
});

test("kill switch stops the agent", async () => {
  const e = await env();
  e._store.set("cfg:policy", JSON.stringify({ paused: true, reason: "maintenance" }));
  const r = await step(req(BODY), e, ctx(), gem("{}"));
  assert.equal(r.status, 503);
});

test("returns read calls, only allowed tools", async () => {
  const seen = [];
  const r = await step(req(BODY), await env(), ctx(), gem('```json\n{"type":"calls","calls":[{"tool":"get_entity","args":{"entity_id":"light.x"}},{"tool":"shell","args":{"cmd":"rm"}}]}\n```', seen));
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { type: "calls", calls: [{ tool: "get_entity", args: { entity_id: "light.x" } }] });
  // the prompt only offers allowlisted tools, even if the add-on sends more
  assert.ok(seen[0].includes("set_entity") && !seen[0].includes("rm_rf"));
});

test("plans keep only write tools; empty plan becomes done", async () => {
  let r = await step(req(BODY), await env(), ctx(), gem('{"type":"plan","summary":"s","steps":[{"tool":"set_entity","args":{"entity_ids":["light.a"],"disabled":true},"why":"w"},{"tool":"get_entity","args":{}}],"needs_human":["plug in the roomba"]}'));
  let j = await r.json();
  assert.equal(j.type, "plan");
  assert.equal(j.steps.length, 1);
  assert.deepEqual(j.needs_human, ["plug in the roomba"]);
  r = await step(req(BODY), await env(), ctx(), gem('{"type":"plan","summary":"all good","steps":[]}'));
  assert.deepEqual(await r.json(), { type: "done", message: "all good" });
});

test("retries once on junk, then 502", async () => {
  let n = 0;
  const f = async () => { n++; return new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text: n === 1 ? "sure!" : '{"type":"done","message":"ok"}' }] } }] })); };
  const r = await step(req(BODY), await env(), ctx(), f);
  assert.equal((await r.json()).type, "done");
  const bad = await step(req(BODY), await env(), ctx(), gem("no json here"));
  assert.equal(bad.status, 502);
});

test("daily budget", async () => {
  const e = await env();
  e._store.set(`ab:${await sha256(KEY)}:${new Date().toISOString().slice(0, 10)}`, String(DAILY_STEPS.care));
  assert.equal((await step(req(BODY), e, ctx(), gem('{"type":"done"}'))).status, 429);
});

test("parseMove handles strings with braces", () => {
  assert.deepEqual(parseMove('x {"type":"done","message":"use {curly} \\"q\\""} y'), { type: "done", message: 'use {curly} "q"' });
  assert.throws(() => cleanMove({ type: "rm" }));
});

test("prompt marks read budget exhausted", () => {
  assert.ok(buildPrompt({ ...BODY, reads_left: 0 }).includes("make your plan or say done now"));
});
