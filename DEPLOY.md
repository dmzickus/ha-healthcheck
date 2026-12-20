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
**Use Managed Payments (Stripe as merchant of record).** A seller outside the EU owes EU VAT on
digital services to EU consumers from the first sale (no threshold). With Managed Payments, Stripe
calculates, collects, files and remits sales tax/VAT/GST in 80+ countries, and handles fraud,
disputes and transaction support. Cost: 3.5% per transaction on top of normal Stripe fees (2.9% + 30¢
for US cards), so about 42¢ extra on a $12 Caretaker month. Customers see the purchase as
"Sold through Link", and Link sends their receipts. By default Link may approve refunds within 60 days
without asking you (Settings → Managed Payments to change that). Only *fully automated digital
products* qualify, so:

| Product | Managed Payments? |
|---|---|
| Health Check report (one-time) | Yes, with a SaaS tax code such as `txcd_10103000` (SaaS, personal use) |
| Caretaker $12/mo | Yes, same tax code |
| Caretaker+ $29/mo (chat + custom builds, software only since 2026-12-21) | Yes, same tax code (or an AI-as-a-service code) |
| Hands-on help and custom projects by a person (builds@) | **No** (professional services). Quote and invoice them separately with plain Stripe |

(Not tax advice: pick the tax code you're comfortable with.)

1. Settings → Public details: set the terms URL `https://check.spotty-connection.fun/terms` and privacy URL `/privacy`. Set a support email under Business details (Link escalates to it).
2. Settings → Managed Payments: turn it on (Stripe does an eligibility review).
3. Products: **Health Check** (one-time) and **Caretaker** $12/month, each with tax code `txcd_10103000`. Skip **Caretaker+** for now.
4. A Payment Link for each, with Managed Payments on. Metadata `plan=care` on the Caretaker link. Turn on "Require customers to accept your terms of service".
5. Settings → Billing → Customer portal: turn on, allow cancel at period end. Copy the portal login link.
6. Developers → Webhooks → endpoint `https://check.spotty-connection.fun/api/stripe-webhook`, events:
   `checkout.session.completed`, `customer.subscription.updated`, `customer.subscription.deleted`. Copy the signing secret.

### 3. Worker (deploys from GitHub via Workers Builds)
Connect this once; nothing else deploys the Worker by itself. The Worker already exists, so open it:
Workers & Pages → `ha-healthcheck` → Settings → Build → Connect → `dmzickus/ha-healthcheck`
(or for a fresh account: Create → Import a repository). Root directory `worker`, build command
`npm ci && npm test`, deploy command `npx wrangler deploy`.
Every push to `main` then tests and deploys; a failing test blocks the deploy.
Secrets go in the Worker's Settings → Variables and Secrets (type Secret).

Manual alternative:
Put the two Payment Links and the portal link in `worker/wrangler.toml` (`STRIPE_LINK_CARE`,
`STRIPE_LINK_CARE_PLUS`, `STRIPE_PORTAL_LINK`), then on the machine with wrangler logged in:
```bash
cd worker && npm ci
npx wrangler secret put GEMINI_API_KEY      # writes the paid reports (REPORT_MODEL=gemini)
npx wrangler secret put ANTHROPIC_API_KEY   # optional: backup writer once it has credits
npx wrangler secret put RESEND_API_KEY
npx wrangler secret put STRIPE_WEBHOOK_SECRET
npx wrangler secret put ADMIN_TOKEN        # 16+ random chars; keep it in your vault
npx wrangler deploy
```

### Update Radar data (automatic)
update-radar's **Release watch** Action runs twice a day and, after committing, POSTs
`site/radar-bundle.json` to `/api/radar/bundle`. It proves who it is with a GitHub OIDC token
(signed by GitHub, naming the repo and branch); the Worker checks the signature against GitHub's
public keys and pins the repo and owner by numeric id (`RADAR_REPO_ID`, `RADAR_OWNER_ID` in
`wrangler.toml`), branch `main`. There's no secret to set or rotate. The bundle is validated
(shape, sizes, PR links only to `github.com/home-assistant/`) and must never go backwards in version.
/updates, the sitemap, every report's "Safe to update?" and the add-on's release alerts read it.

The daily digest shows the data's age and flags it under "Needs you" if nothing arrived for 36 hours.
Until the Worker with this endpoint is deployed, the Action logs a warning instead of failing.

Fallbacks: `worker/src/radar-bundle.js` is a built-in copy used when KV is empty. A manual KV
write (`wrangler kv key put radar:bundle ... --binding REPORTS --remote`) also works.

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
