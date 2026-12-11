// Аватары пользователей. window.Avatars: кэш url по user_id, батч-запрос GET /api/avatars?ids=,
// <img> поверх инициалов со скелетоном. Любой элемент с data-av-uid становится «хостом»:
// инициалы/иконка остаются под картинкой и видны, если фото нет или оно не загрузилось.
// Бэкенд: gw_shared/avatars_gw.py → chats_service/app/avatars.py (user_avatars + OBS catchpm/avatars/).
(() => {
  const meta = new Map();      // uid -> url | null
  const waiters = new Map();   // uid -> [resolve]
  const queue = new Set();
  let timer = 0;

  const CHUNK = 100;           // столько ids гейтвей принимает за раз
  // {uid: url|null} или null, если запрос не удался
  const fetchMeta = (ids) => fetch('/api/avatars?ids=' + ids.join(','), { credentials: 'same-origin', cache: 'no-store' })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
    .then((d) => (d ? Object.fromEntries(ids.map((id) => [id, d.avatars?.[id]?.url || null])) : null));

  function flush() {
    timer = 0;
    const ids = [...queue]; queue.clear();
    for (let i = 0; i < ids.length; i += CHUNK) {
      const part = ids.slice(i, i + CHUNK);
      fetchMeta(part).then((m) => part.forEach((id) => settle(id, m ? m[id] : null)));
    }
  }
  function settle(id, url) {
    meta.set(id, url);
    (waiters.get(id) || []).forEach((f) => f(url));
    waiters.delete(id);
  }
  function get(id) {
    id = String(id);
    if (meta.has(id)) return Promise.resolve(meta.get(id));
    return new Promise((res) => {
      if (!waiters.has(id)) {
        waiters.set(id, []); queue.add(id);
        if (!timer) timer = setTimeout(flush, 30);
      }
      waiters.get(id).push(res);
    });
  }

  const skel = (el, on) => {
    el.classList.toggle('av-sk', on);
    let s = el.querySelector(':scope > .av-skel');
    if (on && !s) { s = document.createElement('i'); s.className = 'av-skel'; s.setAttribute('aria-hidden', 'true'); el.append(s); }
    if (!on) s?.remove();
  };

  function paint(el, url) {
    const cur = el.querySelector(':scope > img.av-img');
    if (!url) { cur?.remove(); el.classList.remove('av-ready'); skel(el, false); return; }
    if (cur && cur.dataset.src === url) { if (cur.classList.contains('is-on')) skel(el, false); return; }
    const img = new Image();
    img.className = 'av-img'; img.alt = ''; img.decoding = 'async'; img.draggable = false;
    img.dataset.src = url;
    const done = (ok) => {
      if (!img.isConnected) return;
      if (ok) {
        el.querySelectorAll(':scope > img.av-img').forEach((o) => o !== img && o.remove());
        img.classList.add('is-on'); el.classList.add('av-ready');
      } else {
        img.remove();
        if (!el.querySelector(':scope > img.av-img')) el.classList.remove('av-ready');
      }
      skel(el, false);
    };
    img.onload = () => done(true);
    img.onerror = () => done(false);
    // пока грузится новая: старое фото остаётся, иначе скелетон
    if (!cur) skel(el, true);
    el.append(img);
    img.src = url;
    if (img.complete && img.naturalWidth) done(true);
  }

  function mount(el) {
    const uid = el.dataset.avUid;
    if (!uid || el.classList.contains('av-host')) return;
    el.classList.add('av-host');
    if (meta.has(uid)) { paint(el, meta.get(uid)); return; }
    skel(el, true);
    get(uid).then((url) => { if (el.isConnected && el.dataset.avUid === uid) paint(el, url); });
  }
  function scan(root = document) {
    if (root.nodeType !== 1 && root !== document) return;
    if (root.dataset?.avUid) mount(root);
    root.querySelectorAll?.('[data-av-uid]:not(.av-host)').forEach(mount);
  }
  const hosts = (uid) => document.querySelectorAll(`.av-host[data-av-uid="${CSS.escape(String(uid))}"]`);

  // применить новый url ко всем аватарам uid на странице (старое фото держится до загрузки)
  function apply(id, url) {
    meta.set(id, url);
    hosts(id).forEach((el) => paint(el, url));
  }

  // Событие avatar из общего чата: у uid сменилось (sha) или удалено (sha=null) фото.
  // Свой же аплоад приходит эхом с тем же sha — его пропускаем без запроса.
  function refresh(uid, sha) {
    const id = String(uid);
    if (meta.has(id) && sha !== undefined) {
      const cur = meta.get(id);
      if (sha ? (cur && cur.endsWith(`/${sha}.webp`)) : cur === null) return Promise.resolve(cur);
    }
    if (!hosts(id).length) { if (!waiters.has(id)) meta.delete(id); return Promise.resolve(); }  // подтянется при показе
    return fetchMeta([id]).then((m) => { if (m) apply(id, m[id]); });
  }

  // После обрыва realtime события могли потеряться: перепроверить всех, кто в кэше.
  function revalidate() {
    const ids = [...meta.keys()];
    for (let i = 0; i < ids.length; i += CHUNK) {
      const part = ids.slice(i, i + CHUNK);
      fetchMeta(part).then((m) => m && part.forEach((id) => { if (meta.get(id) !== m[id]) apply(id, m[id]); }));
    }
  }

  const initialOf = (t) => {
    const w = String(t || '').match(/[\p{L}\p{N}]+/gu) || [];
    return w.slice(0, 2).map((x) => Array.from(x)[0]).join('').toUpperCase() || '?';
  };
  const toneOf = (id) => { let h = 0; for (const ch of String(id ?? '')) h = (h * 31 + ch.codePointAt(0)) >>> 0; return h % 8; };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const Avatars = {
    get, scan, initialOf, toneOf,
    // свой user_id: шаблон ставит data-av-uid на аватар в сайдбаре
    me: () => document.querySelector('.profile-av[data-av-uid]')?.dataset.avUid || window.__catchpmApp?.currentUser?.user_id || null,
    // разметка аватара-хоста: инициалы + data-av-uid, фото подставится само
    chipHtml(uid, name, cls) {
      const u = uid != null && uid !== '' ? ` data-av-uid="${esc(uid)}"` : '';
      return `<span class="${cls}"${u} data-tone="${toneOf(uid ?? name)}" aria-hidden="true">${esc(initialOf(name))}</span>`;
    },
    url: (uid) => meta.get(String(uid)),
    set(uid, url) { meta.set(String(uid), url || null); hosts(uid).forEach((el) => paint(el, url || null)); },
    busy(uid, on) { hosts(uid).forEach((el) => skel(el, on)); },
    refresh, revalidate,
  };
  window.Avatars = Avatars;

  new MutationObserver((ms) => {
    for (const m of ms) for (const n of m.addedNodes) if (n.nodeType === 1) scan(n);
  }).observe(document.documentElement, { childList: true, subtree: true });
  if (document.readyState !== 'loading') scan(); else document.addEventListener('DOMContentLoaded', () => scan());
})();

