// Caretaker agent: the model proxy. POST /api/agent/step
//
// The loop runs in the customer's add-on. Each call here sends the (already scrubbed) conversation
// so far; we answer with the model's next move, one of:
//   { type: "calls", calls: [{ tool, args }] }       read tools to run next
//   { type: "plan", summary, steps: [...], needs_human: [...] }
//   { type: "done", message }
// We never store the conversation. We only count usage per subscription per day.
// The tool list comes from the add-on, but only names on our allowlist are offered to the model,
// so the server can only ever narrow what the agent may do.

import { sha256 } from "./caretaker.js";
import { getPolicy, versionTooOld, event } from "./ops.js";
import { writeReport } from "./writer.js";
import { sendEmail } from "./caretaker.js";

export const READ_TOOLS = ["get_overview", "list_unavailable", "list_integrations", "get_integration", "search_entities", "get_entity",
  "references", "get_logs", "get_history", "get_automation", "get_script", "list_repairs", "list_updates", "get_backups", "get_update_radar"];
export const WRITE_TOOLS = ["create_backup", "reload_integration", "set_entity", "remove_orphan_entities",
  "upsert_automation", "upsert_script", "upsert_dashboard_view", "install_update"];
// Optional stronger model(s) for the agent (comma list in the AGENT_MODEL var), tried before the report model.
// Off by default: on the free tier the bigger Flash models were too slow for an interactive loop (timeouts).
export const AGENT_MODELS = "";
export const DAILY_STEPS = { care: 150, care_plus: 400 };
const MAX_BODY = 400_000;

const json = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json" } });

export const SYSTEM = `You are Caretaker, a careful Home Assistant technician working inside a customer's home.
You investigate with read tools, then propose a plan of write steps that the owner approves before anything changes.

Privacy: names, IPs, emails, MACs and URLs appear as placeholders like <person1> or <ip2>. Use them exactly
as given (e.g. "light.<person1>_s_lamp"); never invent new placeholders and never guess what they stand for.

How to work
- Cover every part of the owner's request; don't stop after the first finding.
- Start from the overview. Read only what you need (each read costs budget). Prefer get_integration,
  get_entity, references and get_logs to understand a problem before planning.
- Find the cause, not just the symptom. If something can't be fixed with your write tools (a device is
  unplugged, offline, on a different network, needs a password, needs a physical action, or needs
  a change outside Home Assistant), put a short, specific instruction for the owner in needs_human
  instead of a step.
- Unavailable entities: use list_unavailable. For each group decide: the integration is failing (fix it or
  tell the owner what to check), the device is gone for good (entities "not_provided" for a long time:
  remove_orphan_entities if references shows nothing uses them), or the device is just offline a long time
  (14+ days and unused: set_entity disabled=true, which the owner can undo). Check references first.
  Leave groups alone when the device is probably coming back (a few days) and say so.
- Be conservative. Never disable or remove anything that is used by automations, scripts, scenes,
  helpers or dashboards. Don't remove entities of an integration that is merely retrying.
  Prefer reversible steps (set_entity disabled) over permanent ones (remove_orphan_entities).
- Your plan must say something about every unavailable group with 5 or more entities: a step, a needs_human
  instruction, or one sentence in the summary on why you're leaving it.
- Updates: only when the owner asks or it's the update check. For Home Assistant Core, call get_update_radar
  first; put fixes for "fix_first" items as steps BEFORE install_update, and mention "take_a_look" items in
  the summary. One install_update per plan, Core last. Never set accept_flagged unless the owner said to.
- Keep plans short: the few steps that matter most, max 10. One step can cover up to 25 entities.
- For automations and scripts, give the complete new config (HA's modern syntax: triggers/conditions/actions).
- If nothing needs doing, answer "done" with a one-paragraph summary.

Answer with exactly one JSON object and nothing else:
{"type":"calls","calls":[{"tool":"<read tool>","args":{...}}]}             (up to 8 reads at once)
{"type":"plan","summary":"<plain-English summary for the owner>","steps":[{"tool":"<write tool>","args":{...},"why":"<one line>","success":"<how we'll know it worked>"}],"needs_human":["<instruction>"]}
{"type":"done","message":"<summary for the owner>"}

Chat (only when the conversation says CHAT MODE): the owner is talking to you. Answer questions with
{"type":"reply","message":"<plain answer, short, no markdown tables>"} after reading what you need. When they ask
for a change or a build (automation, script, dashboard view), propose it as a plan; it's shown as a diff and
they approve it. Never claim you changed something: only approved plan steps change anything.`;

