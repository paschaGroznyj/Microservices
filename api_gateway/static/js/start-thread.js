/* Стартовый экран: сквозная линия «приветствие → поле ввода → Недавние».
   Рисуется одним SVG поверх .start-body (aria-hidden), координаты берутся из реальных
   размеров элементов, ResizeObserver перекладывает линию при любом изменении.

   - Чатов нет: от узла приветствия вниз и изгибом R в левую рамку поля, там текущий узел.
   - Чаты есть: прямой ствол на OFF px левее поля; на уровне первой строки поля — текущий
     узел (акцент, кольцо) и ребро в рамку поля; ниже бледный хвост через узлы чатов.
   - Узкий экран (NARROW): узла приветствия нет. Чаты есть — узел на нижней рамке поля
     и хвост по списку; чатов нет — линии нет.
   - Загрузка: линия один раз прорисовывается сверху вниз; reduced-motion — сразу готовый кадр.
   - Отправка: prepareDrop() до смены экрана, возвращённую функцию вызвать с id нового чата —
     узел дугой летит в аватар этого чата в сайдбаре (если сайдбар виден).

   «Недавние» — три верхних чата сайдбара (избранные и обычные) по времени последнего
   сообщения, пустые («Новый чат») пропускаются. Клик = клик по строке сайдбара. */
