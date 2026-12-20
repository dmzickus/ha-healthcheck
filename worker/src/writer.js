// Writes the paid report with an LLM: Google Gemini or Anthropic Claude, each the other's backup.
//   REPORT_MODEL = "gemini" and GEMINI_API_KEY set -> Gemini first, Claude if Gemini fails.
//   Otherwise -> Claude first; Gemini takes over when Claude has no key, no credits, or fails.
// Vars:    REPORT_MODEL, GEMINI_MODEL (default below, same model as hvac-lead-catcher), MODEL (Claude)
// Secrets: GEMINI_API_KEY and/or ANTHROPIC_API_KEY (either one is enough)
export const GEMINI_DEFAULT = "gemini-3.5-flash-lite";
export const CLAUDE_DEFAULT = "claude-sonnet-5-5";
const TIMEOUT_MS = 90_000;

// List prices in USD per 1M tokens (input, output), to log what each call costs. Check these when
// switching models; unknown models log tokens with cost null. "est" = not confirmed on a price page.
export const PRICES = {
  "gemini-2.5-flash-lite": [0.10, 0.40],
  "gemini-3.1-flash-lite": [0.25, 1.50],
  "gemini-3.5-flash-lite": [0.25, 1.50], // est: priced like 3.1 Flash-Lite
  "claude-haiku-5-5": [0.10, 0.50],
  "claude-sonnet-5-5": [2, 10],
};

export function costUsd(model, usage) {
  const p = PRICES[model];
  if (!p || !usage) return null;
  return Math.round(((usage.in || 0) * p[0] + (usage.out || 0) * p[1]) / 1e6 * 1e6) / 1e6;
}

// The providers to try, in order. Only providers with a key are listed.
export function plan(env) {
  const models = [...new Set([...String(env.PREFER_GEMINI_MODEL || "").split(","), env.GEMINI_MODEL || GEMINI_DEFAULT].map((m) => m.trim()).filter(Boolean))];
  const gemini = env.GEMINI_API_KEY ? models.map((model) => ({ provider: "gemini", model })) : [];
  const claude = env.ANTHROPIC_API_KEY ? [{ provider: "anthropic", model: env.MODEL || CLAUDE_DEFAULT }] : [];
  return String(env.REPORT_MODEL || "").trim().toLowerCase() === "gemini" ? [...gemini, ...claude] : [...claude, ...gemini];
}

// Returns { text, by: "provider/model", usage: {in, out}, cost_usd, errors: [earlier failures] }.
// Throws if every provider fails.
export async function writeReport(prompt, env, fetchImpl = fetch) {
  const errors = [];
  for (const p of plan(env)) {
    try {
      const r = p.provider === "gemini" ? await gemini(prompt, p.model, env, fetchImpl) : await claude(prompt, p.model, env, fetchImpl);
      return { text: r.text, by: `${p.provider}/${p.model}`, usage: r.usage, cost_usd: costUsd(p.model, r.usage), errors };
    } catch (e) {
      errors.push(`${p.provider}/${p.model}: ${String((e && e.message) || e).slice(0, 300)}`);
    }
  }
  throw new Error(errors.length ? errors.join(" | ") : "no AI key set (GEMINI_API_KEY or ANTHROPIC_API_KEY)");
}

const signal = () => (typeof AbortSignal !== "undefined" && AbortSignal.timeout ? AbortSignal.timeout(TIMEOUT_MS) : undefined);
const snippet = async (res) => { try { return (await res.text()).slice(0, 200); } catch { return ""; } };

async function claude(prompt, model, env, fetchImpl) {
  const res = await fetchImpl("https://api.anthropic.com/v1/messages", {
    method: "POST", signal: signal(),
    headers: { "x-api-key": env.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json" },
    body: JSON.stringify({ model, max_tokens: 4000, messages: [{ role: "user", content: prompt }] }),
  });
  // Out of credits is an HTTP 400 ("credit balance is too low"), so any non-2xx falls through.
  if (!res.ok) throw new Error(`HTTP ${res.status} ${await snippet(res)}`);
  const data = await res.json();
  const text = (data.content || []).filter((b) => b.type === "text").map((b) => b.text).join("");
  if (!text.trim()) throw new Error("empty answer");
  return { text, usage: data.usage ? { in: data.usage.input_tokens || 0, out: data.usage.output_tokens || 0 } : null };
}

async function gemini(prompt, model, env, fetchImpl) {
  // Key in a header, never in the URL (URLs end up in logs).
  const res = await fetchImpl(`https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent`, {
    method: "POST", signal: signal(),
    headers: { "content-type": "application/json", "x-goog-api-key": env.GEMINI_API_KEY },
    body: JSON.stringify({
      contents: [{ role: "user", parts: [{ text: prompt }] }],
      generationConfig: { maxOutputTokens: 12000, temperature: 0.4 },
    }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status} ${await snippet(res)}`);
  const data = await res.json();
  const c = (data.candidates || [])[0];
  const parts = c && c.content && Array.isArray(c.content.parts) ? c.content.parts : [];
  const text = parts.filter((x) => !x.thought).map((x) => x.text || "").join("");
  if (!text.trim()) {
    throw new Error(`empty answer (${(c && c.finishReason) || (data.promptFeedback && data.promptFeedback.blockReason) || "no candidates"})`);
  }
  if (c.finishReason && c.finishReason !== "STOP") console.warn(`gemini finished with ${c.finishReason}`);
  const u = data.usageMetadata;
  return { text, usage: u ? { in: u.promptTokenCount || 0, out: (u.candidatesTokenCount || 0) + (u.thoughtsTokenCount || 0) } : null };
}
