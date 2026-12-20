# Caretaker Agent: spec

Status: approved direction 2026-12-20, building phase 1.

## What it is
Caretaker becomes an agent that does for the customer what Claude does for Dylan: look at the
whole Home Assistant setup, work out what's wrong, make a plan, and fix it, with the owner able to
step in before anything changes. The fixed list of one-tap fixes becomes a toolbox the agent uses.

## Decisions (Dylan, 2026-12-20)
- **Thinking runs on our server, on scrubbed data.** The model never sees names, IPs, tokens or
  history. The add-on does every read and write locally.
- **Default control: approve the plan.** The owner sees the whole plan, approves once, and it runs
  with automatic undo if a step's check fails. Per install, the owner can switch to
  *approve every step* or *auto for safe steps* (backups, reloads, diagnostics).
- **v1 scope:** the agent core, safe updating, things-went-wrong alerts, custom builds, and for paid
  tiers a chat that can analyze or customize their HA.
- **First real customer:** Dylan's apartment HA, with Dylan approving every change.

## Architecture
```
 HA add-on (customer's network)                     Worker (check.spotty-connection.fun)
 ┌──────────────────────────────────┐               ┌───────────────────────────────┐
 │ agent loop                       │  scrubbed     │ /api/agent/step               │
 │  - tokenize (names→<person1>)    │ ───────────▶  │  - key + tier + budget check  │
 │  - read tools run immediately    │  messages     │  - calls Gemini/Claude        │
 │  - write tools → plan → approval │ ◀───────────  │  - returns next tool calls    │
 │  - backup, execute, verify, undo │  tool calls   │  - never stores the transcript│
 │  - de-tokenize before executing  │               │ policy: kill switch, limits   │
 └──────────────────────────────────┘               └───────────────────────────────┘
```
- The loop lives in the add-on, so all state, targets and undo data stay local.
- The Worker is a thin, metered model proxy with the system prompt and tool schema. It can only
  restrict (kill switch, per-tool disable, budgets), never add tools.

### Reversible scrubbing
`redact.Tokenizer` replaces people's names, IPs, emails, MACs and URLs with numbered tokens
(`<person1>`, `<ip2>`) and keeps the map **in the add-on only**. Tool calls coming back are
de-tokenized before they run; results going out are tokenized again. Secrets (tokens, passwords,
JWTs) are dropped, never tokenized.

## Tools
Read (run without approval, results tokenized):
`get_overview`, `search_entities`, `get_entity`, `get_history` (summarized), `get_logs` (filtered),
`list_integrations`, `get_integration`, `get_automation`, `get_script`, `list_repairs`,
`list_updates`, `get_backups`, `get_radar` (Update Radar verdict for an update), `references`.

Write (need approval, each with a precondition check, a verify step, and an undo where possible):
| tool | risk | undo |
|---|---|---|
| `create_backup` | none | n/a |
| `reload_integration` | none | n/a |
| `set_entity` (disable/enable/rename/area) | low | restore old registry fields |
| `remove_orphan_entities` (nothing references them) | low | none (listed in plan) |
| `set_integration_options` / `reconfigure_host` (e.g. new IP) | medium | restore old options |
| `upsert_automation` / `upsert_script` (shown as a diff) | medium | restore previous config |
| `upsert_dashboard_view` (custom builds) | medium | restore previous config |
| `install_update` (backup first, Radar verdict shown) | high | restore from the pre-update backup |

Never: shell, file writes outside HA's APIs, uninstalling integrations, user/auth changes, network
config, anything touching another app's data.

## The loop
1. **Trigger:** weekly check, an alert, an update, or the owner asking in chat.
2. **Investigate:** the model calls read tools (capped, e.g. 25 calls).
3. **Plan:** the model returns a plan: ordered steps, each a write tool call with a one-line why,
   risk, and what "fixed" looks like (a verify check the add-on can run).
4. **Approve:** per the install's mode. The plan is shown in the add-on and by email (approve /
   approve each step / stop). Email approvals keep the daily cap.
5. **Execute:** backup first if any step is medium+, then step by step: re-check precondition, run,
   verify. A failed verify undoes that step and stops the plan.
6. **Report:** what changed, what was undone, what needs a human. Kept in a local journal.

## Features on top of the loop
- **Safe updating:** when an update appears, the agent gets the Update Radar verdict, checks the
  flagged config, proposes fixes first, then `install_update` with a backup and a post-update health
  comparison (auto-rollback offer if integrations that were fine break).
- **Things-went-wrong alerts:** hourly local watch (integration failed, cluster of entities went
  unavailable, backup missed, disk > 90%, repair raised). A new problem starts an investigation;
  the owner gets "here's what broke and the plan to fix it."
- **Chat (Caretaker+):** a chat panel in the add-on. Same tools and approvals; can analyze ("why do
  my lights turn on at 3am?") or build ("make a bedtime automation").
- **Custom builds (Caretaker+):** the agent drafts automations, scripts, dashboard views; owner
  reviews a diff before anything is written.

## Tiers
- Free: health check + report + release alerts (today).
- Caretaker $12/mo: agent with weekly checks, alerts, safe updating, plan approval.
- Caretaker+ $29/mo: adds chat and custom builds, higher model budget, plus the human fix.

## Phases
1. Core: tokenizer, tool layer, loop, plan/approve/execute/verify/undo, Worker proxy, add-on UI.
   Test against the fake HA, then on Dylan's HA (Clanker, dead entities) with his approval.
2. Safe updating.
3. Alerts.
4. Chat + custom builds.
5. Terms/privacy/landing copy, then launch posts.
