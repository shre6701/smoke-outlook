// Smoke Outlook map. Everything simulated is labelled; the what-if is a separate layer.
/* global maplibregl, deck */

const C = { IN: "#3987e5", PK: "#d95926", other: "#6b6a64", whatif: "#9085e9" };
const NAMES = { IN: "India", PK: "Pakistan", other: "Other" };
const ORDER = ["IN", "PK", "other"]; // fixed order, never by rank
const BLUE = ["#0d366b", "#184f95", "#256abf", "#3987e5", "#6da7ec", "#9ec5f4", "#cde2fb"];
const ORANGE = ["#5a2410", "#8a3716", "#b9491d", "#d95926", "#e98a63", "#f2b29a", "#f8d3c2"];
const $ = (id) => document.getElementById(id);
const api = (p) => fetch(`/api/${p}`).then((r) => (r.ok ? r : Promise.reject(new Error(`${p}: ${r.status}`))));
const json = (p) => api(p).then((r) => r.json());
const bin = (p) => api(p).then((r) => r.arrayBuffer());
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const pct = (x) => `${Math.round(x * 100)}%`;
const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));

function ramp(stops, t) {
  const x = Math.min(0.9999, Math.max(0, t)) * (stops.length - 1);
  const i = Math.floor(x), f = x - i, a = hex(stops[i]), b = hex(stops[i + 1]);
  return a.map((v, k) => Math.round(v + (b[k] - v) * f));
}

const S = {
  meta: null, frame: 0, playing: false, show: { particles: true, field: true, whatif: false, fires: true, wind: false, pbl: false, stations: true },
  field: null, whatif: null, tracks: null, fires: null, stations: null, wind: {}, pbl: null,
  windLevel: "10m", windParts: null, footprint: null, selected: null,
  three: false, speed: 1, city: {}, air: {}, myCity: null,
};
const CALM = matchMedia("(prefers-reduced-motion: reduce)").matches;
// 3D view: heights are drawn about 4x taller than real (near-ground smoke sits in the lowest
// 1-1.5 km, higher smoke around 3 km) so the layering can be seen at this map scale.
const Z_LOW = 3500, Z_HIGH = 12000; // drawn height in metres of near-ground and higher smoke
const N_COLUMNS = 120; // 3D: only the strongest fire clusters get a column, the rest stay dots
let map, overlay;

// ---------- time helpers ----------
const tMs = (i) => Date.parse(S.meta.times[Math.max(0, Math.min(S.meta.times.length - 1, i))]);
function clock() {
  const i = Math.round(S.frame), t = new Date(tMs(i)), now = Date.parse(S.meta.started_at);
  const f = (zone) => t.toLocaleString("en-GB", { timeZone: zone, weekday: "short", hour: "2-digit", minute: "2-digit" });
  $("t-utc").textContent = `${f("Asia/Kolkata")} IST`;
  $("t-local").textContent = `${f("UTC")} UTC`;
  const h = Math.round((t - now) / 36e5);
  $("t-rel").textContent = h === 0 ? "run time" : h < 0 ? `${-h} h before run` : `forecast +${h} h`;
  $("slider").value = i;
}

// ---------- raster layers drawn on canvases (MapLibre canvas sources) ----------
function makeCanvas(id, nx, ny, bounds) {
  const cv = document.createElement("canvas");
  cv.width = nx; cv.height = ny; cv.id = `cv-${id}`; cv.style.display = "none";
  document.body.appendChild(cv);
  const [w, s, e, n] = bounds;
  map.addSource(id, { type: "canvas", canvas: cv.id, animate: true, coordinates: [[w, n], [e, n], [e, s], [w, s]] });
  map.addLayer({ id, type: "raster", source: id, paint: { "raster-resampling": "linear", "raster-fade-duration": 0 } }, "regions-line");
  return cv.getContext("2d");
}
function paint(ctx, nx, ny, bytes, offset, lut) {
  const img = ctx.createImageData(nx, ny), d = img.data;
  for (let y = 0; y < ny; y++) {
    const src = offset + (ny - 1 - y) * nx; // arrays are south-to-north, images top-down
    for (let x = 0; x < nx; x++) {
      const v = bytes[src + x], o = (y * nx + x) * 4, k = v * 4;
      d[o] = lut[k]; d[o + 1] = lut[k + 1]; d[o + 2] = lut[k + 2]; d[o + 3] = lut[k + 3];
    }
  }
  ctx.putImageData(img, 0, 0);
}
function lutFrom(stops, alpha) {
  const lut = new Uint8ClampedArray(1024);
  for (let v = 0; v < 256; v++) {
    const c = ramp(stops, v / 255);
    lut.set([c[0], c[1], c[2], alpha(v / 255)], v * 4);
  }
  return lut;
}
const LUT = {
  smoke: lutFrom(BLUE, (t) => (t < 0.03 ? 0 : 60 + 170 * t)),
  whatif: lutFrom(["#2c2560", "#5a4fc0", "#9085e9", "#cfc9f7"], (t) => (t < 0.03 ? 0 : 60 + 170 * t)),
  foot: lutFrom(["#3a3a37", "#c98500", "#ffe9a8"], (t) => (t < 0.04 ? 0 : 50 + 180 * t)),
  // trapped air: the lower the mixing layer, the stronger the grey shading
  pbl: (() => { const l = new Uint8ClampedArray(1024); for (let v = 0; v < 256; v++) l.set([150, 150, 142, Math.max(0, 110 - v * 3.7)], v * 4); return l; })(),
};
let ctxField, ctxPbl, ctxFoot, lastField = -1, lastPbl = -1, lastVis = "";

function drawRasters(force) {
  const g = S.meta.grid, i = Math.round(S.frame);
  const which = S.show.whatif ? S.whatif : S.field;
  if (which && (force || i !== lastField)) {
    paint(ctxField, g.nx, g.ny, which, i * g.nx * g.ny, S.show.whatif ? LUT.whatif : LUT.smoke);
    lastField = i;
  }
  const w = S.meta.wind, wi = windIndex();
  if (S.pbl && S.show.pbl && (force || wi !== lastPbl)) {
    paint(ctxPbl, w.nx, w.ny, S.pbl, wi * w.nx * w.ny, LUT.pbl);
    lastPbl = wi;
  }
  const vis = `${S.show.field || S.show.whatif}${S.show.pbl}${!!S.footprint}`;
  if (vis !== lastVis) {
    map.setLayoutProperty("field", "visibility", S.show.field || S.show.whatif ? "visible" : "none");
    map.setLayoutProperty("pbl", "visibility", S.show.pbl ? "visible" : "none");
    map.setLayoutProperty("foot", "visibility", S.footprint ? "visible" : "none");
    lastVis = vis;
  }
}
const windIndex = () => {
  const h = (tMs(Math.round(S.frame)) - Date.parse(S.meta.wind.init)) / 36e5;
  return Math.max(0, Math.min(S.meta.wind.hours - 1, Math.round(h)));
};

