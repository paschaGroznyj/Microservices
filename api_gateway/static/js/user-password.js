// user-password.js — «Пароль» в профиле (#password-mount).
// GET /api/profile/password — {username, has_password, need_current, can_change}.
// Режимы: change — локальный вход, нужен текущий пароль; sso — вошли через Authentik,
// текущий не нужен; set — у Authentik-аккаунта пароля ещё нет, задаём впервые.
// POST /api/profile/password {current_password?, new_password} — ошибки {detail, code, field}.
(function () {
  'use strict';
  const section = document.getElementById('password-section');
  const mount = document.getElementById('password-mount');
  if (!section || !mount) return;

  const MIN = 6, MAX = 72;
  const RULE = `${MIN}–${MAX} символа, латиница`;
  const LOCK_IC = '<svg class="us-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="10.5" width="14" height="10" rx="2.5"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3"/><path d="M12 14.5v2.5"/></svg>';
  const EYE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/></svg>';
  const EYE_OFF = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3l18 18"/><path d="M10.6 5.6A10 10 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a17 17 0 0 1-2.9 3.7M6.3 6.9A16.5 16.5 0 0 0 2.5 12s3.5 6.5 9.5 6.5a9.6 9.6 0 0 0 4.1-.9"/><path d="M9.9 10a2.8 2.8 0 0 0 4 4"/></svg>';
  const FIELDS = { current_password: 'cur', new_password: 'new' };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const isAscii = (s) => /^[\x00-\x7F]*$/.test(s);

  let username = '';
  let mode = 'change';  // change | sso | set
  let open = false;
  let busy = false;
  let note = null;      // {text, kind} под строкой, когда форма закрыта
  let loadSeq = 0;

  async function load() {
    const seq = ++loadSeq;
    try {
      const r = await fetch('/api/profile/password', { credentials: 'include', cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      if (seq !== loadSeq) return;
      username = data.username || '';
      mode = data.need_current !== false ? 'change' : (data.has_password ? 'sso' : 'set');
      section.hidden = !(data.can_change ?? data.has_password);
    } catch (e) {
      if (seq === loadSeq) section.hidden = true;
      return;
    }
    if (!open) render();
  }

  function field(id, label, ac, hint) {
    return `<label class="upw-fl" for="upw-${id}">${label}</label>
      <div class="upw-wrap">
        <input id="upw-${id}" class="us-input upw-input" type="password" name="${id}" autocomplete="${ac}"
               maxlength="${MAX}" spellcheck="false" autocapitalize="off" autocorrect="off"
               aria-describedby="upw-${id}-hint" required>
        <button class="upw-eye" type="button" data-eye="upw-${id}" aria-label="Показать пароль" aria-pressed="false">${EYE}</button>
      </div>
      <div class="upw-hint" id="upw-${id}-hint" data-rule="${esc(hint || '')}" aria-live="polite">${esc(hint || '')}</div>`;
  }

  function render() {
    const form = open ? `
      <form class="upw-form" novalidate>
        <input class="upw-user" type="text" name="username" autocomplete="username" value="${esc(username)}" tabindex="-1" aria-hidden="true">
        ${mode === 'change' ? field('cur', 'Текущий пароль', 'current-password')
          : `<div class="upw-note">${mode === 'set'
            ? 'Пароль нужен для входа по логину, когда корпоративного входа нет. Корпоративный вход продолжит работать.'
            : 'Вы вошли через корпоративный вход, текущий пароль вводить не нужно.'}</div>`}
        ${field('new', 'Новый пароль', 'new-password', RULE)}
        ${field('rep', 'Повторите новый пароль', 'new-password')}
        <div class="upw-hint" id="upw-form-hint" aria-live="polite"></div>
        <div class="upw-acts">
          <button type="submit" class="us-btn us-btn--accent upw-save"><span class="upw-spin" aria-hidden="true"></span><span>${mode === 'set' ? 'Задать пароль' : 'Сохранить'}</span></button>
          <button type="button" class="us-btn" data-act="cancel">Отмена</button>
        </div>
      </form>` : '';
    const login = username ? ` <span class="upw-login">${esc(username)}</span>` : '';
    const sub = mode === 'set' ? `Не задан. Можно задать для входа по логину${login}`
      : (username ? `Вход по логину${login}` : 'Вход по логину и паролю');
    mount.innerHTML = `<div class="us-row is-set upw-row${open ? ' is-edit' : ''}">
        <div class="us-head">${LOCK_IC}
          <span class="us-txt"><span class="us-title">Пароль</span><span class="us-sub us-sub--wrap">${sub}</span></span>
          <span class="us-acts">${open ? '' : `<button type="button" class="us-btn" data-act="open">${mode === 'set' ? 'Задать' : 'Изменить'}</button>`}</span>
        </div>${form}
        ${open ? '' : `<div class="us-hint${note ? ' is-' + note.kind : ''}" aria-live="polite">${note ? esc(note.text) : ''}</div>`}
      </div>`;
    if (open) mount.querySelector(mode === 'change' ? '#upw-cur' : '#upw-new').focus();
  }

  const $ = (id) => mount.querySelector('#upw-' + id);

  function setHint(id, text, kind) {
    const h = $(id + '-hint');
    if (!h) return;
    h.textContent = text || '';
    h.className = 'upw-hint' + (text && kind ? ' is-' + kind : '');
    const inp = $(id);
    if (inp) inp.setAttribute('aria-invalid', kind === 'err' ? 'true' : 'false');
  }

  // Живые подсказки: раскладка, Caps Lock, длина, совпадение повтора
  const val = (id) => ($(id) || {}).value || '';

  function liveCheck(id, caps) {
    const cur = val('cur'), nw = val('new'), rep = val('rep');
    const v = $(id).value;
    if (v && !isAscii(v)) return setHint(id, 'Русская раскладка: пароль вводится латиницей', 'warn');
    if (caps) return setHint(id, 'Включён Caps Lock', 'warn');
    if (id === 'cur') return setHint('cur', '');
    if (id === 'new') {
      if (!nw) return setHint('new', RULE);
      if (nw.length < MIN) return setHint('new', `Ещё ${MIN - nw.length} — минимум ${MIN} символов`);
      if (cur && nw === cur) return setHint('new', 'Совпадает с текущим паролем', 'warn');
      setHint('new', RULE, 'ok');
      if (rep) liveCheck('rep');
      return;
    }
    if (!rep) return setHint('rep', '');
    if (rep === nw) return setHint('rep', 'Пароли совпадают', 'ok');
    if (nw.startsWith(rep)) return setHint('rep', '');
    setHint('rep', 'Пароли не совпадают', 'warn');
  }

  function validate() {
    const cur = val('cur'), nw = val('new'), rep = val('rep');
    if (mode === 'change' && !cur) return ['cur', 'Введите текущий пароль'];
    if (!nw) return ['new', 'Введите новый пароль'];
    if (!isAscii(nw)) return ['new', 'Пароль только латиницей: проверьте раскладку'];
    if (nw.length < MIN || nw.length > MAX) return ['new', `Пароль должен быть от ${MIN} до ${MAX} символов`];
    if (mode === 'change' && nw === cur) return ['new', 'Новый пароль совпадает с текущим'];
    if (rep !== nw) return ['rep', rep ? 'Пароли не совпадают' : 'Повторите новый пароль'];
    return null;
  }

  function fail(id, text) {
    if (id) {
      // «Пароли совпадают» рядом с ошибкой нового пароля путает
      if (id === 'new') setHint('rep', '');
      setHint(id, text, 'err');
      $(id).focus();
      setHint('form', '');
    } else {
      setHint('form', text, 'err');
    }
  }

  function setBusy(on) {
    busy = on;
    const f = mount.querySelector('.upw-form');
    if (!f) return;
    f.querySelectorAll('input, button').forEach(el => { el.disabled = on; });
    f.querySelector('.upw-save').classList.toggle('is-busy', on);
    f.setAttribute('aria-busy', on ? 'true' : 'false');
  }

  async function submit() {
    if (busy) return;
    const bad = validate();
    if (bad) return fail(bad[0], bad[1]);
    const wasSet = mode === 'set';
    const body = JSON.stringify(mode === 'change'
      ? { current_password: val('cur'), new_password: val('new') }
      : { new_password: val('new') });
    setHint('form', '');
    setBusy(true);
    let r, data = {};
    try {
      r = await fetch('/api/profile/password', {
        method: 'POST', credentials: 'include', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' }, body,
      });
      data = await r.json().catch(() => ({}));
    } catch (e) {
      setBusy(false);
      return fail(null, 'Нет связи с сервером. Проверьте интернет и попробуйте ещё раз');
    }
    setBusy(false);
    if (r.ok && data.ok) {
      open = false;
      note = wasSet
        ? { text: 'Пароль задан. Теперь можно входить и по логину с паролем', kind: 'ok' }
        : { text: 'Пароль изменён. Используйте его при следующем входе', kind: 'ok' };
      if (wasSet) mode = 'sso';
      render();
      mount.querySelector('[data-act="open"]')?.focus();
      return;
    }
    if (r.status === 401 && data.code !== 'wrong_password') {
      return fail(null, 'Сессия истекла. Обновите страницу и войдите снова');
    }
    const text = typeof data.detail === 'string' ? data.detail
      : (mode === 'set' ? 'Не удалось задать пароль' : 'Не удалось изменить пароль');
    fail(FIELDS[data.field] || null, text);
  }

  function close() {
    open = false; note = null; render();
    mount.querySelector('[data-act="open"]')?.focus();
  }

  mount.addEventListener('click', (e) => {
    const eye = e.target.closest('[data-eye]');
    if (eye) {
      const inp = mount.querySelector('#' + eye.dataset.eye);
      const show = inp.type === 'password';
      inp.type = show ? 'text' : 'password';
      eye.innerHTML = show ? EYE_OFF : EYE;
      eye.setAttribute('aria-pressed', String(show));
      eye.setAttribute('aria-label', show ? 'Скрыть пароль' : 'Показать пароль');
      return;
    }
    const b = e.target.closest('[data-act]');
    if (!b || busy) return;
    if (b.dataset.act === 'open') { open = true; note = null; render(); }
    else if (b.dataset.act === 'cancel') close();
  });
  mount.addEventListener('submit', (e) => {
    if (!e.target.closest('.upw-form')) return;
    e.preventDefault();
    submit();
  });
  mount.addEventListener('input', (e) => {
    const inp = e.target.closest('.upw-input');
    if (!inp) return;
    const id = inp.id.slice(4);
    liveCheck(id);
    if (id === 'cur' && val('new')) liveCheck('new');
    setHint('form', '');
  });
  const capsWatch = (e) => {
    const inp = e.target.closest && e.target.closest('.upw-input');
    if (!inp || typeof e.getModifierState !== 'function') return;
    liveCheck(inp.id.slice(4), e.getModifierState('CapsLock'));
  };
  mount.addEventListener('keyup', capsWatch);
  mount.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && open && !busy) { e.stopPropagation(); close(); }
  });

  // Профиль открывается кнопкой #profile-btn: форма сбрасывается, статус перечитывается.
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#profile-btn')) return;
    if (!busy) { open = false; note = null; }
    load();
  });
  load();
})();
