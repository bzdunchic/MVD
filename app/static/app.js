/* MVD · интерфейс v11 (v0.4.0) — левое меню разделов, сквозной период из календаря,
   сортируемые таблицы, дрилл «цвет → размер», ключи кабинетов, умные графики с прогнозом.
   Одно правило на весь файл: цифра рисуется только из одного ответа API и одной базы.
   Если метрики в разрезе нет — показываем прочерк, а не вычисленное «на глаз». */
(function () {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const el = (t, c, h) => { const e = document.createElement(t); if (c) e.className = c; if (h != null) e.innerHTML = h; return e; };
  const RM = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const nf = (v, d = 0) => (v == null || isNaN(v)) ? "—" :
    Number(v).toLocaleString("ru-RU", { minimumFractionDigits: d, maximumFractionDigits: d });
  const money = (v, d = 0) => v == null ? "—" : nf(v, d) + " ₽";
  const pct = (v, d = 1) => (v == null || isNaN(v)) ? "—" : nf(v, d) + "%";
  const short = (v) => v == null ? "—" : Math.abs(v) >= 1e6 ? nf(v / 1e6, 2) + " М" : Math.abs(v) >= 1e3 ? nf(v / 1e3, 1) + " К" : nf(v);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const MP_LABEL = { Ozon: "Ozon", WB: "Wildberries", YM: "Яндекс Маркет" };

  const ST = { page: "dash", sec: "mgmt", mps: ["Ozon", "WB", "YM"], cabs: [], brand: "", q: "",
               filters: null, registry: null, dash: null, plan: {}, goal: 20,
               period: JSON.parse(localStorage.getItem("mvd-period") || "null"),  // {from,to,preset}
               span: null,                      // что реально загружено по дням (из API)
               sort: JSON.parse(localStorage.getItem("mvd-sort") || "{}"),   // таблица → {k,dir}
               trend: { grain: "daily", prev: true, fc: true, mets: null },
               cards: { prev: true, fc: false, mets: null }, mpsK: ["Ozon", "Wildberries", "Яндекс Маркет"] };

  // даты считаем ЛОКАЛЬНЫЕ: toISOString() в UTC+3 сдвигал день назад и ломал месяц
  const iso = (d) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") +
    "-" + String(d.getDate()).padStart(2, "0");
  const dayAdd = (x, n) => { const d = new Date(x + "T00:00:00"); d.setDate(d.getDate() + n); return iso(d); };
  function setPeriod(from, to, preset) {
    ST.period = { from, to, preset: preset || "" };
    localStorage.setItem("mvd-period", JSON.stringify(ST.period));
    ensureDays();                       // выбрал даты — недостающие дни качаются сами
  }
  let ENSURE_T = null;
  function ensureDays() {
    if (!ST.period) return;
    clearTimeout(ENSURE_T);
    ENSURE_T = setTimeout(async () => {
      try {
        const r = await post("/api/daily/ensure", { from: ST.period.from, to: ST.period.to });
        if (r.ok && r.data && r.data.running) {
          toast("Докачиваю дни " + ST.period.from + " → " + ST.period.to);
          jobPoll("#d-basis", () => render(true));
        }
      } catch (e) { blog("warn", "автодокачка дней не запустилась", e.message); }
    }, 400);
  }
  function presetPeriod(n) {                 // N дней до конца загруженного ряда
    const last = (ST.span && ST.span[1]) || iso(new Date());
    setPeriod(dayAdd(last, -(n - 1)), last, n);
    paintPeriod();
  }

  async function get(p) { const r = await fetch(p); const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status); return j; }
  async function post(p, b) { const r = await fetch(p, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b || {}) }); return { ok: r.ok, data: await r.json() }; }

  /* ── меню: раздел → инструменты. Раздел задаёт площадку, «Управленческая» = все ── */
  const NAV = [
    { key: "mgmt", label: "Управленческая", hint: "весь бизнес", mp: null, items: [
      { page: "dash", label: "Свод бизнеса", icon: "▦" },
      { page: "models", label: "Модели", icon: "◈" },
      { page: "stocks", label: "Остатки", icon: "▤" },
      { page: "picture", label: "Картина", icon: "◱" },
      { page: "fbo", label: "Отгрузка ФБО", icon: "⇪" },
      { page: "cards", label: "Аналитика карточек", icon: "↗" }] },
    { key: "ozon", label: "Ozon", mp: "Ozon", items: [
      { page: "dash", label: "Дашборд", icon: "▦" },
      { page: "unit", label: "Юнит-экономика", icon: "◎" },
      { page: "stocks", label: "Остатки", icon: "▤" },
      { page: "fbo", label: "Отгрузка ФБО", icon: "⇪" },
      { page: "picture", label: "Картина", icon: "◱" },
      { page: "soon", label: "Разложение Ozon", icon: "◫", soon: "P&L/articl из TS: /pnl и /rnp — в работе" },
      { page: "cards", label: "Аналитика карточек", icon: "↗" }] },
    { key: "wb", label: "Wildberries", mp: "WB", items: [
      { page: "dash", label: "Дашборд", icon: "▦" },
      { page: "stocks", label: "Остатки", icon: "▤" },
      { page: "picture", label: "Картина WB", icon: "◱" },
      { page: "fbo", label: "Отгрузка ФБО", icon: "⇪" },
      { page: "cards", label: "Аналитика карточек", icon: "↗" }] },
    { key: "ym", label: "Яндекс Маркет", mp: "YM", items: [
      { page: "dash", label: "Дашборд", icon: "▦" },
      { page: "stocks", label: "Остатки", icon: "▤" },
      { page: "soon", label: "Воронка МАРКЕТ", icon: "↗", soon: "/v2/funnel-view из API кабинета" }] },
    { key: "common", label: "Общее", mp: null, items: [
      { page: "sync", label: "Синхронизация", icon: "⇅" },
      { page: "kb", label: "Штрихкоды · база знаний", icon: "▮" },
      { page: "log", label: "Журнал", icon: "☰" },
      { page: "trust", label: "Сверка и полнота", icon: "✓" },
      { page: "settings", label: "Настройки", icon: "⚙" },
      { page: "soon", label: "Себестоимость", icon: "¤", soon: "ведётся в TrueStats — здесь только просмотр и проверка покрытия" },
      { page: "soon", label: "1С", icon: "▣", soon: "в ожидании файла от программистов" }] },
  ];

  const THEME = {
    KEY: "mvd-theme",
    auto() { const h = new Date().getHours(); return (h >= 20 || h < 7) ? "dark" : "light"; },
    set(mode) { const real = mode === "auto" ? this.auto() : mode;
      document.documentElement.dataset.theme = real; localStorage.setItem(this.KEY, mode || ""); },
    cycle() { const cur = document.documentElement.dataset.theme;
      this.set(cur === "dark" ? "light" : "dark"); },
    init() { const saved = localStorage.getItem(this.KEY); this.set(saved || "auto"); },
  };

  function buildNav() {
    const nav = $("#nav"); nav.innerHTML = "";
    const open = JSON.parse(localStorage.getItem("mvd-open") || "null") ||
      { mgmt: true, ozon: true, wb: false, ym: false, common: false };
    NAV.forEach(sec => {
      const g = el("div", "grp" + (open[sec.key] ? " on" : ""));
      const head = el("button", "grp-h", `<span class="ic">${sec.icon || "▸"}</span>${esc(sec.label)}
        <span class="cr">▾</span>`);
      head.setAttribute("aria-expanded", open[sec.key] ? "true" : "false");
      head.title = sec.label;
      head.onclick = () => {
        if (document.body.classList.contains("nav-mini")) setMini(false);
        const on = g.classList.toggle("on");
        head.setAttribute("aria-expanded", on ? "true" : "false");
        localStorage.setItem("mvd-open", JSON.stringify($$(".grp", nav).reduce((a, x, i) =>
          (a[NAV[i].key] = x.classList.contains("on"), a), {})));
      };
      g.appendChild(head);
      const body = el("div", "grp-b"), inner = el("div", "grp-i");
      sec.items.forEach(it => {
        const b = el("button", "item" + (it.soon ? " soon" : ""),
          `<span class="ic">${it.icon}</span>${esc(it.label)}${it.soon ? '<span class="tagx">скоро</span>' : ""}`);
        b.title = it.label + (it.soon ? " · " + it.soon : "");
        if (it.soon) { b.onclick = () => modal(it.label, `<div class="sub">${esc(it.soon)}</div>
            <div class="note">Инструмент не сделан. Сейчас в проекте работает: дашборды, Модели, Остатки, Юнит-экономика Ozon, Синхронизация, Сверка, Настройки.</div>`); }
        else b.onclick = () => go(sec, it);
        inner.appendChild(b);
      });
      body.appendChild(inner);
      g.appendChild(body); nav.appendChild(g);
    });
  }

  function setMini(v) {
    document.body.classList.toggle("nav-mini", !!v);
    localStorage.setItem("mvd-nav-mini", v ? "1" : "");
    const b = $("#btn-burger");
    if (b) { b.classList.toggle("on", !!v); b.title = v ? "развернуть меню" : "свернуть меню"; }
  }
  function bindBurger() {
    const b = $("#btn-burger");
    if (b) b.onclick = () => setMini(!document.body.classList.contains("nav-mini"));
    setMini(localStorage.getItem("mvd-nav-mini") === "1");
  }

  /* остальные вкладки тоже без «страшных» системных пикеров: тот же календарь */
  let FBCAL = null, HECAL = null, QACAL = null, GDCAL = null;
  function setVal(id, v, fire) {
    const e = $(id); if (!e) return;
    e.value = v;
    if (fire && e.onchange) e.onchange();
  }
  function bindCals() {
    FBCAL = Cal({ btn: "#fb-cal", pop: "#fb-cal-pop", label: "#fb-cal-txt", presets: true,
      get: () => ({ from: ($("#f-from") || {}).value || "", to: ($("#f-to") || {}).value || "" }),
      onPick: (a, b) => { setVal("#f-from", a); setVal("#f-to", b); pageFbo(true); } });
    HECAL = Cal({ btn: "#he-cal", pop: "#he-cal-pop", label: "#he-cal-txt", single: true, months: 1,
      get: () => ({ from: ($("#h-e-day") || {}).value || "", to: "" }),
      onPick: (a) => setVal("#h-e-day", a, true) });
    QACAL = Cal({ btn: "#qa-cal", pop: "#qa-cal-pop", label: "#qa-cal-txt", single: true, months: 1,
      get: () => ({ from: ($("#q-anchor") || {}).value || "", to: "" }),
      onPick: (a) => { setVal("#q-anchor", a); pagePicture(); } });
    GDCAL = Cal({ btn: "#gd-cal", pop: "#gd-cal-pop", label: "#gd-cal-txt", single: true, months: 1,
      get: () => ({ from: ($("#g-day") || {}).value || "", to: "" }),
      onPick: (a) => { setVal("#g-day", a); pageLog(); } });
  }
  function calLabels() {                 // значения могли прийти из API — подпись догоняет
    if (FBCAL) FBCAL.set(($("#f-from") || {}).value, ($("#f-to") || {}).value);
    if (HECAL) HECAL.set(($("#h-e-day") || {}).value);
    if (QACAL) QACAL.set(($("#q-anchor") || {}).value);
    if (GDCAL) GDCAL.set(($("#g-day") || {}).value);
  }

  function markActive(secKey, page) {
    // раньше гасились только пункты активного раздела — в соседних оставалась
    // прошлая подсветка, и «горело» сразу несколько вкладок
    $$("#nav .item").forEach(b => b.classList.remove("on"));
    $$("#nav .grp").forEach((g, i) => {
      const mine = NAV[i].key === secKey;
      g.classList.toggle("act", mine);
      if (mine) g.classList.add("on");                 // активный раздел всегда раскрыт
    });
    const sec = NAV.find(s => s.key === secKey);
    if (!sec) return;
    $$("#nav .grp").forEach((g, i) => {
      if (NAV[i].key !== secKey) return;
      $$(".item", g).forEach((b, j) => {
        const it = sec.items[j];
        b.classList.toggle("on", !!it && it.page === page && !it.soon);
      });
    });
    navScroll();
  }
  function navScroll() {                              // активный пункт не должен уезжать за край
    const a = $("#nav .item.on");
    if (a && a.scrollIntoView) try { a.scrollIntoView({ block: "nearest" }); } catch (e) { /* мини-DOM */ }
  }

  async function go(sec, it) {
    ST.sec = sec.key; ST.page = it.page;
    // раздел площадки задаёт площадку; внутри Управленческой/Общего мультивыбор доступен
    ST.mps = sec.mp ? [sec.mp] : (ST.mps.length ? ST.mps : ["Ozon", "WB", "YM"]);
    ST.locked = !!sec.mp;
    markActive(sec.key, it.page); syncChips();
    await render(true);
  }

  /* ── фильтры ── */
  function qs(extra) {
    const p = new URLSearchParams();
    if (!ST.locked && ST.mps.length !== 3 && ST.mps.length) p.set("mp", ST.mps.join(","));
    if (ST.locked && ST.mps.length === 1) p.set("mp", ST.mps[0]);
    if (ST.cabs.length) p.set("cab", ST.cabs.join(","));      // мультивыбор кабинета
    if (ST.brand) p.set("brand", ST.brand);
    if (ST.q) p.set("q", ST.q);
    if (ST.period && ST.period.from && ST.period.to) { p.set("from", ST.period.from); p.set("to", ST.period.to); }
    const e = extra || {}; Object.keys(e).forEach(k => p.set(k, e[k]));
    const s = p.toString(); return s ? "?" + s : "";
  }

  /* Один пикер на все вкладки: кнопка + панель с чекбоксами. Пустой выбор = все кабинеты. */
  const CAB_REFRESH = [];
  function cabRefreshAll() { CAB_REFRESH.forEach(f => { try { f(); } catch (e) { /* узел ещё не отрисован */ } }); }
  function cabPick(btnSel, popSel, items, chosen, onChange, emptyLabel) {
    const btn = $(btnSel), pop = $(popSel);
    if (!btn || !pop) return;
    const nameOf = id => ((items.find(x => String(x.id) === String(id)) || {}).label) || id;
    const paint = () => {
      const sel = (chosen || []).map(String);
      btn.textContent = !sel.length ? (emptyLabel || "все кабинеты") + " ▾"
        : sel.length <= 2 ? sel.map(nameOf).join(" + ") + " ▾"
        : sel.length + " кабинета ▾";
      btn.title = sel.length ? "выбрано: " + sel.map(nameOf).join(", ") : "все кабинеты площадки";
      $$("input[data-cab]", pop).forEach(i => { i.checked = sel.indexOf(String(i.dataset.cab)) >= 0; });
    };
    if (CAB_REFRESH.indexOf(paint) < 0) CAB_REFRESH.push(paint);
    paint();
    const byBrand = {};
    items.forEach(it => { const k = it.brand || "кабинеты"; (byBrand[k] = byBrand[k] || []).push(it); });
    pop.innerHTML = Object.keys(byBrand).sort().map(b =>
      `<div class="grp">${esc(b)}</div>` + byBrand[b].map(it =>
        `<label class="pi"><input type="checkbox" data-cab="${esc(String(it.id))}"` +
        (chosen.map(String).indexOf(String(it.id)) >= 0 ? " checked" : "") + `>` +
        `${esc(it.label)}${it.sub ? `<span class="mut"> · ${esc(it.sub)}</span>` : ""}</label>`).join("")).join("") +
      `<button class="ghost xs" data-cab-none style="margin-top:6px">снять выбор = все</button>`;
    btn.onclick = ev => { if (ev && ev.stopPropagation) ev.stopPropagation(); pop.classList.toggle("on"); };
    $$("input[data-cab]", pop).forEach(i => i.onchange = () => {
      const id = i.dataset.cab;
      const next = i.checked ? chosen.concat([id]) : chosen.filter(x => String(x) !== String(id));
      chosen.length = 0; next.forEach(x => chosen.push(x));   // подпись кнопки живая
      paint();
      onChange(next.slice());
    });
    const none = $$("[data-cab-none]", pop)[0];
    if (none) none.onclick = () => { pop.classList.remove("on"); onChange([]); };
  }

  function syncChips() {
    $$("#f-mps .chip").forEach(c => {
      c.classList.toggle("on", ST.mps.includes(c.dataset.mp));
      c.classList.toggle("lock", ST.locked);
      c.title = ST.locked ? "площадка задана разделом меню" : "вкл/выкл";
    });
  }

  function bindFilters() {
    $$("#f-mps .chip").forEach(c => c.onclick = () => {
      if (ST.locked) return;
      const k = c.dataset.mp;
      ST.mps = ST.mps.includes(k) ? ST.mps.filter(x => x !== k) : ST.mps.concat(k);
      if (!ST.mps.length) ST.mps = ["Ozon", "WB", "YM"];
      syncChips(); render(true);
    });
    $("#f-brand").onchange = e => { ST.brand = e.target.value; render(true); };
    $("#f-q").oninput = e => { ST.q = e.target.value.trim(); clearTimeout(window._qt);
      window._qt = setTimeout(() => render(true), 260); };
    $("#btn-refresh").onclick = () => render(true);
    $("#btn-theme").onclick = () => THEME.cycle();
  }

  async function loadFilters() {
    ST.filters = await get("/api/filters");
    ST.registry = await get("/api/registry").catch(() => null);
    const byBrand = {};
    ST.filters.cabinets.forEach(c => (byBrand[c.brand] = byBrand[c.brand] || []).push(c));
    const REG = {}; ((ST.registry || {}).rows || []).forEach(r => { REG[r.account_id] = r; });
    cabPick("#cab-btn", "#cab-pop",
      ST.filters.cabinets.map(c => { const rg = REG[String(c.account_id)] || {};
        return { id: String(c.account_id), label: c.label, brand: c.brand || "кабинеты",
                 sub: rg.legal_entity || c.marketplace }; }),
      ST.cabs, v => { ST.cabs = v; render(true); }, "все кабинеты");
    $("#f-brand").innerHTML = `<option value="">Все бренды</option>` +
      ST.filters.brands_product.map(b => `<option value="${esc(b)}">${esc(b)}</option>`).join("");
    $("#ver").textContent = "v" + (localStorage.getItem("mvd-ver") || "");
  }

  /* ── таблицы ──
     Сортировка по шапке есть у любой таблицы: колонке нужен k (поле) или v (функция).
     Без серверной сортировки (o.sortBy) порядок считается на клиенте и помнится. */
  const RERENDER = {};                       // узел таблицы → функция перерисовки
  function rerenderTable(node) { const f = RERENDER[node]; if (f) f(); }

  function table(node, cols, rows, opts) {
    const o = opts || {}, id = o.id || node;
    const sortable = (c) => !!(c.k || c.v) && !o.sortBy;
    let body = rows, cur = ST.sort[id];
    if (cur && !o.sortBy) {
      const c = cols.find(x => (x.k || x.t) === cur.k);
      if (c) {
        const g = (r) => (c.v ? c.v(r) : r[c.k]);
        body = rows.slice().sort((a2, b2) => {
          const A = g(a2), B = g(b2);
          const num = typeof A === "number" || typeof B === "number";
          const d = A == null && B == null ? 0 : A == null ? 1 : B == null ? -1
            : num ? A - B : String(A).localeCompare(String(B), "ru");
          return cur.dir === "asc" ? d : -d;
        });
      }
    }
    const head = "<thead><tr>" + cols.map(c => {
      const key = c.k || c.t, on = !!(cur && cur.k === key), ext = !!(o.sort && o.sort === c.k);
      const ar = ext ? " ⇅" : on ? (cur.dir === "asc" ? " ↑" : " ↓") : ((sortable(c) || (o.sortBy && c.k)) ? " ⇅" : "");
      return `<th class="${c.num ? "num" : ""}${on || ext ? " sorted" : ""}${(sortable(c) || (o.sortBy && c.k)) ? " srt" : ""}"
        ${c.k || c.v || (o.sortBy && c.k) ? `data-sort="${esc(String(key))}" title="клик — сортировать по «${esc(String(c.t))}»"` : ""}>${c.t}${ar}</th>`;
    }).join("") + "</tr></thead>";
    const html = body.length ? body.map((r, i) => `<tr class="${r._cls || ""}" ${o.rowClick ? `data-i="${i}"` : ""}>${
      cols.map(c => `<td class="${c.num ? "num" : ""}${c.cls || ""}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join("")}</tr>`).join("")
      : `<tr><td colspan="${cols.length}" class="mut">нет строк в этом разрезе</td></tr>`;
    const t = $(node);
    t.innerHTML = head + `<tbody>${html}</tbody>`;
    if (o.rerender) RERENDER[node] = o.rerender;
    $$("th[data-sort]", t).forEach(th => th.onclick = () => {
      if (o.sortBy) return o.sortBy(th.dataset.sort);
      const prev = ST.sort[id];
      const dir = prev && prev.k === th.dataset.sort && prev.dir === "desc" ? "asc" : "desc";
      ST.sort[id] = { k: th.dataset.sort, dir };
      localStorage.setItem("mvd-sort", JSON.stringify(ST.sort));
      rerenderTable(node);
    });
    if (o.rowClick) $$("tbody tr[data-i]", t).forEach(tr => tr.onclick = (ev) => {
      if (ev && ev.target && /INPUT|SELECT|BUTTON|A/.test(ev.target.tagName)) return;
      o.rowClick(body[+tr.dataset.i]); });
    return t;
  }

  const bar = (v, max, color) => `<span class="mini"><i style="width:${max ? Math.min(100, Math.abs(v || 0) / max * 100) : 0}%;${color ? `background:${color}` : ""}"></i></span>`;

  /* ══ ДАШБОРД ══════════════════════════════════════════════════════ */
  async function pageDash(force) {
    const d = await get("/api/dashboard" + qs());
    ST.dash = d;
    const scope = ST.locked ? MP_LABEL[ST.mps[0]] : (ST.mps.length === 3 ? "Все площадки" : ST.mps.map(m => MP_LABEL[m]).join(" + "));
    $("#d-title").textContent = ST.sec === "mgmt" ? "Свод бизнеса" : "Дашборд · " + scope;
    const cabName = ST.cabs.length ? ((ST.filters || {}).cabinets || [])
      .filter(c => ST.cabs.map(String).indexOf(String(c.account_id)) >= 0).map(c => c.label).join(" + ") : null;
    $("#d-sub").innerHTML = `${scope}${cabName ? " · кабинет <b>" + esc(cabName) + "</b>" : ""} · ` +
      `<b>${nf(d.articles)}</b> арт. ` +
      `<span class="mut">период ${d.period.from} → ${d.period.to}</span>`;
    const ps = d.period_sizes || {};
    $("#d-basis").innerHTML = `база цифр: ${esc(d.basis)}` + (ps.source === "daily"
      ? ` · <b class="${ps.days_have === ps.days_asked ? "ok" : "bad"}">${ps.days_have} из ${ps.days_asked} дней</b>` +
        ` за ${esc((ps.asked || []).join(" → " ))} · ${nf(ps.matched)} артикулов` +
        (ps.missing && ps.missing.length ? ` <span class="bad">не хватает ${ps.missing.length} дн. — докачиваю сам</span>` : "")
      : ` · <span class="bad">подневных строк за окно нет — показан последний снимок TS (дни докачиваются)</span>`);

    const t = d.totals, k = d.kpi_cabinet;
    // порядок по запросу: продажи → к выводу → % вывода → прибыль → рентабельность.
    // Реализация (цена до СПП) — справочная величина, ушла в конец.
    const cards = [
      ["Продажи", money(t.sales), "с учётом СПП · сумма своих подневных строк"],
      ["Сумма к выводу", money(t.to_transfer), "WB — toTransfer TS; Ozon/ЯМ — продажи + компенсация СПП − комиссия"],
      ["% вывода", pct(t.payout_pct, 1), "к выводу / продажи · у Ozon бывает >100% из-за компенсации СПП"],
      ["Прибыль", money(t.profit), "после всех расходов TS", (t.profit || 0) < 0 ? "bad" : "ok"],
      ["Рентабельность", pct(t.profitability, 1), "прибыль / сумма к выводу"],
      ["Заказы", nf(t.orders_count), "шт"], ["Выкупы", nf(t.sales_count), "шт"],
      ["% выкупа", pct(buyout(t), 1), "выкуп / заказ, из строк"],
      ["Остаток всего", nf(t.stock_all), "ФБО+ФБС+свой склад · снимок последнего дня"],
      ["Деньги в складе", money(t.cap_cost), "капитализация по себестоимости · TS"],
      ["Доступно", nf(t.available), "без «в пути», шт"],
      ["Реализация", money(t.realisation), "справочно: выкуп по цене до СПП"],
      ["ДРР", pct(t.drr, 2), "реклама / реализация"],
      ["Артикулов", nf(t.articles), "строк в разрезе"],
    ];
    $("#d-kpis").innerHTML = cards.map(([n, v, s, cls]) =>
      `<div class="kpi ${cls || ""}"><div class="kn">${n}</div><div class="kv">${v}</div><div class="ks">${s}</div></div>`).join("");

    // сравнение с KPI кабинета TS — только когда срез не режет выборку
    const full = !ST.cabs.length && !ST.brand && !ST.q && ST.mps.length === 3 && !ST.locked;
    $("#d-stock").innerHTML = stockBlock(t) + (full ? cmpBlock(t, k, d) : "");

    const byc = d.by_cabinet.filter(x => x.name !== "—");
    const maxR = Math.max(...byc.map(x => Math.abs(x.sales || 0)), 1);
    table("#t-cab", [
      { t: "Кабинет", k: "name", f: r => `<span class="mp ${r.marketplace || ""}">${esc(r.name)}</span>` },
      { t: "Арт.", k: "articles", num: 1, f: r => nf(r.articles) },
      { t: "Заказ", k: "orders_count", num: 1, f: r => nf(r.orders_count) },
      { t: "Выкуп", k: "sales_count", num: 1, f: r => nf(r.sales_count) },
      { t: "% вык.", k: "buyout_pct", num: 1, f: r => pct(r.buyout_pct != null ? r.buyout_pct
          : (r.orders_count ? r.sales_count / r.orders_count * 100 : null), 1) },
      { t: "Продажи", k: "sales", num: 1, f: r => bar(r.sales, maxR) + " " + money(r.sales) },
      { t: "К выводу", k: "to_transfer", num: 1, f: r => money(r.to_transfer) },
      { t: "% вывода", k: "payout_pct", num: 1, f: r => pct(r.payout_pct, 1) },
      { t: "Прибыль", k: "profit", num: 1, f: r => `<span class="${(r.profit || 0) < 0 ? "neg" : "pos"}">${money(r.profit)}</span>` },
      { t: "Рентаб.", k: "profitability", num: 1, f: r => pct(r.profitability, 1) },
      { t: "Реализация", k: "realisation", num: 1, f: r => `<span class="mut">${money(r.realisation)}</span>` },
      { t: "ДРР", k: "drr", num: 1, f: r => pct(r.drr, 1) },
    ], byc, { id: "t-cab", rerender: () => pageDash(true), rowClick: r => openCabinet(r) });

    const bb = d.by_brand.slice(0, 8), mb = Math.max(...bb.map(x => Math.abs(x.realisation || 0)), 1);
    table("#t-brand", [
      { t: "Бренд товара", k: "name", f: r => esc(r.name) },
      { t: "Арт.", k: "articles", num: 1, f: r => nf(r.articles) },
      { t: "Реализация", k: "realisation", num: 1, f: r => bar(r.realisation, mb) + " " + short(r.realisation) + " ₽" },
      { t: "Прибыль", k: "profit", num: 1, f: r => `<span class="${(r.profit || 0) < 0 ? "neg" : "pos"}">${short(r.profit)} ₽</span>` },
      { t: "Маржа", k: "margin", num: 1, f: r => pct(r.margin, 1) },
    ], bb, { id: "t-brand", rerender: () => pageDash(true) });

    const tm = (d.top_models || []).slice(0, 12), mt = Math.max(...tm.map(x => Math.abs(x.sales || 0)), 1);
    table("#t-topmodels", [
      { t: "Модель", k: "model", f: r => `<b>${esc(r.model)}</b>` },
      { t: "Каб.", k: "cabinets", num: 1, f: r => r.cabinets },
      { t: "Заказ", k: "orders_count", num: 1, f: r => nf(r.orders_count) },
      { t: "Выкуп", k: "sales_count", num: 1, f: r => nf(r.sales_count) },
      { t: "% вык.", k: "buyout_pct", num: 1, f: r => pct(r.buyout_pct, 1) },
      { t: "Продажи", k: "sales", num: 1, f: r => bar(r.sales, mt) + " " + short(r.sales) + " ₽" },
      { t: "К выводу", k: "to_transfer", num: 1, f: r => short(r.to_transfer) + " ₽" },
      { t: "% вывода", k: "payout_pct", num: 1, f: r => pct(r.payout_pct, 1) },
      { t: "Прибыль", k: "profit", num: 1, f: r => `<span class="${(r.profit || 0) < 0 ? "neg" : "pos"}">${short(r.profit)} ₽</span>` },
      { t: "Рентаб.", k: "profitability", num: 1, f: r => pct(r.profitability, 1) },
    ], tm, { id: "t-topmodels", rerender: () => pageDash(true),
             rowClick: r => openDrill(r.model) });

    table("#t-topart", [
      { t: "Артикул / код продавца", k: "article", f: r => `<b class="mono">${esc(r.article)}</b><div class="src">${esc(r.vendor_code || "")}</div>` },
      { t: "Каб.", k: "cabinet", f: r => `<span class="mp ${r.marketplace || ""}">${esc((r.cabinet || "").replace(/ (Ozon|WB|YM)$/, ""))}</span>` },
      { t: "Модель", k: "model", f: r => esc(r.model) },
      { t: "Заказ", k: "orders_count", num: 1, f: r => nf(r.orders_count) },
      { t: "Себестоимость/шт", k: "cost_per_piece", num: 1, f: r => money(r.cost_per_piece) +
          `<div class="src">${esc(r.cost_src || "")}</div>` },
      { t: "Продажи", k: "sales", num: 1, f: r => money(r.sales) },
      { t: "К выводу", k: "to_transfer", num: 1, f: r => money(r.to_transfer) },
      { t: "Прибыль", k: "profit", num: 1, f: r => `<span class="${(r.profit || 0) < 0 ? "neg" : "pos"}">${money(r.profit)}</span>` },
      { t: "Рентаб.", k: "profitability", num: 1, f: r => pct(r.profitability, 1) },
      { t: "Остаток", k: "stock_all", num: 1, f: r => nf(r.stock_all) },
    ], d.top_articles || [], { id: "t-topart", rerender: () => pageDash(true) });

    const DD = d.daily, wrap = $("#c-trend-wrap");
    if (d.daily_meta && d.daily_meta.stored) ST.span = d.daily_meta.stored;
    paintPeriod();
    if (!DD || !(DD.series || []).length) {
      wrap.style.display = "none";
    } else {
      wrap.style.display = "";
      smartChart("c-trend", "ch-metrics", DD, ST.trend);
      bindTrendControls(DD, "c-trend", "ch-metrics", ST.trend);
      const g = d.daily_meta || {};
      $("#ch-note").innerHTML = (g.gaps && g.gaps.length
        ? `<b>нет ${g.gaps.length} дн. из ${g.expected}</b> в этом окне (${g.gaps.slice(0, 4).join(", ")}${g.gaps.length > 4 ? "…" : ""}) — нажмите «⇓ суточные TS» в шапке<br>` : "") +
        `Суточные агрегаты TS (aggregated-view/day) отдаются по всему профилю кабинета — это база ` +
        `графиков, а не разрез по площадке. Загружено: ${g.stored ? g.stored[0] + " → " + g.stored[1] : "—"}` +
        ` · снимок артикулов TS: ${g.snapshot ? g.snapshot.join(" → ") : "—"} · прогноз: линейный тренд ×` +
        ` коэффициент дня недели (оценка для планирования, не факт)`;
    }
    const mn = $("#d-money-note");
    if (mn) {
      const pp = d.totals.payout_pct;
      mn.innerHTML = "Продажи — сумма с учётом СПП (то, что заплатил покупатель). "
        + "К выводу = продажи + компенсация СПП − комиссия площадки; % вывода = к выводу / продажи. "
        + "Рентабельность = прибыль / к выводу × 100%. Реализация — справочная величина TS. "
        + (pp && pp > 100
          ? `<b>% вывода ${pct(pp, 1)} — больше 100% это нормально:</b> Ozon и Яндекс Маркет `
            + "компенсируют продавцу СПП, и эта компенсация приходит сверх суммы продажи. "
            + "TS отдаёт «к выводу» только по WB (продажи − комиссия), по Ozon/ЯМ мы считаем сами "
            + "по проверенному тождеству «реализация = продажи + компенсация» (совпало на 100% строк)."
          : "По WB «к выводу» берём из TS, по Ozon/ЯМ считаем: продажи + компенсация − комиссия.");
    }
    paintDaysChart(d);
    drawMp(d);
  }

  /* график по дням из СВОЕЙ подневной базы: уважает фильтры, в отличие от агрегатов TS */
  const DAYS_METRICS = [
    { key: "sales", title: "Продажи", kind: "money" },
    { key: "to_transfer", title: "К выводу", kind: "money" },
    { key: "profit", title: "Прибыль", kind: "money" },
    { key: "orders_count", title: "Заказы", kind: "num" },
    { key: "sales_count", title: "Выкупы", kind: "num" },
    { key: "payout_pct", title: "% вывода", kind: "pct" },
    { key: "profitability", title: "Рентабельность", kind: "pct" },
    { key: "realisation", title: "Реализация", kind: "money" },
  ];
  function paintDaysChart(d) {
    const rows = d.daily_products || [], wrap = $("#c-days-wrap");
    if (!wrap) return;
    if (!rows.length) { wrap.style.display = "none"; return; }
    wrap.style.display = "";
    ST.daysTrend = ST.daysTrend || { mets: ["sales", "to_transfer", "profit"], grain: "daily" };
    const dd = { metrics: DAYS_METRICS, series: rows.map(r => ({ day: r.day, metrics: r })) };
    smartChart("c-days", "ch-days-metrics", dd, ST.daysTrend);
    const ps = d.period_sizes || {};
    $("#ch-days-note").innerHTML = `своя база: <b>${rows.length}</b> дн. из ${ps.days_asked || rows.length}` +
      ` · продажи — сумма строк артикулов за день (после СПП); к выводу — WB toTransfer TS,` +
      ` Ozon/ЯМ — продажи + компенсация СПП − комиссия · остатки в ряд не входят (они снимком)`;
  }
  const buyout = t => t.orders_count ? t.sales_count / t.orders_count * 100 : null;

  function stockBlock(t) {
    const row = (n, v, s) => `<div class="sr"><span>${n}</span><b>${nf(v)}</b><i>${s}</i></div>`;
    const rub = (n, v, s) => `<div class="sr"><span>${n}</span><b>${money(v)}</b><i>${s}</i></div>`;
    return row("ФБО всего", t.fbo, "на складе + в пути") +
      row("· на складе", t.fbo_wh, "можно продавать") +
      row("· в пути к клиенту", t.in_way_to, "уже продано") +
      row("· в пути обратно", t.in_way_from, "возвраты") +
      row("ФБС", t.fbs, "отгрузка со своего склада") +
      row("Свой склад", t.own_wh, "userWarehouse") +
      row("ИТОГО всего", t.stock_all, "ФБО + ФБС + свой") +
      row("ИТОГО доступно", t.available, "без «в пути»") +
      `<div class="hrz"></div>` +
      rub("Заморожено в складе", t.cap_cost, "капитализация по себестоимости · TS") +
      rub("· из них ФБС", t.fbs_cap_cost, "fbsCapitalizationByCost") +
      rub("То же по цене продажи", t.cap_price, "capitalizationByPrice") +
      `<div class="sub" style="margin-top:10px">темп за день (среднее TS): заказов ` +
      `<b>${nf(t.orders_per_day, 1)}</b> · выкупов <b>${nf(t.sales_per_day, 1)}</b></div>` +
      ((t.abc || []).length ? `<div class="row" style="margin-top:8px;gap:6px">
        <span class="mut">ABC от TS (profitAbc):</span>` +
        t.abc.map(a => `<span class="tagx ${a.cls === "A" ? "ok" : a.cls === "C" ? "warn" : ""}">${a.cls}: ${nf(a.articles)} арт · ${short(a.profit)} ₽ приб.</span>`).join("") +
        `</div>` : "") +
      (t.unlinked ? `<div class="sub" style="margin-top:6px">карточек без связки (isLinkable=false): <b>${nf(t.unlinked)}</b></div>` : "");
  }

  function cmpBlock(t, k, d) {
    const delta = d.delta_kpi, br = d.profit_bridge;
    const r = (n, a, b, d, fmt) => `<tr><td style="text-align:left">${n}</td>
      <td class="num">${fmt(a)}</td><td class="num mut">${fmt(b)}</td>
      <td class="num ${Math.abs(d || 0) < 0.51 ? "pos" : "warn"}">${fmt(d)}</td></tr>`;
    const m = x => money(x), p = x => nf(x);
    return `<div class="sub" style="margin-top:14px">сверка среза с KPI кабинета TS (<b>main/stats</b>) — при пустых фильтрах обязана сходиться</div>
      <table class="t"><thead><tr><th>Метка</th><th class="num">Σ строк</th><th class="num">KPI TS</th><th class="num">Δ</th></tr></thead>
      <tbody>${r("Реализация", t.realisation, k.realisation, delta.realisation, m)}
      ${r("Прибыль", t.profit, k.profit, delta.profit, m)}
      ${r("Заказы", t.orders_count, k.ordersCount, (t.orders_count || 0) - (k.ordersCount || 0), p)}
      ${r("Выкупы", t.sales_count, k.salesCount, (t.sales_count || 0) - (k.salesCount || 0), p)}
      ${r("Остаток (ФБО)", t.fbo, k.stockBalance, (t.fbo || 0) - (k.stockBalance || 0), p)}</tbody></table>
      <div class="src">маржа ${pct(t.margin, 2)} · ДРР ${pct(t.drr, 2)} · % выкупа ${pct(buyout(t))} — посчитаны из Σ строк;
      KPI кабинета даёт TS сам: маржа ${pct(k.marginality, 2)}, ДРР ${pct(k.drr, 2)}, выкуп ${pct(k.averageRedemption, 2)}</div>` + bridgeBlock(br);
  }

  // «Прибыль по строкам TS» = P&L-водопад main/stats. Σ водопада == KPI profit точно,
  // а Σ по артикулам меньше: часть строк TS не раскладывает по SKU. Мост это и показывает.
  function bridgeBlock(br) {
    if (!br) return "";
    const rows = (br.lines || []).map(l => `<tr><td style="text-align:left">${esc(l.title)}
        ${l.attributed ? "" : "<span class=\"src\">не делится по SKU</span>"}</td>
        <td class="num ${l.amount < 0 ? "neg" : "pos"}">${money(l.amount)}</td></tr>`).join("");
    return `<div class="sub" style="margin-top:14px">Прибыль: мост «артикулы → итог TS»
      (<b>main/stats waterfall</b>, Σ строк = KPI)</div>
      <div class="kpis sm">
        <div class="kpi"><div class="kn">Σ по артикулам</div><div class="kv">${money(br.articles_profit)}</div>
          <div class="ks">поле profit по строкам TS</div></div>
        ${(br.unattributed || []).map(u => `<div class="kpi"><div class="kn">${esc(u.title)}</div>
          <div class="kv">${money(u.amount)}</div><div class="ks">только итогом по кабинету</div></div>`).join("")}
        <div class="kpi"><div class="kn">Прочие расхождения</div><div class="kv">${money(br.residual)}</div>
          <div class="ks">как TS разложил расходы по SKU</div></div>
        <div class="kpi ok"><div class="kn">= Прибыль KPI TS</div><div class="kv">${money(br.kpi_profit)}</div>
          <div class="ks">водопад сходится: ${money(br.waterfall_sum)}</div></div>
      </div>
      <table class="t"><thead><tr><th>Строка P&L TS</th><th class="num">Сумма</th></tr></thead>
      <tbody>${rows}</tbody></table>
      <div class="src">Дашборд считает прибыль по Σ строк артикулов — это консервативнее итога TS
      ровно на ${money(Math.abs(br.articles_profit - br.kpi_profit))}: столько TS отдаёт в общий итог
      кабинета, но не раскладывает по SKU.</div>`;
  }

  function openCabinet(r) {
    modal("Кабинет " + r.name, `<div class="sub">срез по строкам TS · артикулов ${nf(r.articles)}</div>
      <div class="kpis sm">${[["Реализация", money(r.realisation)], ["Продажи", money(r.sales)],
        ["Прибыль", money(r.profit)], ["Маржа", pct(r.margin)], ["ДРР", pct(r.drr)],
        ["Заказы", nf(r.orders_count)], ["Выкупы", nf(r.sales_count)],
        ["Остаток", nf(r.stock_all)], ["ФБО", nf(r.fbo)], ["ФБС", nf(r.fbs)]].map(([n, v]) =>
        `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div></div>`).join("")}</div>`);
  }

  function drawTrend() {
    get("/api/summary").then(s => {
      const days = (s.trend || []).slice().reverse();
      if (!days.length) return;
      mk("c-trend", { type: "line", data: { labels: days.map(d => (d.date || "").slice(8) + "." + (d.date || "").slice(5, 7)),
        datasets: [{ label: "Реализация", data: days.map(d => d.realisation), borderColor: css("--accent"),
          backgroundColor: "transparent", tension: .32, borderWidth: 2, pointRadius: 0 },
          { label: "Прибыль", data: days.map(d => d.profit), borderColor: css("--ok"),
            backgroundColor: "transparent", tension: .32, borderWidth: 2, pointRadius: 0 }] },
        options: opt() });
    }).catch(() => {});
  }

  function drawMp(d) {
    const rows = d.by_marketplace.filter(x => x.name !== "—");
    mk("c-mp", { type: "bar", data: { labels: rows.map(r => MP_LABEL[r.name] || r.name),
      datasets: [{ label: "Реализация", data: rows.map(r => r.realisation), backgroundColor: css("--accent"), borderRadius: 6 },
        { label: "Прибыль", data: rows.map(r => r.profit), backgroundColor: css("--ok"), borderRadius: 6 }] },
      options: opt(true) });
  }

  /* ══ МОДЕЛИ ═══════════════════════════════════════════════════════ */
  let MD = null;
  function periodBadge(d, sel) {
    const ps = (d && d.period_sizes) || {}, e = $(sel);
    if (!e || !ps.asked) return;
    const txt = ps.recalc
      ? `⏱ период ${esc((ps.asked || []).join(" → "))}: ${ps.matched} артикулов пересчитаны по размерам TS`
      : `⏱ за ${esc((ps.asked || []).join(" → "))} размерных строк в базе нет — цифры из снимка`;
    e.innerHTML += ` <span class="pbadge ${ps.recalc ? "ok" : "bad"}" title="${esc(ps.how || "")}">${txt}</span>`;
  }

  async function pageModels(force) {
    // пустое локальное поле = «фильтр из шапки», а не «сбросить фильтр» (был баг: выбрал
    // Ивет в шапке, перешёл в «Модели» — и видел все модели)
    const local = ($("#m-q").value || "").trim();
    const q = local || ST.q || "", min = $("#m-min").value || 0;
    MD = await get("/api/models" + qs({ q: q, min_orders: min, limit: 200 }));
    $("#m-count").textContent = `моделей: ${nf(MD.n)}${MD.n > MD.rows.length ? " · показано " + MD.rows.length : ""}`;
    periodBadge(MD, "#m-count");
    const cols = [
      { t: "Модель · кабинет", f: r => r._kind === "t"
          ? `<b>${esc(r.model)}</b>${r.variants > 1 ? `<span class="tagx warn" title="в данных ${r.variants} написания одной модели — свёрнуты по регистру">${r.variants} написания</span>` : ""}<div class="src">ИТОГО${r.colors ? " · " + nf(r.colors) + " цв · " + nf(r.sizes) + " разм · " + nf(r.articles) + " SKU" : ""}
            <button class="ghost sm" data-drill="${esc(r.model)}">цвета → размеры</button></div>`
          : `<span class="ind"><span class="mp ${esc(r.marketplace || "")}">${esc(r.cabinet || "")}</span></span>` },
      { t: "Заказ", k: "orders_count", num: 1, f: r => nf(r.orders_count) },
      { t: "Выкуп", k: "sales_count", num: 1, f: r => nf(r.sales_count) },
      { t: "% выкупа", k: "buyout_pct", num: 1, f: r => pct(r.buyout_pct, 1) },
      { t: "Продажи", k: "sales", num: 1, f: r => money(r.sales) },
      { t: "К выводу", k: "to_transfer", num: 1, f: r => money(r.to_transfer) },
      { t: "% вывода", k: "payout_pct", num: 1, f: r => pct(r.payout_pct, 1) },
      { t: "Прибыль", k: "profit", num: 1, f: r => `<span class="${(r.profit || 0) < 0 ? "neg" : "pos"}">${money(r.profit)}</span>` },
      { t: "Рентаб.", k: "profitability", num: 1, f: r => pct(r.profitability, 1) },
      { t: "Реализация", k: "realisation", num: 1, f: r => `<span class="mut">${money(r.realisation)}</span>` },
      { t: "Маржа", k: "margin", num: 1, f: r => pct(r.margin, 1) },
      { t: "Реклама", k: "advertising", num: 1, f: r => money(r.advertising) },
      { t: "Себестоимость/шт", k: "cost_per_piece", num: 1, f: r => money(r.cost_per_piece) +
          `<div class="src">${esc(r.cost_src || "")}${r.cost_no ? " · нет у " + nf(r.cost_no) : ""}</div>` },
      { t: "Остаток", k: "stock_all", num: 1, f: r => nf(r.stock_all) },
      { t: "Деньги в остатке", k: "cap_cost", num: 1, f: r => money(r.cap_cost) },
      { t: "ABC (TS)", num: 1, f: r => esc(r.abc || "—") },
      { t: "За всё время", num: 1, f: r => r.cum_profit_last == null ? "—" : money(r.cum_profit_last) +
          `<div class="src">cumulative_profit TS</div>` },
      { t: "ФБО", num: 1, f: r => nf(r.fbo) },
      { t: "· склад", num: 1, f: r => nf(r.fbo_wh) },
      { t: "ФБС", num: 1, f: r => nf(r.fbs) },
      { t: "в пути →", num: 1, f: r => nf(r.in_way_to) },
      { t: "← обратно", num: 1, f: r => nf(r.in_way_from) },
    ];
    const flat = [];
    MD.rows.forEach(m => {
      flat.push(Object.assign({}, m.total, { _kind: "t", model: m.model, cabinet: m.model,
                                             _cls: "tot", _model: m.model }));
      m.by_cabinet.forEach(c => flat.push(Object.assign({ _kind: "c", _model: m.model,
                                                          model: m.model }, c)));
    });
    const mnote = $("#m-note");
    if (mnote) {
      const byGtin = MD.rows.filter(r => ((r.total || {}).linked || "").indexOf("GTIN") >= 0).length;
      mnote.innerHTML = "Модель одна на все площадки. Сначала — сверка по <b>штрихкоду GTIN</b> (46…): "
        + "один и тот же баркод на Ozon, WB и в 1С — это одна вещь; сейчас по баркоду склеено <b>" + byGtin +
        "</b> из " + MD.rows.length + " моделей. Где баркода ещё нет — склейка по имени модели и цвету "
        + "(регистр, ё/е, дефисы и пробелы не важны, числовой хвост «Фрида-3» остаётся частью модели). "
        + "Штрихкоды докачиваются из кабинетов сами — вкладка «Штрихкоды · база знаний». Поиск в шапке действует и здесь.";
    }
    const t = table("#t-models", cols, flat, { id: "t-models", rerender: () => pageModels(true),
      rowClick: r => openDrill(r._kind === "t" ? r.model : r._model, r._kind === "t" ? "" : r.cabinet) });
    // ИТОГО — строка решения; под ней сразу строки по кабинетам (как на скрине коллег).
    // Клик по ИТОГО сворачивает/разворачивает кабинеты этой модели.
    $$("tr.tot", t).forEach(tr => { tr.onclick = (ev) => {
      if (ev && ev.target && /BUTTON|A/.test(ev.target.tagName)) return;      // клик по кнопке — не сворачивание
      tr.classList.toggle("shut");
      let n = tr.nextElementSibling;
      while (n && !n.classList.contains("tot")) { n.style.display = tr.classList.contains("shut") ? "none" : ""; n = n.nextElementSibling; }
    }; });
    $$("button[data-drill]", t).forEach(b => b.onclick = () => openDrill(b.dataset.drill));
  }

  /* ══ ОСТАТКИ ══════════════════════════════════════════════════════ */
  let SK = null, SK_SORT = "stock_all";
  async function pageStocks() {
    SK = await get("/api/stocks" + qs({ sort: SK_SORT }));
    $("#s-title").textContent = ST.locked ? "Остатки · " + MP_LABEL[ST.mps[0]] : "Остатки · все площадки";
    $("#s-count").textContent = `артикулов с запасом: ${nf(SK.n)}`;
    periodBadge(SK, "#s-count");
    const t = SK.totals;
    $("#s-kpis").innerHTML = [["ФБО всего", t.fbo], ["· на складе", t.fbo_wh], ["· в пути к клиенту", t.in_way_to],
      ["· в пути обратно", t.in_way_from], ["ФБС", t.fbs], ["Свой склад", t.own_wh],
      ["ВСЕГО", t.stock_all], ["Доступно", t.available]].map(([n, v]) =>
      `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${nf(v)}</div></div>`).join("") +
      [["Заморожено по себестоимости", money(t.cap_cost), "capitalizationByCost · TS"],
       ["Заморожено по цене продажи", money(t.cap_price), "capitalizationByPrice · TS"],
       ["· в ФБС", money(t.fbs_cap_cost), "fbsCapitalizationByCost"]].map(([n, v, srcc]) =>
      `<div class="kpi"><div class="kn">${n}</div><div class="kv">${v}</div><div class="ks">${srcc}</div></div>`).join("");
    $("#s-dead").innerHTML = `${nf(SK.dead.articles)} артикулов
      <div class="sub">${nf(SK.dead.stock)} шт на складе без единого выкупа за период</div>
      <div class="big">${money(SK.totals.dead_cap_cost)}</div>
      <div class="sub">заморожено по себестоимости</div>`;
    const cb = SK.by_cabinet || [];
    table("#t-stockcab", [{ t: "Кабинет", k: "name", f: r => esc(r.name) },
      { t: "Арт.", k: "articles", num: 1, f: r => nf(r.articles) },
      { t: "Остаток", k: "stock_all", num: 1, f: r => nf(r.stock_all) },
      { t: "ФБО", k: "fbo", num: 1, f: r => nf(r.fbo) },
      { t: "ФБС", k: "fbs", num: 1, f: r => nf(r.fbs) }], cb,
      { id: "t-stockcab", rerender: () => pageStocks() });
    const mk = (rows) => table("#t-def", [{ t: "Модель", k: "model", f: r => esc(r.model) },
      { t: "Дней", k: "days_cover", num: 1, f: r => nf(r.days_cover, 1) },
      { t: "Доступно", k: "available", num: 1, f: r => nf(r.available) },
      { t: "Остаток", k: "stock_all", num: 1, f: r => nf(r.stock_all) },
      { t: "Выкуп/день", k: "sales_per_day", num: 1, f: r => nf(r.sales_per_day != null ? r.sales_per_day : (r.sales_count || 0) / 14, 1) }],
      rows.slice(0, 12), { id: "t-def", rerender: () => pageStocks(), rowClick: r => openDrill(r.model) });
    mk(SK.deficit || []);
    const cols = [
      { t: "Модель / код", k: "model", f: r => `<b>${esc(r.model)}</b><div class="src mono">${esc(r.vendor_code || "")} · ${esc(r.article)}</div>` },
      { t: "Каб.", k: "cabinet", f: r => `<span class="mp ${r.marketplace || ""}">${esc(r.cabinet || "")}</span>` },
      { t: "Себестоимость/шт", k: "cost_per_piece", num: 1, f: r => money(r.cost_per_piece) +
          `<div class="src">${esc(r.cost_src || "")}</div>` },
      { t: "Всего", k: "stock_all", num: 1, f: r => nf(r.stock_all) },
      { t: "Деньги в остатке", k: "cap_cost", num: 1, f: r => money(r.cap_cost) },
      { t: "ФБО", k: "fbo", num: 1, f: r => nf(r.fbo) },
      { t: "ФБО склад", k: "fbo_wh", num: 1, f: r => nf(r.fbo_wh) },
      { t: "ФБС", k: "fbs", num: 1, f: r => nf(r.fbs) },
      { t: "Свой", k: "own_wh", num: 1, f: r => nf(r.own_wh) },
      { t: "в пути →", k: "in_way_to", num: 1, f: r => nf(r.in_way_to) },
      { t: "← обратно", k: "in_way_from", num: 1, f: r => nf(r.in_way_from) },
      { t: "Выкуп шт", k: "sales_count", num: 1, f: r => nf(r.sales_count) },
      { t: "Скорость/день", k: "sales_per_day", num: 1, f: r => (r.sales_per_day == null ? nf((r.sales_count || 0) / 14, 2) + "*" : nf(r.sales_per_day, 2)) +
          `<div class="src">${esc(r.rate_src || "TS")}</div>` },
      { t: "Дней покрытия", k: "days_cover", num: 1, f: r => (r.days_cover == null ? "—" :
        `<span class="${r.days_cover < 7 ? "neg" : r.days_cover > 60 ? "warn" : "pos"}">${nf(r.days_cover, 1)}</span>`) },
    ];
    table("#t-stock", cols, SK.rows, { sort: SK_SORT, id: "t-stock",
      sortBy: k => { SK_SORT = k; pageStocks(); },
      rowClick: r => openDrill(r.model, r.cabinet) });
  }

  /* ══ ЮНИТ-ЭКОНОМИКА (Ozon) ════════════════════════════════════════ */
  let UN = null;
  async function pageUnit() {
    const q = ($("#u-q").value || "").trim();
    ST.goal = parseFloat($("#u-goal").value) || 20;
    UN = await get("/api/unit" + qs({ q: q }));
    periodBadge(UN, "#u-note");
$("#u-note").innerHTML = esc(UN.note) + ` · моделей ${nf(UN.n)}` +
      `<br><b>Планировщик:</b> поле «новая цена» — цена ДО СПП, то есть та, по которой TS считает
       реализацию (выручка на выкупленную штуку). Что-if линейный: меняются только выручка и её доля
       комиссии (доля берётся из факта TS), логистика/хранение/реклама остаются как в TS.
       Это оценка для решения, не пересчёт TrueStats.
       <br><b>Себестоимость/шт</b> — поле <span class="mono">cost</span> строки артикула TS
       (${nf((UN.rows || []).filter(r => r.cost_src === "TS cost").length)} моделей из ${nf(UN.n)});
       прибыль при этом берётся из TS как есть — она её уже учитывает.
       Клик по строке — разбивка по цветам, затем по размерам (по возрастанию).`;
    const t = UN.totals;
    $("#u-kpis").innerHTML = [["Заказы", nf(t.orders_count)], ["Реализация", money(t.realisation)],
      ["Выкупы", nf(t.sales_count)], ["% выкупа", pct(t.buyout_pct)], ["Реклама", money(t.advertising)],
      ["ДРР", pct(t.drr, 2)], ["Остаток", nf(t.stock_all)], ["Доступно", nf(t.available)]].map(([n, v]) =>
      `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div></div>`).join("");

    const cols = [
      { t: "Модель", f: r => `<b>${esc(r.model)}</b>${r.variants > 1 ? `<span class="tagx warn">${r.variants} нап.</span>` : ""}<div class="src">${esc(r.brand || "")}${r.group ? " · " + esc(r.group) : ""} · ${nf(r.colors)} цв · ${nf(r.sizes)} разм · ${nf(r.articles)} SKU</div>` },
      { t: "Заказ", k: "orders_count", num: 1, f: r => nf(r.orders_count) },
      { t: "Выкуп", k: "sales_count", num: 1, f: r => nf(r.sales_count) },
      { t: "% вык.", k: "buyout_pct", num: 1, f: r => pct(r.buyout_pct, 1) },
      { t: "Реализация", k: "realisation", num: 1, f: r => money(r.realisation) },
      { t: "Цена до СПП", k: "price_before_spp", num: 1, f: r => money(r.price_before_spp) },
      { t: "Цена до СПП (база реализации)", k: "revenue_per_piece", num: 1, f: r => money(r.revenue_per_piece) +
          (r.price_before_spp && Math.abs(r.price_before_spp - (r.revenue_per_piece || 0)) > 1
            ? `<div class="src">средняя по карточкам ${money(r.price_before_spp)}</div>` : "") },
      { t: "Цена после СПП", k: "price_after_spp", num: 1, f: r => money(r.price_after_spp) },
      { t: "Себестоимость/шт", k: "cost_per_piece", num: 1, f: r => money(r.cost_per_piece) +
          `<div class="src">${esc(r.cost_src || "")}${r.cost_no ? " · нет у " + nf(r.cost_no) + " арт." : ""}</div>` },
      { t: "Себест. на выкупленные", k: "cost_bought", num: 1, f: r => money(r.cost_bought) +
          (r.cost_of_sales ? `<div class="src">TS costOfSales ${short(r.cost_of_sales)} ₽</div>` : "") },
      { t: "Прибыль", k: "payout_like", num: 1, f: r => `<span class="${(r.payout_like || 0) < 0 ? "neg" : "pos"}">${money(r.payout_like)}</span>` },
      { t: "Прибыль/шт", k: "profit_per_piece", num: 1, f: r => money(r.profit_per_piece) },
      { t: "Маржа", k: "margin", num: 1, f: r => pct(r.margin, 1) },
      { t: "ДРР", k: "drr", num: 1, f: r => pct(r.drr, 2) },
      { t: "Комиссия, % цены", k: "commission_share", num: 1, f: r => pct(r.commission_share, 1) },
      { t: "ROI", k: "roi", num: 1, f: r => nf(r.roi, 1) },
      { t: "ABC (TS)", k: "abc", num: 1, f: r => esc(r.abc || "—") },
      { t: "Карточек без связки", k: "unlinked", num: 1, f: r => r.unlinked ? `<span class="warn">${nf(r.unlinked)}</span>` : "0" },
      { t: "Остаток", k: "stock_all", num: 1, f: r => nf(r.stock_all) },
      { t: "Доступно", k: "available", num: 1, f: r => nf(r.available) },
      { t: "Дней", k: "days_cover", num: 1, f: r => (r.days_cover == null ? "—" : `<span class="${r.days_cover < 7 ? "neg" : r.days_cover > 60 ? "warn" : ""}">${nf(r.days_cover, 1)}</span>`) },
      { t: "НОВАЯ ЦЕНА", cls: "plan", f: r => `<input class="inp price" type="number" step="1" data-m="${esc(r.model)}"
          title="${r.revenue_per_piece ? "сейчас " + money(r.revenue_per_piece) + " на выкупленную штуку (цена до СПП)" : "базы нет"}"
          placeholder="${r.revenue_per_piece == null ? "—" : Math.round(r.revenue_per_piece)}">` },
      { t: "Прибыль/шт @ новой цене", cls: "plan", num: 1, f: r => { const w = whatif(r); return w ? `<span class="${w.pps >= 0 ? "pos" : "neg"}">${money(w.pps)}</span>` : "—"; } },
      { t: "Маржа @ цена", cls: "plan", num: 1, f: r => { const w = whatif(r); return w ? pct(w.margin, 1) : "—"; } },
      { t: `Цена под цель ${ST.goal}%`, cls: "plan", num: 1, f: r => { const g = goalPrice(r); return g == null ? "—" : `<b class="mono">${money(g)}</b>`; } },
    ];
    const tt = table("#t-unit", cols, UN.rows, { id: "t-unit", rerender: () => pageUnit(),
      rowClick: r => openDrill(r.model) });
    $$("th.srt", tt).forEach(th => th.title += " · клик по строке — разбивка по цветам и размерам");
    $$("input.price", tt).forEach(i => {
      i.value = ST.plan[i.dataset.m] != null ? ST.plan[i.dataset.m] : "";
      i.oninput = () => { const v = parseFloat(i.value);
        if (isNaN(v)) delete ST.plan[i.dataset.m]; else ST.plan[i.dataset.m] = v;
        savePlan(); rerenderUnit(); };
    });
  }
  function rerenderUnit() {
    // перерисовка только числовых колонок — чтобы фокус в поле не терялся
    const rows = $$("#t-unit tbody tr");
    rows.forEach((tr, i) => { const r = UN.rows[i]; if (!r) return;
      const w = whatif(r), g = goalPrice(r);
      const c = tr.children;
      if (c.length >= 4) {
        c[c.length - 3].innerHTML = w ? `<span class="${w.pps >= 0 ? "pos" : "neg"}">${money(w.pps)}</span>` : "—";
        c[c.length - 2].innerHTML = w ? pct(w.margin, 1) : "—";
        c[c.length - 1].innerHTML = g == null ? "—" : `<b class="mono">${money(g)}</b>`;
      } });
  }
  /* Что-if. Линейная оценка: меняется только выручка и комиссия (% от неё), остальные
     расходы TS берём как факт на штуку. Это НЕ пересчёт TS — это модель решения,
     поэтому она подписана отдельно и в export попадает как «оценка». */
  function whatif(r) {
    const p = ST.plan[r.model];
    if (p == null || !r.sales_count || !r.realisation) return null;
    const R = r.revenue_per_piece;                         // выручка на выкупленную шт = цена до СПП
    const k = (r.commission_share || 0) / 100;
    const P0 = r.profit_per_piece != null ? r.profit_per_piece : (r.payout_like / r.sales_count);
    const pps = P0 + (p - R) * (1 - k);
    return { pps, margin: p ? pps / p * 100 : null, dR: p - R };
  }
  function goalPrice(r) {
    if (!r.realisation || !r.sales_count) return null;
    const R = r.revenue_per_piece, k = (r.commission_share || 0) / 100;
    const P0 = r.profit_per_piece != null ? r.profit_per_piece : (r.payout_like / r.sales_count);
    const m = ST.goal / 100, den = 1 - k - m;
    if (den <= 0) return null;
    const g = (R * (1 - k) - P0) / den;
    return g > 0 ? Math.round(g) : null;
  }
  const savePlan = () => localStorage.setItem("mvd-price-plan", JSON.stringify(ST.plan));

  function exportPlan() {
    if (!UN) return;
    const head = ["Модель", "Цвета", "Размеры", "SKU", "Заказ_шт", "Выкуп_шт", "Выкуп_%",
      "Реализация_₽", "Цена_до_СПП(база_реализации)", "Цена_средняя_до_СПП", "Цена_после_СПП",
      "Себестоимость_шт", "Комиссия_%",
      "Остаток", "Доступно", "Дней_покрытия", "НОВАЯ_ЦЕНА_до_СПП", "ОЦЕНКА_прибыль_шт", "ОЦЕНКА_маржа_%",
      "Цена_под_цель", "Изменена"];
    const rows = UN.rows.map(r => { const w = whatif(r), g = goalPrice(r), p = ST.plan[r.model];
      return [r.model, r.colors, r.sizes, r.articles, r.orders_count, r.sales_count, r.buyout_pct,
        r.realisation, r.revenue_per_piece, r.price_before_spp, r.price_after_spp,
        r.cost_per_piece, r.commission_share,
        r.stock_all, r.available, r.days_cover, p == null ? "" : p, w ? Math.round(w.pps) : "",
        w ? Math.round(w.margin * 10) / 10 : "", g == null ? "" : g, p == null ? "нет" : "да"]; });
    const csv = [head].concat(rows).map(a => a.map(v => v == null ? "" : String(v).replace(/;/g, ",")).join(";")).join("\r\n");
    const a = el("a"); a.href = URL.createObjectURL(new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8" }));
    a.download = "MVD_план_цен_Ozon_" + new Date().toISOString().slice(0, 10) + ".csv"; a.click();
  }

  /* ══ АНАЛИТИКА КАРТОЧЕК — только из API кабинета (в TS этого нет) ═══ */
  let CT = null, CTIMER = null;
  async function pageCards() {
    const mp = ST.mps[0] || "Ozon", days = $("#c-days").value;
    CT = await get("/api/cards" + qs({ mp: mp, days: days }));
    $("#c-title").textContent = "Аналитика карточек · " + (MP_LABEL[mp] || mp);
    if (CT.empty) {
      $("#c-kpis").innerHTML = "";
      $("#c-metrics").innerHTML = "";
      const ch = $("#c-chart"); if (ch) ch.style.display = "none";
      const cc = charts["c-chart"]; if (cc) { cc.destroy(); delete charts["c-chart"]; }
      $("#c-funnel").innerHTML = `<div class="sub">${esc(CT.how || "истории ещё нет")}</div>
        <div class="row" style="margin-top:10px"><a class="ghost sm btnlike" style="cursor:pointer;text-decoration:underline" id="c-tokeys">→ открыть «Синхронизация · ключи кабинетов»</a></div>`;
      $("#c-cov").textContent = CT.asked && CT.asked[0]
        ? `просили ${CT.asked[0]} → ${CT.asked[1]} · в базе ${CT.stored_window ? CT.stored_window.join(" → ") : "пусто"}` : "";
      $("#c-note").innerHTML = `<b>${esc(MP_LABEL[ST.mps[0]] || ST.mps[0])}:</b> ${esc(CT.how || "нет данных")} ·
        TrueStats этих метрик не отдаёт, выдумывать не будем — блок пуст, пока есть ключ и источник.`;
      $("#c-status").textContent = "";
      table("#t-cards", [{ t: "—" }], []);
      const lk = $("#c-tokeys");
      if (lk) lk.onclick = () => go(NAV.find(x => x.key === "common"), { page: "sync" });
      return;
    }

    const t = CT.totals;
    $("#c-kpis").innerHTML = [["Показы", nf(t.views)], ["Переходы", nf(t.sessions)],
      ["CTR карточки", pct(t.ctr, 1)], ["В корзину", nf(t.tocart)], ["Конверсия в корзину", pct(t.cart_rate, 2)],
      ["Заказы (поведение)", nf(t.orders_units)], ["Из поиска", nf(t.sessions_search)],
      ["SKU в истории", nf(CT.skus)], ["Дней накоплено", nf(CT.stored_days)]].map(([n, v]) =>
      `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div></div>`).join("");
    $("#c-note").innerHTML = esc(CT.note) + ` · окно ${CT.window[0]} → ${CT.window[1]}` +
      (CT.last_run ? ` · последняя загрузка ${esc(CT.last_run)}` : "");
    const mx = Math.max(t.views || 1, 1);
    $("#c-funnel").innerHTML = [["Показы", t.views, "--accent"], ["Переходы в карточку", t.sessions, "--ozon"],
      ["Добавления в корзину", t.tocart, "--wb"], ["Заказы (шт, поведение)", t.orders_units, "--ok"]]
      .map(([n, v, col]) => `<div class="sr"><span>${n}</span><b>${nf(v)}</b>
        <i>${t.views ? nf((v || 0) / t.views * 100, 2) + "% показов" : "—"}</i></div>
        <div class="mini" style="width:100%;display:block;height:5px;margin:2px 0 8px">
          <i style="width:${(v || 0) / mx * 100}%;background:var(${col})"></i></div>`).join("");
    // ряд карточки приводим к тому же виду, что и суточный ряд TS, — график один на всё
    const CMET = [["views", "Показы", "count"], ["sessions", "Переходы", "count"],
      ["sessions_search", "Переходы из поиска", "count"], ["tocart", "В корзину", "count"],
      ["orders_units", "Заказы, шт", "count"], ["ctr", "CTR, %", "pct"],
      ["cart_rate", "Корзина / переход, %", "pct"], ["analytics_revenue", "Выручка кабинета", "money"]];
    const cdd = {
      metrics: CMET.filter(([k]) => (CT.series || []).some(r => r[k] != null))
        .map(([k, title, kind]) => ({ key: k, title, kind })),
      series: (CT.series || []).map(r => ({ day: r.day, metrics: Object.fromEntries(CMET.map(([k]) => [k, r[k]])) })),
      prev_series: (CT.prev_series || []).map(r => ({ day: r.day, metrics: Object.fromEntries(CMET.map(([k]) => [k, r[k]])) })),
      forecast: CT.forecast || {},
    };
    if (!ST.cards.mets) ST.cards.mets = ["views", "sessions", "tocart"];
    // WB v3 показов не отдаёт: не держим в выбранном нулевую метрику
    ST.cards.mets = ST.cards.mets.filter(m => cdd.metrics.some(x => x.key === m));
    if (!ST.cards.mets.length) ST.cards.mets = cdd.metrics.slice(0, 3).map(x => x.key);
    smartChart("c-chart", "c-metrics", cdd, ST.cards);
    $$("#scr-cards .chip.tgc").forEach(b => b.onclick = () => { b.classList.toggle("on");
      ST.cards[b.dataset.t] = b.classList.contains("on"); smartChart("c-chart", "c-metrics", cdd, ST.cards); });
    $("#c-cov").innerHTML = `окно <b>${CT.window[0]} → ${CT.window[1]}</b> · дней в окне ${nf(CT.days_present)}/${nf(CT.days_expected)}` +
      (CT.gaps && CT.gaps.length ? ` · <span class="warn">нет ${CT.gaps.length} дн.</span>` : "") +
      (CT.prev_window ? ` · сравнение с ${CT.prev_window[0]} → ${CT.prev_window[1]}` : "") +
      ` · всего в базе: ${nf(CT.stored_days)} дн. (${CT.stored_window[0]} → ${CT.stored_window[1]})`;
    table("#t-cards", [
      { t: "Карточка", k: "name", f: r => `<b>${esc((r.name || "").slice(0, 54))}</b><div class="src mono">SKU ${esc(r.sku)} · ${nf(r.days)} дн.</div>` },
      { t: "Показы", k: "views", num: 1, f: r => nf(r.views) },
      { t: "Переходы", k: "sessions", num: 1, f: r => nf(r.sessions) },
      { t: "CTR", k: "ctr", num: 1, f: r => pct(r.ctr, 1) },
      { t: "Корзина", k: "tocart", num: 1, f: r => nf(r.tocart) },
      { t: "В корзину, %", k: "cart_rate", num: 1, f: r => pct(r.cart_rate, 2) },
      { t: "Заказы", k: "orders_units", num: 1, f: r => nf(r.orders_units) },
      { t: "Заказ/корзина, %", k: "order_rate", num: 1, f: r => pct(r.order_rate, 2) },
      { t: "Из поиска", k: "sessions_search", num: 1, f: r => nf(r.sessions_search) },
    ], CT.top, { id: "t-cards", rerender: () => pageCards(), rowClick: r => openSku(r) });
    paintCards(await get("/api/cards/status"));
  }
  function paintCards(cs) {
    const j = cs.job || {};
    $("#c-status").innerHTML = j.running
      ? `загрузка… ${j.done}/${j.total} кабинет-дней · запросов ${j.calls} · значений ${nf(j.rows)}`
      : j.error ? `<span style="color:var(--bad)">последняя загрузка: ${esc(j.error)}</span>`
      : (cs.by_marketplace || []).map(m => `${m.marketplace}: ${nf(m.skus)} SKU · ${m.days} дн. (${m.a} → ${m.b})`).join(" · ") || "истории нет";
    $("#c-load").disabled = !!j.running;
    $("#c-load").textContent = j.running ? "⏳ грузится…" : "⇓ Загрузить историю";
  }
  async function loadCards() {
    await post("/api/cards/sync", { days: +$("#c-days").value || 14,
      from: (ST.period || {}).from, to: (ST.period || {}).to });
    clearInterval(CTIMER);
    CTIMER = setInterval(async () => {
      const cs = await get("/api/cards/status"); paintCards(cs);
      if (!cs.job.running) { clearInterval(CTIMER); pageCards(); }
    }, 2500);
  }

  /* ══ СИНХРОНИЗАЦИЯ / СВЕРКА / НАСТРОЙКИ ═══════════════════════════ */
  const LAYERS = [
    ["TrueStats · продажи, деньги, склад", "готов", "109 полей строки артикула, 91 KPI, 79 колонок по дням · 3041 артикул"],
    ["TrueStats · остатки по дням", "готово частично", "/warehouse/history лежит raw (14 дней из ~60): дневной ряд не показываем, пока не докачан"],
    ["TrueStats · P&L / РНП / план-факт / самовыкупы", "raw есть", "файлы в data/raw/live/extra/, витрины не построены"],
    ["Аналитика карточек (показы, переходы, корзины, избранное, позиция)", "не включено", "из TS не берётся — только прямые API кабинетов, ключи в dop/.env, нужен исторический склад"],
    ["1С", "ожидание", "файл от программистов; приёмник на iterparse готов"],
    ["Себестоимость", "в TS", "инструмент не нужен: поле cost строки артикула, здесь только просмотр"],
  ];
  /* ══ СИНХРОНИЗАЦИЯ — ОДИН ПУЛЬТ ═══════════════════════════════════════════
     Что качать (части) → за какой период (тот же календарь) → в каком режиме
     (только дыры / всё заново). Ниже: что уже лежит по дням, кто из кабинетов
     встал, история прогонов и файл журнала, который можно прислать в чат. */
  const SYNC_UI = { parts: null, mode: "gaps", panel: null, timer: null, onlyGaps: false };

  async function pageSync(force) {
    const P = await get("/api/sync/panel" + qs({}));
    SYNC_UI.panel = P;
    if (!SYNC_UI.parts) SYNC_UI.parts = (P.default_parts || []).slice();
    if (!SCAL) {
      SCAL = Cal({ btn: "#sy-cal", pop: "#sy-cal-pop", label: "#sy-cal-txt", presets: true,
        get: () => ST.period || {},
        onPick: (a, b) => { setPeriod(a, b, ""); paintPeriod(); HUBX = null; render(true); } });
    }
    if (ST.period) SCAL.set(ST.period.from, ST.period.to);
    syParts(P);
    syAuto(P.auto || {});
    syCabinets((P.health || {}).cabinets || []);
    syHistory(P.history || []);
    syProgress(P.progress || {});
    const h = P.health || {};
    const lab = $("#sy-run-lab");
    if (lab) lab.innerHTML = `период <b>${P.frm} → ${P.to}</b> · строк в базе ${nf(h.total_rows || 0)}` +
      ` · дыр ${h.gaps || 0}` + ((h.errors || []).length ? ` · <span class="bad">ошибок ${h.errors.length}</span>` : "");
    const pl = $("#sy-plan-lab");
    if (pl) pl.textContent = (P.plan && P.plan.need != null)
      ? `к загрузке частей: ${P.plan.need} из ${(P.plan.parts || []).length}` : "";
    const go = $("#sy-go");
    if (go) go.onclick = () => syRun(SYNC_UI.parts, SYNC_UI.mode);
    const gp = $("#sy-gaps");
    if (gp) gp.onclick = () => syRun(P.default_parts || ["ts_daily"], "gaps");
    const lt = $("#sy-last");
    if (lt) lt.onclick = () => {
      const to = dayAdd(iso(new Date()), -1), from = dayAdd(to, -2);
      setPeriod(from, to, ""); paintPeriod(); syRun(P.default_parts || ["ts_daily"], "gaps", from, to);
    };
    const rf = $("#sy-refresh");
    if (rf) rf.onclick = () => { HUBX = null; CAL.t = 0; pageSync(true); };
    const lg = $("#sy-log");
    if (lg) lg.onclick = () => { const a = el("a"); a.href = "/api/sync/log"; a.download = ""; a.click(); };
    const kc = $("#sy-keys-check");
    if (kc) kc.onclick = () => syCheckKeys(kc);
    const og = $("#sy-only-gaps");
    if (og) { og.checked = SYNC_UI.onlyGaps; og.onchange = () => { SYNC_UI.onlyGaps = og.checked; syFilterRows(); }; }
    $$("#sy-mode button").forEach(b => b.onclick = () => {
      SYNC_UI.mode = b.dataset.mode;
      $$("#sy-mode button").forEach(x => x.classList.toggle("on", x === b));
    });
    $$("#scr-sync .chip.pr").forEach(b => b.onclick = () => {
      presetPeriod(+b.dataset.days); HUBX = null; render(true);
    });
    pageCov();
    pageKeys();
    await pageHub(force);                       // матрица, готовность, разделы API, правки, доступы
    syFilterRows();
    const st = await get("/api/state").catch(() => ({ calls: [] }));
    const tc = $("#t-calls");
    if (tc) tc.innerHTML = `<thead><tr><th>Источник</th><th>Запрос</th><th>Файл</th></tr></thead><tbody>` +
      (st.calls || []).map(c => `<tr><td><span class="tagx">${esc(c.source)}</span></td>
        <td class="mono wrap">${esc(c.path || "")}<div class="src">${esc(c.fetched_at || "")}</div></td>
        <td class="mono mut">${esc(c.file || "—")}</td></tr>`).join("") + `</tbody>`;
    paintSync(await get("/api/sync/status").catch(() => ({})));
    if ((P.progress || {}).running) syPoll();
  }

  function syParts(P) {
    const box = $("#sy-parts"); if (!box) return;
    const plan = {}; ((P.plan || {}).parts || []).forEach(x => { plan[x.key] = x; });
    const groups = {};
    (P.parts || []).forEach(p => { (groups[p.group] = groups[p.group] || []).push(p); });
    box.innerHTML = Object.keys(groups).map(g =>
      `<div class="sy-grp"><div class="sy-gh">${esc(g)}</div>` + groups[g].map(p => {
        const on = SYNC_UI.parts.indexOf(p.key) >= 0, pl = plan[p.key] || {};
        const need = pl.skip ? `<span class="ok">всё есть</span>`
          : (pl.days_need != null ? `${pl.days_need} дн к загрузке` : "");
        return `<label class="sy-part${on ? " on" : ""}">
          <input type="checkbox" data-part="${p.key}"${on ? " checked" : ""}>
          <span class="sy-pt">${esc(p.title)}</span>
          <span class="sy-ph">${esc(p.hint)}</span>
          <span class="sy-pn">${need}</span></label>`;
      }).join("") + `</div>`).join("");
    $$("input[data-part]", box).forEach(i => i.onchange = () => {
      const k = i.dataset.part, at = SYNC_UI.parts.indexOf(k);
      if (i.checked && at < 0) SYNC_UI.parts.push(k);
      if (!i.checked && at >= 0) SYNC_UI.parts.splice(at, 1);
      const l = closest(i, ".sy-part"); if (l) l.classList.toggle("on", i.checked);
    });
  }

  async function syRun(parts, mode, from, to) {
    if (!parts || !parts.length) return toast("отметьте, что качать");
    const a = from || (ST.period || {}).from, b = to || (ST.period || {}).to;
    const go = $("#sy-go");
    if (go) { go.disabled = true; go.textContent = "⏳ запускаю…"; }
    const r = await post("/api/sync/run", { from: a, to: b, parts: parts, mode: mode });
    if (go) { go.disabled = false; go.textContent = "▶ Загрузить выбранное"; }
    if (!r.ok) return toast("не запустилось: " + JSON.stringify(r.data).slice(0, 140));
    toast(r.data && r.data.started === false ? "прогон уже идёт" : "Загрузка пошла — прогресс ниже");
    syPoll();
  }

  function syPoll() {
    clearInterval(SYNC_UI.timer);
    SYNC_UI.timer = setInterval(async () => {
      const p = await get("/api/sync/progress").catch(() => null);
      if (!p) return;
      syProgress(p);
      if (!p.running) {
        clearInterval(SYNC_UI.timer); SYNC_UI.timer = null;
        CAL.t = 0; HUBX = null;
        toast(p.error ? "Прогон завершён с ошибками: " + p.error : "Готово: данные загружены");
        pageSync(true);
      }
    }, 1800);
  }

  function syProgress(p) {
    const bar = $("#sy-bar"), steps = $("#sy-steps"), live = $("#sy-live"), go = $("#sy-go");
    const pctv = p.n ? Math.round((p.i || 0) / p.n * 100) : (p.running ? 4 : 100);
    if (bar) bar.style.width = pctv + "%";
    if (go) { go.disabled = !!p.running; go.textContent = p.running ? "⏳ идёт загрузка…" : "▶ Загрузить выбранное"; }
    if (steps) steps.innerHTML = (p.steps || []).length || p.running
      ? (p.running ? `<div class="sy-cur">сейчас: <b>${esc(p.cur || "")}</b> · шаг ${p.i || 0} из ${p.n || 0}</div>` : "") +
        (p.steps || []).map(s => `<div class="sy-step ${s.ok ? "ok" : "bad"}">
          <b>${s.ok ? "✓" : "✗"}</b> ${esc(s.title)}
          <span class="mut">${nf(s.rows)} строк · ${s.days} дн/ед · ${s.calls} запр · ${s.secs} с</span>
          ${s.error ? `<div class="bad">${esc(s.error)}</div>` : ""}</div>`).join("")
      : `<div class="mut">прогонов в этой сессии ещё не было</div>`;
    if (live) live.innerHTML = (p.log || []).slice(-14).map(l => "▸ " + esc(l)).join("\n");
  }

  function syAuto(a) {
    const box = $("#sy-auto"); if (!box) return;
    const parts = (SYNC_UI.panel || {}).parts || [];
    box.innerHTML =
      `<div class="fgroup"><span class="flab">Автодокачка</span>
        <button id="sy-auto-on" class="chip${a.on ? " on" : ""}">${a.on ? "включена" : "выключена"}</button></div>
      <div class="fgroup"><span class="flab">Каждые</span>
        <input id="sy-auto-h" class="inp num" type="number" min="1" step="1" value="${a.every_h || 6}" style="width:72px"><span class="mut">ч</span></div>
      <div class="fgroup"><span class="flab">Дней назад</span>
        <input id="sy-auto-d" class="inp num" type="number" min="1" step="1" value="${a.days_back || 3}" style="width:72px"></div>
      <div class="fgroup grow"><span class="flab">Что качать само</span>
        ${parts.map(p => `<button class="chip syk${(a.parts || []).indexOf(p.key) >= 0 ? " on" : ""}" data-k="${p.key}" title="${esc(p.hint)}">${esc(p.title)}</button>`).join("")}</div>
      <div class="fgroup"><span class="flab">&nbsp;</span><button id="sy-auto-save" class="pri sm">сохранить</button></div>`;
    const lab = $("#sy-auto-lab");
    if (lab) lab.innerHTML = a.on
      ? (a.last ? `последняя автодокачка <b>${esc(a.last.replace("T", " "))}</b>` : "ещё не запускалась") +
        (a.next ? ` · следующая <b>${esc(a.next.replace("T", " "))}</b>` : "")
      : "выключена — дыры придётся закрывать кнопкой";
    let on = !!a.on, sel = (a.parts || []).slice();
    const ob = $("#sy-auto-on");
    if (ob) ob.onclick = () => { on = !on; ob.classList.toggle("on", on); ob.textContent = on ? "включена" : "выключена"; };
    $$("#sy-auto .syk").forEach(b => b.onclick = () => {
      const k = b.dataset.k, at = sel.indexOf(k);
      if (at >= 0) sel.splice(at, 1); else sel.push(k);
      b.classList.toggle("on", sel.indexOf(k) >= 0);
    });
    const sv = $("#sy-auto-save");
    if (sv) sv.onclick = async () => {
      const r = await post("/api/sync/auto", { on: on, every_h: +($("#sy-auto-h") || {}).value || 6,
        days_back: +($("#sy-auto-d") || {}).value || 3, parts: sel });
      toast(r.ok ? "Автодокачка настроена" : "не сохранилось");
      syAuto(r.data || {});
    };
  }

  function syCabinets(rows) {
    const tb = $("#sy-cabs"); if (!tb) return;
    const S = { ok: ["ok", "качается"], error: ["bad", "ОШИБКА"], empty: ["warn", "нет данных"],
                nokey: ["mut", "нет ключа"] };
    tb.innerHTML = `<thead><tr><th>Кабинет</th><th>Площадка</th><th>Ключ</th>
      <th class="n">Дней</th><th class="n">Строк</th><th>Последний день</th>
      <th>Последняя попытка</th><th>Состояние</th></tr></thead><tbody>` +
      (rows.length ? rows.map(r => {
        const s = S[r.state] || ["mut", r.state];
        return `<tr class="${r.state === "error" ? "rowbad" : ""}">
          <td><b>${esc(r.label || "")}</b><div class="src">id ${esc(r.client_id || "—")}</div></td>
          <td>${esc(r.mp)}</td>
          <td>${r.has_key ? '<span class="tagx ok">есть</span>' : '<span class="tagx bad">нет</span>'}</td>
          <td class="n">${nf(r.days)}</td><td class="n">${nf(r.rows)}</td>
          <td>${esc(r.last_day || "—")}</td>
          <td class="src">${esc((r.last_try || r.last_check || "—").replace("T", " "))}</td>
          <td><span class="tagx ${s[0]}">${s[1]}</span>${r.error ? `<div class="src bad">${esc(r.error)}</div>` : ""}</td></tr>`;
      }).join("") : `<tr><td class="mut">кабинетов с ключами пока нет</td></tr>`) + `</tbody>`;
  }

  function syHistory(rows) {
    const box = $("#sy-hist"); if (!box) return;
    box.innerHTML = !rows.length ? `<div class="mut">прогонов ещё не было</div>`
      : rows.map(r => `<details class="run${r.ok ? "" : " bad"}">
        <summary><b>#${r.id}</b> ${esc((r.started || "").replace("T", " "))} ·
          ${esc(r.frm)} → ${esc(r.to_d)} · ${esc(r.mode === "gaps" ? "дыры" : "всё заново")} ·
          ${esc(r.trigger || "")} ·
          <span class="${r.ok ? "ok" : "bad"}">${r.ok ? "OK" : "с ошибками"}</span>
          <span class="mut">${nf(r.rows)} строк · ${r.calls} запр</span></summary>
        <table class="tbl"><tr><th>Часть</th><th class="n">Строк</th><th class="n">Дней/ед</th>
          <th class="n">Запросов</th><th class="n">Секунд</th><th>Итог</th></tr>
          ${(r.steps || []).map(s => `<tr><td>${esc(s.title)}</td><td class="n">${nf(s.rows)}</td>
            <td class="n">${s.days}</td><td class="n">${s.calls}</td><td class="n">${s.secs}</td>
            <td>${s.ok ? '<span class="tagx ok">ok</span>' : `<span class="tagx bad">ошибка</span> <span class="src bad">${esc(s.error || "")}</span>`}</td></tr>`).join("")}
        </table></details>`).join("");
  }

  async function syCheckKeys(btn) {
    btn.disabled = true;
    const ks = await get("/api/keys").catch(() => ({ keys: [] }));
    const list = (ks.keys || []).filter(k => k.has_key);
    let ok = 0;
    for (let i = 0; i < list.length; i++) {
      btn.textContent = `проверяю ${i + 1}/${list.length}…`;
      const r = await post("/api/keys/check", { id: list[i].id }).catch(() => ({ data: {} }));
      if (r.data && r.data.ok) ok++;
    }
    btn.disabled = false; btn.textContent = "проверить все ключи";
    toast(`ключи проверены: ${ok} из ${list.length} отвечают`);
    pageSync(true);
  }

  function syFilterRows() {
    const tb = $("#h-cov"); if (!tb) return;
    $$("tr", tb).forEach((tr, i) => {
      if (!i) return;
      const tds = $$("td", tr); if (!tds.length) return;
      const cell = tds[tds.length - 2];
      const n = parseInt(String((cell && cell.textContent) || "0").replace(/[^\d]/g, ""), 10) || 0;
      tr.style.display = SYNC_UI.onlyGaps && !n ? "none" : "";
    });
  }

  /* ── лента дней над матрицей: цвет = состояние данных ── */
  async function pageCov() {
    const a = (ST.period && ST.period.from) || dayAdd(iso(new Date()), -60);
    const b = (ST.period && ST.period.to) || iso(new Date());
    let g = null;
    try { g = await get(`/api/coverage?from=${a}&to=${b}`); }
    catch (e) { blog("warn", "покрытие не получено", e.message); }
    const strip = $("#cov-strip");
    if (!strip) return;
    if (!g) { strip.innerHTML = "<span class='mut'>нет данных покрытия</span>"; return; }
    strip.innerHTML = (g.days || []).map(d => {
      const cls = d.future ? "fut" : d.rows ? (d.ok ? "has" : "warn") : "miss";
      return `<div class="cal-d ${cls}" title="${esc(calTitle2(d))}">${d.d.slice(8)}</div>`;
    }).join("");
  }

  function paintSync(sy) {
    const s = $("#s-sync"), bar = $("#sync-bar"), lg = $("#sync-log");
    if (s) s.innerHTML = sy.running ? `<b>идёт прогон…</b> шаг ${sy.done}/${sy.total} · запросов ${sy.calls}`
      : sy.error ? `<span style="color:var(--bad)">прогон упал: ${esc(sy.error)}</span>`
      : sy.finished ? `последний прогон <b>${esc(sy.finished)}</b> · запросов ${sy.calls}`
      : "прогонов не было";
    if (bar) bar.style.width = (sy.total ? Math.round(sy.done / sy.total * 100) : sy.running ? 5 : 100) + "%";
    if (lg) lg.innerHTML = (sy.log || []).slice(-16).map(l => "▸ " + esc(l)).join("\n");
  }

  async function pageTrust() {
    const [st, dict, s] = await Promise.all([get("/api/state"), get("/api/dict"), get("/api/summary")]);
    const ACC = s.accounts || [];                       // имена аккаунтов отдаёт /api/summary
    $("#t-checks").innerHTML = `<thead><tr><th>Проверка</th><th>A</th><th>B</th><th>Δ</th><th>Вердикт</th></tr></thead><tbody>` +
      s.checks.map(c => `<tr><td class="wrap">${esc(c.name)}<div class="src">${esc(c.formula)} · ${esc(c.src)}</div></td>
        <td class="num">${nf(c.a, 2)}</td><td class="num">${nf(c.b, 2)}</td><td class="num mut">${nf(c.delta, 4)}</td>
        <td>${c.verdict === "ok" ? '<span class="tagx ok">OK</span>' : c.verdict === "DIFF" ? '<span class="tagx bad">РАСХОЖДЕНИЕ</span>' : '<span class="tagx">note</span>'}</td></tr>`).join("") + `</tbody>`;
    $("#t-readiness").innerHTML = `<thead><tr><th>Кабинет</th><th>Тип</th><th>Статус</th><th>Дата</th></tr></thead><tbody>` +
      s.readiness.map(r => `<tr><td>${esc((ACC.find(a => String(a.id) === String(r.account_id)) || {}).name || r.account_id)}</td>
        <td class="mut">${esc(r.data_type)}</td><td>${r.status === "complete" ? '<span class="tagx ok">complete</span>' : '<span class="tagx warn">incomplete</span>'}</td>
        <td class="mut">${esc(r.last_date || "—")}</td></tr>`).join("") + `</tbody>`;
    $("#t-accounts").innerHTML = `<thead><tr><th>Кабинет TS</th><th>ID</th><th>Ярлык в MVD</th></tr></thead><tbody>` +
      ACC.map(a => {
        const cabs = (ST.filters || {}).cabinets || [];
        const v = cabs.find(c => String(c.account_id) === String(a.id)) || {};
        return `<tr><td><b>${esc(a.name)}</b></td><td class="mono mut">${a.id}</td><td>${esc(v.label || "—")}</td></tr>`; }).join("") + `</tbody>`;
    const rg = await get("/api/registry");
    $("#v-status").innerHTML = (rg.unverified || []).length
      ? `<span class="mut">не подтверждено: ${rg.unverified.length} — см. список под таблицей</span>` : "все кабинеты сверены";
    $("#l-unverified").innerHTML = (rg.unverified || []).map(u => `<div class="it"><div class="sub">${esc(u)}</div></div>`).join("") ||
      '<div class="sub">нет неподтверждённых кабинетов</div>';
    $("#t-registry").innerHTML = `<thead><tr><th>Кабинет TS</th><th>Ярлык MVD</th><th>Юрлицо</th>
        <th>ИНН</th><th>Товарный знак</th><th>Откуда известно</th></tr></thead><tbody>` +
      (rg.rows.length ? rg.rows.map(r => `<tr><td><b>${esc(r.ts_name)}</b><div class="src">${esc(r.marketplace)}</div></td>
        <td>${esc(r.label || "—")}</td><td>${esc(r.legal_entity || "— не подтверждено —")}</td>
        <td class="mono mut">${esc(r.tin || "—")}</td><td>${esc(r.trademark || "—")}</td>
        <td class="mut">${esc(r.source || "")}${r.note ? '<div class="src">' + esc(r.note) + "</div>" : ""}</td></tr>`).join("")
        : `<tr><td colspan="6" class="mut">реестр пуст — нажмите «Сверить юрлица с API кабинетов»</td></tr>`) + `</tbody>`;
    const kinds = {}; dict.metrics.forEach(m => { kinds[m.kind] = (kinds[m.kind] || 0) + 1; });
    $("#l-dict").innerHTML = `<div class="row">${Object.entries(kinds).map(([k, n]) => `<span class="tagx">${k}: ${n}</span>`).join("")}
      <span class="tagx">всего ${dict.metrics.length}</span></div>
      <div class="sub">stock-метрики нельзя суммировать по дням (${dict.stock.length}), percent — только взвешенно (${dict.percent.length})</div>`;
  }

  async function pageSettings() {
    const pv = await get("/api/settings"), st = pv.settings;
    $("#s-token").innerHTML = pv.token.present ? `токен задан: <b class="mono">${esc(pv.token.masked)}</b> · ${esc(pv.token.source)}`
      : `<b>токен не задан</b> — вставьте ниже или в secrets/truestats.env`;
    $("#f-period").value = st.period_days; $("#f-pages").value = st.products_pages;
    $("#f-budget").value = st.budget_daily; $("#f-interval").value = st.min_interval;
    $("#f-drr").innerHTML = pv.drr_options.map(o => `<option value="${o[0]}" ${o[0] === st.drr_base ? "selected" : ""}>${o[0]} — ${esc(o[1])}</option>`).join("");
    $("#l-layers").innerHTML = LAYERS.map(l => `<div class="it"><div><b>${esc(l[0])}</b><div class="sub">${esc(l[2])}</div></div>
      <span class="tagx ${l[1] === "готов" ? "ok" : l[1] === "не включено" || l[1] === "ожидание" ? "warn" : ""}">${esc(l[1])}</span></div>`).join("");
  }

  /* ├── show(page) — вход для смоук-теста и прямой навигации по имени страницы ── */
  async function show(page) {
    const pref = { unit: "ozon", cards: "ozon", fbo: "ozon", picture: "mgmt", log: "common",
                   sync: "common", trust: "common", settings: "common", kb: "common" }[page] || "mgmt";
    // раздел выбираем тот, где страница РЕАЛЬНО лежит: иначе переезд пункта в другое
    // меню (штрихкоды → «Общее») ломал прямую навигацию
    const has = (x) => x.items.some(i => i.page === page);
    const sec = NAV.find(x => x.key === pref && has(x)) || NAV.find(has);
    const it = sec && sec.items.find(i => i.page === page);
    if (!it) throw new Error("страница не найдена в меню: " + page);
    await go(sec, it);
  }

  /* ── модалка ── */
  function modal(title, html) {
    $("#md-title").innerHTML = title; $("#md-body").innerHTML = html;
    $("#modal").classList.add("on");
  }

  /* ── графики ── */
  const charts = {};
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  function opt(hideZero) { return { responsive: true, maintainAspectRatio: false, animation: RM ? false : { duration: 420 },
    plugins: { legend: { labels: { color: css("--ink2"), boxWidth: 10, font: { size: 11 } } } },
    scales: { x: { ticks: { color: css("--ink3"), font: { size: 10 } }, grid: { color: css("--line2") } },
      y: { ticks: { color: css("--ink3"), font: { size: 10 }, callback: v => short(v) }, grid: { color: css("--line2") } } } }; }
  function mk(id, cfg) { if (charts[id]) charts[id].destroy(); charts[id] = new Chart($("#" + id), cfg); }

  /* ══ ПЕРИОД: ЕДИНЫЙ КАЛЕНДАРЬ. Один клик — начало, второй — конец.
     Цвет дня сразу показывает, лежат ли данные: зелёный есть, янтарный с ошибкой,
     пустой нет, тусклый будущий. Никаких «нажать на С, потом на ДО». ══ */
  /* ══ ЕДИНЫЙ КАЛЕНДАРЬ ══════════════════════════════════════════════════════
     Один компонент на всё приложение: период в шапке, период загрузки, окно ФБО,
     день правки. Цвет дня = состояние данных. Выбор диапазона: клик — начало,
     второй клик — конец. Панель НЕ пересобирается на каждый клик (иначе клик
     «теряет» цель и панель закрывается) — события висят на контейнере один раз. */
  const MN = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль",
              "август", "сентябрь", "октябрь", "ноябрь", "декабрь"];
  const WD = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];
  const dm = (x) => (x ? x.slice(8, 10) + "." + x.slice(5, 7) + "." + x.slice(2, 4) : "—");
  const CAL = { by: {}, sum: {}, span2: [], t: 0 };      // общий кэш покрытия на все календари

  function ymAdd(ym, n) {                               // чистая арифметика строк: без UTC-сдвига
    const p = String(ym || "").split("-").map(Number);
    const t = (p[0] || 2026) * 12 + ((p[1] || 1) - 1) + n;
    return Math.floor(t / 12) + "-" + String((t % 12 + 12) % 12 + 1).padStart(2, "0");
  }
  function covFetch(force) {
    const to = (ST.period && ST.period.to) || iso(new Date());
    if (!force && CAL.t && Date.now() - CAL.t < 45000) return Promise.resolve(true);
    return get("/api/coverage?from=" + dayAdd(to, -240) + "&to=" + dayAdd(to, 12)).then((r) => {
      CAL.by = {}; (r.days || []).forEach((x) => { CAL.by[x.d] = x; });
      CAL.sum = r.summary || {}; CAL.span2 = r.span || []; CAL.t = Date.now();
      return true;
    }).catch((e) => { blog("warn", "покрытие дней не получено", e.message); return false; });
  }
  const calFetch = covFetch;                            // старое имя тоже работает
  function calTitle2(d) {
    if (d.future) return d.d + " · день ещё не закрыт";
    if (!d.rows) return d.d + " · данных нет";
    return d.d + " · " + nf(d.rows) + " строк" + (d.pulled ? " · в " + d.pulled : "") +
      (d.ok ? "" : " · ⚠ " + (d.note || "были ошибки"));
  }
  function calTitle(k) {
    const g = CAL.by[k];
    if (!g) return k + " · этого дня нет в выгрузке TS";
    return calTitle2(g);
  }

  /* Фабрика: Cal({btn, pop, label, single, presets, load, onPick, from, to}) */
  function Cal(o) {
    const C = { a: o.from || "", b: o.to || "", hover: "", mon: "", open: false, built: false };
    const pop = () => $(o.pop), btn = () => $(o.btn);
    const two = o.months === 1 ? 1 : 2;

    function sel(k) {
      const a = C.a, b = C.b || (C.a && C.hover && C.hover > C.a ? C.hover : "");
      if (!a) return false;
      if (o.single) return k === a;
      if (!b) return k === a;
      return k >= a && k <= b;
    }
    function month(ym) {
      const p = ym.split("-").map(Number), y = p[0], m = p[1];
      const off = (new Date(y, m - 1, 1).getDay() + 6) % 7;
      const n = new Date(y, m, 0).getDate();
      let cells = WD.map((w) => `<div class="cal-wd">${w}</div>`).join("");
      for (let i = 0; i < off; i++) cells += `<div class="cal-d pad"></div>`;
      const today = iso(new Date());
      for (let d = 1; d <= n; d++) {
        const k = y + "-" + String(m).padStart(2, "0") + "-" + String(d).padStart(2, "0");
        const g = CAL.by[k];
        let cls = g ? (g.future ? "fut" : g.rows ? (g.ok ? "has" : "warn") : "miss") : "none";
        if (sel(k)) cls += " in";
        if (k === C.a || k === C.b) cls += " edge";
        if (k === today) cls += " today";
        cells += `<div class="cal-d ${cls}" data-d="${k}" title="${esc(calTitle(k))}">${d}</div>`;
      }
      return `<div class="cal-m"><div class="cal-mh">${MN[m - 1]} ${y}</div><div class="cal-g">${cells}</div></div>`;
    }
    function grids() {
      let s = "";
      for (let i = 0; i < two; i++) s += month(ymAdd(C.mon, i));
      return s;
    }
    function headTxt() {
      if (o.single) return C.a ? dm(C.a) : "выберите день";
      if (!C.a) return "кликните начальный день";
      return C.b ? dm(C.a) + " → " + dm(C.b) : dm(C.a) + " → выберите конец";
    }
    function paint() {
      const h = pop(); if (!h || !C.built) return;
      const g = $(".cal-two", h), t = $(".cal-hd", h), lg = $(".cal-sum", h);
      if (g) g.innerHTML = grids();
      if (t) t.textContent = headTxt();
      const s = CAL.sum || {};
      if (lg) lg.textContent = (s.have || 0) + " из " + (s.asked || 0) + " дн · строк " + nf(s.rows || 0) +
        (s.errors ? " · с ошибками " + s.errors : "");
      const lb = o.label && $(o.label);
      if (lb) lb.textContent = o.single ? (C.a ? dm(C.a) : "выбрать день")
        : (C.a && C.b ? dm(C.a) + " → " + dm(C.b) : "выбрать период");
      $$(".cal-pres .pr", h).forEach((b) =>
        b.classList.toggle("on", !o.single && C.a && C.b &&
          String(dayDiff(C.a, C.b) + 1) === b.dataset.days));
    }
    function build() {
      const h = pop(); if (!h) return;
      h.innerHTML =
        `<div class="cal-top"><button class="ghost sm cal-prev" title="месяц назад">‹</button>` +
        `<b class="cal-hd"></b><button class="ghost sm cal-next" title="месяц вперёд">›</button></div>` +
        `<div class="cal-two"></div>` +
        `<div class="cal-lg"><span><i class="sw has"></i>данные есть</span>` +
        `<span><i class="sw warn"></i>качалось с ошибкой</span><span><i class="sw miss"></i>пусто</span>` +
        `<span><i class="sw fut"></i>будущее</span><span class="cal-sum"></span></div>` +
        `<div class="cal-ft">` +
        (o.presets ? `<span class="cal-pres"><button class="chip pr" data-days="7">7 дн</button>` +
          `<button class="chip pr" data-days="14">14</button><button class="chip pr" data-days="30">30</button>` +
          `<button class="chip pr" data-days="90">90</button></span>` : "") +
        (o.load ? `<button class="ghost sm cal-load" title="докачать TrueStats за выделенные дни">⇓ докачать выделенные дни</button>` : "") +
        `<button class="ghost sm cal-close">закрыть</button></div>`;
      C.built = true;
      // ОДИН обработчик на контейнер: перерисовка сетки его не теряет
      h.onclick = (e) => {
        h._hit = Date.now();
        const t = e.target || {};
        const cell = closest(t, "[data-d]");
        if (cell) { pick(cell.dataset.d); return; }
        if (closest(t, ".cal-prev")) { C.mon = ymAdd(C.mon, -1); paint(); return; }
        if (closest(t, ".cal-next")) { C.mon = ymAdd(C.mon, 1); paint(); return; }
        if (closest(t, ".cal-close")) { close(); return; }
        const pr = closest(t, ".cal-pres .pr");
        if (pr) { preset(+pr.dataset.days); return; }
        if (closest(t, ".cal-load")) { load(); return; }
      };
      h.onmouseover = (e) => {
        const cell = closest(e.target || {}, "[data-d]");
        if (!cell || o.single || !C.a || C.b) return;
        C.hover = cell.dataset.d;
        $$(".cal-d[data-d]", h).forEach((x) => {          // только классы: узлы не пересоздаём
          const k = x.dataset.d;
          x.classList.toggle("in", sel(k));
          x.classList.toggle("edge", k === C.a || k === C.hover);
        });
        const t2 = $(".cal-hd", h); if (t2) t2.textContent = headTxt();
      };
    }
    function pick(k) {
      if (o.single) { C.a = k; C.b = k; paint(); commit(); return; }
      if (!C.a || C.b) { C.a = k; C.b = ""; C.hover = k; paint(); return; }
      if (k < C.a) { C.a = k; C.hover = k; paint(); return; }
      C.b = k; paint(); commit();
    }
    function preset(n) {
      const last = (CAL.span2 && CAL.span2[1]) || (ST.span && ST.span[1]) || iso(new Date());
      C.a = dayAdd(last, -(n - 1)); C.b = last; C.mon = C.a.slice(0, 7);
      paint(); commit();
    }
    function commit() {
      const a = C.a, b = o.single ? C.a : C.b;
      if (!a || !b) return;
      close();
      if (o.onPick) o.onPick(a, b);
    }
    async function load() {
      const a = C.a || (ST.period || {}).from, b = C.b || (ST.period || {}).to;
      if (!a || !b) return toast("сначала выделите дни");
      const b2 = $(".cal-load", pop());
      if (b2) { b2.disabled = true; b2.textContent = "⏳ качаем…"; }
      const r = await post("/api/daily/load", { from: a, to: b });
      if (b2) { b2.disabled = false; b2.textContent = "⇓ докачать выделенные дни"; }
      const d = r.data || {};
      toast(r.ok ? "загружено дней: " + (d.days || 0) + " · строк " + nf(d.rows || d.facts || 0)
                 : "не удалось: " + (d.error || ""));
      CAL.t = 0; await covFetch(true); paint();
      if (o.onLoad) o.onLoad(a, b);
    }
    function open() {
      const h = pop(); if (!h) return;
      if (!C.built) build();
      C.a = o.get ? (o.get().from || "") : C.a;
      C.b = o.get ? (o.get().to || "") : C.b;
      if (o.single) C.b = C.a;
      C.mon = (C.a || iso(new Date())).slice(0, 7);
      C.open = true; h.classList.add("on");
      paint();
      covFetch().then((ok) => { if (ok && C.open) paint(); });
    }
    function close() { const h = pop(); if (h) h.classList.remove("on"); C.open = false; }
    function set(a, b) { C.a = a || ""; C.b = (o.single ? a : b) || ""; if (C.a) C.mon = C.a.slice(0, 7); paint(); }
    const b0 = btn();
    if (b0) b0.onclick = (e) => { if (e && e.stopPropagation) e.stopPropagation(); C.open ? close() : open(); };
    document.addEventListener("click", (e) => {
      const h = pop(), b = btn();
      if (!h || !C.open) return;
      if (h._hit && Date.now() - h._hit < 400) return;     // клик внутри уже обработан делегатом
      const path = e.composedPath ? e.composedPath() : [];
      if (path.indexOf(h) >= 0 || path.indexOf(b) >= 0) return;
      if ((h.contains && h.contains(e.target)) || (b && b.contains && b.contains(e.target))) return;
      close();
    });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && C.open) close(); });
    return { open, close, set, paint, get a() { return C.a; }, get b() { return C.b; },
             get isOpen() { return C.open; } };
  }
  function closest(node, sel) {                          // мини-DOM смоука знает не всё
    let n = node;
    while (n) {
      if (n.matches && n.matches(sel)) return n;
      if (n.classList && sel[0] === "." && n.classList.contains(sel.slice(1))) return n;
      n = n.parentElement || n.parentNode;
    }
    return null;
  }
  function dayDiff(a, b) {
    return Math.round((new Date(b + "T00:00:00") - new Date(a + "T00:00:00")) / 86400000);
  }

  let HCAL = null, SCAL = null;
  function paintPeriod() {
    const p = ST.period, txt = $("#p-cal-txt");
    if (txt) txt.textContent = p ? `${dm(p.from)} → ${dm(p.to)}` : "выбрать период";
    $$(".top .chip.pr").forEach(b =>
      b.classList.toggle("on", String(p && p.preset) === b.dataset.days));
    const lab = $("#period-lab"), cov = $("#p-cov");
    if (lab) lab.textContent = p ? `${p.from} → ${p.to}` : "—";
    if (cov) cov.innerHTML = ST.span ? `в базе: <b>${ST.span[0]} → ${ST.span[1]}</b>` : "суточных данных нет";
    if (HCAL && p) HCAL.set(p.from, p.to);
    if (SCAL && p) SCAL.set(p.from, p.to);
  }

  function bindPeriod() {
    $$(".top .chip.pr").forEach(b => b.onclick = () => { presetPeriod(+b.dataset.days); render(true); });
    HCAL = Cal({ btn: "#p-cal", pop: "#cal-pop", label: "#p-cal-txt", presets: true, load: true,
      get: () => ST.period || {},
      onPick: (a, b) => { setPeriod(a, b, ""); paintPeriod(); render(true); },
      onLoad: () => { render(true); if (ST.page === "sync") pageSync(true); } });
    if (ST.period) HCAL.set(ST.period.from, ST.period.to);
    covFetch();                                   // прогреваем покрытие без ожидания клика
  }

  /* ══ УМНЫЙ ГРАФИК: несколько метрик, две оси, пред. период, прогноз, неделя/день ══ */
  const PAL = ["#3b82f6", "#22c55e", "#f59e0b", "#a855f7", "#ef4444", "#14b8a6", "#eab308", "#6366f1"];

  function aggWeekly(series, metrics) {
    const out = {};
    series.forEach(r => {
      const d = new Date(r.day + "T00:00:00");
      const mon = new Date(d); mon.setDate(d.getDate() - ((d.getDay() + 6) % 7));
      const k = iso(mon);
      const o = out[k] || (out[k] = { day: k, metrics: {} });
      metrics.forEach(m => { const v = r.metrics[m.key]; if (v == null) return;
        if (m.kind === "pct") { (o._w = o._w || {})[m.key] = (o._w[m.key] || 0) + v; return; }
        o.metrics[m.key] = (o.metrics[m.key] || 0) + v; });
    });
    Object.values(out).forEach(o => Object.keys(o._w || {}).forEach(k =>
      o.metrics[k] = Math.round(o._w[k] / (o.metrics.daysInWeek || 1) * 100) / 100));
    return Object.values(out).sort((a, b) => a.day < b.day ? -1 : 1);
  }

  function smartChart(canvasId, chipsId, dd, state) {
    if (!dd || !(dd.series || []).length) { const c = charts[canvasId]; if (c) c.destroy();
      $("#" + canvasId).style.display = "none"; return; }
    $("#" + canvasId).style.display = "";
    const moneyM = dd.metrics.filter(m => m.kind === "money");
    if (!state.mets) state.mets = ["realisation", "profit", "ordersCount"].filter(k =>
      dd.metrics.some(m => m.key === k));
    const box = $("#" + chipsId);
    if (box) {
      box.innerHTML = dd.metrics.map(m => `<button class="chip met ${state.mets.includes(m.key) ? "on" : ""}"
        data-m="${m.key}" title="${m.kind === "money" ? "левая ось, ₽" : m.kind === "pct" ? "правая ось, %" : "правая ось, шт"}">
        ${esc(m.title)}<i>${m.kind === "money" ? "₽" : m.kind === "pct" ? "%" : "шт"}</i></button>`).join("");
      $$("button", box).forEach(b => b.onclick = () => {
        const k = b.dataset.m;
        state.mets = state.mets.includes(k) ? state.mets.filter(x => x !== k) : state.mets.concat(k);
        smartChart(canvasId, chipsId, dd, state); });
    }
    const sel = dd.metrics.filter(m => state.mets.includes(m.key));
    const ser = state.grain === "weekly" ? aggWeekly(dd.series, dd.metrics) : dd.series;
    const prev = state.grain === "weekly" ? aggWeekly(dd.prev_series || [], dd.metrics) : (dd.prev_series || []);
    const labels = ser.map(r => r.day.slice(5));
    const ds = [];
    sel.forEach((m, i) => {
      const col = PAL[i % PAL.length];
      const vals = ser.map(r => r.metrics[m.key] == null ? null : Math.round(r.metrics[m.key] * 100) / 100);
      if (m.kind === "money" && sel.length <= 3) {
        ds.push({ type: "bar", label: m.title, data: vals, yAxisID: "y", order: 3,
                  backgroundColor: col + "b0", borderRadius: 3, stack: false });
      } else {
        ds.push({ type: "line", label: m.title, data: vals, yAxisID: m.kind === "money" ? "y" : "y1",
                  borderColor: col, backgroundColor: col, borderWidth: 2, tension: 0.28,
                  pointRadius: vals.length > 40 ? 0 : 2.6, pointHoverRadius: 5, order: 1 });
      }
      if (state.prev && prev.length) {                       // тот же метрик, предыдущий период
        ds.push({ type: "line", label: m.title + " · пред. период", yAxisID: m.kind === "money" ? "y" : "y1",
                  data: labels.map((_, j) => prev[j] ? (prev[j].metrics[m.key] == null ? null
                        : Math.round(prev[j].metrics[m.key] * 100) / 100) : null),
                  borderColor: col + "70", borderDash: [5, 4], borderWidth: 1.6, pointRadius: 0,
                  tension: 0.28, order: 2 });
      }
    });
    if (state.fc && dd.forecast) {                           // прогноз: пунктир вперёд по времени
      sel.slice(0, 2).forEach((m, i) => {
        const f = dd.forecast[m.key]; if (!f) return;
        const col = PAL[i % PAL.length];
        const pts = f.points, hist = labels.length;
        ds.push({ type: "line", label: m.title + " · прогноз", yAxisID: m.kind === "money" ? "y" : "y1",
                  data: labels.map(() => null).concat([ser[ser.length - 1].metrics[m.key]]).concat(
                    pts.map(p => p.value)),
                  borderColor: col, borderDash: [2, 3], borderWidth: 2, pointStyle: "rectRot",
                  pointRadius: 3, tension: 0.2, order: 0 });
        Array.prototype.push.apply(labels, pts.map(p => p.day.slice(5)));
      });
    }
    const hasMoney = sel.some(m => m.kind === "money"), hasOther = sel.some(m => m.kind !== "money");
    const o = opt(false);
    o.data = { labels, datasets: ds };
    o.scales = {
      x: { ticks: { color: css("--ink3"), font: { size: 10 }, maxRotation: 0, autoSkip: true,
                    maxTicksLimit: 14 }, grid: { color: css("--line2") } },
      y: { display: hasMoney, position: "left", title: { display: hasMoney, text: "₽", color: css("--ink3") },
           ticks: { color: css("--ink3"), font: { size: 10 }, callback: v => short(v) },
           grid: { color: css("--line2") } },
      y1: { display: hasOther, position: "right", title: { display: hasOther, text: "шт / %", color: css("--ink3") },
            ticks: { color: css("--ink3"), font: { size: 10 }, callback: v => short(v) },
            grid: { drawOnChartArea: false } } };
    o.plugins.tooltip = {
      mode: "index", intersect: false,
      callbacks: {
        title: (it) => { const d = ser[it[0].dataIndex]; return d ? "день " + d.day : it[0].label; },
        label: (it) => {
          const m = sel.find(x => (x.title + " · пред. период" === it.dataset.label) || (x.title + " · прогноз" === it.dataset.label) || x.title === it.dataset.label) || {};
          const isPct = m.kind === "pct", isMoney = m.kind === "money";
          const v = it.parsed.y; if (v == null) return it.dataset.label + ": —";
          let tail = "";
          if (!/пред|прогноз/.test(it.dataset.label) && it.dataIndex > 0) {
            const p = ser[it.dataIndex - 1] && ser[it.dataIndex - 1].metrics[m.key];
            if (p) { const dp = (v - p) / p * 100; tail = `  (${dp >= 0 ? "+" : ""}${nf(dp, 1)}% ко дню)`; }
          }
          return it.dataset.label + ": " + (isMoney ? money(v) : isPct ? pct(v, 2) : nf(v)) + tail;
        } } };
    o.plugins.legend.labels.boxWidth = 9;
    o.onClick = (e, els) => { if (els && els.length) { const d = ser[els[0].index];
      if (d) toast(`${d.day}: ${sel.map(m => m.title + " " + (m.kind === "money" ? short(d.metrics[m.key]) : nf(d.metrics[m.key]))).join(" · ")}`); } };
    mk(canvasId, o);
    const span = $("#ch-span");
    if (span) span.textContent = `${labels.length} точек · ${ser[0].day} → ${ser[ser.length - 1].day}`;
  }

  function bindTrendControls(dd, canvasId, chipsId, state) {
    $$(".chip.pr2").forEach(b => b.onclick = () => {
      $$(".chip.pr2").forEach(x => x.classList.remove("on")); b.classList.add("on");
      state.grain = b.dataset.r; smartChart(canvasId, chipsId, dd, state); });
    $$("#c-trend-wrap .chip.tg").forEach(b => b.onclick = () => {
      b.classList.toggle("on"); state[b.dataset.t] = b.classList.contains("on");
      smartChart(canvasId, chipsId, dd, state); });
    const all = $("#ch-all"), mon = $("#ch-money");
    if (all) all.onclick = () => { state.mets = dd.metrics.filter(m => m.kind === "money").map(m => m.key);
      smartChart(canvasId, chipsId, dd, state); };
    if (mon) mon.onclick = () => { state.mets = ["realisation", "profit", "advertisingExpenseSum", "costOfSales"]
      .filter(k => dd.metrics.some(m => m.key === k)); smartChart(canvasId, chipsId, dd, state); };
  }

  /* ══ ДРИЛЛ: модель → цвета → размеры (размеры всегда по возрастанию) ══ */
  async function openDrill(model, cabinet) {
    if (!model) return;
    const d = await get("/api/drill" + qs({ model: model, cab_name: cabinet || "", q: "" }));
    if (d.empty || d.error) return toast(d.how || d.error || "нет данных");
    const cell = (v, f) => `<td class="num">${f(v)}</td>`;
    const crows = d.colors.map((c, i) => `<tr data-ci="${i}" class="dcol">
      <td><b>${esc(c.color)}</b>${c.spellings > 1 ? `<span class="tagx warn" title="в данных ${c.spellings} написания одного цвета — свёрнуты в одну строку">${c.spellings} написания</span>` : ""}<div class="src">${nf(c.articles)} арт · ${nf(c.sizes_n)} разм</div></td>
      ${cell(c.orders_count, nf)}${cell(c.sales_count, nf)}${cell(c.buyout_pct, v => pct(v, 0))}
      ${cell(c.realisation, money)}${cell(c.profit, v => `<span class="${(v || 0) < 0 ? "neg" : "pos"}">${money(v)}</span>`)}
      ${cell(c.margin, v => pct(v, 1))}${cell(c.cost_per_piece, money)}${cell(c.revenue_per_piece, money)}
      ${cell(c.stock_all, nf)}${cell(c.available, nf)}</tr>`).join("");
    modal(`Модель <b>${esc(d.model)}</b> · ${esc(d.cabinet)}`, `
      <div class="sub">цвета по реализации · клик по цвету — размеры по возрастанию</div>
      <table class="t sm"><thead><tr><th>Цвет</th><th class="num">Заказ</th><th class="num">Выкуп</th>
        <th class="num">% вык.</th><th class="num">Реализация</th><th class="num">Прибыль</th>
        <th class="num">Маржа</th><th class="num">Себест/шт</th><th class="num">Цена до СПП</th>
        <th class="num">Остаток</th><th class="num">Доступно</th></tr></thead><tbody>${crows}</tbody></table>
      <div id="drill-sizes" class="dz"><div class="sub">↑ выберите цвет выше</div></div>
      <div class="src">${esc(d.note)} · себестоимость источника: ${esc((d.colors[0] || {}).cost_src || "—")}</div>`);
    const putSizes = (i) => {
      const c = d.colors[i], mx = Math.max(...c.sizes.map(x => x.stock_all || 0), 1);
      $("#drill-sizes").innerHTML = `<h4 style="margin:14px 0 6px">${esc(c.color)} — ${c.sizes.length} размер(ов)</h4>
        <table class="t sm"><thead><tr><th>Размер</th><th class="num">Заказ</th><th class="num">Выкуп</th>
          <th class="num">% вык.</th><th class="num">Реализация</th><th class="num">Прибыль</th>
          <th class="num">Себест/шт</th><th class="num">Остаток</th><th class="num">Доступно</th><th>Артикул</th></tr></thead>
          <tbody>${c.sizes.map(x => `<tr><td><b>${esc(x.size)}</b><div class="src">${esc(x.cabinet || "")}</div></td>
            ${cell(x.orders_count, nf)}${cell(x.sales_count, nf)}${cell(x.buyout_pct, v => pct(v, 0))}
            ${cell(x.realisation, money)}${cell(x.profit, v => `<span class="${(v || 0) < 0 ? "neg" : "pos"}">${money(v)}</span>`)}
            ${cell(x.cost_per_piece, money)}
            <td class="num">${nf(x.stock_all)} ${bar(x.stock_all, mx)}</td>${cell(x.available, nf)}
            <td class="mono mut">${esc(x.article || "")}</td></tr>`).join("")}</tbody></table>`;
    };
    $$("#md-body tr.dcol").forEach(tr => tr.onclick = () => {
      $$("#md-body tr.dcol").forEach(x => x.classList.remove("sel"));
      tr.classList.add("sel"); putSizes(+tr.dataset.ci); });
    if (d.colors.length) { $$("#md-body tr.dcol")[0].classList.add("sel"); putSizes(0); }
  }

  /* Карточка SKU: дневный ряд из cab_funnel — показы/переходы/корзина по дням */
  function openSku(r) {
    const rows = (CT.series || []).map(d => `<tr><td>${d.day}</td>
      <td class="num">${nf(d.views)}</td><td class="num">${nf(d.sessions)}</td>
      <td class="num">${pct(d.ctr, 1)}</td><td class="num">${nf(d.tocart)}</td>
      <td class="num">${pct(d.cart_rate, 2)}</td><td class="num">${nf(d.orders_units)}</td></tr>`).join("");
    modal(`Карточка <b>SKU ${esc(r.sku)}</b><div class="sub">${esc(r.name || "")}</div>`,
      `<div class="kpis sm">${[["Показы", nf(r.views)], ["Переходы", nf(r.sessions)], ["CTR", pct(r.ctr, 2)],
        ["В корзину", nf(r.tocart)], ["Корзина/переход", pct(r.cart_rate, 2)], ["Заказы", nf(r.orders_units)],
        ["Заказ/корзина", pct(r.order_rate, 2)], ["Дней в окне", nf(r.days)]].map(([n, v]) =>
        `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div></div>`).join("")}</div>
       <table class="t sm"><thead><tr><th>День</th><th class="num">Показы</th><th class="num">Переходы</th>
        <th class="num">CTR</th><th class="num">Корзина</th><th class="num">Корзина/переход</th>
        <th class="num">Заказы</th></tr></thead><tbody>${rows}</tbody></table>
       <div class="src">ряд из локальной истории cab_funnel (API кабинета, SKU × день), окно
        ${CT.window[0]} → ${CT.window[1]}</div>`);
  }

  /* ══ КЛЮЧИ КАБИНЕТОВ (страница «Синхронизация») ══ */
  async function pageKeys() {
    const r = await get("/api/keys");
    const rows = r.keys || [];
    $("#k-status").textContent = `${rows.length} кабинетов · с ключом ${r.with_key} · файл: ${r.env_path}`;
    table("#t-keys", [
      { t: "Площадка", k: "marketplace", v: x => x.marketplace, f: x => `<span class="mp ${esc(x.marketplace)}">${esc(x.marketplace)}</span>` },
      { t: "Кабинет", k: "label", v: x => x.label, f: x => `<b>${esc(x.label)}</b><div class="src mono">${esc(x.slug)}${x.client_id ? " · " + esc(x.client_id) : ""}</div>` },
      { t: "Ключ", k: "has_key", v: x => x.has_key ? 1 : 0, f: x => x.has_key ? `<span class="mono">${esc(x.key_mask)}</span>` : '<span class="tagx warn">не задан</span>' },
      { t: "Проверка связи", k: "last_status", v: x => x.last_status, f: x => x.last_status
          ? `<span class="tagx ${/HTTP 200/.test(x.last_status) ? "ok" : "bad"}">${esc(x.last_status)}</span>
             <div class="src">${esc(x.last_check || "")}</div>` : '<span class="mut">не проверялся</span>' },
      { t: "Карточки в базе", k: "funnel.days", v: x => (x.funnel || {}).days || 0, f: x => (x.funnel || {}).days
          ? `${nf(x.funnel.days)} дн · ${nf(x.funnel.skus)} SKU<div class="src">${x.funnel.from} → ${x.funnel.to}</div>`
          : '<span class="mut">нет истории</span>' },
      { t: "Переменная .env", k: "env_name", v: x => x.env_name, f: x => `<span class="mono mut">${esc(x.env_name)}</span>` },
      { t: "", f: x => `<button class="ghost sm" data-check="${x.id}">✓ проверить</button>
          <button class="ghost sm" data-edit="${x.id}">изменить</button>
          <button class="ghost sm" data-del="${x.id}">✕</button>` },
    ], rows, { id: "t-keys" });
    $$("[data-check]").forEach(b => b.onclick = async () => {
      b.textContent = "⏳"; $("#k-status").textContent = "опрашиваем API площадки…";
      const r2 = await post("/api/keys/check", { id: +b.dataset.check });
      $("#k-status").innerHTML = r2.ok === false && !r2.data.ok ? `<span style="color:var(--bad)">${esc(r2.data.status || "ошибка")}</span>` : "готово";
      $("#k-log").textContent = `${r2.data.status || ""} → ${r2.data.detail || ""}`;
      pageKeys();
    });
    $$("[data-del]").forEach(b => b.onclick = async () => {
      if (!confirm("Удалить ключ кабинета? Историю карточек это не тронет.")) return;
      await post("/api/keys/delete", { id: +b.dataset.del }); pageKeys();
    });
    if ($("#k-rescan")) $("#k-rescan").onclick = async () => {
      $("#k-status").textContent = "пересканируем dop/.env…";
      const r2 = await get("/api/keys?rescan=1");
      $("#k-status").textContent = `пересканировано: ${r2.n} кабинетов · с ключом ${r2.with_key}`;
      pageKeys();
    };
    $$("[data-edit]").forEach(b => b.onclick = () => {
      const row = rows.find(x => x.id === +b.dataset.edit); if (!row) return;
      $("#k-mp").value = row.marketplace; $("#k-label").value = row.label;
      $("#k-cid").value = row.client_id || ""; $("#k-env").value = row.env_name || "";
      $("#k-key").value = ""; $("#k-secret").value = "";
      $("#k-save").dataset.edit = row.id;
      $("details.kadd").open = true;
      $("#k-status").textContent = "правим «" + row.label + "»: поле ключа пустое = оставить как было";
    });
  }

  function bindKeys() {
    const sv = $("#k-save");
    if (sv) sv.onclick = async () => {
      const body = { marketplace: $("#k-mp").value, slug: "", label: $("#k-label").value.trim(),
                     client_id: $("#k-cid").value.trim(), api_key: $("#k-key").value.trim(),
                     secret: $("#k-secret").value.trim(), env_name: $("#k-env").value.trim(),
                     active: 1 };
      if (!body.label) return toast("нужно название кабинета");
      body.slug = body.label.toLowerCase().replace(/[^a-zа-я0-9]+/gi, "_").replace(/^_|_$/g, "");
      const r = await post("/api/keys/save", body);
      toast(r.ok ? "ключ сохранён в " + ((r.data && r.data.env_name) || "базу") : "не удалось: " + (r.data.error || ""));
      $("#k-key").value = ""; $("#k-secret").value = ""; sv.dataset.edit = "";
      pageKeys();
    };
    $$(".chip.mpk").forEach(b => b.onclick = () => { b.classList.toggle("on");
      ST.mpsK = $$(".chip.mpk").filter(x => x.classList.contains("on")).map(x => x.dataset.mp); });
  }

  /* ── маршрутизация страниц ── */
  /* ══ ЖУРНАЛ ФРОНТА: ошибки страницы сами просятся в системный журнал ══ */
  function blog(lvl, msg, detail) {
    try {
      fetch("/api/log", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ level: lvl, msg: msg, detail: String(detail || "").slice(0, 700),
                               page: ST.page || "", where: ST.sec || "" }) });
    } catch (e) { /* журнал не имеет права ронять интерфейс */ }
  }
  if (window.addEventListener) {                     // браузер шлёт ошибки страниц в журнал
    window.addEventListener("error", ev => blog("error", "ошибка страницы",
      (ev.message || "") + " @ " + ((ev.filename || "").split("/").pop()) + ":" + ev.lineno));
    window.addEventListener("unhandledrejection", ev => blog("error", "отклонённый промис",
      String((ev.reason && ev.reason.message) || ev.reason).slice(0, 400)));
  }

  function jobPoll(sel, done) {
    return get("/api/jobs").then(j => {
      const keys = Object.keys(j || {});
      const run = keys.filter(k => j[k] && j[k].running);
      const err = keys.filter(k => j[k] && j[k].error);
      const bits = run.map(k => "<b>" + esc(j[k].label || k) + "</b> — выполняется");
      if (err.length) {
        const e = j[err[err.length - 1]];
        bits.push("<span class='bad'>последняя ошибка: " + esc(e.error) + "</span>");
      }
      JOBS_HTML = bits.join(" · ");
      const node = $(sel);
      if (node) node.dataset.jobs = bits.length ? "on" : "";
      if (run.length) setTimeout(() => jobPoll(sel, done), 2500);
      else if (done) done();
      return run.length;
    }).catch(e => { blog("warn", "не опросил статус заданий", e.message); return 0; });
  }
  let JOBS_HTML = "";

  /* ══ ОТГРУЗКА ФБО ══════════════════════════════════════════════════
     Позиция = размерная строка (модель+цвет+размер). Данные: TS за период + кабинет. */
  let FB = null, FBM = null, FBDONE = false;

  let FB_CABS = [], Q_CABS = [];      // выбранные кабинеты на «Отгрузке ФБО» и в «Картине»
  function fboState() {
    const g = s => $(s) ? $(s).value : "";
    return { cab: FB_CABS.join(","), from: g("#f-from"), to: g("#f-to"), horizon: g("#f-hz"),
             basis: g("#f-basis"), step: g("#f-step"), min: g("#f-min"),
             div5: !$("#f-div5") || $("#f-div5").checked, keep: !$("#f-keep") || $("#f-keep").checked,
             cover: !$("#f-cover") || $("#f-cover").checked, all: !!($("#f-all") && $("#f-all").checked),
             q: g("#f-q") };
  }

  function fboQs() {
    const s = fboState(), p = new URLSearchParams();
    p.set("mp", (ST.mps.length === 1 ? ST.mps[0] : "Ozon"));
    if (s.cab) p.set("cab", s.cab);
    if (s.from) p.set("from", s.from);
    if (s.to) p.set("to", s.to);
    if (s.horizon) p.set("horizon", s.horizon);
    p.set("basis", s.basis || "orders");
    p.set("step", s.step || 5); p.set("keep_min", s.min || 5);
    p.set("div5", s.div5 ? 1 : 0); p.set("keep_fbs", s.keep ? 1 : 0);
    p.set("cover", s.cover ? 1 : 0);
    if (s.all) p.set("only_deficit", 0);
    if (s.q) p.set("q", s.q);
    return "?" + p.toString();
  }

  function bindFbo() {
    if (FBDONE) return; FBDONE = true;
    ["#f-from", "#f-to", "#f-hz", "#f-basis", "#f-step", "#f-min", "#f-q"].forEach(sel => {
      const e = $(sel); if (e) e.onchange = e.oninput = () => {
        if (sel === "#f-q") { clearTimeout(window._fbq); window._fbq = setTimeout(pageFbo, 300); }
        else pageFbo(true);
      };
    });
    ["#f-div5", "#f-keep", "#f-cover", "#f-all"].forEach(sel => {
      const e = $(sel); if (e) e.onchange = () => pageFbo(true); });
    const b1 = $("#f-rows");
    if (b1) b1.onclick = () => {
      const s = fboState();
      post("/api/fbo/sizes", { mp: (ST.mps.length === 1 ? ST.mps[0] : "Ozon"),
                               from: s.from || "", to: s.to || "" }).then(r => {
        if (!r.ok) { toast("Не удалось: " + (r.data && r.data.error || "")); blog("error", "запуск выгрузки размеров", JSON.stringify(r.data)); }
        else { toast("Поехали: размеры из TS за " + (s.from || "") + " → " + (s.to || "")); jobPoll("#f-note", () => pageFbo(true)); }
      });
    };
    const b2 = $("#f-cab-pull");
    if (b2) b2.onclick = () => {
      const s = fboState();
      post("/api/fbo/cabinet", { mp: "Ozon", cab: s.cab || "", products: true }).then(r => {
        if (!r.ok) { toast("Кабинет не ответил: " + (r.data && r.data.error || "")); blog("error", "запуск выгрузки кабинета", JSON.stringify(r.data)); }
        else { toast("Читаю кабинет: штрихкоды и склады"); FBM = null; jobPoll("#f-note", () => pageFbo(true)); }
      });
    };
    const b3 = $("#f-csv");
    if (b3) b3.onclick = () => {
      if (!FB || !FB.rows || !FB.rows.length) { toast("Нечего выгружать — нет строк в этом разрезе"); return; }
      window.location = "/api/fbo/csv" + fboQs();
      blog("info", "выгрузили CSV ФБО", (FB.rows || []).length + " строк");
    };
    const b4 = $("#f-xlsx");
    if (b4) b4.onclick = () => { window.location = "/api/fbo/xlsx" + fboQs(); };
  }

  async function pageFbo() {
    bindFbo();
    const mp = (ST.mps.length === 1 ? ST.mps[0] : "Ozon");
    if (!FBM || FBM.mp !== mp) { try { FBM = await get("/api/fbo/meta?mp=" + mp); } catch (e) { FBM = { cabs: [] }; } }
    cabPick("#fb-cab-btn", "#fb-cab-pop", (FBM.cabs || []).map(c =>
      ({ id: c.label, label: c.label, brand: c.brand || "кабинеты", sub: c.mp || "" })),
      FB_CABS, v => { FB_CABS = v; pageFbo(true); }, "все кабинеты площадки");
    const f = $("#f-from"), tt = $("#f-to");
    const w = (FBM && FBM.sizes_windows && FBM.sizes_windows[0]) || null;
    if (w) { if (f && !f.value) f.value = w.frm; if (tt && !tt.value) tt.value = w.to; }
    FB = await get("/api/fbo" + fboQs());
    const T = FB.totals || {};
    $("#f-kpis").innerHTML = [
      ["позиций к отгрузке", nf(T.positions || 0), "модель+цвет+размер"],
      ["штук везём", nf(T.units || 0), "кратно пачке, с учётом минимума на ФБС"],
      ["без кратности было бы", nf(T.raw_units || 0), T.below_step_units ? "разница " + nf(T.below_step_units) + " шт — это лишние штуки до пачки" : "совпадает"],
      ["остаток ФБО", nf(T.fbo_total || 0), "кабинет / TS"],
      ["остаток ФБС", nf(T.fbs_total || 0), "кабинет / TS"],
      ["заказов за период", nf(T.orders || 0), "TrueStats"],
      ["выкупов", nf(T.sales || 0), "TrueStats"],
      ["штрихкоды расходятся", nf(T.barcodes_diff || 0), "TS ≠ кабинет — в Excel едет кабинет"],
      ["без штрихкода", nf(T.no_barcode || 0), "не отдадим на склад"]
    ].map(([n, v, s]) => `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div><div class="ks">${esc(s)}</div></div>`).join("");

    const per = FB.period || {};
    let note = "";
    if (FB.empty) note = "<b>данных за период нет.</b> " + esc(FB.why || "") + " — нажмите «размеры из TS».";
    else {
      note = `окно расчёта <b>${esc((FB.window || [])[0] || "")} → ${esc((FB.window || [])[1] || "")}</b> (${FB.days} дн.) · везём на ${FB.horizon} дн. · ` +
        `база: <b>${FB.basis === "sales" ? "выкупы" : "заказы"}</b> · ` +
        (FB.div5 ? `кратно ${FB.step}` : "без округления") + " · " +
        (FB.keep_fbs ? `на ФБС оставляем ≥ ${FB.keep_min}` : "остаток на ФБС не ограничиваем") +
        ` · кабинет: ${esc(FB.cab || "—")}${FB.cab_age ? " · " + esc(FB.cab_age) : ""}` +
        ` · пропущено: «хватает ФБО» ${FB.skipped.covered}, «не с чего везти (ФБС ≤ минимума)» ${FB.skipped.no_fbs}` +
        (FB.skipped.below_step ? `, «меньше одной пачки» ${FB.skipped.below_step}` : "") +
        (FB.skipped.merged ? ` · склеено дублей ${FB.skipped.merged}` : "") + ". " + esc(FB.note || "");
    }
    if (FB.window_note) note = `<span class="bad">${esc(FB.window_note)}</span><br>` + note;
    const SM = (FBM && FBM.summary) || {};
    if (FBM) note += `<br><span class="mut">источники: размеры — TrueStats products/sizes` +
      (SM.sizes_rows ? ` (${nf(SM.sizes_rows)} строк, свежайшее окно до ${esc(SM.sizes_to || "—")})` : " (пусто)") +
      ` · штрихкоды и остатки — кабинет площадки` + (SM.cab_age ? `, ${esc(SM.cab_age)}` : " (не качался)") +
      ` · склады — ${esc(SM.wh_src || "нет данных")}` + (SM.warehouses ? ` (${nf(SM.warehouses)})` : "") +
      `${SM.warehouses_own ? ` · свои склады: ${esc(SM.own_src || "TrueStats")} (${SM.warehouses_own})` : ""}</span>`;
    if (JOBS_HTML) note = `<span class="mut">${JOBS_HTML}</span><br>` + note;
    $("#f-note").innerHTML = note;

    const rows = FB.rows || [];
    table("#t-fbo", [
      { t: "Артикул (модель/цвет/размер)", k: "vendor_code",
        f: r => `<b>${esc(r.vendor_code)}</b><div class="src mono">TS ${esc(r.nm_id || r.article)} · кабинет ${esc(r.offer_id || "—")}</div>` },
      { t: "Баркод", k: "barcode", f: r => `<span class="mono ${r.barcode ? "ok" : "bad"}">${esc(r.barcode || "—")}</span>` +
        `<div class="src">${r.barcode_src === "кабинет" ? "<b>кабинет</b>" : esc(r.barcode_src)}` +
        (r.barcode_match === "diff" ? ` <span class="bad">≠TS ${esc(r.barcode_ts)}</span>` : "") +
        ((r.gtins || []).length > 1 ? ` <span class="mut">+${(r.gtins || []).length - 1}</span>` : "") + "</div>" },
      { t: "Отвезти", k: "ship", num: 1, f: r => `<b class="ok">${nf(r.ship)}</b>` },
      { t: "Останется на ФБС", k: "remain_fbs", num: 1, f: r => nf(r.remain_fbs) },
      { t: "Куда везём", k: "wh", f: r => `<span title="${esc((r.wh_list || []).map(x => x.wh + ": " + x.qty + " шт · " + x.grade + (x.cluster ? " · " + x.cluster : "")).join("\n"))}">${esc(r.wh || "—")}<div class="src">${esc(r.wh_grade || "")}</div></span>` },
      { t: "Заказов", k: "orders", num: 1, f: r => nf(r.orders) },
      { t: "Выкупов", k: "sales", num: 1, f: r => nf(r.sales) },
      { t: "% выкупа", k: "buyout_pct", num: 1, f: r => r.buyout_pct == null ? "—" : nf(r.buyout_pct, 1) + "%" },
      { t: "В пути к клиенту", k: "in_way", num: 1,
        f: r => nf(r.in_way) + (r.in_way ? `<div class="src">выкупят ${nf(r.in_way_gone)} · вернутся <b>${nf(r.in_way - r.in_way_gone)}</b>${r.in_way_from ? ` <span class="mut">+возвраты ${nf(r.in_way_from)}</span>` : ""}</div>` : "") },
      { t: "ФБО", k: "fbo", num: 1, f: r => nf(r.fbo) },
      { t: "ФБС", k: "fbs", num: 1, f: r => nf(r.fbs) },
      { t: "Темп/день", k: "rate_day", num: 1, f: r => nf(r.rate_day, 1) },
      { t: "Потребность", k: "need", num: 1, f: r => nf(r.need) },
      { t: "Покрытие", k: "covered", num: 1, f: r => nf(r.covered) + `<div class="src">ФБО + возвраты</div>` },
      { t: "Дефицит", k: "deficit", num: 1, f: r => nf(r.deficit) },
      { t: "Можно с ФБС", k: "cap_fbs", num: 1,
        f: r => nf(r.cap_fbs) + (r.step_lost ? `<div class="src">−${nf(r.step_lost)} до пачки</div>` : "") },
      { t: "КСЗ, недель", k: "weeks_cover", num: 1, f: r => r.weeks_cover == null ? "—" : nf(r.weeks_cover, 1) },
      { t: "Как считали", k: "trace",
        f: r => `<span class="mut" title="${esc(r.trace || "")}">${esc((r.trace || "").slice(0, 64))}${(r.trace || "").length > 64 ? "…" : ""}</span>` }
    ], rows, { id: "t-fbo", rerender: () => pageFbo(true),
               rowClick: r => r.model && r.model !== "—" && openDrill(r.model) });
    const c = $("#s-count");
    if (c) c.textContent = "";
  }

  /* ══ КАРТИНА: понедельная матрица заказов/выкупов ═══════════════ */
  let PC = null, PCDONE = false;

  function picQs() {
    const p = new URLSearchParams();
    p.set("mp", (ST.mps.length === 1 ? ST.mps[0] : "Ozon"));
    if (Q_CABS.length) p.set("cab", Q_CABS.join(","));   // мультивыбор кабинетов
    if ($("#q-n")) p.set("n", $("#q-n").value || 8);
    if ($("#q-anchor") && $("#q-anchor").value) p.set("anchor", $("#q-anchor").value);
    if ($("#q-q") && $("#q-q").value) p.set("q", $("#q-q").value);
    if ($("#q-sort")) p.set("sort", $("#q-sort").value);
    return "?" + p.toString();
  }

  function bindPicture() {
    if (PCDONE) return; PCDONE = true;
    ["#q-n", "#q-anchor", "#q-sort"].forEach(s => { const e = $(s); if (e) e.onchange = () => pagePicture(); });
    const q = $("#q-q"); if (q) q.oninput = () => { clearTimeout(window._pq); window._pq = setTimeout(pagePicture, 300); };
    const b = $("#q-build");
    if (b) b.onclick = () => post("/api/picture/build", { mp: (ST.mps.length === 1 ? ST.mps[0] : "Ozon"),
      cab: Q_CABS.join(","), n: $("#q-n") ? +$("#q-n").value : 8,
      anchor: $("#q-anchor") ? $("#q-anchor").value : "" }).then(r => {
      if (!r.ok) { toast("Не запустилось: " + (r.data && r.data.error || "")); blog("error", "запуск сборки недель", JSON.stringify(r.data)); }
      else { toast("Собираю недели из TS — это несколько минут"); jobPoll("#q-note", () => pagePicture()); }
    });
    const x = $("#q-xlsx");
    if (x) x.onclick = () => {
      if (!PC || !PC.rows.length) { toast("Нет строк для выгрузки"); return; }
      const weeks = (PC.totals.by_week || []).map(w => w.label);
      const head = ["Артикул", "ФБС", "ФБО", "Остаток", "КСЗ год", "КСЗ неделя", "Комментарий", "Дата выхода"]
        .concat(weeks.flatMap(w => [w + " заказы", w + " выкуп", w + " %выкупа"]));
      const lines = [head.join(";")].concat(PC.rows.map(r => [
        r.article, r.fbs, r.fbo, r.stock, r.ksd_year == null ? "" : r.ksd_year,
        r.ksd_week == null ? "" : r.ksd_week, r.note, r.launch
      ].concat((r.cells || []).flatMap(c => [c.orders, c.sales, c.buyout == null ? "" : (c.buyout * 100).toFixed(1)]))
        .join(";")));
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv;charset=utf-8" }));
      a.download = "MVD-kartina-" + (PC.mp || "") + "-" + new Date().toISOString().slice(0, 10) + ".csv";
      a.click(); blog("info", "Картина выгружена CSV", PC.rows.length + " строк");
    };
  }

  async function pagePicture() {
    bindPicture();
    if (!PC) {
      try { PC = await get("/api/picture" + picQs()); }
      catch (e) { blog("error", "Картина не загрузилась", e.message); throw e; }
    } else PC = await get("/api/picture" + picQs());
    const an = $("#q-anchor");
    if (an && !an.value && PC.weeks && PC.weeks.length) an.value = PC.weeks[PC.weeks.length - 1].to;
    const mp = (ST.mps.length === 1 ? ST.mps[0] : "Ozon");
    if (!FBM) { try { FBM = await get("/api/fbo/meta?mp=" + mp); } catch (e) { FBM = { cabs: [] }; } }
    cabPick("#q-cab-btn", "#q-cab-pop", ((FBM && FBM.cabs) || []).map(c =>
      ({ id: c.label, label: c.label, brand: c.brand || "кабинеты", sub: c.mp || "" })),
      Q_CABS, v => { Q_CABS = v; PC = null; pagePicture(); }, "все кабинеты площадки");
    const T = PC.totals || {};
    $("#q-kpis").innerHTML = [
      ["артикулов", nf(T.positions || 0), "модель + цвет"],
      ["заказов (последн. неделя)", nf(T.orders || 0), "TS products/sizes"],
      ["выкупов", nf(T.sales || 0)],
      ["% выкупа", T.buyout == null ? "—" : (T.buyout * 100).toFixed(1) + "%"],
      ["недель в матрице", nf(T.weeks || 0) + " из " + nf(PC.n || 0), PC.missing && PC.missing.length ? "нет " + PC.missing.length : "полностью"],
      ["остаток ФБО", nf(T.fbo || 0)], ["остаток ФБС", nf(T.fbs || 0)],
      ["реализация", money(T.realisation || 0)], ["прибыль", money(T.profit || 0)]
    ].map(([n, v, s]) => `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div><div class="ks">${esc(s || "")}</div></div>`).join("");
    let note = (PC.how || "") + " · " + (PC.note || "");
    if (JOBS_HTML) note = `<span class="mut">${JOBS_HTML}</span><br>` + note;
    $("#q-note").innerHTML = esc(PC.how || "") + " " + esc(PC.note || "") + (JOBS_HTML ? "<br>" + JOBS_HTML : "");

    const weeks = T.by_week || [];
    const base = [["Артикул", "article"], ["ФБС", "fbs"], ["ФБО", "fbo"], ["Ост", "stock"],
                  ["КСЗ год", "ksd_year"], ["КСЗ нед", "ksd_week"], ["Коммент.", "note"], ["Дата выхода", "launch"]];
    let h = "<thead><tr>" + base.map(([a]) => `<th rowspan="2">${a}</th>`).join("") +
      weeks.map(w => `<th colspan="3" class="num">${esc(w.label)}</th>`).join("") + "<th rowspan=\"2\">Рост</th></tr><tr>" +
      weeks.map(() => '<th class="num">зак</th><th class="num">вык</th><th class="num">%</th>').join("") + "</tr></thead>";
    const cell = (v, cls, heat) => `<td class="num${cls || ""}${heat ? " ht" : ""}"` +
      (heat ? ` style="background:${heat}"` : "") + `>${v == null || v === "" ? "—" : v}</td>`;
    // тепловая шкала: доля в максимумe строки → подложка
    const tint = (v, max, hue) => {
      if (v == null || !max) return "";
      const a = Math.max(0, Math.min(1, v / max));
      return `rgba(${hue},${(0.10 + 0.42 * a).toFixed(3)})`;
    };
    // % выкупа: 0% → красный, 40% → нейтральный, 90%+ → зелёный
    const buyBg = b => {
      if (b == null) return "";
      const x = Math.max(0, Math.min(1, b));
      return x < 0.35 ? `rgba(229,72,77,${(0.34 - 0.24 * (x / 0.35)).toFixed(3)})`
        : x > 0.65 ? `rgba(16,185,129,${(0.14 + 0.30 * ((x - 0.65) / 0.35)).toFixed(3)})` : "";
    };
    // рост: сила изменения важнее знака — просадка в 50% и рост в 50% должны быть видны сразу
    const growCell = g => {
      if (g == null) return '<td class="num">—</td>';
      const p = Math.round(g * 100), a = Math.abs(g);
      const cls = a < 0.15 ? "mut" : g > 0 ? (a > 0.5 ? "pos strong" : "pos") : (a > 0.5 ? "neg strong" : "neg");
      const arrow = a < 0.15 ? "→" : g > 0 ? (a > 0.5 ? "▲▲" : "▲") : (a > 0.5 ? "▼▼" : "▼");
      const bg = g > 0 ? `rgba(16,185,129,${Math.min(0.42, 0.10 + a * 0.45).toFixed(3)})`
                       : `rgba(229,72,77,${Math.min(0.42, 0.10 + a * 0.45).toFixed(3)})`;
      return `<td class="num ht" style="background:${bg}"><span class="${cls}">${arrow} ${p > 0 ? "+" : ""}${p}%</span></td>`;
    };
    const wmax = Math.max(1, ...weeks.map(w => w.orders || 0));
    let body = "<tbody><tr class=\"tot\"><td>ИТОГО</td>" + cell(T.fbs) + cell(T.fbo) + cell((T.fbs || 0) + (T.fbo || 0)) +
      "<td class=\"num\">—</td><td class=\"num\">—</td><td></td><td></td>" +
      weeks.map(w => cell(nf(w.orders), "", tint(w.orders, wmax, "99,132,255")) + cell(nf(w.sales)) +
        cell(w.buyout == null ? "—" : (w.buyout * 100).toFixed(1) + "%", "", buyBg(w.buyout))).join("") +
      growCell(null) + "</tr>";
    body += (PC.rows || []).map(r0 => { const r = Object.assign({}, r0, {
      peak: Math.max(1, ...(r0.cells || []).map(c => Math.max(c.orders || 0, c.sales || 0))) });
      return "<tr><td><b>" + esc(r.article) + "</b>" +
      (r.color ? "" : "") + "</td>" + cell(r.fbs) + cell(r.fbo) + cell(r.stock) +
      cell(r.ksd_year == null ? "—" : nf(r.ksd_year, 1),
           r.ksd_year == null ? "mut" : r.ksd_year < 1 ? "bad" : r.ksd_year < 3 ? "warn" : "ok") +
      cell(r.ksd_week == null ? "—" : nf(r.ksd_week, 1),
           r.ksd_week == null ? "mut" : r.ksd_week < 1 ? "bad" : r.ksd_week < 2 ? "warn" : "ok") +
      `<td><input class="inp sm-in" data-note="${esc(r.key)}" value="${esc(r.note || "")}" placeholder="РК / новинка" style="width:96px"></td>` +
      `<td><button class="cal-btn sm ln-btn" data-launch="${esc(r.key)}" title="дата запуска модели">${r.launch ? esc(dm(r.launch)) : "дата"}</button></td>` +
      (r.cells || []).map(c => cell(nf(c.orders), "", tint(c.orders, r.peak || 1, "99,132,255")) +
        cell(nf(c.sales), "", tint(c.sales, r.peak || 1, "167,139,250")) +
        cell(c.buyout == null ? "—" : (c.buyout * 100).toFixed(1) + "%",
             c.buyout != null && c.buyout < 0.35 ? " bad" : "", buyBg(c.buyout))).join("") +
      growCell(r.growth) + "</tr>"; }),
    $("#t-pic").innerHTML = h + body + "</tbody>";
    $$("#t-pic input[data-note]").forEach(inp => inp.onchange = () => saveNote(inp));
    $$("#t-pic .ln-btn").forEach(b => b.onclick = () => openLaunchCal(b));
  }

  /* дата запуска модели: одна панель календаря на всю таблицу, а не 1000 системных пикеров */
  let LNCAL = null, LN_KEY = "", LN_BTN = null;
  function openLaunchCal(btn) {
    LN_KEY = btn.dataset.launch; LN_BTN = btn;
    if (!LNCAL) LNCAL = Cal({ btn: "#ln-none", pop: "#ln-cal-pop", single: true, months: 1,
      get: () => { const r = (PC.rows || []).find(x => x.key === LN_KEY); return { from: (r && r.launch) || "", to: "" }; },
      onPick: (a) => {
        const row = (PC.rows || []).find(x => x.key === LN_KEY);
        if (!row) return;
        post("/api/picture/note", { mp: PC.mp, model: LN_KEY, note: row.note, launch: a }).then(r => {
          if (!r.ok) { toast("Дата не сохранилась: " + ((r.data && r.data.error) || "")); return; }
          row.launch = a; if (LN_BTN) LN_BTN.textContent = dm(a); toast("Дата запуска сохранена");
        });
      } });
    LNCAL.open();
    const h = $("#ln-cal-pop"); if (h) h._hit = Date.now();   // клик по кнопке строки не должен её закрыть
  }

  function saveNote(inp) {
    const key = inp.dataset.note || inp.dataset.launch;
    const row = (PC.rows || []).find(r => r.key === key);
    if (!row) return;
    const isNote = !!inp.dataset.note;
    post("/api/picture/note", { mp: PC.mp, model: key,
                                note: isNote ? inp.value : row.note,
                                launch: isNote ? row.launch : inp.value }).then(r => {
      if (!r.ok) { toast("Пометка не сохранилась: " + (r.data && r.data.error || "")); blog("error", "сохранение пометки", JSON.stringify(r.data)); }
      else { row[isNote ? "note" : "launch"] = inp.value; toast("Пометка сохранена"); }
    });
  }

  /* ══ СИСТЕМНЫЙ ЖУРНАЛ ════════════════════════════════════════════ */
  let LGDONE = false;
  async function pageLog() {
    const p = new URLSearchParams({ n: 400 });
    if ($("#g-lvl") && $("#g-lvl").value) p.set("lvl", $("#g-lvl").value);
    if ($("#g-day") && $("#g-day").value) p.set("day", $("#g-day").value);
    const d = await get("/api/log?" + p.toString());
    if (!LGDONE) {
      LGDONE = true;
      $("#g-refresh").onclick = () => pageLog();
      $("#g-lvl").onchange = () => pageLog();
      $("#g-day").onchange = () => pageLog();
      $("#g-dl").onclick = () => { window.location = "/api/log/download" + ($("#g-day").value ? "?day=" + $("#g-day").value : ""); };
    }
    const S = d.summary || {};
    $("#g-kpis").innerHTML = [["событий за сутки", nf(S.events || 0)], ["ошибок", nf(S.errors || 0)],
      ["предупреждений", nf(S.warns || 0)], ["файлов журнала", nf((d.files || []).length)]]
      .map(([n, v]) => `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div></div>`).join("");
    const areas = (S.areas || []).map(([a, c]) => `${a}: ${c.error ? c.error + " err" : ""}${c.warn ? " " + c.warn + " warn" : ""} ${c.info || 0} inf`).join(" · ");
    $("#g-note").innerHTML = "области: " + esc(areas || "—") +
      " · чтобы прислать мне журнал: кнопка «скачать журнал», файл читается как текст";
    const ev = (d.events || []).slice().reverse();
    $("#g-list").innerHTML = ev.length ? ev.map(e => {
      const ctx = e.ctx ? Object.keys(e.ctx).map(k => `${k}=${String(e.ctx[k]).slice(0, 120)}`).join(" ") : "";
      return `<div class="li ${e.lvl}"><span class="mono">${esc((e.t || "").slice(11))}</span> <b>${esc(e.lvl)}</b> ` +
        `<span class="mut">[${esc(e.area || "")}]</span> ${esc(e.msg || "")}` +
        (ctx ? `<div class="src mono">${esc(ctx)}</div>` : "") + "</div>";
    }).join("") : '<div class="mut">за этот день событий нет</div>';
  }

  /* ══ ШТРИХКОДЫ: база знаний по GTIN ══════════════════════════════════ */
  let KBX = null, KBMPS = [];
  const KB_MP = ["Ozon", "WB", "YM"];
  async function pageKb(force) {
    const q = ($("#k-q").value || "").trim();
    const mp = KBMPS.length === 1 ? KBMPS[0] : "";
    if (force) KBX = null;
    KBX = KBX || await get("/api/kb" + qs({ q: q, mp: mp, limit: 500 }));
    let rows = KBX.rows || [];
    if ($("#k-cross").checked) rows = rows.filter(r => r.cross);
    if ($("#k-conf").checked) rows = rows.filter(r => r.conflict);
    const S = KBX.stats || {};
    $("#k-kpis").innerHTML = [
      ["штрихкодов GTIN", nf(S.gtin || 0), "уникальных, все 13-значные"],
      ["валидных EAN-13", nf(S.gtin_valid || 0), "контрольная цифра сходится"],
      ["связок 2+ площадок", nf(S.cross_mp || 0), "один баркод = одна вещь везде"],
      ["моделей", nf(S.models || 0), "после склейки по баркоду"],
      ["привязок артикулов", nf(S.sku || 0), "GTIN ↔ артикул площадки"],
      ["спорных имён", nf(S.conflicts || 0), "один GTIN, разные названия"],
    ].map(([n, v, s]) => `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div><div class="ks">${esc(s)}</div></div>`).join("");
    $("#k-count").textContent = rows.length + " строк";
    const chips = $("#k-mp");
    if (chips) chips.innerHTML = ['<button class="chip' + (KBMPS.length ? "" : " on") + '" data-mp="">все</button>']
      .concat(KB_MP.map(m => `<button class="chip${KBMPS.indexOf(m) >= 0 ? " on" : ""}" data-mp="${m}">${m}</button>`)).join("");
    $$("#k-mp .chip").forEach(b => b.onclick = () => {
      const m = b.dataset.mp;
      KBMPS = m ? (KBMPS.length === 1 && KBMPS[0] === m ? [] : [m]) : [];
      KBX = null; pageKb(true);
    });
    const art = it => KB_MP.filter(m => (it[m] || []).length).map(m => {
      const x = (it[m] || [])[0] || {};
      const code = m === "Ozon" ? (x.offer_id || x.nm_id) : (x.vendor_code || x.nm_id);
      return `<div class="src"><b>${m}</b> ${esc(code || "—")}${x.nm_id && code !== x.nm_id ? " · " + esc(x.nm_id) : ""}${x.cab ? " · " + esc(x.cab) : ""}</div>`;
    }).join("");
    table("#t-kb", [
      { t: "GTIN", k: "gtin", f: r => `<span class="mono ${r.cross ? "ok" : r.conflict ? "bad" : ""}"><b>${esc(r.gtin)}</b></span>` +
          (r.is_valid ? "" : '<div class="src bad">EAN-13 не сходится</div>') },
      { t: "Модель", k: "model", f: r => `<b>${esc(r.model)}</b><div class="src mono">${esc(r.model_key || "")}</div>` },
      { t: "Цвет", k: "color", f: r => esc(r.color || "—") },
      { t: "Размер", k: "size", f: r => esc(r.size || "—") },
      { t: "Где этот баркод", k: "mps", f: r => (r.mps || "").split(",").filter(Boolean).map(m =>
          `<span class="tag${r.cross ? " ok" : ""}">${esc(m)}</span>`).join(" ") +
          `<div class="src">${esc(r.cabs || "")}</div>` },
      { t: "Артикулы площадок", k: "items", f: r => art(r.items || {}) },
      { t: "Размеров у модели", k: "sizes_n", num: 1, f: r => nf(r.sizes_n || 0) },
      { t: "Источник", k: "sources", f: r => `<span class="mut">${esc(r.sources || "")}</span>` },
      { t: "Замечание", k: "note", f: r => r.conflict ? `<span class="bad">${esc(r.note || "")}</span>` : `<span class="mut">${esc(r.note || "")}</span>` },
    ], rows, { id: "t-kb", rerender: () => pageKb(true), rowClick: r => kbTree(r.model_key) });
    const src = (S.by_mp || []).map(x => `${x.mp}: ${nf(x.gtins)} штрихкодов`).join(" · ");
    let note = `База собирается автоматически из того, что уже лежит локально: кабинет Ozon (` +
      `offer_id + штрихкод размера), TrueStats-размеры (GTIN у WB), кабинет WB (nmID, vendorCode, skus по размерам).` +
      (src ? ` Сейчас: ${src}.` : "") +
      ` Пока баркод не пришёл из кабинета WB, связка Ozon↔WB идёт по имени модели и цвету — её видно в замечаниях.`;
    if (S.conflicts) note += ` <b>Спорных имён ${nf(S.conflicts)}</b>: один и тот же GTIN площадки называют по-разному — ` +
      `для вас это сигнал, что карточку на одной из площадок завели с другим названием.`;
    $("#k-note").innerHTML = note + (JOBS_HTML ? `<br><span class="mut">${JOBS_HTML}</span>` : "");
    const b1 = $("#k-pull");
    if (b1) b1.onclick = () => { post("/api/kb/pull", {}).then(r => {
      if (!r.ok) { toast("Не запустилось: " + ((r.data && r.data.error) || "")); return; }
      toast("Читаю карточки WB: nmID, vendorCode, штрихкоды по размерам");
      jobPoll("#k-note", () => { KBX = null; pageKb(true); }); }); };
    const b2 = $("#k-csv");
    if (b2) b2.onclick = () => { window.location = "/api/kb/csv" + qs({ q: q, mp: mp, limit: 5000 }); };
  }

  async function kbTree(key) {
    if (!key) return;
    const d = await get("/api/kb/tree" + qs({ model: key }));
    if (d.error) { toast(d.error); return; }
    const m = d.model || {};
    const html = `<div class="sub">модель <b>${esc(m.model || "")}</b> · бренд ${esc(m.brand || "—")} · ` +
      `штрихкодов ${nf(m.gtin_n || 0)} · цветов ${nf(m.colors || 0)} · площадок: ${esc(m.mp_list || "—")}</div>` +
      (d.tree || []).map(col => `<div class="kbcol"><div class="kbh">${esc(col.color)}</div>` +
        (col.sizes || []).map(sz => `<div class="kbsz"><b>${esc(sz.size)}</b> ` +
          `<span class="mono mut">${(sz.gtins || []).join(" · ")}</span>` +
          Object.keys(sz.by_mp || {}).map(mp => `<div class="src"><b>${esc(mp)}</b> ` +
            (sz.by_mp[mp] || []).slice(0, 4).map(i => esc(i.offer_id || i.vendor_code || i.nm_id || i.article || "—")).join(", ") +
            `</div>`).join("") + "</div>").join("") + "</div>").join("");
    modal("Модель · " + (m.model || key), html);
  }

  /* ══ ДАННЫЕ: что загружено по дням, дыры, докачка, правки, разделы API ══ */
  let HUBX = null, HREG = null;
  async function pageHub(force) {
    if (force) HUBX = null;
    HUBX = HUBX || await get("/api/hub" + qs({}));
    const cov = HUBX.coverage || { days: [], sources: [] };
    const days = cov.days || [];
    const reg = HUBX.registry || {};
    const gaps = (cov.sources || []).reduce((a, s) => a + (s.missing || []).length, 0);
    const pd = (cov.sources || []).find(s => s.key === "products_day") || {};
    $("#h-kpis").innerHTML = [
      ["строк в базе", nf(cov.total_rows || 0), "все источники за выбранный период"],
      ["дней с товарами", (pd.have || 0) + " / " + days.length, "основа витрин: продажи, прибыль, остатки"],
      ["дыр по дням", nf(gaps), "источник × день, где данных нет"],
      ["ручек API подключено", (reg.used || 0) + " / " + (reg.total || 0), "из живой спецификации TrueStats"],
      ["подневных ручек", nf(reg.daily || 0), "умеют отдавать данные по дням"],
      ["ваших правок", nf(HUBX.edits || 0), "поверх источника, с возможностью вернуть"],
    ].map(([n, v, s]) => `<div class="kpi sm"><div class="kn">${n}</div><div class="kv">${v}</div><div class="ks">${esc(s)}</div></div>`).join("");
    $("#h-span").textContent = `период ${cov.frm} → ${cov.to} · ${days.length} дн · сырых выгрузок ${nf(HUBX.raw_files || 0)} (${short(HUBX.raw_bytes || 0)}Б)`;
    $("#h-note").innerHTML = `Данные качаются по дням и хранятся у вас: период в шапке меняет и таблицы, и графики. ` +
      `Дыру закрывает кнопка ⇣ в строке источника или «докачать всё за период». ` +
      `Правка значения не меняет исходник TrueStats — она применяется поверх и помечается в витринах.`;

    /* матрица источник × день */
    const head = "<tr><th>Источник</th><th>Вид</th><th class='n'>Строк</th>" +
      days.map(d => `<th class="covd">${d.slice(8)}.${d.slice(5, 7)}</th>`).join("") +
      "<th>Дыры</th><th></th></tr>";
    const body = (cov.sources || []).map(s => {
      const cells = days.map(d => {
        if (s.kind !== "daily") return `<td class="cov-na" title="${esc(s.kind === 'snapshot' ? 'снимок, не по дням' : 'окно, не по дням')}">·</td>`;
        const n = (s.days || {})[d] || 0;
        return n ? `<td class="cov-ok" title="${nf(n)} строк">${nf(n)}</td>` : `<td class="cov-gap" title="нет данных">—</td>`;
      }).join("");
      const kind = s.kind === "daily" ? "по дням" : (s.kind === "window" ? "окно" : "снимок");
      const st = s.state ? `<div class="src">${s.state.ok ? "качалось" : "ошибка"}: ${esc((s.state.pulled_at || "").replace("T", " "))}${s.state.ok ? "" : " · " + esc(s.state.note || "")}</div>` : "";
      return `<tr><td><b>${esc(s.title)}</b><div class="src">${esc(s.mp)}${s.op ? " · " + esc(s.op) : " · API площадки"}</div>${st}</td>` +
        `<td>${kind}</td><td class="n">${nf(s.rows || 0)}</td>${cells}` +
        `<td class="n">${(s.missing || []).length ? `<span class="bad">${s.missing.length}</span>` : "0"}</td>` +
        `<td><button class="ghost sm h-pull" data-src="${s.key}" title="докачать ${esc(s.title)} за ${cov.frm}…${cov.to}">⇣</button></td></tr>`;
    }).join("");
    $("#h-cov").innerHTML = head + body;
    $$("#h-cov .h-pull").forEach(b => b.onclick = async () => {
      const src = b.dataset.src;
      const r = await post("/api/hub/pull", { source: src, from: cov.frm, to: cov.to });
      if (!r.ok) { toast("Не запустилось: " + JSON.stringify(r.data).slice(0, 120)); return; }
      toast("Качаю: " + src);
      jobPoll("#h-note", () => { HUBX = null; pageHub(true); });
    });

    /* готовность TS */
    const rd = await get("/api/hub/readiness").catch(() => ({ rows: [] }));
    $("#h-ready-box").innerHTML = !rd.rows || !rd.rows.length
      ? `<div class="note">Готовность ещё не запрашивалась — нажмите «⟳ готовность TrueStats». ${esc(rd.error || "")}</div>`
      : `<table class="tbl"><tr><th>Аккаунт</th><th>Данные</th><th>Статус</th><th>Последний день</th><th>Обновлено</th></tr>` +
        rd.rows.map(r => `<tr><td>${esc(r.account_id)}</td><td>${esc(r.data_type)}</td>` +
          `<td class="${r.status === "complete" ? "good" : "warn"}">${esc(r.status)}</td>` +
          `<td>${esc(r.last_date || "—")}</td><td class="src">${esc((r.error || "").replace("T", " ").slice(0, 19))}</td></tr>`).join("") + "</table>";

    /* разделы API: все 248 операций, что подключено и что осталось */
    HREG = HREG || await get("/api/hub/registry").catch(() => ({ groups: [] }));
    $("#h-api-n").textContent = `${HREG.total || 0} операций · ${HREG.used || 0} подключено · запись в TrueStats отключена (клиент только читает)`;
    $("#h-api").innerHTML = (HREG.groups || []).map(g =>
      `<details class="apig"><summary><b>${esc(g.tag)}</b> <span class="mut">${g.used}/${g.n} подключено · подневных ${g.daily}</span></summary>` +
      `<table class="tbl api"><tr><th>Метод</th><th>Путь</th><th>Что отдаёт</th><th>Вид</th><th>У нас</th></tr>` +
      g.ops.map(o => `<tr><td class="mono">${o.m}</td><td class="mono">${esc(o.p)}</td><td>${esc(o.s)}</td>` +
        `<td>${o.daily ? "по дням" : (o.write ? "запись" : "чтение")}</td>` +
        `<td>${o.source ? `<span class="tag ok">качаем: ${esc(o.source)}</span>` : (o.used ? `<span class="tag">код знает</span>` : `<span class="tag mut">не подключено</span>`)}</td></tr>`).join("") +
      "</table></details>").join("");

    /* правки */
    const ed = await get("/api/hub/edits" + qs({})).catch(() => ({ rows: [], metrics: [] }));
    const sel = $("#h-e-metric");
    if (sel && !sel.innerHTML) sel.innerHTML = (ed.metrics || []).map(m => `<option value="${m}">${m}</option>`).join("");
    const dayInp = $("#h-e-day");
    if (dayInp && !dayInp.value) dayInp.value = cov.to;
    $("#h-edits").innerHTML = !(ed.rows || []).length
      ? "<tr><td class='mut'>Правок пока нет. Выберите день, артикул (можно пусто — на весь день), метрику и значение.</td></tr>"
      : "<tr><th>День</th><th>Артикул</th><th>Метрика</th><th class='n'>Значение</th><th>Комментарий</th><th>Когда</th><th></th></tr>" +
        ed.rows.map(r => `<tr><td>${esc(r.day)}</td><td>${esc(r.article || "все")}</td><td>${esc(r.metric)}</td>` +
          `<td class="n"><b>${nf(r.value)}</b></td><td>${esc(r.note || "")}</td><td class="src">${esc((r.updated_at || "").replace("T", " "))}</td>` +
          `<td><button class="ghost sm h-revert" data-day="${esc(r.day)}" data-art="${esc(r.article || "")}" data-acc="${esc(r.account_id || "")}" data-metric="${esc(r.metric)}">вернуть источник</button></td></tr>`).join("");
    $$("#h-edits .h-revert").forEach(b => b.onclick = async () => {
      await post("/api/hub/override/delete", { day: b.dataset.day, article: b.dataset.art, account_id: b.dataset.acc, metric: b.dataset.metric });
      toast("Правка снята — снова значение источника"); pageHub(true);
    });

    /* что сейчас в источнике по выбранным дню/артикулу/метрике — чтобы правка была осознанной */
    const hubNow = async () => {
      const box = $("#h-e-now"); if (!box) return;
      const day = ($("#h-e-day") || {}).value || "", met = ($("#h-e-metric") || {}).value || "";
      const art = (($("#h-e-art") || {}).value || "").trim();
      if (!day || !met) { box.innerHTML = "Выберите день и метрику — покажу, что сейчас в источнике."; return; }
      const v = await get("/api/hub/value" + qs({ day, metric: met, article: art })).catch(() => null);
      if (!v || !v.ok) { box.innerHTML = `<span class="warn">${esc((v && v.error) || "не удалось прочитать источник")}</span>`; return; }
      const ov = v.override === null || v.override === undefined
        ? "" : ` · <b class="warn">ваша правка: ${nf(v.override)}</b> (в витрину уйдёт ${nf(v.effective)})`;
      box.innerHTML = `Сейчас в источнике: <b>${nf(v.source)}</b> · ${esc(v.scope)} · строк: ${v.rows}${ov}. ` +
        `<span class="mut">Введите новое значение — оно перезапишет источник в витринах.</span>`;
    };
    ["#h-e-day", "#h-e-art", "#h-e-metric"].forEach(id => {
      const el = $(id); if (!el) return;
      el.onchange = hubNow; el.onblur = hubNow;
    });
    hubNow();

    /* Ozon Performance */
    const pf = await get("/api/hub/ozon-perf").catch(() => ({ cabinets: [] }));
    $("#h-perf").innerHTML = `<div class="note">${esc(pf.hint || "")}</div>` +
      `<table class="tbl"><tr><th>Кабинет</th><th>Client ID рекламного API</th><th>Client Secret</th><th>Статус</th><th></th></tr>` +
      (pf.cabinets || []).map(c => `<tr><td><b>${esc(c.label)}</b><div class="src">Client-Id продавца ${esc(c.client_id || "—")}</div></td>` +
        `<td><input type="text" class="h-cid" data-id="${c.id}" value="${esc(c.perf_client_id || "")}" placeholder="…@advertising.performance.ozon.ru" style="width:250px">` +
        (c.perf_client_id && c.format_ok === false ? `<div class="src bad">не похож на Client ID рекламы: должен оканчиваться на @advertising.performance.ozon.ru</div>` : "") + `</td>` +
        `<td><input type="password" class="h-sec" data-id="${c.id}" value="" placeholder="${c.has_secret ? "секрет уже есть — можно заменить" : "вставьте Client Secret"}" style="width:190px"></td>` +
        `<td class="src">${esc(c.perf_status || (c.ready ? "готов к проверке" : "нужна пара ключей"))}</td>` +
        `<td><button class="ghost sm h-cid-save" data-id="${c.id}">сохранить</button> ` +
        `<button class="ghost sm h-perf-check" data-id="${c.id}">проверить OAuth</button></td></tr>`).join("") + "</table>";
    $$("#h-perf .h-cid-save").forEach(b => b.onclick = async () => {
      const inp = $$("#h-perf .h-cid").find(x => String(x.dataset.id) === String(b.dataset.id));
      const sec = $$("#h-perf .h-sec").find(x => String(x.dataset.id) === String(b.dataset.id));
      const r = await post("/api/hub/ozon-perf", { id: Number(b.dataset.id),
        perf_client_id: inp ? inp.value : "", perf_secret: sec ? sec.value : "" });
      const d = r.data || {};
      toast(r.ok ? (d.secret_saved ? "Пара ключей сохранена" : "Client ID сохранён")
                 + (d.format_ok === false ? " · проверьте формат Client ID" : "") : "Не сохранилось");
      pageHub(true);
    });
    $$("#h-perf .h-perf-check").forEach(b => b.onclick = async () => {
      toast("Проверяю OAuth…");
      const r = await post("/api/hub/ozon-perf/check", { id: Number(b.dataset.id) });
      const row = (r.data.rows || [])[0] || {};
      toast(row.ok ? `OAuth работает · кампаний ${row.campaigns}` : "OAuth: " + (row.error || "ошибка"));
      pageHub(true);
    });

    /* ── Ozon Seller через OAuth частного приложения (v0.7.4) ── */
    const oa = await get("/api/ozon-oauth").catch(() => ({ cfg: {}, grants: [] }));
    const oc = oa.cfg || {};
    $("#h-oauth").innerHTML =
      `<div class="note">Один раз разрешили доступ — и ключ Api-Key для этого кабинета больше не нужен: ` +
      `MVD ходит в Seller API с Bearer-токеном. Создаётся на <b>dev.ozon.ru/apps/private</b> ` +
      `(в кабинете продавца это «Настройки → API интеграции → Управление частными приложениями»), ` +
      `Redirect URL должен совпасть с полем ниже. Раздел «OAuth-доступы» — про сервисы из магазина ` +
      `приложений, там делать нечего.</div>` +
      `<div class="frow" style="flex-wrap:wrap;gap:8px">` +
      `<span class="fgroup"><span class="flab">Client ID</span><input id="o-cid" class="inp" style="width:150px" value="${esc(oc.client_id || "")}" placeholder="число"></span>` +
      `<span class="fgroup"><span class="flab">Client Secret</span><input id="o-sec" class="inp" type="password" style="width:210px" value="" placeholder="${oc.has_secret ? "сохранён — можно не вводить" : "из dev.ozon.ru/apps/private"}"></span>` +
      `<span class="fgroup"><span class="flab">Redirect URL</span><input id="o-red" class="inp" style="width:290px" value="${esc(oc.redirect_uri || "")}"></span>` +
      `<span class="fgroup"><span class="flab">Права (scope)</span><input id="o-scp" class="inp" style="width:330px" value="${esc(oc.scopes || "")}"></span>` +
      `<button class="ghost sm" id="o-save">сохранить</button>` +
      `<button class="pri sm" id="o-link">собрать ссылку авторизации</button></div>` +
      `<div class="note" id="o-out">${(oa.grants || []).length ? "" : "Доступов пока нет."}</div>` +
      ((oa.grants || []).length ? `<div class="tw"><table class="tbl"><tr><th>Client ID</th><th>Кабинет</th><th>Компания</th><th>Токен</th><th>Осталось</th><th></th></tr>` +
        oa.grants.map(g => `<tr><td><b>${esc(g.cid || "—")}</b><div class="src">${esc(g.token_url || "")}</div></td>` +
        `<td>${esc(g.label || "—")}</td><td>${esc(g.company || "—")}</td>` +
        `<td class="${g.live ? "good" : "bad"}">${g.live ? "жив" : "просрочен"}</td>` +
        `<td class="src">${g.exp_left_h > 0 ? g.exp_left_h + " ч" : "—"}</td>` +
        `<td><button class="ghost sm o-check" data-cid="${esc(g.cid)}">проверить доступ</button> ` +
        `<button class="ghost sm o-forget" data-cid="${esc(g.cid)}">забыть</button></td></tr>`).join("") +
        "</table></div>" : "");

    const osave = $("#o-save");
    if (osave) osave.onclick = async () => {
      const r = await post("/api/ozon-oauth", { client_id: $("#o-cid").value, client_secret: $("#o-sec").value,
                                               redirect_uri: $("#o-red").value, scopes: $("#o-scp").value });
      toast(r.ok ? "Настройки сохранены" : "Не сохранилось: " + JSON.stringify(r.data).slice(0, 120));
      HUBX = null; pageHub(true);
    };
    const olink = $("#o-link");
    if (olink) olink.onclick = async () => {
      const r = await post("/api/ozon-oauth/link", {});
      const d = r.data || {};
      const out = $("#o-out");
      if (!d.ok || !d.url) { if (out) out.innerHTML = `<span class="bad">${esc(d.error || "не собралось")}</span>`; return; }
      if (out) out.innerHTML = `<div>Шаг 1. Откройте эту ссылку в браузере, выберите магазин и нажмите «Разрешить». ` +
        `Ozon вернёт код на <code>${esc(d.redirect)}</code> — MVD сам его поменяет на токен.</div>` +
        `<input id="o-url" class="inp" style="width:100%;margin-top:6px;font-size:11px" readonly value="${esc(d.url)}">` +
        `<div class="src" style="margin-top:6px">Не открывается само: скопируйте ссылку и вставьте в новую вкладку. ` +
        `Если Ozon вернёт ошибку — скопируйте текст сюда и пришлите ассистенту.</div>`;
      try { window.open(d.url, "_blank"); } catch (e) { /* в iframe блокируется — ссылка показана */ }
    };
    $$("#h-oauth .o-check").forEach(b => b.onclick = async () => {
      b.textContent = "⏳ проверяю…";
      const r = await post("/api/ozon-oauth/check", { cid: b.dataset.cid });
      const d = r.data || {};
      b.textContent = "проверить доступ";
      toast(d.ok ? `доступ работает${d.company ? " · " + d.company : ""}` : "не работает: " + (d.error || d.status));
      HUBX = null; pageHub(true);
    });
    $$("#h-oauth .o-forget").forEach(b => b.onclick = async () => {
      await post("/api/ozon-oauth/forget", { cid: b.dataset.cid });
      toast("доступ удалён из MVD (на стороне Ozon можно отозвать в dev.ozon.ru)");
      HUBX = null; pageHub(true);
    });

    const br = $("#h-ready");
    if (br) br.onclick = async () => {
      br.disabled = true; br.textContent = "⟳ спрашиваю TrueStats…";
      await get("/api/hub/readiness?live=1").catch(() => null);
      br.disabled = false; br.textContent = "⟳ готовность TrueStats"; pageHub(true);
    };
    const bs = $("#h-e-save");
    if (bs) bs.onclick = async () => {
      const body = { day: $("#h-e-day").value, article: ($("#h-e-art").value || "").trim(),
                     metric: $("#h-e-metric").value, value: $("#h-e-val").value, note: $("#h-e-note").value };
      if (!body.day || !body.metric || body.value === "") { toast("Нужны день, метрика и значение"); return; }
      const r = await post("/api/hub/override", body);
      if (!r.ok || r.data.ok === false) { toast("Правка не принята: " + (r.data.error || "")); return; }
      toast(`Правка сохранена: ${body.metric} = ${body.value}${r.data.was !== null && r.data.was !== undefined ? " (было " + r.data.was + ")" : ""}`);
      $("#h-e-val").value = ""; $("#h-e-note").value = ""; pageHub(true);
    };
  }

  const PAGE = { dash: pageDash, models: pageModels, stocks: pageStocks, unit: pageUnit,
                 kb: pageKb,
                 cards: pageCards, fbo: pageFbo, picture: pagePicture, log: pageLog,
                 sync: pageSync, trust: pageTrust, settings: pageSettings };
  async function render(force) {
    const p = PAGE[ST.page]; if (!p) return;
    if (!ST.filters) { try { await loadFilters(); } catch (e) { console.error(e); } }
    const scr = $("#scr-" + ST.page); if (!scr) return;
    $$(".scr").forEach(x => x.classList.toggle("on", x === scr));
    if (force) { try { await p(true); } catch (e) { console.error(e);
      toast("Ошибка загрузки: " + e.message); } } else { try { await p(); } catch (e) { console.error(e); } }
    $("#period-lab").innerHTML = ST.dash ? `период ${ST.dash.period.from} → ${ST.dash.period.to}` : "";
    cabRefreshAll(); calLabels();
  }
  function toast(msg) { const t = el("div", "toast", esc(msg)); document.body.appendChild(t);
    setTimeout(() => t.remove(), 3200); }

  async function boot() {
    THEME.init(); buildNav(); bindBurger(); bindFilters();
    ST.plan = JSON.parse(localStorage.getItem("mvd-price-plan") || "{}");
    try { await loadFilters(); } catch (e) { toast("Нет связи с API: " + e.message); }
    const dd0 = await get("/api/daily").catch(() => null);
    if (dd0 && dd0.stored) ST.span = dd0.stored;
    if (!ST.period || !ST.period.from || !ST.period.to) presetPeriod(7); else paintPeriod();
    $("#m-q").oninput = () => { clearTimeout(window._mt); window._mt = setTimeout(pageModels, 260); };
    $("#m-min").onchange = () => pageModels();
    $("#u-q").oninput = () => { clearTimeout(window._ut); window._ut = setTimeout(pageUnit, 260); };
    $("#u-goal").onchange = () => pageUnit();
    $("#u-export").onclick = exportPlan;
    $("#u-clear").onclick = () => { ST.plan = {}; savePlan(); pageUnit(); };
    $("#c-days").onchange = () => pageCards();
    const cl = $("#c-load"); if (cl) cl.onclick = () => post("/api/cards/sync",
      { from: (ST.period || {}).from, to: (ST.period || {}).to, mps: [MP_LABEL[ST.mps[0]] === "Wildberries" ? "Wildberries" : ST.mps[0] === "WB" ? "Wildberries" : ST.mps[0] === "YM" ? "Яндекс Маркет" : "Ozon"] })
      .then(() => { clearInterval(CTIMER); CTIMER = setInterval(async () => {
        const cs = await get("/api/cards/status"); paintCards(cs);
        if (!cs.job.running) { clearInterval(CTIMER); pageCards(); } }, 2500); });
    $("#b-verify").onclick = async () => {
      $("#v-status").textContent = "опрашиваем seller-info кабинетов…";
      const r = await post("/api/registry/verify", {});
      $("#v-status").textContent = r.ok ? `подтверждено ${r.data.wb.length} из ${r.data.registry.n}` : "ошибка: " + (r.data.error || "");
      if (r.ok) { pageTrust(); }
    };
    $("#md-x").onclick = () => $("#modal").classList.remove("on");
    $("#modal").onclick = e => { if (e.target.id === "modal") $("#modal").classList.remove("on"); };
    bindPeriod(); bindKeys(); bindCals();
    $("#b-token").onclick = async () => { const v = $("#f-token").value.trim(); if (!v) return;
      const r = await post("/api/settings", { TRUESTATS_TOKEN: v });
      toast(r.ok ? "сохранено" : "не удалось: " + (r.data.error || "")); if (r.ok) { $("#f-token").value = ""; pageSettings(); } };
    $("#b-eye").onclick = () => { const i = $("#f-token"); i.type = i.type === "password" ? "text" : "password"; };
    $("#b-save").onclick = async () => { const r = await post("/api/settings", {
      period_days: +$("#f-period").value || 14, products_pages: +$("#f-pages").value || 1,
      budget_daily: +$("#f-budget").value || 10000, min_interval: +$("#f-interval").value || 1.05,
      drr_base: $("#f-drr").value }); toast(r.ok ? "сохранено" : "ошибка: " + (r.data.error || "")); };
    $$("[data-theme-set]").forEach(b => b.onclick = () => THEME.set(b.dataset.themeSet));
    const h = await get("/api/health").catch(() => ({ mode: "?" }));
    $("#status-dot").className = "dot" + (h.mode === "live" ? " ok" : " warn");
    $("#period-lab").textContent = "·";
    const sec = NAV[0]; markActive(sec.key, "dash"); syncChips();
    await pageDash(true); await render(true);
  }
  document.addEventListener("DOMContentLoaded", boot);
  window.MVD = { ST, get, render, show, go, THEME, NAV };
})();
