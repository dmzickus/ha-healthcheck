# Caretaker test plan

Release gate: every suite below passes, and the live checks are done on the apartment HA.
Commands are at the bottom.

## A. Planner properties (fuzz, `test_properties.py`)
Random installs (Hypothesis) with random entries, states, registry, references, logs, seen maps.
1. Only the 4 whitelisted action types are ever proposed.
2. Action ids are unique, 12 hex chars, and stable across runs for the same input.
3. `public()` never contains `target`, entry ids, IPs, emails or URLs.
4. A removal never includes an entity that is referenced, belongs to a non-loaded entry, or belongs to an integration that is logging.
5. Live runs without a reference check never propose removals.
6. "Dead" never includes restored entities, recovered entities, or ones first seen < 14 days ago.
7. Every action has at most 50 targets. No crash on missing keys, `None` sections, junk types.
8. 5,000-entity install plans in under 1 second.

## B. Executor safety (`test_executor.py`)
1. Unknown type refused. Stale action (fixed since) refused with no writes.
2. `apply()` ignores ids the add-on didn't propose, even if the server says approved.
3. Two concurrent `apply()` calls for the same id write once.
4. A write failing mid-batch is logged as failed; the action stays proposed; nothing else breaks.
5. Corrupt or missing state file → fresh state, no crash.
6. Undo restores entities; a second undo does nothing.
7. Server down / 401 / 500 during check-in or poll: local plan is kept and the loop survives.

## C. Fake Home Assistant integration (`fake_ha.py`, `test_fake_ha.py`)
A real WebSocket + REST server that speaks HA's protocol (auth, config entries, entity registry,
search/related, lovelace, backup, reload) and keeps state in memory.
1. `collect()` returns every section; bad token raises a clear error.
2. `references()` finds automation/script/scene/helper/dashboard uses, ignores lookalike ids.
3. `run_check()` + `apply()` really change the fake registry (remove, disable), reload, backup.
4. Undo re-enables in the fake registry.
5. HA unreachable → clear error, no state corruption.

## D. Worker security and correctness (`worker/test/security.test.mjs`)
1. Auth: missing, malformed, unknown, other customer's key; canceled sub → 402.
2. A customer can't read, approve or post results for another customer's check.
3. HTML/script in titles is escaped in the email and the confirm page.
4. Approve: GET never approves; POST is idempotent; bad/expired tokens 404; tokens are 128-bit.
5. Results for ids not in the check are ignored; results capped.
6. Check-in rate limit; oversized and malformed bodies rejected; >20 actions rejected.
7. Stripe: bad/old signature rejected; retried event makes one key; plan from metadata beats amount;
   `past_due` stays active, `unpaid`/`canceled` deactivate; unknown events ignored; missing email ignored.
8. Resend failure doesn't fail the check-in.
9. Health Check flows (submit, pay, report) unchanged.

## E. End to end (`e2e/run.py`)
Real add-on (web UI + loop) ↔ `wrangler dev` Worker ↔ fake HA:
admin key → add-on starts → check-in → email logged → approve via link → add-on polls → fake HA
changed → result posted → sidebar shows change → undo works. Then Worker down → add-on survives.

## F. Packaging
1. Add-on Docker image builds and starts; UI answers on 8099.
2. `config.yaml` matches the add-on schema (lint).

## G. Live (apartment HA)
1. Read-only: full collect → plan on real data (done 2026-12-18, found 2 bugs, fixed).
2. One safe write after Dylan's OK (reload a stuck integration), then verify.

## Run
```bash
cd ha_healthcheck && python3 -m pytest -q tests
cd worker && npm test   # unit + security
python3 e2e/run.py            # end to end (needs npx wrangler)
E2E_PREBUILT=1 python3 e2e/run.py --docker   # same, add-on from its image
```
Needs `pip install hypothesis pytest pyyaml websockets` for the Python suites. The e2e run also needs
`worker/.dev.vars` (gitignored) with `ADMIN_TOKEN=devadmin-0123456789` and `DEV_EMAIL_LOG=1`.

## Results (2026-12-20, v0.5.0 release alerts, auto-published release data, Gemini report writer)
| Suite | Result |
|---|---|
| Python add-on, incl. release alerts (verdict parity with `radar.js` on 402 inputs, plus a one-off 9,000-input fuzz with 0 differences; one alert per release; dismiss after update; only a GET leaves; no link injection; fake-HA round trip) | 67/67 |
| Stack Check | 13/13 |
| Worker, incl. GitHub OIDC (forged, tampered, alg=none, wrong repo/owner/branch/aud, expired, key rotation), bundle validation, publish endpoint, SEO pages, digest alarm, Gemini/Claude report writer (order, out-of-credits and quota fallback, safety blocks, both down, digest alerts) | 75/75 |
| OIDC check inside real workerd (`wrangler dev`): valid token accepted, wrong repo and tampered token rejected | pass |
| New routes in `wrangler dev`: robots, sitemap, /api/radar/bundle, /updates head tags, install button, 401s, noindex | pass |
| Publish step script vs mock server: 200 ok, 404 warns, 401/500/unreachable fail | pass |
| E2E | 7/10 in the cloud sandbox, **identical on the untouched v0.4.0 code** there (wrangler wraps long log lines, so the email-link step can't parse; workerd restarts once). Rerun on a dev machine before trusting it. |

## Results (2026-12-18, v0.4.0 hands-off release)
| Suite | Result |
|---|---|
| Python: planner fuzz, executor safety, fake HA, guardrails (version gate, references for disables, kill switch, daily cap), config lint | 58/58 |
| Worker: unit, security, ops (kill switch, min version, breaker, digest, cron, key recovery, lifecycle emails, pages) | 43/43 |
| E2E, add-on as process | 23/23 |
| E2E, add-on built on the real HA base image (`amd64-base-python:3.12-alpine3.20`), incl. pause/unpause and cron | 24/24 |

Build the image with `--build-arg BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20` to match the Supervisor.

## Earlier results (v0.3.0)
| Suite | Result |
|---|---|
| A. Planner properties (~1,500 random installs + junk + 5k-entity perf) | 4/4 |
| B. Executor safety | 13/13 |
| C. Fake HA integration | 10/10 |
| Unit (planner, references, config lint) | 19/19 |
| D. Worker unit + security | 27/27 (race test 30/30 repeated runs) |
| E. End to end, add-on as process | 18/18 |
| E+F. End to end, add-on from Docker image | 19/19 |
| G1. Live read-only plan, apartment HA | done |
| G2. Live safe write | waiting for Dylan's OK |

### Bugs found and fixed by this plan
1. Planner crashed on unexpected HA response shapes → inputs sanitized (fuzz).
2. A write failing mid-batch lost track of what already changed → partial results logged with undo.
3. Server down during check-in lost the local plan and never retried → plan saved first, `synced` flag retries.
4. Hostile/garbled "approved" answers could raise in the loop → filtered to 12-char strings.
5. Worker approvals and results raced in KV (read-modify-write) and lost approvals → one key per approval/result.
6. A failed or rate-limited check-in dropped the previous check id, so approvals from the last email were ignored → kept until a new check-in succeeds; rate limit 10 → 2 min.
7. Admin token compare wasn't timing-safe and accepted short tokens → hashed compare, 16+ chars.
8. State file writes weren't atomic → temp file + rename.
Earlier live findings (before this plan): `last_changed` resets on restart; "Not provided" ≠ orphan (reference + log checks).
