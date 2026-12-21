// Report writing: Gemini/Claude order, fallback on no credits or any failure, request shapes, events.
import { test } from "node:test";
import assert from "node:assert/strict";
import { plan, writeReport, GEMINI_DEFAULT } from "../src/writer.js";
import { generate } from "../src/index.js";
import { digest } from "../src/ops.js";

const GEM = "https://generativelanguage.googleapis.com/";
const ANT = "https://api.anthropic.com/";
const gemOk = (text = "## Fix first\n- Roku") => new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text }] }, finishReason: "STOP" }] }));
const antOk = (text = "## Fix first\n- Hue") => new Response(JSON.stringify({ content: [{ type: "text", text }] }));
const noCredits = () => new Response(JSON.stringify({ type: "error", error: { type: "invalid_request_error",
  message: "Your credit balance is too low to access the Anthropic API." } }), { status: 400 });

// Fake fetch: routes by host, records every call.
function fake(routes) {
  const calls = [];
  const f = async (url, init) => {
    calls.push({ url, init, body: JSON.parse(init.body) });
    const r = url.startsWith(GEM) ? routes.gemini : url.startsWith(ANT) ? routes.anthropic : null;
    if (!r) throw new Error("unexpected URL " + url);
    return typeof r === "function" ? r() : r;
  };
  f.calls = calls;
  return f;
}

test("order: Gemini first when REPORT_MODEL=gemini, Claude first otherwise; keyless providers skipped", () => {
  const both = { GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" };
  assert.deepEqual(plan({ ...both, REPORT_MODEL: "gemini" }).map((p) => p.provider), ["gemini", "anthropic"]);
  assert.deepEqual(plan({ ...both, REPORT_MODEL: " Gemini " }).map((p) => p.provider), ["gemini", "anthropic"]);
  assert.deepEqual(plan(both).map((p) => p.provider), ["anthropic", "gemini"]);
  assert.deepEqual(plan({ ...both, REPORT_MODEL: "claude" }).map((p) => p.provider), ["anthropic", "gemini"]);
  assert.deepEqual(plan({ ANTHROPIC_API_KEY: "a", REPORT_MODEL: "gemini" }).map((p) => p.provider), ["anthropic"], "gemini mode without a Gemini key uses Claude");
  assert.deepEqual(plan({ GEMINI_API_KEY: "g" }).map((p) => p.provider), ["gemini"], "no Anthropic key: Gemini");
  assert.deepEqual(plan({}), []);
  assert.equal(plan({ GEMINI_API_KEY: "g" })[0].model, GEMINI_DEFAULT);
  assert.equal(plan({ GEMINI_API_KEY: "g", GEMINI_MODEL: "gemini-x" })[0].model, "gemini-x");
});

test("gemini mode: Gemini writes it; Claude is never called", async () => {
  const f = fake({ gemini: gemOk("# Hello"), anthropic: antOk() });
  const out = await writeReport("FINDINGS: {}", { GEMINI_API_KEY: "g-key", ANTHROPIC_API_KEY: "a", REPORT_MODEL: "gemini" }, f);
  assert.equal(out.text, "# Hello");
  assert.equal(out.by, "gemini/gemini-3.5-flash-lite");
  assert.equal(f.calls.length, 1);
  const c = f.calls[0];
  assert.equal(c.url, `${GEM}v1beta/models/gemini-3.5-flash-lite:generateContent`);
  assert.ok(!c.url.includes("g-key"), "key never in the URL");
  assert.equal(c.init.headers["x-goog-api-key"], "g-key");
  assert.equal(c.body.contents[0].parts[0].text, "FINDINGS: {}");
});

test("Claude out of credits (or any failure) falls back to Gemini", async () => {
  for (const anthropic of [noCredits, () => new Response("overloaded", { status: 529 }), () => { throw new Error("network down"); },
    () => new Response(JSON.stringify({ content: [] }))]) {
    const f = fake({ gemini: gemOk("# From Gemini"), anthropic });
    const out = await writeReport("p", { GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" }, f);
    assert.equal(out.text, "# From Gemini");
    assert.equal(out.errors.length, 1);
    assert.deepEqual(f.calls.map((c) => c.url.startsWith(ANT) ? "anthropic" : "gemini"), ["anthropic", "gemini"]);
  }
  // The credit error is kept for the logs.
  const f = fake({ gemini: gemOk(), anthropic: noCredits });
  assert.match((await writeReport("p", { GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" }, f)).errors[0], /HTTP 400 .*credit balance is too low/);
});

test("Gemini failures (quota, safety block, empty) fall back to Claude in gemini mode", async () => {
  for (const gemini of [() => new Response('{"error":{"code":429}}', { status: 429 }),
    () => new Response(JSON.stringify({ promptFeedback: { blockReason: "SAFETY" } })),
    () => new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text: "  " }] }, finishReason: "STOP" }] }))]) {
    const f = fake({ gemini, anthropic: antOk("# From Claude") });
    const out = await writeReport("p", { GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a", REPORT_MODEL: "gemini" }, f);
    assert.equal(out.text, "# From Claude");
    assert.equal(out.by, "anthropic/claude-sonnet-5-5");
  }
});

test("thought parts are dropped; both failing or no keys throws", async () => {
  const thinking = () => new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text: "plan…", thought: true }, { text: "# Report" }] }, finishReason: "STOP" }] }));
  assert.equal((await writeReport("p", { GEMINI_API_KEY: "g" }, fake({ gemini: thinking }))).text, "# Report");
  await assert.rejects(writeReport("p", { GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" }, fake({ gemini: () => new Response("x", { status: 500 }), anthropic: noCredits })),
    /anthropic\/claude-sonnet-5-5: HTTP 400.*gemini\/gemini-3\.5-flash-lite: HTTP 500/);
  await assert.rejects(writeReport("p", {}, fake({})), /no AI key set/);
});

