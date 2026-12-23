# HA Health Check + Caretaker

A free health check for Home Assistant, and **Caretaker**: an AI caretaker that asks before it touches
anything. It looks over your setup, finds what's broken, and makes a plan you approve. It backs up
first, checks that every change worked, and undoes it if it didn't.

**Your names and addresses stay home.** Everything runs inside your network as an add-on (no token to
create). The free check shows exactly what would be sent before anything leaves. Caretaker's AI only
ever sees placeholders like `light.<person1>_s_lamp` or `<ip2>`; the add-on keeps the real values and
swaps them back in only when a step you approved runs. Write-up: [dylanzickus.com/caretaker](https://dylanzickus.com/caretaker/). See [PRIVACY.md](PRIVACY.md) and
[docs/agent-spec.md](docs/agent-spec.md).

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

**Will an update break my setup? (free):** open the app to see **Safe**, **Read this first** or **Wait** for
everything with an update waiting: custom integrations and cards, apps, ESPHome devices, device firmware and Home
Assistant itself, with the reason and a link to the notes. It's worked out on your machine, and this check never sends
what you have. Safe isn't a promise: back up first.

**Broken references, known problems and ideas (free):** the check lists automations, scripts and dashboards that use
something that no longer exists, and shows what changed since your last check. **Known problems** matches open
home-assistant/core bug reports to your integrations. **Ideas for your setup** suggests automations, scripts, groups,
averaged sensors and dashboard sections you don't have yet, with YAML to paste or steps to follow. Plain rules on your machine, no AI
(`healthcheck/broken_refs.py`, `history.py`, `known_bugs.py`, `suggest.py`).

## Caretaker and Caretaker+ (free beta)
Caretaker is free while it's in beta: [request a key](https://check.spotty-connection.fun/#beta)
(later $12/mo, or $29/mo with chat). Paste the key from your email into the add-on's Configuration tab, then use the
**Caretaker agent** panel in the sidebar.

- **Look over my setup**: it investigates with read-only tools, then proposes a plan. Each step shows
  why, its risk, and exactly what changes (a diff for automations, scripts and dashboard views).
- **Approve the plan**, or one step at a time, or **Stop**. Option `agent_mode`: `plan` (default),
  `step`, `auto_safe` (plans made only of backups and reloads run on their own).
- **Safety**: a backup before medium-risk steps; each step is re-checked right before it runs and
  verified after; a failed check undoes that step and stops the plan; Undo button afterwards. It
  refuses to disable or remove anything an automation, script, scene, helper or dashboard uses.
- **Safe updating**: "Is it safe to update?" runs Update Radar against your setup, fixes fix-first
  items before the update, installs with a backup, and compares health afterwards. Anything marked Wait isn't installed
  unless you say so, and Undo puts the old version of a custom integration or card back.
- **Problem alerts** (hourly, option `problem_alerts`): an integration stops working, a batch of devices
  goes unavailable, backups stop, the disk fills, a new repair appears. You get a notification and a
  plan; the email only names the kind of problem.
- **Caretaker+** adds **chat**: ask why something happens, or have it build automations, scripts and
  dashboard views for you to approve.

Hands-on help and custom builds by a person are quoted separately: builds@spotty-connection.fun.

The tools the agent can use are listed in `ha_healthcheck/healthcheck/agent_tools.py`; anything else
(shell, files, uninstalling, users, network) doesn't exist for it. The server only proxies the model
and can narrow the tool list or pause the agent, never widen it.

Dashboard card: [caretaker-card](https://github.com/dmzickus/caretaker-card) (HACS custom repository).

Running it hands-off (kill switch, breaker, digest, setup): see [DEPLOY.md](DEPLOY.md). Tests: [TESTING.md](TESTING.md).

## Stack Check (Docker: Immich, Jellyfin and friends)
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
- `ha_healthcheck/healthcheck/updates.py` + `update_rules.py`: "Will an update break my setup?" for custom integrations and dashboard cards, worked out locally. `update_rules.py` is the only copy of these rules here and a byte-for-byte copy of update-radar's `radar/update_rules.py` (both repos' tests pin its hash). Summaries come from `GET /api/radar/projects`, one public list for everyone. `UPDATE_RADAR_PAID` in `worker/wrangler.toml` switches the free/paid split on (off in the beta)
- `tests/` fixtures (`fixture-radar.json` + `radar-config/` exercise the Update Radar section). Run `OUT_DIR=/tmp/o python3 -m healthcheck.main --fixture ../tests/fixture.json` in `ha_healthcheck/`, and `npm test` in `worker/`
- `ha_healthcheck/healthcheck/agent.py`, `agent_tools.py`, `tokenize.py`, `watch.py`: the Caretaker agent loop, its toolbox, reversible scrubbing, hourly problem watch; `worker/src/agent.js` the model proxy (`/api/agent/step`, `/api/agent/notify`)
- `ha_healthcheck/healthcheck/caretaker.py` classic Caretaker planner (now the agent's built-in checks), executor, weekly loop; `worker/src/caretaker.js` subscriptions, check-ins, approval emails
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

## License
MIT, see [LICENSE](LICENSE). The hosted service (reports, Caretaker) is covered by its [terms](https://check.spotty-connection.fun/terms).
