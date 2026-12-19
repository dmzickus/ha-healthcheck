"""Local web UI on :8099: run -> preview exactly what's sent -> send or download; Caretaker fixes."""
import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .payload import basic_report, build

STATE: dict = {"payload": None}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stack Check</title><style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#1d1d1f}
button{font-size:1rem;padding:.6rem 1.1rem;border-radius:8px;border:0;background:#0b6bcb;color:#fff;cursor:pointer;margin:.2rem .5rem .2rem 0}
button.alt{background:#e8e8ed;color:#1d1d1f} button:disabled{opacity:.5}
pre{background:#f5f5f7;padding:1rem;border-radius:8px;max-height:420px;overflow:auto;font-size:.8rem}
.note{background:#eef6ff;padding:.8rem 1rem;border-radius:8px}.hide{display:none}
</style></head><body>
<h1>Stack Check</h1>
<p class="note">Read-only check of your Docker host, Immich, Jellyfin and *arr apps. Your API keys stay in your
<code>.env</code>. Nothing leaves this machine until you press <b>Send</b>, and you see every byte first.</p>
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
<h2>Caretaker</h2><div id="care"><p>Loading…</p></div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
$('run').onclick=async()=>{ $('run').disabled=true; $('run').textContent='Checking…';
  const j=await (await fetch('run',{method:'POST'})).json(); $('run').disabled=false; $('run').textContent='Run again';
  if(j.error){$('result').textContent='Error: '+j.error;return;}
  $('score').textContent='Score '+j.payload.analysis.score+'/100 · '+j.payload.analysis.findings.length+' findings';
  $('srv').textContent=j.server; $('preview').textContent=JSON.stringify(j.payload,null,2); $('step2').classList.remove('hide'); };
$('send').onclick=async()=>{ $('send').disabled=true; const j=await (await fetch('send',{method:'POST'})).json();
  if(j.error){$('result').textContent='Error: '+j.error;$('send').disabled=false;return;}
  $('result').innerHTML='<h3>Sent.</h3><a target="_blank" href="'+esc(j.url)+'">Open your report →</a>'; };
async function care(){ const j=await (await fetch('caretaker')).json(); const c=$('care');
  let h=j.enabled?'<p>Last check: '+esc(j.last_check||'never')+(j.score!=null?' · score '+j.score:'')+' <button class="alt" id="cnow">Check now</button></p>'
    :'<p class="note">Caretaker checks your stack every week and offers fixes you approve by email. Subscribe at <a target="_blank" href="'+esc(j.server)+'/#pricing">'+esc(j.server)+'</a> and set CARETAKER_KEY.</p>';
  const acts=j.actions||[]; h+=acts.length?'<h3>Proposed fixes</h3>':'';
  acts.forEach(a=>{h+='<div class="note" style="margin:.5rem 0"><b>'+esc(a.title)+'</b><br>'+esc(a.why)+'<br><button data-a="'+a.id+'">Apply</button></div>';});
  (j.log||[]).slice(-8).reverse().forEach((l,i)=>{if(!i)h+='<h3>Recent changes</h3>';h+='<div>'+esc(l.at)+' · '+esc(l.title)+' · '+(l.ok?'done':'failed: '+esc(l.error||''))+'</div>';});
  c.innerHTML=h;
  c.querySelectorAll('[data-a]').forEach(b=>b.onclick=async()=>{b.disabled=true;b.textContent='Applying…';await fetch('care-apply',{method:'POST',body:JSON.stringify({ids:[b.dataset.a]})});care();});
  const n=$('cnow'); if(n) n.onclick=async()=>{n.disabled=true;n.textContent='Checking…';await fetch('care-check',{method:'POST'});care();}; }
care();
</script></body></html>"""


def server() -> str:
    return os.environ.get("SERVER_URL", "https://check.spotty-connection.fun").rstrip("/")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        p = self.path.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        if p == "download" and STATE["payload"]:
            return self._send(200, json.dumps(STATE["payload"], indent=2).encode(), "application/json",
                              {"Content-Disposition": "attachment; filename=stack-check.json"})
        if p == "basic" and STATE["payload"]:
            return self._send(200, basic_report(STATE["payload"]).encode(), "text/markdown; charset=utf-8",
                              {"Content-Disposition": "attachment; filename=stack-check-basic.md"})
        if p == "caretaker":
            from . import caretaker as ct
            st = ct.load()
            return self._json({"enabled": bool(os.environ.get("CARETAKER_KEY")), "server": server(),
                               "last_check": st.get("last_check"), "score": st.get("score"),
                               "actions": [ct.public(a) for a in st.get("actions") or []], "log": st.get("log") or []})
        self._send(200, PAGE.encode(), "text/html; charset=utf-8")

    def do_POST(self):
        p = self.path.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0) or 0)
        try:
            if p == "run":
                from .collect import collect
                STATE["payload"] = build(collect())
                return self._json({"payload": STATE["payload"], "server": server()})
            if p == "send" and STATE["payload"]:
                from .main import send
                return self._json(send(STATE["payload"]))
            if p == "care-check":
                from . import caretaker as ct
                st = ct.run_check(os.environ.get("CARETAKER_KEY") or None)
                return self._json({"ok": True, "actions": len(st["actions"])})
            if p == "care-apply":
                from . import caretaker as ct
                ids = (json.loads(body or b"{}").get("ids") or [])[:20]
                return self._json({"results": ct.apply(ids, os.environ.get("CARETAKER_KEY") or None, "local")})
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)[:300]}, 500)
        self._json({"error": "not found"}, 404)


def serve(port: int = 8099):
    print(f"Stack Check UI on http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
