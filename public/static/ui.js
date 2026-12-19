/* QA SKILLS UI behaviour. Every page works without this file: it only adds sorting, filtering, mode switches,
   tooltips, the theme switch and two SVG charts. No dependencies, no network. */
(() => {
  const d = document, root = d.documentElement;
  const $ = (s, r = d) => r.querySelector(s), $$ = (s, r = d) => [...r.querySelectorAll(s)];
  root.classList.add("js");
  const fmt = new Intl.NumberFormat("uk-UA", { maximumFractionDigits: 1 });
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs = {}, parent) => {
    const n = d.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  };

  /* theme: the choice is stored; without one the OS preference decides (CSS light-dark) */
  const themeBtn = $("#theme");
  const current = () => root.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  const paintTheme = () => { if (themeBtn) themeBtn.textContent = current() === "dark" ? "Світла тема" : "Темна тема"; };
  paintTheme();
  themeBtn?.addEventListener("click", () => {
    const next = current() === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch (e) { /* private mode: the choice just is not kept */ }
    paintTheme();
  });

  /* mobile menu */
  const side = $("#side"), menu = $("#menu");
  menu?.addEventListener("click", () => {
    const open = side.toggleAttribute("data-open");
    menu.setAttribute("aria-expanded", String(open));
  });

  /* tooltip: shows what the row already says plus the denominator; never the only place for information */
  const tip = Object.assign(d.createElement("div"), { id: "tip", role: "tooltip" });
  d.body.appendChild(tip);
  const showTip = (target) => {
    const text = target.dataset.tip;
    if (!text) return;
    tip.textContent = text;
    const r = target.getBoundingClientRect();
    tip.dataset.show = "";
    const w = tip.offsetWidth;
    tip.style.left = `${Math.max(8, Math.min(innerWidth - w - 8, r.left + r.width / 2 - w / 2))}px`;
    tip.style.top = `${r.top - tip.offsetHeight - 8 < 8 ? r.bottom + 8 : r.top - tip.offsetHeight - 8}px`;
  };
  const hideTip = () => delete tip.dataset.show;
  d.addEventListener("pointerover", (e) => { const t = e.target.closest("[data-tip]"); t ? showTip(t) : hideTip(); });
  d.addEventListener("focusin", (e) => { const t = e.target.closest("[data-tip]"); t ? showTip(t) : hideTip(); });
  d.addEventListener("focusout", hideTip);
  d.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });

  /* bar charts: count / share switch */
  $$("[data-barbox]").forEach((box) => {
    const bars = $(".bars", box);
    $$("[data-set-mode]", box).forEach((b) => b.addEventListener("click", () => {
      bars.dataset.mode = b.dataset.setMode;
      $$("[data-set-mode]", box).forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    }));
  });

  /* sortable tables */
  const num = (s) => { const v = parseFloat(String(s).replace(/\s| /g, "").replace(",", ".").replace(/[^\d.\-]/g, "")); return Number.isNaN(v) ? null : v; };
  $$("table.sortable").forEach((table) => {
    const heads = $$("thead th", table);
    heads.forEach((th, i) => {
      if (th.dataset.nosort !== undefined) return;
      const b = d.createElement("button");
      b.type = "button";
      b.textContent = th.textContent;
      th.textContent = "";
      th.appendChild(b);
      b.addEventListener("click", () => {
        const dir = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
        heads.forEach((h) => h.removeAttribute("aria-sort"));
        th.setAttribute("aria-sort", dir);
        const body = $("tbody", table);
        const cell = (tr) => { const c = tr.children[i]; return c.dataset.v ?? c.textContent.trim(); };
        const rows = [...body.rows].sort((a, c) => {
          const x = cell(a), y = cell(c), nx = num(x), ny = num(y);
          const r = nx !== null && ny !== null ? nx - ny : x.localeCompare(y, "uk");
          return dir === "ascending" ? r : -r;
        });
        rows.forEach((r) => body.appendChild(r));
      });
    });
  });

  /* table filter with a live count for screen readers */
  $$("input[data-filter]").forEach((input) => {
    const table = $("#" + input.dataset.filter), out = $("#" + input.dataset.filter + "-count");
    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      let shown = 0;
      $$("tbody tr", table).forEach((tr) => {
        const on = !q || tr.textContent.toLowerCase().includes(q);
        tr.hidden = !on;
        shown += on;
      });
      if (out) out.textContent = `Показано ${shown}`;
    });
  });

  /* compare skills by level: chips pick up to four skills, the bars are redrawn from the embedded numbers */
  const cmp = $("#cmp");
  if (cmp) {
    const data = JSON.parse($("#cmp-data").textContent);
    const out = $("#cmp-out"), chips = $$("button[data-skill]", cmp);
    const draw = () => {
      const picked = chips.filter((c) => c.getAttribute("aria-pressed") === "true").map((c) => c.dataset.skill);
      out.replaceChildren();
      if (!picked.length) { out.append(Object.assign(d.createElement("p"), { className: "empty", textContent: "Оберіть хоча б одну навичку." })); return; }
      for (const name of picked) {
        const h = Object.assign(d.createElement("h3"), { textContent: name });
        const ol = Object.assign(d.createElement("ol"), { className: "bars" });
        ol.dataset.mode = "pct";
        data.levels.forEach(([lv, n], k) => {
          const v = data.skills[name][k], li = d.createElement("li");
          li.dataset.tip = `${name}, ${lv}: ${fmt.format(v)}% із ${n} груп`;
          li.innerHTML = `<span class="lbl"></span><span class="trk" aria-hidden="true"><i></i></span><span class="val"><b class="vp"></b></span>`;
          $(".lbl", li).textContent = `${lv} (n=${n})`;
          $("i", li).style.setProperty("--wp", Math.max(v, 0));
          $(".vp", li).textContent = `${fmt.format(v)}%`;
          ol.appendChild(li);
        });
        out.append(h, ol);
      }
    };
    chips.forEach((c) => c.addEventListener("click", () => {
      const on = c.getAttribute("aria-pressed") === "true";
      if (!on && chips.filter((x) => x.getAttribute("aria-pressed") === "true").length >= 4) return;
      c.setAttribute("aria-pressed", String(!on));
      draw();
    }));
    draw();
  }

  /* scatter: views against applications, one point per listing; shape and legend, not colour alone */
  const sc = $("#scatter");
  if (sc) {
    const pts = JSON.parse($("#scatter-data").textContent);
    const W = 680, H = 380, m = { l: 52, r: 14, t: 12, b: 44 };
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": $("#scatter-label").textContent });
    sc.appendChild(svg);
    const cats = [...new Set(pts.map((p) => p.cat))];
    const shapes = ["circle", "square", "diamond", "triangle"];
    const hidden = new Set();
    const lg = (v) => Math.log10(v + 1);
    const mx = lg(Math.max(...pts.map((p) => p.x), 10)), my = lg(Math.max(...pts.map((p) => p.y), 10));
    const X = (v) => m.l + (lg(v) / mx) * (W - m.l - m.r), Y = (v) => H - m.b - (lg(v) / my) * (H - m.t - m.b);
    for (const t of [0, 1, 10, 100, 1000, 10000]) {
      if (lg(t) <= mx) { el("line", { x1: X(t), x2: X(t), y1: m.t, y2: H - m.b, class: "grid-l" }, svg); el("text", { x: X(t), y: H - m.b + 16, "text-anchor": "middle" }, svg).textContent = fmt.format(t); }
      if (lg(t) <= my) { el("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), class: "grid-l" }, svg); el("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" }, svg).textContent = fmt.format(t); }
    }
    el("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, class: "axis" }, svg);
    el("line", { x1: m.l, x2: m.l, y1: m.t, y2: H - m.b, class: "axis" }, svg);
    el("text", { x: (m.l + W - m.r) / 2, y: H - 6, "text-anchor": "middle" }, svg).textContent = "Перегляди (логарифмічна шкала)";
    el("text", { x: 14, y: H / 2, "text-anchor": "middle", transform: `rotate(-90 14 ${H / 2})` }, svg).textContent = "Відгуки за 30 днів (лог.)";
    const mark = (shape, cx, cy, a, parent) => {
      const r = 6;
      if (shape === "square") return el("rect", { x: cx - r, y: cy - r, width: 2 * r, height: 2 * r, ...a }, parent);
      if (shape === "diamond") return el("polygon", { points: `${cx},${cy - r - 1} ${cx + r + 1},${cy} ${cx},${cy + r + 1} ${cx - r - 1},${cy}`, ...a }, parent);
      if (shape === "triangle") return el("polygon", { points: `${cx},${cy - r - 1} ${cx + r + 1},${cy + r} ${cx - r - 1},${cy + r}`, ...a }, parent);
      return el("circle", { cx, cy, r: r, ...a }, parent);
    };
    const fills = ["var(--acc)", "var(--hot)", "var(--warn)", "var(--ok)"];
    const layer = el("g", {}, svg);
    const nodes = pts.map((p) => {
      const k = cats.indexOf(p.cat) % 4;
      const n = mark(shapes[k], X(p.x), Y(p.y), { class: "pt", fill: fills[k], tabindex: 0, role: "img",
        "aria-label": `${p.t}, ${p.c}: ${p.x} переглядів, ${p.y} відгуків`, "data-tip": `${p.t} · ${p.c}: ${p.x} переглядів, ${p.y} відгуків` }, layer);
      n.dataset.cat = p.cat;
      return n;
    });
    const legend = $("#scatter-legend");
    cats.forEach((cat, k) => {
      const b = d.createElement("button");
      b.type = "button";
      b.setAttribute("aria-pressed", "true");
      const s = el("svg", { viewBox: "0 0 14 14", "aria-hidden": "true" });
      mark(shapes[k % 4], 7, 7, { fill: fills[k % 4] }, s);
      b.append(s, `${cat} (${pts.filter((p) => p.cat === cat).length})`);
      b.addEventListener("click", () => {
        const off = !hidden.has(cat);
        off ? hidden.add(cat) : hidden.delete(cat);
        b.setAttribute("aria-pressed", String(!off));
        nodes.forEach((n) => { if (n.dataset.cat === cat) n.style.display = off ? "none" : ""; });
      });
      legend.appendChild(b);
    });
  }

  /* timeline: new and active listings per day; needs two days of history to say anything */
  const tl = $("#timeline");
  if (tl) {
    const data = JSON.parse($("#timeline-data").textContent);
    if (data.days.length < 2) {
      tl.append(Object.assign(d.createElement("p"), { className: "empty",
        textContent: `Історії ${data.days.length} ${data.days.length === 1 ? "день" : "днів"}: лінія тренду з'явиться, коли збір накопичить щонайменше два дні.` }));
    } else {
      const W = 680, H = 260, m = { l: 44, r: 14, t: 12, b: 34 };
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": $("#timeline-label").textContent });
      tl.appendChild(svg);
      const top = Math.max(...data.active, ...data.first, 1);
      const X = (i) => m.l + (i / (data.days.length - 1)) * (W - m.l - m.r), Y = (v) => H - m.b - (v / top) * (H - m.t - m.b);
      for (let k = 0; k <= 4; k++) {
        const v = Math.round((top * k) / 4);
        el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), class: "grid-l" }, svg);
        el("text", { x: m.l - 8, y: Y(v) + 4, "text-anchor": "end" }, svg).textContent = fmt.format(v);
      }
      const every = Math.ceil(data.days.length / 8);
      data.days.forEach((day, i) => { if (i % every === 0) el("text", { x: X(i), y: H - 10, "text-anchor": "middle" }, svg).textContent = day.slice(5); });
      const series = [["active", "Активні", "var(--acc)", ""], ["first", "Нові за день", "var(--hot)", "5 4"]];
      for (const [key, name, color, dash] of series) {
        el("polyline", { points: data[key].map((v, i) => `${X(i)},${Y(v)}`).join(" "), fill: "none", stroke: color, "stroke-width": 2.5, "stroke-dasharray": dash }, svg);
        data[key].forEach((v, i) => el("circle", { cx: X(i), cy: Y(v), r: 4.5, fill: color, class: "pt", tabindex: 0, role: "img",
          "aria-label": `${name}, ${data.days[i]}: ${v}`, "data-tip": `${name}, ${data.days[i]}: ${v}` }, svg));
      }
    }
  }
})();