// ---------- deck.gl layers ----------
function particleLayers() {
  const tr = S.tracks, T = S.meta.times.length, n = S.meta.tracks.n;
  if (!tr || !n) return [];
  const b = S.meta.tracks, f0 = Math.floor(S.frame), f1 = Math.min(T - 1, f0 + 1), a = S.frame - f0;
  const lon = new Uint16Array(tr, 0, T * n), lat = new Uint16Array(tr, T * n * 2, T * n);
  const state = new Uint8Array(tr, T * n * 4, T * n), assumed = new Uint8Array(tr, T * n * 5, n);
  const out = { low: [], high: [], what: [] };
  const dx = (b.east - b.west) / 65535, dy = (b.north - b.south) / 65535;
  for (let p = 0; p < n; p++) {
    const s0 = state[f0 * n + p], s1 = state[f1 * n + p];
    if (!s0) continue;
    if (assumed[p] && !S.show.whatif) continue;
    const k0 = f0 * n + p, k1 = s1 ? f1 * n + p : k0;
    const x = b.west + (lon[k0] + (lon[k1] - lon[k0]) * a) * dx;
    const y = b.south + (lat[k0] + (lat[k1] - lat[k0]) * a) * dy;
    // 3D: a steady pseudo-random height per particle inside its layer (near ground or higher up)
    const z = S.three ? (s0 === 1 ? Z_LOW : Z_HIGH) * (0.35 + ((p * 7919) % 1000) / 1000) : 0;
    (assumed[p] ? out.what : s0 === 1 ? out.low : out.high).push(x, y, z);
  }
  const mk = (id, arr, color, r) => new deck.ScatterplotLayer({
    id, data: { length: arr.length / 3, attributes: { getPosition: { value: new Float32Array(arr), size: 3 } } },
    getFillColor: color, getRadius: r, radiusUnits: "pixels", stroked: false, pickable: false,
  });
  return [mk("p-high", out.high, [205, 226, 251, 70], 1.6), mk("p-low", out.low, [205, 226, 251, 200], 2.2),
    mk("p-what", out.what, [144, 133, 233, 190], 2.2)];
}

// Permanent hot spots (kilns, steel works, flares): not simulated, shown as small grey dots.
function hotLayer() {
  const h = S.hot;
  if (!h || !h.lon.length) return [];
  S.hotRows ??= h.lon.map((lon, i) => ({ lon, lat: h.lat[i] }));
  return [new deck.ScatterplotLayer({
    id: "hotspots", data: S.hotRows, getPosition: (d) => [d.lon, d.lat], getRadius: 2.5, radiusUnits: "pixels",
    getFillColor: [143, 142, 134, 200], stroked: true, getLineColor: [17, 17, 16, 255], lineWidthUnits: "pixels", getLineWidth: 1, pickable: true,
    onHover: ({ object, x, y }) => tip(object && `${esc(h.label)}<br><span class="fine">${esc(h.note)}</span>`, x, y),
  })];
}

function fireLayer() {
  const f = S.fires;
  if (!f) return [];
  S.fireRows ??= f.id.map((id, i) => ({ id, lon: f.lon[i], lat: f.lat[i], frp: f.frp_mw[i], events: f.events[i], country: f.country[i], region: f.region[i], type: f.fire_type?.[i] }));
  const rows = S.fireRows;
  S.topFires ??= [...rows].sort((a, b) => b.frp - a.frp).slice(0, N_COLUMNS);
  const top = S.topFires[0]?.frp || 1;
  const cols = !S.three ? [] : [new deck.ColumnLayer({
    id: "fire-cols", data: S.topFires, diskResolution: 8, radius: 1400, extruded: true, material: false,
    getPosition: (d) => [d.lon, d.lat], getElevation: (d) => 2500 + 22000 * Math.sqrt(d.frp / top),
    getFillColor: (d) => (S.selected === d.id ? [255, 233, 168, 240] : [233, 138, 40, 120 + Math.round(110 * Math.sqrt(d.frp / top))]),
    updateTriggers: { getFillColor: S.selected },
  })];
  return [...cols, new deck.ScatterplotLayer({
    id: "fires", data: rows, getPosition: (d) => [d.lon, d.lat], getRadius: (d) => 2 + Math.sqrt(d.frp) * 0.35,
    radiusUnits: "pixels", radiusMaxPixels: 13, getFillColor: (d) => (S.selected === d.id ? [255, 233, 168, 255] : [201, 133, 0, 150]),
    stroked: false, pickable: true,
    updateTriggers: { getFillColor: S.selected },
    onClick: ({ object }) => object && showCluster(object.id),
    onHover: ({ object, x, y }) => tip(object && `Fire cluster, ${esc(object.region ?? "")} (${esc(NAMES[object.country] ?? object.country)})<br>${esc(object.type ?? "type not known")}<br>${object.frp} MW · ${object.events} fires seen`, x, y),
  })];
}

function stationLayer() {
  const s = S.stations;
  if (!s) return [];
  S.stationRows ??= s.lon.map((lon, i) => ({ lon, lat: s.lat[i], pm: s.pm25[i], stale: s.stale[i], ref: s.reference[i], name: s.name[i], age: s.age_h[i] }));
  const rows = S.stationRows;
  return [new deck.ScatterplotLayer({
    id: "stations", data: rows, getPosition: (d) => [d.lon, d.lat], radiusUnits: "pixels",
    getRadius: (d) => (d.ref ? 5 : 3.2), stroked: true, lineWidthMinPixels: 1,
    getFillColor: (d) => (d.stale ? [0, 0, 0, 0] : [...hexRgb(band(d.pm)[2]), 235]),
    getLineColor: (d) => (d.stale ? [143, 142, 134, 255] : d.ref ? [240, 239, 236, 255] : [26, 26, 25, 255]),
    pickable: true,
    onHover: ({ object: d, x, y }) => tip(d && `${esc(d.name)}<br>${d.stale ? `No recent reading (last ${Math.round(d.age)} h ago)` : `Measured PM2.5 ${d.pm} µg/m³ (${band(d.pm)[1]}) · ${d.age} h ago`}<br>${d.ref ? "Reference monitor" : "Low-cost sensor (less accurate)"}`, x, y),
  })];
}

function cityLayer() {
  return [new deck.ScatterplotLayer({
    id: "cities", data: S.meta.receptors, getPosition: (d) => [d.lon, d.lat], radiusUnits: "pixels", getRadius: 9,
    getFillColor: [0, 0, 0, 0], stroked: true, getLineColor: [240, 239, 236, 255], lineWidthMinPixels: 2, pickable: true,
    onClick: ({ object }) => object && showCity(object.name),
    onHover: ({ object, x, y }) => tip(object && `${esc(object.name)}${object.skill ? ` — ${SKILL_TEXT[object.skill.verdict] ?? esc(object.skill.verdict)}` : ""} — click for outlook`, x, y),
  })];
}

