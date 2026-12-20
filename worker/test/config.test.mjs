// wrangler.toml must deploy what we think it deploys.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";

let cfg = null;
try {
  cfg = JSON.parse(execFileSync("python3", ["-c", "import tomllib,json,sys;print(json.dumps(tomllib.load(open('wrangler.toml','rb'))))"], { cwd: new URL("..", import.meta.url), stdio: ["ignore", "pipe", "ignore"] }).toString());
} catch { /* no python3 >= 3.11 in this build image */ }

test("routes, KV, cron and vars are where wrangler expects them", { skip: !cfg && "python3 with tomllib not available" }, () => {
  assert.equal(cfg.routes?.[0]?.pattern, "check.spotty-connection.fun");
  assert.equal(cfg.routes[0].custom_domain, true);
  assert.ok(!("routes" in cfg.vars), "routes must not be inside [vars]");
  assert.equal(cfg.kv_namespaces[0].binding, "REPORTS");
  assert.deepEqual(cfg.triggers.crons, ["17 * * * *"]);
  for (const k of ["OPS_EMAIL", "BUILDS_EMAIL", "EMAIL_FROM", "DIGEST_HOUR_UTC", "STRIPE_PORTAL_LINK", "STRIPE_LINK_CARE", "STRIPE_LINK_CARE_PLUS"]) assert.ok(k in cfg.vars, k);
  // Release-data publishing: pinned to update-radar by numeric id, audience is this Worker.
  assert.match(cfg.vars.RADAR_REPO_ID, /^\d+$/);
  assert.match(cfg.vars.RADAR_OWNER_ID, /^\d+$/);
  assert.equal(cfg.vars.RADAR_OIDC_AUD, "https://check.spotty-connection.fun");
  for (const secret of ["ADMIN_TOKEN", "RESEND_API_KEY", "STRIPE_WEBHOOK_SECRET", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"]) assert.ok(!(secret in cfg.vars), `${secret} must be a secret, not a var`);
  // Reports default to Gemini while Anthropic has no credits.
  assert.equal(cfg.vars.REPORT_MODEL, "gemini");
  assert.equal(cfg.vars.GEMINI_MODEL, "gemini-3.5-flash-lite");
});
