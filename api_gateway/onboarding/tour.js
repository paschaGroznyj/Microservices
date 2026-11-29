/**
 * onboarding/tour.js — интерактивный онбординг по живому интерфейсу.
 *
 * Грузится лениво из whatsnew.js и только для новых пользователей
 * (гейтвей отдаёт /api/onboarding/tour.js при demo=true, см. onboarding_gw.py).
 *
 * Сценарий: поле ввода → «Привет» → новый чат в сайдбаре → действия под ответом
 * → медиа чата → строка памяти (.mm-sline) → футер поля (модель, инструменты, режим)
 * → все разделы навигации (открытый раздел без затемнения) → профиль → тело профиля.
 * Шаги ждут реальных действий пользователя: тур смотрит на DOM, а не на
 * внутренности app.js, поэтому работает в app и sigma одинаково.
 *
 * Перед первым шагом — экран приветствия: «Показать» запускает тур,
 * «Разберусь сам» завершает его как skip (отметка demo/seen ставится так же).
 *
 * API: window.OnboardingTour.start() → Promise<"done" | "skip">.
 */
(() => {
  'use strict';
  if (window.OnboardingTour) return;

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const app = () => window.__catchpmApp || null;
  const reduce = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
  const narrow = () => innerWidth <= 600;
  const PAD = 6, M = 12;

  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    if (r.right <= 4 || r.left >= innerWidth - 4 || r.bottom <= 4 || r.top >= innerHeight - 4) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && +cs.opacity > 0.05;
  };
  // Сайдбар виден? Если нет — ведём к кнопке, которая его открывает.
  const sidebarOpen = () => visible($('.sidebar .sb-nav')) && $('.sidebar').getBoundingClientRect().left > -8;
  const sidebarToggle = () => ['#sidebar-expand-btn', '#mobile-menu-toggle'].map(s => $(s)).find(visible) || null;
  const viaSidebar = (fn) => () => (sidebarOpen() ? fn() : sidebarToggle());

  const TAB_INFO = {
    agent:   ['Агент', 'диалоги с агентом. Сюда вернёмся в конце.'],
    skills:  ['Скиллы', 'готовые инструкции под типовые задачи. Выбранные скиллы агент применяет сам.'],
    plugins: ['Плагины', 'подключаемые сервисы и инструменты, которыми пользуется агент.'],
    group:   ['Общий чат', 'комната, где можно переписываться с другими пользователями.'],
    arxiv:   ['Статьи', 'поиск и разбор научных статей.'],
  };
  const tabName = (t, el) => (TAB_INFO[t] || [])[0] || (el?.textContent || t).trim();

  // ── шаги ─────────────────────────────────────────────────────────────────
  // target(): элемент для окна; until(): шаг выполнен; mode: click | next
  const ctx = { chatId: null, tabs: [], seen: new Set(), lastTab: null };

  const STEPS = [
    {
      id: 'input',
      title: 'Начнём с вопроса',
      text: 'Напишите агенту «Привет» и отправьте запрос. Каждый разговор живёт в отдельном чате.',
      hint: 'Отправьте сообщение',
      chip: 'Вставить «Привет»',
      mode: 'click',
      enter() {
        // тур стартует на стартовом экране; если открыт чат — уходим в новый
        if (!$('.start-input-box')) $('#new-chat-btn')?.click();
      },
      target: () => $('.start-input-box'),
      chipAction() {
        const f = $('.start-input-box #message-input');
        if (!f) return;
        f.focus();
        f.textContent = 'Привет';
        const sel = getSelection(); const r = document.createRange();
        r.selectNodeContents(f); r.collapse(false); sel.removeAllRanges(); sel.addRange(r);
        f.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: 'Привет' }));
      },
      until() {
        if ($('.chat-start-screen')) return false;
        if (!$('.chat-messages .user-message-wrapper')) return false;
        ctx.chatId = app()?.currentChat != null ? String(app().currentChat)
          : ($('#chat-list .chat-item.active')?.dataset.chatId || null);
        return true;
      },
    },
    {
      id: 'chat',
      title: 'Чат появился в списке',
      text: () => sidebarOpen()
        ? 'Новый разговор сохранился в сайдбаре. Откройте его: так возвращаются к любому чату. Через меню\u00a0⋮ у\u00a0чата его можно переименовать, добавить в избранное или удалить.'
        : 'Новый разговор сохранился в списке чатов. Откройте меню, чтобы его увидеть.',
      hint: () => (sidebarOpen() ? 'Нажмите на чат' : 'Откройте меню'),
      mode: 'click',
      target: viaSidebar(() => (ctx.chatId && $(`#chat-list .chat-item[data-chat-id="${CSS.escape(ctx.chatId)}"]`))
        || $('#chat-list .chat-item.active') || $('#chat-list .chat-item')),
      clickDone: (el) => el.closest('.chat-item') && !el.closest('.chat-item-menu-btn'),
      pops: ['.chat-item-dropdown'],
    },
    {
      id: 'actions',
      title: () => (actionsReady() ? 'Ответ готов' : 'Агент отвечает'),
      text: () => (actionsReady()
        ? 'Под каждым ответом есть кнопки: скопировать текст, оценить ответ и создать ветку. Ветка — новый чат от этого ответа с тем же контекстом: на одной базе можно решать несколько задач параллельно. У ответов с инструментами здесь же расход токенов за ход.'
        : 'Ход рассуждений и шаги агента видны прямо в ответе. Подождите пару секунд.'),
      hint: () => (actionsReady() ? '' : 'Ждём ответ'),
      mode: () => (actionsReady() ? 'next' : 'wait'),
      soft: true,
      // быстрый ответ: не дёргаем окно chat-messages → message-actions сразу,
      // ответ должен «устояться» и фаза ожидания показаться не меньше WAIT_MIN
      enter() { ctx.ready = rawReady(); ctx.rawAt = 0; ctx.waitAt = ctx.ready ? 0 : performance.now(); },
      tick() {
        if (ctx.ready) return false;
        const now = performance.now();
        if (!rawReady()) { ctx.rawAt = 0; return false; }
        if (!ctx.rawAt) ctx.rawAt = now;
        if (now - ctx.rawAt < READY_HOLD || now - ctx.waitAt < WAIT_MIN) return false;
        ctx.ready = true;
        S.root.classList.add('is-moving');
        clearTimeout(S.mt); S.mt = setTimeout(() => S && S.root.classList.remove('is-moving'), 360);
        return true;
      },
      target: () => (actionsReady() ? lastActions() : null) || lastBot() || $('.chat-messages'),
      rect: (el) => (el.classList.contains('message-actions') ? unionRect(el) : el.getBoundingClientRect()),
    },
    {
      id: 'media',
      title: 'Медиа и файлы',
      text: 'Здесь хранятся все файлы чата: то, что прикрепили вы, и то, что собрал агент. Картинки, документы и ссылки на одной панели.',
      mode: 'next',
      skipIf: () => !visible($('#att-open-btn')),
      target: () => $('#att-open-btn'),
      pops: ['.att-panel'],
    },
    {
      id: 'sline',
      title: 'Память чата',
      text: 'Журнал, Саммари, Контекст и Шаги показывают, что агент помнит в этом чате и сколько контекста занято. Нажмите на пункт, чтобы раскрыть подробности.',
      mode: 'next',
      target: () => $('.mm-sline'),
      pops: ['.mm-card5'],
    },
    {
      id: 'footer',
      title: 'Модель и инструменты',
      text: 'Внизу поля выбирают модель и инструменты агента. Переключатель «Агент / Модель»: для простых вопросов хватит модели, она отвечает быстрее и без инструментов.',
      mode: 'next',
      target: () => $('#chat-input-box') || $('.chat-input-footer:not(.ed-ai-footer)'),
      pops: ['.tools-panel', '.mp-panel'],
    },
    {
      id: 'modes',
      title: () => (ctx.lastTab ? tabName(ctx.lastTab) : 'Разделы приложения'),
      text: modesText,
      hint: () => {
        const n = nextTab();
        if (!n) return '';
        return sidebarOpen() ? `Откройте «${tabName(n)}»` : 'Откройте меню';
      },
      mode: () => (nextTab() ? 'click' : 'next'),
      soft: true,
      peek: () => !!ctx.lastTab,
      enter() {
        ctx.tabs = $$('.sb-nav .nav-item[data-tab]').map(n => n.dataset.tab).filter(t => t !== 'agent' && t !== 'graph');
        ctx.seen = new Set(); ctx.lastTab = null;
      },
      tick() {
        const t = $('.sb-nav .nav-item.active')?.dataset.tab;
        if (t && t !== 'agent' && ctx.tabs.includes(t) && !ctx.seen.has(t)) { ctx.seen.add(t); ctx.lastTab = t; return true; }
        return false;
      },
      target: viaSidebar(() => { const n = nextTab(); return n ? $(`.sb-nav .nav-item[data-tab="${n}"]`) : $('.sb-nav'); }),
    },
    {
      id: 'profile',
      title: 'Ваш профиль',
      text: () => (sidebarOpen() ? 'Остался профиль. Нажмите на своё имя внизу сайдбара.' : 'Остался профиль. Откройте меню, он внизу.'),
      hint: () => (sidebarOpen() ? 'Нажмите на профиль' : 'Откройте меню'),
      mode: 'click',
      target: viaSidebar(() => $('.profile-section #profile-btn') || $('.profile-section')),
      until: () => $('#profile-overlay')?.classList.contains('active'),
    },
    {
      id: 'body',
      title: 'Всё под рукой',
      text: 'Здесь ваш уровень, лимиты и настройки. В «Telegram-чаты» и «MAX-чаты» подключаются ваши чаты в мессенджерах, и агент отвечает там. Сколько чатов можно привязать, зависит от вашего уровня.',
      mode: 'next',
      last: true,
      enter() {
        // блок мессенджеров ниже уровня: подкручиваем, чтобы он попал в кадр
        setTimeout(() => $('#max-chats-section')?.scrollIntoView({ block: 'nearest', behavior: reduce() ? 'auto' : 'smooth' }), 350);
      },
      target: () => $('#profile-overlay.active .profile-body'),
    },
  ];

  function lastBot() {
    const m = $$('.chat-messages .bot-message-wrapper, .chat-messages .message.bot, .chat-messages .bot-message');
    return m[m.length - 1] || null;
  }
  function lastActions() {
    const a = $$('.chat-messages .message-actions').filter(visible);
    return a[a.length - 1] || null;
  }
  const READY_HOLD = 450, WAIT_MIN = 1200;   // мс: ответ стабилен / минимум фазы «Агент отвечает»
  function rawReady() {
    const a = app();
    return !!lastActions() && (!a || a._runState === undefined || a._runState === 'idle');
  }
  function actionsReady() { return !!ctx.ready && !!lastActions(); }
  function nextTab() { return ctx.tabs.find(t => !ctx.seen.has(t)) || null; }
  // открытые по шагу меню/панели: окно расширяется на них, чтобы раскрытое не уходило под затемнение
  function openPops(st) {
    return (st.pops || []).flatMap(sel => $$(sel)).filter(p => visible(p) && !S.ui.root.contains(p));
  }
  function closePops(st) {
    if (!st || !openPops(st).length) return;
    S.closing = true;
    try {
      const att = $('#att-open-btn.is-on');
      if (att && $('.att-panel')) att.click();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    } catch (_) {}
    S.closing = false;
  }
  function joinRects(rs) {
    const l = Math.min(...rs.map(r => r.left)), t = Math.min(...rs.map(r => r.top));
    const r = Math.max(...rs.map(r => r.right)), b = Math.max(...rs.map(r => r.bottom));
    return { left: l, top: t, right: r, bottom: b, width: r - l, height: b - t };
  }
  function unionRect(el) {
    const rs = [...el.children].filter(visible).map(c => c.getBoundingClientRect());
    if (!rs.length) return el.getBoundingClientRect();
    const l = Math.min(...rs.map(r => r.left)), t = Math.min(...rs.map(r => r.top));
    const r = Math.max(...rs.map(r => r.right)), b = Math.max(...rs.map(r => r.bottom));
    return { left: l, top: t, right: r, bottom: b, width: r - l, height: b - t };
  }
  function modesText() {
    if (ctx.lastTab) {
      const [n, d] = TAB_INFO[ctx.lastTab] || [tabName(ctx.lastTab), ''];
      const rest = ctx.tabs.filter(t => !ctx.seen.has(t));
      return `${n}: ${d}` + (rest.length ? ` Дальше: «${tabName(rest[0])}».` : ' Все разделы пройдены, нажмите «Далее».');
    }
    return `Пройдите по разделам слева: ${ctx.tabs.map(t => tabName(t)).join(', ')}. Начните с «${tabName(ctx.tabs[0])}».`;
  }

  // ── слой ─────────────────────────────────────────────────────────────────
  let S = null;

  function build() {
    const root = document.createElement('div');
    root.className = 'obt-root';
    root.innerHTML = `
      <div class="obt-hole" aria-hidden="true"><div class="obt-ring"></div></div>
      <div class="obt-bl" data-b="t"></div><div class="obt-bl" data-b="r"></div>
      <div class="obt-bl" data-b="b"></div><div class="obt-bl" data-b="l"></div>
      <section class="obt-pop" role="dialog" aria-modal="false" aria-labelledby="obt-title">
        <div class="obt-top"><div class="obt-track" aria-hidden="true"></div><span class="obt-count"></span></div>
        <h3 class="obt-title" id="obt-title"></h3>
        <p class="obt-text" aria-live="polite"></p>
        <button type="button" class="obt-chip" hidden></button>
        <div class="obt-foot">
          <button type="button" class="obt-skip">Пропустить</button>
          <span class="obt-hint" hidden><i></i><span></span></span>
          <button type="button" class="obt-next" hidden>Далее</button>
        </div>
      </section>`;
    document.body.append(root);
    document.documentElement.classList.add('obt-active');
    const q = (s) => root.querySelector(s);
    return {
      root, hole: q('.obt-hole'), pop: q('.obt-pop'), bl: [...root.querySelectorAll('.obt-bl')],
      track: q('.obt-track'), count: q('.obt-count'), title: q('.obt-title'), text: q('.obt-text'),
      chip: q('.obt-chip'), skip: q('.obt-skip'), hint: q('.obt-hint'), hintT: q('.obt-hint span'), next: q('.obt-next'),
    };
  }

  function drawTrack(i) {
    const n = STEPS.length, W = Math.max(80, Math.round(S.ui.track.clientWidth) || 200), H = 14, y = H / 2;
    S.trackW = W; S.trackI = i;
    const x = (k) => 4 + k * (W - 8) / (n - 1);
    let s = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">`;
    s += `<line class="tl" x1="${x(0)}" y1="${y}" x2="${x(n - 1)}" y2="${y}"/>`;
    if (i > 0) s += `<line class="tlf" x1="${x(0)}" y1="${y}" x2="${x(i)}" y2="${y}"/>`;
    for (let k = 0; k < n; k++) {
      if (k === i) s += `<circle class="r" cx="${x(k)}" cy="${y}" r="6"/><circle class="n c" cx="${x(k)}" cy="${y}" r="3.5"/>`;
      else s += `<circle class="n${k < i ? ' d' : ''}" cx="${x(k)}" cy="${y}" r="${k < i ? 2.5 : 3}"/>`;
    }
    S.ui.track.innerHTML = s + '</svg>';
    S.ui.count.textContent = `${i + 1} из ${n}`;
  }

  const val = (v) => (typeof v === 'function' ? v() : v);

  function paintCard() {
    const st = STEPS[S.i], ui = S.ui;
    const title = val(st.title), text = val(st.text), hint = val(st.hint) || '', mode = val(st.mode);
    if (ui.title.textContent !== title) ui.title.textContent = title;
    if (ui.text.textContent !== text) ui.text.textContent = text;
    ui.chip.hidden = !(st.chip && mode === 'click');
    if (st.chip) ui.chip.textContent = st.chip;
    ui.hint.hidden = !(hint && mode !== 'next');
    ui.hintT.textContent = hint;
    const showNext = mode === 'next';
    if (ui.next.hidden === showNext) {
      ui.next.hidden = !showNext;
      if (showNext) setTimeout(() => ui.next.focus({ preventScroll: true }), 30);
    }
    ui.next.textContent = st.last ? 'Готово' : 'Далее';
    ui.skip.hidden = !!st.last;
    S.root.classList.toggle('is-click', mode === 'click');
    S.root.classList.toggle('is-soft', !!st.soft);
    S.root.classList.toggle('is-peek', !!val(st.peek));
  }

  function place(rect) {
    const ui = S.ui, vw = innerWidth, vh = innerHeight;
    // окно + блокеры вокруг него
    let h;
    if (rect) {
      h = { x: Math.max(4, rect.left - PAD), y: Math.max(4, rect.top - PAD) };
      h.w = Math.min(vw - 4, rect.right + PAD) - h.x; h.h = Math.min(vh - 4, rect.bottom + PAD) - h.y;
    } else h = { x: vw / 2, y: vh / 2, w: 0, h: 0 };
    Object.assign(ui.hole.style, { left: h.x + 'px', top: h.y + 'px', width: h.w + 'px', height: h.h + 'px' });
    S.root.classList.toggle('no-target', !rect);
    const [bt, br, bb, bl] = ui.bl;
    Object.assign(bt.style, { left: 0, top: 0, width: vw + 'px', height: h.y + 'px' });
    Object.assign(bb.style, { left: 0, top: h.y + h.h + 'px', width: vw + 'px', height: Math.max(0, vh - h.y - h.h) + 'px' });
    Object.assign(bl.style, { left: 0, top: h.y + 'px', width: h.x + 'px', height: h.h + 'px' });
    Object.assign(br.style, { left: h.x + h.w + 'px', top: h.y + 'px', width: Math.max(0, vw - h.x - h.w) + 'px', height: h.h + 'px' });

    // карточка
    const pop = ui.pop;
    if (narrow()) {
      pop.classList.add('is-sheet');
      // На мобильном раскрытая панель живого интерфейса должна иметь одного
      // владельца экрана. Если карточка тура то сжимается, то разворачивается
      // по результату собственного пересечения с панелью, получается цикл:
      // open → full card → overlap → compact card → no overlap → full card.
      // Фиксируем компактный режим на всё время жизни popup.
      const hasPopup = S.root.classList.contains('has-pop');
      S.root.classList.toggle('pop-over', hasPopup);
      pop.style.width = (vw - 2 * M) + 'px';
      const ph = pop.offsetHeight;
      const below = !rect || (rect.top + rect.bottom) / 2 < vh / 2;
      let top = below ? vh - ph - M : M;
      // не закрывать цель: если пересеклись, ставим с другой стороны
      const ov = (t) => Math.max(0, Math.min(t + ph, h.y + h.h) - Math.max(t, h.y));
      if (rect && ov(top) > 0 && !hasPopup) {
        const alt = below ? M : vh - ph - M;
        if (ov(alt) < ov(top)) top = alt;
      }
      pop.style.left = M + 'px'; pop.style.top = top + 'px';
      return;
    }
    S.root.classList.remove('pop-over');
    pop.classList.remove('is-sheet'); pop.style.width = '';
    const pw = pop.offsetWidth, ph = pop.offsetHeight, G = 16;
    let x, y;
    if (!rect) { x = (vw - pw) / 2; y = (vh - ph) / 2; }
    else {
      const fits = {
        right: h.x + h.w + G + pw <= vw - M,
        left: h.x - G - pw >= M,
        bottom: h.y + h.h + G + ph <= vh - M,
        top: h.y - G - ph >= M,
      };
      // слева (сайдбар) — справа от цели; иначе под целью, чтобы не закрывать текст над ней
      const order = h.x + h.w / 2 < vw * 0.35 ? ['right', 'bottom', 'top', 'left'] : ['bottom', 'top', 'right', 'left'];
      const side = order.find(s => fits[s]);
      const cx = h.w > pw * 1.4 ? h.x : h.x + h.w / 2 - pw / 2;
      if (side === 'right') { x = h.x + h.w + G; y = Math.min(Math.max(h.y, M), vh - ph - M); }
      else if (side === 'left') { x = h.x - G - pw; y = Math.min(Math.max(h.y, M), vh - ph - M); }
      else if (side === 'bottom') { y = h.y + h.h + G; x = cx; }
      else if (side === 'top') { y = h.y - G - ph; x = cx; }
      else { x = vw - pw - M; y = vh - ph - M; }   // цель на весь экран: угол
      if (side === 'right' && !(h.y + 4 < vh / 2)) y = Math.min(Math.max(h.y + h.h - ph, M), vh - ph - M);
    }
    x = Math.min(Math.max(x, M), vw - pw - M); y = Math.min(Math.max(y, M), vh - ph - M);
    pop.style.left = Math.round(x) + 'px'; pop.style.top = Math.round(y) + 'px';
  }

  function frame() {
    if (!S) return;
    const st = STEPS[S.i];
    const now = performance.now();
    if (now - S.lastTick > 140) {
      S.lastTick = now;
      if (st.tick && st.tick()) S.dirty = true;
      if (!S.leaving && st.until && st.until()) {
        S.leaving = true;
        paintCard();
        setTimeout(() => go(S && S.i + 1), st.leaveDelay || 200);
      }
      paintCard();
    }
    const el = st.target();
    if (el !== S.el) {
      S.el?.classList.remove('obt-lit');
      S.el = el; el?.classList.add('obt-lit');
      if (el) el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    }
    let r = el && visible(el) ? (st.rect ? st.rect(el) : el.getBoundingClientRect()) : null;
    const pops = r ? openPops(st) : [];
    if (pops.length) r = joinRects([r, ...pops.map(p => p.getBoundingClientRect())]);
    S.root.classList.toggle('has-pop', pops.length > 0);
    const key = r ? `${r.left|0},${r.top|0},${r.width|0},${r.height|0}` : '-';
    const k2 = key + '|' + pops.length + '|' + innerWidth + 'x' + innerHeight + '|' + S.ui.pop.offsetHeight;
    if (k2 !== S.key) {
      S.key = k2; place(r);
      if (Math.round(S.ui.track.clientWidth) !== S.trackW) drawTrack(S.i);
    }
    S.raf = requestAnimationFrame(frame);
  }

  function go(i) {
    if (!S || i == null) return;
    if (i >= STEPS.length) return finish('done');
    closePops(STEPS[S.i]);
    S.i = i; S.leaving = false; S.el?.classList.remove('obt-lit'); S.el = null; S.key = '';
    const st = STEPS[i];
    try { if (st.skipIf?.()) return go(i + 1); } catch (_) {}
    try { st.enter?.(); } catch (e) { console.warn('[tour] enter', st.id, e); }
    S.root.dataset.step = st.id;
    drawTrack(i);
    S.root.classList.add('is-moving');
    clearTimeout(S.mt); S.mt = setTimeout(() => S && S.root.classList.remove('is-moving'), 360);
    paintCard();
  }

  // клик по цели для шагов, которые завершаются самим кликом (chat)
  function onClick(e) {
    if (!S) return;
    const st = STEPS[S.i];
    if (st.clickDone && sidebarOpen() && S.el && S.el.contains(e.target) && st.clickDone(e.target) && !S.leaving) {
      S.leaving = true;
      setTimeout(() => go(S && S.i + 1), 250);
    }
  }
  function onBlocked(e) {
    e.preventDefault(); e.stopPropagation();
    // открыто меню/панель шага: клик мимо закрывает раскрытое, а не трясёт карточку
    if (S.root.classList.contains('has-pop')) { if (e.type === 'click') closePops(STEPS[S.i]); return; }
    const p = S.ui.pop; p.classList.remove('is-nudge'); void p.offsetWidth; p.classList.add('is-nudge');
  }
  function onKey(e) {
    if (e.key === 'Escape' && S && !S.closing && !STEPS[S.i].last && !$('#profile-overlay.active')) { e.preventDefault(); finish('skip'); }
  }

  function finish(res) {
    if (!S) return;
    const s = S; S = null;
    cancelAnimationFrame(s.raf);
    s.el?.classList.remove('obt-lit');
    document.removeEventListener('click', onClick, true);
    document.removeEventListener('keydown', onKey, true);
    removeEventListener('resize', s.onResize);
    s.root.classList.remove('is-ready');
    document.documentElement.classList.remove('obt-active');
    setTimeout(() => s.root.remove(), reduce() ? 0 : 220);
    if (res === 'done') {
      $('#profile-overlay')?.classList.remove('active');
      try { app()?.switchTab?.('agent'); } catch (_) {}
      if (ctx.chatId && app()?.currentChat == null) { try { app()?.openChat?.(ctx.chatId); } catch (_) {} }
    }
    s.resolve(res);
  }

  // приложение дорисовало стартовый экран или открытый чат
  async function whenReady() {
    const t0 = performance.now();
    while (performance.now() - t0 < 8000) {
      if ($('.start-input-box') || $('.chat-messages:not(.hidden)')) return;
      await new Promise(r => setTimeout(r, 100));
    }
  }

  // Экран приветствия перед туром: пользователь сам решает, проходить ли его.
  function welcome(onGo) {
    const name = ($('.profile-name')?.textContent || '').trim().split(/\s+/)[0];
    const dark = document.documentElement.dataset.theme === 'dark';
    const w = document.createElement('div');
    w.className = 'obt-welcome';
    w.innerHTML = `
      <section class="obt-wcard" role="dialog" aria-modal="true" aria-labelledby="obt-wtitle">
        <img class="obt-wicon" src="/static/img/${dark ? 'sage_white' : 'sage_black'}.png" alt="">
        <h3 class="obt-wtitle" id="obt-wtitle"></h3>
        <p class="obt-wtext">AuGent — рабочее пространство с ИИ-агентом: он ищет, анализирует, пишет код и собирает файлы по вашим задачам.</p>
        <p class="obt-wtext obt-wsub">Покажу, как всё устроено. Это займёт около минуты.</p>
        <div class="obt-wfoot">
          <button type="button" class="obt-wskip">Разберусь сам</button>
          <button type="button" class="obt-next obt-wgo">Показать</button>
        </div>
      </section>`;
    w.querySelector('.obt-wtitle').textContent = name ? `Привет, ${name}` : 'Добро пожаловать';
    S.root.append(w);
    S.root.classList.add('is-welcome');
    S.welcome = w;
    requestAnimationFrame(() => w.classList.add('is-on'));
    const close = (cb) => {
      if (!S || S.welcome !== w) return;
      S.welcome = null; S.root.classList.remove('is-welcome');
      w.classList.remove('is-on');
      setTimeout(() => w.remove(), reduce() ? 0 : 200);
      cb();
    };
    w.querySelector('.obt-wgo').addEventListener('click', () => close(onGo));
    w.querySelector('.obt-wskip').addEventListener('click', () => close(() => finish('skip')));
    setTimeout(() => w.querySelector('.obt-wgo')?.focus({ preventScroll: true, focusVisible: false }), 60);
  }

  async function start() {
    if (S) return S.promise;
    await whenReady();
    if (S) return S.promise;
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    const ui = build();
    S = { ui, root: ui.root, i: 0, el: null, key: '', lastTick: 0, resolve, promise, onResize: () => { if (S) S.key = ''; } };
    ui.bl.forEach(b => ['pointerdown', 'click', 'wheel', 'touchstart'].forEach(ev => b.addEventListener(ev, onBlocked, { passive: false })));
    ui.skip.addEventListener('click', () => finish('skip'));
    ui.next.addEventListener('click', () => { if (S && !S.leaving) go(S.i + 1); });
    ui.chip.addEventListener('click', () => STEPS[S.i].chipAction?.());
    document.addEventListener('click', onClick, true);
    document.addEventListener('keydown', onKey, true);
    addEventListener('resize', S.onResize);
    welcome(() => {
      go(0);
      requestAnimationFrame(() => { if (!S) return; S.root.classList.add('is-on'); S.root.classList.add('is-ready'); frame(); });
    });
    return promise;
  }

  window.OnboardingTour = { start, steps: STEPS.map(s => s.id) };
})();
