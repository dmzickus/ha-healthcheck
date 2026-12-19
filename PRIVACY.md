# What HA Health Check sees

**Never sent:** your access token, passwords, API keys, raw entity states, attributes, locations,
IP or MAC addresses, email addresses, URLs, HomeKit pairing codes.

**Sent, after you review it:** a list of findings: a score, counts (entities, integrations,
unavailable), and for each finding a title, short detail, and suggested fix. Details can include
entity IDs and integration names (for example `light.kitchen_lights`) so the report can be specific.

**Sent for the "safe to update?" check (Update Radar):** anonymous setup facts only: HA version,
install type, country, integration domains in use, how many entities per domain, which device
classes exist (health-related ones, like blood glucose, are never sent), which integrations have multi-outlet devices, custom integration domains, whether
any non-admin user exists (yes/no, no names), installed app names, and whether you use YAML.
Your YAML files and dashboards are scanned **on your machine**; only `file:line` plus a fixed
message per match is sent (for example `automations.yaml:42 sun trigger with offset...`), never
file contents. The add-on reads your config folder read-only for this.

**How:** everything is collected and analysed on your own machine. Before any upload you see the
exact JSON. You can also download it, or generate a free offline report and send nothing.

**Retention:** submissions and reports are deleted after 30 days. Findings are sent to Anthropic's
API to write the report and aren't used for anything else. Update Radar facts are matched
by code; no AI sees them.

The collector is open source: read `ha_healthcheck/healthcheck/` to verify all of this.

## Caretaker (subscription)

**What changes in your home:** only these four kinds of fix, and only after you approve each one
(by email or in the sidebar): make a backup, reload a stuck integration, remove entities that no
longer exist and nothing uses, disable entities that have been dead for 14+ days (undoable).

**Who decides:** the add-on proposes fixes and keeps their targets (integration IDs, entity lists)
on your machine. The server only sees each fix's title and an ID, and can only answer "approved"
for an ID your add-on proposed. It cannot add or change fixes. Right before applying, the add-on
re-checks each fix and skips anything that's no longer needed.

**What's sent weekly:** the same findings as the Health Check, plus the titles of proposed fixes.
Stored for 60 days. Your email is used only for the weekly check and approval emails.
