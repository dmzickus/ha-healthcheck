import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { bump, step, visitTotals } from "../src/visits.js";
import { digest } from "../src/ops.js";

function mkEnv(extra = {}) {
  const m = new Map(), ttl = new Map(); let writes = 0;
  return { m, ttl, writes: () => writes, REPORTS: {
    get: async (k) => (m.has(k) ? m.get(k) : null),
    put: async (k, v, o) => { writes++; m.set(k, v); ttl.set(k, o); },
    delete: async (k) => m.delete(k),
    list: async ({ prefix = "" } = {}) => ({ keys: [...m.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }),
  }, ...extra };
}
const UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)";
async function hit(env, path, { method = "GET", ua = UA, body } = {}) {
  const jobs = []; const headers = ua === null ? {} : { "user-agent": ua };
  const res = await worker.fetch(new Request("https://check.spotty-connection.fun" + path, { method, headers, body }), env, { waitUntil: (p) => jobs.push(p) });
  await Promise.all(jobs); return res;
}
const day = new Date().toISOString().slice(0, 10);

test("bio links redirect home and count", async () => {
  const env = mkEnv();
  for (const p of ["/yt", "/yt/", "/YT", "/ig", "/tt", "/ha"]) {
    const r = await hit(env, p);
    assert.equal(r.status, 302); assert.match(r.headers.get("location"), /^\/\?from=(yt|ig|tt|ha)$/);
    assert.equal(r.headers.get("cache-control"), "no-store"); assert.equal(r.headers.get("set-cookie"), null);
  }
  assert.deepEqual(await visitTotals(env, day), { yt: { visit: 3 }, ig: { visit: 1 }, tt: { visit: 1 }, ha: { visit: 1 } });
});
test("bots, empty agents and other methods aren't counted, but still redirect", async () => {
  const env = mkEnv();
  for (const ua of ["facebookexternalhit/1.1", "Googlebot/2.1", "curl/8", null]) assert.equal((await hit(env, "/yt", { ua })).status, 302);
  assert.equal((await hit(env, "/yt", { method: "POST" })).status, 404);
  assert.equal(env.writes(), 0);
});
test("install click keeps the channel, falls back to site, and can't be sent elsewhere", async () => {
  const env = mkEnv();
  assert.match(await (await hit(env, "/?from=tt")).text(), /href="\/go\/install\?from=tt"/);
  assert.match(await (await hit(env, "/")).text(), /href="\/go\/install"/);
  for (const q of ["?from=tt", "", "?from=https://evil.example", "?from=constructor"]) {
    const r = await hit(env, "/go/install" + q);
    assert.equal(r.status, 302); assert.match(r.headers.get("location"), /^https:\/\/my\.home-assistant\.io\/redirect\//);
  }
  assert.deepEqual(await visitTotals(env, day), { tt: { install: 1 }, site: { install: 3 } });
});
test("a made-up channel never reaches the page", async () => {
  const t = await (await hit(mkEnv(), '/?from="><script>alert(1)</script>')).text();
  assert.ok(!t.includes("alert(1)")); assert.ok(!t.includes("?from="));
});
test("beta form counts the channel without tying it to the email", async () => {
  const env = mkEnv();
  assert.match(await (await hit(env, "/?from=yt")).text(), /name="from" value="yt"/);
  const body = new FormData(); body.set("email", "a@example.com"); body.set("from", "yt");
  assert.equal((await hit(env, "/api/beta", { method: "POST", body })).status, 200);
  assert.equal(env.m.get(`vis:${day}:yt:beta`), "1");
  assert.ok(!env.m.get("beta:a@example.com").includes("yt"));
});
test("busy days are estimated with few writes and stop at a ceiling", async () => {
  assert.deepEqual([step(0), step(49), step(50), step(499), step(500)], [1, 1, 10, 10, 100]);
  const env = mkEnv(); let seed = 1; const rnd = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
  for (let i = 0; i < 10000; i++) await bump(env, "yt", "visit", Date.now(), rnd());
  const n = Number(env.m.get(`vis:${day}:yt:visit`));
  assert.ok(n > 7500 && n < 12500, String(n)); assert.ok(env.writes() < 260, String(env.writes()));
  assert.deepEqual(env.ttl.get(`vis:${day}:yt:visit`), { expirationTtl: 400 * 86400, metadata: { n } });
});
test("a KV failure never breaks the redirect", async () => {
  const env = mkEnv(); env.REPORTS.put = async () => { throw new Error("KV limit"); };
  const err = console.error; console.error = () => {};
  try { assert.equal((await hit(env, "/ig")).status, 302); } finally { console.error = err; }
});
test("digest shows yesterday's channels", async () => {
  const now = Date.now(), y = new Date(now - 86400000).toISOString().slice(0, 10);
  const env = mkEnv(); env.m.set(`vis:${y}:tt:visit`, "7"); env.m.set(`vis:${y}:tt:install`, "2");
  assert.match((await digest(env, now)).html, /TikTok: 7 visits, 2 install clicks/);
  assert.match((await digest(mkEnv(), now)).html, /no visits from bio links/);
});