(() => {
  'use strict';

  const NS = 'http://www.w3.org/2000/svg';
  const OFF = 20;      // ствол левее левой рамки поля
  const R = 12;        // радиус изгиба в поле
  const NARROW = '(max-width: 768px)';   // как мобильный override стартового экрана в chat.css
  const MAX = 3;
  const reduce = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

  let st = null;   // { root, svg, ro, n, leaving }

  const el = (tag, cls, attrs) => {
    const n = document.createElementNS(NS, tag);
    if (cls) n.setAttribute('class', cls);
    if (attrs) for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  };
  const visible = (n) => !!n && n.getClientRects().length > 0;

  /* ── «Недавние» из сайдбара ── */
  function recentRows() {
    const rows = document.querySelectorAll(
      '#chat-favorites-list .chat-item[data-chat-id], #chat-list .chat-item[data-chat-id]');
    const seen = new Set();
    const out = [];
    for (const r of rows) {
      const id = r.dataset.chatId;
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const title = (r.querySelector('.chat-line--title')?.textContent || '').trim();
      if (!title || title === 'Новый чат') continue;
      const t = r.querySelector('time.chat-time');
      out.push({
        id,
        title,
        time: (t?.textContent || '').trim(),
        ts: Date.parse(t?.getAttribute('datetime') || '') || 0,
      });
    }
    return out.sort((a, b) => b.ts - a.ts).slice(0, MAX);
  }

  function renderRecent(root, items) {
    let nav = root.querySelector('.sbt-recent');
    if (!items.length) { nav?.remove(); return; }
    const key = items.map(i => `${i.id}\u0001${i.title}\u0001${i.time}`).join('\u0002');
    if (nav && nav.dataset.key === key) return;
    if (!nav) {
      nav = document.createElement('nav');
      nav.className = 'sbt-recent';
      nav.setAttribute('aria-label', 'Недавние чаты');
      nav.addEventListener('click', (e) => {
        const b = e.target.closest('.sbt-item');
        if (!b) return;
        document.querySelector(
          `.chat-item[data-chat-id="${CSS.escape(b.dataset.chatId)}"]`)?.click();
      });
      root.append(nav);
    }
    nav.dataset.key = key;
    const label = document.createElement('div');
    label.className = 'sbt-recent__label';
    label.textContent = 'Недавние';
    const btns = items.map((c) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'sbt-item';
      b.dataset.chatId = c.id;
      const t = document.createElement('span');
      t.className = 'sbt-item__t';
      t.textContent = c.title;
      b.append(t);
      if (c.time) {
        const m = document.createElement('span');
        m.className = 'sbt-item__m';
        m.textContent = c.time;
        b.append(m);
      }
      b.setAttribute('aria-label', c.time ? `${c.title}, ${c.time}` : c.title);
      return b;
    });
    nav.replaceChildren(label, ...btns);
  }

  /* ── Геометрия и SVG ── */
  function firstLineY(field, r) {
    const q = field.getBoundingClientRect();
    const cs = getComputedStyle(field);
    let lh = parseFloat(cs.lineHeight);
    if (!isFinite(lh)) lh = parseFloat(cs.fontSize) * 1.45;
    return q.top - r.top + (parseFloat(cs.paddingTop) || 0) + lh / 2;
  }

  function layout() {
    const { root, svg } = st;
    const box = root.querySelector('.start-input-box');
    svg.replaceChildren();
    if (!box) return [];
    const r = root.getBoundingClientRect();
    const b = box.getBoundingClientRect();
    const narrow = matchMedia(NARROW).matches;
    const greet = root.querySelector('.start-greeting');
    const items = [...root.querySelectorAll('.sbt-item')].filter(visible);

    const bx = b.left - r.left;
    const by = b.bottom - r.top;
    const field = box.querySelector('.start-input-field');
    const yIn = field ? Math.min(firstLineY(field, r), b.top - r.top + b.height / 2)
                      : b.top - r.top + Math.min(28, b.height / 2);
    let gy = null;
    if (greet && !narrow) {
      const g = greet.getBoundingClientRect();
      gy = g.top - r.top + g.height / 2;
    }
    const ys = items.map((i) => {
      const q = i.getBoundingClientRect();
      return q.top - r.top + q.height / 2;
    });

    const parts = [];
    const line = (d, cls, at, dur, tail) => {
      const p = el('path', 'sbt-line' + (cls ? ' ' + cls : ''), { d });
      svg.append(p);
      parts.push({ n: p, line: true, at, dur, tail });
    };
    const dot = (cx, cy, rad, cls, at, tail, extra) => {
      const c = el('circle', cls, Object.assign({ cx, cy, r: rad }, extra || {}));
      svg.append(c);
      parts.push({ n: c, at, tail });
    };
    const now = (cx, cy, at) => {
      dot(cx, cy, 8, 'sbt-ring', at, false, { pathLength: 48 });
      dot(cx, cy, 4.5, 'sbt-node sbt-node--now', at, false);
    };
    const itemDots = (x, y0, t0, dur) => {
      const span = Math.max(1, ys[ys.length - 1] - y0);
      ys.forEach((y, i) => dot(x, y, 3, 'sbt-node sbt-node--item',
        t0 + dur * (y - y0) / span - 40, true, { 'data-i': i }));
    };

    if (narrow) {
      if (!ys.length) return parts;
      const x = bx + OFF;
      line(`M${x} ${by}V${ys[ys.length - 1]}`, 'sbt-line--past', 0, 380, true);
      itemDots(x, by, 0, 380);
      now(x, by, 0);
      return parts;
    }

    const x = bx - OFF;
    if (ys.length) {
      const t1 = gy != null ? 420 : 0;
      if (gy != null) line(`M${x} ${gy}V${yIn}`, '', 0, 420, false);
      line(`M${x} ${yIn}H${bx}`, 'sbt-stub', t1, 200, false);
      line(`M${x} ${yIn}V${ys[ys.length - 1]}`, 'sbt-line--past', t1, 380, true);
      if (gy != null) dot(x, gy, 4, 'sbt-node sbt-node--start', 0, false);
      itemDots(x, yIn, t1, 380);
      now(x, yIn, t1);
    } else if (gy != null) {
      // изгиб в поле: узел «вы здесь» на горизонтали перед рамкой, кольцо её не касается
      const xe = bx - OFF - 8, xn = bx - 12;
      line(`M${xe} ${gy}V${yIn - R}Q${xe} ${yIn} ${xe + R} ${yIn}H${bx}`, '', 0, 560, false);
      dot(xe, gy, 4, 'sbt-node sbt-node--start', 0, false);
      now(xn, yIn, 480);
    }
    return parts;
  }

  function drawIn(parts, onlyTail) {
    if (reduce()) return;
    const list = onlyTail ? parts.filter(p => p.tail) : parts;
    if (!list.length) return;
    const shift = onlyTail ? Math.min(...list.map(p => p.at)) : 0;
    for (const p of list) {
      const at = Math.max(0, p.at - shift);
      if (p.line) {
        const L = p.n.getTotalLength();
        if (!L) continue;
        p.n.style.strokeDasharray = `${L} ${L}`;
        p.n.animate([{ strokeDashoffset: L }, { strokeDashoffset: 0 }], {
          duration: p.dur, delay: at, easing: 'cubic-bezier(.4,0,.2,1)', fill: 'backwards',
        }).finished.then(() => { p.n.style.strokeDasharray = ''; }, () => {});
      } else {
        p.n.animate([{ opacity: 0, transform: 'scale(.3)' }, { opacity: 1, transform: 'none' }], {
          duration: 220, delay: at, easing: 'ease-out', fill: 'backwards',
        });
      }
    }
  }

  /* ── Жизненный цикл ── */
  function mount(root) {
    unmount();
    if (!root) return;
    root.classList.add('sb-thread');
    const svg = el('svg', 'sbt-svg', { 'aria-hidden': 'true', focusable: 'false' });
    root.prepend(svg);
    st = { root, svg, ro: null, n: 0, leaving: false };
    const items = recentRows();
    renderRecent(root, items);
    st.n = items.length;
    const s = st;
    requestAnimationFrame(() => {
      if (st !== s || !root.isConnected) return;
      drawIn(layout(), false);
      let first = true;
      s.ro = new ResizeObserver(() => {
        if (first) { first = false; return; }   // первый вызов RO не должен сбить прорисовку
        if (st === s && !s.leaving && root.isConnected) layout();
      });
      s.ro.observe(root);
    });
  }

  function unmount() {
    if (!st) return;
    st.ro?.disconnect();
    st.svg.remove();
    st.root.querySelector('.sbt-recent')?.remove();
    st.root.classList.remove('sb-thread');
    st = null;
  }

  // Сайдбар перерисовался (renderChats): обновить «Недавние» и линию.
  function refresh() {
    if (!st || st.leaving) return;
    if (!st.root.isConnected) { unmount(); return; }
    const items = recentRows();
    const was = st.n;
    renderRecent(st.root, items);
    st.n = items.length;
    const parts = layout();
    if (!was && items.length) drawIn(parts, true);
  }

  // До смены стартового экрана. Возвращает fn(chatId): узел летит в аватар нового чата.
  function prepareDrop() {
    const noop = () => {};
    if (!st) return noop;
    st.leaving = true;
    const n = st.svg.querySelector('.sbt-node--now');
    const q = n && n.getBoundingClientRect();
    if (!q || !q.width || reduce()) return noop;
    const a = { x: q.left + q.width / 2, y: q.top + q.height / 2 };
    return (chatId) => {
      if (chatId == null) return;
      const sel = `.chat-item[data-chat-id="${CSS.escape(String(chatId))}"] .chat-av`;
      const t0 = performance.now();
      (function wait() {
        const tgt = document.querySelector(sel);
        const r = tgt && tgt.getBoundingClientRect();
        if (r && r.width && r.right > 0 && r.left < innerWidth && r.bottom > 0 && r.top < innerHeight) {
          fly(a, r, sel);
          return;
        }
        if (performance.now() - t0 < 1500) requestAnimationFrame(wait);
      })();
    };
  }

  function fly(a, r, sel) {
    const x1 = r.left + r.width / 2, y1 = r.top + r.height / 2;
    const cx = (a.x + x1) / 2;
    const cy = Math.min(a.y, y1) - Math.min(140, Math.abs(x1 - a.x) * 0.3);
    const N = 20, kf = [];
    for (let i = 0; i <= N; i++) {
      const t = i / N, u = 1 - t;
      const x = u * u * a.x + 2 * u * t * cx + t * t * x1;
      const y = u * u * a.y + 2 * u * t * cy + t * t * y1;
      kf.push({
        transform: `translate(${x}px, ${y}px) translate(-50%, -50%) scale(${1 - 0.4 * t})`,
        opacity: 1 - 0.6 * t * t,
      });
    }
    const d = document.createElement('div');
    d.className = 'sbt-fly';
    d.setAttribute('aria-hidden', 'true');
    document.body.append(d);
    d.animate(kf, { duration: 560, easing: 'cubic-bezier(.45,0,.2,1)', fill: 'forwards' })
      .finished.then(() => {
        d.remove();
        // строку сайдбара могли перерисовать за время полёта — берём актуальный аватар
        const tgt = document.querySelector(sel);
        if (!tgt) return;
        tgt.classList.remove('sbt-hit');
        void tgt.offsetWidth;
        tgt.classList.add('sbt-hit');
        tgt.addEventListener('animationend', () => tgt.classList.remove('sbt-hit'), { once: true });
      }, () => d.remove());
  }

  window.StartThread = { mount, unmount, refresh, prepareDrop };
})();
