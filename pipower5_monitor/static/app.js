"use strict";

// In order: "?lang=de" in the address, the choice made on the page, the browser's languages, English.
const saved = {
  get lang() { try { return localStorage.getItem("lang"); } catch { return null; } },
  set lang(value) {
    try { value ? localStorage.setItem("lang", value) : localStorage.removeItem("lang"); } catch { /* storage is off */ }
  },
};
const params = new URLSearchParams(location.search);
const base = tag => tag.toLowerCase().split("-")[0];
const available = tag => base(tag) in TEXT && !/^zh-(.*hant|tw|hk|mo)/i.test(tag); // only Simplified Chinese
const browser = navigator.languages || [navigator.language];
const usable = tag => /^[a-z]{2,3}(-[a-z0-9]+)*$/i.test(tag || "") && available(tag);
const chosen = [params.get("lang"), saved.lang].find(usable);
// Keep the browser's regional variant (en-GB, de-AT) for dates and numbers when the language is the same.
const LOCALE = (chosen ? browser.find(tag => usable(tag) && base(tag) === base(chosen)) || chosen
  : browser.find(usable)) || "en";
const LANG = base(LOCALE);
const T = TEXT[LANG];
T.powerTitle = `${T.power} (W)`;
T.batteryTitle = `${T.battery} (%)`;
const fill = (text, value) => text.replace("{}", () => value);
const TITLE = document.title;
const RANGES = ["day", "week", "month", "year"];

const $ = id => document.getElementById(id);
const num = (v, digits = 1) => v == null ? "–" :
  v.toLocaleString(LOCALE, { minimumFractionDigits: digits, maximumFractionDigits: digits });
const energy = wh => wh == null ? "–" : wh >= 1000 ? num(wh / 1000, 2) + " kWh" : num(wh, wh < 10 ? 2 : 0) + " Wh";
const date = (ts, options) => new Date(ts * 1000).toLocaleString(LOCALE, options);
const fullDate = ts => date(ts, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const preciseDate = ts => date(ts,
  { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const monthName = text => {
  const [year, month] = text.split("-");
  return new Date(year, month - 1, 1).toLocaleDateString(LOCALE, { month: "long", year: "numeric" });
};
function duration(sec) {
  if (sec < 9.95) return `${num(sec)} ${T.s}`;
  if (sec < 59.5) return `${Math.round(sec)} ${T.s}`;
  const min = Math.round(sec / 60);
  return min < 60 ? `${min} ${T.m}` : `${Math.floor(min / 60)} ${T.h} ${min % 60} ${T.m}`;
}
const announce = text => { if ($("announce").textContent !== text) set("announce", text); }; // for screen readers
const set = (id, text) => { $(id).textContent = text; };

function html(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text != null) e.textContent = text;
  return e;
}
function svg(tag, attributes, parent) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attributes)) e.setAttribute(k, v);
  parent?.append(e);
  return e;
}

/* ---------- live state ---------- */

let live = null;
let statusTimer;

