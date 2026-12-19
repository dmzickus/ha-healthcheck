# What HA Health Check sees

**Never sent:** your access token, passwords, API keys, raw entity states, attributes, locations,
IP or MAC addresses, email addresses, URLs, HomeKit pairing codes.

**Sent, after you review it:** a list of findings: a score, counts (entities, integrations,
unavailable), and for each finding a title, short detail, and suggested fix. Details can include
entity IDs and integration names (for example `light.kitchen_lights`) so the report can be specific.

**How:** everything is collected and analysed on your own machine. Before any upload you see the
exact JSON. You can also download it, or generate a free offline report and send nothing.

**Retention:** submissions and reports are deleted after 30 days. Findings are sent to Anthropic's
API to write the report and aren't used for anything else.

The collector is open source: read `ha_healthcheck/healthcheck/` to verify all of this.
