/**
 * year-review.js — «Итоги года»: модалка-сторис поверх GET /api/year-review.
 *
 * Один слайд — один факт. Тексты и порядок слайдов собирает бэкенд
 * (chats_service/app/year_review.py → build_story): story[] =
 *   { id, tone: gold|blue|green|red, kicker, lead, value: "1 248"|null,
 *     unit, headline, note }.
 * Фронт добавляет только подачу: счётчик до числа, полосы по моделям и
 * форматам, кольцо доли года, плитки финала — всё из того же ответа.
 *
 * Кнопка «Итоги» живёт в футере поля ввода (inject), вторая точка входа —
 * подарок у ели (newyear-ui.js). Последний слайд выгружает все карточки в PDF:
 * каждая рисуется на canvas по размерам модалки и ложится JPEG-страницей,
 * без сторонних библиотек. На финале — контакты для обратной связи (data.contact: Telegram и/или почта).
 * На слайде запросов — точки всех пользователей по числу запросов (data.peers).
 *
 * Доступ решает гейтвей: GET /api/year-review/status → { available, preview,
 * open_at, opens_in }. Пока ответа нет или available=false, кнопки нет, подарок
 * у ели — просто картинка, open() ничего не делает. До запуска (YEAR_REVIEW_OPEN_AT)
 * итоги видят только админы; у открытой вкладки статус перепроверяется к запуску.
 *
 * События (POST /api/events, тип year_review_<год>): open — нажали «Итоги»,
 * final — дошли до финальной карточки, pdf — выгрузили PDF. Шлём и забываем.
 *
 * API: window.YearReview
 *   open({ year?, origin?: {x, y}, returnFocus?: Element }) — открыть модалку;
 *     origin — точка, из которой «вылетает» карточка.
 *   close(), isOpen(), load(year?) → Promise<data>
 *   inject(container?) — кнопка в .chat-input-footer / .start-input-footer
 *   canOpen() — итоги открыты этому пользователю (по последнему /status)
 *   access() → Promise<status> — статус доступа (кэш, без лишних запросов)
 *   Событие document "yearreview:access" — пришёл или сменился статус доступа.
 *   exportPdf(data) → Promise<Blob>
 */
