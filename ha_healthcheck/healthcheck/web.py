"""Ingress web UI for the add-on: run -> preview exactly what's sent -> send or download."""
import json
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .payload import basic_report, build_local
from .send import send, server_url

STATE: dict = {"payload": None}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HA Health Check</title><style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#1d1d1f}
button{font-size:1rem;padding:.6rem 1.1rem;border-radius:8px;border:0;background:#0b6bcb;color:#fff;cursor:pointer;margin-right:.5rem}
button.alt{background:#e8e8ed;color:#1d1d1f} button:disabled{opacity:.5}
pre{background:#f5f5f7;padding:1rem;border-radius:8px;max-height:420px;overflow:auto;font-size:.8rem}
.up{border:1px solid #ddd;border-left:5px solid;border-radius:8px;padding:.7rem 1rem;margin:.6rem 0;overflow-wrap:anywhere}
.up.safe{border-left-color:#1a7f37}.up.read{border-left-color:#bc6c00}.up.wait{border-left-color:#cf222e}
.tag{font-weight:600}.safe .tag{color:#1a7f37}.read .tag{color:#9a5700}.wait .tag{color:#cf222e}.up p{margin:.3rem 0}.up ul{margin:.3rem 0;padding-left:1.2rem}
.note{background:#eef6ff;padding:.8rem 1rem;border-radius:8px}.hide{display:none}
</style></head><body>
<h1>HA Health Check</h1>
<p class="note">Runs read-only inside your Home Assistant. Nothing leaves your network until you press
<b>Send</b>, and you'll see every byte first. No token is created or shared: Home Assistant grants this add-on access itself.</p>
<button id="run">Run check</button>
<div id="step2" class="hide">
  <h2 id="score"></h2>
  <div id="since"></div>
  <h3>Exactly what would be sent to <span id="srv"></span></h3>
  <pre id="preview"></pre>
  <button id="send">Send &amp; get my report</button>
  <button class="alt" onclick="location.href='download'">Download JSON</button>
  <button class="alt" onclick="location.href='basic'">Free offline report</button>
</div>
<div id="result"></div>
<h2>Will an update break my setup?</h2>
<p><small>Everything in Home Assistant with an update waiting: custom integrations and cards, apps, ESPHome, device firmware and Home Assistant itself. Checked on this device. This list isn’t sent anywhere.</small></p>
<div id="ups" aria-live="polite"><p>Checking…</p></div>
<h2>Known problems</h2>
<p><small>What other people reported about the integrations you use. Public reports, matched on this device.</small></p>
<div id="bugs" aria-live="polite"><p>Checking…</p></div>
<h2>Ideas for your setup</h2>
<p><small>Automations, groups, sensors and dashboard sections your home looks ready for. Plain rules on this device, no AI, nothing sent.</small></p>
<button id="findideas">Find ideas</button><div id="ideas" aria-live="polite"></div>
<h2>Caretaker agent</h2>
<div id="agent"><p>Loading…</p></div>
<h2>Caretaker</h2>
<div id="care"><p>Loading…</p></div>
<script>
const $=id=>document.getElementById(id);
function since(d){ const c=$('since'); if(!d){c.innerHTML='<p class="note">First check. Next time, this shows what got fixed and what is new.</p>';return;}
  const diff=d.score-d.score_before, list=(t,a)=>a.length?'<p><b>'+t+'</b></p><ul>'+a.map(x=>'<li>'+x+'</li>').join('')+'</ul>':'';
  const n=d.fixed.length+d.new.length+d.first_look.length+d.changed.length;
  c.innerHTML='<div class="note"><b>Since your last check</b> ('+esc(new Date(d.at).toLocaleString())+'): '+
    (diff?'score '+(diff>0?'up ':'down ')+Math.abs(diff)+', from '+d.score_before+' to '+d.score:'score still '+d.score)+(n?'':'. Nothing changed.')+
    list('✓ Fixed',d.fixed.map(esc))+list('New',d.new.map(esc))+list('Checked for the first time',d.first_look.map(esc))+
    list('Changed',d.changed.map(x=>esc(x.before)+' → '+esc(x.after)))+'<small>Kept on this device, never sent.</small></div>'; }
$('run').onclick=async()=>{ $('run').disabled=true; $('run').textContent='Checking…';
  const r=await fetch('run',{method:'POST'}); const j=await r.json(); $('run').disabled=false; $('run').textContent='Run again';
  if(j.error){$('result').textContent='Error: '+j.error;return;}
  $('score').textContent='Score '+j.analysis.score+'/100 · '+j.analysis.findings.length+' findings';
  since(j.since);
  $('srv').textContent=j.server; $('preview').textContent=JSON.stringify(j.payload,null,2); $('step2').classList.remove('hide'); };
$('send').onclick=async()=>{ $('send').disabled=true; const r=await fetch('send',{method:'POST'}); const j=await r.json();
  if(j.error){$('result').textContent='Error: '+j.error;$('send').disabled=false;return;}
  const a=document.createElement('a'); a.href=j.url; a.target='_blank'; a.textContent='Open your report →';
  $('result').innerHTML='<h3>Sent.</h3>'; $('result').appendChild(a); };
async function care(){ const j=await (await fetch('caretaker')).json(); const c=$('care');
  if(!j.enabled){c.innerHTML='<p class="note">Caretaker looks over your setup, watches for new problems, and plans fixes and safe updates that you approve, with backup and undo ($12/mo; chat and custom builds with Caretaker+). Subscribe at <a target="_blank" href="'+j.server+'/#pricing">'+j.server+'</a>, then paste your key in this add-on’s Configuration tab.</p>';}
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

async function ups(){ const c=$('ups'); let j; try{j=await (await fetch('updates')).json();}catch(e){j={error:'Couldn’t load the list.'};}
  if(j.error){c.innerHTML='<p class="note">'+esc(j.error)+'</p>';return;}
  const KIND={integration:'custom integration',plugin:'card',theme:'theme',template:'template',app:'app',esphome:'ESPHome device',device:'device firmware',core:'system',os:'system',supervisor:'system'};
  const link=(u,k)=>/^https:\\/\\/[a-z0-9.-]+\\//i.test(u||'')?' <a target="_blank" rel="noopener noreferrer" href="'+esc(u)+'">'+(k==='app'?'About this app':'Release notes')+'</a>':'';
  let h=j.updates.length?'':'<p>All '+j.installed+' are up to date.</p>';
  j.updates.forEach(u=>{const v=['safe','read','wait'].includes(u.verdict)?u.verdict:'read';
    h+='<div class="up '+v+'"><span class="tag">'+esc(u.label)+'</span> · <b>'+esc(u.name)+'</b> <small>'+esc(KIND[u.category]||'update')+' · '+esc(u.installed)+' → '+esc(u.latest)+'</small><p>'+esc(u.why)+link(u.url,u.category)+'</p>';
    const more=(u.reasons||[]).slice(1); if(more.length||(u.quotes||[]).length){h+='<ul>'+more.map(r=>'<li>'+esc(r.text)+'</li>').join('')+(u.quotes||[]).map(q=>'<li><small>From the notes: '+esc(q)+'</small></li>').join('')+'</ul>';}
    if(u.info) h+='<p><small>'+esc(u.info)+'</small></p>';
    if((u.changes||[]).length) h+='<p><small>What changed (AI summary): '+u.changes.map(x=>'<b>'+esc(x.v)+'</b> '+esc(x.text)).join(' · ')+'</small></p>';
    h+='</div>';});
  if((j.order||[]).length>1){const n={};j.updates.forEach(u=>n[u.repo]=u.name);h+='<p><b>Careful order:</b> '+j.order.map(r=>esc(n[r]||r)).join(' → ')+'</p>';}
  if(j.skipped) h+='<p><small>'+j.skipped+' skipped by you.</small></p>';
  if((j.warnings||[]).length) h+='<h3>Installed, worth knowing</h3><ul>'+j.warnings.map(w=>'<li><b>'+esc(w.name)+'</b>: '+esc(w.text)+'</li>').join('')+'</ul>';
  h+='<p><small>Safe means the notes for every version were readable and nothing in them looks like it needs you. It isn’t a promise: make a backup first.</small></p>';
  c.innerHTML=h; }
ups();
async function bugs(){ const c=$('bugs'); let j; try{j=await (await fetch('bugs')).json();}catch(e){j={error:'Couldn’t load the reports.'};}
  if(j.error){c.innerHTML='<p class="note">'+esc(j.error)+'</p>';return;}
  let h='<p>Home Assistant '+esc(j.version)+(j.waiting?' (waiting to be installed)':' (what you run)')+'</p>'+(j.advice?'<div class="up wait"><b>'+esc(j.advice)+'</b></div>':'');
  const row=r=>'<div class="up '+(r.failing||r.many?'read':'')+'"><b>'+esc(r.name)+'</b> <small>'+esc(r.text)+'</small>'+(r.failing?'<p>This one isn’t loading on your setup right now, so check whether a report matches.</p>':'')+
    '<ul>'+r.reports.map(x=>'<li><a target="_blank" rel="noopener noreferrer" href="'+esc(x.url)+'">'+esc(x.title)+'</a> <small>'+esc(x.version)+(x.regression?' · worked before':'')+'</small></li>').join('')+'</ul></div>';
  const top=j.rows.filter(r=>r.failing||r.many), rest=j.rows.filter(r=>!(r.failing||r.many));
  h+=top.length?top.map(row).join(''):'<p>Nothing stands out for what you use.</p>';
  if(rest.length) h+='<details><summary>'+rest.length+' more with a few open reports</summary>'+rest.map(row).join('')+'</details>';
  c.innerHTML=h+'<p><small>A report isn’t proof of a bug, and most people never hit it.</small></p>'; }
bugs();
$('findideas').onclick=async()=>{const b=$('findideas'); b.disabled=true; b.textContent='Looking…'; let j;
  try{j=await (await fetch('ideas')).json();}catch(e){j={error:'Couldn’t look for ideas.'};}
  b.disabled=false; b.textContent='Look again'; showIdeas(j);};
function showIdeas(j){ const c=$('ideas'); if(j.error){c.innerHTML='<p class="note">'+esc(j.error)+'</p>';return;}
  const plus='<button class="alt" id="more">'+'Ask Caretaker for more ideas</button>';
  let h=j.ideas.length?'':j.hidden?'<p>Nothing else right now.</p>':'<p>Nothing obvious is missing. Your setup already covers what these rules look for.</p>';
  j.ideas.forEach((i,n)=>{h+='<div class="note" style="margin:.6rem 0;background:#f5f5f7"><b>'+esc(i.title)+'</b><p>'+esc(i.why)+'</p>'+(i.how?'<p><small>'+esc(i.how)+'</small></p>':'')+
    (i.yaml?'<details><summary>'+(i.kind==='layout'?'YAML for the dashboard':i.kind==='together'?'YAML for the script':'YAML for the automation')+'</summary><p><small>Paste it into the editor under Edit in YAML.</small></p><pre>'+esc(i.yaml)+'</pre></details>':'')+
    (i.ask?'<button data-build="'+n+'">Build this for me</button>':'')+'<button class="alt" data-no="'+esc(i.id)+'">Not for me</button></div>';});
  if(j.more) h+='<p><small>'+j.more+' more. Hide some to see them.</small></p>';
  if(j.elsewhere) h+='<p><small>You also use Node-RED or similar, which this can’t read, so it only suggests groups, sensors and dashboards.</small></p>';
  h+='<p>'+plus+(j.hidden?'<button class="alt" id="unhide">Show '+j.hidden+' hidden</button>':'')+'</p><p id="ideamsg"></p>'; c.innerHTML=h;
  const say=t=>{$('ideamsg').textContent=t;};
  const ask=async m=>{const a=await (await fetch('agent')).json();
    if(!a.enabled){say('Building it for you needs Caretaker+, free while it’s in beta. Request a key at check.spotty-connection.fun, or paste the YAML yourself.');return;}
    if(a.session&&['investigating','running','awaiting_approval'].includes(a.session.status)){say('Caretaker is busy or waiting for your answer below. Finish that first.');return;}
    await fetch('agent-chat',{method:'POST',body:JSON.stringify({message:m})}); say('Asked Caretaker. Nothing changes until you approve its plan below.'); setTimeout(agentView,500); $('agent').scrollIntoView({behavior:'smooth'});};
  c.querySelectorAll('[data-build]').forEach(b=>b.onclick=()=>{b.disabled=true;ask(j.ideas[+b.dataset.build].ask).finally(()=>{b.disabled=false;});});
  const hide=async id=>showIdeas(await (await fetch('idea-hide',{method:'POST',body:JSON.stringify({id})})).json());
  c.querySelectorAll('[data-no]').forEach(b=>b.onclick=()=>{b.disabled=true;hide(b.dataset.no);});
  $('more').onclick=()=>ask('Look at my setup and suggest three automations, scripts or dashboard changes that would be useful and that I don’t have yet. Only describe them, don’t plan any changes.');
  if($('unhide')) $('unhide').onclick=()=>hide(null); }

const LABEL={create_backup:"Make a backup",reload_integration:"Reload an integration",set_entity:"Change entity settings",remove_orphan_entities:"Remove leftover entities",upsert_automation:"Automation",upsert_script:"Script",upsert_dashboard_view:"Dashboard view",install_update:"Install an update"};
const RISK={none:"#1a7f37",low:"#9a6700",medium:"#bc4c00",high:"#cf222e"};
const ICON={pending:"○",running:"◐",done:"✓",failed:"✗",undone:"↺",skipped:"–",cancelled:"–"};
let agentTimer=null;
async function agentView(){ const j=await (await fetch("agent")).json(); const c=$("agent"); clearTimeout(agentTimer);
  if(!j.enabled){c.innerHTML="<p class='note'>The agent looks over your whole setup, works out what is wrong, and proposes a plan you approve before anything changes. It comes with Caretaker.</p>";return;}
  const s=j.session; let h="";
  const idle=!s||["done","failed","stopped","chatting"].includes(s.status);
  if(s&&s.trigger==="chat"&&(s.chat||[]).length){
    h+="<div style='max-height:360px;overflow:auto;margin:.5rem 0'>";
    s.chat.forEach(m=>{const me=m.role==="you"; h+="<div style='margin:.35rem 0;text-align:"+(me?"right":"left")+"'><span style='display:inline-block;max-width:85%;padding:.5rem .8rem;border-radius:12px;white-space:pre-wrap;text-align:left;background:"+(me?"#0b6bcb;color:#fff":"#f0f0f3")+"'>"+esc(m.text)+"</span></div>";});
    h+="</div>";}
  if(idle){ h+="<p><input id='areq' placeholder='Ask or tell Caretaker something (e.g. my Roomba is offline, or make a bedtime automation)' style='width:100%;padding:.5rem;border-radius:8px;border:1px solid #ccc'></p>"+
    "<button id='achat'>Send</button><button class='alt' id='astart'>Look over my setup</button><button class='alt' id='aupd'>Is it safe to update?</button> <small>Mode: "+esc(j.mode)+"</small>"; }
  if(s){
    h+="<div class='note' style='margin-top:1rem'><b>"+esc({investigating:"Looking into it…",chatting:"Caretaker answered",awaiting_approval:"Waiting for your approval",running:"Working…",done:"Finished",failed:"Stopped: something went wrong",stopped:"Stopped"}[s.status]||s.status)+"</b>";
    if(s.request&&s.trigger!=="chat") h+="<br><small>You asked: "+esc(s.request)+"</small>";
    if(s.status==="investigating") h+="<br><small>"+(s.reads||[]).length+" things checked so far</small>";
    if(s.error) h+="<br>⚠ "+esc(s.error);
    if(s.message) h+="<p>"+esc(s.message)+"</p>";
    h+="</div>";
    const p=s.plan;
    if(p){
      if(p.summary) h+="<p>"+esc(p.summary)+"</p>";
      if((p.needs_human||[]).length){h+="<h3>Needs you</h3><ul>";p.needs_human.forEach(x=>h+="<li>"+esc(x)+"</li>");h+="</ul>";}
      if(p.steps.length){h+="<h3>Plan</h3>";
        p.steps.forEach(x=>{h+="<div class='note' style='margin:.5rem 0;background:#f5f5f7'><b>"+(ICON[x.status]||"")+" "+x.n+". "+esc(LABEL[x.tool]||x.tool.replace(/_/g," "))+"</b> <small style='color:"+(RISK[x.risk]||"#333")+"'>risk: "+x.risk+"</small>";
          if(x.why) h+="<br>"+esc(x.why);
          if(x.preview) h+="<pre style='max-height:220px'>"+esc(x.preview)+"</pre>";
          if(x.success) h+="<small>Done when: "+esc(x.success)+"</small><br>";
          if(x.result) h+="<small>Result: "+esc(x.result)+"</small>";
          if(x.status==="done"&&x.undo) h+=" <button class='alt' data-undo='"+x.n+"'>Undo</button>";
          h+="</div>";});}
      if(s.status==="awaiting_approval"){
        const risky=p.steps.some(x=>x.status==="pending"&&["medium","high"].includes(x.risk));
        if(risky) h+="<p><small>A backup is made before any medium-risk step. Each step is checked right after it runs; if the check fails it is undone and the plan stops.</small></p>";
        if(j.mode!=="step") h+="<button id='aplan'>Approve plan</button>";
        h+="<button class='alt' id='anext'>Approve next step only</button><button class='alt' id='astop'>Stop</button>";}
    }
  }
  c.innerHTML=h;
  const on=(id,f)=>{const b=$(id); if(b) b.onclick=f;};
  on("astart",async()=>{$("astart").disabled=true; await fetch("agent-start",{method:"POST",body:JSON.stringify({request:$("areq").value})}); agentView();});
  on("aupd",async()=>{$("aupd").disabled=true; await fetch("agent-start",{method:"POST",body:JSON.stringify({request:"Is it safe to update?",trigger:"update"})}); agentView();});
  const send=async()=>{const v=$("areq").value.trim(); if(!v) return; $("achat").disabled=true; await fetch("agent-chat",{method:"POST",body:JSON.stringify({message:v})}); agentView();};
  on("achat",send); const box=$("areq"); if(box) box.onkeydown=e=>{if(e.key==="Enter") send();};
  on("aplan",async()=>{$("aplan").disabled=true; await fetch("agent-approve",{method:"POST",body:JSON.stringify({which:"plan"})}); agentView();});
  on("anext",async()=>{$("anext").disabled=true; await fetch("agent-approve",{method:"POST",body:JSON.stringify({which:"next"})}); agentView();});
  on("astop",async()=>{await fetch("agent-stop",{method:"POST"}); agentView();});
  c.querySelectorAll("[data-undo]").forEach(b=>b.onclick=async()=>{b.disabled=true; await fetch("agent-undo",{method:"POST",body:JSON.stringify({n:+b.dataset.undo})}); agentView();});
  if(s&&["investigating","running"].includes(s.status)) agentTimer=setTimeout(agentView,2500);
}
agentView();
</script></body></html>"""


def _agent_run(key, request, trigger="manual"):
    from . import agent
    try:
        s = agent.investigate(key, trigger, request)
        steps = [x for x in ((s or {}).get("plan") or {}).get("steps", []) if x["status"] == "pending"]
        # auto_safe: plans made only of risk-"none" steps (backups, reloads) run without asking
        if agent.mode() == "auto_safe" and steps and all(x["risk"] == "none" for x in steps):
            agent.approve("plan")
    except Exception:
        traceback.print_exc()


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
        elif path == "agent":
            from . import agent
            self._json({"enabled": bool(care_key()), "mode": agent.mode(), "session": agent.current()})
        elif path == "updates":
            try:
                from .agent_tools import HA
                from .updates import check
                self._json(check(HA()))
            except Exception as e:
                traceback.print_exc()
                self._json({"error": f"Couldn't read your updates: {type(e).__name__}", "updates": [], "warnings": []})
        elif path in ("bugs", "ideas"):
            try:
                from . import known_bugs, suggest
                from .agent_tools import HA
                self._json((known_bugs if path == "bugs" else suggest).check(HA()))
            except Exception as e:
                traceback.print_exc()
                self._json({"error": f"Couldn't read your setup: {type(e).__name__}", "rows": [], "ideas": []})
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
                from .history import record
                STATE["payload"], entry = build_local(collect())
                since = record(entry)
                from .status import publish_score
                an = STATE["payload"]["analysis"]
                publish_score(an.get("score"), len(an.get("findings") or []))
                self._json({"payload": STATE["payload"], "analysis": STATE["payload"]["analysis"], "since": since, "server": server_url()})
            elif path == "send":
                if not STATE["payload"]:
                    return self._json({"error": "Run the check first"}, 400)
                self._json(send(STATE["payload"]))
            elif path == "idea-hide":
                from . import suggest
                from .agent_tools import HA
                suggest.dismiss(self._body().get("id"))
                self._json(suggest.check(HA()))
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
            elif path == "agent-start":
                from . import agent
                if not care_key():
                    return self._json({"error": "Caretaker key needed"}, 403)
                body = self._body()
                req = str(body.get("request") or "").strip()[:500] or None
                trig = "update" if body.get("trigger") == "update" else "manual"
                threading.Thread(target=_agent_run, args=(care_key(), req, trig), daemon=True).start()
                self._json({"ok": True})
            elif path == "agent-chat":
                if not care_key():
                    return self._json({"error": "Caretaker key needed"}, 403)
                msg = str(self._body().get("message") or "").strip()[:2000]
                if not msg:
                    return self._json({"error": "empty message"}, 400)
                threading.Thread(target=_agent_run, args=(care_key(), msg, "chat"), daemon=True).start()
                self._json({"ok": True})
            elif path == "agent-approve":
                from . import agent
                which = self._body().get("which", "plan")
                if agent.mode() == "step" and which == "plan":
                    which = "next"
                self._json({"session": agent.approve("next" if which == "next" else "plan")})
            elif path == "agent-stop":
                from . import agent
                self._json({"session": agent.stop()})
            elif path == "agent-undo":
                from . import agent
                self._json({"session": agent.undo_step(int(self._body()["n"]))})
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