// ---------- through generate(), as the Worker runs it ----------
function env(extra = {}) {
  const store = new Map();
  return { REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v), list: async ({ prefix } = {}) =>
    ({ keys: [...store.keys()].filter((k) => !prefix || k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }) },
  _store: store, ...extra };
}
const seed = (e, analysis = { score: 70, findings: [{ id: "x", severity: "high", title: "Roku down" }] }) => {
  e._store.set("r:abc", JSON.stringify({ analysis, created: Date.now(), paid: true, report: null }));
  return "abc";
};

test("generate: default config (gemini) writes the report with Gemini and records who wrote it", async () => {
  const e = env({ REPORT_MODEL: "gemini", GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" });
  const f = fake({ gemini: gemOk("## Fix first\n- **Roku** down"), anthropic: noCredits });
  await generate(seed(e), e, f);
  const rec = JSON.parse(e._store.get("r:abc"));
  assert.equal(rec.report, "## Fix first\n- **Roku** down");
  assert.equal(rec.report_by, "gemini/gemini-3.5-flash-lite");
  assert.equal(rec.error, undefined);
  assert.match(f.calls[0].body.contents[0].parts[0].text, /senior Home Assistant consultant[\s\S]*Roku down/);
});

test("generate: both down -> friendly error, retried later; digest flags it", async () => {
  const e = env({ REPORT_MODEL: "gemini", GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" });
  const id = seed(e);
  await generate(id, e, fake({ gemini: () => new Response("x", { status: 503 }), anthropic: noCredits }));
  let rec = JSON.parse(e._store.get("r:abc"));
  assert.equal(rec.report, null);
  assert.equal(rec.error, "Report generation failed. It will retry in a few minutes.");
  const d = await digest(e, Date.now() + 1000);
  assert.ok(d.attention.some((a) => /1 paid reports failed to write/.test(a)), d.attention.join("; "));
  // A reload right away doesn't retry (5 minute gap).
  const calls = fake({ gemini: () => new Response("x", { status: 503 }), anthropic: antOk("# early") });
  await generate(id, e, calls); assert.equal(calls.calls.length, 0);
  // Next try (after the gap) succeeds via the backup.
  rec.last_try = Date.now() - 6 * 60 * 1000; e._store.set("r:abc", JSON.stringify(rec));
  await generate(id, e, fake({ gemini: () => new Response("x", { status: 503 }), anthropic: antOk("# ok") }));
  rec = JSON.parse(e._store.get("r:abc"));
  assert.equal(rec.report, "# ok"); assert.equal(rec.report_by, "anthropic/claude-sonnet-5-5"); assert.equal(rec.error, undefined);
  assert.ok((await digest(e, Date.now() + 1000)).attention.some((a) => /needed the backup AI/.test(a)));
});

test("generate: stack reports use the stack prompt with Gemini too", async () => {
  const e = env({ REPORT_MODEL: "gemini", GEMINI_API_KEY: "g" });
  e._store.set("r:stk", JSON.stringify({ analysis: { kind: "stack", score: 80, findings: [] }, stack_radar: [{ app: "immich" }], paid: true, report: null }));
  const f = fake({ gemini: gemOk("# Stack") });
  await generate("stk", e, f);
  assert.match(f.calls[0].body.contents[0].parts[0].text, /self-hosting consultant[\s\S]*stack_radar/);
  assert.equal(JSON.parse(e._store.get("r:stk")).report, "# Stack");
});


test("generate: at most 3 tries per report, and a global daily cap across everyone", async () => {
  const e = env({ REPORT_MODEL: "gemini", GEMINI_API_KEY: "g", ANTHROPIC_API_KEY: "a" });
  const id = seed(e); const down = fake({ gemini: () => new Response("x", { status: 503 }), anthropic: noCredits });
  for (let i = 0; i < 5; i++) {
    const r = JSON.parse(e._store.get("r:abc")); r.last_try = 0; e._store.set("r:abc", JSON.stringify(r));
    await generate(id, e, down);
  }
  const rec = JSON.parse(e._store.get("r:abc"));
  assert.equal(rec.tries, 3); assert.match(rec.error, /couldn't be written/);

  const e2 = env({ REPORT_MODEL: "gemini", GEMINI_API_KEY: "g", DAILY_REPORTS: "2" });
  const ok = fake({ gemini: gemOk("# r") });
  e2._store.set(`gen:${new Date().toISOString().slice(0, 10)}`, "2");
  await generate(seed(e2), e2, ok);
  assert.equal(ok.calls.length, 0);
  assert.match(JSON.parse(e2._store.get("r:abc")).error, /Too many reports today/);
});
