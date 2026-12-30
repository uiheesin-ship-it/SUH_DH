"use strict";
// 시장 폭 탐색기 화면. 세는 일은 app/width.py 가 끝내 두었고, 여기서는 고른
// 기간·단위로 잘라 그리기만 한다. 화면에서 만드는 값은 10일 평균과 누적합뿐이다.

const $ = (sel) => document.querySelector(sel);
const STATIC = !!window.SUH_DH_STATIC;

const css = getComputedStyle(document.documentElement);
const C = Object.fromEntries(["blue", "orange", "aqua", "red", "index"].map(
  (k) => [k, css.getPropertyValue(`--c-${k}`).trim()]));

const WINDOWS = [[20, C.blue], [50, C.orange], [120, C.aqua]];
// 칸 높이(px). 지수의 오르내림이 납작해지지 않게 지수 칸을 크게 잡고, 차트 하나가 한
// 화면에 들어오도록 종목 수 칸과 overlap 만큼 겹친다.
const PHONE = matchMedia("(max-width: 560px)").matches;
const BIG = PHONE ? { index: 180, main: 240, overlap: 50 } : { index: 310, main: 360, overlap: 90 };
const SMALL = PHONE ? { index: 150, main: 180, overlap: 40 } : { index: 220, main: 230, overlap: 60 };
let DATA = null;
const VIEW = { "ma-kind": "sma", range: "504", unit: "count", "ma-line": "all", nasdaq: "ndq" };

