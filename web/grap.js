// GRAP Ahead card (Stage 5): stage in force now (with its CAQM order) and the chance of each
// stage over the next 3 days. Unofficial. Self-contained: adds one button to the header.
const ROMAN = { 0: "none", 1: "I", 2: "II", 3: "III", 4: "IV" };
const METHOD = {
  model: "the GRAP Ahead model",
  persistence: "persistence: the stage in force stays (the model did not beat it in the backtest)",
  cams_aqi: "CAMS forecast PM2.5 turned into an AQI band",
};

const css = `
#grap-btn { font: inherit; font-size: 12px; padding: 2px 8px; border-radius: 10px; cursor: pointer;
  background: #2e2e2b; color: var(--text, #eee); border: 1px solid var(--line, #444); }
#grap-btn[aria-expanded="true"] { border-color: var(--warning, #fab219); }
#grap-card { position: absolute; top: 48px; left: 50%; transform: translateX(-50%); z-index: 20;
  width: min(420px, calc(100vw - 32px)); max-height: calc(100vh - 140px); overflow: auto;
  background: var(--panel, #232321ee); color: var(--text, #eee); border: 1px solid var(--line, #444);
  border-radius: 10px; padding: 12px 14px; font-size: 13px; line-height: 1.45; }
#grap-card h3 { margin: 0 0 6px; font-size: 14px; }
#grap-card table { width: 100%; border-collapse: collapse; margin: 8px 0; font-variant-numeric: tabular-nums; }
#grap-card th, #grap-card td { padding: 3px 4px; text-align: right; border-bottom: 1px solid var(--line, #444); }
#grap-card th:first-child, #grap-card td:first-child { text-align: left; }
#grap-card .fine { color: var(--muted, #999); font-size: 12px; margin: 6px 0 0; }
#grap-card a { color: var(--in, #3987e5); }
#grap-card .stale { color: var(--warning, #fab219); }
`;

const pct = (p) => (p == null ? "–" : `${Math.round(p * 100)}%`);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const dayName = (d) =>
  new Date(`${d}T00:00:00+05:30`).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata" });

const ist = (iso) =>
  new Date(iso).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" }) + " IST";
const NAME = { model: "Model", persistence: "Stage stays", cams_aqi: "CAMS-AQI" };

function render(o) {
  const c = o.current || {};
  const src = c.doc_url
    ? `<a href="${esc(c.doc_url)}#page=${c.page || 1}" target="_blank" rel="noopener">CAQM order, PDF p. ${c.page || 1}</a>`
    : "no order on file";
  const m = /^(invoke|revoke) Stage (\d)$/.exec(c.change || "");
  const how = m ? ` (Stage ${ROMAN[m[2]]} ${m[1] === "revoke" ? "lifted" : "invoked"})` : "";
  const rows = o.days.map((d) =>
    `<tr><td>${dayName(d.day)}</td>${[1, 2, 3, 4].map((k) => `<td>${pct(d.p[k])}</td>`).join("")}</tr>`).join("");
  const s = o.skill || {};
  const exact = s.exact_by_lead || {};
  const right = Object.entries(exact).map(([h, v]) => `${pct(v)} ${h === "1" ? "1 day" : `${h} days`} ahead`).join(", ");
  const brier = Object.entries(s.brier || {}).map(([k, v]) => `${NAME[k] || esc(k)} ${Number(v).toFixed(3)}`).join(", ");
  return `
    <h3>GRAP in Delhi-NCR <span class="badge quiet">Unofficial</span></h3>
    <div>In force now: <b>Stage ${ROMAN[c.stage] ?? "–"}</b>${c.since ? `, set on ${dayName(c.since)}${how}` : ""} · ${src}</div>
    ${o.stale ? `<p class="stale">⚠ Inputs are not fresh. Treat this as out of date.</p>` : ""}
    ${rows ? `<table><thead><tr><th>Chance in force</th><th>Stage I+</th><th>II+</th><th>III+</th><th>IV</th></tr></thead><tbody>${rows}</tbody></table>` : "<p>No outlook for the coming days.</p>"}
    ${o.method === "persistence"
      ? `<p>How this works: the stage in force today usually stays. The chances are how often that happened in past seasons. It cannot warn you of a new stage before CAQM orders it.</p>`
      : `<p>Method: ${esc(METHOD[o.method] || o.method)}.</p>`}
    <p class="fine">Track record (Oct–Nov 2024 and 2025, ${s.n_days ?? "–"} days): the stage was exactly right ${right || "–"}.
      We also tested a model using air quality, CAMS, fire smoke and wind; it did not beat "stage stays", so it is not used.
      Error score (Brier, lower is better): ${brier}.</p>
    <p class="fine">${esc(o.label)} Issued ${ist(o.issued_at)}. Full track record: docs/grap_ahead.md.</p>`;
}

async function init() {
  const top = document.getElementById("top");
  if (!top) return;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.append(style);
  const btn = document.createElement("button");
  btn.id = "grap-btn";
  btn.setAttribute("aria-expanded", "false");
  btn.setAttribute("aria-controls", "grap-card");
  btn.textContent = "GRAP …";
  top.append(btn);
  const card = document.createElement("section");
  card.id = "grap-card";
  card.hidden = true;
  card.setAttribute("aria-label", "GRAP Ahead outlook");
  document.body.append(card);
  const show = (open) => {
    card.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
  };
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    show(card.hidden);
  });
  document.addEventListener("keydown", (e) => e.key === "Escape" && show(false));
  document.addEventListener("click", (e) => !card.hidden && !card.contains(e.target) && show(false));
  try {
    const r = await fetch("api/grap-ahead");
    if (!r.ok) throw new Error(r.status);
    const o = await r.json();
    btn.textContent = `GRAP: Stage ${ROMAN[o.current?.stage] ?? "–"}${o.stale ? " ⚠" : ""}`;
    card.innerHTML = render(o);
  } catch {
    btn.textContent = "GRAP: no outlook";
    card.innerHTML = "<p>No GRAP outlook yet. Run <code>uv run python -m model.grap_ahead</code>.</p>";
  }
}

init();