// ── Свой аватар в профиле: загрузка, редактор, удаление. Серия сообщений в общем чате ──
(() => {
  const Avatars = window.Avatars;
  const ME = () => Avatars.me();

  function boot() {
    const big = document.getElementById('modal-avatar');
    if (big && ME()) { big.setAttribute('data-av-uid', ME()); initEditor(big); }
    Avatars.scan();

    // серии в общем чате размечает GroupChat._markSeries (имя у первого, аватар у последнего)
  }

  // 3. загрузка своей аватарки из модалки профиля
  function initEditor(big) {
    const wrap = document.createElement('span'); wrap.className = 'av-edit-wrap';
    big.replaceWith(wrap); wrap.append(big);
    wrap.insertAdjacentHTML('beforeend',
      `<button type="button" class="av-edit" aria-label="Изменить фото" title="Изменить фото">
         <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8.5A2.5 2.5 0 0 1 6.5 6h1.3l1.3-2h5.8l1.3 2h1.3A2.5 2.5 0 0 1 20 8.5v8a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 16.5z"/><circle cx="12" cy="12.5" r="3.4"/></svg>
       </button>
       <button type="button" class="info-btn av-pick is-on" aria-label="Выбрать фото" data-ui-tip="Выбрать фото"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"></rect><path d="M3.5 17.5l5.2-5.6 3.6 3.9 2.4-2.6 5.8 5.8"></path><circle cx="16.3" cy="8.7" r="1.6"></circle></svg></button>
       <input type="file" class="av-file" accept="image/jpeg,image/png,image/webp,image/gif" hidden>
       <div class="av-menu" role="menu" hidden>
         <button type="button" role="menuitem" data-act="pick">Загрузить фото</button>
         <button type="button" role="menuitem" data-act="del" class="is-danger">Удалить фото</button>
       </div>`);
    const btn = wrap.querySelector('.av-edit'), file = wrap.querySelector('.av-file'), menu = wrap.querySelector('.av-menu');
    const closeMenu = () => { menu.hidden = true; };
    const open = (e) => {
      e.stopPropagation();
      if (!Avatars.url(ME())) { file.click(); return; }
      menu.hidden = !menu.hidden;
    };
    btn.addEventListener('click', open);
    wrap.querySelector('.av-pick').addEventListener('click', open);
    big.addEventListener('click', open);
    document.addEventListener('click', (e) => { if (!wrap.contains(e.target)) closeMenu(); });
    menu.addEventListener('click', async (e) => {
      const act = e.target.closest('[data-act]')?.dataset.act; if (!act) return;
      closeMenu();
      if (act === 'pick') file.click();
      if (act === 'del') {
        const prev = Avatars.url(ME());
        Avatars.set(ME(), null);
        const r = await fetch('/api/profile/avatar', { method: 'DELETE', credentials: 'same-origin' }).catch(() => null);
        if (!r?.ok) { Avatars.set(ME(), prev); toast('Не удалось удалить фото'); }
      }
    });
    file.addEventListener('change', () => { const f = file.files?.[0]; file.value = ''; if (f) cropper(f); });
  }

  const MAX_MB = 10, MIN_PX = 128, OUT_PX = 512;
  function toast(t) {
    let el = document.querySelector('.av-toast');
    if (!el) { el = document.createElement('div'); el.className = 'av-toast'; el.setAttribute('role', 'status'); document.body.append(el); }
    el.textContent = t; el.classList.add('is-on');
    clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('is-on'), 3200);
  }

  function cropper(f) {
    if (!/^image\/(jpeg|png|webp|gif)$/.test(f.type)) { toast('Нужна картинка JPG, PNG, WebP или GIF'); return; }
    if (f.size > MAX_MB * 1048576) { toast(`Файл больше ${MAX_MB} МБ`); return; }
    const url = URL.createObjectURL(f);
    const img = new Image();
    img.onerror = () => { URL.revokeObjectURL(url); toast('Не удалось открыть картинку'); };
    img.onload = () => {
      if (Math.min(img.naturalWidth, img.naturalHeight) < MIN_PX) { URL.revokeObjectURL(url); toast(`Нужно хотя бы ${MIN_PX}×${MIN_PX} px`); return; }
      dialog(img, url);
    };
    img.src = url;
  }

  // Редактор как в Telegram Desktop: фото целиком на размытом фоне, квадратная рамка двигается и тянется за углы,
  // снизу капсула: ✕ · отразить · повернуть · «Установить фото».
  const I = {
    x: '<path d="M6 6l12 12M18 6L6 18"/>',
    flip: '<path d="M12 2.5v19" stroke-dasharray="2.2 2.4"/><path d="M9 5.5L2.8 18H9z"/><path d="M15 5.5L21.2 18H15z"/>',
    rot: '<path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3"/><path d="M4 3.8v3.6h3.6"/><rect x="9.6" y="9.6" width="4.8" height="4.8" rx="1" transform="rotate(45 12 12)"/>',
  };
  const svg = (p) => `<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${p}</svg>`;

  function dialog(img, url) {
    const ov = document.createElement('div');
    ov.className = 'avc'; ov.setAttribute('role', 'dialog'); ov.setAttribute('aria-modal', 'true'); ov.setAttribute('aria-label', 'Фото профиля');
    ov.innerHTML = `<div class="avc-stage">
        <div class="avc-box"><canvas class="avc-img"></canvas><i class="avc-frame" aria-hidden="true"></i></div>
        <div class="avc-hand" tabindex="0" role="slider" aria-label="Область фото. Стрелки двигают, плюс и минус меняют размер">
          <i data-c="nw"></i><i data-c="ne"></i><i data-c="sw"></i><i data-c="se"></i></div>
      </div>
      <div class="avc-hint">Двигайте рамку, тяните за углы</div>
      <div class="avc-bar">
        <button type="button" class="avc-ic avc-x" aria-label="Закрыть" data-ui-tip="Закрыть">${svg(I.x)}</button>
        <span class="avc-tools">
          <button type="button" class="avc-ic avc-flip" aria-label="Отразить" data-ui-tip="Отразить">${svg(I.flip)}</button>
          <button type="button" class="avc-ic avc-rot" aria-label="Повернуть" data-ui-tip="Повернуть">${svg(I.rot)}</button>
        </span>
        <button type="button" class="avc-save">Установить фото</button>
      </div>`;
    document.body.append(ov);
    const stage = ov.querySelector('.avc-stage'), box = ov.querySelector('.avc-box'), cv = ov.querySelector('.avc-img'),
      frame = ov.querySelector('.avc-frame'), hand = ov.querySelector('.avc-hand');
    // src — текущий исходник после поворотов/отражений (в пикселях оригинала)
    let src = document.createElement('canvas');
    src.width = img.naturalWidth; src.height = img.naturalHeight; src.getContext('2d').drawImage(img, 0, 0);
    // fr — рамка в долях исходника: центр u,v и сторона s в px исходника
    let k = 1, iw = 0, ih = 0, fr = null;
    const minS = () => Math.min(src.width, src.height, Math.max(MIN_PX, 48 / k));
    const maxS = () => Math.min(src.width, src.height);
    const fit = () => {
      const b = stage.getBoundingClientRect();
      k = Math.min(b.width / src.width, b.height / src.height);
      iw = Math.round(src.width * k); ih = Math.round(src.height * k);
      box.style.width = iw + 'px'; box.style.height = ih + 'px';
      cv.width = iw * devicePixelRatio; cv.height = ih * devicePixelRatio;
      const g = cv.getContext('2d'); g.imageSmoothingQuality = 'high'; g.drawImage(src, 0, 0, cv.width, cv.height);
    };
    const clamp = () => {
      fr.s = Math.min(maxS(), Math.max(minS(), fr.s));
      fr.x = Math.min(src.width - fr.s, Math.max(0, fr.x)); fr.y = Math.min(src.height - fr.s, Math.max(0, fr.y));
    };
    const draw = () => {
      clamp();
      const L = fr.x * k, T = fr.y * k, S = fr.s * k, bl = box.offsetLeft, bt = box.offsetTop;
      Object.assign(frame.style, { left: L + 'px', top: T + 'px', width: S + 'px', height: S + 'px' });
      Object.assign(hand.style, { left: bl + L + 'px', top: bt + T + 'px', width: S + 'px', height: S + 'px' });
      hand.style.setProperty('--r', (S * .17).toFixed(1) + 'px');
    };
    const reset = () => { const s = maxS(); fr = { s, x: (src.width - s) / 2, y: (src.height - s) / 2 }; };
    fit(); reset(); draw();
    const ro = new ResizeObserver(() => { fit(); draw(); }); ro.observe(stage);

    const transform = (kind) => {
      const n = document.createElement('canvas'), g = n.getContext('2d');
      const cx = fr.x + fr.s / 2, cy = fr.y + fr.s / 2, W = src.width, H = src.height;
      if (kind === 'rot') { n.width = H; n.height = W; g.translate(H, 0); g.rotate(Math.PI / 2); }
      else { n.width = W; n.height = H; g.translate(W, 0); g.scale(-1, 1); }
      g.drawImage(src, 0, 0);
      const [nx, ny] = kind === 'rot' ? [H - cy, cx] : [W - cx, cy];
      src = n; fr.x = nx - fr.s / 2; fr.y = ny - fr.s / 2;
      ov.classList.add('is-turn'); fit(); draw(); setTimeout(() => ov.classList.remove('is-turn'), 180);
    };
    ov.querySelector('.avc-rot').onclick = () => transform('rot');
    ov.querySelector('.avc-flip').onclick = () => transform('flip');

    // указатели: угол — растягиваем от противоположного угла; внутри — двигаем; два пальца — щипок
    const pts = new Map(); let op = null;
    const resizeAround = (f) => { const c = [fr.x + fr.s / 2, fr.y + fr.s / 2]; fr.s *= f; clamp(); fr.x = c[0] - fr.s / 2; fr.y = c[1] - fr.s / 2; draw(); };
    stage.addEventListener('pointerdown', (e) => {
      if (e.button > 0) return;
      stage.setPointerCapture(e.pointerId); pts.set(e.pointerId, [e.clientX, e.clientY]);
      const c = e.target.closest('.avc-hand > i')?.dataset.c;
      if (pts.size === 2) { const [a, b] = [...pts.values()]; op = { t: 'pinch', d: Math.hypot(a[0] - b[0], a[1] - b[1]), s: fr.s }; return; }
      if (c) op = { t: 'size', ax: c[1] === 'w' ? fr.x + fr.s : fr.x, ay: c[0] === 'n' ? fr.y + fr.s : fr.y, sx: c[1] === 'w' ? -1 : 1, sy: c[0] === 'n' ? -1 : 1 };
      else op = { t: 'move', x: e.clientX, y: e.clientY, fx: fr.x, fy: fr.y };
      ov.classList.add(op.t === 'move' ? 'is-move' : 'is-size'); e.preventDefault();
    });
    stage.addEventListener('pointermove', (e) => {
      if (!pts.has(e.pointerId) || !op) return;
      pts.set(e.pointerId, [e.clientX, e.clientY]);
      if (op.t === 'pinch' && pts.size === 2) {
        const [a, b] = [...pts.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
        const c = [fr.x + fr.s / 2, fr.y + fr.s / 2]; fr.s = op.s * d / op.d; clamp(); fr.x = c[0] - fr.s / 2; fr.y = c[1] - fr.s / 2; draw(); return;
      }
      if (op.t === 'move') { fr.x = op.fx + (e.clientX - op.x) / k; fr.y = op.fy + (e.clientY - op.y) / k; draw(); return; }
      if (op.t === 'size') {
        const b = box.getBoundingClientRect(), px = (e.clientX - b.left) / k, py = (e.clientY - b.top) / k;
        // сторона ограничена краями фото со стороны, куда тянем
        const lim = Math.min(op.sx > 0 ? src.width - op.ax : op.ax, op.sy > 0 ? src.height - op.ay : op.ay);
        const s = Math.min(lim, Math.max(minS(), Math.max((px - op.ax) * op.sx, (py - op.ay) * op.sy)));
        fr.s = s; fr.x = op.sx > 0 ? op.ax : op.ax - s; fr.y = op.sy > 0 ? op.ay : op.ay - s; draw();
      }
    });
    const up = (e) => { pts.delete(e.pointerId); if (!pts.size) { op = null; ov.classList.remove('is-move', 'is-size'); } else if (op?.t === 'pinch') op = null; };
    stage.addEventListener('pointerup', up); stage.addEventListener('pointercancel', up);
    stage.addEventListener('wheel', (e) => { e.preventDefault(); resizeAround(e.deltaY < 0 ? 1.06 : 1 / 1.06); }, { passive: false });

    const save = () => {
      const c = document.createElement('canvas'); c.width = c.height = OUT_PX;
      const g = c.getContext('2d'); g.imageSmoothingQuality = 'high';
      g.drawImage(src, fr.x, fr.y, fr.s, fr.s, 0, 0, OUT_PX, OUT_PX);
      c.toBlob((blob) => { close(); if (blob) upload(blob); }, 'image/webp', 0.9);
    };
    const close = () => {
      ro.disconnect(); window.removeEventListener('keydown', key, true);
      ov.classList.add('is-out'); setTimeout(() => { ov.remove(); URL.revokeObjectURL(url); }, 180);
    };
    const key = (e) => {
      const step = (e.shiftKey ? 32 : 8) / k, mv = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); close(); }
      else if (e.key === 'Enter' && !e.target.closest?.('.avc-x,.avc-flip,.avc-rot')) { e.preventDefault(); save(); }
      else if (mv) { e.preventDefault(); fr.x += mv[0] * step; fr.y += mv[1] * step; draw(); }
      else if (e.key === '+' || e.key === '=') resizeAround(1.06);
      else if (e.key === '-') resizeAround(1 / 1.06);
    };
    window.addEventListener('keydown', key, true);
    ov.querySelector('.avc-x').onclick = close;
    ov.querySelector('.avc-save').onclick = save;
    ov._crop = () => ({ ...fr, W: src.width, H: src.height });   // для Playwright-проверок
    hand.focus({ preventScroll: true });
  }

  async function upload(blob) {
    const me = ME(), prev = Avatars.url(me);
    Avatars.busy(me, true);
    try {
      const r = await fetch('/api/profile/avatar', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': blob.type }, body: blob });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.url) throw new Error(typeof d.detail === 'string' ? d.detail : '');
      Avatars.set(me, d.url);
    } catch (e) {
      Avatars.busy(me, false); Avatars.set(me, prev); toast(e?.message || 'Не удалось загрузить фото');
    }
  }

  if (document.readyState !== 'loading') boot(); else document.addEventListener('DOMContentLoaded', boot);
})();