const int = (v) => (has(v) ? Math.round(v).toLocaleString("en-US") : "—");
const signed = (v) => (has(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${int(Math.abs(v))}` : "—");
const pct = (v, d = 0) => (has(v) ? `${v.toFixed(d)}%` : "—");
const signedPct = (v, d = 1) => (has(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}%` : "—");
const share = (a, n) => (has(a) && n ? (a / n) * 100 : null);
const level = (v) => (has(v) ? v.toLocaleString("en-US", { maximumFractionDigits: v < 1000 ? 2 : 0 }) : "—");

// ---------------------------------------------------------------- 요약
function tile(label, value, unit, sub, meter) {
  const t = el("div", { class: "tile" });
  t.append(el("div", { class: "tile-label" }, label));
  const v = el("div", { class: "tile-value" }, value);
  if (unit) v.append(el("span", {}, unit));
  t.append(v);
  if (has(meter)) {
    const m = el("div", { class: "meter", role: "img", "aria-label": `${meter.toFixed(0)}%` });
    const fill = el("i");
    fill.style.width = `${meter}%`;
    m.append(fill);
    t.append(m);
  }
  t.append(el("div", { class: "tile-sub" }, sub));
  return t;
}

function maTile(key) {
  const u = DATA.universes[key];
  const now = last(u.a50), before = u.a50[u.a50.length - 6];
  const p = share(now, last(u.n50));
  const moved = has(now) && has(before) ? ` · 5일 전보다 ${signed(now - before)}` : "";
  return tile(`${u.label} 50일선 위`, int(now), "종목",
    `${int(last(u.n50))}종목 중 ${pct(p)}${moved}`, p);
}

function renderTiles() {
  const all = DATA.universes.all;
  const adv = last(all.adv), dec = last(all.dec), unch = last(all.unch);
  const p = share(adv, adv + dec + unch);
  const box = $("#tiles");
  box.textContent = "";
  box.append(
    tile("상승 종목 (전체 상장)", int(adv), "종목",
      `하락 ${int(dec)} · 보합 ${int(unch)} · 상승 비율 ${pct(p)}`, p),
    maTile("spx"), maTile(VIEW.nasdaq),
    tile("52주 신고가 / 신저가", `${int(last(all.nh))} / ${int(last(all.nl))}`, "",
      `신고가 − 신저가 ${signed(last(all.nh) - last(all.nl))}종목`));
}

// ---------------------------------------------------------- 지수 이평 표
// 색만으로 구분하지 않도록 위·아래를 막대 방향으로도 보여 준다.
function strip(bits) {
  const w = 120, h = 14, step = w / bits.length;
  const root = svg("svg", { class: "strip", viewBox: `0 0 ${w} ${h}`, "aria-hidden": "true" });
  [...bits].forEach((b, i) => root.append(svg("rect", {
    x: (i * step).toFixed(2), width: (step + 0.05).toFixed(2), height: 6,
    y: b === "1" ? 0 : 8, class: b === "1" ? "up" : "down" })));
  return root;
}

function renderIndices() {
  const kind = VIEW["ma-kind"];
  const table = $("#idx");
  table.textContent = "";
  const windows = ["9", "21", "50", "120"];
  const head = el("tr");
  head.append(el("th", { scope: "col" }, "지수"), el("th", { scope: "col", class: "num" }, "종가"));
  windows.forEach((w) => head.append(el("th", { scope: "col" }, `${w}일선`)));
  const thead = el("thead"); thead.append(head); table.append(thead);

  const body = el("tbody");
  for (const idx of DATA.indices) {
    const tr = el("tr");
    tr.append(el("th", { scope: "row" }, idx.label));
    if (!idx.state) {
      tr.append(el("td", { colspan: windows.length + 1, class: "na" }, "기준일 값을 받지 못했습니다"));
      body.append(tr); continue;
    }
    const px = el("td", { class: "num" });
    px.append(el("b", {}, level(idx.state.close)),
      el("small", { class: idx.state.change > 0 ? "up" : idx.state.change < 0 ? "down" : "" },
        signedPct(idx.state.change, 2)));
    tr.append(px);
    for (const w of windows) {
      const m = idx.state.ma[kind][w];
      const td = el("td");
      if (!m) { td.append(el("span", { class: "na" }, "—")); tr.append(td); continue; }
      const line = el("div", { class: `side ${m.above ? "up" : "down"}` });
      line.append(el("b", {}, m.above ? "▲ 위" : "▼ 아래"), el("span", {}, signedPct(m.gap)));
      td.append(line, el("small", {}, `${m.streak}일째${m.streak_open ? " 이상" : ""}`), strip(m.strip));
      td.title = `${w}일선 ${level(m.value)}`;
      tr.append(td);
    }
    body.append(tr);
  }
  table.append(body);
}

// ---------------------------------------------------------------- 차트
function slice() {
  const n = DATA.dates.length, len = +VIEW.range || n;
  const from = Math.max(0, n - len);
  return { from, cut: (arr) => arr.slice(from), dates: DATA.dates.slice(from) };
}

// 잘라내기 전 전체에서 구해야 구간 첫머리에도 평균이 있다.
function average(arr, w) {
  return arr.map((_, i) => {
    const win = arr.slice(Math.max(0, i - w + 1), i + 1);
    return win.length === w && win.every(has) ? win.reduce((a, b) => a + b, 0) / w : null;
  });
}

function indexPanel(symbol, s, size = BIG) {
  const idx = DATA.indices.find((i) => i.symbol === symbol);
  return { label: idx.label, values: s.cut(idx.close),
    panel: { name: idx.label, height: size.index, right: true, format: (v) => v.toLocaleString("en-US"),
      series: [{ kind: "line", color: C.index, values: s.cut(idx.close) }] } };
}

function renderAdvancers(s) {
  const u = DATA.universes.all, asPct = VIEW.unit === "pct";
  const total = u.adv.map((a, i) => (has(a) ? a + u.dec[i] + u.unch[i] : null));
  const rate = u.adv.map((a, i) => share(a, total[i]));
  const full = asPct ? rate : u.adv;
  const daily = s.cut(full), avg = s.cut(average(full, 10));
  const idx = indexPanel("^GSPC", s, SMALL);
  const f = asPct ? (v) => pct(v, 1) : int;
  $("#adv-sub").textContent = `전체 상장 ${int(last(total))}종목`;
  drawChart($("#chart-adv"), {
    title: asPct ? "그날 오른 종목의 비율" : "그날 오른 종목 수", dates: s.dates,
    panels: [idx.panel, {
      name: asPct ? "상승 비율" : "상승 종목 수", height: SMALL.main, overlap: SMALL.overlap, zero: true, max: asPct ? 100 : null,
      format: asPct ? (v) => `${v}%` : int,
      ref: asPct ? { value: 50, label: "절반 50%" } : null,
      series: [{ kind: "bar", color: C.blue, faint: true, values: daily },
               { kind: "line", color: C.orange, values: avg }] }],
    tip: (i) => [
      { name: "상승", color: C.blue, kind: "bar", faint: true, text: `${int(u.adv[s.from + i])} (${pct(rate[s.from + i])})` },
      { name: "10일 평균", color: C.orange, text: f(avg[i]) },
      { name: "하락", text: int(u.dec[s.from + i]) },
      { name: idx.label, color: C.index, text: level(idx.values[i]) }],
  });
}

function renderAbove(host, key, symbol, s) {
  const u = DATA.universes[key], asPct = VIEW.unit === "pct";
  const idx = indexPanel(symbol, s);
  const shown = WINDOWS.filter(([w]) => VIEW["ma-line"] === "all" || VIEW["ma-line"] === String(w));
  const rate = Object.fromEntries(WINDOWS.map(([w]) => [w, s.cut(u[`a${w}`].map((a, i) => share(a, u[`n${w}`][i])))]));
  const count = Object.fromEntries(WINDOWS.map(([w]) => [w, s.cut(u[`a${w}`])]));
  drawChart(host, {
    title: `${u.label} (${int(last(u.n20))}종목)`, dates: s.dates,
    panels: [idx.panel, {
      name: asPct ? "이평선 위 비율" : "이평선 위 종목 수", height: BIG.main, overlap: BIG.overlap, zero: true, max: asPct ? 100 : null,
      format: asPct ? (v) => `${v}%` : int,
      ref: asPct ? { value: 50, label: "절반 50%" } : null,
      series: shown.map(([w, color]) => ({ kind: "line", color, values: (asPct ? rate : count)[w] })) }],
    tip: (i) => [
      ...shown.map(([w, color]) => ({ name: `${w}일선 위`, color,
        text: has(count[w][i]) ? `${int(count[w][i])} (${pct(rate[w][i])})` : "—" })),
      { name: idx.label, color: C.index, text: level(idx.values[i]) }],
  });
}

function renderAdLine(s) {
  const u = DATA.universes.all, idx = indexPanel("^GSPC", s);
  const net = s.cut(u.adv.map((a, i) => (has(a) ? a - u.dec[i] : null)));
  let sum = 0;
  // 수준은 의미가 없고 방향만 본다. 그래서 고른 기간의 첫날을 0 으로 둔다.
  const line = net.map((v, i) => (i === 0 ? 0 : has(v) ? (sum += v) : null));
  drawChart($("#chart-ad"), {
    title: "누적 A/D 선", dates: s.dates,
    panels: [idx.panel, { name: "기간 첫날 = 0", height: BIG.main, overlap: BIG.overlap, zero: true, format: int,
      series: [{ kind: "line", color: C.blue, values: line }] }],
    tip: (i) => [
      { name: "누적", color: C.blue, text: signed(line[i]) },
      { name: "그날 상승 − 하락", text: signed(net[i]) },
      { name: idx.label, color: C.index, text: level(idx.values[i]) }],
  });
}

function renderHighLow(s) {
  const u = DATA.universes.all, idx = indexPanel("^GSPC", s);
  const nh = s.cut(u.nh), nl = s.cut(u.nl);
  drawChart($("#chart-hl"), {
    title: "52주 신고가 · 신저가 종목 수", dates: s.dates,
    panels: [idx.panel, { name: "신고가(위) · 신저가(아래)", height: BIG.main, overlap: BIG.overlap, zero: true,
      format: (v) => int(Math.abs(v)),
      series: [{ kind: "bar", color: C.blue, values: nh },
               { kind: "bar", color: C.red, values: nl.map((v) => (has(v) ? -v : null)) }] }],
    tip: (i) => [
      { name: "신고가", color: C.blue, kind: "bar", text: int(nh[i]) },
      { name: "신저가", color: C.red, kind: "bar", text: int(nl[i]) },
      { name: idx.label, color: C.index, text: level(idx.values[i]) }],
  });
}

function renderCharts() {
  const s = slice();
  renderAdvancers(s);
  renderAbove($("#chart-spx"), "spx", "^GSPC", s);
  renderAbove($("#chart-ndq"), VIEW.nasdaq, VIEW.nasdaq === "ndx" ? "^NDX" : "^IXIC", s);
  renderAdLine(s);
  renderHighLow(s);
}

function renderRaw() {
  const { all, spx } = DATA.universes, nq = DATA.universes[VIEW.nasdaq];
  const cols = [["상승", all.adv], ["하락", all.dec], ["신고가", all.nh], ["신저가", all.nl],
    ...WINDOWS.map(([w]) => [`S&P ${w}일선 위`, spx[`a${w}`]]),
    ...WINDOWS.map(([w]) => [`${VIEW.nasdaq === "ndx" ? "나스닥100" : "나스닥"} ${w}일선 위`, nq[`a${w}`]])];
  const table = $("#raw");
  table.textContent = "";
  const head = el("tr");
  head.append(el("th", { scope: "col" }, "날짜"));
  cols.forEach(([name]) => head.append(el("th", { scope: "col", class: "num" }, name)));
  const thead = el("thead"); thead.append(head);
  const body = el("tbody");
  for (let i = DATA.dates.length - 1; i >= Math.max(0, DATA.dates.length - 30); i--) {
    const tr = el("tr");
    tr.append(el("th", { scope: "row" }, DATA.dates[i]));
    cols.forEach(([, v]) => tr.append(el("td", { class: "num" }, int(v[i]))));
    body.append(tr);
  }
  table.append(thead, body);
}

// ---------------------------------------------------------------- 조작
const REDRAW = { "ma-kind": [renderIndices], range: [renderCharts], unit: [renderCharts], "ma-line": [renderCharts],
                 nasdaq: [renderTiles, renderCharts, renderRaw] };

function paintSegs() {
  for (const [id, value] of Object.entries(VIEW)) {
    document.querySelectorAll(`#${id} button`).forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.v === value)));
  }
}