// Wind: particles drift with the wind field of the slider hour and leave short streaks.
function windLayer(dtMs) {
  const buf = S.wind[S.windLevel];
  if (!S.show.wind || !buf) return [];
  const w = S.meta.wind, n = 1300, size = w.nx * w.ny, off = windIndex() * size;
  const u = new Int8Array(buf, 0, w.hours * size), v = new Int8Array(buf, w.hours * size, w.hours * size);
  if (!S.windParts) {
    S.windParts = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) S.windParts.set([w.west + Math.random() * (w.east - w.west), w.south + Math.random() * (w.north - w.south), Math.random() * 80], i * 3);
  }
  const P = S.windParts, lines = new Array(n);
  const step = 0.00022 * Math.min(dtMs, 50); // degrees per m/s per frame: exaggerated so motion is visible
  for (let i = 0; i < n; i++) {
    let x = P[i * 3], y = P[i * 3 + 1];
    const ix = Math.min(w.nx - 1, Math.max(0, Math.round(((x - w.west) / (w.east - w.west)) * (w.nx - 1))));
    const iy = Math.min(w.ny - 1, Math.max(0, Math.round(((y - w.south) / (w.north - w.south)) * (w.ny - 1))));
    const k = off + iy * w.nx + ix, uu = u[k] / w.scale, vv = v[k] / w.scale;
    const nx2 = x + (uu * step) / Math.cos((y * Math.PI) / 180), ny2 = y + vv * step;
    lines[i] = { s: [x, y], t: [x + (nx2 - x) * 7, y + (ny2 - y) * 7] };
    x = nx2; y = ny2; P[i * 3 + 2] -= 1;
    if (P[i * 3 + 2] < 0 || x < w.west || x > w.east || y < w.south || y > w.north) {
      x = w.west + Math.random() * (w.east - w.west); y = w.south + Math.random() * (w.north - w.south); P[i * 3 + 2] = 40 + Math.random() * 60;
    }
    P[i * 3] = x; P[i * 3 + 1] = y;
  }
  return [new deck.PathLayer({
    id: "wind", data: lines, getPath: (d) => [d.s, d.t], getColor: [240, 239, 236, 160],
    getWidth: 1.4, widthUnits: "pixels", capRounded: true,
  })];
}

let lastTick = performance.now();
function render() {
  const now = performance.now(), dt = now - lastTick;
  lastTick = now;
  if (S.playing) {
    S.frame += (dt / 450) * S.speed; // one hour of simulation every 0.45 s at 1×
    if (S.frame >= S.meta.times.length - 1) S.frame = 0;
    clock();
  }
  drawRasters(false);
  overlay.setProps({ layers: [
    ...(S.show.fires ? [...fireLayer(), ...hotLayer()] : []), ...(S.show.particles ? particleLayers() : []), ...windLayer(dt),
    ...(S.show.stations ? stationLayer() : []), ...cityLayer(),
  ] });
  if (S.playing || S.show.wind) requestAnimationFrame(render);
}
const redraw = () => { if (!(S.playing || S.show.wind)) requestAnimationFrame(render); };

function tip(html, x, y) {
  const t = $("tip");
  if (!html) { t.style.display = "none"; return; }
  t.innerHTML = html; t.style.display = "block";
  t.style.left = `${Math.min(x + 12, innerWidth - 250)}px`; t.style.top = `${y + 12}px`;
}

// ---------- panels ----------
function tab(name) {
  for (const b of document.querySelectorAll("[role=tab]")) b.setAttribute("aria-selected", b.dataset.tab === name);
  for (const n of ["city", "target", "ledger", "detail"]) $(`tab-${n}`).hidden = n !== name;
  $("side").classList.add("open");
}
const key = (c) => `<i class="key" style="background:${C[c] ?? C.other}"></i>`;
const place = (r) => `${key(r.country)}${esc(r.region ?? "—")}, ${esc(NAMES[r.country] ?? r.country)}`;
// Skill from the 2024 and 2025 hindcasts (docs/validation.md). No skill data = not yet validated.
const SKILL_TEXT = { "useful": "smoke arrival: useful in hindcasts", "not reliable here": "smoke arrival: not reliable here" };
const skillBadge = (k) => !k ? "" : `<span class="badge ${k.verdict === "useful" ? "ok" : "warn"}">${SKILL_TEXT[k.verdict] ?? esc(k.verdict)}</span>`;
const num2 = (x) => (x == null ? "n/a" : x.toFixed(2));
const skillTable = (k) => !k ? "" : `<h2>How well it did in past seasons</h2>
    <table><thead><tr><th>Season</th><th class="num">Days</th><th class="num">Rise match</th><th class="num">Spike score</th><th class="num">CAMS</th><th>Result</th></tr></thead><tbody>
    ${k.seasons.map((q) => `<tr><td>${q.season}</td><td class="num">${q.days ?? ""}</td><td class="num">${num2(q.change_corr)}</td><td class="num">${num2(q.spike_auc)}</td><td class="num">${num2(q.cams_spike_auc)}</td><td>${esc(q.verdict)}${(q.reference_share ?? 1) < 0.5 ? " (low-cost sensors)" : ""}</td></tr>`).join("")}</tbody></table>
    <p class="fine">One run per day, 1 Oct – 30 Nov, using only data published before each run. Rise match: rank correlation of simulated and measured day-to-day change (1 = perfect, 0 = none). Spike score: how well a simulated rise picks out the biggest measured rises (1 = perfect, 0.5 = coin toss); CAMS = the same score for the Copernicus forecast of total PM2.5. Stations measure all pollution; the model has fire smoke only. Amounts are not validated.</p>`;
const range = (lo, hi) => `<span class="fine">${pct(lo)}–${pct(hi)}</span>`;

// ---------- My city: the plain-language card ----------
// Bands and health wording: National Air Quality Index, PM2.5 24-hour breakpoints and
// "associated health impacts", Government of India (Press Information Bureau) release on the index launch.
const NAQI_SRC = "https://www.pib.gov.in/newsite/printrelease.aspx?relid=110654";
const NAQI = [
  [30, "Good", "#4caf7a", "Minimal impact."],
  [60, "Satisfactory", "#a3c853", "May cause minor breathing discomfort to sensitive people."],
  [90, "Moderately polluted", "#f1c232", "May cause breathing discomfort to people with lung disease such as asthma, and discomfort to people with heart disease, children and older adults."],
  [120, "Poor", "#f08a34", "May cause breathing discomfort to people on prolonged exposure, and discomfort to people with heart disease."],
  [250, "Very poor", "#e04b3f", "May cause respiratory illness to the people on prolonged exposure. Effect may be more pronounced in people with lung and heart diseases."],
  [Infinity, "Severe", "#b0306a", "May cause respiratory impact even on healthy people, and serious health impacts on people with lung/heart disease. The health impacts may be experienced even during light physical activity."],
];
const band = (pm) => NAQI.find((b) => pm <= b[0]);
const hexRgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const mean = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
const istHour = (t) => new Date(t).toLocaleString("en-GB", { timeZone: "Asia/Kolkata", weekday: "long", hour: "numeric", hour12: true });

