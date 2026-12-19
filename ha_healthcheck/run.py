"""Add-on entry: read options, optionally run once (log only, nothing sent), start the ingress UI."""
import json
import os
from pathlib import Path

opts = {}
p = Path("/data/options.json")
if p.exists():
    opts = json.loads(p.read_text())
    os.environ.setdefault("SERVER_URL", opts.get("server_url", ""))

if opts.get("run_on_start"):
    # Self-test: proves the add-on's API access works. Prints a summary to the log; sends nothing.
    try:
        from healthcheck.collect import collect
        from healthcheck.payload import build
        raw = collect()
        missing = [k for k in ("config_entries", "entity_registry", "repairs", "notifications", "system_log", "backup_info") if raw.get(k) is None]
        a = build(raw)["analysis"]
        print(f"[self-test] score={a['score']} findings={len(a['findings'])} entities={a['entity_count']} "
              f"integrations={a['integration_count']} missing_sections={missing or 'none'}", flush=True)
        for f in a["findings"][:15]:
            print(f"[self-test] {f['severity']}: {f['title']}", flush=True)
    except Exception as e:
        print(f"[self-test] FAILED: {e!r}", flush=True)

from healthcheck.web import serve  # noqa: E402

serve()
