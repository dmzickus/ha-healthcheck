# HA Health Check

A read-only health check for Home Assistant. It finds failing integrations, dead devices,
broken automations, log spam and risky backups, then explains how to fix each one.

**Your token never leaves your house.** The collector runs inside your network, analyses
locally, strips secrets and personal data, and shows you exactly what would be sent before
anything leaves. See [PRIVACY.md](PRIVACY.md).

## Install (add-on, recommended)
[![Open your Home Assistant and add this repository.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_addon/?addon=991a8bc5_ha_healthcheck&repository_url=https%3A%2F%2Fgithub.com%2Fdmzickus%2Fha-healthcheck)

1. Settings > Apps > App store > ⋮ > Repositories, add `https://github.com/dmzickus/ha-healthcheck` (or use the button)
2. Install **HA Health Check**, start it, open it from the sidebar.
3. **Run check** > review the preview > **Send** (or download the JSON / free offline report).

The add-on uses Home Assistant's own add-on API access, so there's no token to create.

**Release alerts (free):** when a new Home Assistant release comes out, the add-on shows one
notification listing which breaking changes hit *your* setup and what to do, before you update.
It downloads only the public release notes and matches them on your machine
(`healthcheck/release_alerts.py`). Turn it off with the **Release alerts** option.

## Caretaker ($12/mo, Caretaker+ $29/mo)
Weekly check plus one-tap fixes, approved by email or in the sidebar. Paste the key from your
welcome email into the add-on's Configuration tab. Fix types: backup now, reload stuck integration,
remove entities nothing uses anymore, disable long-dead entities (undoable). Caretaker+ adds one
human fix a month. Custom builds: builds@spotty-connection.fun.

How it stays safe: targets never leave the add-on, the server can only approve fix IDs the add-on
proposed, every fix is re-checked right before it runs, removals skip anything referenced by an
automation, script, scene, helper or dashboard (or whose integration is logging errors), and
"dead" is measured by Caretaker's own first-seen time because restarts reset `last_changed`.

Running it hands-off (kill switch, breaker, digest, setup): see [DEPLOY.md](DEPLOY.md). Tests: [TESTING.md](TESTING.md).

## Stack Check (Docker, Immich, Jellyfin, *arr)
The same idea for a self-hosted Docker stack: see [stack_check/](stack_check/README.md).

## Standalone (Container / Core installs)
```bash
git clone https://github.com/dmzickus/ha-healthcheck && cd ha-healthcheck
HA_URL=http://homeassistant.local:8123 HA_TOKEN=xxx docker compose run --rm --build ha-healthcheck
cat out/payload.json        # exactly what would be sent
cat out/basic-report.md     # free offline report
```
Add `--send` to upload after reviewing. Delete the token afterwards (Profile > Security).

## Layout
- `ha_healthcheck/` add-on and collector (Python): `collect` > `redact` > `analyze` > `payload`
- `worker/` Cloudflare Worker backend: landing page, `/api/submit`, Stripe webhook, AI-written report at `/r/<id>` (Gemini by default, Claude as the backup: `worker/src/writer.js`)
- `ha_healthcheck/healthcheck/radar_facts.py` + `radar_checks.py`: Update Radar facts and local YAML/dashboard checks (`radar_checks.py` is vendored from `dmzickus/update-radar`, edit there and copy)
- `worker/src/radar.js`: "Safe to update?" section on every report (free, code-only). Port of update-radar's matching + verdict rules; reads the release bundle from KV (published by update-radar's Action, see `publish.js`), falling back to `RADAR_BUNDLE_URL` or the built-in copy. Keep in sync with update-radar (same payload must give identical verdicts) and with `ha_healthcheck/healthcheck/radar_verdicts.py` (tested).
- `tests/` fixtures (`fixture-radar.json` + `radar-config/` exercise the Update Radar section). Run `OUT_DIR=/tmp/o python3 -m healthcheck.main --fixture ../tests/fixture.json` in `ha_healthcheck/`, and `npm test` in `worker/`
- `ha_healthcheck/healthcheck/caretaker.py` Caretaker planner, executor, weekly loop; `worker/src/caretaker.js` subscriptions, check-ins, approval emails
- `ha_healthcheck/healthcheck/release_alerts.py` + `radar_verdicts.py`: free release alerts; `radar_verdicts.py` is a Python copy of `worker/src/radar.js` (a parity test runs both on ~400 inputs)
- `worker/src/publish.js`: `POST /api/radar/bundle`, where update-radar's Action publishes release data (GitHub OIDC, no shared secret)

## Deploying the backend
```bash
cd worker && npm install
npx wrangler kv namespace create REPORTS      # put the id in wrangler.toml
npx wrangler secret put GEMINI_API_KEY         # writes reports (REPORT_MODEL=gemini); AI Studio key
npx wrangler secret put ANTHROPIC_API_KEY      # optional backup (or first choice if REPORT_MODEL is empty)
npx wrangler secret put STRIPE_WEBHOOK_SECRET  # once Stripe is set up
npx wrangler secret put RESEND_API_KEY         # Caretaker emails (verify spotty-connection.fun in Resend)
npx wrangler secret put ADMIN_TOKEN            # lets you mint beta/comp keys: POST /api/admin/keys
npx wrangler deploy
```
Or connect the repo in the Cloudflare dashboard (Workers > Create > Import a repository, root `worker/`) so every push deploys.
Stripe: create a Payment Link and set `STRIPE_PAYMENT_LINK`. Add a webhook to `https://check.spotty-connection.fun/api/stripe-webhook`
for `checkout.session.completed`, `customer.subscription.updated` and `customer.subscription.deleted`, then set `FREE_MODE = "0"`.
Caretaker: two subscription Payment Links ($12 with metadata `plan=care`, $29 with `plan=care_plus`) in `STRIPE_LINK_CARE` / `STRIPE_LINK_CARE_PLUS`.
