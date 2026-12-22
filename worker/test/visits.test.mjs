import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import worker from "../src/index.js";
import { bump, visitTotals } from "../src/visits.js";
import { digest } from "../src/ops.js";

// Real SQLite behind the two D1 calls we use.
function d1() {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE visits (day TEXT NOT NULL, channel TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, channel, kind)) WITHOUT ROWID");
  return { prepare: (sql) => ({ bind: (...a) => ({ run: async () => db.prepare(sql).run(...a), all: async () => ({ results: db.prepare(sql).all(...a) }) }) }) };
}
function mkEnv(extra = {}) {
  const m = new Map();
  return { m, VISITS: d1(), REPORTS: {
    get: async (k) => (m.has(k) ? m.get(k) : null),
    put: async (k, v) => { m.set(k, v); },
    delete: async (k) => m.delete(k),
    list: async ({ prefix = "" } = {}) => ({ keys: [...m.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }),
  }, ...extra };
}
const UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)";
async function hit(env, path, { method = "GET", ua = UA, body, ref } = {}) {
  const jobs = []; const headers = ua === null ? {} : { "user-agent": ua };
  if (ref) headers.referer = ref;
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
  assert.deepEqual(await visitTotals(env, day), {});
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
  assert.deepEqual(await visitTotals(env, day), { yt: { beta: 1 } });
  assert.ok(!env.m.get("beta:a@example.com").includes("yt"));
});
test("simultaneous hits are all counted", async () => {
  const env = mkEnv();
  await Promise.all(Array.from({ length: 200 }, () => hit(env, "/yt")));
  assert.deepEqual(await visitTotals(env, day), { yt: { visit: 200 } });
});
test("a database failure, or no database, never breaks the redirect", async () => {
  const env = mkEnv(); env.VISITS = { prepare() { throw new Error("D1 down"); } };
  const err = console.error; console.error = () => {};
  try { assert.equal((await hit(env, "/ig")).status, 302); } finally { console.error = err; }
  assert.equal((await hit(mkEnv({ VISITS: undefined }), "/ig")).status, 302);
});
test("digest shows yesterday's channels", async () => {
  const now = Date.now(), y = new Date(now - 86400000).toISOString().slice(0, 10);
  const env = mkEnv(); for (let i = 0; i < 7; i++) await bump(env, "tt", "visit", now - 86400000);
  for (let i = 0; i < 2; i++) await bump(env, "tt", "install", now - 86400000);
  assert.match((await digest(env, now)).html, /TikTok: 7 visits, 2 install clicks/);
  assert.match((await digest(mkEnv(), now)).html, /no visits from bio links/);
});
test("the plain address is counted by channel from the referrer or the app", async () => {
  const env = mkEnv();
  for (const ref of ["https://www.youtube.com/", "https://m.youtube.com/@x", "android-app://com.google.android.youtube/"]) await hit(env, "/", { ref });
  await hit(env, "/", { ref: "https://l.instagram.com/" });
  await hit(env, "/", { ua: UA + " Mobile/15E148 Instagram 400.0.0.1 (iPhone17,1)" });
  await hit(env, "/", { ua: UA + " musical_ly_38.0.0 BytedanceWebview/d8a21c6" });
  await hit(env, "/", { ref: "https://community.home-assistant.io/" });
  assert.deepEqual(await visitTotals(env, day), { yt: { visit: 3 }, ig: { visit: 2 }, tt: { visit: 1 }, ha: { visit: 1 } });
  assert.match(await (await hit(env, "/", { ref: "https://www.youtube.com/" })).text(), /go\/install\?from=yt/);
});
test("look-alikes, direct visits and already counted links add nothing", async () => {
  const env = mkEnv();
  for (const ref of [undefined, "https://notyoutube.com/", "https://youtube.com.evil.example/", "garbage", "https://check.spotty-connection.fun/privacy"]) await hit(env, "/", { ref });
  await hit(env, "/?from=yt", { ref: "https://www.youtube.com/" });
  await hit(env, "/", { ua: "facebookexternalhit/1.1", ref: "https://l.instagram.com/" });
  assert.deepEqual(await visitTotals(env, day), {});
});
