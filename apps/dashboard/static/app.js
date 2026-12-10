// The dashboard's page script. Loaded in <head>, so the theme applies before the first paint; the rest waits for the DOM.
// Settings (theme, time zone, page refresh, hidden columns, the folded assistant card) live in localStorage. Data comes from the server through htmx.
(() => {
  const get = (k, d) => localStorage.getItem(k) ?? d;
  const dark = matchMedia("(prefers-color-scheme: dark)");
  const theme = () => {
    const pick = get("theme", "system");
    document.documentElement.dataset.theme = pick === "system" ? (dark.matches ? "dark" : "light") : pick;
  };
  theme();
  dark.addEventListener("change", theme);
  document.documentElement.classList.toggle("brief-closed", get("brief", "open") === "closed");  // before paint: no flash

  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const STATUS = {
    200: "OK. Запрос выполнен, API вернул данные.",
    204: "No Content. Запрос выполнен, тела ответа нет. Так WB отвечает на запись остатков.",
    400: "Bad Request. API не принял данные запроса. Сервис не повторяет такой запрос.",
    401: "Unauthorized. Токен не подошёл или истёк.",
    403: "Forbidden. У токена нет доступа к этому методу.",
    404: "Not Found. Такого адреса или объекта нет.",
    429: "Too Many Requests. Превышен лимит запросов. Сервис ждёт, сколько скажет API, и повторяет, не больше 3 раз.",
    500: "Internal Server Error. Сбой на стороне API. Сервис повторяет, не больше 3 раз.",
    503: "Service Unavailable. API временно недоступен. Сервис повторяет, не больше 3 раз.",
  };
  const statusTip = s => `${s} ${STATUS[s] || (+s >= 500 ? "Ошибка сервера API. Сервис повторяет, не больше 3 раз." : "Ответ, которого сервис не ждёт. Он показан в журнале, запрос не повторяется.")}`;
  const NOTICE = { cooldown: "Синхронизацию с этого адреса можно запускать раз в минуту.", catalog: "Каталог обновлён.",
    catalog_error: "Каталог не обновился. Ответ API в журнале.", auto_on: "Автосинхронизация включена.", auto_off: "Автосинхронизация выключена.",
    demo_off: "В демо это выключено.", busy: "Синхронизацию только что запускали. Попробуйте через 10 секунд." };

  function toast(text) {
    let t = $("#toast");
    if (!t) { t = document.createElement("div"); t.id = "toast"; t.setAttribute("role", "status"); document.body.append(t); }
    t.textContent = text; t.classList.add("on"); clearTimeout(t.hide); t.hide = setTimeout(() => t.classList.remove("on"), 3200);
  }
  // Times come from the server in UTC; each <time> is shown in the picked time zone.
  function times(root = document) {
    const tz = get("tz", "Europe/Moscow"), zone = tz === "local" ? {} : { timeZone: tz };
    const f = { time: { hour: "2-digit", minute: "2-digit" }, sec: { hour: "2-digit", minute: "2-digit", second: "2-digit" },
      datetime: { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" } };
    for (const el of $$("time[data-t]", root)) {
      const d = new Date(el.dataset.t.endsWith("Z") || el.dataset.t.includes("+") ? el.dataset.t : el.dataset.t + "Z");
      if (!isNaN(d)) el.textContent = d.toLocaleString("ru-RU", { ...f[el.dataset.f || "time"], ...zone }).replace(",", "");
    }
  }
  // Hidden columns: one style rule per hidden column id. chrtId starts hidden.
  function columns() {
    const hidden = JSON.parse(get("hidden-cols", '["chrt"]'));
    let st = $("#col-style");
    if (!st) { st = document.createElement("style"); st.id = "col-style"; document.head.append(st); }
    st.textContent = hidden.map(c => `.c-${c} { display: none; }`).join("\n");
    for (const box of $$("[data-col]")) box.checked = !hidden.includes(box.dataset.col);
  }
  // The side panel: a row opens its product card or API call; arrows move, Escape closes.
  let picked = null;
  function open(tr) {
    picked = tr.dataset.line;
    $$("#table tr.on").forEach(t => t.classList.remove("on"));
    if (tr.tagName === "TR") { tr.classList.add("on"); tr.scrollIntoView({ block: "nearest" }); }
    htmx.ajax("GET", tr.dataset.side, { target: "#side", swap: "innerHTML" }).then(() => {
      $("#main").classList.add("split"); $("#side").hidden = false; times($("#side"));
    });
  }
  function close() {
    picked = null; $("#main")?.classList.remove("split"); const s = $("#side"); if (s) { s.hidden = true; s.innerHTML = ""; }
    $$("#table tr.on").forEach(t => t.classList.remove("on"));
  }
  const closeMenus = (except) => $$("[data-menu].open").forEach(m => m !== except && m.classList.remove("open"));

  document.addEventListener("DOMContentLoaded", () => {
    times(); columns();
    const pick = (id, key, d) => { const el = $(id); if (el) el.value = get(key, d); };
    pick("#set-theme", "theme", "system"); pick("#set-tz", "tz", "Europe/Moscow"); pick("#set-refresh", "refresh", "15");
    const notice = document.body.dataset.notice;
    const say = document.body.dataset.say || NOTICE[notice];  // say: a sentence from the server, such as what the supply assembly did
    if (say) { toast(say); history.replaceState(null, "", location.pathname + location.search.replace(/[?&](notice|say)=[^&]*/g, "").replace(/^&/, "?")); }
    const tip = document.createElement("div"); tip.id = "tip"; tip.setAttribute("role", "tooltip"); document.body.append(tip);
    document.addEventListener("mouseover", e => {
      const el = e.target.closest(".st-ok, .st-temporary, .st-unexpected"), code = el?.textContent.trim().match(/^\d{3}$/)?.[0];
      if (!code) return tip.classList.remove("on");
      tip.textContent = statusTip(code); tip.classList.add("on");
      const b = el.getBoundingClientRect();
      tip.style.left = Math.max(8, Math.min(b.left, innerWidth - tip.offsetWidth - 8)) + "px";
      tip.style.top = (b.bottom + 6 + tip.offsetHeight > innerHeight ? b.top - 6 - tip.offsetHeight : b.bottom + 6) + "px";
    });
    // Countdown to the next auto-sync run.
    const cd = $("[data-countdown]");
    if (cd) { let left = +cd.dataset.countdown; const show = () => { cd.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`; };
      show(); setInterval(() => { if (left > 0) left--; show(); }, 1000); }
    // The demo runs the sync inside the request: show it running while the answer is on its way.
    const run = $('form[action="/run"]');
    if (run) run.addEventListener("submit", () => { const b = run.querySelector("button");
      setTimeout(() => { b.disabled = true; b.innerHTML = '<span class="running-dot"></span><span>Идёт синхронизация…</span>'; }); });
    // Reload when a run starts or ends. While a run is going, check every 2 seconds.
    const busy = document.body.dataset.status === "running";
    const every = busy ? 2 : +get("refresh", "15");
    if (every) setInterval(async () => {
      if ($("[data-menu].open") || document.hidden) return;
      const h = await fetch("/health").then(r => r.json()).catch(() => null);
      if (h && (String(h.run_id ?? "") !== document.body.dataset.run || (h.last_run ?? "") !== document.body.dataset.status)) location.reload();
    }, every * 1000);
  });

  document.addEventListener("click", e => {
    const menu = e.target.closest("[data-menu]");
    if (e.target.closest("[data-toggle]")) { menu.classList.toggle("open"); closeMenus(menu); return; }
    if (!menu) closeMenus();
    if (e.target.closest("[data-close]")) return close();
    const copy = e.target.closest("[data-copy]");
    if (copy) {
      closeMenus();
      fetch(copy.dataset.copy).then(r => r.text()).then(t => navigator.clipboard.writeText(t.replace(/^﻿/, "")).then(
        () => toast(`Скопировано в формате файла: строк ${t.trim().split("\n").length - 1}.`), () => toast("Браузер не дал доступ к буферу обмена.")));
      return;
    }
    if (e.target.closest("[data-fold]")) {  // the card's «Свернуть» and the tools row's «Сводка» toggle the same class
      localStorage.setItem("brief", document.documentElement.classList.toggle("brief-closed") ? "closed" : "open"); return;
    }
    if (e.target.closest("tr.more a")) keep = $("#table").scrollTop;  // «Показать ещё»: the new table keeps the reader's place
    const tr = e.target.closest("#table tr[data-side]");
    if (tr && !e.target.closest("a")) open(tr);
  });
  document.addEventListener("change", e => {
    const t = e.target;
    if (t.id === "set-theme") { localStorage.setItem("theme", t.value); theme(); }
    if (t.id === "set-tz") { localStorage.setItem("tz", t.value); times(); }
    if (t.id === "set-refresh") { localStorage.setItem("refresh", t.value); toast("Настройка обновления применится после перезагрузки страницы."); }
    if (t.dataset.col) {
      const hidden = new Set(JSON.parse(get("hidden-cols", '["chrt"]')));
      t.checked ? hidden.delete(t.dataset.col) : hidden.add(t.dataset.col);
      localStorage.setItem("hidden-cols", JSON.stringify([...hidden])); columns();
    }
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") { closeMenus(); if (!e.target.matches("input, select")) close(); return; }
    if (e.target.matches("input, select")) return;
    if (e.key === "/") { e.preventDefault(); $("input.search")?.focus(); return; }
    if (picked && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      const rows = $$("#table tr[data-side]"), i = rows.findIndex(r => r.dataset.line === picked) + (e.key === "ArrowDown" ? 1 : -1);
      if (rows[i]) { e.preventDefault(); open(rows[i]); }
    }
  });
  // After htmx swaps the table: format its times, keep the picked row marked, and after «Показать ещё» the scroll position.
  let keep = null;
  document.addEventListener("htmx:afterSettle", e => {
    times(e.target); columns();
    if (keep !== null && $("#table")) { $("#table").scrollTop = keep; keep = null; }
    if (picked) $(`#table tr[data-line="${picked}"]`)?.classList.add("on");
  });
})();
