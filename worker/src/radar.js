// Update Radar for the report page: "Is it safe to update?"
// Port of dmzickus/update-radar radar/radar.py matching + radar/ai.py decide() + radar/facts.py
// evaluate(). Keep the three in sync. No AI here: verdicts come from the customer's anonymous
// facts and local config-check findings against a public release bundle (radar-bundle.json,
// built by update-radar's Action from release notes only).

export const CORE_ALWAYS = ["auth", "http", "frontend", "homeassistant", "recorder", "persistent_notification",
  "update", "person", "logbook", "history"];

export const vkey = (v) => { const [a, b] = String(v).split("."); return [parseInt(a, 10) || 0, parseInt(b, 10) || 0]; };
const vcmp = (a, b) => { const x = vkey(a), y = vkey(b); return x[0] - y[0] || x[1] - y[1]; };

const DESCRIBE = {
  install_type: "install type", country: "country", entity_domain: "{x} entities", device_class: "{x} sensors",
  app: "the {x} app", custom_integrations: "custom integrations", non_admin_users: "non-admin users",
  multi_output_device: "multi-outlet {x} devices", yaml_config: "YAML config",
};

export function evaluate(cond, f) {
  cond = String(cond).trim();
  if (cond.includes("=")) {
    const [k, v] = cond.split("=", 2);
    return f[k] == null ? null : String(f[k]).toLowerCase() === v.toLowerCase();
  }
  const i = cond.indexOf(":");
  const key = i < 0 ? cond : cond.slice(0, i), arg = i < 0 ? "" : cond.slice(i + 1).toLowerCase();
  const list = (x) => (Array.isArray(x) ? x.map((y) => String(y).toLowerCase()) : null);
  if (key === "entity_domain") return f.entity_counts == null ? null : (f.entity_counts[arg] || 0) > 0;
  if (key === "device_class") { const l = list(f.device_classes); return l == null ? null : l.includes(arg); }
  if (key === "app") { const l = list(f.apps); return l == null ? null : l.some((a) => a.replace(/ /g, "_").includes(arg) || a.includes(arg)); }
  if (key === "multi_output_device") { const l = list(f.multi_output_devices); return l == null ? null : l.includes(arg); }
  if (key === "custom_integrations") { const v = f.custom_integrations; return v == null ? null : Array.isArray(v) ? v.length > 0 : !!v; }
  if (key === "non_admin_users" || key === "yaml_config") return f[key] == null ? null : !!f[key];
  return null;
}

export function describe(cond) {
  if (DESCRIBE[cond] && !DESCRIBE[cond].includes("{x}")) return DESCRIBE[cond];
  if (cond.includes("=")) { const [k, v] = cond.split("=", 2); return `${DESCRIBE[k] || k} ${v}`; }
  const i = cond.indexOf(":"); const key = cond.slice(0, i), arg = cond.slice(i + 1).replace(/_/g, " ");
  return (DESCRIBE[key] || cond).replace("{x}", arg);
}

// One change -> [verdict, why]. Mirrors ai.py decide().
export function decide(ch, checked, findings, facts) {
  const kind = ch.kind || "", action = ch.action || "", ai = ch.applies_if || [];
  if (checked) {
    if (findings && findings.length) return ["action", "Found in your config:"];
    return ["clear", "Scanned your YAML and dashboards: the pattern this change breaks isn't there."];
  }
  if (kind === "no_action" || ch.no_action) return ["clear", "Release notes: migrates automatically, no action needed."];
  const conds = ai.filter((c) => c && c !== "unknown");
  const results = conds.map((c) => [c, evaluate(c, facts)]);
  const no = results.filter(([, v]) => v === false).map(([c]) => c);
  if (no.length) {
    const c = no[0];
    if (c.includes("=")) { const [k, v] = c.split("=", 2); return ["clear", `Only applies when ${describe(k)} is ${v}; yours is ${facts[k]}.`]; }
    return ["clear", `Only applies with ${describe(c)}, and your setup has none.`];
  }
  if (!ch.summary) return ["check", "No summary for this release yet; read the release note."];
  if (kind === "cosmetic") return ["cosmetic", "Names or device pages may change; automations keep working."];
  if (ai.includes("unknown") || results.some(([, v]) => v === null))
    return ["check", ch.affects ? `Affects ${ch.affects}. Check whether that's you.` : "Couldn't tell automatically; read the release note."];
  if (kind === "narrow" && !conds.length) return ["check", `Rare case: ${ch.affects || "see the release note"}.`];
  const have = conds.map(describe).join(", ");
  if (!conds.length && !ch.affects) return ["action", "Affects everyone using this integration." + (action ? ` ${action}` : "")];
  return ["check", (have ? `You have ${have}, so this may apply` : "May apply to you") +
    (ch.affects ? ` (${ch.affects}).` : ".") + (action ? ` ${action}` : "")];
}