for (const id of Object.keys(VIEW)) {
  $(`#${id}`).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || !DATA) return;
    VIEW[id] = b.dataset.v;
    paintSegs();
    REDRAW[id].forEach((f) => f());
  });
}

function showError(message) {
  $("#error").textContent = message;
  $("#error").hidden = false;
  $("#status").textContent = "";
}

async function load() {
  $("#status").textContent = "불러오는 중…";
  $("#error").hidden = true;
  let raw;
  try {
    const res = STATIC ? await SUHData.fetch("width.json", true)
                       : await fetch("/api/width", { cache: "no-store" });
    if (res.status === 404) throw new Error("아직 수집된 데이터가 없습니다.");
    raw = await res.json();
    if (!res.ok || raw.error) throw new Error(raw.error || `서버 응답 ${res.status}`);
  } catch (e) {
    showError(`시장 폭 데이터를 불러오지 못했습니다. ${e.message}`);
    return;
  }
  DATA = raw;
  $("#body").hidden = false;
  $("#footer").hidden = false;
  $("#demo-badge").hidden = !raw.demo;
  $("#status").textContent = `기준일 ${raw.asof} · 갱신 ${new Date(raw.updated).toLocaleString("ko-KR",
    { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}`;
  paintSegs();
  renderTiles(); renderIndices(); renderCharts(); renderRaw();
}

$("#refresh-btn").addEventListener("click", load);
load();
