# HA Health Check

A read-only health check for Home Assistant. It finds failing integrations, dead devices,
broken automations, log spam and risky backups, then explains how to fix each one.

**Your token never leaves your house.** The collector runs inside your network, analyses
locally, strips secrets and personal data, and shows you exactly what would be sent before
anything leaves. See [PRIVACY.md](PRIVACY.md).

## Install (add-on, recommended)
1. Settings > Apps > App store > ⋮ > Repositories, add `https://github.com/dmzickus/ha-healthcheck`
2. Install **HA Health Check**, start it, open it from the sidebar.
3. **Run check** > review the preview > **Send** (or download the JSON / free offline report).

The add-on uses Home Assistant's own add-on API access, so there's no token to create.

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
- `worker/` Cloudflare Worker backend: landing page, `/api/submit`, Stripe webhook, Claude-written report at `/r/<id>`
- `ha_healthcheck/healthcheck/radar_facts.py` + `radar_checks.py`: Update Radar facts and local YAML/dashboard checks (`radar_checks.py` is vendored from `dmzickus/update-radar`, edit there and copy)
- `tests/` fixtures (`fixture-radar.json` + `radar-config/` exercise the Update Radar section). Run `OUT_DIR=/tmp/o python3 -m healthcheck.main --fixture ../tests/fixture.json` in `ha_healthcheck/`, and `npm test` in `worker/`

## Deploying the backend
```bash
cd worker && npm install
npx wrangler kv namespace create REPORTS      # put the id in wrangler.toml
npx wrangler secret put ANTHROPIC_API_KEY
npx wrangler secret put STRIPE_WEBHOOK_SECRET  # once Stripe is set up
npx wrangler deploy
```
Or connect the repo in the Cloudflare dashboard (Workers > Create > Import a repository, root `worker/`) so every push deploys.
Stripe: create a Payment Link and set `STRIPE_PAYMENT_LINK`. Add a webhook to `https://check.spotty-connection.fun/api/stripe-webhook`
for `checkout.session.completed`, then set `FREE_MODE = "0"`.