function toolText(tools) {
  const r = tools?.read || {}, w = tools?.write || {};
  const line = (k, v, risk) => `- ${k}(${Object.entries(v?.args || {}).map(([a, t]) => `${a}: ${t}`).join(", ")})${risk ? ` [risk ${risk}]` : ""}: ${String(v?.about || "").slice(0, 200)}`;
  return "Read tools:\n" + READ_TOOLS.filter((k) => r[k]).map((k) => line(k, r[k])).join("\n") +
    "\n\nWrite tools (plan steps only):\n" + WRITE_TOOLS.filter((k) => w[k]).map((k) => line(k, w[k], w[k].risk)).join("\n");
}

export function buildPrompt(body) {
  const chat = body.trigger === "chat" ? "\n\nCHAT MODE: the owner is chatting with you." : "";
  const convo = (body.messages || []).slice(-40).map((m) =>
    `${m.role === "model" ? "YOU" : "HOME ASSISTANT"}:\n${String(m.content || "").slice(0, 20000)}`).join("\n\n");
  return `${SYSTEM}${chat}\n\n${toolText(body.tools)}\n\nRead budget left: ${Math.max(0, Number(body.reads_left) || 0)}` +
    (Number(body.reads_left) <= 0 ? " (none: make your plan or say done now)" : "") + `\n\n${convo}\n\nYOU:`;
}

