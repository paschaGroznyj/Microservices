/* Уведомление о новых сообщениях «Общего чата».
 *
 * ПК: на плашке стопка до 3 авторов + «+N» + акцентная пилюля-счётчик.
 *     Новое сообщение: аватар падает в стопку, справа от сайдбара выезжает
 *     облачко с текстом; через 7 с оно улетает в аватар автора.
 *     Наведение на плашку снова показывает облачко с последним сообщением.
 * Мобила: бейдж с числом на кнопке меню + плашка над полем ввода на 5 с.
 *
 * API (зовёт groupChat.js):
 *   GroupNotify.push(msg)     — пришло чужое сообщение, вкладка не открыта;
 *   GroupNotify.count(n)      — актуальный счётчик непрочитанных (0 — сбросить всё);
 *   GroupNotify.hydrate(prev) — превью с сервера (/unread) после загрузки страницы;
 *   GroupNotify.hide()        — убрать облачко и плашку (вошли в общий чат).
 */
(() => {
  const TOAST_MS = 7000;
  const SHEET_MS = 5000;
  const MAX_STACK = 3;

  const S = {
    n: 0,
    last: null,     // {id, user_id, username, text, files, created_at}
    authors: [],    // [{user_id, username}], новые первыми
    unknown: 0,     // авторы, о которых сервер сказал только числом
    toastT: null,
    sheetT: null,
    dropAt: 0,      // счётчик приходит тем же тиком после push: не сбиваем анимацию падения
  };

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const initialOf = (t) => {
    const w = String(t || '').match(/[\p{L}\p{N}]+/gu) || [];
    return w.slice(0, 2).map((x) => Array.from(x)[0]).join('').toUpperCase() || '?';
  };
  const toneOf = (id) => {
    let h = 0;
    for (const ch of String(id ?? '')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
    return h % 8;
  };
  const av = (a, small, extra) => `<span class="gn-av${small ? ' gn-av--s' : ''}${extra || ''}" data-tone="${toneOf(a.user_id ?? a.username)}"${a.user_id != null ? ` data-av-uid="${esc(a.user_id)}"` : ''} aria-hidden="true">${esc(initialOf(a.username))}</span>`;
  const nameOf = (a) => a?.username || 'Аноним';
  const firstName = (a) => nameOf(a).split(/\s+/)[0];
  const timeOf = (iso) => {
    const d = iso ? new Date(iso) : null;
    return d && !isNaN(d) ? d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }) : '';
  };
  const textOf = (m) => {
    const t = String(m?.text || '').replace(/\s+/g, ' ').trim();
    if (t) return t;
    const f = Number(m?.files) || 0;
    return f > 1 ? `📎 Вложений: ${f}` : '📎 Вложение';
  };
  const countTxt = () => (S.n > 99 ? '99+' : String(S.n));
  const nav = () => document.querySelector('.nav-item[data-tab="group"]');
  const mobile = () => window.innerWidth <= 768;
  const reduced = () => !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  const totalAuthors = () => S.authors.length + S.unknown;
  const restart = (el, cls) => { if (!el) return; el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls); };

  function fromWs(msg) {
    return {
      id: Number(msg?.id) || 0,
      user_id: msg?.user_id,
      username: msg?.username,
      text: String(msg?.message_text || '').slice(0, 200),
      files: Array.isArray(msg?.files) ? msg.files.length : 0,
      created_at: msg?.created_at || new Date().toISOString(),
    };
  }

  function addAuthor(a) {
    const i = S.authors.findIndex((x) => String(x.user_id) === String(a.user_id));
    if (i >= 0) S.authors.splice(i, 1);
    S.authors.unshift({ user_id: a.user_id, username: a.username });
  }

  /* ---------- плашка: стопка + пилюля ---------- */
  function renderNav(drop) {
    const el = nav();
    if (!el) return;
    let box = el.querySelector('.gn-nav');
    if (S.n <= 0) {
      box?.remove();
      el.classList.remove('gn-unread', 'gn-flash');
      return;
    }
    if (!box) {
      box = document.createElement('span');
      box.className = 'gn-nav';
      el.appendChild(box);
    }
    const anim = drop || performance.now() - S.dropAt < 50;
    const shown = S.authors.slice(0, MAX_STACK);
    const extra = totalAuthors() - shown.length;
    const stack = shown.length
      ? `<span class="gn-stack">${shown.map((a, i) => av(a, true, anim && i === 0 ? ' is-drop' : '')).join('')}${extra > 0 ? `<span class="gn-plus">+${extra}</span>` : ''}</span>`
      : '';
    box.innerHTML = `${stack}<span class="gn-pill${anim ? ' is-pop' : ''}" aria-label="Непрочитанных: ${countTxt()}">${countTxt()}</span>`;
    el.classList.add('gn-unread');
    if (drop) restart(el, 'gn-flash');
  }

  function renderHamburger(pop) {
    const btn = document.getElementById('mobile-menu-toggle');
    if (!btn) return;
    let b = btn.querySelector('.gn-hb');
    if (S.n <= 0) { b?.remove(); return; }
    if (!b) {
      b = document.createElement('span');
      b.className = 'gn-hb';
      b.setAttribute('aria-hidden', 'true');
      btn.appendChild(b);
      pop = true;
    }
    b.textContent = countTxt();
    if (pop) restart(b, 'is-pop');
  }

  function openGroup() {
    hide();
    nav()?.click();
  }

  /* ---------- облачко у сайдбара (ПК) ---------- */
  function toast(sticky, keepTimer) {
    const m = S.last;
    const el = nav();
    const sb = document.querySelector('.sidebar');
    if (!m || !el || !sb) return;
    const r = el.getBoundingClientRect();
    const sr = sb.getBoundingClientRect();
    if (!r.width || !r.height || sr.right <= 0) return;   // сайдбар свёрнут/скрыт
    let t = document.querySelector('.gn-toast');
    if (!t) {
      t = document.createElement('div');
      t.className = 'gn-toast';
      t.setAttribute('role', 'status');
      t.addEventListener('click', (e) => {
        if (e.target.closest('.gn-t__x')) { e.stopPropagation(); removeToast(); return; }
        openGroup();
      });
      t.addEventListener('mouseleave', (e) => {
        if (t.classList.contains('is-sticky') && !nav()?.contains(e.relatedTarget)) removeToast();
      });
      document.body.appendChild(t);
    } else {
      t.getAnimations?.().forEach((a) => a.cancel());
      t.style.pointerEvents = '';
    }
    const more = S.n - 1;
    const others = S.authors.filter((a) => String(a.user_id) !== String(m.user_id));
    const restOthers = others.length + S.unknown;
    const who = others.length
      ? `<span class="gn-t__also">${others.slice(0, 2).map((a) => av(a, true)).join('')}Также ${esc(others.slice(0, 2).map(firstName).join(', '))}${restOthers > 2 ? ' и др.' : ''}</span>`
      : '';
    const moreTxt = [more > 0 ? `+${more} ещё` : '', sticky ? 'Открыть' : ''].filter(Boolean).join(' · ');
    const foot = moreTxt ? `<div class="gn-t__f">${who}<span class="gn-t__more">${moreTxt}</span></div>` : '';
    t.innerHTML = `${av(m)}<div class="gn-t__b"><div class="gn-t__h"><span class="gn-t__n">${esc(nameOf(m))}</span><span class="gn-t__tm">${esc(timeOf(m.created_at))}</span><button type="button" class="gn-t__x" aria-label="Скрыть">✕</button></div><div class="gn-t__m">${esc(textOf(m))}</div>${foot}</div>`;
    const h = t.offsetHeight;
    const cy = r.top + r.height / 2;
    const top = Math.max(8, Math.min(window.innerHeight - h - 8, cy - 26));
    t.style.left = `${sr.right + 12}px`;
    t.style.top = `${top}px`;
    t.style.setProperty('--tail', `${cy - top}px`);
    t.classList.toggle('is-sticky', !!sticky);
    if (keepTimer) return;
    clearTimeout(S.toastT);
    S.toastT = sticky ? null : setTimeout(fly, TOAST_MS);
  }

  function removeToast() {
    clearTimeout(S.toastT);
    S.toastT = null;
    document.querySelector('.gn-toast')?.remove();
  }

  // облачко сжимается и улетает в аватар автора на плашке
  function fly() {
    S.toastT = null;
    const t = document.querySelector('.gn-toast');
    if (!t) return;
    if (t.matches(':hover')) { S.toastT = setTimeout(fly, 1500); return; }   // читают — не уносим
    const a = nav()?.querySelector('.gn-stack .gn-av');
    if (!a || reduced() || !t.animate) { t.remove(); return; }
    const tr = t.getBoundingClientRect();
    const ar = a.getBoundingClientRect();
    const dx = ar.left + ar.width / 2 - (tr.left + 26);
    const dy = ar.top + ar.height / 2 - (tr.top + 26);
    t.style.transformOrigin = '26px 26px';
    t.style.pointerEvents = 'none';
    t.animate(
      [{ transform: 'none', opacity: 1 }, { transform: `translate(${dx}px,${dy}px) scale(.12)`, opacity: 0 }],
      { duration: 340, easing: 'cubic-bezier(.5,0,.75,.2)', fill: 'forwards' },
    ).finished.then(() => {
      t.remove();
      restart(nav()?.querySelector('.gn-stack .gn-av'), 'is-ping');
    }).catch(() => {});
  }

  /* ---------- плашка над полем ввода (мобила) ---------- */
  function sheet() {
    const m = S.last;
    if (!m) return;
    let s = document.querySelector('.gn-sheet');
    if (!s) {
      s = document.createElement('div');
      s.className = 'gn-sheet';
      s.setAttribute('role', 'status');
      s.addEventListener('click', (e) => {
        if (e.target.closest('.gn-t__x')) { e.stopPropagation(); removeSheet(); return; }
        openGroup();
      });
      document.body.appendChild(s);
    }
    s.classList.remove('is-out');
    const box = [...document.querySelectorAll('.chat-input-box')]
      .find((b) => b.getClientRects().length && b.getBoundingClientRect().width > 0);
    const br = box ? box.getBoundingClientRect() : null;
    if (br) {
      s.style.bottom = `${window.innerHeight - br.top + 10}px`;
      s.style.left = `${br.left}px`;
      s.style.width = `${br.width}px`;
    } else {
      s.style.bottom = 'calc(16px + env(safe-area-inset-bottom, 0px))';
      s.style.left = '12px';
      s.style.width = 'calc(100% - 24px)';
    }
    s.innerHTML = `${av(m)}<div class="gn-t__b"><div class="gn-t__h"><span class="gn-t__n">${esc(nameOf(m))} · Общий чат</span><span class="gn-t__tm">${esc(timeOf(m.created_at))}</span><button type="button" class="gn-t__x" aria-label="Скрыть">✕</button></div><div class="gn-t__m">${esc(textOf(m))}</div></div>`;
    clearTimeout(S.sheetT);
    S.sheetT = setTimeout(removeSheet, SHEET_MS);
  }

  function removeSheet() {
    clearTimeout(S.sheetT);
    S.sheetT = null;
    const s = document.querySelector('.gn-sheet');
    if (!s) return;
    if (reduced()) { s.remove(); return; }
    s.classList.add('is-out');
    setTimeout(() => { if (s.classList.contains('is-out')) s.remove(); }, 260);
  }

  function hide() {
    removeToast();
    removeSheet();
  }

  /* ---------- API ---------- */
  function push(msg) {
    const m = fromWs(msg);
    if (S.last && m.id && S.last.id && m.id < S.last.id) return;
    S.last = m;
    addAuthor(m);
    S.n += 1;   // точное число придёт следом из count()
    S.dropAt = performance.now();
    renderNav(true);
    renderHamburger(true);
    if (document.hidden) return;
    if (mobile()) {
      if (!document.querySelector('.sidebar')?.classList.contains('open')) sheet();
    } else {
      toast(false);
    }
  }

  function count(n) {
    const prev = S.n;
    S.n = Math.max(0, Number(n) || 0);
    if (S.n <= 0) {
      S.last = null;
      S.authors = [];
      S.unknown = 0;
      hide();
    }
    renderNav(false);
    renderHamburger(prev === 0 && S.n > 0);
    // «+N ещё» в открытом облачке — по точному счётчику
    const t = document.querySelector('.gn-toast');
    if (t && S.n > 0 && t.style.pointerEvents !== 'none') toast(t.classList.contains('is-sticky'), true);
  }

  function hydrate(p) {
    if (!p || !p.last) return;
    const id = Number(p.last.id) || 0;
    if (S.last && S.last.id >= id) return;
    S.last = { ...p.last, id };
    S.authors = (Array.isArray(p.authors) ? p.authors : []).map((a) => ({ user_id: a.user_id, username: a.username }));
    S.unknown = Math.max(0, (Number(p.authors_total) || 0) - S.authors.length);
    renderNav(false);
  }

  // наведение на плашку: облачко с последним сообщением, пока курсор на плашке или облачке
  document.addEventListener('mouseover', (e) => {
    if (mobile() || S.n <= 0 || !S.last) return;
    const el = nav();
    if (!el || !el.contains(e.target) || el.contains(e.relatedTarget)) return;
    if (el.classList.contains('active')) return;
    if (document.querySelector('.gn-toast:not(.is-sticky)')) return;
    toast(true);
  });
  document.addEventListener('mouseout', (e) => {
    const t = document.querySelector('.gn-toast.is-sticky');
    const el = nav();
    if (!t || !el || !el.contains(e.target) || el.contains(e.relatedTarget) || t.contains(e.relatedTarget)) return;
    removeToast();
  });
  window.addEventListener('resize', () => { if (mobile()) removeToast(); else removeSheet(); });

  window.GroupNotify = { push, count, hydrate, hide, _state: S };
})();
