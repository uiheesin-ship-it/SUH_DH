"use strict";
// 날짜축을 공유하는 SVG 차트. 단위가 다른 값은 위아래 칸(panel)으로 나누고, 십자선이
// 모든 칸을 한 번에 지난다. 칸이 납작하면 오르내림이 안 보여서, overlap 을 주면 아래
// 칸이 위 칸으로 그만큼 올라와 겹친다. 이때 눈금이 섞이지 않게 위 칸은 right 로 눈금을
// 오른쪽에 둔다. 겹친 곳에서 두 선이 만나는 점에는 의미가 없다.
//
// drawChart(host, {
//   title, dates,
//   panels: [{ name, height, overlap, right, zero, max, format, ref: {value,label},
//              series: [{ name, color, kind: "line"|"bar", values, faint }] }],
//   tip: (i) => [{ name, color, text }],
// })

const NS = "http://www.w3.org/2000/svg";
const PAD = { left: 64, right: 14, axisRight: 58, top: 8, bottom: 22, gap: 26 };

function el(tag, attrs = {}, text) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

const last = (arr) => arr[arr.length - 1];
const has = (v) => v !== null && v !== undefined && Number.isFinite(v);

// 1·2·2.5·5 계열의 깔끔한 눈금.
function niceTicks(lo, hi, want) {
  const raw = (hi - lo) / want;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw * 0.999);
  const out = [];
  for (let t = Math.ceil(lo / step - 1e-9) * step; t <= hi + step * 1e-6; t += step) {
    out.push(Math.abs(t) < step * 1e-6 ? 0 : t);
  }
  return out;
}

function panelDomain(p) {
  const vals = p.series.flatMap((s) => s.values.filter(has));
  if (!vals.length) return null;
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (p.zero) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
  if (has(p.max)) hi = p.max;
  if (lo === hi) { lo -= 1; hi += 1; }
  const pad = (hi - lo) * 0.06;
  return [p.zero && lo === 0 ? 0 : lo - pad, has(p.max) ? hi : hi + pad];
}

// 달이 바뀌는 첫 거래일에 눈금. 자리가 좁으면 달력에 맞춰 건너뛴다(1·4·7·10월처럼).
// 순서대로 몇 개씩 건너뛰면 1월이 빠져 연도가 한 번도 안 나올 수 있다.
function monthTicks(dates, room) {
  const firsts = [];
  dates.forEach((d, i) => { if (i && d.slice(0, 7) !== dates[i - 1].slice(0, 7)) firsts.push(i); });
  const fit = Math.max(1, Math.floor(room / 52));
  const every = [1, 2, 3, 6, 12].find((m) => firsts.length / m <= fit) || 12;
  return firsts.filter((i) => (+dates[i].slice(5, 7) - 1) % every === 0);
}

