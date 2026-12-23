# Changelog

## 0.15.0

- New sensor `sensor.health_check_updates`: which waiting updates need a look first, and why. An automation can use it to install only the rest. See the docs.
- Update alerts now arrive within minutes of a new version showing up, not up to 12 hours later.
- Caretaker's hourly check also notices when an app stops running.

## 0.14.1

- The `ha_healthcheck_security_update` event now has `clean` and `why`, so an automation can stop when the update was also flagged for something else.

## 0.14.0

- **Update alerts** now also tell you once when a waiting update looks security-related.
- For automations: that also fires the event `ha_healthcheck_security_update` inside Home Assistant (`entity_ids`, `name`, `version`, `official`). See the docs.

## 0.13.2

- Fixed: the update list couldn't see which apps need a newer Home Assistant, are experimental, or lost their app store. It now asks for each app separately.

## 0.13.1

- Fixed: ideas left out lights that Home Assistant hides because they're in a group.

## 0.13.0

- **Will an update break my setup?** now covers everything with an update waiting: apps, ESPHome devices, device firmware, Home Assistant, its operating system and Supervisor, next to custom integrations and cards.
- ESPHome: changes that can affect you are matched to the parts each device's YAML uses. The YAML is read here and never sent.
- New **Update alerts** option (on by default): one notification when an update you haven't installed changes between Safe, Read this first and Wait, or a project is pulled for security.
- Urgent fixes from Home Assistant and ESPHome themselves aren't held back for being new.
- Caretaker holds back any update marked Wait, not only custom ones.

## 0.12.0

- New: **Ideas for your setup.** Suggests automations, scripts, light groups, combined sensors and dashboard sections your home looks ready for, with YAML to paste. Plain rules on your device: no AI, nothing sent. "Build this for me" hands it to Caretaker+, which shows you a plan first.
- New: **Known problems.** Open bug reports for the integrations you use, for the Home Assistant version you run or the one waiting, including how many people say it worked before the update.
- "Is it safe to update?" now also takes those reports into account.

## 0.11.1

- Fixed: "Will an update break my setup?" couldn't read release notes on current Home Assistant, so projects outside the shared list always said "No usable notes".

## 0.11.0

- New check: **broken references.** Finds automations, scripts and dashboards that use an entity, device or action that no longer exists, and suggests the new name when it's obvious. Caretaker sees these too and can plan the fix.
- New: **Since your last check** shows what got fixed, what's new and how your score moved. Kept on your device, never sent.
- Fixed: if Home Assistant didn't answer about backups, the check said "No automatic backups" and took points off. It now says it couldn't check, and your score isn't affected.
- Your score can drop a little after this update because more is checked.

## 0.10.0

- New: **Will an update break my setup?** Safe / Read this first / Wait for every custom integration and dashboard card with an update waiting, with the reason and a link to the notes. Worked out on your device.
- Privacy: the Health Check no longer sends which custom integrations you have, only whether you have any.
- Fixed: Caretaker couldn't install updates for custom integrations, cards and most device firmware (Home Assistant refuses a built-in backup for those). It now makes a full backup first, and can put the old version of a custom integration or card back.
- Caretaker won't install a custom integration or card while Update Radar says Wait, unless you tell it to.

## 0.9.7

- Plans say what an entity change does in plain words ("Disable 1 entity: light.x") instead of internal field names.
- Step results are labelled ("Result: loaded").
- If Home Assistant is still starting, the dashboard sensors log one short line instead of a traceback.
- Caretaker is free during the beta: request a key on the website.

## 0.9.6

- Safe updates: recognize this app's own update entity by name and title (it was offered on a real install), and refuse "updates" whose latest version is older than the installed one (a HACS integration offered a downgrade). Both found on the first live run and caught before approval.

## 0.9.5

- "Is it safe to update?" always puts the pending updates in the plan (Core last), each still checked by Update Radar and backed up before it runs.
- First approved change on a real install: removed 3 leftover entities (verified).
- License: MIT.

## 0.9.4