(function () {
  "use strict";

  var ENDPOINT = "/api/year-review";
  var STATUS = ENDPOINT + "/status";
  var EVENTS = "/api/events";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var cache = {};
  var active = null;

  var ICONS = {
    close: "M6 6l12 12M18 6L6 18",
    prev: "M15 5l-7 7 7 7",
    next: "M9 5l7 7-7 7",
    again: "M4.5 12a7.5 7.5 0 1 0 2.2-5.3M4.5 4.5v4h4",
    share: "M12 15V3.5M7.5 8 12 3.5 16.5 8M5 13.5v4.5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4.5",
    tg: "M21 4.5 2.8 11.6c-.9.4-.9 1.2 0 1.5l4.6 1.4 1.8 5.4c.2.6.9.8 1.4.4l2.6-2.1 4.6 3.4c.6.4 1.4.1 1.6-.6L22.3 5.8c.2-1-.4-1.7-1.3-1.3ZM9.6 14.4l8-6.9",
    out: "M14 5h5v5M19 5l-8 8M17 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h4",
    mail: "M4.5 5.5h15a1.5 1.5 0 0 1 1.5 1.5v10a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17V7a1.5 1.5 0 0 1 1.5-1.5ZM3.6 6.6 12 12.8l8.4-6.2"
  };
  // фон иконки контакта: Telegram — фирменный голубой, почта — тёплый янтарный
  var CONTACT_IC = { telegram: ["#2aabee", "#229ed9"], email: ["#f6a45c", "#e5793f"] };
  var SPARK = "M12 1.5l1.9 6.2 6.1-1.6-4.3 4.6 4.3 4.6-6.1-1.6L12 22.5l-1.9-6.2-6.1 1.6 4.3-4.6-4.3-4.6 6.1 1.6z";
  var TONES = { gold: 1, blue: 1, green: 1, red: 1 };
  var ACCENT_HERO = { model: 1, skill: 1 };

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function icon(name, filled) {
    var s = document.createElementNS(SVG_NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("aria-hidden", "true");
    var p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", filled ? SPARK : ICONS[name]);
    if (filled) p.setAttribute("fill", "currentColor");
    else {
      p.setAttribute("fill", "none");
      p.setAttribute("stroke", "currentColor");
      p.setAttribute("stroke-width", "2");
      p.setAttribute("stroke-linecap", "round");
      p.setAttribute("stroke-linejoin", "round");
    }
    s.appendChild(p);
    return s;
  }

  function reduced() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  // как _num на бэкенде, но с неразрывным пробелом: число не переносится
  function num(n) {
    return String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0");
  }
  // десятые «половина вверх», как _round1 на бэкенде: 56,25 → 56,3
  function dec(x) { return String(Math.floor((Number(x) || 0) * 10 + 0.5 + 1e-9) / 10).replace(".", ","); }
  // дробное число — родительный падеж ед. числа, он совпадает с формой few: 0,7 запроса
  function plural(n, one, few, many) {
    n = Math.abs(Number(n) || 0);
    if (n % 1) return few;
    var a = n % 100, b = a % 10;
    if (a > 10 && a < 20) return many;
    if (b > 1 && b < 5) return few;
    if (b === 1) return one;
    return many;
  }
  var SHORT_WORD = /(^|[\s\u00a0(«])(в|во|и|к|ко|с|со|о|об|у|а|но|на|по|за|из|от|до|не|ни|же|для|без|при|про)\s+/gi;
  function noOrphan(s) {
    var t = String(s == null ? "" : s).replace(/ — /g, "\u00a0— ");
    t = t.replace(SHORT_WORD, function (m, pre, w) { return pre + w + "\u00a0"; });
    t = t.replace(SHORT_WORD, function (m, pre, w) { return pre + w + "\u00a0"; });   // «и в …» — второй проход
    var i = t.lastIndexOf(" ");
    if (i <= 0 || t.length - i - 1 > 10 || /\u00a0/.test(t.slice(i + 1))) return t;
    return t.slice(0, i) + "\u00a0" + t.slice(i + 1);
  }
  function parseCount(v) {
    if (v === null || v === undefined) return null;
    var s = String(v).replace(/[\s\u00a0\u202f]/g, "");
    return /^\d{1,12}$/.test(s) ? Number(s) : null;
  }
  function lenClass(s, m, l) {
    var n = String(s || "").length;
    return n > l ? "l" : n > m ? "m" : "";
  }

  /* ── счётчик: от нуля до значения, easeOutQuart ── */
  function countUp(node, to, delay, fmt, done) {
    fmt = fmt || num;
    if (reduced() || !(to > 0)) {
      node.textContent = fmt(to || 0);
      if (done) done();
      return function () {};
    }
    var dur = Math.min(1700, 800 + Math.log(to + 1) / Math.LN10 * 240);
    var t0 = 0, raf = 0, finished = false;
    node.textContent = fmt(0);
    function frame(ts) {
      if (!t0) t0 = ts;
      var k = Math.min(1, (ts - t0) / dur);
      var v = to * (1 - Math.pow(1 - k, 4));
      node.textContent = fmt(k < 1 ? v : to);
      if (k < 1) raf = requestAnimationFrame(frame);
      else { finished = true; if (done) done(); }
    }
    var timer = setTimeout(function () { raf = requestAnimationFrame(frame); }, delay || 0);
    return function () {
      clearTimeout(timer);
      cancelAnimationFrame(raf);
      if (!finished) node.textContent = fmt(to);
    };
  }

  function words(text, base, accent) {
    var frag = document.createDocumentFragment();
    var parts = String(text).split(/\s+/).filter(Boolean);
    parts.forEach(function (w, i) {
      var s = el("span", "yr-w" + (accent ? " yr-hero__accent" : ""), w);
      s.style.setProperty("--d", String(base + i * 45));
      frag.appendChild(s);
      if (i < parts.length - 1) frag.appendChild(document.createTextNode(i === parts.length - 2 ? "\u00a0" : " "));
    });
    return frag;
  }

  /* ── данные под цифрой: одно описание и для модалки, и для PDF ── */
  function extraSpec(s, data) {
    var a = data.activity || {}, files = data.files || {}, u = data.user || {}, g = data.group_chat || {};
    function byExt(f) {
      return ((f && f.by_ext) || []).slice(0, 3).map(function (x) {
        return { name: String(x.ext || "").toUpperCase(), n: Number(x.count) || 0 };
      });
    }
    var list;
    switch (s.id) {
      case "requests":
        return stripSpec(data.peers);
      case "days":
        // кольцо — доля дней календарного года (бэкенд: days_share_pct), рядом дата прихода
        if (!(a.active_days > 0)) return null;
        var share = a.days_share_pct != null ? Number(a.days_share_pct) : a.active_days * 100 / 365;
        var m = { kind: "meter", hideNote: true, share: Math.max(0, Math.min(100, share)),
                  ringLabel: "года" };
        if (u.since_label) {
          m.big = String(u.since_label);
          m.small = "с этого дня вы с нами";
        } else {
          m.bigNum = a.active_days / 12;
          m.small = plural(Math.floor(m.bigNum * 10 + 0.5) / 10, "день", "дня", "дней") + " в месяц в среднем";
        }
        return m;
      case "agent":
        if (!(a.agent_steps > 0)) return null;
        // те же цифры, что в note; нулевую плитку не показываем
        return { kind: "stats", hideNote: true, items: [
          { n: a.agent_steps, label: ["шаг агента", "шага агента", "шагов агента"] },
          { n: a.tool_calls || 0, label: ["вызов инструментов", "вызова инструментов", "вызовов инструментов"] }
        ].filter(function (x) { return x.n > 0; }) };
      case "group":
        list = [
          { n: g.active_days || 0, label: ["день общения", "дня общения", "дней общения"] },
          { n: g.files || 0, label: ["вложение", "вложения", "вложений"] }
        ].filter(function (x) { return x.n > 0; });
        return list.length ? { kind: "stats", items: list } : null;
      case "model":
        list = (data.models || []).filter(function (x) { return x.model && x.model !== "unknown"; })
          .slice(0, 3).map(function (x) { return { name: x.model, n: Number(x.requests) || 0 }; });
        return list.length > 1 ? { kind: "bars", items: list, unit: ["ответ", "ответа", "ответов"] } : null;
      case "files":
        list = byExt(files.generated);
        return list.length > 1 ? { kind: "bars", items: list, unit: ["файл", "файла", "файлов"] } : null;
      case "uploads":
        list = byExt(files.uploaded);
        return list.length > 1 ? { kind: "bars", items: list, unit: ["файл", "файла", "файлов"] } : null;
      case "accent":
        var c = data.ui && data.ui.accent;
        return { kind: "swatch", color: c && /^#[0-9a-f]{6}$/i.test(c) ? c : null };
    }
    // финал без плиток: цифры уже были на карточках, здесь — пожелание и контакт
    return null;
  }

  /* ── точки пользователей по числу запросов ── */
  // позиция 0..1 на оси; шкала логарифмическая: от единиц до десятков тысяч
  // на линейной все, кроме лидера, слиплись бы у левого края
  function stripPos(v, lo, hi, log) {
    if (hi <= lo) return 0;
    var t = log ? (Math.log(v) - Math.log(lo)) / (Math.log(hi) - Math.log(lo)) : (v - lo) / (hi - lo);
    return Math.max(0, Math.min(1, t));
  }
  function stripSpec(pe) {
    if (!pe || !(pe.max > pe.min) || !(pe.you > 0) || !pe.points || pe.points.length < 3) return null;
    var lo = Math.max(1, Number(pe.min) || 1), hi = Math.max(lo + 1, Number(pe.max) || 1), log = pe.scale !== "linear";
    var pts = pe.points.map(function (v, i) {
      // разброс — последовательности с золотым сечением: точки не ложатся в одну линию и не прыгают между заходами;
      // по x — внутри [v, v+1): на логарифмической шкале у малых чисел одинаковые значения иначе встают столбиком
      var j = (i * 0.6180339887) % 1, k = (i * 0.7548776662) % 1;
      return { x: stripPos(Math.max(lo, Number(v) + k * 0.95), lo, hi, log), y: j * 2 - 1 };
    });
    var ticks = [];
    if (log) for (var t = 10; t < hi; t *= 10) if (t > lo) ticks.push({ v: t, x: stripPos(t, lo, hi, log) });
    var you = stripPos(Math.max(lo, pe.you), lo, hi, log);
    // якорь подписи «Вы»: по центру точки, у краёв шкалы плавно прижимается к краю
    var ax = you < 0.06 ? you / 0.12 : you > 0.94 ? 0.5 + (you - 0.94) / 0.12 : 0.5;
    return { kind: "strip", points: pts, you: you, ax: Math.max(0, Math.min(1, ax)), ticks: ticks,
             min: lo, max: hi, users: Number(pe.users) || pts.length };
  }

  function stripDom(spec) {
    var wrap = el("div", "yr-strip");
    wrap.setAttribute("role", "img");
    wrap.setAttribute("aria-label", "Ваше место среди " + num(spec.users) + " " + plural(spec.users, "пользователя", "пользователей", "пользователей") +
      " AuGent по числу запросов: от " + num(spec.min) + " до " + num(spec.max));
    var plot = el("div", "yr-strip__plot");
    plot.appendChild(el("i", "yr-strip__axis"));
    spec.points.forEach(function (pt) {
      var d = el("i", "yr-strip__dot");
      d.style.setProperty("--x", (pt.x * 100).toFixed(2));
      d.style.setProperty("--y", pt.y.toFixed(3));
      d.style.setProperty("--d", String(Math.round(520 + pt.x * 520)));
      plot.appendChild(d);
    });
    spec.ticks.forEach(function (tk) {
      var m = el("i", "yr-strip__tick");
      m.style.setProperty("--x", (tk.x * 100).toFixed(2));
      plot.appendChild(m);
    });
    var you = el("span", "yr-strip__you");
    you.style.setProperty("--x", (spec.you * 100).toFixed(2));
    you.style.setProperty("--ax", spec.ax.toFixed(3));
    you.appendChild(el("b", null, "Вы"));
    you.appendChild(el("i"));
    plot.appendChild(you);
    wrap.appendChild(plot);
    var sc = el("div", "yr-strip__scale");
    sc.appendChild(el("span", "yr-strip__end", "мин\u00a0" + num(spec.min)));
    spec.ticks.forEach(function (tk) {
      var l = el("span", "yr-strip__tl", num(tk.v));
      l.style.setProperty("--x", (tk.x * 100).toFixed(2));
      sc.appendChild(l);
    });
    sc.appendChild(el("span", "yr-strip__end yr-strip__end--r", "макс\u00a0" + num(spec.max)));
    wrap.appendChild(sc);
    wrap.appendChild(el("p", "yr-strip__legend", "Каждая точка — пользователь AuGent"));
    // подписи засечек, которые налезают на «мин»/«макс» или друг на друга, прячем после вёрстки
    requestAnimationFrame(function () { tidyTicks(sc); });
    return wrap;
  }

  function tidyTicks(sc) {
    if (!sc.isConnected) return;
    var kept = [].slice.call(sc.querySelectorAll(".yr-strip__end")).map(function (e) { return e.getBoundingClientRect(); });
    [].forEach.call(sc.querySelectorAll(".yr-strip__tl"), function (l) {
      var r = l.getBoundingClientRect();
      var hit = kept.some(function (k) { return r.left < k.right + 12 && r.right > k.left - 12; });
      l.hidden = hit;
      if (!hit) kept.push(r);
    });
  }

  function barsDom(items, counters, unit) {
    var wrap = el("div", "yr-bars");
    var max = 1;
    items.forEach(function (it) { if (it.n > max) max = it.n; });
    items.forEach(function (it, i) {
      var row = el("div", "yr-bar");
      row.appendChild(el("span", "yr-bar__name", it.name));
      var n = el("span", "yr-bar__num", "0");
      row.appendChild(n);
      var track = el("span", "yr-bar__track"), fill = el("span", "yr-bar__fill");
      fill.style.setProperty("--w", String(Math.max(4, Math.round(it.n * 100 / max))));
      fill.style.setProperty("--d", String(600 + i * 120));
      track.appendChild(fill);
      row.appendChild(track);
      wrap.appendChild(row);
      counters.push({ node: n, to: it.n, delay: 600 + i * 120,
        fmt: function (v) { return num(v) + "\u00a0" + plural(Math.round(v), unit[0], unit[1], unit[2]); } });
    });
    return wrap;
  }

  function statsDom(items, counters) {
    var wrap = el("div", "yr-stats");
    items.forEach(function (it, i) {
      var c = el("div", "yr-stat");
      var b = el("b", null, "0");
      c.appendChild(b);
      c.appendChild(el("span", null, plural(it.n, it.label[0], it.label[1], it.label[2])));
      wrap.appendChild(c);
      counters.push({ node: b, to: it.n, delay: 600 + i * 110 });
    });
    return wrap;
  }

  function meterDom(spec, counters) {
    var meter = el("div", "yr-meter");
    var rw = el("div", "yr-meter__ring");
    var ring = el("div", "yr-ring");
    ring.style.setProperty("--yr-to", spec.share.toFixed(2));
    rw.appendChild(ring);
    var pctBox = el("div", "yr-meter__pct");
    var pct = el("b", null, "0%");
    pctBox.appendChild(pct);
    pctBox.appendChild(el("span", null, spec.ringLabel));
    rw.appendChild(pctBox);
    meter.appendChild(rw);
    var txt = el("div", "yr-meter__txt");
    if (spec.big) {
      var bb = el("b", "yr-meter__since", spec.big);
      if (spec.big.length > 11) bb.setAttribute("data-len", "l");
      txt.appendChild(bb);
    } else {
      var b = el("b", null, "0");
      txt.appendChild(b);
      counters.push({ node: b, to: spec.bigNum, delay: 520, fmt: dec });
    }
    txt.appendChild(el("span", null, spec.small));
    meter.appendChild(txt);
    counters.push({ node: pct, to: spec.share, delay: 380, fmt: function (v) { return dec(v) + "%"; } });
    return meter;
  }

  function extraDom(spec, counters, sec) {
    if (!spec) return null;
    if (spec.hideNote) sec.setAttribute("data-note", "stats");
    switch (spec.kind) {
      case "meter": return meterDom(spec, counters);
      case "stats": return statsDom(spec.items, counters);
      case "bars": return barsDom(spec.items, counters, spec.unit);
      case "strip": return stripDom(spec);
      case "swatch":
        if (spec.color) sec.style.setProperty("--sw", spec.color);
        sec.setAttribute("data-sw", spec.color || "");
        var swatch = el("div", "yr-swatch");
        swatch.setAttribute("role", "img");
        swatch.setAttribute("aria-label", "Цвет интерфейса " + (spec.color || "").toUpperCase());
        return swatch;
    }
    return null;
  }

  /* ── «Поделиться»: PDF со всеми карточками ── */
  function sizeLabel(bytes) {
    return bytes >= 1048576 ? dec(bytes / 1048576) + "\u00a0МБ" : Math.max(1, Math.round(bytes / 1024)) + "\u00a0КБ";
  }

  function shareDom(data) {
    var wrap = el("div", "yr-share");
    var b = el("button", "yr-share__btn");
    b.type = "button";
    b.appendChild(icon("share"));
    var lbl = el("span", null, "Поделиться итогами");
    b.appendChild(lbl);
    var hint = el("span", "yr-share__hint", "PDF со всеми карточками");
    wrap.appendChild(b);
    wrap.appendChild(hint);
    var busy = false, reset = 0;
    b.addEventListener("click", function () {
      if (busy) return;
      busy = true;
      clearTimeout(reset);
      // aria-disabled, а не disabled: иначе фокус слетает с кнопки и выходит из модалки
      b.setAttribute("aria-disabled", "true");
      wrap.setAttribute("data-state", "busy");
      lbl.textContent = "Собираем PDF…";
      exportPdf(data).then(function (blob) {
        download(blob, pdfName(data));
        logEvent("pdf", data.year, data);
        wrap.setAttribute("data-state", "done");
        lbl.textContent = "PDF скачан";
        hint.textContent = "Файл " + pdfName(data) + " · " + sizeLabel(blob.size);
        reset = setTimeout(function () {
          wrap.removeAttribute("data-state");
          lbl.textContent = "Поделиться итогами";
        }, 2600);
      }, function (e) {
        if (window.console) console.warn("[year-review] pdf", e);
        wrap.setAttribute("data-state", "error");
        lbl.textContent = "Попробовать ещё раз";
        hint.textContent = "Не получилось собрать PDF";
      }).then(function () {
        busy = false;
        b.removeAttribute("aria-disabled");
      });
    });
    return wrap;
  }

  var TG_RE = /^[A-Za-z][A-Za-z0-9_]{3,31}$/;
  var MAIL_RE = /^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$/;
  var LEAD = "Пожелания, вопросы, замечания и предложения — пишите";

  // контакты финала: Telegram и/или почта; ссылки собираем сами, из ответа берём только ник и адрес
  function contactOf(data) {
    var c = data && data.contact;
    if (!c) return null;
    var tg = String(c.telegram || "").replace(/^@/, ""), mail = String(c.email || "");
    if (!TG_RE.test(tg)) tg = "";
    if (mail.length > 254 || !MAIL_RE.test(mail)) mail = "";
    var out = [];
    if (tg) out.push({ kind: "telegram", value: "@" + tg, url: "https://t.me/" + tg,
                       label: String(c.label || (LEAD + " в Telegram")) });
    if (mail) out.push({ kind: "email", value: mail, url: "mailto:" + mail,
                         label: tg ? "Или на почту" : LEAD + " на почту" });
    return out.length ? out : null;
  }

  function contactDom(c) {
    var a = el("a", "yr-contact yr-contact--" + c.kind);
    a.href = c.url;
    if (c.kind === "telegram") {
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    }
    var ic = el("span", "yr-contact__ic");
    ic.appendChild(icon(c.kind === "email" ? "mail" : "tg"));
    a.appendChild(ic);
    var t = el("span", "yr-contact__txt");
    t.appendChild(el("span", null, noOrphan(c.label)));
    t.appendChild(el("b", null, c.value));
    a.appendChild(t);
    var go = el("span", "yr-contact__go");
    go.appendChild(icon("out"));
    a.appendChild(go);
    return a;
  }

  // «Поделиться» есть, только если в итогах есть карточки со статистикой
  function shareable(data) {
    if (data && typeof data.shareable === "boolean") return data.shareable;
    return ((data && data.story) || []).filter(Boolean).length > 2;
  }

  /* ── события: POST /api/events, ошибки не мешают итогам ── */
  function logEvent(action, year, data) {
    try {
      var meta = {};
      if (data) {
        if (data.variant) meta.variant = String(data.variant);
        meta.slides = ((data.story || []).filter(Boolean)).length;
      }
      fetch(EVENTS, {
        method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ type: "year_review_" + (Number(year) || reviewYear()), action: action, meta: meta })
      }).catch(function () {});
    } catch (e) { /* старый браузер без fetch/keepalive — итоги важнее */ }
  }

  function slideEl(s, data, idx, total) {
    var sec = el("section", "yr-slide");
    sec.setAttribute("data-id", s.id || "");
    sec.setAttribute("aria-roledescription", "слайд");
    sec.setAttribute("aria-label", (idx + 1) + " из " + total);
    var body = el("div", "yr-slide__body");
    var counters = [];
    function reveal(node, d) { node.setAttribute("data-r", ""); node.style.setProperty("--d", String(d)); return node; }

    if (s.kicker) {
      var k = el("span", "yr-kicker");
      k.appendChild(el("i"));
      k.appendChild(document.createTextNode(s.kicker));
      body.appendChild(reveal(k, 0));
    }
    if (s.lead) body.appendChild(reveal(el("p", "yr-lead", noOrphan(s.lead)), 70));

    var to = parseCount(s.value);
    if (s.value !== null && s.value !== undefined && s.value !== "") {
      var shown = to !== null ? num(to) : String(s.value);
      var v = el("div", "yr-value");
      // один кегль до «12 345» включительно: подпись под числом не прыгает между слайдами
      v.setAttribute("data-len", lenClass(shown, 6, 8));
      v.style.setProperty("--d", "120");
      var ghost = el("span", "yr-value__ghost", shown);
      ghost.setAttribute("aria-hidden", "true");
      v.appendChild(ghost);
      var live = el("span", "yr-value__live", to !== null ? "0" : shown);
      v.appendChild(live);
      body.appendChild(v);
      if (to !== null) counters.push({ node: live, to: to, delay: 220, box: v });
      if (s.unit) body.appendChild(reveal(el("div", "yr-unit", s.unit), 240));
      if (s.id === "longest" && s.headline) {
        body.appendChild(reveal(el("blockquote", "yr-quote", "«" + String(s.headline).trim() + "»"), 340));
      }
    } else if (s.headline) {
      var h = el("h2", "yr-hero" + (s.id === "accent" ? " yr-hero--sw" : ""));
      h.setAttribute("data-len", lenClass(s.headline, 22, 44));
      h.appendChild(words(s.headline, 130, ACCENT_HERO[s.id]));
      body.appendChild(h);
    }

    var extra = extraDom(extraSpec(s, data), counters, sec);
    if (s.note && sec.getAttribute("data-note") !== "stats") {
      body.appendChild(reveal(el("p", "yr-note", noOrphan(s.note)), 420));
    }
    if (extra) body.appendChild(reveal(extra, 500));
    // кнопка не внутри [data-r]: анимация reveal не должна держать её в своём слое
    // делиться есть чем, только если кроме завязки и финала есть карточки
    if (s.id === "finale") {
      (contactOf(data) || []).forEach(function (c) { body.appendChild(contactDom(c)); });
      if (shareable(data)) body.appendChild(shareDom(data));
    }
    sec.appendChild(body);
    sec._counters = counters;
    return sec;
  }

  /* ── загрузка ── */
  function reviewYear() {
    var d = new Date();
    return d.getMonth() === 0 ? d.getFullYear() - 1 : d.getFullYear();
  }

  function load(year) {
    var y = Number(year) || reviewYear();
    var key = String(y);
    if (cache[key]) return cache[key];
    var url = ENDPOINT + "?year=" + encodeURIComponent(y);
    cache[key] = fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 401) throw new Error("unauthorized");
        if (!r.ok) throw new Error("year-review " + r.status);
        return r.json();
      })
      .catch(function (e) { delete cache[key]; throw e; });
    return cache[key];
  }

  /* ── доступ: /status, без него ни кнопки, ни модалки ── */
  var accessState = null, accessReq = null, accessTimer = 0, accessFails = 0;
  var DAY_S = 86400;

  function canOpen() { return !!(accessState && accessState.available === true); }

  function checkAccess() {
    if (accessReq) return accessReq;
    accessReq = fetch(STATUS, { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.ok) return r.json();
        if (r.status >= 500) throw new Error("status " + r.status);
        return null;
      })
      .then(function (d) {
        accessFails = 0;
        return d && typeof d === "object" ? d : { available: false };
      }, function () {
        // гейтвей перезапускается — пробуем ещё пару раз, кнопку пока не рисуем
        if (++accessFails <= 3) { clearTimeout(accessTimer); accessTimer = setTimeout(checkAccess, 15000 * accessFails); }
        return accessState || { available: false };
      })
      .then(function (d) {
        accessReq = null;
        accessState = d;
        inject();
        armAccess();
        try { document.dispatchEvent(new CustomEvent("yearreview:access", { detail: d })); } catch (e) {}
        return d;
      });
    return accessReq;
  }

  // вкладка открыта до запуска: к open_at спрашиваем снова, с разбросом до 20 с,
  // чтобы все вкладки не пришли в одну секунду
  function armAccess() {
    var a = accessState;
    if (!a || a.available || accessFails) return;
    var left = Number(a.opens_in);
    if (!(left >= 0) || left > 20 * DAY_S) return;
    clearTimeout(accessTimer);
    accessTimer = setTimeout(checkAccess, left * 1000 + 1000 + Math.random() * 20000);
  }

  function access() { return accessState ? Promise.resolve(accessState) : checkAccess(); }


  /* ── живой перелив фона (WebGL) ──
     Узор по мотивам героя monopo.vn: шум поворачивает поле синусных полос,
     полосы плывут и сливаются, как масло на воде. Цвета — те же --yr-b1..b4,
     что у CSS-пятен, поэтому смена тона слайда и светлая тема работают как раньше
     (@property плавно ведёт --yr-c*, мы просто читаем результат).
     Рисуем в половинном разрешении: узор мягкий, апскейл не виден, кадр дешёвый.
     Нет WebGL — остаются CSS-пятна; reduce motion — один неподвижный кадр. */
  var LIQ_FS = [
    "precision mediump float;",
    "uniform vec2 uRes; uniform float uTime; uniform float uReveal;",
    "uniform vec3 uB1, uB2, uB3, uB4, uBase;",
    "vec4 m289(vec4 x){return x-floor(x*(1./289.))*289.;}",
    "vec4 perm(vec4 x){return m289(((x*34.)+1.)*x);}",
    "float noise(vec3 p){vec3 a=floor(p);vec3 d=p-a;d=d*d*(3.-2.*d);",
    " vec4 b=a.xxyy+vec4(0.,1.,0.,1.);vec4 k1=perm(b.xyxy);vec4 k2=perm(k1.xyxy+b.zzww);",
    " vec4 c=k2+a.zzzz;vec4 k3=perm(c);vec4 k4=perm(c+1.);",
    " vec4 o1=fract(k3*(1./41.));vec4 o2=fract(k4*(1./41.));",
    " vec4 o3=o2*d.z+o1*(1.-d.z);vec2 o4=o3.yw*d.x+o3.xz*(1.-d.x);",
    " return o4.y*d.y+o4.x*(1.-d.y);}",
    "mat2 rot(float a){float c=cos(a),s=sin(a);return mat2(c,-s,s,c);}",
    "float bands(vec2 p,float b){p*=10.;return smoothstep(0.,.5+b*.5,abs(sin(p.x*3.14159)+b*2.)*.5);}",
    // OKLab: смешение без провала в хаки на стыке тёплого и холодного
    "vec3 lin(vec3 c){return pow(c,vec3(2.2));}",
    "vec3 lab(vec3 c){c=lin(c);vec3 l=vec3(dot(c,vec3(.4122,.5363,.0514)),dot(c,vec3(.2119,.6807,.1074)),dot(c,vec3(.0883,.2817,.6300)));",
    " l=pow(max(l,0.),vec3(1./3.));return vec3(dot(l,vec3(.2105,.7936,-.0041)),dot(l,vec3(1.978,-2.4286,.4506)),dot(l,vec3(.0259,.7828,-.8087)));}",
    "vec3 rgb(vec3 c){vec3 l=vec3(c.x+.3963*c.y+.2158*c.z,c.x-.1056*c.y-.0639*c.z,c.x-.0895*c.y-1.2915*c.z);l=l*l*l;",
    " vec3 r=vec3(dot(l,vec3(4.0767,-3.3077,.2310)),dot(l,vec3(-1.2684,2.6098,-.3413)),dot(l,vec3(-.0042,-.7034,1.7076)));",
    " return pow(clamp(r,0.,1.),vec3(1./2.2));}",
    "void main(){",
    " vec2 uv=gl_FragCoord.xy/uRes-.5;",
    " vec2 st=uv;",
    " uv*=vec2(uRes.x,uRes.y)/max(uRes.x,uRes.y)*2.;",
    " float t=uTime;",
    " float n=noise(vec3(uv*1.8,0.)+t);",
    " float n2=noise(vec3(uv*1.3+3.1,1.7)-t*.7);",
    " vec2 p=rot(n*1.25)*uv*.13;",
    " vec2 q=rot(n2*1.4+.6)*uv*.11;",
    " float m=smoothstep(.3,.72,noise(vec3(uv*1.15+7.3,.4)+t*.55));",
    " float base=bands(p,.5), lite=bands(q+vec2(.05,0.),.3), deep=bands(p+vec2(.025,0.),.1);",
    " float dk=step(dot(uBase,vec3(.3,.59,.11)),.5);",
    " vec3 L1=lab(uB1),L2=lab(uB2),L3=lab(uB3),L4=lab(uB4),LB=lab(uBase);",
    " vec3 c=mix(L1,L2,base);",
    " c=mix(c,L3,clamp(lite-.5,0.,1.)*.55);",
    " c=mix(c,L4,clamp(deep-mix(.15,.02,dk),0.,1.)*.85);",
    // тёмная: цвет проступает из почти чёрной глубины тона; светлая: пастель тает в фоне
    " vec3 floor_=mix(LB,vec3(LB.x*.35,LB.yz*.6),dk);",
    " c=mix(floor_,c,mix(.65+.35*m,.15+.85*m,dk));",
    " c.x+=pow(1.-abs(base-.5)*2.,22.)*m*mix(.05,.09,dk);",
    // раскрытие при открытии: круг из центра, как bgProgress у референса
    " float r=length(st*vec2(uRes.x/max(uRes.x,uRes.y),uRes.y/max(uRes.x,uRes.y)))*1.6;",
    " float rv=smoothstep(uReveal*1.25-.25,uReveal*1.25,r);",
    " c=mix(c,floor_,rv);",
    " gl_FragColor=vec4(rgb(c),1.);",
    "}"
  ].join("\n");
  var LIQ_VS = "attribute vec2 a;void main(){gl_Position=vec4(a,0.,1.);}";
  var liqParse = null, liqCache = {};
  function liqRgb(str) {
    if (!str) return null;
    if (liqCache[str]) return liqCache[str];
    try {
      if (!liqParse) { var c = document.createElement("canvas"); c.width = c.height = 1; liqParse = c.getContext("2d", { willReadFrequently: true }); }
      liqParse.clearRect(0, 0, 1, 1);
      liqParse.fillStyle = "#000"; liqParse.fillStyle = str;
      liqParse.fillRect(0, 0, 1, 1);
      var d = liqParse.getImageData(0, 0, 1, 1).data;
      var v = [d[0] / 255, d[1] / 255, d[2] / 255];
      liqCache[str] = v;
      return v;
    } catch (e) { return null; }
  }
  function liquid(bg) {
    var cv = el("canvas", "yr-gl");
    cv.setAttribute("aria-hidden", "true");
    var gl = null;
    try { gl = cv.getContext("webgl", { alpha: false, antialias: false, depth: false, stencil: false, preserveDrawingBuffer: false, powerPreference: "low-power" }); } catch (e) { gl = null; }
    if (!gl) return null;
    function sh(type, src) {
      var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
    }
    var vs = sh(gl.VERTEX_SHADER, LIQ_VS), fs = sh(gl.FRAGMENT_SHADER, LIQ_FS);
    if (!vs || !fs) return null;
    var pr = gl.createProgram(); gl.attachShader(pr, vs); gl.attachShader(pr, fs); gl.linkProgram(pr);
    if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) return null;
    gl.useProgram(pr);
    var buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(pr, "a"); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    var U = {}; ["uRes", "uTime", "uReveal", "uB1", "uB2", "uB3", "uB4", "uBase"].forEach(function (k) { U[k] = gl.getUniformLocation(pr, k); });

    // пробы: computed-цвет CSS-переменных с уже применённым color-mix и темой
    // тёмная тема: чистые цвета тона (--yr-c*), темноту даёт глубокая полоса в шейдере —
    // притушенный янтарь (--yr-b*) на тёмном превращается в оливу. Светлая: пастель --yr-b*.
    var NAMES = ["--yr-c1", "--yr-c2", "--yr-gl3", "--yr-c4", "--yr-b1", "--yr-b2", "--yr-b3", "--yr-b4"];
    var probes = NAMES.map(function (n) { var i = el("i", "yr-gl__probe"); i.style.backgroundColor = "var(" + n + ")"; bg.appendChild(i); return i; });
    var cur = null, want = null;
    function read() {
      var all = probes.map(function (p) { return liqRgb(getComputedStyle(p).backgroundColor); });
      var base = liqRgb(getComputedStyle(bg).backgroundColor);
      var dark = base && (base[0] * .3 + base[1] * .59 + base[2] * .11) < .5;
      var out = dark ? all.slice(0, 4) : all.slice(4, 8);
      out.push(base);
      if (out.some(function (v) { return !v; })) return;
      want = out;
      if (!cur) cur = out.map(function (v) { return v.slice(); });
    }
    bg.insertBefore(cv, bg.firstChild);
    bg.classList.add("yr-bg--gl");
    var w = 0, h = 0, raf = 0, alive = true, last = 0, t = Math.random() * 40, frame = 0;
    // открытие: 2 с раскрытие из центра (easeInOut, как bgProgress у референса),
    // поток стартует втрое быстрее и успокаивается
    var t0 = 0, rev = reduced() ? 1 : 0;
    function outExpo(x) { return x >= 1 ? 1 : 1 - Math.pow(2, -10 * x); }
    function inOut(x) { return x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; }
    function size() {
      var r = bg.getBoundingClientRect();
      var k = Math.min(window.devicePixelRatio || 1, 2) * 0.5;
      var nw = Math.max(2, Math.round(r.width * k)), nh = Math.max(2, Math.round(r.height * k));
      if (nw !== w || nh !== h) { w = cv.width = nw; h = cv.height = nh; gl.viewport(0, 0, w, h); }
    }
    function draw() {
      if (!cur) return;
      size();
      gl.uniform2f(U.uRes, w, h);
      gl.uniform1f(U.uTime, t);
      gl.uniform1f(U.uReveal, rev);
      gl.uniform3fv(U.uB1, cur[0]); gl.uniform3fv(U.uB2, cur[1]); gl.uniform3fv(U.uB3, cur[2]); gl.uniform3fv(U.uB4, cur[3]);
      gl.uniform3fv(U.uBase, cur[4]);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
    function ease(dt) {
      if (!cur || !want) return false;
      var k = 1 - Math.exp(-dt * 4.5), moved = false;
      for (var i = 0; i < cur.length; i++) for (var j = 0; j < 3; j++) {
        var d = want[i][j] - cur[i][j];
        if (Math.abs(d) > 0.001) { cur[i][j] += d * k; moved = true; } else cur[i][j] = want[i][j];
      }
      return moved;
    }
    function tick(now) {
      if (!alive) return;
      var moved = false;
      raf = requestAnimationFrame(tick);
      var dt = last ? Math.min(0.1, (now - last) / 1000) : 0.016; last = now;
      if (frame++ % 3 === 0) read();
      var still = reduced();
      if (!t0) t0 = now;
      var k = Math.min(1, (now - t0) / 2000);
      if (!still) { rev = inOut(k); t += dt * 0.17 * (1 + 2.3 * (1 - outExpo(k))); }
      if (rev < 1) moved = true;
      moved = ease(dt) || moved;
      if (!still || moved || frame < 3) draw();
    }
    read(); draw();
    raf = requestAnimationFrame(tick);
    cv.addEventListener("webglcontextlost", function (e) { e.preventDefault(); stop(true); });
    function stop(lost) {
      alive = false; cancelAnimationFrame(raf);
      bg.classList.remove("yr-bg--gl");
      if (cv.parentNode) cv.parentNode.removeChild(cv);
      probes.forEach(function (p) { if (p.parentNode) p.parentNode.removeChild(p); });
      if (!lost) { var ext = gl.getExtension("WEBGL_lose_context"); if (ext) ext.loseContext(); }
    }
    return { stop: function () { stop(false); }, time: function () { return t; } };
  }

  /* ── модалка ── */
  function open(opts) {
    opts = opts || {};
    if (active) { active._card.focus(); return active; }
    if (!accessState) { checkAccess().then(function (a) { if (a.available) open(opts); }); return null; }
    if (!canOpen()) return null;

    var modal = el("div", "yr-modal");
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-label", "Итоги года");
    var backdrop = el("div", "yr-modal__backdrop");
    var card = el("div", "yr-card");
    card.tabIndex = -1;
    card.setAttribute("data-tone", "gold");

    // перелив + зерно
    var bg = el("div", "yr-bg");
    var liq = el("div", "yr-liq");
    for (var b = 1; b <= 7; b++) liq.appendChild(el("i", "yr-blob--" + b));
    bg.appendChild(liq);
    bg.appendChild(el("i", "yr-grain"));
    card.appendChild(bg);
    // живой перелив поверх CSS-пятен; запускаем, когда карточка уже в DOM (ниже)

    var top = el("div", "yr-top");
    var progress = el("div", "yr-progress");
    top.appendChild(progress);
    var brand = el("div", "yr-brand");
    var name = el("span", "yr-brand__name");
    var mark = el("span", "yr-brand__mark");
    mark.appendChild(icon(null, true));
    name.appendChild(mark);
    name.appendChild(document.createTextNode("AuGent"));
    var yearEl = el("span", "yr-brand__year", "· Итоги " + (opts.year || reviewYear()));
    name.appendChild(yearEl);
    brand.appendChild(name);
    var closeBtn = el("button", "yr-close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Закрыть");
    closeBtn.appendChild(icon("close"));
    brand.appendChild(closeBtn);
    top.appendChild(brand);
    card.appendChild(top);

    var stage = el("div", "yr-stage");
    stage.setAttribute("aria-live", "polite");
    card.appendChild(stage);

    var foot = el("div", "yr-foot");
    var count = el("span", "yr-count", "");
    var navs = el("div", "yr-navs");
    var prev = el("button", "yr-nav yr-nav--prev");
    prev.type = "button";
    prev.setAttribute("aria-label", "Назад");
    prev.appendChild(icon("prev"));
    var next = el("button", "yr-nav yr-nav--next");
    next.type = "button";
    navs.appendChild(prev);
    navs.appendChild(next);
    foot.appendChild(count);
    foot.appendChild(navs);
    card.appendChild(foot);

    modal.appendChild(backdrop);
    modal.appendChild(card);
    document.body.appendChild(modal);
    modal._fx = liquid(bg);
    if (modal._fx) modal.setAttribute("data-fx", "gl");
    document.documentElement.classList.add("yr-lock");

    if (opts.origin) {
      var cr = card.getBoundingClientRect();
      card.style.setProperty("--yr-ox", Math.round(opts.origin.x - cr.left) + "px");
      card.style.setProperty("--yr-oy", Math.round(opts.origin.y - cr.top) + "px");
    }
    void card.offsetWidth;
    requestAnimationFrame(function () { modal.classList.add("is-open"); });
    card.focus({ preventScroll: true });

    modal._card = card;
    modal._returnFocus = opts.returnFocus || document.activeElement;
    active = modal;
    logEvent("open", opts.year || reviewYear());
    var finalLogged = false;

    var data = null, slides = [], idx = -1, cur = null, stops = [], segs = [];

    function stopAll() {
      stops.forEach(function (f) { f(); });
      stops = [];
    }

    function setNext() {
      next.textContent = "";
      if (slides.length && idx === slides.length - 1) {
        next.setAttribute("data-mode", "again");
        next.setAttribute("aria-label", "Смотреть сначала");
        next.appendChild(icon("again"));
        next.appendChild(document.createTextNode("Ещё раз"));
      } else {
        next.removeAttribute("data-mode");
        next.setAttribute("aria-label", "Дальше");
        next.appendChild(icon("next"));
      }
    }

    function skeleton() {
      stage.textContent = "";
      var sec = el("section", "yr-slide is-in");
      var body = el("div", "yr-slide__body yr-skel");
      for (var k = 0; k < 4; k++) body.appendChild(el("i"));
      sec.appendChild(body);
      stage.appendChild(sec);
      count.textContent = "";
      prev.disabled = true;
      next.disabled = true;
      setNext();
    }

    function fail() {
      stage.textContent = "";
      var sec = el("section", "yr-slide is-in");
      var body = el("div", "yr-slide__body yr-error");
      body.appendChild(el("p", null, "Не получилось загрузить итоги. Проверьте связь и попробуйте ещё раз."));
      var retry = el("button", "yr-retry", "Повторить");
      retry.type = "button";
      retry.addEventListener("click", start);
      body.appendChild(retry);
      sec.appendChild(body);
      stage.appendChild(sec);
      retry.focus({ preventScroll: true });
    }

    function go(target, dir) {
      if (!slides.length) return;
      target = Math.max(0, Math.min(target, slides.length - 1));
      if (cur && target === idx) return;
      dir = dir || (target > idx ? 1 : -1);
      idx = target;
      stopAll();
      if (cur) {
        var old = cur;
        old.style.setProperty("--dir", String(dir));
        old.classList.add("is-out");
        if (reduced()) old.remove();
        else setTimeout(function () { old.remove(); }, 280);
      }
      var s = slides[idx];
      cur = slideEl(s, data, idx, slides.length);
      stage.appendChild(cur);
      card.setAttribute("data-tone", TONES[s.tone] ? s.tone : "gold");
      // слайд «Цвет года» красим в цвет пользователя, а не в тон по списку
      var sw = cur.getAttribute("data-sw");
      if (sw && /^#[0-9a-f]{6}$/i.test(sw)) {
        var pal = swatchPalette(sw);
        Object.keys(pal).forEach(function (k) { card.style.setProperty(k, pal[k]); });
        card.setAttribute("data-sw", "");
      } else {
        SW_VARS.forEach(function (k) { card.style.removeProperty(k); });
        card.removeAttribute("data-sw");
      }
      segs.forEach(function (b, k) {
        b.classList.toggle("is-done", k < idx);
        b.classList.remove("is-active");
        if (k === idx) b.setAttribute("aria-current", "step"); else b.removeAttribute("aria-current");
      });
      void card.offsetWidth;
      if (segs[idx]) segs[idx].classList.add("is-active");
      count.textContent = (idx + 1) + " / " + slides.length;
      prev.disabled = idx === 0;
      next.disabled = false;
      setNext();
      modal.setAttribute("data-index", String(idx));
      if (idx === slides.length - 1) {
        card.setAttribute("data-last", "");
        if (!finalLogged) { finalLogged = true; logEvent("final", data.year || opts.year, data); }
      } else card.removeAttribute("data-last");
      // стиль «до» посчитан — переходы полос и кольца стартуют от нуля;
      // без rAF: на слабой машине кадр может не прийти до следующего листания
      void cur.offsetWidth;
      cur.classList.add("is-in");
      (cur._counters || []).forEach(function (c) {
        stops.push(countUp(c.node, c.to, c.delay, c.fmt, c.box ? function () { c.box.classList.add("is-counted"); } : null));
      });
    }

    function render(d) {
      if (active !== modal) return;
      data = d || {};
      slides = (data.story || []).filter(Boolean);
      yearEl.textContent = "· Итоги " + (data.year || opts.year || reviewYear());
      modal.setAttribute("aria-label", "Итоги " + (data.year || "") + " года");
      progress.textContent = "";
      segs = slides.map(function (s, k) {
        var b = el("button", "yr-seg");
        b.type = "button";
        b.setAttribute("aria-label", "Слайд " + (k + 1) + (s.kicker ? ": " + s.kicker.toLowerCase() : ""));
        b.appendChild(el("span"));
        b.addEventListener("click", function () { go(k); });
        progress.appendChild(b);
        return b;
      });
      stage.textContent = "";
      cur = null;
      idx = -1;
      if (!slides.length) { fail(); return; }
      go(0, 1);
    }

    function start() {
      skeleton();
      load(opts.year).then(render, function () { if (active === modal) fail(); });
    }

    prev.addEventListener("click", function () { go(idx - 1, -1); });
    next.addEventListener("click", function () {
      if (idx === slides.length - 1) go(0, 1); else go(idx + 1, 1);
    });
    closeBtn.addEventListener("click", close);
    backdrop.addEventListener("click", close);

    // сенсорные экраны: тап по левой трети — назад, по остальному — вперёд; свайп
    var tapPrev = el("button", "yr-tap yr-tap--prev"), tapNext = el("button", "yr-tap yr-tap--next");
    [tapPrev, tapNext].forEach(function (b) { b.type = "button"; b.tabIndex = -1; b.setAttribute("aria-hidden", "true"); stage.parentNode.insertBefore(b, foot); });
    var tx = null, ty = null, swiped = false;
    card.addEventListener("touchstart", function (e) { tx = e.touches[0].clientX; ty = e.touches[0].clientY; swiped = false; }, { passive: true });
    card.addEventListener("touchend", function (e) {
      if (tx === null) return;
      var dx = e.changedTouches[0].clientX - tx, dy = e.changedTouches[0].clientY - ty;
      tx = ty = null;
      if (Math.abs(dx) < 40 || Math.abs(dy) > Math.abs(dx)) return;
      swiped = true;
      go(dx < 0 ? idx + 1 : idx - 1, dx < 0 ? 1 : -1);
    }, { passive: true });
    tapPrev.addEventListener("click", function () { if (!swiped) go(idx - 1, -1); swiped = false; });
    tapNext.addEventListener("click", function () { if (!swiped && idx < slides.length - 1) go(idx + 1, 1); swiped = false; });

    modal.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { e.preventDefault(); close(); return; }
      if (e.key === "ArrowRight" || e.key === "PageDown") { e.preventDefault(); go(idx + 1, 1); }
      else if (e.key === "ArrowLeft" || e.key === "PageUp") { e.preventDefault(); go(idx - 1, -1); }
      else if (e.key === "Home") { e.preventDefault(); go(0, -1); }
      else if (e.key === "End") { e.preventDefault(); go(slides.length - 1, 1); }
      else if (e.key === "Tab") {
        var f = [].slice.call(card.querySelectorAll("button:not([disabled]):not([tabindex='-1']), a[href]"));
        if (!f.length) return;
        var first = f[0], last = f[f.length - 1];
        if (e.shiftKey && (document.activeElement === first || document.activeElement === card)) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    });

    modal._stop = stopAll;
    start();
    return modal;
  }

  function close() {
    if (!active) return;
    var m = active;
    active = null;
    if (m._stop) m._stop();
    if (m._fx) { var fx = m._fx; m._fx = null; setTimeout(fx.stop, reduced() ? 0 : 240); }
    m.classList.remove("is-open");
    m.classList.add("is-closing");
    document.documentElement.classList.remove("yr-lock");
    var back = m._returnFocus;
    setTimeout(function () { if (m.parentNode) m.parentNode.removeChild(m); }, reduced() ? 0 : 240);
    if (back && back.focus && document.contains(back)) back.focus({ preventScroll: true });
  }

  /* ── PDF: карточка рисуется на canvas по размерам модалки (420×700 CSS px) ── */
  var CW = 420, CH = 700, PX = 1080 / CW;
  var probeCtx = null;

  function cssColor(c, fallback) {
    probeCtx = probeCtx || document.createElement("canvas").getContext("2d");
    probeCtx.fillStyle = "#010203";
    probeCtx.fillStyle = c || "#010203";
    var v = probeCtx.fillStyle;
    return v === "#010203" ? fallback : v;
  }
  function rgbOf(c) {
    var v = cssColor(c, "#000000");
    if (v.charAt(0) === "#") return [parseInt(v.slice(1, 3), 16), parseInt(v.slice(3, 5), 16), parseInt(v.slice(5, 7), 16)];
    var m = v.match(/[\d.]+/g) || [0, 0, 0];
    return [+m[0], +m[1], +m[2]];
  }
  function rgba(c, a) { var r = rgbOf(c); return "rgba(" + r[0] + "," + r[1] + "," + r[2] + "," + a + ")"; }
  // палитра фона из одного цвета: HSL с зажатой светлотой, соседние оттенки ±,
  // для светлой темы свои тёмные стопы текста (--yr-s*l), см. CSS [data-sw]
  var SW_VARS = ["--yr-s1", "--yr-s2", "--yr-s3", "--yr-s4", "--yr-s1l", "--yr-s2l", "--yr-sp1", "--yr-sp2", "--yr-sp3"];
  function hslOf(hex) {
    var r = parseInt(hex.slice(1, 3), 16) / 255, g = parseInt(hex.slice(3, 5), 16) / 255, b = parseInt(hex.slice(5, 7), 16) / 255;
    var mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, h = 0, s = 0, d = mx - mn;
    if (d) {
      s = d / (1 - Math.abs(2 * l - 1));
      h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
      h *= 60; if (h < 0) h += 360;
    }
    return [h, s * 100, l * 100];
  }
  function hsl(h, s, l) {
    return "hsl(" + Math.round(((h % 360) + 360) % 360) + " " + Math.round(Math.max(0, Math.min(100, s))) + "% " + Math.round(Math.max(0, Math.min(100, l))) + "%)";
  }
  function swatchPalette(hex) {
    var c = hslOf(hex), h = c[0], s = Math.max(c[1], 38), gray = c[1] < 8;
    if (gray) s = c[1];                       // серый остаётся серым, без выдуманного оттенка
    var o = {};
    o["--yr-s1"] = hsl(h, s, Math.max(56, Math.min(70, c[2])));
    o["--yr-s2"] = hsl(h + (gray ? 0 : 12), s * .92, 62);
    o["--yr-s3"] = hsl(h + (gray ? 0 : 6), s * .7, 82);
    o["--yr-s4"] = hsl(h, s * .9, 24);
    o["--yr-s1l"] = hsl(h, s, Math.min(36, c[2]));
    o["--yr-s2l"] = hsl(h + (gray ? 0 : 12), s * .9, 32);
    o["--yr-sp1"] = hsl(h, s, Math.max(58, Math.min(72, c[2])));
    o["--yr-sp2"] = hsl(h + (gray ? 0 : 12), s * .9, 68);
    o["--yr-sp3"] = hsl(h + (gray ? 0 : 6), s * .8, 84);
    return o;
  }
  function mix(c1, c2, k) {
    var a = rgbOf(c1), b = rgbOf(c2);
    return "rgb(" + [0, 1, 2].map(function (i) { return Math.round(a[i] * k + b[i] * (1 - k)); }).join(",") + ")";
  }

  // цвета берём из живой темы: тоны слайдов — из CSS .yr-card[data-tone]
  function palette() {
    var probe = el("div", "yr-card");
    probe.style.cssText = "position:fixed;left:-9999px;top:0;visibility:hidden;transition:none;animation:none";
    document.body.appendChild(probe);
    var tones = {};
    Object.keys(TONES).forEach(function (t) {
      probe.setAttribute("data-tone", t);
      var cs = getComputedStyle(probe);
      tones[t] = [cssColor(cs.getPropertyValue("--yr-c1").trim(), "#f2b24c"), cssColor(cs.getPropertyValue("--yr-c2").trim(), "#e8743b")];
    });
    var cs = getComputedStyle(probe);
    var pal = {
      tones: tones,
      surface: cssColor(cs.getPropertyValue("--surface").trim(), "#141414"),
      text: cssColor(cs.getPropertyValue("--text-primary").trim(), "#e8e4df"),
      text2: cssColor(cs.getPropertyValue("--text-secondary").trim(), "#8a8580"),
      accent: cssColor(cs.getPropertyValue("--accent").trim(), "#cc785c"),
      onAccent: cssColor(cs.getPropertyValue("--text-on-accent").trim(), "#ffffff"),
      light: document.documentElement.getAttribute("data-theme") === "light",
      family: cs.getPropertyValue("--font-ui").trim() || getComputedStyle(document.body).fontFamily || "system-ui, sans-serif"
    };
    probe.remove();
    return pal;
  }

  function rr(ctx, x, y, w, h, r) {
    r = Math.max(0, Math.min(r, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }
  function setFont(ctx, P, weight, size, spacing) {
    ctx.font = weight + " " + size + "px " + P.family;
    if ("letterSpacing" in ctx) ctx.letterSpacing = (spacing || 0) + "px";
  }
  function fit(ctx, s, w) {
    if (ctx.measureText(s).width <= w) return s;
    while (s.length > 1 && ctx.measureText(s + "…").width > w) s = s.slice(0, -1);
    return s.replace(/\s+$/, "") + "…";
  }
  // перенос по обычным пробелам: неразрывные из noOrphan/num склеивают слова
  function wrapLines(ctx, text, w) {
    var out = [], line = "";
    String(text).split(" ").forEach(function (word) {
      var t = line ? line + " " + word : word;
      if (!line || ctx.measureText(t).width <= w) { line = t; return; }
      out.push(line);
      line = word;
    });
    if (line) out.push(line);
    var res = [];
    out.forEach(function (l) {   // слово шире строки (хекс, модель) — режем по символам
      while (l.length > 1 && ctx.measureText(l).width > w) {
        var k = l.length - 1;
        while (k > 1 && ctx.measureText(l.slice(0, k)).width > w) k--;
        res.push(l.slice(0, k));
        l = l.slice(k);
      }
      res.push(l);
    });
    return res;
  }
  function textBlock(ctx, P, o) {
    setFont(ctx, P, o.weight || 400, o.size, o.spacing);
    var ls = wrapLines(ctx, o.text, o.w);
    if (o.max && ls.length > o.max) {
      ls = ls.slice(0, o.max);
      ls[o.max - 1] = fit(ctx, ls[o.max - 1] + " …", o.w);
    }
    var lh = o.size * (o.lh || 1.2);
    ctx.textBaseline = "middle";
    ctx.textAlign = o.align || "left";
    ls.forEach(function (l, i) {
      var cy = o.y + lh * i + lh / 2;
      if (o.grad) {
        var tw = ctx.measureText(l).width;
        var g = ctx.createLinearGradient(o.x, cy - lh / 2, o.x + Math.max(tw, 1), cy + lh / 2);
        g.addColorStop(0, o.grad[0]);
        g.addColorStop(1, o.grad[1]);
        ctx.fillStyle = g;
      } else ctx.fillStyle = o.color;
      ctx.fillText(l, o.x, cy);
    });
    ctx.textAlign = "left";
    return o.y + lh * ls.length;
  }

  function paintExtra(ctx, P, spec, x, y, w, c1, c2) {
    function grad(x0, x1) { var g = ctx.createLinearGradient(x0, 0, x1, 0); g.addColorStop(0, c1); g.addColorStop(1, c2); return g; }
    if (spec.kind === "bars") {
      y += 22;
      var max = 1;
      spec.items.forEach(function (it) { if (it.n > max) max = it.n; });
      spec.items.forEach(function (it, i) {
        if (i) y += 12;
        setFont(ctx, P, 400, 13.5);
        var nt = num(it.n) + "\u00a0" + plural(it.n, spec.unit[0], spec.unit[1], spec.unit[2]);
        var nw = ctx.measureText(nt).width;
        ctx.textBaseline = "middle";
        ctx.textAlign = "right";
        ctx.fillStyle = P.text2;
        ctx.fillText(nt, x + w, y + 9);
        ctx.textAlign = "left";
        setFont(ctx, P, 600, 13.5);
        ctx.fillStyle = P.text;
        ctx.fillText(fit(ctx, String(it.name), w - nw - 12), x, y + 9);
        y += 24;
        rr(ctx, x, y, w, 8, 4);
        ctx.fillStyle = rgba(P.text, .09);
        ctx.fill();
        var fw = Math.max(4, Math.round(it.n * 100 / max)) / 100 * w;
        rr(ctx, x, y, fw, 8, 4);
        ctx.fillStyle = grad(x, x + fw);
        ctx.fill();
        y += 8;
      });
      return y;
    }
    if (spec.kind === "stats") {
      y += 22;
      var cw = (w - 10) / 2;
      for (var i = 0; i < spec.items.length; i += 2) {
        var row = spec.items.slice(i, i + 2), hMax = 0;
        row.forEach(function (it) {
          setFont(ctx, P, 400, 13);
          var n = wrapLines(ctx, plural(it.n, it.label[0], it.label[1], it.label[2]), cw - 28).length;
          hMax = Math.max(hMax, 12 + 30 + 2 + n * 13 * 1.3 + 12);
        });
        row.forEach(function (it, j) {
          var tx = x + j * (cw + 10);
          rr(ctx, tx, y, cw, hMax, 16);
          ctx.fillStyle = rgba(P.text, .05);
          ctx.fill();
          rr(ctx, tx + .5, y + .5, cw - 1, hMax - 1, 15.5);
          ctx.strokeStyle = rgba(P.text, .07);
          ctx.lineWidth = 1;
          ctx.stroke();
          textBlock(ctx, P, { text: num(it.n), x: tx + 14, y: y + 12, w: cw + 40, size: 26, weight: 700, lh: 1.15, grad: [c1, c2], spacing: -.5 });
          textBlock(ctx, P, { text: plural(it.n, it.label[0], it.label[1], it.label[2]), x: tx + 14, y: y + 44, w: cw - 28, size: 13, lh: 1.3, color: P.text2 });
        });
        y += hMax + (i + 2 < spec.items.length ? 10 : 0);
      }
      return y;
    }
    if (spec.kind === "meter") {
      y += 24;
      var cx = x + 54, cy = y + 54, a0 = -Math.PI / 2;
      ctx.lineWidth = 10.5;
      ctx.beginPath();
      ctx.arc(cx, cy, 48.75, 0, Math.PI * 2);
      ctx.strokeStyle = rgba(P.text, .1);
      ctx.stroke();
      if (spec.share > 0) {
        var k = Math.min(1, spec.share / 100), g = null;
        if (ctx.createConicGradient) {
          g = ctx.createConicGradient(a0, cx, cy);
          g.addColorStop(0, c1);
          g.addColorStop(Math.max(.001, k), c2);
          g.addColorStop(1, c2);
        }
        ctx.beginPath();
        ctx.arc(cx, cy, 48.75, a0, a0 + Math.PI * 2 * k);
        ctx.strokeStyle = g || c1;
        ctx.stroke();
      }
      textBlock(ctx, P, { text: dec(spec.share) + "%", x: cx, y: cy - 20, w: 90, size: 20, weight: 700, lh: 1.1, color: P.text, align: "center", spacing: -.4 });
      textBlock(ctx, P, { text: spec.ringLabel, x: cx, y: cy + 2, w: 84, size: 12, lh: 1.2, color: P.text2, align: "center" });
      var tx = x + 126, tw = w - 126;
      var big = spec.big || dec(spec.bigNum), bs = spec.big && spec.big.length > 11 ? 23 : 28;
      setFont(ctx, P, 700, bs);
      var bh = wrapLines(ctx, big, tw).length * bs * 1.15;
      setFont(ctx, P, 400, 13.5);
      var sh = wrapLines(ctx, spec.small, tw).length * 13.5 * 1.35;
      var ty = cy - (bh + 2 + sh) / 2;
      ty = textBlock(ctx, P, { text: big, x: tx, y: ty, w: tw, size: bs, weight: 700, lh: 1.15, color: P.text, spacing: -bs * .02 });
      textBlock(ctx, P, { text: spec.small, x: tx, y: ty + 2, w: tw, size: 13.5, lh: 1.35, color: P.text2 });
      return y + 108;
    }
    if (spec.kind === "strip") {
      // та же геометрия, что .yr-strip в CSS: подпись «Вы» сверху, полоса точек, засечки, шкала, легенда
      y += 20;
      var px0 = x + 7, pw = w - 14, cyL = y + 42, yx = px0 + spec.you * pw;
      ctx.fillStyle = rgba(P.text, .16);
      ctx.fillRect(x, cyL - .5, w, 1);
      spec.ticks.forEach(function (tk) { ctx.fillRect(px0 + tk.x * pw - .5, cyL + 15, 1, 5); });
      ctx.fillStyle = rgba(P.text, P.light ? .46 : .38);
      spec.points.forEach(function (pt) {
        ctx.beginPath();
        ctx.arc(px0 + pt.x * pw, cyL + pt.y * 13, 2.6, 0, Math.PI * 2);
        ctx.fill();
      });
      ctx.fillStyle = c1;
      ctx.fillRect(yx - .5, y + 20, 1, 15);
      setFont(ctx, P, 700, 12);
      var lw = ctx.measureText("Вы").width + 16, lx = yx - lw * spec.ax;   // как translateX(-ax·100%) в CSS
      rr(ctx, lx, y, lw, 20, 10);
      ctx.fillStyle = grad(lx, lx + lw);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textBaseline = "middle";
      ctx.textAlign = "center";
      ctx.fillText("Вы", lx + lw / 2, y + 10.5);
      ctx.textAlign = "left";
      ctx.save();
      ctx.shadowColor = rgba(c2, .6);
      ctx.shadowBlur = 16 * PX;
      ctx.beginPath();
      ctx.arc(yx, cyL, 10, 0, Math.PI * 2);
      ctx.fillStyle = P.surface;
      ctx.fill();
      ctx.restore();
      ctx.beginPath();
      ctx.arc(yx, cyL, 7, 0, Math.PI * 2);
      ctx.fillStyle = grad(yx - 7, yx + 7);
      ctx.fill();
      y += 64 + 6;
      setFont(ctx, P, 400, 12);
      ctx.fillStyle = P.text2;
      ctx.textBaseline = "middle";
      var lMin = "мин\u00a0" + num(spec.min), lMax = "макс\u00a0" + num(spec.max);
      var kept = [[x, x + ctx.measureText(lMin).width], [x + w - ctx.measureText(lMax).width, x + w]];
      ctx.fillText(lMin, x, y + 8);
      ctx.textAlign = "right";
      ctx.fillText(lMax, x + w, y + 8);
      ctx.textAlign = "center";
      spec.ticks.forEach(function (tk) {
        var t = num(tk.v), tw = ctx.measureText(t).width, cx = px0 + tk.x * pw, a = cx - tw / 2, b = cx + tw / 2;
        if (kept.some(function (k) { return a < k[1] + 12 && b > k[0] - 12; })) return;
        kept.push([a, b]);
        ctx.fillText(t, cx, y + 8);
      });
      ctx.textAlign = "left";
      y += 16 + 8;
      setFont(ctx, P, 400, 12.5);
      ctx.fillStyle = P.text2;
      ctx.fillText("Каждая точка — пользователь AuGent", x, y + 8);
      return y + 16;
    }
    if (spec.kind === "swatch") {
      y += 22;
      var c = spec.color || P.accent;
      ctx.save();
      // Тот же образец цвета 112 × 112 со скруглением 28, что в карточке.
      rr(ctx, x, y, 112, 112, 28);
      ctx.fillStyle = c;
      ctx.fill();
      ctx.restore();
      rr(ctx, x + .5, y + .5, 111, 111, 27.5);
      ctx.strokeStyle = P.light ? "rgba(0,0,0,.12)" : "rgba(255,255,255,.16)";
      ctx.lineWidth = 1;
      ctx.stroke();
      return y + 112;
    }
    return y;
  }

  // карточка контакта на финале; ссылка в PDF кликабельна (links → /Annots страницы)
  function paintContact(ctx, P, c, x, y, w, links, first) {
    y += first ? 22 : 10;
    setFont(ctx, P, 400, 13);
    var tw = w - 14 - 40 - 12 - 12 - 18 - 14;
    var lines = wrapLines(ctx, noOrphan(c.label), tw);
    var h = Math.max(64, 12 + lines.length * 13 * 1.3 + 2 + 20 + 12);
    rr(ctx, x, y, w, h, 16);
    ctx.fillStyle = rgba(P.text, .05);
    ctx.fill();
    rr(ctx, x + .5, y + .5, w - 1, h - 1, 15.5);
    ctx.strokeStyle = rgba(P.text, .07);
    ctx.lineWidth = 1;
    ctx.stroke();
    var ix = x + 14, iy = y + (h - 40) / 2;
    rr(ctx, ix, iy, 40, 40, 12);
    var g = ctx.createLinearGradient(ix, iy, ix + 40, iy + 40), cg = CONTACT_IC[c.kind] || CONTACT_IC.telegram;
    g.addColorStop(0, cg[0]);
    g.addColorStop(1, cg[1]);
    ctx.fillStyle = g;
    ctx.fill();
    ctx.save();
    ctx.translate(ix + 10, iy + 10);
    ctx.scale(20 / 24, 20 / 24);
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.stroke(new Path2D(c.kind === "email" ? ICONS.mail : ICONS.tg));
    ctx.restore();
    var tx = ix + 40 + 12, ty = y + (h - (lines.length * 13 * 1.3 + 2 + 20)) / 2;
    ty = textBlock(ctx, P, { text: noOrphan(c.label), x: tx, y: ty, w: tw, size: 13, lh: 1.3, color: P.text2 });
    textBlock(ctx, P, { text: c.value, x: tx, y: ty + 2, w: tw, size: 16, weight: 700, lh: 1.25, color: P.text, max: 1 });
    if (links) links.push({ x: x, y: y, w: w, h: h, url: c.url });
    return y + h;
  }

  // возвращает нижнюю границу контента в CSS px карточки — для проверок вёрстки
  function paintCard(ctx, P, s, data, idx, total, links) {
    var tone = P.tones[TONES[s.tone] ? s.tone : "gold"], c1 = tone[0], c2 = tone[1];
    var spec = extraSpec(s, data);
    if (spec && spec.kind === "swatch" && spec.color) { c1 = spec.color; c2 = mix(spec.color, "#ff8fb1", .62); }
    ctx.setTransform(PX, 0, 0, PX, 0, 0);
    ctx.globalAlpha = 1;
    ctx.fillStyle = P.surface;
    ctx.fillRect(0, 0, CW, CH);
    function glow(gx, gy, r, c, a, stop) {
      var g = ctx.createRadialGradient(gx, gy, 0, gx, gy, r);
      g.addColorStop(0, rgba(c, a));
      g.addColorStop(stop, rgba(c, 0));
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, CW, CH);
    }
    // фон PDF пока прежний: перенос перелива в canvas — следующим шагом
    glow(0, 0, 500, c1, P.light ? .16 : .26, .62);
    glow(CW, CH, 475, c2, P.light ? .14 : .22, .6);
    glow(404, -93, 201, c1, P.light ? .3 : .5, 1);
    glow(8, 807, 201, c2, P.light ? .3 : .5, 1);

    var gap = 4, sw = (CW - 28 - gap * (total - 1)) / total;
    for (var k = 0; k < total; k++) {
      var sx = 14 + k * (sw + gap);
      rr(ctx, sx, 17, sw, 4, 2);
      if (k <= idx) {
        var lg = ctx.createLinearGradient(sx, 0, sx + sw, 0);
        lg.addColorStop(0, c1);
        lg.addColorStop(1, c2);
        ctx.fillStyle = lg;
      } else ctx.fillStyle = rgba(P.text, .2);
      ctx.fill();
    }
    rr(ctx, 18, 41, 22, 22, 7);
    ctx.fillStyle = P.accent;
    ctx.fill();
    ctx.save();
    ctx.translate(29 - 6.5, 52 - 6.5);
    ctx.scale(13 / 24, 13 / 24);
    ctx.fillStyle = P.onAccent;
    ctx.fill(new Path2D(SPARK));
    ctx.restore();
    setFont(ctx, P, 600, 13);
    ctx.textBaseline = "middle";
    ctx.fillStyle = P.text;
    ctx.fillText("AuGent", 48, 52);
    var bw = ctx.measureText("AuGent").width;
    setFont(ctx, P, 500, 13);
    ctx.fillStyle = P.text2;
    ctx.fillText("· Итоги " + (data.year || reviewYear()), 48 + bw + 8, 52);

    var x = 30, w = CW - 60, y = 130;
    if (s.kicker) {
      setFont(ctx, P, 700, 11.5, 1);
      var kt = String(s.kicker).toUpperCase(), kw = ctx.measureText(kt).width + 37;
      rr(ctx, x, y, kw, 27, 13.5);
      ctx.fillStyle = rgba(c1, .15);
      ctx.fill();
      rr(ctx, x + .5, y + .5, kw - 1, 26, 13);
      ctx.strokeStyle = rgba(c1, .32);
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.save();
      ctx.shadowColor = c1;
      ctx.shadowBlur = 10 * PX;
      var dg = ctx.createLinearGradient(x + 10, y + 10, x + 17, y + 17);
      dg.addColorStop(0, c1);
      dg.addColorStop(1, c2);
      ctx.beginPath();
      ctx.arc(x + 13.5, y + 13.5, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = dg;
      ctx.fill();
      ctx.restore();
      ctx.fillStyle = P.text;
      ctx.textBaseline = "middle";
      ctx.fillText(kt, x + 25, y + 14);
      y += 27;
    }
    if (s.lead) y = textBlock(ctx, P, { text: noOrphan(s.lead), x: x, y: y + 18, w: w, size: 19, lh: 1.3, color: P.text2 });
    var to = parseCount(s.value);
    if (s.value !== null && s.value !== undefined && s.value !== "") {
      var shown = to !== null ? num(to) : String(s.value);
      var len = lenClass(shown, 6, 8), vs = len === "l" ? 62 : len === "m" ? 78 : 92;
      y = textBlock(ctx, P, { text: shown, x: x, y: y + 4, w: w + 30, size: vs, weight: 700, lh: 1.06, grad: [c1, c2], spacing: -vs * .04 });
      if (s.unit) y = textBlock(ctx, P, { text: s.unit, x: x, y: y + 2, w: w, size: 24, weight: 600, lh: 1.2, color: P.text });
      if (s.id === "longest" && s.headline) {
        y += 16;
        var q = "«" + String(s.headline).trim() + "»";
        setFont(ctx, P, 500, 17);
        var qh = 28 + Math.min(5, wrapLines(ctx, q, w - 36).length) * 17 * 1.45;
        rr(ctx, x, y, w, qh, 16);
        ctx.fillStyle = rgba(P.text, .05);
        ctx.fill();
        var qg = ctx.createLinearGradient(0, y + 12, 0, y + qh - 12);
        qg.addColorStop(0, c1);
        qg.addColorStop(1, c2);
        rr(ctx, x, y + 12, 4, qh - 24, 2);
        ctx.fillStyle = qg;
        ctx.fill();
        textBlock(ctx, P, { text: q, x: x + 20, y: y + 14, w: w - 36, size: 17, weight: 500, lh: 1.45, color: P.text, max: 5 });
        y += qh;
      }
    } else if (s.headline) {
      var hl = lenClass(s.headline, 22, 44), hs = hl === "l" ? 25 : hl === "m" ? 31 : 38;
      var ho = { text: s.headline, x: x, y: y + 10, w: w, size: hs, weight: 700, lh: hl === "l" ? 1.18 : 1.1, spacing: -hs * .02 };
      if (s.id === "accent") ho.color = (spec && spec.color) || P.accent;
      else if (ACCENT_HERO[s.id]) ho.grad = [c1, c2];
      else ho.color = P.text;
      y = textBlock(ctx, P, ho);
    }
    if (s.note && !(spec && spec.hideNote)) {
      y = textBlock(ctx, P, { text: noOrphan(s.note), x: x, y: y + 14, w: Math.min(w, 290), size: 15, lh: 1.45, color: P.text2 });
    }
    if (spec) y = paintExtra(ctx, P, spec, x, y, w, c1, c2);
    if (s.id === "finale") {
      (contactOf(data) || []).forEach(function (ct, i) { y = paintContact(ctx, P, ct, x, y, w, links, i === 0); });
    }
    setFont(ctx, P, 400, 13);
    ctx.textBaseline = "middle";
    ctx.fillStyle = P.text2;
    ctx.fillText((idx + 1) + " / " + total, 30, CH - 38);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    return y;
  }

  function jpeg(cv) {
    return new Promise(function (resolve, reject) {
      cv.toBlob(function (b) {
        if (!b) { reject(new Error("canvas.toBlob")); return; }
        (b.arrayBuffer ? b.arrayBuffer() : new Response(b).arrayBuffer())
          .then(function (buf) { resolve(new Uint8Array(buf)); }, reject);
      }, "image/jpeg", .9);
    });
  }

  function utf16hex(s) {
    var h = "FEFF";
    for (var i = 0; i < s.length; i++) h += ("000" + s.charCodeAt(i).toString(16).toUpperCase()).slice(-4);
    return "<" + h + ">";
  }

  // минимальный PDF 1.4: страница = одна JPEG-картинка (DCTDecode) во всю страницу
  function pdfBlob(pages, wPt, hPt, title) {
    var enc = new TextEncoder(), parts = [], offs = [], pos = 0;
    function push(x) { var b = typeof x === "string" ? enc.encode(x) : x; parts.push(b); pos += b.length; }
    function obj(id, body) { offs[id] = pos; push(id + " 0 obj\n"); body(); push("\nendobj\n"); }
    push("%PDF-1.4\n%\u00e2\u00e3\u00cf\u00d3\n");
    var n = pages.length, kids = [], total = 4 + n * 3;
    // ссылки страницы — объекты после всех страниц; URL проверен регуляркой (t.me/ник)
    var annots = [];
    pages.forEach(function (pg, k) {
      (pg.links || []).forEach(function (l) {
        // в PDF-строку попадают только проверенные ссылки: без скобок и обратных слешей
        var u = String(l.url || "");
        if (!/^https:\/\/t\.me\/[A-Za-z0-9_]+$/.test(u) && !(/^mailto:/.test(u) && MAIL_RE.test(u.slice(7)))) return;
        annots.push({ page: k, id: total + annots.length, l: l });
      });
    });
    total += annots.length;
    for (var i = 0; i < n; i++) kids.push((4 + i * 3) + " 0 R");
    var d = new Date(), p2 = function (v) { return ("0" + v).slice(-2); };
    var stamp = d.getFullYear() + p2(d.getMonth() + 1) + p2(d.getDate()) + p2(d.getHours()) + p2(d.getMinutes()) + p2(d.getSeconds());
    obj(1, function () { push("<< /Type /Catalog /Pages 2 0 R >>"); });
    obj(2, function () { push("<< /Type /Pages /Count " + n + " /Kids [" + kids.join(" ") + "] >>"); });
    obj(3, function () { push("<< /Title " + utf16hex(title) + " /Producer (AuGent) /CreationDate (D:" + stamp + ") >>"); });
    pages.forEach(function (pg, k) {
      var pid = 4 + k * 3, cid = pid + 1, iid = pid + 2;
      var cs = "q " + wPt + " 0 0 " + hPt + " 0 0 cm /Im" + k + " Do Q";
      var own = annots.filter(function (a) { return a.page === k; }).map(function (a) { return a.id + " 0 R"; });
      obj(pid, function () {
        push("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + wPt + " " + hPt + "] /Resources << /XObject << /Im" + k + " " + iid + " 0 R >> >> /Contents " + cid + " 0 R" +
             (own.length ? " /Annots [" + own.join(" ") + "]" : "") + " >>");
      });
      obj(cid, function () { push("<< /Length " + cs.length + " >>\nstream\n" + cs + "\nendstream"); });
      obj(iid, function () {
        push("<< /Type /XObject /Subtype /Image /Width " + pg.w + " /Height " + pg.h + " /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length " + pg.jpeg.length + " >>\nstream\n");
        push(pg.jpeg);
        push("\nendstream");
      });
    });
    annots.forEach(function (a) {
      var l = a.l, r = [l.x, hPt - (l.y + l.h), l.x + l.w, hPt - l.y].map(function (v) { return Math.round(v * 100) / 100; });
      obj(a.id, function () {
        push("<< /Type /Annot /Subtype /Link /Rect [" + r.join(" ") + "] /Border [0 0 0] /A << /S /URI /URI (" + l.url + ") >> >>");
      });
    });
    var xref = pos, x = "xref\n0 " + total + "\n0000000000 65535 f \n";
    for (var j = 1; j < total; j++) x += ("000000000" + offs[j]).slice(-10) + " 00000 n \n";
    push(x + "trailer\n<< /Size " + total + " /Root 1 0 R /Info 3 0 R >>\nstartxref\n" + xref + "\n%%EOF\n");
    return new Blob(parts, { type: "application/pdf" });
  }

  function pdfName(data) { return "augent-itogi-" + ((data && data.year) || reviewYear()) + ".pdf"; }

  function exportPdf(data) {
    var slides = ((data && data.story) || []).filter(Boolean);
    if (!slides.length) return Promise.reject(new Error("no slides"));
    var ready = document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve();
    return ready.then(function () {
      var P = palette();
      var cv = document.createElement("canvas");
      cv.width = Math.round(CW * PX);
      cv.height = Math.round(CH * PX);
      var ctx = cv.getContext("2d"), pages = [], bottoms = [], chain = Promise.resolve();
      slides.forEach(function (s, i) {
        chain = chain.then(function () {
          var links = [];
          bottoms.push(paintCard(ctx, P, s, data, i, slides.length, links));
          return jpeg(cv).then(function (bytes) { pages.push({ jpeg: bytes, w: cv.width, h: cv.height, links: links }); });
        });
      });
      return chain.then(function () {
        var blob = pdfBlob(pages, CW, CH, "AuGent · Итоги " + (data.year || reviewYear()) + " года");
        blob._bottoms = bottoms;
        return blob;
      });
    });
  }

  function download(blob, name) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.rel = "noopener";
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
  }

  /* ── кнопка «Итоги» в футере поля ввода ── */
  var GIFT_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true">' +
    '<rect class="yr-gift__box" x="4.2" y="10.6" width="15.6" height="10" rx="2"/>' +
    '<rect class="yr-gift__rib" x="10.7" y="10.6" width="2.6" height="10"/>' +
    '<g class="yr-gift__lid"><rect class="yr-gift__top" x="3" y="7.2" width="18" height="4.2" rx="1.5"/>' +
    '<rect class="yr-gift__rib" x="10.7" y="7.2" width="2.6" height="4.2"/>' +
    '<path class="yr-gift__bow" d="M12 7.2C10.9 4.6 7.6 3.9 7.2 5.8c-.3 1.4 2.5 1.6 4.8 1.4Zm0 0c1.1-2.6 4.4-3.3 4.8-1.4.3 1.4-2.5 1.6-4.8 1.4Z"/></g>' +
    '</svg>';

  function nyOff() {
    var v = document.documentElement.getAttribute("data-ny-off");
    return v === "1" || v === "true";
  }

  function makeEntry() {
    var y = reviewYear();
    var b = el("button", "yr-entry");
    b.type = "button";
    b.title = "Итоги " + y + " года";
    b.setAttribute("aria-label", "Итоги " + y + " года");
    var ic = el("span", "yr-entry__ic");
    ic.innerHTML = GIFT_SVG;
    b.appendChild(ic);
    b.appendChild(el("span", "yr-entry__lbl", "Итоги " + y));
    b.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      var r = b.getBoundingClientRect();
      open({ year: y, origin: { x: r.left + r.width / 2, y: r.top + r.height / 2 }, returnFocus: b });
    });
    return b;
  }

  function inject(container) {
    var root = container || document;
    var foots = root.querySelectorAll(".chat-input-footer:not(.ed-ai-footer), .start-input-footer");
    [].forEach.call(foots, function (f) {
      var b = f.querySelector(".yr-entry");
      if (nyOff() || !canOpen()) { if (b) b.remove(); return; }
      if (b) return;
      // слева, сразу за скрепкой/моделью/инструментами: пилюля режима и отправка держат правый край
      var anchor = f.querySelector(".qm-pill, #send-btn, .chat-send-btn, .start-send-btn, .send-btn");
      if (anchor) f.insertBefore(makeEntry(), anchor); else f.appendChild(makeEntry());
    });
  }

  // NewYearUI.enable()/disable() меняют data-ny-off — кнопка следует за декором
  if (window.MutationObserver) {
    new MutationObserver(function () { inject(); })
      .observe(document.documentElement, { attributes: true, attributeFilter: ["data-ny-off"] });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { inject(); });
  else inject();
  checkAccess();

  window.YearReview = {
    open: open,
    close: close,
    isOpen: function () { return !!active; },
    load: load,
    inject: inject,
    canOpen: canOpen,
    access: access,
    exportPdf: exportPdf,
    endpoint: ENDPOINT
  };
})();