// Trend of simulated fire smoke: next 24 h against the last 24 h. Words only, because the
// absolute amounts are not validated.
function smokeTrend(d) {
  const now = Math.max(0, d.times.findIndex((t) => Date.parse(t) >= Date.parse(d.started_at)));
  const next = d.pm25.slice(now, now + 25), prev = d.pm25.slice(Math.max(0, now - 24), now);
  const top = Math.max(...d.high, 0), a = mean(next), b = mean(prev);
  let k = "same", text = "About the same as the last 24 hours";
  if (top <= 0 || Math.max(a, b) < 0.02 * top) { k = "none"; text = "Almost no fire smoke"; }
  else if (a > 1.25 * b) { k = "up"; text = "More fire smoke than the last 24 hours"; }
  else if (a < 0.8 * b) { k = "down"; text = "Less fire smoke than the last 24 hours"; }
  const peak = next.indexOf(Math.max(...next));
  return { k, text, now, peakAt: k === "none" ? null : d.times[now + peak] };
}
function spark(d, now) {
  const W = 340, H = 54, a = d.pm25, n = a.length, top = Math.max(0.001, ...d.high) * 1.05;
  const x = (i) => (i / (n - 1)) * W, y = (v) => H - 2 - (v / top) * (H - 6);
  const line = a.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Simulated fire smoke by hour, from one day before the run to three days ahead">
    <path d="${line}L${W},${H}L0,${H}Z" fill="#3987e5" opacity=".18"/><path d="${line}" fill="none" stroke="#6da7ec" stroke-width="1.6" vector-effect="non-scaling-stroke"/>
    <line x1="${x(now)}" x2="${x(now)}" y1="0" y2="${H}" stroke="#c3c2b7" stroke-dasharray="2 3" vector-effect="non-scaling-stroke"/></svg>
    <div class="spark-x fine"><span>yesterday</span><span style="left:${(now / (n - 1)) * 100}%">now</span><span>+3 days</span></div>`;
}
const RELY = {
  "useful": (c) => `In the 2024 and 2025 seasons, a simulated rise matched the measured rises in ${c} well enough to be useful. It is still a simulation.`,
  "not reliable here": (c) => `In the 2024 and 2025 seasons this forecast did not reliably tell which days got worse in ${c}. Do not plan around it; go by the measured value above.`,
};
const ageText = (iso) => {
  const h = (Date.now() - Date.parse(iso)) / 36e5;
  return h < 1 ? `${Math.max(1, Math.round(h * 60))} min ago` : `${h.toFixed(h < 10 ? 1 : 0)} h ago`;
};
function cityCard(name) {
  const d = S.city[name];
  if (!d) return `<p class="fine">No data for ${esc(name)} in this run.</p>`;
  const m = d.measured_now, b = m ? band(m.pm25) : null, t = smokeTrend(d);
  const arrow = { up: "↗", down: "↘", same: "→", none: "·" }[t.k];
  const rely = d.skill ? (RELY[d.skill.verdict] ?? (() => esc(d.skill.verdict)))(esc(name))
    : "This forecast has not yet been checked against past seasons. Treat it as an experiment.";
  return `<div class="hero" style="--band:${b ? b[2] : "#6b6a64"}">
      <div class="fine">Latest measured in ${esc(name)} · all pollution sources${m && m.observed_at ? ` · ${ageText(m.observed_at)}` : ""}</div>
      ${m ? `<div class="big"><b>${m.pm25}</b><span>µg/m³ PM2.5</span></div>
        <div class="bandname"><i></i>${b[1]} range</div>
        <p class="health">${b[3]}</p>
        <p class="fine">Average of the latest readings from ${m.stations} ${m.reference ? "reference" : "low-cost"} station${m.stations === 1 ? "" : "s"} (${esc(m.note)}). The range names and health wording are India's <a href="${NAQI_SRC}" target="_blank" rel="noopener">National Air Quality Index</a> ranges for a 24-hour PM2.5 average, so this is a guide and not the official index.</p>`
      : `<div class="big"><b>–</b><span>no recent station reading</span></div>`}
    </div>
    ${airCard(name)}
    <div class="card">
      <h2>Fire smoke, next 24 hours</h2>
      <div class="trend ${t.k}"><span aria-hidden="true">${arrow}</span>${t.text}</div>
      ${t.peakAt ? `<p>Fire smoke is simulated to be highest around <b>${istHour(t.peakAt)}</b> (India time).</p>` : ""}
      ${spark(d, t.now)}
      <p><span class="badge">${esc(d.label)}</span> ${skillBadge(d.skill)}</p>
      <p class="fine">${rely} Fire smoke is only one part of the pollution: traffic, industry, dust and still air are not in this model.</p>
      <div class="row-btn"><button data-go="detail">Full outlook and chart</button><button data-go="ledger">Where the smoke comes from</button></div>
    </div>`;
}
// Stage 6b: which parts of the city are worst now, from measured station readings only.
function airRow(s) {
  return `<li class="click" data-lon="${s.lon}" data-lat="${s.lat}" style="--band:${s.band.colour}">
    <i aria-hidden="true"></i><span class="nm">${esc(s.name)}</span><b>${s.pm25}</b>
    <span class="fine">${esc(s.band.name)} · ${ageText(s.observed_at)} · ${esc(s.provider ?? s.source)}</span></li>`;
}
function airCard(name) {
  const a = S.air[name];
  if (!a) return "";
  const c = a.coverage, top = a.reference[0] ?? a.low_cost[0], lang = S.lang === "hi" ? "hi" : "en";
  const N = 6;
  return `<div class="card air">
    <h2>Worst areas now</h2>
    ${top ? `<p>Highest: <b>${esc(top.name)}</b>, ${top.pm25} µg/m³ (${esc(top.band.name)}).</p>
      <p class="guide" lang="${lang}">${esc(top.band[lang])} <button class="link" data-lang>${lang === "hi" ? "English" : "हिंदी"}</button></p>` : "<p>No station near this city has reported in the last 6 hours.</p>"}
    ${a.reference.length ? `<h3 class="fine">Reference monitors, worst first</h3><ol class="air-list">${a.reference.slice(0, N).map(airRow).join("")}</ol>
      ${a.reference.length > N ? `<details><summary class="fine">All ${a.reference.length} monitors</summary><ol class="air-list" start="${N + 1}">${a.reference.slice(N).map(airRow).join("")}</ol></details>` : ""}` : ""}
    ${a.low_cost.length ? `<details><summary class="fine">${a.low_cost.length} low-cost sensor${a.low_cost.length === 1 ? "" : "s"} (less accurate)</summary><ol class="air-list">${a.low_cost.map(airRow).join("")}</ol></details>` : ""}
    <p class="fine">${a.stale.length ? `${a.stale.length} station${a.stale.length === 1 ? "" : "s"} with no recent reading not shown. ` : ""}${c.thin.length ? `Coverage is thin here: ${esc(c.thin.join("; "))}. ` : ""}Within ${c.radius_km} km of the city centre. ${esc(a.note)} Source: ${esc(a.source)}. Bands: <a href="${a.naqi_source}" target="_blank" rel="noopener">National Air Quality Index</a>. General guidance, not medical advice.</p>
  </div>`;
}
function renderMyCity() {
  const names = S.meta.receptors.map((r) => r.name), el = $("tab-city");
  el.innerHTML = `<div class="chips" role="group" aria-label="Choose a city">${names.map((n) => `<button data-city="${esc(n)}" aria-pressed="${n === S.myCity}">${esc(n)}</button>`).join("")}</div>
    ${S.brief ? `<div class="card brief"><h2>Today's brief</h2><p lang="${S.lang === "hi" ? "hi" : "en"}">${esc(S.lang === "hi" ? S.brief.hi : S.brief.en)}</p>
      <p class="fine">${ageText(S.brief.issued_at)}. ${esc(S.brief.method === "llm" ? S.brief.note : "Fixed wording from the same numbers. Unofficial.")} <button class="link" data-lang>${S.lang === "hi" ? "English" : "हिंदी"}</button></p></div>` : ""}
    <div class="swap">${cityCard(S.myCity)}</div>`;
  for (const b of el.querySelectorAll("[data-city]")) b.onclick = () => pickCity(b.dataset.city, true);
  for (const b of el.querySelectorAll("[data-go]")) b.onclick = () => (b.dataset.go === "detail" ? showCity(S.myCity) : tab("ledger"));
  for (const li of el.querySelectorAll(".air-list li")) li.onclick = () => map && map.flyTo({ center: [+li.dataset.lon, +li.dataset.lat], zoom: Math.max(map.getZoom(), 10), duration: CALM ? 0 : 1200 });
  for (const b of el.querySelectorAll("[data-lang]")) b.onclick = () => { S.lang = S.lang === "hi" ? "en" : "hi"; renderMyCity(); };
}
function pickCity(name, fly) {
  S.myCity = name;
  try { localStorage.setItem("city", name); } catch { /* private mode */ }
  renderMyCity();
  const r = S.meta.receptors.find((x) => x.name === name);
  if (fly && r && map) map.flyTo({ center: [r.lon, r.lat], zoom: Math.max(map.getZoom(), 6.2), duration: CALM ? 0 : 1400 });
}
async function loadMyCity() {
  const names = S.meta.receptors.map((r) => r.name);
  let saved = null;
  try { saved = localStorage.getItem("city"); } catch { /* private mode */ }
  S.myCity = names.includes(saved) ? saved : names[0];
  await Promise.all([
    ...names.map((n) => json(`receptor/${S.meta.run_id}/${n}`).then((d) => { S.city[n] = d; }).catch(() => {})),
    ...names.map((n) => json(`city-air/${n}`).then((d) => { S.air[n] = d; }).catch(() => {})),
    json("brief").then((d) => { S.brief = d; }).catch(() => {}),
  ]);
  renderMyCity();
}

async function loadTargeting(cropOnly = false) {
  const t = await json(`targeting/${S.meta.run_id}${cropOnly ? "?crop_only=true" : ""}`);
  $("tab-target").innerHTML = `<h3>Fires that matter most, next ${t.hours} h</h3>
    <p class="fine"><span class="badge">${esc(t.label)}</span> ${esc(t.note)}</p>
    <label class="fine"><input type="checkbox" id="crop-only" ${cropOnly ? "checked" : ""}> Only likely crop-residue burning</label>
    <table><thead><tr><th>#</th><th>Fire cluster</th><th>What burned</th><th class="num">Power</th><th class="num">Share (range)</th><th>Most affected</th></tr></thead><tbody>
    ${t.rows.map((r) => `<tr class="click" data-id="${r.id}" data-lon="${r.lon}" data-lat="${r.lat}"><td>${r.rank}</td><td>${place(r)}</td><td>${esc(r.fire_type ?? "not known")}</td>
      <td class="num">${Math.round(r.frp_mw)} MW</td><td class="num">${pct(r.share)} ${range(r.share_min, r.share_max)}</td><td>${esc(r.most_affected)}</td></tr>`).join("")}
    </tbody></table>`;
  $("crop-only").onchange = (e) => loadTargeting(e.target.checked);
  for (const tr of $("tab-target").querySelectorAll("tr.click")) {
    tr.onclick = () => { map.flyTo({ center: [+tr.dataset.lon, +tr.dataset.lat], zoom: 7.5 }); showCluster(+tr.dataset.id); };
  }
}

async function loadLedger() {
  const [L, CL] = await Promise.all([json(`ledger/${S.meta.run_id}`), json("claims").catch(() => null)]);
  const cities = [...new Set(L.rows.map((r) => r.receptor))];
  // Indian states first (A–Z), then neighbouring countries in a fixed order; never by rank.
  const srcName = (r) => (r.source === "IN" ? `${r.state ?? "state unknown"}, India` : (NAMES[r.source] ?? r.source));
  const srcOrder = (a, b) => ORDER.indexOf(a.source) - ORDER.indexOf(b.source) || (a.state ?? "").localeCompare(b.state ?? "");
  const block = (city) => {
    const days = [...new Set(L.rows.filter((r) => r.receptor === city).map((r) => r.day))];
    const low = L.rows.find((r) => r.receptor === city)?.low_confidence;
    const rev = L.revision_points?.[city];
    const sk = S.meta.receptors.find((r) => r.name === city)?.skill;
    return `<div class="city-row"><b>${esc(city)}</b>${low ? '<span class="badge warn">low confidence</span>' : ""}${skillBadge(sk)}</div>${rev ? `<div class="fine">Shares typically moved by ±${Math.round(rev.median)} points (up to ±${Math.round(rev.p90)} on 9 days in 10) between a day-ahead forecast and the same-day one.</div>` : ""}` + days.map((d) => {
      const rows = L.rows.filter((r) => r.receptor === city && r.day === d).sort(srcOrder);
      return `<div class="fine">${d} (UTC day)</div><div class="stack" role="img" aria-label="${rows.map((r) => `${esc(srcName(r))} ${pct(r.share)}`).join(", ")}">
        ${rows.map((r) => `<span style="flex:${Math.max(r.share, 0.004)};background:${C[r.source] ?? C.other};box-shadow:inset -1px 0 0 #1c1c1a" title="${esc(srcName(r))} ${pct(r.share)}"></span>`).join("")}</div>
        <div class="shares">${rows.map((r) => `<span class="nw">${key(r.source)}${esc(srcName(r))} <b>${pct(r.share)}</b> ${range(r.share_min, r.share_max)}</span>`).join(" &nbsp; ")}</div>`;
    }).join("");
  };
  $("tab-ledger").innerHTML = `<h3>Where each city's fire smoke comes from</h3>
    <p class="fine"><span class="badge">${esc(L.label)}</span> ${esc(L.note)} ${L.revision_points && Object.keys(L.revision_points).length ? esc(L.revision_note) : ""}</p>
    ${cities.map(block).join("")}
    <details><summary class="fine">Table view</summary><table><thead><tr><th>City</th><th>Day</th><th>Source</th><th class="num">Share</th><th class="num">Range</th></tr></thead><tbody>
    ${L.rows.map((r) => `<tr><td>${esc(r.receptor)}</td><td>${r.day}</td><td>${esc(srcName(r))}</td><td class="num">${pct(r.share)}</td><td class="num">${pct(r.share_min)}–${pct(r.share_max)}</td></tr>`).join("")}
    </tbody></table></details>
    ${CL && CL.items.length ? `<h3>Claims checked</h3><p class="fine">${esc(CL.note)}</p><ol class="claims">${CL.items.map((c) => `<li><span class="badge ${c.rating === "consistent" ? "ok" : c.rating === "not consistent" ? "warn" : "quiet"}">${esc(c.rating)}</span>
      <q>${esc(c.quote)}</q> — ${esc(c.said_by)}, ${esc(c.said_on)} (${esc(c.city)}) <a href="${esc(c.url)}" target="_blank" rel="noopener">source</a>
      <p class="fine">${esc(c.reasoning)}</p></li>`).join("")}</ol>` : ""}`;
}

function chart(d) {
  const W = 360, H = 190, m = { l: 34, r: 8, t: 10, b: 22 }, n = d.times.length;
  const top = Math.max(0.5, ...d.high, ...d.whatif) * 1.08;
  const x = (i) => m.l + (i / (n - 1)) * (W - m.l - m.r), y = (v) => H - m.b - (v / top) * (H - m.t - m.b);
  const line = (a) => a.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const band = `${line(d.high)}${d.low.map((v, i) => `L${x(n - 1 - i).toFixed(1)},${y(d.low[n - 1 - i]).toFixed(1)}`).join("")}Z`;
  const nowI = d.times.findIndex((t) => Date.parse(t) >= Date.parse(d.started_at));
  const ticks = [0, top / 2, top].map((v) => `<line x1="${m.l}" x2="${W - m.r}" y1="${y(v)}" y2="${y(v)}" stroke="#3a3a37"/><text x="${m.l - 4}" y="${y(v) + 3}" text-anchor="end">${v.toFixed(v < 10 ? 1 : 0)}</text>`).join("");
  const days = d.times.map((t, i) => [t, i]).filter(([t]) => t.slice(11, 13) === "00").map(([t, i]) => `<text x="${x(i)}" y="${H - 6}" text-anchor="middle">${t.slice(8, 10)} ${new Date(t).toLocaleString("en-GB", { month: "short", timeZone: "UTC" })}</text>`).join("");
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Simulated fire smoke at ${esc(d.name)} by hour, µg/m³">
    ${ticks}${days}
    <path d="${band}" fill="#3987e5" opacity=".22"/>
    <path d="${line(d.whatif)}" fill="none" stroke="${C.whatif}" stroke-width="2" stroke-dasharray="5 4"/>
    <path d="${line(d.pm25)}" fill="none" stroke="#3987e5" stroke-width="2"/>
    <line x1="${x(nowI)}" x2="${x(nowI)}" y1="${m.t}" y2="${H - m.b}" stroke="#c3c2b7" stroke-dasharray="2 3"/><text x="${x(nowI) + 3}" y="${m.t + 8}">run time</text>
    <line id="cross" y1="${m.t}" y2="${H - m.b}" stroke="#f0efec" opacity="0"/>
    <rect id="hit" x="${m.l}" y="${m.t}" width="${W - m.l - m.r}" height="${H - m.t - m.b}" fill="transparent"/></svg>`;
}

