import { test } from "node:test";
import assert from "node:assert/strict";
import worker, { radarBundle } from "../src/index.js";
import { evaluate, decide, verdicts, renderRadar } from "../src/radar.js";

const bundle = {
  latest: "2026.12",
  versions: {
    "2026.11": { channel: "stable", changes: [
      { title: "Calendar and Sun", domains: ["calendar", "sun"], summary: "Offsets flip.", kind: "breaking", applies_if: ["yaml_config"] },
      { title: "Holiday and Workday", domains: ["holiday"], summary: "Sweden Sundays.", kind: "narrow", applies_if: ["country=SE"] },
      { title: "Entity names", domains: [], summary: "Longer names.", kind: "cosmetic", applies_if: [] },
      { title: "Hue", domains: ["hue"], summary: "None effect gone.", kind: "breaking", applies_if: [] },
    ] },
    "2026.12": { channel: "beta", changes: [
      { title: "ESPHome", domains: ["esphome"], summary: "Timers move.", kind: "breaking", applies_if: ["entity_domain:assist_satellite"] },
      { title: "Fitbit", domains: ["fitbit"], summary: "Removed.", kind: "breaking", applies_if: [] },
    ] },
  },
};
const ur = {
  facts: { ha_version: "2026.10.4", integrations: ["sun", "holiday", "esphome", "fitbit"], country: "US", entity_counts: { assist_satellite: 0 }, yaml_config: true },
  config_checks: { "2026.11|Calendar and Sun": [{ file: "automations.yaml", line: 12, detail: "sun trigger with offset" }] },
};
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

test("evaluate: known, false, unknown", () => {
  assert.equal(evaluate("country=SE", { country: "US" }), false);
  assert.equal(evaluate("entity_domain:assist_satellite", { entity_counts: { assist_satellite: 2 } }), true);
  assert.equal(evaluate("non_admin_users", {}), null);
  assert.equal(evaluate("app:matter_hub", { apps: ["Home Assistant Matter Hub"] }), true);
  assert.equal(evaluate("made_up", { x: 1 }), null);
});

test("verdicts: matching, findings win, facts clear, cosmetic, everyone", () => {
  const r = verdicts(ur, bundle);
  const by = Object.fromEntries(r.rows.map((x) => [x.title, x]));
  assert.equal(r.to, "2026.12"); assert.equal(r.beta, true); assert.equal(r.total, 6);
  assert.equal(by["Hue"], undefined);                       // not installed
  assert.equal(by["Calendar and Sun"].verdict, "action");   // config finding
  assert.equal(by["Holiday and Workday"].verdict, "clear");
  assert.match(by["Holiday and Workday"].why, /yours is US/);
  assert.equal(by["Entity names"].verdict, "cosmetic");     // unscoped, applies to everyone
  assert.equal(by["ESPHome"].verdict, "clear");
  assert.equal(by["Fitbit"].verdict, "action");             // hits everyone using it
  const html = renderRadar(r, esc);
  assert.match(html, /Safe to update to 2026.12 \(beta\)/);
  assert.match(html, /automations.yaml:12/);
});

test("verdicts: newest already, or nothing to go on", () => {
  const r = verdicts({ facts: { ha_version: "2026.12.1", integrations: [] } }, bundle);
  assert.equal(r.rows.length, 0);
  assert.match(renderRadar(r, esc), /newest release/);
  assert.equal(verdicts(null, bundle), null);
  assert.equal(verdicts(ur, null), null);
});

test("decide: unchecked unknown -> check", () => {
  assert.equal(decide({ summary: "x", kind: "breaking", applies_if: ["unknown"], affects: "some" }, false, null, {})[0], "check");
});

test("report page shows the radar section from a cached bundle", async () => {
  const store = new Map([["radar:bundle", JSON.stringify(bundle)]]);
  const e = { REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v) }, RADAR_BUNDLE_URL: "https://x/radar-bundle.json" };
  store.set("r:0b8f2c1e-1111-4222-8333-944455556666", JSON.stringify({ analysis: { score: 80, findings: [] }, update_radar: ur, paid: false, report: null }));
  const res = await worker.fetch(new Request("https://check.test/r/0b8f2c1e-1111-4222-8333-944455556666"), e, { waitUntil() {} });
  const body = await res.text();
  assert.equal(res.status, 200);
  assert.match(body, /Safe to update to 2026.12/);
});

test("radarBundle fetches once and caches", async () => {
  const store = new Map(); let calls = 0;
  const e = { REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v) }, RADAR_BUNDLE_URL: "https://x/b.json" };
  const f = async () => { calls++; return new Response(JSON.stringify(bundle)); };
  assert.equal((await radarBundle(e, f)).latest, "2026.12");
  await radarBundle(e, f);
  assert.equal(calls, 1);
  assert.equal((await radarBundle({ REPORTS: e.REPORTS }, f)).latest, "2026.12");  // KV copy wins
  const empty = { REPORTS: { get: async () => null, put: async () => {} } };
  assert.equal(await radarBundle(empty, f, null), null);
  assert.ok((await radarBundle(empty, f)).versions["2026.12"]);   // built-in copy
});

test("/updates pages render from the KV bundle", async () => {
  const store = new Map([["radar:bundle", JSON.stringify(bundle)]]);
  const e = { REPORTS: { get: async (k) => store.get(k) ?? null, put: async (k, v) => void store.set(k, v) } };
  const latest = await (await worker.fetch(new Request("https://check.test/updates"), e, { waitUntil() {} })).text();
  assert.match(latest, /Before you update to Home Assistant 2026.12/);
  assert.match(latest, /Beta notes/);
  const old = await worker.fetch(new Request("https://check.test/updates/2026.11"), e, { waitUntil() {} });
  assert.match(await old.text(), /Can break things \(2\)/);
  assert.equal((await worker.fetch(new Request("https://check.test/updates/1999.1"), e, { waitUntil() {} })).status, 404);
});