function drawChart(host, cfg) {
  host._cfg = cfg;
  if (!host._watch) {
    host._watch = new ResizeObserver(() => {
      if (host._cfg && Math.abs(host.clientWidth - host._w) > 1) drawChart(host, host._cfg);
    });
    host._watch.observe(host);
  }
  host._w = host.clientWidth;
  host.textContent = "";

  const { dates, panels } = cfg;
  const n = dates.length;
  const style = getComputedStyle(host);
  const width = host.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  const plotW = width - PAD.left - (panels.some((p) => p.right) ? PAD.axisRight : PAD.right);

  // 제목 + 범례(마지막 값을 같이 적어 색만으로 구분하지 않게 한다)
  const head = el("div", { class: "chart-head" });
  head.append(el("h3", {}, cfg.title));
  const legend = el("ul", { class: "legend" });
  for (const row of cfg.tip(n - 1)) {
    const li = el("li");
    if (row.color) li.append(key(row));
    li.append(el("span", {}, row.name), el("b", {}, row.text));
    legend.append(li);
  }
  head.append(legend);
  host.append(head);

  const start = PAD.top + 18;
  const tops = [];
  let bottom = start - PAD.gap;
  for (const p of panels) {
    tops.push(p.overlap ? bottom - p.overlap : bottom + PAD.gap);
    bottom = last(tops) + p.height;
  }
  const drawn = [];
  const total = bottom + PAD.bottom;
  const root = svg("svg", { width, height: total, viewBox: `0 0 ${width} ${total}`,
    role: "img", tabindex: "0", "aria-label": `${cfg.title}. 좌우 화살표로 날짜를 옮깁니다.` });

  const step = plotW / n;
  const x = (i) => PAD.left + step * (i + 0.5);

  // 해가 바뀌는 자리는 모든 칸을 지나는 옅은 세로선으로 이어 긴 기간에서도 연도를 짚게 한다.
  // 겹친 칸에서 막대가 지수 선을 덮지 않게 눈금선 → 막대 → 선 → 글자 순으로 쌓는다.
  const [yearLines, grid, bars, lines, labels] = Array.from({ length: 5 }, () => svg("g"));
  root.append(yearLines, grid, bars, lines, labels);

  panels.forEach((p, k) => {
    const top = tops[k];
    // 겹치는 칸의 이름은 지수 선에 가리므로 둘 다 맨 위에, 자기 눈금 쪽에 적는다.
    const nameY = (p.overlap ? start : top) - 11;
    labels.append(p.right
      ? svg("text", { x: width, y: nameY, class: "panel-name right-name" }, `${p.name} · 오른쪽 눈금`)
      : svg("text", { x: p.overlap ? 0 : PAD.left, y: nameY, class: "panel-name" }, p.overlap ? `${p.name} · 왼쪽 눈금` : p.name));
    const dom = panelDomain(p);
    if (!dom) {
      labels.append(svg("text", { x: PAD.left + plotW / 2, y: top + p.height / 2, class: "empty" },
        "이 기간에는 값이 없습니다"));
      drawn.push(null); return;
    }
    // 겹친 자리에는 아래 칸의 눈금선만 긋는다.
    const gridEnd = panels[k + 1] && panels[k + 1].overlap ? tops[k + 1] : Infinity;
    const y = (v) => top + p.height - ((v - dom[0]) / (dom[1] - dom[0])) * p.height;
    for (const t of niceTicks(dom[0], dom[1], p.height > 240 ? 6 : 4)) {
      if (y(t) < gridEnd) grid.append(svg("line", { x1: PAD.left, x2: PAD.left + plotW, y1: y(t), y2: y(t),
        class: t === 0 && dom[0] < 0 ? "axis" : "grid" }));
      labels.append(svg("text", { x: p.right ? PAD.left + plotW + 8 : PAD.left - 7, y: y(t) + 4,
        class: p.right ? "ylab right" : "ylab" }, p.format(t)));
    }
    if (p.ref && p.ref.value > dom[0] && p.ref.value < dom[1]) {
      grid.append(svg("line", { x1: PAD.left, x2: PAD.left + plotW, y1: y(p.ref.value),
        y2: y(p.ref.value), class: "ref" }));
      labels.append(svg("text", { x: PAD.left + plotW, y: y(p.ref.value) - 5, class: "ref-lab" }, p.ref.label));
    }
    for (const s of p.series) {
      if (s.kind === "bar") {
        // 하루가 3px 도 안 되면 틈을 두지 않는다. 틈이 픽셀에 걸려 줄무늬로 보인다.
        const w = step > 3 ? Math.min(24, step - (step > 6 ? 2 : 1)) : step + 0.4;
        let d = "";
        s.values.forEach((v, i) => {
          if (has(v) && v !== 0) d += `M${(x(i) - w / 2).toFixed(1)} ${y(0).toFixed(1)}V${y(v).toFixed(1)}h${w.toFixed(1)}V${y(0).toFixed(1)}Z`;
        });
        bars.append(svg("path", { d, fill: s.color, "fill-opacity": s.faint ? 0.38 : 1 }));
      } else {
        let d = "", pen = false;
        s.values.forEach((v, i) => {
          if (!has(v)) { pen = false; return; }
          d += `${pen ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`; pen = true;
        });
        lines.append(svg("path", { d, class: "line", stroke: s.color,
          "stroke-width": step < 1.5 ? 1.5 : 2 }));
      }
    }
    drawn.push(y);
  });

  for (const i of monthTicks(dates, plotW)) {
    const [yy, mm] = dates[i].split("-");
    if (mm === "01") yearLines.append(svg("line", { x1: x(i), x2: x(i), y1: start, y2: bottom, class: "year" }));
    root.append(svg("text", { x: x(i), y: bottom + 16, class: "xlab" },
      mm === "01" ? `${yy}년` : `${+mm}월`));
  }

  // 십자선 + 툴팁
  const cross = svg("g", { class: "cross", visibility: "hidden" });
  const rule = svg("line", { y1: start, y2: bottom });
  cross.append(rule);
  const dots = [];
  panels.forEach((p, k) => p.series.forEach((s) => {
    if (s.kind === "bar" || !drawn[k]) return;
    const c = svg("circle", { r: 4.5, fill: s.color });
    cross.append(c); dots.push([c, s, drawn[k]]);
  }));
  root.append(cross);
  host.append(root);
  const tip = el("div", { class: "tip", hidden: "" });
  host.append(tip);

  let at = n - 1;
  function show(i) {
    at = Math.max(0, Math.min(n - 1, i));
    cross.setAttribute("visibility", "visible");
    rule.setAttribute("x1", x(at)); rule.setAttribute("x2", x(at));
    for (const [c, s, y] of dots) {
      const v = s.values[at];
      c.setAttribute("visibility", has(v) ? "inherit" : "hidden");
      if (has(v)) { c.setAttribute("cx", x(at)); c.setAttribute("cy", y(v)); }
    }
    tip.textContent = "";
    tip.append(el("div", { class: "tip-date" }, dates[at]));
    for (const row of cfg.tip(at)) {
      const line = el("div", { class: "tip-row" });
      line.append(row.color ? key(row) : el("i"), el("b", {}, row.text), el("span", {}, row.name));
      tip.append(line);
    }
    tip.hidden = false;
    // SVG 에는 offsetLeft/offsetTop 이 없어 화면 좌표의 차이로 구한다(테두리 1px 제외).
    const box = root.getBoundingClientRect(), outer = host.getBoundingClientRect();
    const left = box.left - outer.left - host.clientLeft + x(at);
    const flip = left + tip.offsetWidth + 18 > host.clientWidth;
    tip.style.left = `${Math.max(4, flip ? left - tip.offsetWidth - 12 : left + 12)}px`;
    tip.style.top = `${box.top - outer.top - host.clientTop + PAD.top + 14}px`;
  }
  function hide() { cross.setAttribute("visibility", "hidden"); tip.hidden = true; }

  root.addEventListener("pointermove", (e) => {
    show(Math.floor((e.clientX - root.getBoundingClientRect().left - PAD.left) / step));
  });
  root.addEventListener("pointerleave", hide);
  root.addEventListener("focus", () => { if (root.matches(":focus-visible")) show(at); });
  root.addEventListener("blur", hide);
  root.addEventListener("keydown", (e) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (move) { e.preventDefault(); show(at + move); }
  });
}

function key(row) {
  const i = el("i", { class: `key ${row.kind === "bar" ? "box" : ""}` });
  i.style.background = row.color;
  if (row.faint) i.style.opacity = 0.5;
  return i;
}