async function showCity(name) {
  tab("detail");
  const el = $("tab-detail");
  el.innerHTML = `<p class="fine">Loading ${esc(name)}…</p>`;
  const d = await json(`receptor/${S.meta.run_id}/${name}`);
  const cams = d.cams.times.length ? d.cams.pm25[d.cams.times.findIndex((t) => Date.parse(t) >= Date.now())] : null;
  el.innerHTML = `<h3>${esc(name)} — fire smoke outlook</h3>
    <p><span class="badge">${esc(d.label)}</span> ${skillBadge(d.skill)} ${d.low_confidence ? '<span class="badge warn">low confidence: the two calculation methods disagree here</span>' : ""}</p>
    <dl class="kv">
      <dt>Measured now</dt><dd>${d.measured_now ? `<b>${d.measured_now.pm25} µg/m³</b> PM2.5, ${d.measured_now.stations} ${d.measured_now.reference ? "reference" : "low-cost"} stations (${esc(d.measured_now.note)})` : "no recent reading"}</dd>
      <dt>Model check</dt><dd>${d.self_check ?? "–"} (1.0 = the two methods agree)</dd>
      ${cams != null ? `<dt>CAMS now</dt><dd>${cams} µg/m³ total PM2.5 (Copernicus model, all sources)</dd>` : ""}
    </dl>
    <div class="fine">Simulated fire smoke only, µg/m³ (UTC). Absolute values are known to be too low.</div>
    ${chart(d)}
    <div class="shares">${`<i class="key" style="background:#3987e5"></i>Fires already seen (band = low–high range) &nbsp; <i class="key" style="background:${C.whatif}"></i>What-if: fires continue (dashed)`}</div>
    <p class="fine">${esc(d.whatif_label)}</p>
    <button id="foot-btn">Show where its air comes from</button>
    ${skillTable(d.skill)}
    <h2>Largest sources, next 72 h (fires already seen)</h2>
    <table><tbody>${d.top_clusters.map((c) => `<tr class="click" data-id="${c.id}" data-lon="${c.lon}" data-lat="${c.lat}"><td>${place(c)}</td><td class="num">${pct(c.share)}</td></tr>`).join("")}</tbody></table>
    <details><summary class="fine">Table view</summary><table><thead><tr><th>UTC</th><th class="num">Seen fires</th><th class="num">Low</th><th class="num">High</th><th class="num">What-if</th></tr></thead><tbody>
    ${d.times.map((t, i) => (i % 3 ? "" : `<tr><td>${t.slice(5, 16).replace("T", " ")}</td><td class="num">${d.pm25[i].toFixed(2)}</td><td class="num">${d.low[i].toFixed(2)}</td><td class="num">${d.high[i].toFixed(2)}</td><td class="num">${d.whatif[i].toFixed(2)}</td></tr>`)).join("")}</tbody></table></details>`;
  const svg = el.querySelector("svg"), hit = el.querySelector("#hit"), cross = el.querySelector("#cross");
  hit.onmousemove = (e) => {
    const r = hit.getBoundingClientRect(), i = Math.round(((e.clientX - r.left) / r.width) * (d.times.length - 1));
    const px = 34 + (i / (d.times.length - 1)) * (360 - 42);
    cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.setAttribute("opacity", ".6");
    tip(`${d.times[i].slice(5, 16).replace("T", " ")} UTC<br>Seen fires <b>${d.pm25[i].toFixed(2)}</b> (${d.low[i].toFixed(2)}–${d.high[i].toFixed(2)})<br>What-if <b>${d.whatif[i].toFixed(2)}</b> µg/m³`, e.clientX, e.clientY);
  };
  svg.onmouseleave = () => { cross.setAttribute("opacity", "0"); tip(null); };
  el.querySelector("#foot-btn").onclick = async () => {
    const g = S.meta.grid;
    S.footprint = new Uint8Array(await bin(`footprint/${S.meta.run_id}/${name}.bin`));
    paint(ctxFoot, g.nx, g.ny, S.footprint, 0, LUT.foot);
    redraw();
  };
  for (const tr of el.querySelectorAll("tr.click")) tr.onclick = () => { map.flyTo({ center: [+tr.dataset.lon, +tr.dataset.lat], zoom: 7.5 }); showCluster(+tr.dataset.id); };
}

