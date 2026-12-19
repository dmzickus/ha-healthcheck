# Deploy and run Caretaker hands-off

Everything a customer needs is self-serve: subscribe (Stripe), get a key (email), install the
add-on, approve fixes (email), recover a lost key (`/key`), cancel (Stripe portal). You get one
digest email a day and an alert if anything trips.

## One-time setup

### 1. Email (done 2026-12-18)
- Sending: Resend domain `mail.spotty-connection.fun` (verified); Caretaker sends as `care@mail.spotty-connection.fun`.
- Receiving: Cloudflare Email Routing on, `builds@spotty-connection.fun` → dmzickus@wpi.edu. DMARC `p=none` at `_dmarc`.
- Still needed: a Resend API key with sending access (Resend → API Keys), stored as the Worker secret `RESEND_API_KEY`.

### 2. Stripe
1. Settings → Public details: set the terms URL `https://check.spotty-connection.fun/terms` and privacy URL `/privacy`.
2. Products: **Caretaker** $12/month, **Caretaker+** $29/month.
3. A Payment Link for each. Metadata `plan=care` / `plan=care_plus`. Turn on "Require customers to accept your terms of service".
4. Settings → Billing → Customer portal: turn on, allow cancel at period end. Copy the portal login link.
5. Developers → Webhooks → endpoint `https://check.spotty-connection.fun/api/stripe-webhook`, events:
   `checkout.session.completed`, `customer.subscription.updated`, `customer.subscription.deleted`. Copy the signing secret.

### 3. Worker (deploys from GitHub via Workers Builds)
Cloudflare → Workers & Pages → Create → Import a repository → `dmzickus/ha-healthcheck`:
root directory `worker`, build command `npm ci && npm test`, deploy command `npx wrangler deploy`.
Every push to `main` then tests and deploys; a failing test blocks the deploy.
Secrets go in the Worker's Settings → Variables and Secrets (type Secret).

Manual alternative:
Put the two Payment Links and the portal link in `worker/wrangler.toml` (`STRIPE_LINK_CARE`,
`STRIPE_LINK_CARE_PLUS`, `STRIPE_PORTAL_LINK`), then on the machine with wrangler logged in:
```bash
cd worker && npm ci
npx wrangler secret put RESEND_API_KEY
npx wrangler secret put STRIPE_WEBHOOK_SECRET
npx wrangler secret put ADMIN_TOKEN        # 16+ random chars; keep it in your vault
npx wrangler deploy
```

### Update Radar data
The Worker ships a built-in copy of update-radar's `site/radar-bundle.json` as `worker/src/radar-bundle.js`, used when KV key `radar:bundle` is empty. To refresh after a new HA release: regenerate the file from update-radar (`export default <json>;`) and push; Workers Builds redeploys. A KV copy (`wrangler kv key put radar:bundle ... --binding REPORTS --remote`) overrides it without a deploy.

### 4. Smoke test (5 minutes)
```bash
W=https://check.spotty-connection.fun; T='<ADMIN_TOKEN>'
curl -s $W/ | grep -o '\$12/mo'                                    # pricing up
curl -s -H "Authorization: Bearer $T" $W/api/admin/stats           # policy + counts
curl -s -X POST -H "Authorization: Bearer $T" $W/api/admin/keys -d '{"plan":"care","email":"you@example.com"}'
```
The last call mints a free key for a beta tester or yourself. Buy one real subscription with a
Stripe test card in test mode first and check the welcome email arrives.

## Running it

| You want to | Do this |
|---|---|
| Stop every fix for every customer (bug, bad HA release) | `curl -X POST -H "Authorization: Bearer $T" $W/api/admin/policy -d '{"paused":true,"reason":"Short note customers will see"}'` |
| Turn off one fix type | `... -d '{"disabled_types":["remove_orphans"]}'` |
| Force everyone onto a fixed add-on version | `... -d '{"min_version":"0.4.1"}'` |
| Resume | `... -d '{}'` |
| See how it's going | `curl -H "Authorization: Bearer $T" $W/api/admin/stats` (or just read the daily digest) |
| Give someone a free key | `POST /api/admin/keys` as above |

Policy changes reach every add-on on its next poll (≤15 min). The server can only restrict fixes, never add them.

## What runs by itself
- **Hourly circuit breaker:** if a fix type fails ≥34% of ≥3 attempts in 24h across all customers, it's turned off for everyone and you get an alert email. Turn it back on with the policy call once fixed.
- **Daily digest (8am ET):** active subs, ~MRR, signups, cancels, check-ins, fixes applied/failed, anything that needs you.
- **Customers:** welcome email with key; weekly check email with approve links; goodbye email on cancel; `/key` for lost keys.

## Safety limits built into the add-on (no config needed)
Fixes run only after approval · re-checked right before running · never touches anything an
automation, script, scene, helper or dashboard uses · skips integrations that are logging errors
· ≤25 entities per fix · ≤5 email-approved fixes per install per day · nothing proposed on HA
older than 2025.1 or an unknown version · honors the server's pause/disable/min-version policy,
including for sidebar approvals.

## Not yet verified on a real Home Assistant
The Supervisor token's permission to write the entity registry and start backups is assumed (it's
how other add-ons do it) but hasn't run on a real install. If it fails, fixes fail (nothing breaks),
and the breaker turns that type off after 3 failures and emails you. First real install should be
a beta tester's or your own.