// Customer's update_radar section + bundle -> report rows for every release after their version.
export function verdicts(ur, bundle) {
  if (!ur || !ur.facts || !bundle || !bundle.versions) return null;
  const f = ur.facts, checks = ur.config_checks || null;
  const mine = new Set([...(f.integrations || []), ...CORE_ALWAYS]);
  const from = f.ha_version || "0.0";
  const versions = Object.keys(bundle.versions).filter((v) => vcmp(v, from) > 0).sort(vcmp);
  const rows = [];
  for (const v of versions) {
    for (const ch of bundle.versions[v].changes || []) {
      const hit = (ch.domains || []).filter((d) => mine.has(d));
      if ((ch.domains || []).length && !hit.length) continue;
      const key = `${v}|${ch.title}`;
      const checked = !!checks && Object.prototype.hasOwnProperty.call(checks, key);
      const findings = checked ? checks[key] : null;
      const [verdict, why] = decide(ch, checked, findings, f);
      rows.push({ version: v, title: ch.title, summary: ch.summary || "", why, verdict, findings: findings || [], pr: ch.pr || null, matched: hit });
    }
  }
  const latest = versions.length ? versions[versions.length - 1] : (bundle.latest || from);
  const total = versions.reduce((n, v) => n + (bundle.versions[v].changes || []).length, 0);
  return { from, to: latest, total, rows, beta: versions.length ? bundle.versions[latest].channel === "beta" : false };
}

const ORDER = ["action", "check", "cosmetic"];
const LABEL = { action: "Fix before updating", check: "Take a look", cosmetic: "Cosmetic" };

export function renderRadar(r, esc) {
  if (!r) return "";
  if (r.total === 0) return `<h2>Safe to update?</h2><p>You're on the newest release (${esc(r.to)}).</p>`;
  const n = (k) => r.rows.filter((x) => x.verdict === k).length;
  const headline = n("action") ? `${n("action")} thing${n("action") > 1 ? "s" : ""} will break. Fix first.`
    : n("check") ? "Probably safe. Look at the flagged items." : "Safe to update.";
  let out = `<h2>Safe to update to ${esc(r.to)}${r.beta ? " (beta)" : ""}?</h2><p><b>${esc(headline)}</b> ` +
    `${r.total} breaking changes since your ${esc(r.from)}; ${r.rows.length} touch your setup; ${n("clear")} don't apply to you.</p>`;
  for (const k of ORDER) {
    const g = r.rows.filter((x) => x.verdict === k);
    if (!g.length) continue;
    out += `<h3>${LABEL[k]} (${g.length})</h3><ul>` + g.map((x) => {
      const f = x.findings.length ? `<ul>${x.findings.map((y) => `<li><code>${esc(y.file)}${y.line ? ":" + y.line : ""}</code> ${esc(y.detail)}</li>`).join("")}</ul>` : "";
      return `<li><b>${esc(x.title)}</b> (${esc(x.version)}): ${esc(x.summary)} <i>${esc(x.why)}</i>${f}</li>`;
    }).join("") + "</ul>";
  }
  return out;
}

// ---------- public "Before you update" pages (/updates, /updates/<version>) ----------
const KIND_LABEL = [["breaking", "Can break things"], ["narrow", "Rare setups only"], ["cosmetic", "Names / devices change"], ["no_action", "Migrates on its own"], ["", "Not summarized yet"]];

export function updatesPage(bundle, version, esc) {
  if (!bundle || !bundle.versions) return null;
  const versions = Object.keys(bundle.versions).sort(vcmp).reverse();
  const v = version || versions[0];
  const rel = bundle.versions[v];
  if (!rel) return null;
  const nav = versions.slice(0, 6).map((x) => (x === v ? `<b>${esc(x)}</b>` : `<a href="/updates/${esc(x)}">${esc(x)}</a>`)).join(" · ");
  let body = `<h1>Before you update to Home Assistant ${esc(v)}</h1>
<p>All ${rel.changes.length} backward-incompatible changes, one sentence each, sorted by what can actually break. ${rel.channel === "beta" ? "Beta notes: these can still change." : "Final release notes."}</p>
<p>Releases: ${nav}</p>
<p><a class="btn" href="/">Check whether these hit my setup</a></p>`;
  for (const [kind, label] of KIND_LABEL) {
    const g = rel.changes.filter((c) => (c.kind || "") === kind).sort((a, b) => a.title.localeCompare(b.title));
    if (!g.length) continue;
    body += `<h2>${label} (${g.length})</h2><ul>` + g.map((c) => `<li><b>${esc(c.title)}</b>: ${esc(c.summary || "See the release notes.")}` +
      (c.affects ? `<br><small>Who: ${esc(c.affects)}</small>` : "") + (c.action ? `<br><small>Do: ${esc(c.action)}</small>` : "") +
      (c.pr ? ` <small><a href="${esc(c.pr)}">PR</a></small>` : "") + `</li>`).join("") + "</ul>";
  }
  body += `<p><small>Summaries are AI-written from the official release notes and can be wrong. Not affiliated with Home Assistant or the Open Home Foundation.</small></p>`;
  // Title and description carry the words people search for ("Home Assistant 2027.1 breaking changes").
  const beta = rel.channel === "beta" ? " (beta)" : "";
  return {
    title: `Home Assistant ${v}${beta} breaking changes: what will break?`,
    description: `All ${rel.changes.length} backward-incompatible changes in Home Assistant ${v}${beta}, one sentence each, sorted by what can actually break, with who's affected and what to do.`,
    version: v, body,
  };
}