async function refreshStatus() {
  try {
    const response = await fetch("api/status", { cache: "no-store", signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error("offline");
    showStatus(await response.json());
  } catch (err) {
    $("live").classList.add("offline");
    set("updated", err.message === "offline" ? T.offline : T.unreachable);
    announce($("updated").textContent);
    document.title = TITLE;
  }
  clearTimeout(statusTimer);
  // In the background, just often enough for the title to tell about an outage.
  statusTimer = setTimeout(refreshStatus, document.hidden ? 30000 : 5000);
}

function showStatus(s) {
  const onBattery = s.source === "battery";
  const changed = live && live.source !== s.source;
  const redraw = live?.shutdown_percent !== s.shutdown_percent;
  const back = $("live").classList.contains("offline");
  live = s;
  $("live").classList.remove("offline");
  $("demo").hidden = !s.demo;
  set("updated", fill(T.updated, new Date(s.time * 1000).toLocaleTimeString(LOCALE)));
  set("battery", `${s.battery_percent}%`);
  const floor = s.shutdown_percent ?? 10;
  const meter = $("meter");
  meter.className = "meter" + (s.battery_percent <= floor ? " critical" : s.battery_percent <= floor + 15 ? " low" : "");
  meter.firstElementChild.style.width = `${s.battery_percent}%`;
  meter.setAttribute("aria-label", `${T.battery} ${s.battery_percent}%`);
  set("battery-note", `${num(s.battery_voltage, 2)} V` +
    (s.shutdown_percent == null ? "" : ` · ${fill(T.shutdown, s.shutdown_percent + "%")}`));
  set("source", onBattery ? `⚠ ${T.onBattery}` : T.ac);
  $("source").closest(".tile").classList.toggle("alarm", onBattery);
  document.title = onBattery ? `⚠ ${T.onBattery} ${s.battery_percent}%` : TITLE;
  if (changed || back) announce($("source").textContent);
  set("source-note", onBattery ? T.discharging : s.charging ? T.charging : T.idle);
  for (const side of ["input", "output"]) {
    set(side, `${num(s[side + "_power"])} W`);
    set(side + "-note", `${num(s[side + "_voltage"], 2)} V · ${num(s[side + "_current"], 2)} A`);
  }
  set("runtime", s.runtime_minutes == null ? "–" : duration(s.runtime_minutes * 60));
  set("runtime-note", onBattery ? T.left : T.ifNow);
  if (changed || back) refreshHistory();
  else if (redraw) drawCharts();
}

/* ---------- history ---------- */

let range = RANGES.includes(params.get("range")) ? params.get("range") : "day";
let data = null;
let request = 0;
let timer;
let due = false; // a refresh was skipped because the page was hidden

async function refreshHistory() {
  clearTimeout(timer);
  due = false;
  let wait = 60;
  const mine = ++request;
  try {
    const response = await fetch(`api/history?range=${range}`, { cache: "no-store", signal: AbortSignal.timeout(30000) });
    if (!response.ok) throw new Error();
    const result = await response.json();
    if (mine !== request) return;
    data = result;
    showHistory();
    wait = Math.max(60, Math.min(data.bucket, 900)); // long ranges change slowly
    $("history").classList.remove("loading");
  } catch {
    if (mine !== request) return;
    $("history").classList.add("loading");
  }
  timer = setTimeout(() => { if (document.hidden) due = true; else refreshHistory(); }, wait * 1000);
}

function table(element, head, rows) {
  const tr = (cells, tag) => {
    const row = html("tr");
    cells.forEach((cell, i) => {
      const e = html(tag, "", cell);
      if (tag === "td") e.dataset.label = head[i]; // the heading, where a narrow screen has no room for columns
      row.append(e);
    });
    return row;
  };
  const thead = html("thead"), tbody = html("tbody");
  thead.append(tr(head, "th"));
  tbody.append(...rows.map(cells => tr(cells, "td")));
  element.replaceChildren(thead, tbody);
}

function showHistory() {
  const s = data.summary;
  set("energy", energy(s.output_wh));
  set("energy-note", s.input_wh == null ? "" : fill(T.fromInput, energy(s.input_wh)));
  set("average", s.output_avg_w == null ? "–" : `${num(s.output_avg_w)} W`);
  set("average-note", s.output_max_w == null ? "" : fill(T.peak, `${num(s.output_max_w)} W`));
  set("outages", s.outages);
  set("outages-note", s.outages ? fill(T.total, duration(s.outage_seconds)) : T.none);

  set("dips", s.dips);
  set("dips-note", s.dips ? fill(T.lowest, `${num(s.dip_lowest_v, 2)} V`) : "");
  set("dips-shown", s.dips > data.dips.length ? `${data.dips.length} / ${s.dips}` : "");
  $("no-dips").hidden = data.dips.length > 0;
  $("dip-table").hidden = !data.dips.length;
  table($("dip-table"), [T.start, T.duration, T.lowestV, T.normalV], data.dips.map(d => [
    preciseDate(d.start), duration(d.end - d.start), `${num(d.lowest_v, 2)} V`, `${num(d.normal_v, 2)} V`,
  ]));
  table($("month-table"), [T.month, T.outages, T.short, T.totalTime, T.longest, T.dips], data.months.map(m => [
    monthName(m.month), m.outages, m.short,
    m.outages ? duration(m.outage_seconds) : "–", m.outages ? duration(m.longest_seconds) : "–", m.dips,
  ]));

  document.querySelectorAll(".outage-key").forEach(e => { e.hidden = !data.outages.length; });
  $("no-outages").hidden = data.outages.length > 0;
  $("outage-table").hidden = !data.outages.length;
  table($("outage-table"), [T.start, T.duration, T.battery, T.energyUse], data.outages.map(o => [
    preciseDate(o.start),
    o.end == null ? T.ongoing : o.approximate ? fill(T.approx, duration(o.end - o.start)) : duration(o.end - o.start),
    `${o.battery_start}% → ${o.battery_end}%`,
    energy(o.output_wh),
  ]));
  if ($("data").open) showTable();
  drawCharts();
}

// The middle of a day is on the right date even if the browser and the Raspberry Pi are in different time zones.
const pointTime = p => data.bucket >= 86400
  ? date(p[0] + data.bucket / 2, { weekday: "short", day: "numeric", month: "short" }) : fullDate(p[0]);

function showTable() {
  if (!data) return;
  table($("data-table"), [T.time, `${T.input} (W)`, `${T.output} (W)`, `${T.maxOutput} (W)`, T.batteryTitle],
    [...data.points].reverse().map(p => [pointTime(p), num(p[3]), num(p[4]), num(p[5]), num(p[1], 0)]));
}

/* ---------- charts ---------- */

function drawCharts() {
  if (!data) return;
  const peak = Math.max(1, ...data.points.map(p => Math.max(p[3], p[4])));
  const step = [0.5, 1, 2, 5, 10, 20, 50].find(v => peak * 1.05 / v <= 5) || 100;
  draw($("power-chart"), {
    name: T.powerTitle, unit: " W", digits: 1, max: Math.ceil(peak * 1.05 / step) * step, step,
    series: [{ key: "s1", name: T.input, column: 3 }, { key: "s2", name: T.output, column: 4 }],
  });
  const floor = live?.shutdown_percent;
  draw($("battery-chart"), {
    name: T.batteryTitle, unit: "%", digits: 0, max: 100, step: 25, area: true,
    // The lowest value of each interval, so that short outages stay visible.
    series: [{ key: "s1", name: T.battery, column: 2 }],
    limit: floor == null ? null : { value: floor, text: fill(T.shutdown, `${floor}%`) },
  });
}

function timeTicks(start, end, count) {
  const steps = [60, 300, 600, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800, 1209600, 2592000, 5184000];
  const step = steps.find(v => (end - start) / v <= count) || 7776000;
  const offset = -new Date(end * 1000).getTimezoneOffset() * 60;
  const ticks = [];
  for (let t = Math.ceil((start + offset) / step) * step - offset; t <= end; t += step) ticks.push(t);
  const options = step >= 86400 ? { day: "numeric", month: "short" }
    : end - start > 100000 ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }
    : { hour: "2-digit", minute: "2-digit" };
  // Two hours later, a midnight moved by daylight saving time is still on the right date.
  return ticks.map(t => [t, date(step >= 86400 ? t + 7200 : t, options)]);
}

function draw(box, chart) {
  const points = data.points;
  if (points.length < 2) {
    box.replaceChildren(html("p", "note", T.collecting));
    return;
  }
  const W = box.clientWidth, H = box.clientHeight;
  if (!W) return;
  const left = 40, right = W - 12, top = 10, bottom = H - 24;
  const start = data.start, end = data.end;
  // A point describes a whole interval: plot it at the middle.
  const middle = p => Math.min(end, Math.max(start, p[0] + data.bucket / 2));
  const x = t => left + (t - start) / (end - start) * (right - left);
  const y = v => bottom - v / chart.max * (bottom - top);
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, tabindex: 0, role: "img", "aria-label": chart.name });

  for (let v = 0; v <= chart.max + 1e-9; v += chart.step) {
    svg("line", { x1: left, x2: right, y1: y(v), y2: y(v), class: v ? "grid" : "axis" }, root);
    svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, root).textContent =
      v.toLocaleString(LOCALE);
  }
  for (const [t, label] of timeTicks(start, end, W < 500 ? 4 : 7)) {
    const px = x(t);
    const anchor = px > right - 30 ? "end" : px < left + 20 ? "start" : "middle";
    svg("text", { x: px, y: H - 6, "text-anchor": anchor }, root).textContent = label;
  }
  for (const o of data.outages) {
    const a = x(Math.max(start, o.start)), b = x(Math.min(end, o.end ?? end));
    svg("rect", { x: a, y: top, width: Math.max(2, b - a), height: bottom - top, class: "band" }, root);
  }
  if (chart.limit) {
    const ly = y(chart.limit.value);
    svg("line", { x1: left, x2: right, y1: ly, y2: ly, class: "limit" }, root);
    svg("text", { x: right, y: ly - 6, "text-anchor": "end" }, root).textContent = chart.limit.text;
  }

  // Split where the monitor was off, instead of drawing a line across the gap.
  const runs = [];
  points.forEach((p, i) => {
    if (!i || p[0] - points[i - 1][0] > data.bucket * 1.5) runs.push([]);
    runs.at(-1).push(p);
  });
  for (const s of chart.series) {
    for (const run of runs) {
      const line = run.map(p => `${x(middle(p)).toFixed(1)} ${y(p[s.column]).toFixed(1)}`).join("L");
      if (run.length === 1) {
        svg("circle", { cx: x(middle(run[0])), cy: y(run[0][s.column]), r: 2, class: `dot ${s.key}` }, root);
        continue;
      }
      if (chart.area) {
        svg("path", { d: `M${x(middle(run[0]))} ${bottom}L${line}L${x(middle(run.at(-1)))} ${bottom}Z`, class: "area" }, root);
      }
      svg("path", { d: `M${line}`, class: `line ${s.key}` }, root);
    }
  }

  const hover = svg("g", { visibility: "hidden" }, root);
  const cross = svg("line", { y1: top, y2: bottom, class: "cross" }, hover);
  const dots = chart.series.map(s => svg("circle", { r: 4, class: `dot ${s.key}` }, hover));
  const tip = html("div", "tip");
  tip.hidden = true;
  let selected = points.length - 1;

  function show(index) {
    selected = Math.max(0, Math.min(points.length - 1, index));
    const p = points[selected], px = x(middle(p));
    cross.setAttribute("x1", px);
    cross.setAttribute("x2", px);
    tip.replaceChildren(html("div", "when", pointTime(p)));
    box.shown = p[0];
    chart.series.forEach((s, i) => {
      dots[i].setAttribute("cx", px);
      dots[i].setAttribute("cy", y(p[s.column]));
      const row = html("div");
      row.append(html("i", `key ${s.key}`), html("b", "", num(p[s.column], chart.digits) + chart.unit),
        html("span", "name", s.name));
      tip.append(row);
    });
    if (chart.limit) tip.append(html("div", "name", chart.limit.text));
    hover.setAttribute("visibility", "visible");
    tip.hidden = false;
    tip.style.left = `${px + 12 + tip.offsetWidth > W ? Math.max(0, px - 12 - tip.offsetWidth) : px + 12}px`;
  }
  function hide() {
    box.shown = null;
    hover.setAttribute("visibility", "hidden");
    tip.hidden = true;
  }
  const point = event => {
    const px = event.clientX - root.getBoundingClientRect().left;
    let best = 0, distance = Infinity;
    points.forEach((p, i) => {
      const d = Math.abs(x(middle(p)) - px);
      if (d < distance) { best = i; distance = d; }
    });
    show(best);
  };
  root.addEventListener("pointermove", point);
  root.addEventListener("pointerdown", point);
  root.addEventListener("pointerleave", hide);
  root.addEventListener("focus", () => { if (root.matches(":focus-visible")) show(selected); });
  root.addEventListener("blur", hide);
  root.addEventListener("keydown", event => {
    const move = { ArrowLeft: -1, ArrowRight: 1, PageUp: -20, PageDown: 20 }[event.key];
    if (move) { event.preventDefault(); show(selected + move); announce([...tip.children].map(e => [...e.childNodes].map(n => n.textContent).join(" ").trim()).join(", ")); }
    else if (event.key === "Escape") hide();
  });
  // A refresh must not take away the focus, or the values someone is reading.
  const shown = box.shown, focused = box.contains(document.activeElement);
  box.replaceChildren(root, tip);
  if (focused) root.focus({ preventScroll: true });
  if (shown != null) {
    const index = points.findIndex(p => p[0] >= shown);
    show(index < 0 ? points.length - 1 : index);
  }
}

