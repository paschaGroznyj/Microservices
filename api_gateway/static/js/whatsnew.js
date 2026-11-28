/**
 * whatsnew.js — интерактивный онбординг (для новых) + What's New (обновления).
 *
 * Механика "показать один раз":
 *   1. GET /api/whatsnew/pending -> { demo, updates: [...] }.
 *   2. Если demo=true — лениво грузим тур /api/onboarding/tour.{css,js}
 *      (отдаётся гейтвеем только тем, у кого demo ещё не пройдено, см.
 *      onboarding_gw.py) и проводим по живому интерфейсу.
 *      Тур завершён или пропущен -> POST /api/whatsnew/demo/seen.
 *      Тур не загрузился -> отметку не ставим, покажем при следующем входе.
 *   3. Далее — непросмотренные обновления.
 *      На каждое закрытие POST /api/whatsnew/updates/seen {update_id}.
 *      Тексты грузятся лениво по схеме 1+1: с pending приходят тексты текущего
 *      (последнего) и предыдущего обновления. Когда юзер уходит назад, сразу
 *      догружаем следующее «назад» (GET /api/whatsnew/updates/{id}/body),
 *      чтобы тап по «‹» всегда открывал уже готовый текст.
 *
 * Разметку инжектит скрипт (chat.html не раздуваем).
 * Стиль — общие переменные темы (whatsnew.css).
 */
