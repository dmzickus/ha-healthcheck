"""Command-line mode (standalone Docker).

  python -m healthcheck.main                 # collect, write payload + basic report to /out
  python -m healthcheck.main --send          # also send the payload to the server
  python -m healthcheck.main --fixture f.json
"""
import argparse
import json
import os
from pathlib import Path

from .payload import basic_report, build
from .send import send


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--fixture")
    p.add_argument("--send", action="store_true", help="upload the findings (you can read them in /out first)")
    args = p.parse_args()

    out = Path(os.environ.get("OUT_DIR", "/out"))
    out.mkdir(parents=True, exist_ok=True)
    if args.fixture:
        raw = json.loads(Path(args.fixture).read_text())
    else:
        from .collect import collect
        raw = collect()

    payload = build(raw)
    (out / "payload.json").write_text(json.dumps(payload, indent=2))
    (out / "basic-report.md").write_text(basic_report(payload))
    a = payload["analysis"]
    print(f"Score {a['score']}/100, {len(a['findings'])} findings.")
    print(f"Exactly what would be sent: {out / 'payload.json'}")

    if args.send:
        r = send(payload)
        print(f"Report: {r['url']}")


if __name__ == "__main__":
    main()
