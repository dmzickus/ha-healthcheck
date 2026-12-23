# HA Health Check + Caretaker

## Free health check

Open **Health Check** in the sidebar and press **Run check**. You'll see your score and exactly what
would be sent before anything leaves your network. **Send** gets your report with your top fixes;
**Free offline report** never sends anything.

**Since your last check** shows what got fixed, what's new and how your score moved. That history stays
on your device.

**Broken references:** the check looks up every entity, device and action your automations, scripts and
dashboards name, and lists the ones that no longer exist. It skips automations that are turned off, steps
you disabled, hidden dashboard views, and names built inside a template, so it can miss some.

**Release alerts** (on by default): when a Home Assistant release comes out, you get one
notification listing which breaking changes affect *your* setup. Only public release notes are
downloaded; the matching happens here.

## Will an update break my setup?

Open the app's page to see everything with an update waiting: custom integrations and cards, apps, ESPHome
devices, device firmware, and Home Assistant with its system parts.

- **Safe**: the notes for every version in between were readable, and nothing in them looks like it needs you.
- **Read this first**: a breaking change, a big version jump, an archived project, or no usable notes.
- **Wait**: out for less than 2 days, needs a newer Home Assistant, or pulled for security reasons.

It installs nothing, and this check never sends which projects you have. Safe isn't a promise: back up first.

**ESPHome**: breaking changes are matched to the parts each device's YAML uses. **Device firmware** often comes
without notes, so expect Read this first. **Update alerts** (on by default) tell you when a verdict changes
or a waiting update's notes mention a security fix.

For automations, a security fix also fires `ha_healthcheck_security_update` once per version, with `entity_ids`,
`name`, `version`, `official` (true only for Home Assistant's own apps), `clean` (false when anything else was
flagged, like a breaking change) and `why`. Release notes are written by the project
itself, so ask before installing unless `official` and `clean` are both true. It stays inside your Home Assistant.

`sensor.health_check_updates` counts the waiting updates that need a look first. Its `updates` attribute has one line per
update: `e` (entity), `v` (version), `ok`, and `why` when it isn't. `checked` is when it last looked. `ok` ignores how new a
version is, and firmware without notes counts as ok, because almost none has any. Treat a missing line, another version or
an old `checked` as "not checked".

## Known problems

Open reports from Home Assistant's public bug tracker about the integrations you use, for the version you
run or the one waiting. Integrations that aren't loading for you come first. A report isn't proof of a bug.

## Ideas for your setup

Press **Find ideas**. It looks at your areas, sensors, automations, dashboards and the last 10 days of on/off
history, and suggests only things nothing covers yet: leak and left-open alerts, motion lights, battery
warnings, a script for things you always switch off together, light groups, average sensors, and a dashboard
section for a room you left out. Copy the YAML, or press **Build this for me** (Caretaker+) to get a plan you
approve. **Not for me** hides an idea.

## Caretaker (free beta)

Caretaker is free during the beta: request a key at https://check.spotty-connection.fun/#beta.
Paste your key into **Configuration → caretaker_key** and restart the app. Then use the
**Caretaker agent** panel:

- **Look over my setup** or type what's wrong ("my Roomba is offline"). It investigates read-only,
  then shows a plan. Each step says why, its risk, and exactly what changes.
- **Approve plan**, **Approve next step only**, or **Stop**. Nothing changes before you approve.
- **Is it safe to update?** checks pending updates against Update Radar, plans fixes first, and
  installs with a backup.
- **Undo** appears on steps that can be reversed.
- **Caretaker+**: type a question or ask for a build (automation, script, dashboard view) and press
  **Send** to chat.

### Options

| Option | What it does |
|---|---|
| `caretaker_key` | Your key from the welcome email. |
| `agent_mode` | `plan` (approve the whole plan, default), `step` (approve each step), `auto_safe` (plans made only of backups and reloads run on their own). |
| `problem_alerts` | Hourly check for new problems: you get a notification and a plan to approve. |
| `update_alerts` | Notification when an update you haven't installed changes between Safe, Read this first and Wait. |
| `release_alerts` | Notification about breaking changes before you update. |

### Privacy

The AI only sees placeholders for people's names, IPs, emails, MACs and URLs (`<person1>`, `<ip2>`).
The table that maps them back never leaves this app. Secrets are dropped. Alert emails only name the
kind of problem.

### Safety

A backup is made before medium-risk steps (updates make their own). Every step is re-checked right
before it runs and verified afterwards; if the check fails it's undone where possible and the plan
stops. Caretaker won't disable or remove anything an automation, script, scene, helper or dashboard
uses, never updates itself, and has no shell or file access.