/* ---------- start ---------- */

document.documentElement.lang = LANG;
document.querySelectorAll("[data-t]").forEach(e => { e.textContent = T[e.dataset.t]; });
set("demo", T.demo);

const picker = $("lang");
picker.setAttribute("aria-label", T.language);
picker.append(new Option(`🌐 ${T.automatic}`, ""));
for (const [code, text] of Object.entries(TEXT)) picker.append(new Option(text.lang, code));
picker.value = chosen ? base(chosen) : "";
picker.addEventListener("change", () => {
  saved.lang = picker.value;
  params.delete("lang");
  if (picker.value && saved.lang !== picker.value) params.set("lang", picker.value); // storage is off
  const query = params.toString();
  location.href = location.pathname + (query ? `?${query}` : "");
});

const buttons = [...document.querySelectorAll("[data-range]")];
function mark() {
  buttons.forEach(b => b.setAttribute("aria-pressed", b.dataset.range === range));
}
buttons.forEach(b => {
  b.textContent = T[b.dataset.range];
  b.addEventListener("click", () => {
    range = b.dataset.range;
    params.set("range", range);
    history.replaceState(null, "", `?${params}`);
    mark();
    $("history").classList.add("loading");
    refreshHistory();
  });
});
$("data").addEventListener("toggle", () => { if ($("data").open) showTable(); });
let resize, width = innerWidth;
addEventListener("resize", () => {
  if (innerWidth === width) return; // only the address bar of a phone browser
  width = innerWidth;
  clearTimeout(resize);
  resize = setTimeout(drawCharts, 100);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  refreshStatus();
  if (due) refreshHistory();
});
mark();
refreshStatus();
refreshHistory();
