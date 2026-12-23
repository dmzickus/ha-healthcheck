# What HA Health Check sees

**Never sent:** your access token, passwords, API keys, raw entity states, attributes, locations,
IP or MAC addresses, email addresses, URLs, HomeKit pairing codes.

**Sent, after you review it:** a list of findings: a score, counts (entities, integrations,
unavailable), and for each finding a title, short detail, and suggested fix. Details can include
entity IDs and integration names (for example `light.kitchen_lights`) so the report can be specific.

**Sent for the "safe to update?" check (Update Radar):** anonymous setup facts only: HA version,
install type, country, built-in integration domains in use, how many entities per domain, which device
classes exist (health-related ones, like blood glucose, are never sent), which integrations have multi-outlet devices, **whether** you
have any custom integrations (yes/no, never which ones, since the exact set can identify someone), whether
any non-admin user exists (yes/no, no names), installed app names, and whether you use YAML.
Your YAML files and dashboards are scanned **on your machine**; only `file:line` plus a fixed
message per match is sent (for example `automations.yaml:42 sun trigger with offset...`), never
file contents. The add-on reads your config folder read-only for this.

A custom integration can still be named in a *finding* if something is wrong with it (for example
"localtuya failed to start"). You see every finding before you press Send.

**"Will an update break my setup?":** worked out on your machine, for everything that can be updated. The
add-on asks your own Home Assistant what you have, which updates are waiting, and for their release notes
(Home Assistant gets those from GitHub itself). It also
downloads one public file, `check.spotty-connection.fun/api/radar/projects`, with short summaries
for popular projects. **That request is all that leaves:** it's the same file for everyone and doesn't
say what you have installed (like any web request, the server sees your IP address and the add-on
version). It's downloaded when you open the add-on's page, when Caretaker plans an update, and a few
times a day for **Update alerts** (one Home Assistant notification when a verdict changes or the notes mention a security fix, plus an event and
a sensor inside your own Home Assistant for automations; the option turns them off). When Home Assistant itself has an update waiting, it also
downloads the public bug report list described below.
For ESPHome devices, the add-on reads their YAML files here to see which parts they use; nothing from
them is sent. When each
version first showed up is remembered in a file on your machine. If your project isn't in the
public file, you still get a verdict, just no summary. The summaries are written by Google's Gemini
from public release notes; nothing about you is involved.

**Broken references:** your automations, scripts and dashboards are read **on your machine** to find
entities, devices and actions that no longer exist. Only the automation, script or dashboard's ID and the
missing IDs are in the findings, never the configs. People's names in them are replaced with `<person>`.

**Known problems:** the add-on downloads one public list of bug reports from
`check.spotty-connection.fun/api/radar/bugs`, the same for everyone, and matches it to your integrations **on
your machine**. The server sees your IP address and the add-on version, not what you use.

**Ideas for your setup:** worked out on your machine from your areas, devices, automations, dashboards and the
last 10 days of on/off history. Nothing is sent. Only if you press **Build this for me** or **Ask Caretaker for
more ideas** does that one request go to the Caretaker agent, with the placeholders described below.
Ideas can reflect the habits of anyone in the home, and any administrator who opens the page can see them.

**Check history:** each check's score and finding titles are kept in the add-on's own storage (the last 20)
to show what changed. They are never sent.

**How:** everything is collected and analysed on your own machine. Before any upload you see the
exact JSON. You can also download it, or generate a free offline report and send nothing.

**Retention:** submissions and reports are deleted after 30 days.

**Who writes the report:** the scrubbed findings are sent to Google's Gemini API to write the paid
report, with Anthropic's API as the backup. While the Gemini key is on Google's free tier, Google may
use what's sent to improve its products, and its reviewers may read it. That's one more reason
nothing personal is ever in the findings. Update Radar facts are matched by code; no AI sees them.

**Release alerts (on by default, free):** about twice a day the add-on downloads the public list of
Home Assistant breaking changes from `check.spotty-connection.fun/api/radar/bundle`. That request
carries no information about your setup (like any web request, the server sees your IP address and
the add-on version). When a new stable release is out, the add-on matches it against your setup
**on your machine** and shows one Home Assistant notification listing what affects you. That
notification is the only thing it writes, and it's dismissed once you've updated. Turn alerts off with
the add-on's **Release alerts** option.

The collector is open source: read `ha_healthcheck/healthcheck/` to verify all of this.

**The website** (`check.spotty-connection.fun`) keeps daily totals of how many people arrive from each
of our social channels (told by the link, the referring site or the app it was opened in), click install,
or send the beta form. Totals only: no cookies, and no IP address,
browser details or email is stored with them (`worker/src/visits.js`).

## Caretaker (subscription)

**What can change in your home:** only these kinds of step, and only after you approve them: make a
backup, reload an integration, change entity settings (disable, hide, rename, move to an area), remove
entities that no longer exist and nothing uses, create or edit an automation, script or dashboard view
(you see the exact difference first), and install an update after a backup. If you choose the
`auto_safe` option, plans made only of backups and reloads run without asking.

**The agent (AI):** while it looks into something it sends what it reads to our server and on to the
AI provider named above: entity IDs, states, settings, log lines, automation configs, and the names
of your integrations and waiting updates, **including custom ones**. People's names, IP and MAC
addresses, emails and URLs are replaced with placeholders like `<person1>` first, and the table that maps
them back stays on your machine. We don't store these conversations, only counts and costs. The agent runs
when you ask it to, for its weekly look-over, and when problem alerts find something new.

**Weekly check approvals by email:** for these the add-on keeps each fix's targets on your machine.
The server only sees its title and an ID, and can only answer "approved" for an ID your add-on
proposed. Right before any step runs, the add-on checks again that it's still needed.

**What's sent weekly:** the same findings as the Health Check, plus the titles of proposed fixes.
Stored for 60 days. Your email is used only for the weekly check and approval emails.
