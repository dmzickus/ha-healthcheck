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
<h2>Caretaker</h2>
<div id="care"><p>Loading…</p></div>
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
async function care(){ const j=await (await fetch('caretaker')).json(); const c=$('care');
  if(!j.enabled){c.innerHTML='<p class="note">Caretaker checks your setup every week and offers one-tap fixes ($12/mo). Subscribe at <a target="_blank" href="'+j.server+'/#pricing">'+j.server+'</a>, then paste your key in this add-on\'s Configuration tab.</p>';}
  else c.innerHTML='<p>Last check: '+(j.last_check||'never')+(j.score!=null?' · score '+j.score:'')+' <button class="alt" id="cnow">Check now</button></p>'+(j.error?'<p class="note">⚠ '+esc(j.error)+' (retrying automatically)</p>':'');
  const acts=j.actions||[]; let h=acts.length?'<h3>Proposed fixes</h3>':'<p>No fixes waiting.</p>';
  acts.forEach(a=>{h+='<div class="note" style="margin:.5rem 0"><b>'+esc(a.title)+'</b><br>'+esc(a.why)+'<br><small>risk: '+a.risk+(a.reversible?' · can undo':' · permanent')+'</small><br>'+(a.blocked?'<small>⏸ '+esc(a.blocked)+'</small>':'<button data-a="'+a.id+'">Apply</button>')+'</div>';});
  const log=(j.log||[]).slice(-8).reverse(); if(log.length){h+='<h3>Recent changes</h3><ul>';log.forEach((l,i)=>{h+='<li>'+esc(l.at)+' · '+esc(l.title)+' · '+(l.ok?'done ('+l.changed+')':'failed: '+esc(l.error||''))+(l.undo&&!l.undone?' <button class="alt" data-u="'+(j.log.length-1-i)+'">Undo</button>':'')+'</li>';});h+='</ul>';}
  c.insertAdjacentHTML('beforeend',h);
  c.querySelectorAll('[data-a]').forEach(b=>b.onclick=async()=>{b.disabled=true;b.textContent='Applying…';await fetch('care-apply',{method:'POST',body:JSON.stringify({ids:[b.dataset.a]})});care();});
  c.querySelectorAll('[data-u]').forEach(b=>b.onclick=async()=>{b.disabled=true;await fetch('care-undo',{method:'POST',body:JSON.stringify({index:+b.dataset.u})});care();});
  const n=$('cnow'); if(n) n.onclick=async()=>{n.disabled=true;n.textContent='Checking…';await fetch('care-check',{method:'POST'});care();}; }
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
care();
</script></body></html>"""


def care_key() -> str:
    return os.environ.get("CARETAKER_KEY", "").strip()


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
        elif path == "caretaker":
            from . import caretaker as ct
            st = ct.load()
            self._json({"enabled": bool(care_key()), "server": server_url(), "last_check": st.get("last_check"),
                        "score": st.get("score"), "error": st.get("last_error"), "log": st["log"], "version": ct.VERSION,
                        "actions": [{**ct.public(a), "blocked": ct.blocked(a, st.get("policy"))} for a in st["actions"]]})
        elif path == "basic" and STATE["payload"]:
            self._send(200, basic_report(STATE["payload"]).encode(), "text/markdown; charset=utf-8")
        else:
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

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
            elif path == "care-check":
                from . import caretaker as ct
                ct.run_check(care_key())
                self._json({"ok": True})
            elif path == "care-apply":
                from . import caretaker as ct
                self._json({"results": ct.apply(self._body().get("ids", []), care_key(), "sidebar")})
            elif path == "care-undo":
                from . import caretaker as ct
                with ct.LOCK:
                    st = ct.load()
                    entry = st["log"][int(self._body()["index"])]
                    if entry.get("undo") and not entry.get("undone"):
                        ct.undo(entry["undo"])
                        entry["undone"] = True
                        ct.save(st)
                self._json({"ok": True})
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
