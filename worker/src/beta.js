// Free beta sign-up for Caretaker while billing is off.
// A request only stores the email (and an optional note) and tells the owner (OPS_EMAIL).
// Nobody gets a key automatically: the owner reviews and mints one with POST /api/admin/keys.
import { sendEmail } from "./caretaker.js";
import { event } from "./ops.js";
import { channel } from "./visits.js";

const DAILY_CAP = 40;          // requests stored per day, across everyone
const EMAIL_RE = /^[^\s@<>"']{1,64}@[^\s@<>"']{1,190}\.[a-z]{2,24}$/i;

export const betaOpen = (env) => !env.STRIPE_LINK_CARE;

export function betaForm(from = null) {
  return `<form class="beta" method="post" action="/api/beta">
  <label>Email <input type="email" name="email" required maxlength="254" autocomplete="email"></label>
  <label>What's annoying you about your setup? <small>(optional)</small>
  <textarea name="note" maxlength="500" rows="2"></textarea></label>
  <input type="text" name="website" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px" aria-hidden="true">
  ${from ? `<input type="hidden" name="from" value="${from}">` : ""}
  <button class="btn" type="submit">Request a beta key</button>
  <small>I read every request and send keys by hand. Your email is only used for this.</small>
</form>`;
}

export async function betaRequest(req, env, ctx, page, esc, count = () => {}) {
  const done = (msg, status = 200) => new Response(page("Caretaker beta", `<h1>Caretaker beta</h1><p>${msg}</p><p><a href="/">Back</a></p>`),
    { status, headers: { "content-type": "text/html; charset=utf-8" } });
  if (!betaOpen(env)) return done("The beta is closed: Caretaker is open for sign-ups now. See the plans on the home page.", 410);
  let f;
  try { f = await req.formData(); } catch { return done("That didn't look like a form.", 400); }
  if ((f.get("website") || "").toString().trim()) return done("Thanks! I'll be in touch."); // bot field, quietly drop
  const email = (f.get("email") || "").toString().trim().toLowerCase();
  const note = (f.get("note") || "").toString().trim().slice(0, 500);
  if (!EMAIL_RE.test(email)) return done("That email doesn't look right. Go back and try again.", 400);

  const day = new Date().toISOString().slice(0, 10);
  const k = `beta:${email}`;
  if (await env.REPORTS.get(k)) return done("You're already on the list. I'll email you a key soon.");
  const n = Number(await env.REPORTS.get(`beta-count:${day}`)) || 0;
  if (n >= DAILY_CAP) return done("Lots of requests today. Please try again tomorrow.", 429);
  await env.REPORTS.put(`beta-count:${day}`, String(n + 1), { expirationTtl: 3 * 86400 });
  await env.REPORTS.put(k, JSON.stringify({ email, note, at: new Date().toISOString() }));
  // The channel is only added to a daily total, never stored with the email.
  count(req, env, ctx, channel((f.get("from") || "").toString()) || "site", "beta");
  await event(env, "beta", { email, note: note.slice(0, 200) }).catch(() => {});

  if (env.OPS_EMAIL) {
    const p = sendEmail(env, env.OPS_EMAIL, `Caretaker beta request: ${email}`,
      `<p><b>${esc(email)}</b> asked for a Caretaker beta key.</p>${note ? `<p>Note: ${esc(note)}</p>` : ""}
       <p>Nothing was sent to them. To approve, mint a comp key (POST /api/admin/keys) and email it.</p>`)
      .catch((e) => console.error("beta email", e));
    ctx?.waitUntil ? ctx.waitUntil(p) : await p;
  }
  return done("Thanks! You're on the list. I read every request and will email you a key soon.");
}