(function () {
  "use strict";

  const API = {
    // lazy=1: текст приходит только у последнего и предпоследнего обновления,
    // остальные догружаются по одному при листании назад (updateBody).
    pending:    "/api/whatsnew/pending?lazy=1",
    updateBody: (id) => "/api/whatsnew/updates/" + encodeURIComponent(id) + "/body",
    demoSeen:   "/api/whatsnew/demo/seen",
    updateSeen: "/api/whatsnew/updates/seen",
    // Релизы с фичами и медиа: сплит на ПК / лента на мобиле (whatsnew-releases.js).
    history:    "/api/whatsnew/history",
  };
  const RELEASES_JS  = "/static/js/whatsnew-releases.js";
  // Интерактивный тур: не в /static, гейтвей отдаёт его только при demo=true.
  const TOUR_JS  = "/api/onboarding/tour.js";
  const TOUR_CSS = "/api/onboarding/tour.css";
  const RELEASES_CSS = "/static/css/whatsnew-releases.css";

  // ── Утилиты ──────────────────────────────────────────────────────────────
  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const k in attrs) {
        if (k === "class") el.className = attrs[k];
        else if (k === "html") el.innerHTML = attrs[k];
        else el.setAttribute(k, attrs[k]);
      }
    }
    (children || []).forEach((c) => {
      if (c == null) return;
      el.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return el;
  }

  function esc(s) {
    const d = document.createElement("div");
    d.textContent = s == null ? "" : String(s);
    return d.innerHTML;
  }

  // ── Мини-markdown для тела обновления ───────────────────────────
  // Поддержка подмножества, реально используемого в changelog:
  //   ## / ### заголовки, "- " списки, **bold**, *italic*, `code`, абзацы.
  // Весь текст экранируется через esc() ДО вставки инлайн-токенов,
  // поэтому в разметку попадают только разрешённые теги.
  function wnInline(s) {
    s = esc(s);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    return s;
  }

  function wnRenderMarkdown(md) {
    const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let inList = false;
    let para = [];
    const flushPara = () => {
      if (para.length) { out.push("<p>" + wnInline(para.join(" ")) + "</p>"); para = []; }
    };
    const closeList = () => { if (inList) { out.push("</ul>"); inList = false; } };
    for (const raw of lines) {
      const line = raw.replace(/\s+$/, "");
      if (!line.trim()) { flushPara(); closeList(); continue; }
      let m;
      if ((m = line.match(/^###\s+(.*)$/))) {
        flushPara(); closeList();
        out.push("<h4>" + wnInline(m[1]) + "</h4>");
      } else if ((m = line.match(/^##\s+(.*)$/))) {
        flushPara(); closeList();
        out.push("<h3>" + wnInline(m[1]) + "</h3>");
      } else if ((m = line.match(/^[-*]\s+(.*)$/))) {
        flushPara();
        if (!inList) { out.push("<ul>"); inList = true; }
        out.push("<li>" + wnInline(m[1]) + "</li>");
      } else {
        closeList();
        para.push(line.trim());
      }
    }
    flushPara(); closeList();
    return out.join("");
  }

  async function apiGet(url) {
    const res = await fetch(url, { method: "GET", headers: { "Accept": "application/json" }, credentials: "include" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    return res.json();
  }
  async function apiPost(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify(body || {}),
    });
    if (!res.ok) throw new Error("HTTP " + res.status);
    return res.json().catch(() => ({}));
  }

  // ── Оверлей ────────────────────────────────────────────────────────────────
  let overlayEl = null;
  function ensureOverlay() {
    if (overlayEl) return overlayEl;
    overlayEl = h("div", { class: "wn-overlay", id: "whatsnew-overlay",
      role: "dialog", "aria-modal": "true" }, []);
    document.body.appendChild(overlayEl);
    return overlayEl;
  }
  function openOverlay(cardEl) {
    const ov = ensureOverlay();
    ov.innerHTML = "";
    ov.appendChild(cardEl);
    requestAnimationFrame(() => ov.classList.add("active"));
  }
  function closeOverlay() {
    if (!overlayEl) return Promise.resolve();
    overlayEl.classList.add("closing");
    return new Promise((res) => {
      setTimeout(() => {
        overlayEl.classList.remove("active", "closing");
        overlayEl.innerHTML = "";
        res();
      }, 280);
    });
  }

  // Синхронизируем src героев/иконок с текущей темой (theme.js делает это на
  // toggle, но при первом рендере модалки нужно выставить руками).
  function syncThemeIcons(scope) {
    const theme = document.documentElement.getAttribute("data-theme") || "light";
    (scope || document).querySelectorAll(".js-theme-icon").forEach((node) => {
      const l = node.getAttribute("data-icon-light");
      const d = node.getAttribute("data-icon-dark");
      if (l && d) node.src = theme === "dark" ? d : l;
    });
  }

    // ── Модалка обновлений с навигацией по истории ──────────────────────────────
    function showUpdates(updates, onSeen, onSeenAll) {
      return new Promise((resolve) => {
        // Сортируем от старых к новым (устойчиво к порядку с бэка).
        const list = updates.slice().sort((a, b) => {
          const ta = a.created_at ? Date.parse(a.created_at) : 0;
          const tb = b.created_at ? Date.parse(b.created_at) : 0;
          if (ta !== tb) return ta - tb;
          return (a.id || 0) - (b.id || 0);
        });
        const total = list.length;
        let idx = total - 1;              // стартуем на самом свежем
        let prevIdx = idx;
        const seen = new Set();           // чтобы не слать seen повторно

        // Ленивые тексты: id -> body. has_body === false — текст не пришёл с pending.
        // Старый ответ без has_body считаем полным (обратная совместимость).
        const bodies = new Map();
        const inflight = new Map();       // id -> Promise, без дублей запросов
        list.forEach((u) => {
          if (u && u.has_body !== false) bodies.set(u.id, u.body || "");
        });

        function loadBody(i) {
          const u = list[i];
          if (!u) return Promise.resolve("");
          if (bodies.has(u.id)) return Promise.resolve(bodies.get(u.id));
          if (inflight.has(u.id)) return inflight.get(u.id);
          const pr = apiGet(API.updateBody(u.id))
            .then((d) => {
              const b = (d && typeof d.body === "string") ? d.body : "";
              bodies.set(u.id, b);
              return b;
            })
            .finally(() => { inflight.delete(u.id); });
          inflight.set(u.id, pr);
          return pr;
        }

        // Готовим одно обновление «назад» от текущего.
        function prefetchBefore(i) {
          if (i - 1 >= 0) loadBody(i - 1).catch(() => { /* догрузим при тапе */ });
        }

        function paintBody(md) {
          const htmlBody = wnRenderMarkdown(md || "");
          bodyEl.classList.remove("wn-update-body--loading");
          bodyEl.innerHTML = (window.DOMPurify ? window.DOMPurify.sanitize(htmlBody) : htmlBody);
          syncThemeIcons(scroll);
        }

        function paintSkeleton() {
          bodyEl.classList.add("wn-update-body--loading");
          bodyEl.innerHTML =
            '<div class="wn-skel" aria-hidden="true">' +
              '<span class="wn-skel-line" style="width:92%"></span>' +
              '<span class="wn-skel-line" style="width:78%"></span>' +
              '<span class="wn-skel-line" style="width:85%"></span>' +
              '<span class="wn-skel-line" style="width:60%"></span>' +
            '</div>';
        }

        function paintError(u) {
          bodyEl.classList.remove("wn-update-body--loading");
          bodyEl.innerHTML = "";
          const retry = h("button", { class: "wn-btn wn-btn-secondary wn-retry", type: "button" }, ["Повторить"]);
          retry.addEventListener("click", () => fillBody(u));
          bodyEl.appendChild(h("div", { class: "wn-load-error" }, [
            h("p", {}, ["Не удалось загрузить описание обновления."]),
            retry,
          ]));
        }

        function fillBody(u) {
          if (bodies.has(u.id)) { paintBody(bodies.get(u.id)); return; }
          paintSkeleton();
          loadBody(list.indexOf(u))
            .then((b) => { if (list[idx] === u) paintBody(b); })
            .catch(() => { if (list[idx] === u) paintError(u); });
        }

        const closeBtn = h("button", { class: "wn-close", type: "button", "aria-label": "Закрыть" }, []);
        closeBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none"><path d="M18 6L6 18M6 6l12 12" ' +
          'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

        const badge   = h("span", { class: "wn-badge" }, []);
        const dateEl  = h("span", { class: "wn-update-date" }, []);
        const topInfo = h("div", { class: "wn-update-head" }, [badge, dateEl]);

        const titleEl = h("h3", { class: "wn-title", style: "text-align:left;" }, []);
        const bodyEl  = h("div", { class: "wn-update-body" }, []);
        const scroll  = h("div", { class: "wn-scroll" }, [titleEl, bodyEl]);

        // Иконочные кнопки истории без текста: каскадный SVG-шеврон + анимированный барабан-счётчик и стек точек
        const prevBtn = h("button", {
          class: "wn-btn wn-btn-secondary wn-nav-btn wn-nav-prev",
          type: "button",
          "aria-label": "Предыдущее обновление",
          title: "Предыдущее обновление",
        }, []);
        const reelSlot = h("span", { class: "wn-count-reel", "aria-hidden": "true" }, [
          h("span", { class: "wn-count-digit" }, [String(idx)]),
        ]);
        const prevSvgWrap = h("span", { class: "wn-nav-icon-wrap", html:
          '<svg class="wn-nav-svg" viewBox="0 0 24 24" fill="none" aria-hidden="true">' +
            '<path class="wn-chev-echo" d="M17.5 7.5L13 12l4.5 4.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
            '<path class="wn-chev-main" d="M12.5 6.5L7 12l5.5 5.5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>' +
          '</svg>'
        }, []);
        prevBtn.appendChild(prevSvgWrap);
        prevBtn.appendChild(reelSlot);

        const dotsWrap = h("div", { class: "wn-nav-dots", "aria-hidden": "true" },
          list.map((_, i) => h("span", {
            class: "wn-nav-dot" + (i === idx ? " active" : ""),
            "data-idx": String(i),
          }, []))
        );

        const fwdBtn = h("button", {
          class: "wn-btn wn-btn-ghost wn-nav-btn wn-nav-next",
          type: "button",
          "aria-label": "Следующее обновление",
          title: "Следующее обновление",
          html:
            '<span class="wn-nav-icon-wrap">' +
              '<svg class="wn-nav-svg" viewBox="0 0 24 24" fill="none" aria-hidden="true">' +
                '<path class="wn-chev-echo" d="M6.5 7.5L11 12l-4.5 4.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
                '<path class="wn-chev-main" d="M11.5 6.5L17 12l-5.5 5.5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>' +
              '</svg>' +
            '</span>',
        }, []);

        const okBtn = h("button", { class: "wn-btn wn-btn-primary", type: "button" }, ["Понятно"]);

        function animateReel(newVal, dir) {
          const cur = reelSlot.querySelector(".wn-count-digit:last-child");
          if (!cur || cur.textContent === String(newVal)) {
            if (cur) cur.textContent = String(newVal);
            return;
          }
          const enterCls = dir < 0 ? "wn-digit-enter-down" : "wn-digit-enter-up";
          const exitCls  = dir < 0 ? "wn-digit-exit-down"  : "wn-digit-exit-up";
          cur.classList.remove("wn-digit-enter-up", "wn-digit-enter-down");
          cur.classList.add(exitCls);
          const next = h("span", { class: "wn-count-digit " + enterCls }, [String(newVal)]);
          reelSlot.appendChild(next);
          reelSlot.classList.remove("wn-reel-bump");
          void reelSlot.offsetWidth;
          reelSlot.classList.add("wn-reel-bump");
          setTimeout(() => {
            if (cur.parentNode === reelSlot) reelSlot.removeChild(cur);
          }, 280);
        }

        function markSeen(i) {
          const u = list[i];
          if (!u || seen.has(u.id)) return;
          seen.add(u.id);
          try { onSeen && onSeen(u); } catch (e) { /* не критично */ }
        }

        function markAllSeen() {
          const allIds = [];
          for (let i = 0; i < list.length; i++) {
            const u = list[i];
            if (!u || u.id == null) continue;
            allIds.push(u.id);
            seen.add(u.id);
          }
          if (onSeenAll && allIds.length) {
            try { onSeenAll(allIds); } catch (e) { /* не критично */ }
          } else {
            for (let i = 0; i < list.length; i++) markSeen(i);
          }
        }

        function render(dir) {
          const u = list[idx];
          const dateStr = u.created_at
            ? new Date(u.created_at).toLocaleDateString("ru-RU",
                { day: "numeric", month: "long", year: "numeric" })
            : "";

          badge.textContent = u.version
            ? (/^v/i.test(u.version) ? u.version : "v" + u.version)
            : "Обновление";
          dateEl.textContent = dateStr;
          dateEl.style.display = dateStr ? "" : "none";

          titleEl.textContent = u.title || "Что нового";
          fillBody(u);

          if (dir) {
            const animCls = dir < 0 ? "wn-scroll--anim-prev" : "wn-scroll--anim-next";
            scroll.classList.remove("wn-scroll--anim-prev", "wn-scroll--anim-next");
            void scroll.offsetWidth;
            scroll.classList.add(animCls);
          }

          // Навигация: idx==0 — самое старое, idx==total-1 — самое свежее.
          prevBtn.style.display = idx > 0 ? "" : "none";
          fwdBtn.style.display  = idx < total - 1 ? "" : "none";
          dotsWrap.style.display = total > 1 ? "" : "none";

          // Анимация барабана числа прошлых обновлений
          if (total > 1 && idx > 0) {
            reelSlot.style.display = "";
            animateReel(idx, dir || 0);
          } else {
            reelSlot.style.display = "none";
          }

          // Обновляем точки-индикаторы (компактное скользящее окно до 5 точек)
          const dotNodes = dotsWrap.querySelectorAll(".wn-nav-dot");
          const isNarrow = typeof window !== "undefined" && window.innerWidth <= 430;
          const maxVisible = isNarrow ? 4 : 5;
          let winStart = 0;
          let winEnd = total - 1;
          if (total > maxVisible) {
            const half = Math.floor(maxVisible / 2);
            winStart = Math.max(0, Math.min(idx - half, total - maxVisible));
            winEnd = winStart + maxVisible - 1;
          }
          dotNodes.forEach((dot, i) => {
            dot.classList.toggle("active", i === idx);
            dot.classList.toggle("passed", i > idx);
            const visible = i >= winStart && i <= winEnd;
            dot.style.display = visible ? "" : "none";
            const edge = total > maxVisible && ((i === winStart && winStart > 0) || (i === winEnd && winEnd < total - 1));
            dot.classList.toggle("far", edge);
          });

          prevIdx = idx;
          markSeen(idx);
          scroll.scrollTop = 0;
          syncThemeIcons(scroll);
          prefetchBefore(idx);
        }

        function done() {
          markAllSeen();
          closeOverlay().then(resolve);
        }

        prevBtn.addEventListener("click", () => {
          if (idx > 0) {
            prevBtn.classList.remove("wn-nav-pulse");
            void prevBtn.offsetWidth;
            prevBtn.classList.add("wn-nav-pulse");
            idx--;
            render(-1);
          }
        });
        fwdBtn.addEventListener("click", () => {
          if (idx < total - 1) {
            fwdBtn.classList.remove("wn-nav-pulse");
            void fwdBtn.offsetWidth;
            fwdBtn.classList.add("wn-nav-pulse");
            idx++;
            render(1);
          }
        });
        dotsWrap.addEventListener("click", (e) => {
          const t = e.target.closest(".wn-nav-dot");
          if (!t) return;
          const targetIdx = parseInt(t.getAttribute("data-idx"), 10);
          if (!Number.isNaN(targetIdx) && targetIdx !== idx && targetIdx >= 0 && targetIdx < total) {
            const dir = targetIdx < idx ? -1 : 1;
            idx = targetIdx;
            render(dir);
          }
        });
        okBtn.addEventListener("click", done);
        closeBtn.addEventListener("click", done);

        const card = h("div", { class: "wn-card wn-card-update" }, [
          h("div", { class: "wn-topbar" }, [topInfo, closeBtn]),
          h("div", { class: "wn-stage" }, [scroll]),
          h("div", { class: "wn-footer" }, [
            h("div", { class: "wn-footer-left" }, [prevBtn, dotsWrap, fwdBtn]),
            okBtn,
          ]),
        ]);

        render(0);
        openOverlay(card);
      });
    }


  // ── Оркестрация ────────────────────────────────────────────────────────────
  async function run() {
    let data;
    try { data = await apiGet(API.pending); }
    catch (e) { return; }   // не авторизован / сервис недоступен — молча выходим
    if (!data) return;

    if (data.demo) {
      let res = null;
      try { res = await (await loadTour()).start(); }
      catch (e) { console.warn("[whatsnew] tour:", e); }
      // res: "done" | "skip". null — тур не загрузился, отметку не ставим.
      if (res) { try { await apiPost(API.demoSeen, {}); } catch (e) { /* не критично */ } }
    }

    const updates = Array.isArray(data.updates) ? data.updates : [];
    if (!updates.length) return;
    const ids = updates.map((u) => u.id);
    // Новая модалка релизов. Если не загрузилась — старый слайдер.
    if (await openReleases({ mode: "pending", pendingIds: ids })) {
      apiPost(API.updateSeen, { update_ids: ids }).catch(() => {});
      return;
    }
    await showUpdates(
      updates,
      (upd) => {
        apiPost(API.updateSeen, { update_id: upd.id }).catch(() => {});
      },
      (allIds) => {
        apiPost(API.updateSeen, { update_ids: allIds }).catch(() => {});
      }
    );
  }

  // ── Интерактивный онбординг: модуль тянем только для новых ───────────────
  function loadTour() {
    if (window.OnboardingTour) return Promise.resolve(window.OnboardingTour);
    return new Promise((resolve, reject) => {
      const l = document.createElement("link");
      l.rel = "stylesheet"; l.href = TOUR_CSS;
      const sc = document.createElement("script");
      sc.src = TOUR_JS; sc.async = true;
      let n = 0;
      const ok = () => { if (++n === 2) window.OnboardingTour ? resolve(window.OnboardingTour) : reject(new Error("no module")); };
      l.onload = ok; sc.onload = ok;
      l.onerror = sc.onerror = () => reject(new Error("load tour"));
      document.head.append(l, sc);
    });
  }

  // ── Модалка релизов: грузим модуль лениво, только когда она нужна ──────────
  let releasesLoad = null;
  function loadReleases() {
    if (window.WhatsNewReleases) return Promise.resolve(window.WhatsNewReleases);
    if (releasesLoad) return releasesLoad;
    releasesLoad = new Promise((resolve, reject) => {
      if (!document.querySelector('link[href="' + RELEASES_CSS + '"]')) {
        const l = document.createElement("link");
        l.rel = "stylesheet"; l.href = RELEASES_CSS;
        document.head.appendChild(l);
      }
      const sc = document.createElement("script");
      sc.src = RELEASES_JS; sc.async = true;
      sc.onload = () => window.WhatsNewReleases ? resolve(window.WhatsNewReleases) : reject(new Error("no module"));
      sc.onerror = () => reject(new Error("load " + RELEASES_JS));
      document.head.appendChild(sc);
    }).catch((e) => { releasesLoad = null; throw e; });
    return releasesLoad;
  }

  // true — модалка показана и закрыта; false — нечего показать или не загрузилось.
  async function openReleases(opts) {
    try {
      const [mod, hist] = await Promise.all([loadReleases(), apiGet(API.history)]);
      const list = Array.isArray(hist && hist.updates) ? hist.updates : [];
      if (!list.length) return false;
      await mod.open(Object.assign({ updates: list }, opts));
      return true;
    } catch (e) {
      console.warn("[whatsnew] releases:", e);
      return false;
    }
  }

  // Кнопка «Обновления» в шапке профиля: вся история релизов.
  function bindHistoryButton() {
    const btn = document.getElementById("open-updates");
    if (!btn || btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", async () => {
      if (btn.getAttribute("aria-busy") === "true") return;
      btn.setAttribute("aria-busy", "true");
      try { await openReleases({ mode: "history" }); }
      finally { btn.removeAttribute("aria-busy"); }
    });
  }

  window.WhatsNew = Object.assign(window.WhatsNew || {}, {
    md: (s) => {
      const h = wnRenderMarkdown(s || "");
      return window.DOMPurify ? window.DOMPurify.sanitize(h) : h;
    },
    openHistory: () => openReleases({ mode: "history" }),
  });
  bindHistoryButton();
  document.addEventListener("DOMContentLoaded", bindHistoryButton);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", run);
  } else {
    run();
  }
})();
