"""Ingress web UI for the add-on: run -> preview exactly what's sent -> send or download."""
import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .payload import basic_report, build
from .send import send, server_url

STATE: dict = {"payload": None}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HA Health Check</title><style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#1d1d1f}
button{font-size:1rem;padding:.6rem 1.1rem;border-radius:8px;border:0;background:#0b6bcb;color:#fff;cursor:pointer;margin-right:.5rem}
button.alt{background:#e8e8ed;color:#1d1d1f} button:disabled{opacity:.5}
pre{background:#f5f5f7;padding:1rem;border-radius:8px;max-height:420px;overflow:auto;font-size:.8rem}
.note{background:#eef6ff;padding:.8rem 1rem;border-radius:8px}.hide{display:none}
</style></head><body>
<h1>HA Health Check</h1>
<p class="note">Runs read-only inside your Home Assistant. Nothing leaves your network until you press
<b>Send</b>, and you'll see every byte first. No token is created or shared: Home Assistant grants this add-on access itself.</p>
<button id="run">Run check</button>
<div id="step2" class="hide">
  <h2 id="score"></h2>
  <h3>Exactly what would be sent to <span id="srv"></span></h3>
  <pre id="preview"></pre>
  <button id="send">Send &amp; get my report</button>
  <button class="alt" onclick="location.href='download'">Download JSON</button>
  <button class="alt" onclick="location.href='basic'">Free offline report</button>
</div>
<div id="result"></div>
<script>
const $=id=>document.getElementById(id);
$('run').onclick=async()=>{ $('run').disabled=true; $('run').textContent='Checking…';
  const r=await fetch('run',{method:'POST'}); const j=await r.json(); $('run').disabled=false; $('run').textContent='Run again';
  if(j.error){$('result').textContent='Error: '+j.error;return;}
  $('score').textContent='Score '+j.analysis.score+'/100 · '+j.analysis.findings.length+' findings';
  $('srv').textContent=j.server; $('preview').textContent=JSON.stringify(j.payload,null,2); $('step2').classList.remove('hide'); };
$('send').onclick=async()=>{ $('send').disabled=true; const r=await fetch('send',{method:'POST'}); const j=await r.json();
  if(j.error){$('result').textContent='Error: '+j.error;$('send').disabled=false;return;}
  const a=document.createElement('a'); a.href=j.url; a.target='_blank'; a.textContent='Open your report →';
  $('result').innerHTML='<h3>Sent.</h3>'; $('result').appendChild(a); };
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        if path == "download" and STATE["payload"]:
            self._send(200, json.dumps(STATE["payload"], indent=2).encode(), "application/json",
                       {"Content-Disposition": "attachment; filename=ha-healthcheck.json"})
        elif path == "basic" and STATE["payload"]:
            self._send(200, basic_report(STATE["payload"]).encode(), "text/markdown; charset=utf-8")
        else:
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        try:
            if path == "run":
                from .collect import collect
                STATE["payload"] = build(collect())
                self._json({"payload": STATE["payload"], "analysis": STATE["payload"]["analysis"], "server": server_url()})
            elif path == "send":
                if not STATE["payload"]:
                    return self._json({"error": "Run the check first"}, 400)
                self._json(send(STATE["payload"]))
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # surface errors in the UI instead of a blank page
            traceback.print_exc()
            self._json({"error": str(e)}, 500)

    def log_message(self, *args):
        pass


def serve():
    port = int(os.environ.get("PORT", "8099"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    serve()