async function showCluster(id) {
  S.selected = id; redraw(); tab("detail");
  const c = await json(`cluster/${S.meta.run_id}/${id}`);
  $("tab-detail").innerHTML = `<h3>Fire cluster — ${esc(c.region ?? "")}, ${esc(NAMES[c.country] ?? c.country)}</h3>
    <p><span class="badge">${esc(c.label)}</span></p>
    <dl class="kv"><dt>What burned</dt><dd><b>${esc(c.fire_type ?? "not known")}</b><br><span class="fine">${esc(c.fire_type_basis ?? "")}</span></dd>
      <dt>Fires seen</dt><dd>${c.events} (last ${c.last_seen.slice(5, 16).replace("T", " ")} UTC)</dd>
      <dt>Fire power</dt><dd>${c.frp_mw} MW</dd>
      <dt>PM2.5 emitted</dt><dd>${c.emission_t.central} t (range ${c.emission_t.low}–${c.emission_t.high} t)</dd>
      <dt>People reached</dt><dd><b>${(c.people_reached / 1e6).toFixed(1)} million</b></dd></dl>
    <p class="fine">${esc(c.people_note)} ${esc(c.fire_type_note ?? "")}</p>
    <h2>Where its smoke goes</h2>
    ${c.cities.length ? `<table><thead><tr><th>City</th><th class="num">Share of city's fire smoke</th><th class="num">Peak</th><th>Peak time (UTC)</th></tr></thead><tbody>
      ${c.cities.map((x) => `<tr><td>${esc(x.receptor)}</td><td class="num">${(x.share_of_city_fire_smoke * 100).toFixed(1)}%</td><td class="num">${x.peak_ugm3} µg/m³</td><td>${x.peak_at.slice(5, 16).replace("T", " ")}</td></tr>`).join("")}</tbody></table>`
      : '<p class="fine">Its smoke does not reach any tracked city in this run.</p>'}`;
}

