/* QA SKILLS UI behaviour. Every page works without this file: links and forms are ordinary ones. With it, pages and
   filters are fetched in place, details open in a side panel, and tables, charts and downloads get feedback.
   No dependencies, no third-party requests. */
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
  const html = (tag, props = {}, ...children) => {
    const n = Object.assign(d.createElement(tag), props);
    n.append(...children);
    return n;
  };
  const DRAWER = /^\/(vacancy\/[^/]+\/[^/]+|skills\/.+|companies\/.+)$/;
  const FILE = /\.(csv|zip|pdf|json|ico|svg|css|js|txt)$/;

  /* ---------- toasts ---------- */
  const toasts = $("#toasts");
  const toast = (text, { label, action, ttl = 4500 } = {}) => {
    const box = html("div", { className: "toast" }, html("span", { textContent: text }));
    if (action) box.append(html("button", { type: "button", textContent: label, onclick: () => { box.remove(); action(); } }));
    toasts.append(box);
    if (ttl) setTimeout(() => box.remove(), ttl);
    return box;
  };

  /* ---------- theme: stored choice, otherwise the OS preference (CSS light-dark) ---------- */
  const themeBtn = $("#theme");
  const current = () => root.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  const bars = $$('meta[name="theme-color"]'), barColors = bars.map((m) => m.content); /* light, dark */
  const paintTheme = () => {
    /* the phone's status bar follows the theme chosen here, not only the system's */
    if (root.dataset.theme) bars.forEach((m) => (m.content = barColors[Number(current() === "dark")]));
    if (themeBtn) themeBtn.textContent = current() === "dark" ? "Світла тема" : "Темна тема";
  };
  paintTheme();
  themeBtn?.addEventListener("click", () => {
    const next = current() === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch (e) { /* private mode: the choice just is not kept */ }
    paintTheme();
  });

  /* ---------- installed on a phone (public/sw.js) ---------- */
  navigator.serviceWorker?.register("/sw.js").catch(() => {}); /* without it the site works, only not offline */
  const offline = () => toast("Немає мережі: показуємо збережені сторінки. Дата даних — під заголовком.");
  if (!navigator.onLine) offline();
  addEventListener("offline", offline);
  /* an app is reopened days later without a reload and has no reload button */
  let hiddenAt = 0;
  d.addEventListener("visibilitychange", () => {
    if (d.hidden) hiddenAt = Date.now();
    else if (matchMedia("(display-mode: standalone)").matches && Date.now() - hiddenAt > 30 * 60000) go(location.href, { push: false, stay: true });
  });

  /* ---------- mobile menu ---------- */
  const side = $("#side"), menu = $("#menu");
  const closeMenu = () => { side?.removeAttribute("data-open"); menu?.setAttribute("aria-expanded", "false"); };
  menu?.addEventListener("click", () => menu.setAttribute("aria-expanded", String(side.toggleAttribute("data-open"))));

  /* ---------- tooltip: repeats what the row says plus the denominator; never the only place for information ---------- */
  const tip = html("div", { id: "tip" });
  tip.setAttribute("role", "tooltip");
  d.body.appendChild(tip);
  const hideTip = () => delete tip.dataset.show;
  const showTip = (target) => {
    const text = target.dataset.tip;
    if (!text) return;
    (target.closest("dialog") || d.body).appendChild(tip);
    tip.textContent = text;
    const r = target.getBoundingClientRect();
    tip.dataset.show = "";
    const w = tip.offsetWidth;
    tip.style.left = `${Math.max(8, Math.min(innerWidth - w - 8, r.left + r.width / 2 - w / 2))}px`;
    tip.style.top = `${r.top - tip.offsetHeight - 8 < 8 ? r.bottom + 8 : r.top - tip.offsetHeight - 8}px`;
  };
  d.addEventListener("pointerover", (e) => { const t = e.target.closest("[data-tip]"); t ? showTip(t) : hideTip(); });
  d.addEventListener("focusin", (e) => { const t = e.target.closest("[data-tip]"); t ? showTip(t) : hideTip(); });
  d.addEventListener("focusout", hideTip);
  d.addEventListener("keydown", (e) => { if (e.key === "Escape") { hideTip(); $$("details.period[open]").forEach((x) => (x.open = false)); } });

  /* ---------- page fragments: a page seen or pointed at in the last minute opens at once ---------- */
  const pages = new Map();
  const load = (url) => {
    const kept = pages.get(url);
    if (kept && Date.now() - kept.at < 60000) return kept.page;
    const page = fetch(url, { headers: { Accept: "text/html" } }).then(async (res) => {
      if (!res.ok) pages.delete(url); /* an error is shown, not remembered */
      return { url: res.url, text: await res.text() };
    });
    page.catch(() => pages.delete(url));
    pages.delete(url);
    pages.set(url, { at: Date.now(), page });
    if (pages.size > 20) pages.delete(pages.keys().next().value);
    return page;
  };
  const fetchPage = async (url, signal) => {
    const res = await load(url);
    signal?.throwIfAborted();
    const doc = new DOMParser().parseFromString(res.text, "text/html");
    const main = doc.getElementById("main");
    if (!main) throw new TypeError("not a page of this site");
    return { doc, main, url: res.url };
  };

  /* ---------- navigation without reload ---------- */
  let inflight;
  const go = async (href, { push = true, stay = false } = {}) => {
    inflight?.abort();
    const mine = (inflight = new AbortController());
    const main = $("#main");
    hideTip();
    d.body.dataset.loading = "";
    main.setAttribute("aria-busy", "true");
    const skeleton = stay ? 0 : setTimeout(() => {
      if (mine.signal.aborted) return; /* the reader has gone to another page already */
      main.replaceChildren(html("div", { className: "skeleton" }, html("i"), html("i"), html("i"), html("i"),
        html("span", { className: "sr-only", textContent: "Завантаження…" })));
    }, 350);
    try {
      const page = await fetchPage(href, mine.signal);
      clearTimeout(skeleton);
      /* a filter change must not steal what the reader is typing */
      const a = stay ? d.activeElement : null;
      const held = a?.id ? { id: a.id, value: a.value, start: a.selectionStart } : null;
      main.replaceChildren(...page.main.childNodes);
      $("#nav").replaceChildren(...page.doc.getElementById("nav").childNodes);
      d.title = page.doc.title;
      if (push) history.pushState({}, "", page.url);
      init(main);
      if (held) {
        const n = d.getElementById(held.id);
        if (n) {
          if (n.type === "search") { n.value = held.value; n.setSelectionRange?.(held.start, held.start); }
          n.focus({ preventScroll: true });
        }
      } else if (!stay) {
        scrollTo(0, 0);
        main.focus({ preventScroll: true });
      }
    } catch (e) {
      clearTimeout(skeleton);
      if (mine.signal.aborted || e.name === "AbortError") return;
      if (e instanceof TypeError && navigator.onLine) { location.assign(href); return; }
      toast("Не вдалося завантажити сторінку.", { label: "Повторити", action: () => go(href, { push, stay }), ttl: 0 });
      if ($(".skeleton", main)) location.assign(href);
    } finally {
      if (inflight === mine) {
        delete d.body.dataset.loading;
        main.removeAttribute("aria-busy");
      }
    }
  };

  /* a link the mouse rests on is fetched before the click; not on touch, where every scroll starts on some link */
  let resting;
  const ahead = (e) => {
    clearTimeout(resting);
    if (e.pointerType !== "mouse") return;
    const a = e.target.closest?.("a[href]");
    if (!a || a.target || a.hasAttribute("download") || navigator.connection?.saveData) return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin || FILE.test(url.pathname) || url.href.split("#")[0] === location.href.split("#")[0]) return;
    resting = setTimeout(() => load(url.href).catch(() => {}), 80);
  };
  d.addEventListener("pointerover", ahead);

  /* ---------- side panel with a vacancy, skill or company ---------- */
  const drawer = $("#drawer"), drawerBody = $("#drawer-body"), drawerOpen = $("#drawer-open");
  const openDrawer = async (href) => {
    drawerOpen.href = href;
    drawerBody.replaceChildren(html("div", { className: "skeleton" }, html("i"), html("i"), html("i"),
      html("span", { className: "sr-only", textContent: "Завантаження…" })));
    if (!drawer.open) {
      history.pushState({ drawer: true }, "");
      drawer.showModal();
    }
    try {
      const page = await fetchPage(href);
      if (drawerOpen.href !== new URL(href, location.href).href) return; /* a newer click won */
      $$("#filters, .actions, [data-page-only]", page.main).forEach((n) => n.remove());
      drawerBody.replaceChildren(...page.main.childNodes);
      init(drawerBody);
      drawer.scrollTop = 0;
      const h = $("h1", drawerBody);
      if (h) { h.tabIndex = -1; h.focus({ preventScroll: true }); }
    } catch (e) {
      drawerBody.replaceChildren(html("p", { className: "empty", textContent: "Не вдалося завантажити. " }),
        html("button", { type: "button", className: "btn", textContent: "Повторити", onclick: () => openDrawer(href) }));
    }
  };
  let unwinding = false; /* our own back(): the page under the panel is already right, do not fetch it again */
  drawer?.addEventListener("close", () => { if (history.state?.drawer) { unwinding = true; history.back(); } });
  drawer?.addEventListener("click", (e) => {
    if (e.target === drawer || e.target.closest("[data-close]")) drawer.close();
  });
  addEventListener("popstate", () => {
    if (unwinding) { unwinding = false; return; }
    if (drawer?.open) { drawer.close(); return; }
    go(location.href, { push: false });
  });

  /* ---------- clicks: links and downloads ---------- */
  const savePdf = async (link) => {
    if (link.getAttribute("aria-busy")) return;
    link.setAttribute("aria-busy", "true");
    const note = toast("Готуємо PDF: це може тривати кілька секунд…", { ttl: 0 });
    try {
      const res = await fetch(link.href);
      if (!res.ok) throw new Error(res.status);
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "report.pdf";
      const a = html("a", { href: URL.createObjectURL(await res.blob()), download: name });
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      toast("PDF готовий.");
    } catch (e) {
      toast("Не вдалося сформувати PDF.", { label: "Повторити", action: () => savePdf(link), ttl: 0 });
    } finally {
      note.remove();
      link.removeAttribute("aria-busy");
    }
  };
  d.addEventListener("click", (e) => {
    $$("details.period[open]").forEach((x) => { if (!x.contains(e.target)) x.open = false; });
    const a = e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin) return;
    if (url.pathname.endsWith(".pdf")) { e.preventDefault(); savePdf(a); return; }
    if (a.hasAttribute("download") || FILE.test(url.pathname)) { toast("Файл формується, завантаження почнеться саме."); return; }
    if (a.target || (url.hash && url.pathname === location.pathname && url.search === location.search)) return;
    e.preventDefault();
    closeMenu();
    if (a === drawerOpen || (drawer?.open && !DRAWER.test(url.pathname))) {
      history.replaceState({}, "");
      drawer.close();
      go(url.href);
    } else if (drawer && DRAWER.test(url.pathname)) openDrawer(url.href);
    else go(url.href);
  });

  /* ---------- forms: apply on change, search as you type, no full reload ---------- */
  d.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.method !== "get") return;
    e.preventDefault();
    const url = new URL(form.getAttribute("action") || location.pathname, location.href);
    const params = new URLSearchParams();
    for (const [k, v] of new FormData(form)) if (v !== "" && !(k === "scope" && v === "qa")) params.append(k, v);
    url.search = params.toString();
    go(url.href, { stay: true });
  });
  d.addEventListener("change", (e) => {
    const input = e.target, form = input.form;
    if (!form || !("auto" in form.dataset) || input.type === "search" || input.type === "number") return;
    if (input.type === "date" && input.value && input.value < "2020") return; /* the year is still being typed */
    if (input.name === "by") form.elements.v.selectedIndex = -1; /* the value belonged to the old kind of segment */
    form.requestSubmit();
  });
  let typing;
  d.addEventListener("input", (e) => {
    const input = e.target;
    if (!input.form || !("auto" in input.form.dataset) || (input.type !== "search" && input.type !== "number")) return;
    clearTimeout(typing);
    typing = setTimeout(() => input.form.requestSubmit(), 400);
  });

  /* ---------- per-page enhancements, run again for every swapped fragment ---------- */
  const num = (s) => { const v = parseFloat(String(s).replace(/\s| /g, "").replace(",", ".").replace(/[^\d.\-]/g, "")); return Number.isNaN(v) ? null : v; };

  const sortable = (table) => {
    const heads = $$("thead th", table);
    heads.forEach((th, i) => {
      if (th.dataset.nosort !== undefined) return;
      const b = html("button", { type: "button" });
      b.append(...th.childNodes);
      th.append(b);
      b.addEventListener("click", () => {
        const dir = th.getAttribute("aria-sort") === "descending" ? "ascending" : "descending";
        heads.forEach((h) => h.removeAttribute("aria-sort"));
        th.setAttribute("aria-sort", dir);
        const body = $("tbody", table);
        const cell = (tr) => { const c = tr.children[i]; return c.dataset.v ?? c.textContent.trim(); };
        const rows = [...body.rows].sort((a, c) => {
          const x = cell(a), y = cell(c), nx = num(x), ny = num(y);
          const r = nx !== null && ny !== null ? nx - ny : x.localeCompare(y, "uk");
          return dir === "ascending" ? r : -r;
        });
        body.append(...rows);
      });
    });
  };

  const tableFilter = (input, scope) => {
    const table = $("#" + input.dataset.filter, scope), out = $("#" + input.dataset.filter + "-count", scope);
    if (!table) return;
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
  };

  const barbox = (box) => {
    const bars = $(".bars", box);
    $$("[data-set-mode]", box).forEach((b) => b.addEventListener("click", () => {
      bars.dataset.mode = b.dataset.setMode;
      $$("[data-set-mode]", box).forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    }));
  };

  /* compare skills by level: chips pick up to four skills, the bars are redrawn from the embedded numbers */
  const compare = (cmp) => {
    const data = JSON.parse($("#cmp-data", cmp).textContent);
    const out = $("#cmp-out", cmp), chips = $$("button[data-skill]", cmp);
    const picked = () => chips.filter((c) => c.getAttribute("aria-pressed") === "true");
    const draw = () => {
      out.replaceChildren();
      if (!picked().length) { out.append(html("p", { className: "empty", textContent: "Оберіть хоча б одну навичку." })); return; }
      for (const { dataset: { skill } } of picked()) {
        const ol = html("ol", { className: "bars" });
        ol.dataset.mode = "pct";
        data.levels.forEach(([lv, n], k) => {
          const v = data.skills[skill][k];
          const bar = html("i"), li = html("li", {},
            html("span", { className: "lbl", textContent: `${lv} (n=${n})` }),
            html("span", { className: "trk" }, bar),
            html("span", { className: "val", textContent: `${fmt.format(v)}%` }));
          li.dataset.tip = `${skill}, ${lv}: ${fmt.format(v)}% із ${n} груп`;
          bar.style.setProperty("--wp", Math.max(v, 0));
          ol.append(li);
        });
        out.append(html("h3", { textContent: skill }), ol);
      }
    };
    chips.forEach((c) => c.addEventListener("click", () => {
      const on = c.getAttribute("aria-pressed") === "true";
      if (!on && picked().length >= 4) { toast("Порівнюємо не більше чотирьох навичок."); return; }
      c.setAttribute("aria-pressed", String(!on));
      draw();
    }));
    draw();
  };

  /* charts are drawn at the width of their box and redrawn when it changes */
  const redraws = new WeakMap();
  const resize = new ResizeObserver((entries) => entries.forEach(({ target, contentRect }) => {
    const state = redraws.get(target);
    if (state && contentRect.width && Math.abs(contentRect.width - state.width) > 24) {
      state.width = contentRect.width;
      state.draw(contentRect.width);
    }
  }));
  const responsive = (box, draw) => {
    const width = box.clientWidth || 640;
    redraws.set(box, { width, draw });
    draw(width);
    resize.observe(box);
  };

  /* scatter: views against applications, one point per listing; shape and legend, not colour alone */
  const scatter = (sc, scope) => {
    const pts = JSON.parse($("#scatter-data", scope).textContent);
    const cats = [...new Set(pts.map((p) => p.cat))];
    const shapes = ["circle", "square", "diamond", "triangle"];
    const fills = ["var(--acc)", "var(--hot)", "var(--warn)", "var(--ok)"];
    const hidden = new Set();
    let nodes = [];
    const mark = (shape, cx, cy, a, parent) => {
      const r = 6;
      if (shape === "square") return el("rect", { x: cx - r, y: cy - r, width: 2 * r, height: 2 * r, ...a }, parent);
      if (shape === "diamond") return el("polygon", { points: `${cx},${cy - r - 1} ${cx + r + 1},${cy} ${cx},${cy + r + 1} ${cx - r - 1},${cy}`, ...a }, parent);
      if (shape === "triangle") return el("polygon", { points: `${cx},${cy - r - 1} ${cx + r + 1},${cy + r} ${cx - r - 1},${cy + r}`, ...a }, parent);
      return el("circle", { cx, cy, r: r, ...a }, parent);
    };
    const paint = () => nodes.forEach((n) => { n.style.display = hidden.has(n.dataset.cat) ? "none" : ""; });
    responsive(sc, (width) => {
      const W = Math.round(width), H = Math.round(Math.min(420, Math.max(300, W * 0.56))), m = { l: 48, r: 10, t: 12, b: 44 };
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": $("#scatter-label", scope).textContent });
      sc.replaceChildren(svg);
      const lg = (v) => Math.log10(v + 1);
      const mx = lg(Math.max(...pts.map((p) => p.x), 10)), my = lg(Math.max(...pts.map((p) => p.y), 10));
      const X = (v) => m.l + (lg(v) / mx) * (W - m.l - m.r), Y = (v) => H - m.b - (lg(v) / my) * (H - m.t - m.b);
      for (const t of [0, 1, 10, 100, 1000, 10000]) {
        if (lg(t) <= mx) { el("line", { x1: X(t), x2: X(t), y1: m.t, y2: H - m.b, class: "grid-l" }, svg); el("text", { x: X(t), y: H - m.b + 17, "text-anchor": "middle" }, svg).textContent = fmt.format(t); }
        if (lg(t) <= my) { el("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), class: "grid-l" }, svg); el("text", { x: m.l - 6, y: Y(t) + 4, "text-anchor": "end" }, svg).textContent = fmt.format(t); }
      }
      el("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, class: "axis" }, svg);
      el("line", { x1: m.l, x2: m.l, y1: m.t, y2: H - m.b, class: "axis" }, svg);
      el("text", { x: (m.l + W - m.r) / 2, y: H - 6, "text-anchor": "middle" }, svg).textContent = "Перегляди (логарифмічна шкала)";
      el("text", { x: 12, y: H / 2, "text-anchor": "middle", transform: `rotate(-90 12 ${H / 2})` }, svg).textContent = "Відгуки за 30 днів";
      const layer = el("g", {}, svg);
      nodes = pts.map((p) => {
        const k = cats.indexOf(p.cat) % 4;
        const label = `${p.t} · ${p.c}: ${p.x} переглядів, ${p.y} відгуків`;
        const n = mark(shapes[k], X(p.x), Y(p.y), { class: "pt", fill: fills[k], tabindex: 0, role: "img", "aria-label": label, "data-tip": label }, layer);
        n.dataset.cat = p.cat;
        return n;
      });
      paint();
    });
    const legend = $("#scatter-legend", scope);
    cats.forEach((cat, k) => {
      const s = el("svg", { viewBox: "0 0 14 14", "aria-hidden": "true" });
      mark(shapes[k % 4], 7, 7, { fill: fills[k % 4] }, s);
      const b = html("button", { type: "button" }, s, `${cat} (${pts.filter((p) => p.cat === cat).length})`);
      b.setAttribute("aria-pressed", "true");
      b.addEventListener("click", () => {
        hidden.has(cat) ? hidden.delete(cat) : hidden.add(cat);
        b.setAttribute("aria-pressed", String(!hidden.has(cat)));
        paint();
      });
      legend.append(b);
    });
  };

  /* lines over time; needs two points to say anything. data-series: [[key, name, dashed?]] */
  const lines = (tl) => {
    const data = JSON.parse(tl.nextElementSibling.textContent);
    const series = JSON.parse(tl.dataset.series);
    if (data.days.length < 2) {
      tl.append(html("p", { className: "empty", textContent: "Історії поки замало: лінія з'явиться, коли набереться щонайменше два повні періоди." }));
      return;
    }
    const colors = ["var(--acc)", "var(--hot)", "var(--warn)", "var(--ok)"];
    const box = html("div"), legend = html("div", { className: "legend" });
    series.forEach(([, name, dashed], k) => {
      const s = el("svg", { viewBox: "0 0 14 14", "aria-hidden": "true" });
      el("line", { x1: 0, x2: 14, y1: 7, y2: 7, stroke: colors[k], "stroke-width": 3, "stroke-dasharray": dashed ? "4 3" : "" }, s);
      legend.append(html("span", {}, s, name));
    });
    tl.append(legend, box);
    responsive(box, (width) => {
      const W = Math.round(width), H = 240, m = { l: 40, r: 10, t: 10, b: 30 };
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": tl.dataset.label });
      box.replaceChildren(svg);
      const peak = Math.max(...series.flatMap(([key]) => data[key].filter((v) => v !== null)), 1);
      const ten = 10 ** Math.floor(Math.log10(peak / 4));  // round ticks: 1, 2, 2.5 or 5 times a power of ten
      const step = [1, 2, 2.5, 5, 10].map((n) => n * ten).find((n) => (n * 4 >= peak) && (n >= 1 && Number.isInteger(n))) || Math.ceil(peak / 4);
      const ticks = Math.ceil(peak / step), top = step * ticks;
      const X = (i) => m.l + (i / (data.days.length - 1)) * (W - m.l - m.r), Y = (v) => H - m.b - (v / top) * (H - m.t - m.b);
      for (let k = 0; k <= ticks; k++) {
        const v = step * k;
        el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), class: "grid-l" }, svg);
        el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg).textContent = fmt.format(v);
      }
      const every = Math.ceil(data.days.length / Math.max(2, Math.floor(W / 70)));
      data.days.forEach((day, i) => { if (i % every === 0) el("text", { x: X(i), y: H - 8, "text-anchor": "middle" }, svg).textContent = day.length === 7 ? `${day.slice(5)}.${day.slice(2, 4)}` : day.slice(5); });
      series.forEach(([key, name, dashed], k) => {
        const points = data[key].map((v, i) => (v === null ? null : `${X(i)},${Y(v)}`)).filter(Boolean);
        el("polyline", { points: points.join(" "), fill: "none", stroke: colors[k], "stroke-width": 2.5, "stroke-dasharray": dashed ? "5 4" : "" }, svg);
        data[key].forEach((v, i) => {
          if (v === null) return;
          el("circle", { cx: X(i), cy: Y(v), r: data.days.length > 20 ? 2.5 : 4.5, fill: colors[k], class: "pt", tabindex: data.days.length > 20 ? -1 : 0, role: "img",
            "aria-label": `${name}, ${data.days[i]}: ${v}`, "data-tip": `${name}, ${data.days[i]}: ${v}` }, svg);
        });
      });
    });
  };

  /* map of the market: change of demand (x, percent) against applications per vacancy (y, log). Names are placed
     greedily, the most unusual first, and one that would overlap is left to the tooltip and the table */
  const market = (box) => {
    const pts = JSON.parse(box.nextElementSibling.textContent), average = Number(box.dataset.average);
    const usd = box.dataset.x === "usd", unit = usd ? 500 : 50;
    responsive(box, (width) => {
      const W = Math.round(width), H = Math.round(Math.min(520, Math.max(380, W * 0.55))), m = { l: 44, r: 12, t: 24, b: 44 };
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": box.dataset.label });
      box.replaceChildren(svg);
      const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y), lg = Math.log10;
      const low = usd ? xs : [...xs, 0];
      const x0 = Math.floor(Math.min(...low) / unit) * unit, x1 = Math.ceil(Math.max(...low) / unit) * unit;
      const y0 = lg(Math.min(...ys) * 0.8), y1 = lg(Math.max(...ys) * 1.25);
      const X = (v) => m.l + ((v - x0) / (x1 - x0)) * (W - m.l - m.r), Y = (v) => H - m.b - ((lg(v) - y0) / (y1 - y0)) * (H - m.t - m.b);
      const text = (a, s) => { const n = el("text", a, svg); n.textContent = s; return n; };
      const step = (x1 - x0) / unit > W / 60 ? 2 * unit : unit;
      for (let v = x0; v <= x1; v += step) {
        el("line", { x1: X(v), x2: X(v), y1: m.t, y2: H - m.b, class: v === 0 ? "axis" : "grid-l" }, svg);
        text({ x: X(v), y: H - m.b + 17, "text-anchor": "middle" }, usd ? `$${v}` : v > 0 ? `+${v}%` : `${v}%`.replace("-", "\u2212"));
      }
      for (const v of [1, 3, 10, 30, 100, 300]) {
        if (lg(v) < y0 || lg(v) > y1) continue;
        el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), class: "grid-l" }, svg);
        text({ x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, String(v));
      }
      text({ x: (m.l + W - m.r) / 2, y: H - 6, "text-anchor": "middle" }, usd ? "Зарплата у вакансіях, $ на місяць" : "Зміна кількості вакансій за рік");
      text({ x: 4, y: 12 }, "Відгуків на вакансію (логарифмічна шкала)");
      const taken = pts.map((p) => ({ x: X(p.x) - 6, y: Y(p.y) - 6, width: 12, height: 12 }));
      if (average) {
        el("line", { x1: m.l, x2: W - m.r, y1: Y(average), y2: Y(average), class: "ref" }, svg);
        taken.push(text({ x: W - m.r, y: Y(average) - 5, "text-anchor": "end" }, `увесь DOU: ${fmt.format(average)}`).getBBox());
      }
      const far = (p) => Math.abs(p.x) / (usd ? 2000 : 100) + Math.abs(lg(p.y / (average || 10)));
      [...pts].sort((a, b) => (b.main || 0) - (a.main || 0) || far(b) - far(a)).forEach((p) => {
        const x = usd ? `зарплата близько $${fmt.format(p.x)}` : `вакансій ${p.x > 0 ? "+" : p.x < 0 ? "\u2212" : ""}${Math.abs(p.x)}%`;
        const tip = `${p.name}: ${x}, відгуків на вакансію ${fmt.format(p.y)}, вакансій тепер ${p.n}`;
        el("circle", { cx: X(p.x), cy: Y(p.y), r: p.main ? 7 : 5, class: "pt", fill: p.main ? "var(--hot)" : "var(--acc)", tabindex: 0, role: "img", "aria-label": tip, "data-tip": tip }, svg);
        // a highlighted point gets more places to try, so it is named even in a crowd
        const more = p.main ? [[8, -12, "start"], [-8, -12, "end"], [8, 20, "start"], [-8, 20, "end"]] : [];
        for (const [dx, dy, anchor] of [[9, 4, "start"], [-9, 4, "end"], [0, -10, "middle"], [0, 18, "middle"], ...more]) {
          const n = text({ x: X(p.x) + dx, y: Y(p.y) + dy, "text-anchor": anchor, class: p.main ? "main" : "" }, p.name), b = n.getBBox();
          const free = b.x > m.l && b.x + b.width < W && !taken.some((t) => b.x < t.x + t.width && t.x < b.x + b.width && b.y < t.y + t.height && t.y < b.y + b.height);
          if (free) { taken.push(b); break; }
          n.remove();
        }
      });
    });
  };

  /* "14 год тому" next to the absolute date that is already in the HTML */
  const relative = new Intl.RelativeTimeFormat("uk", { numeric: "auto" });
  /* "Kiev" is the spelling every browser knows; older ones throw on "Europe/Kyiv" */
  const kyiv = new Intl.DateTimeFormat("uk", { timeZone: "Europe/Kiev", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  const ago = (node) => {
    const at = Date.parse(node.dateTime);
    if (!Number.isFinite(at)) return;
    const min = (at - Date.now()) / 60000;
    node.textContent = `${kyiv.format(at)}, ` + (Math.abs(min) < 60 ? relative.format(Math.round(min), "minute")
      : Math.abs(min) < 2880 ? relative.format(Math.round(min / 60), "hour") : relative.format(Math.round(min / 1440), "day"));
  };

  /* a chart is drawn when it comes near the screen; before printing, all that are left */
  const waiting = new WeakMap();
  const drawNow = (node) => { const draw = waiting.get(node); waiting.delete(node); near.unobserve(node); draw?.(); };
  const near = new IntersectionObserver((entries) => entries.forEach((e) => { if (e.isIntersecting) drawNow(e.target); }), { rootMargin: "400px" });
  const whenNear = (node, draw) => { waiting.set(node, draw); near.observe(node); };
  addEventListener("beforeprint", () => $$("[data-series],[data-map],#scatter").forEach(drawNow));

  function init(scope) {
    $$("[data-barbox]", scope).forEach(barbox);
    $$("table.sortable", scope).forEach(sortable);
    $$("input[data-filter]", scope).forEach((i) => tableFilter(i, scope));
    $$("#cmp", scope).forEach(compare);
    $$("#scatter", scope).forEach((s) => whenNear(s, () => scatter(s, scope)));
    $$("[data-series]", scope).forEach((n) => whenNear(n, () => lines(n)));
    $$("[data-map]", scope).forEach((b) => whenNear(b, () => market(b)));
    $$("time[data-rel]", scope).forEach(ago);
    $$("[data-toast]", scope).forEach((n) => toast(n.dataset.toast, { ttl: 8000 }));
  }
  init(d);
  addEventListener("offline", () => toast("Немає з'єднання з інтернетом."));
})();