// Pull the first JSON object out of a model answer (tolerates ```json fences and chatter).
export function parseMove(text) {
  const s = String(text || "").replace(/```(?:json)?/gi, "");
  const start = s.indexOf("{");
  if (start < 0) throw new Error("no JSON in answer");
  let depth = 0, inStr = false, esc = false;
  for (let i = start; i < s.length; i++) {
    const c = s[i];
    if (inStr) { if (esc) esc = false; else if (c === "\\") esc = true; else if (c === '"') inStr = false; continue; }
    if (c === '"') inStr = true;
    else if (c === "{") depth++;
    else if (c === "}" && --depth === 0) return JSON.parse(s.slice(start, i + 1));
  }
  throw new Error("unterminated JSON in answer");
}

// Keep only well-formed moves using allowed tools.
export function cleanMove(m, chat = false) {
  if (!m || typeof m !== "object") throw new Error("answer is not an object");
  if (m.type === "reply") {
    if (!chat) throw new Error("reply is only for chat");
    return { type: "reply", message: String(m.message || "").slice(0, 4000) };
  }
  if (m.type === "calls") {
    const calls = (Array.isArray(m.calls) ? m.calls : []).filter((c) => c && READ_TOOLS.includes(c.tool)).slice(0, 8)
      .map((c) => ({ tool: c.tool, args: c.args && typeof c.args === "object" && !Array.isArray(c.args) ? c.args : {} }));
    if (!calls.length) throw new Error("no valid read calls");
    return { type: "calls", calls };
  }
  if (m.type === "plan") {
    const steps = (Array.isArray(m.steps) ? m.steps : []).filter((s) => s && WRITE_TOOLS.includes(s.tool)).slice(0, 10)
      .map((s) => ({ tool: s.tool, args: s.args && typeof s.args === "object" && !Array.isArray(s.args) ? s.args : {},
                     why: String(s.why || "").slice(0, 400), success: String(s.success || "").slice(0, 300) }));
    const needs_human = (Array.isArray(m.needs_human) ? m.needs_human : []).map((x) => String(x).slice(0, 300)).slice(0, 10);
    if (!steps.length && !needs_human.length) return { type: "done", message: String(m.summary || "Nothing to change.").slice(0, 2000) };
    return { type: "plan", summary: String(m.summary || "").slice(0, 1200), steps, needs_human };
  }
  if (m.type === "done") return { type: "done", message: String(m.message || "Nothing to do.").slice(0, 2000) };
  throw new Error(`unknown answer type ${m.type}`);
}

// POST /api/agent/notify — the add-on's hourly watch found new problems. We only get problem kinds and
// counts (never names or details) and email the owner a nudge to open the add-on. Max 6 a day.
const KINDS = {  app: "An app stopped running",integration: "An integration stopped working", unavailable: "A batch of devices went unavailable",
  backup: "Automatic backups stopped", disk: "The disk is nearly full", repair: "Home Assistant raised a new repair issue" };

export async function notify(req, env, ctx, fetchImpl = fetch) {
  const key = (req.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!/^ct_[0-9a-f]{32}$/.test(key)) return json({ error: "Caretaker key required" }, 401);
  const h = await sha256(key);
  const sub = JSON.parse((await env.REPORTS.get(`sub:${h}`)) || "null");
  if (!sub || sub.status !== "active") return json({ error: "This Caretaker key isn't active" }, 403);
  let body;
  try { body = await req.json(); } catch { return json({ error: "bad JSON" }, 400); }
  const kinds = [...new Set((Array.isArray(body.kinds) ? body.kinds : []).filter((k) => KINDS[k]))];
  if (!kinds.length) return json({ error: "no known problem kinds" }, 400);
  const day = new Date().toISOString().slice(0, 10);
  const nk = `an:${h}:${day}`;
  const sent = Number((await env.REPORTS.get(nk)) || 0);
  if (sent >= 6) return json({ ok: true, emailed: false, reason: "daily alert email limit" });
  await env.REPORTS.put(nk, String(sent + 1), { expirationTtl: 60 * 60 * 48 });
  const steps = Math.max(0, Math.min(99, Number(body.steps) || 0)), needs = Math.max(0, Math.min(99, Number(body.needs_human) || 0));
  const plan = steps ? `Caretaker has a ${steps}-step plan ready for you to approve.` : "Caretaker looked into it.";
  const human = needs ? ` ${needs} thing${needs === 1 ? "" : "s"} need${needs === 1 ? "s" : ""} you (it'll say what).` : "";
  const html = `<div style="font-family:system-ui,sans-serif;line-height:1.5"><h2 style="margin:0 0 .5rem">Something went wrong at home</h2>
<ul>${kinds.map((k) => `<li>${KINDS[k]}</li>`).join("")}</ul>
<p>${plan}${human} Open Home Assistant → <b>Health Check</b> in the sidebar to see the details and the plan. Nothing changes until you approve it.</p>
<p style="color:#666;font-size:13px">This email only says what kind of problem it is; the details stay in your Home Assistant.</p></div>`;
  ctx?.waitUntil?.(event(env, "alert", { kinds, steps }));
  try {
    await sendEmail(env, sub.email, `Caretaker: ${KINDS[kinds[0]].toLowerCase()}${kinds.length > 1 ? ` (+${kinds.length - 1} more)` : ""}`, html, fetchImpl);
  } catch (e) {
    ctx?.waitUntil?.(event(env, "email_fail", {}));
    return json({ ok: true, emailed: false });
  }
  return json({ ok: true, emailed: true });
}

export async function step(req, env, ctx, fetchImpl = fetch) {
  const key = (req.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!/^ct_[0-9a-f]{32}$/.test(key)) return json({ error: "Caretaker key required" }, 401);
  const h = await sha256(key);
  const sub = JSON.parse((await env.REPORTS.get(`sub:${h}`)) || "null");
  if (!sub || sub.status !== "active") return json({ error: "This Caretaker key isn't active" }, 403);
  const policy = await getPolicy(env);
  if (policy.paused) return json({ error: policy.reason || "Caretaker is paused for maintenance" }, 503);
  if (versionTooOld(policy, req.headers.get("X-Addon-Version"))) return json({ error: "Please update the add-on" }, 426);

  const raw = await req.text();
  if (raw.length > MAX_BODY) return json({ error: "conversation too long" }, 413);
  let body;
  try { body = JSON.parse(raw); } catch { return json({ error: "bad JSON" }, 400); }
  if (!Array.isArray(body.messages) || !body.messages.length) return json({ error: "messages required" }, 400);
  if (body.trigger === "chat" && sub.plan !== "care_plus") return json({ error: "Chat comes with Caretaker+" }, 402);

  // Daily budget per subscription (approximate: KV has no atomic increment, fine for a soft cap).
  const day = new Date().toISOString().slice(0, 10);
  const bk = `ab:${h}:${day}`;
  const used = Number((await env.REPORTS.get(bk)) || 0);
  const cap = DAILY_STEPS[sub.plan] || DAILY_STEPS.care;
  if (used >= cap) return json({ error: "Today's Caretaker budget is used up; it resets at midnight UTC" }, 429);
  await env.REPORTS.put(bk, String(used + 1), { expirationTtl: 60 * 60 * 48 });

  const prompt = buildPrompt(body);
  let last;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      // The agent gets a stronger model when one is set (AGENT_MODEL), falling back to the report model.
      const out = await writeReport(attempt ? prompt + "\n(Your last answer wasn't valid JSON of the required shape. Answer with only the JSON object.)\nYOU:" : prompt,
        { ...env, PREFER_GEMINI_MODEL: env.AGENT_MODEL || AGENT_MODELS }, fetchImpl);
      const move = cleanMove(parseMove(out.text), body.trigger === "chat");
      ctx?.waitUntil?.(event(env, "agent_step", { kind: move.type, by: out.by, usage: out.usage, cost_usd: out.cost_usd, plan: sub.plan, skipped: out.errors.map((e) => e.slice(0, 120)) }));
      return json(move);
    } catch (e) {
      last = e;
    }
  }
  ctx?.waitUntil?.(event(env, "agent_fail", {}));
  return json({ error: `The AI couldn't answer: ${String(last?.message || last).slice(0, 200)}` }, 502);
}