// ---------- start ----------
async function start() {
  S.meta = await json("meta");
  const m = S.meta, g = m.grid;
  $("label").textContent = m.label;
  $("slider").max = m.times.length - 1;
  S.frame = Math.max(0, m.times.findIndex((t) => Date.parse(t) >= Date.parse(m.started_at)));
  $("fresh").innerHTML = m.freshness.map((f) => `<li class="${f.stale ? "stale" : ""}"><span>${esc(f.source)}</span><span>${f.age_h == null ? "none" : `${f.age_h} h ago`}${f.stale ? " ⚠ stale" : ""}</span></li>`).join("");
  $("runinfo").textContent = `Run ${m.run_id}, weather ${m.gfs_init.slice(0, 13)}Z, ${m.members.length} forecast runs, ${m.n_events} fires in ${m.n_clusters} clusters. ${m.unofficial}`;
  const inv = (b) => Math.expm1((b / 255) * Math.log1p(m.field.max));
  $("legend").innerHTML = `<div class="bar ramp-blue"></div><div class="row"><span>${inv(20).toFixed(1)}</span><span>${inv(128).toFixed(0)}</span><span>${inv(255).toFixed(0)} µg/m³ fire smoke</span></div>
    <div class="bar ramp-orange"></div><div class="row"><span>Good</span><span>Poor</span><span>Severe</span></div>
    <div class="fine">Measured PM2.5 by India's air quality bands (30, 60, 90, 120, 250 µg/m³). Hollow grey ring = no recent reading. White ring = reference monitor.</div>`;

  map = new maplibregl.Map({
    container: "map", center: CALM ? [76.5, 29.6] : [62, 18], zoom: CALM ? 5.2 : 1.7, minZoom: 1.5, maxZoom: 10, maxPitch: 70, attributionControl: false,
    style: {
      version: 8, projection: { type: "globe" }, glyphs: "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf",
      sources: { b: { type: "geojson", data: "/api/boundaries" } },
      layers: [
        { id: "bg", type: "background", paint: { "background-color": "#111110" } },
        { id: "land", type: "fill", source: "b", filter: ["==", ["get", "kind"], "country"], paint: { "fill-color": "#242422" } },
        { id: "regions-line", type: "line", source: "b", filter: ["==", ["get", "kind"], "region"], paint: { "line-color": "#3a3a37", "line-width": 0.6 } },
        { id: "country-line", type: "line", source: "b", filter: ["==", ["get", "kind"], "country"], paint: { "line-color": "#8f8e86", "line-width": 1 } },
        { id: "region-name", type: "symbol", source: "b", minzoom: 5.5, filter: ["==", ["get", "kind"], "region"],
          layout: { "text-field": ["get", "name"], "text-font": ["Noto Sans Regular"], "text-size": 10.5 }, paint: { "text-color": "#8f8e86", "text-halo-color": "#111110", "text-halo-width": 1 } },
      ],
    },
  });
  map.addControl(new maplibregl.AttributionControl({ compact: true, customAttribution: "Boundaries: Natural Earth, as on Government of India maps (approximate) · Land cover: ESA WorldCover 2021 (CC BY 4.0) · Fires: NASA FIRMS · Weather: NOAA GFS · Stations: OpenAQ, CPCB and others" }));
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
  await new Promise((r) => map.on("load", r));
  document.querySelector(".maplibregl-ctrl-attrib")?.classList.remove("maplibregl-compact-show"); // start collapsed

  const w = m.wind;
  ctxPbl = makeCanvas("pbl", w.nx, w.ny, [w.west, w.south, w.east, w.north]);
  ctxFoot = makeCanvas("foot", g.nx, g.ny, [g.west, g.south, g.east, g.north]);
  ctxField = makeCanvas("field", g.nx, g.ny, [g.west, g.south, g.east, g.north]);

  // City names as HTML labels on the map: always above smoke and stations, crisp, clickable,
  // and they work on the globe (2D) and the tilted flat map (3D) alike.
  for (const r of m.receptors) {
    const el = document.createElement("button");
    el.className = "city-label";
    const weak = r.low_confidence || (r.skill && r.skill.verdict !== "useful");
    el.innerHTML = `${esc(r.name)}${weak ? '<small>not reliable here</small>' : ""}`;
    el.title = `${r.name}: click for the outlook`;
    el.onclick = (e) => { e.stopPropagation(); showCity(r.name); };
    new maplibregl.Marker({ element: el, anchor: "top", offset: [0, 13] }).setLngLat([r.lon, r.lat]).addTo(map);
  }

  // 3D: dim everything outside the simulated area and outline it, so empty map reads as "not modelled".
  const box = [[g.west, g.south], [g.east, g.south], [g.east, g.north], [g.west, g.north], [g.west, g.south]];
  map.addSource("domain", { type: "geojson", data: { type: "FeatureCollection", features: [
    { type: "Feature", properties: { k: "outside" }, geometry: { type: "Polygon", coordinates: [[[-180, -85], [180, -85], [180, 85], [-180, 85], [-180, -85]], [...box].reverse()] } },
    { type: "Feature", properties: { k: "edge" }, geometry: { type: "LineString", coordinates: box } }] } });
  map.addLayer({ id: "outside", type: "fill", source: "domain", filter: ["==", ["get", "k"], "outside"], layout: { visibility: "none" }, paint: { "fill-color": "#111110", "fill-opacity": 0.6 } });
  map.addLayer({ id: "edge", type: "line", source: "domain", filter: ["==", ["get", "k"], "edge"], layout: { visibility: "none" }, paint: { "line-color": "#8f8e86", "line-width": 1, "line-dasharray": [3, 3] } });

  overlay = new deck.MapboxOverlay({ interleaved: false, layers: [] });
  map.addControl(overlay);

  // Data: small things first, then the big arrays.
  [S.fires, S.stations, S.hot] = await Promise.all([json(`fires/${m.run_id}`), json("stations"), json(`hotspots/${m.run_id}`).catch(() => null)]);
  clock(); redraw(); loadMyCity(); loadTargeting(); loadLedger();
  // Day marks under the time slider (midnight, India time) and the run time.
  const T = m.times.length, at = (i) => `${(i / (T - 1)) * 100}%`;
  const istH = (t) => new Date(Date.parse(t) + 19800e3).getUTCHours();
  const nowAt = (S.frame / (T - 1)) * 100;
  $("ticks").innerHTML = m.times.map((t, i) => [t, i]).filter(([t, i]) => istH(t) === 0 && Math.abs((i / (T - 1)) * 100 - nowAt) > 4)
    .map(([t, i]) => `<span style="left:${at(i)}">${new Date(t).toLocaleString("en-GB", { timeZone: "Asia/Kolkata", weekday: "short" })}</span>`).join("")
    + `<span class="now" style="left:${at(S.frame)}">now</span>`;
  $("veil").classList.add("gone");
  if (!CALM) map.flyTo({ center: [76.5, 29.6], zoom: 5.2, duration: 2600, essential: true });
  bin(`field/${m.run_id}/pm25.bin`).then((b) => { S.field = new Uint8Array(b); drawRasters(true); redraw(); });
  bin(`tracks/${m.run_id}.bin`).then((b) => { S.tracks = b; redraw(); });

  // Controls
  $("slider").oninput = (e) => { S.frame = +e.target.value; clock(); redraw(); };
  $("play").onclick = () => { S.playing = !S.playing; $("play").textContent = S.playing ? "❚❚" : "▶"; lastTick = performance.now(); requestAnimationFrame(render); };
  for (const cb of document.querySelectorAll("[data-layer]")) {
    cb.onchange = async () => {
      const k = cb.dataset.layer;
      S.show[k] = cb.checked;
      if (k === "whatif" && cb.checked && !S.whatif) S.whatif = new Uint8Array(await bin(`field/${m.run_id}/whatif.bin`));
      if (k === "whatif") { $("label").textContent = cb.checked ? m.whatif_label : m.label; }
      if (k === "pbl" && cb.checked && !S.pbl) S.pbl = new Uint8Array(await bin("pbl.bin"));
      if (k === "wind" && cb.checked) await loadWind();
      drawRasters(true); lastTick = performance.now(); requestAnimationFrame(render);
    };
  }
  $("speed").onclick = () => { S.speed = S.speed >= 4 ? 1 : S.speed * 2; $("speed").textContent = `${S.speed}×`; };
  // 3D: a flat (Mercator) map tilted over the simulated area, horizon fading into the background,
  // instead of a tilted globe whose dark edge and empty sky fill half the screen.
  const SKY_3D = { "sky-color": "#111110", "horizon-color": "#1c1c1a", "fog-color": "#111110",
    "sky-horizon-blend": 0.6, "horizon-fog-blend": 0.9, "fog-ground-blend": 0.75, "atmosphere-blend": 0 };
  let before2d = null;
  $("btn-3d").onclick = () => {
    S.three = !S.three;
    $("btn-3d").setAttribute("aria-pressed", S.three);
    document.body.classList.toggle("three", S.three);
    for (const id of ["outside", "edge"]) map.setLayoutProperty(id, "visibility", S.three ? "visible" : "none");
    map.setLayoutProperty("region-name", "visibility", S.three ? "none" : "visible"); // fewer labels when tilted
    const dur = CALM ? 0 : 1400;
    if (S.three) {
      before2d = { center: map.getCenter(), zoom: map.getZoom() };
      map.setProjection({ type: "mercator" });
      map.setSky(SKY_3D);
      const vis = (id) => { const e = $(id); return e && e.offsetParent && getComputedStyle(e).display !== "none" ? e.getBoundingClientRect() : null; };
      const L = vis("layers"), R = vis("side"), B = vis("timebar");
      map.fitBounds([[g.west, g.south], [g.east, g.north]], { pitch: 55, bearing: -12, duration: dur,
        padding: { top: 40, bottom: B ? innerHeight - B.top + 10 : 40,
                   left: L && L.right < innerWidth / 2 ? L.right + 8 : 16, right: R && R.left > innerWidth / 2 ? innerWidth - R.left + 8 : 16 } });
    } else {
      map.setProjection({ type: "globe" });
      map.setSky({ "atmosphere-blend": 0 });
      map.easeTo({ ...(before2d || {}), pitch: 0, bearing: 0, duration: dur });
    }
    redraw();
  };
  addEventListener("keydown", (e) => {
    if (/INPUT|SELECT|TEXTAREA|BUTTON/.test(e.target.tagName) && e.target.id !== "slider") return;
    if (e.key === " ") { e.preventDefault(); $("play").click(); }
    else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      if (e.target.id === "slider") return; // the slider handles its own arrows
      S.frame = Math.max(0, Math.min(S.meta.times.length - 1, Math.round(S.frame) + (e.key === "ArrowRight" ? 1 : -1))); clock(); redraw();
    }
  });
  $("wind-level").onchange = async (e) => { S.windLevel = e.target.value; if (S.show.wind) await loadWind(); };
  for (const b of document.querySelectorAll("[role=tab]")) b.onclick = () => tab(b.dataset.tab);
  $("btn-layers").onclick = () => { $("layers").classList.toggle("open"); $("side").classList.remove("open"); };
  $("btn-info").onclick = () => { $("side").classList.toggle("open"); $("layers").classList.remove("open"); };
  map.on("click", () => { if (innerWidth <= 900) { $("layers").classList.remove("open"); } });
  window.smoke = { state: S, map, overlay }; // for debugging and automated checks
  document.body.dataset.ready = "1";
}
async function loadWind() {
  if (!S.wind[S.windLevel]) S.wind[S.windLevel] = await bin(`wind/${S.windLevel}.bin`);
}

start().catch((e) => { $("label").textContent = `Could not load: ${e.message}`; $("veil-text").textContent = `Could not load: ${e.message}`; $("veil").classList.add("failed"); console.error(e); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