- Agent: one placeholder per person whatever the capitalization ("Dylan", "dylan"), with the right case restored locally (ids lowercase, prose as written). Fixes a mismatch where a plan could target `light.Dylan_s_lamp`.
- Plain step names in the plan ("Reload an integration", "Automation", …).

## 0.9.3

- Publish `sensor.caretaker_status` at startup.

## 0.9.2

- The weekly check now includes the agent's look-over: a plan is prepared (never run) and you get a notification when it has steps for you.

## 0.9.1

- Two sensors for dashboards: `sensor.caretaker_status` (idle, looking, waiting_for_you, working, done,
  failed, chatting; with pending steps, things for you to do, and the plan summary) and
  `sensor.health_check_score`. The Caretaker card (HACS) shows them.
- In-app documentation (Documentation tab).

## 0.9.0

- **Chat (Caretaker+).** Ask Caretaker anything about your setup ("why do my lights turn on at 3am?") or
  ask it to build something ("make a bedtime automation", "add a dashboard view for the kitchen"). It reads
  what it needs and answers, or proposes a plan you approve like any other. Follow-ups keep the conversation.
- **Custom builds:** new `upsert_dashboard_view` step for UI-managed dashboards (diff preview, undo restores
  the dashboard), alongside automations and scripts.
- Quick buttons: "Look over my setup" and "Is it safe to update?".

## 0.8.0

- **Problem alerts (Caretaker).** Every hour the add-on compares your setup with the last check. When
  something newly breaks (an integration stops working on two checks in a row, 10+ entities of one
  integration go unavailable, no automatic backup in 3 days, disk over 90%, a new repair issue) you get a
  Home Assistant notification and the agent prepares a plan for you to approve. The email you get only
  names the kind of problem, never your devices. Each problem alerts once per day. Option `problem_alerts`.

## 0.7.0

- **Safe updating.** The agent can plan an update: for Home Assistant Core it checks Update Radar
  against your setup first (fix-first items become steps before the update, and the update is refused
  while any remain unless you say otherwise), installs with a backup, waits for HA to come back, and
  compares health with before. If integrations stop loading it tells you which, and how to restore the
  backup it made. Ask it "is it safe to update?" in the agent box.
- It never updates itself (update this app from the Apps page).

## 0.6.4

- Agent: longer wait for the server (slow AI answers no longer fail the run).

## 0.6.3

- Agent: the built-in checks (leftover and long-dead entities, reference-checked) are always added to the plan if the AI didn't cover them.

## 0.6.2

- Agent: starts with the dead-entity breakdown so plans cover it.

## 0.6.1

- Agent: new `list_unavailable` read tool (dead entities grouped by integration, days down), and it now covers every part of your request.

## 0.6.0

- **Caretaker agent (beta).** "Look over my setup" in the add-on: it investigates with read-only tools,
  then proposes a plan (each step with why, risk, an exact preview or diff, and how it will check it worked).
  Nothing changes until you approve the plan, or one step at a time. It backs up before medium-risk steps,
  re-checks each step right before running it, verifies after, and undoes a step whose check fails.
  Undo button for reversible steps. Option `agent_mode`: `plan` (default), `step`, or `auto_safe`
  (plans of only backups/reloads run on their own).
- Privacy: the agent's AI runs on our server but only sees placeholders like `<person1>` or `<ip2>`;
  the real values stay in this add-on and are swapped back in only when a step you approved runs.

## 0.5.2

- Privacy: household names (from your Home Assistant people) are replaced with `<person>` in everything sent, including entity IDs like `light.dylan_s_lamp`. Before this, names inside entity and device names could be sent.

## 0.5.1

- Fix: the add-on page's buttons and the Caretaker section did nothing (a quote in the Caretaker text broke the page's script). Added a test that checks the page's script parses.

## 0.5.0
- **Release alerts (free, on by default).** When a new Home Assistant release is out, one notification
  lists which of its breaking changes affect your setup and what to do, before you update. Matched on
  this device; only the public release notes are downloaded. Dismissed once you've updated. Turn it off
  with the **Release alerts** option.
- Option names and descriptions in the Configuration tab.
