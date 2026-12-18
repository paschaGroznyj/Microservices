/* Живые области чата: кольца вокруг скрепки и меню «Прикрепить + Области чата».
 *
 *   WsLive.mount(chatId)          — открыт чат: тянем /api/chats/{id}/workspaces/live
 *   WsLive.unmount()              — стартовый экран / общий чат
 *   WsLive.refresh()              — перечитать (агент закончил прогон)
 *   WsLive.handleAttachClick(btn) — зовёт file-attach.js; true = открыли меню,
 *                                   false = областей нет, скрепка открывает проводник как раньше
 *
 * Кольца: три области, которые удалятся раньше всех, от внешнего к внутреннему.
 * Цвет: красный < 1 ч, жёлтый < 6 ч. Шкала дуги — корень от остатка, иначе последний
 * час выглядит пустым кольцом. Закреплённые (.ws_hold) колец не дают, только счётчик.
 */
(function () {
  'use strict';
  const H = 3600, POLL_MS = 60000;
  const st = { chat: null, items: [], at: 0, seq: 0, poll: null, tick: null, open: false, busy: new Set() };
  let menu = null, back = null, anchor = null;

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const isMob = () => matchMedia('(max-width:768px)').matches;
  const btn = () => document.querySelector('.chat-input-area #attach-btn');
  const left = it => it.immortal ? Infinity : Math.max(0, (it.remaining_seconds || 0) - (Date.now() - st.at) / 1000);
  const cls = l => l === Infinity ? 'wsl-ok' : l < H ? 'wsl-hot' : l < 6 * H ? 'wsl-warn' : 'wsl-ok';
  const frac = (l, ttl) => l === Infinity ? 1 : Math.max(0, Math.min(1, Math.sqrt(l / (ttl || 24 * H))));
  const plural = (n, a, b, c) => { const m = n % 100, k = n % 10; return m > 10 && m < 20 ? c : k === 1 ? a : k > 1 && k < 5 ? b : c; };
  function fmt(l) {
    if (l === Infinity) return 'закреплена';
    const s = Math.floor(l), h = Math.floor(s / H), m = Math.floor(s % H / 60), ss = s % 60, p = x => String(x).padStart(2, '0');
    return h >= 1 ? `${h} ч ${p(m)} м` : `${p(m)}:${p(ss)}`;
  }
  function size(b) {
    b = b || 0;
    if (b < 1024 * 1024) return Math.max(1, Math.round(b / 1024)) + ' КБ';
    if (b < 1024 ** 3) return (b / 1024 / 1024).toFixed(b < 10 * 1024 * 1024 ? 1 : 0).replace('.', ',') + ' МБ';
    return (b / 1024 ** 3).toFixed(1).replace('.', ',') + ' ГБ';
  }
  function ring(px, radii, sw, items) {
    const c = px / 2;
    let s = `<svg class="wsr" viewBox="0 0 ${px} ${px}" aria-hidden="true">`;
    items.forEach((it, i) => {
      const r = radii[i], L = 2 * Math.PI * r, l = left(it);
      s += `<circle class="tr" cx="${c}" cy="${c}" r="${r}" stroke-width="${sw}"/>` +
           `<circle class="ar ${cls(l)}" cx="${c}" cy="${c}" r="${r}" stroke-width="${sw}" stroke-dasharray="${(L * frac(l, it.ttl_seconds)).toFixed(2)} ${L.toFixed(2)}"/>`;
    });
    return s + '</svg>';
  }
  const sorted = () => st.items.slice().sort((a, b) => left(a) - left(b));

  /* ── скрепка ── */
  function paint() {
    const b = btn();
    if (!b) return;
    b.querySelectorAll('.wsr,.wsl-badge').forEach(e => e.remove());
    const n = st.items.length;
    b.classList.toggle('ws-clip', n > 0);
    if (!n) { b.title = 'Прикрепить файл'; return; }
    const all = sorted(), top = all.filter(it => !it.immortal).slice(0, 3);
    if (top.length) b.insertAdjacentHTML('afterbegin', ring(40, [18.6, 15, 11.4], 2, top));
    b.insertAdjacentHTML('beforeend', `<span class="wsl-badge ${cls(left(all[0]))}">${n}</span>`);
    const first = top[0];
    b.title = `Прикрепить файл · ${n} ${plural(n, 'область', 'области', 'областей')}` +
      (first ? ` · ближайшая удалится через ${fmt(left(first))}` : '');
  }

  /* ── меню ── */
  const IC = {
    file: '<svg viewBox="0 0 24 24" fill="none"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z M14 3v5h5" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>',
    img: '<svg viewBox="0 0 24 24" fill="none"><rect x="3" y="4" width="18" height="16" rx="3" stroke="currentColor" stroke-width="1.8"/><circle cx="9" cy="10" r="1.8" fill="currentColor"/><path d="M4 18l5-5 4 4 3-3 4 4" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>',
    cam: '<svg viewBox="0 0 24 24" fill="none"><path d="M4 8h3l2-3h6l2 3h3v11H4z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><circle cx="12" cy="13" r="3.5" stroke="currentColor" stroke-width="1.8"/></svg>',
    // мусорное ведро (как в chat-item-dropdown-delete / app.js)
    trash: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M3 6h18"></path><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"></path><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" d="M10 11v6M14 11v6"></path></svg>',
  };
  function storage(it) {
    const u = it.usage;
    if (!u || !Number.isFinite(u.used_bytes) || !Number.isFinite(u.limit_bytes) || u.limit_bytes <= 0) {
      return '<div class="wsl-storage unknown">Заполненность уточняется…</div>';
    }
    const pct = Math.max(0, Math.round(u.used_bytes / u.limit_bytes * 100));
    const state = u.used_bytes >= u.limit_bytes ? 'full' : u.used_bytes >= u.limit_bytes * (u.warning_ratio ?? .8) ? 'warn' : '';
    return `<div class="wsl-storage ${state}"><div class="wsl-storage-label"><span>≈${size(u.used_bytes)} / ${size(u.limit_bytes)}</span><span>${pct}%</span></div><div class="wsl-storage-track" role="progressbar" aria-label="Заполненность области" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.min(100, pct)}" aria-valuetext="${pct}%"><span style="width:${Math.min(100, pct)}%"></span></div>${state === 'full' ? '<span class="wsl-storage-note">Лимит исчерпан</span>' : ''}</div>`;
  }
  function row(it) {
    const l = left(it), pin = it.immortal, busy = st.busy.has(it.workspace_id) ? ' disabled' : '';
    const meta = `${it.file_count}${it.truncated ? '+' : ''} ${plural(it.file_count, 'файл', 'файла', 'файлов')} · ${size(it.total_size_bytes)}`;
    return `<div class="ws${pin ? ' pin' : ''}" data-id="${esc(it.workspace_id)}">
      <span class="mr">${pin ? '' : ring(26, [11], 3, [it])}${pin ? '<span class="wsl-pin" aria-hidden="true">∞</span>' : ''}</span>
      <span class="nm" title="${esc(it.title)}">${esc(it.title)}</span>
      <span class="tm ${cls(l)}">${fmt(l)}</span>
      <span class="meta">В области: ${meta}</span>${storage(it)}
      <span class="acts">${pin
        ? `<button type="button" data-a="unpin"${busy}>Открепить</button>`
        : `<button type="button" data-a="ext"${busy}>Продлить</button><button type="button" data-a="pin"${busy}>Закрепить</button>`}
        <button type="button" data-a="open">Открыть</button>
        <button type="button" class="wsl-del" data-a="del"${busy} title="Удалить область" aria-label="Удалить область ${esc(it.title)}">${IC.trash}</button></span></div>`;
  }
  function fill() {
    const n = st.items.length;
    menu.innerHTML = `<div class="grab" aria-hidden="true"></div>
      <div class="sec"><div class="sh">Прикрепить</div>
        <button type="button" class="it" data-a="file">${IC.file}Файл с устройства</button>
        <button type="button" class="it" data-a="img">${IC.img}Фото и видео</button>
        ${isMob() ? `<button type="button" class="it" data-a="cam">${IC.cam}Камера</button>` : ''}</div>
      <div class="sec list"><div class="sh">Области чата <small>${n}</small></div>
        ${n ? sorted().map(row).join('') : '<div class="wsl-empty">Областей нет</div>'}</div>
      <div class="foot">Область удаляется через 24 ч без активности. «Продлить» запускает таймер заново.</div>`;
  }
  function place() {
    if (isMob() || !anchor) { menu.style.left = menu.style.bottom = menu.style.top = menu.style.maxHeight = ''; return; }
    const r = anchor.getBoundingClientRect();
    const box = anchor.closest('.chat-input-box')?.getBoundingClientRect() || r;
    const w = 360, x = Math.max(8, Math.min(innerWidth - w - 8, box.left));
    const above = box.top - 18, below = innerHeight - box.bottom - 18;
    menu.style.left = x + 'px';
    if (above >= 280 || above >= below) {
      // обычно поле внизу: поповер над ним, высота не больше места до верха окна
      menu.style.bottom = (innerHeight - box.top + 10) + 'px';
      menu.style.top = 'auto';
      menu.style.maxHeight = Math.min(520, above) + 'px';
    } else {
      menu.style.top = (box.bottom + 10) + 'px';
      menu.style.bottom = 'auto';
      menu.style.maxHeight = Math.min(520, below) + 'px';
    }
  }
  function ensureMenu() {
    if (menu) return;
    back = document.createElement('div'); back.className = 'wsm-back';
    menu = document.createElement('div'); menu.className = 'wsm'; menu.setAttribute('role', 'dialog');
    menu.setAttribute('aria-label', 'Прикрепить и области чата');
    document.body.append(back, menu);
    back.addEventListener('click', close);
    menu.addEventListener('click', onMenuClick);
    // Escape при открытой модалке удаления закрывает только её, меню остаётся
    document.addEventListener('keydown', e => {
      if (st.open && e.key === 'Escape' && !document.getElementById('ws-del-modal-overlay')) close();
    });
    addEventListener('resize', () => { if (st.open) { fill(); place(); } });
  }
  function open(a) {
    ensureMenu(); anchor = a; fill(); place();
    menu.classList.add('on'); back.classList.add('on'); st.open = true;
    clearInterval(st.tick);
    st.tick = setInterval(tickMenu, 1000);
    refresh();
  }
  function close() {
    if (!menu) return;
    menu.classList.remove('on'); back.classList.remove('on'); st.open = false;
    clearInterval(st.tick); st.tick = null;
  }
  function tickMenu() {
    if (!st.open) return;
    menu.querySelectorAll('.ws').forEach(r => {
      const it = st.items.find(x => x.workspace_id === r.dataset.id);
      if (!it || it.immortal) return;
      const l = left(it), tm = r.querySelector('.tm');
      tm.textContent = fmt(l); tm.className = 'tm ' + cls(l);
      r.querySelector('.mr').innerHTML = ring(26, [11], 3, [it]);
    });
  }

  async function act(kind, wid) {
    const map = { ext: ['POST', '/extend'], pin: ['POST', '/keep'], unpin: ['DELETE', '/keep'], del: ['DELETE', ''] };
    const [method, tail] = map[kind];
    const chat = st.chat;
    st.busy.add(wid); if (st.open) fill();
    try {
      const r = await fetch(`/api/chats/${encodeURIComponent(chat)}/workspaces/${encodeURIComponent(wid)}${tail}`,
        { method, credentials: 'same-origin' });
      if (r.status === 404) { st.items = st.items.filter(x => x.workspace_id !== wid); return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      if (kind === 'del') {
        if (chat === st.chat) st.items = st.items.filter(x => x.workspace_id !== wid);
        return;
      }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const { item } = await r.json();
      if (chat !== st.chat || !item) return;
      // остатки остальных пересчитываем к новому st.at, чтобы не сбить их таймеры
      const now = Date.now(), dt = (now - st.at) / 1000;
      st.items = st.items.map(x => x.workspace_id === wid ? item
        : (x.immortal ? x : { ...x, remaining_seconds: Math.max(0, (x.remaining_seconds || 0) - dt) }));
      st.at = now;
    } catch (e) {
      console.warn('WsLive:', kind, e);
      window.FileAttach?.showToast?.('Не удалось изменить область');
    } finally {
      st.busy.delete(wid);
      paint(); if (st.open) fill();
    }
  }
  /* ── подтверждение удаления: копия delete-chat-modal из sidebar.css ── */
  function askDel(it) {
    document.getElementById('ws-del-modal-overlay')?.remove();
    const overlay = document.createElement('div');
    overlay.id = 'ws-del-modal-overlay';
    overlay.className = 'delete-chat-modal-overlay';
    overlay.innerHTML = `
<div class="delete-chat-modal">
    <div class="delete-chat-modal__icon">
        <span class="chat-item-dropdown-icon" aria-hidden="true">${IC.trash}</span>
    </div>
    <div class="delete-chat-modal__title">Удалить область?</div>
    <p class="delete-chat-modal__text">Файлы области «${esc(it.title)}» будут удалены без возможности восстановления.</p>
    <div class="delete-chat-modal__actions">
        <button class="delete-chat-modal__cancel" type="button">Отмена</button>
        <button class="delete-chat-modal__confirm" type="button">Удалить</button>
    </div>
</div>`;
    const close_ = () => overlay.remove();
    overlay.querySelector('.delete-chat-modal__cancel').addEventListener('click', close_);
    overlay.addEventListener('click', e => { if (e.target === overlay) close_(); });
    document.addEventListener('keydown', function onKey(e) {
      if (e.key === 'Escape') { close_(); document.removeEventListener('keydown', onKey); }
    });
    overlay.querySelector('.delete-chat-modal__confirm').addEventListener('click', () => {
      close_();
      act('del', it.workspace_id);
    });
    document.body.appendChild(overlay);
  }
  function onMenuClick(e) {
    const b = e.target.closest('button');
    if (!b || b.disabled) return;
    const a = b.dataset.a, r = b.closest('.ws');
    if (r) {
      const it = st.items.find(x => x.workspace_id === r.dataset.id);
      if (!it) return;
      if (a === 'open') { close(); window.open(it.editor_url, '_blank', 'noopener'); return; }
      if (a === 'del') { askDel(it); return; }
      act(a, it.workspace_id);
      return;
    }
    if (a === 'file' || a === 'img' || a === 'cam') {
      close();
      window.FileAttach?.pick ? window.FileAttach.pick(a) : null;
    }
  }

  /* ── данные ── */
  async function refresh() {
    const chat = st.chat;
    if (!chat) return;
    const seq = ++st.seq;
    try {
      const r = await fetch(`/api/chats/${encodeURIComponent(chat)}/workspaces/live`, { credentials: 'same-origin', cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const d = await r.json();
      if (seq !== st.seq || chat !== st.chat) return;
      st.items = Array.isArray(d.items) ? d.items : [];
      st.at = Date.now();
    } catch (e) {
      if (seq !== st.seq) return;
      console.warn('WsLive refresh:', e);  // оставляем прошлые данные, кольца продолжают тикать
    }
    paint();
    if (st.open) { fill(); place(); }
  }
  function onTimer() {
    if (document.hidden || !st.chat) return;
    // область с истёкшим таймером песочница удаляет сама — убираем её и сверяемся с сервером
    if (st.items.some(it => !it.immortal && left(it) <= 0)) { refresh(); return; }
    paint();
  }
  let polls = 0;
  function startPoll() {
    clearInterval(st.poll);
    polls = 0;
    // кольца перерисовываем раз в 30 с, с сервером сверяемся раз в минуту
    st.poll = setInterval(() => { if (++polls % 2 === 0 && !document.hidden) refresh(); else onTimer(); }, POLL_MS / 2);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && st.chat) refresh(); });

  function mount(chatId) {
    const id = chatId == null ? null : String(chatId);
    if (!id) { unmount(); return; }
    if (id === st.chat) { paint(); return; }  // тот же чат, инпут перерисован
    close();
    st.chat = id; st.items = []; st.at = Date.now();
    paint(); refresh(); startPoll();
  }
  function unmount() {
    close(); clearInterval(st.poll); st.poll = null;
    st.chat = null; st.items = []; st.seq++;
    paint();
  }
  function handleAttachClick(b) {
    if (!st.chat || !st.items.length || !b || b.id !== 'attach-btn') return false;
    if (st.open) { close(); return true; }
    open(b);
    return true;
  }

  window.WsLive = { mount, unmount, refresh, handleAttachClick, close, _st: st };
})();
