"""Stack Check command line.

  python -m stackcheck.main                    # collect, write out/payload.json + out/basic-report.md
  python -m stackcheck.main --send             # also upload the payload (read it first)
  python -m stackcheck.main --fixture f.json   # offline, from a saved raw file
  python -m stackcheck.main --serve            # web UI on :8099 (+ Caretaker loop if CARETAKER_KEY is set)
  python -m stackcheck.main --caretaker        # Caretaker loop (weekly check + approved fixes)
"""
import argparse
import json
import os
from pathlib import Path

from .payload import basic_report, build


def send(payload: dict) -> dict:
    from .http import request
    server = os.environ.get("SERVER_URL", "https://check.spotty-connection.fun").rstrip("/")
    return request(server + "/api/submit", method="POST", body=payload, timeout=30)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--fixture")
    p.add_argument("--send", action="store_true")
    p.add_argument("--serve", action="store_true")
    p.add_argument("--caretaker", action="store_true")
    p.add_argument("--no-radar", action="store_true")
    p.add_argument("--save-raw", action="store_true", help="also write out/raw.json (stays local; useful for debugging)")
    args = p.parse_args()

    if args.serve:
        key = os.environ.get("CARETAKER_KEY", "").strip()
        if key:  # weekly check + approvals in the background
            import threading
            from .caretaker import loop
            threading.Thread(target=loop, args=(key,), daemon=True).start()
        from .web import serve
        return serve()
    if args.caretaker:
        from .caretaker import loop
        return loop(os.environ.get("CARETAKER_KEY", "").strip())

    out = Path(os.environ.get("OUT_DIR", "/out"))
    out.mkdir(parents=True, exist_ok=True)
    if args.fixture:
        raw = json.loads(Path(args.fixture).read_text())
    else:
        from .collect import collect
        raw = collect(with_radar=not args.no_radar)
    if args.save_raw:
        (out / "raw.json").write_text(json.dumps(raw, indent=2, default=str))
    payload = build(raw)
    (out / "payload.json").write_text(json.dumps(payload, indent=2))
    (out / "basic-report.md").write_text(basic_report(payload))
    a = payload["analysis"]
    errs = [f"{k}: {e}" for k, v in raw.items() if isinstance(v, dict) for e in v.get("errors", [])]
    errs += [f"{app}: {e}" for app, v in (raw.get("arr") or {}).items() for e in v.get("errors", [])]
    print(f"Score {a['score']}/100, {len(a['findings'])} findings, {a['container_count']} containers.")
    print("Checked: " + ", ".join(k for k, v in payload["coverage"].items() if v))
    for e in errs:
        print("  could not read " + e)
    print(f"Exactly what would be sent: {out / 'payload.json'}  ·  free report: {out / 'basic-report.md'}")
    if args.send:
        r = send(payload)
        print(f"Report: {r.get('url')}")


if __name__ == "__main__":
    main()
