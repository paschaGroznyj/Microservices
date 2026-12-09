/* Вход и регистрация на одной странице (templates/auth.html).
   Панели переключаются без перезагрузки, адрес меняется через history:
   /register-page ↔ /login-page. Живые подсказки и отправка через fetch.
   Без JS вкладки — обычные ссылки, формы — обычный POST (gw_shared/auth_forms.py). */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const card = $('auth-card');
  const errBox = $('auth-error');
  if (!card || !errBox) return;

  const USERNAME_RE = /^[A-Za-z0-9._-]{3,50}$/;
  const FORMAT_RE = /^[A-Za-z0-9_]+-[1-9]\d*$/;
  const SEND_TIMEOUT_MS = 20000;
  const PAGE = { login: '/login-page', register: '/register-page' };
  const TITLE = { login: 'Вход', register: 'Регистрация' };
  const REGISTERED = 'Аккаунт создан, введите пароль';
  const reduceMotion = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const code = (s) => '<code>' + esc(s) + '</code>';
  // Ссылки в подсказках: data-mode перехватывает переключатель, href — для новой вкладки / без JS
  const link = (mode, u, text) => '<a href="' + PAGE[mode] + (u ? '?u=' + encodeURIComponent(u) : '') +
    '" data-mode="' + mode + '">' + text + '</a>';

  function setHint(el, state, html) {
    if (!el) return;
    if (state) el.dataset.state = state; else delete el.dataset.state;
    el.innerHTML = html || '';
  }
  function invalid(input, on) {
    if (!input) return;
    if (on) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
  }
  function shake(el) {
    el.classList.remove('auth-shake'); void el.offsetWidth; el.classList.add('auth-shake');
  }
  function showError(msg) {
    errBox.textContent = msg || ''; errBox.hidden = !msg;
  }
  function setMessage(msg) {
    let note = $('auth-message');
    if (!msg) { if (note) note.remove(); return; }
    if (!note) {
      note = document.createElement('div');
      note.className = 'auth-alert auth-alert-info'; note.id = 'auth-message'; note.setAttribute('role', 'status');
      errBox.after(note);
    }
    note.textContent = msg;
  }

  /* ── показать / скрыть пароль ── */
  const eyeTpl = $('eye-icons');
  document.querySelectorAll('.auth-eye').forEach((b) => {
    if (eyeTpl) b.append(eyeTpl.content.cloneNode(true));
    b.addEventListener('click', () => {
      const input = $(b.dataset.target);
      if (!input) return;
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      b.classList.toggle('is-visible', show);
      b.setAttribute('aria-label', show ? 'Скрыть пароль' : 'Показать пароль');
      input.focus();
    });
  });

  /* ── русская раскладка → латиница (только логин) ── */
  const RU = 'йцукенгшщзхъфывапролджэячсмитьбюёЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮЁ';
  const EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>~";
  const fromRu = (s) => s.replace(/[а-яё]/gi, (c) => EN[RU.indexOf(c)] || '');

  let switchTo = () => {}; // задаётся ниже, нужна формам для «Аккаунт создан»

  /* ── одна форма (login | register) ── */
  function setup(form) {
    const mode = form.dataset.mode;
    const P = mode === 'login' ? 'login-' : 'reg-';
    const uIn = $(P + 'username'), pIn = $(P + 'password'), p2In = $(P + 'password2');
    const uHint = $(P + 'username-hint'), pHint = $(P + 'password-hint'), p2Hint = $(P + 'password2-hint');
    const btn = form.querySelector('.auth-btn');
    const btnLabel = btn.querySelector('.auth-btn-label');
    const btnText = btnLabel.textContent;
    const pane = form.closest('.auth-pane');
    const switchLink = pane.querySelector('.switch-link');
    const DEFAULT_U_HINT = uHint.innerHTML;

    /* формат логина: почта Омега до @ / первой точки + "-" + табельный без нуля */
    function formatAdvice(v) {
      if (!v) return { state: '', html: DEFAULT_U_HINT };
      let m;
      if (v.includes('@')) {
        const local = v.split('@')[0].split('.')[0];
        return { state: 'warn', html: 'Нужна только часть почты до @' +
          (local ? ' — <button type="button" class="auth-suggest" data-fill="' + esc(local + '-') + '">подставить ' + code(local + '-') + '</button>' : ''),
          block: 'Уберите @ и домен: нужна только часть почты до @' };
      }
      if ((m = v.match(/^([A-Za-z0-9_]+)-0+(\d+)$/))) {
        const fix = m[1] + '-' + m[2];
        return { state: 'warn', html: 'Табельный номер без первого нуля — <button type="button" class="auth-suggest" data-fill="' + esc(fix) + '">' + code(fix) + '</button>' };
      }
      if ((m = v.match(/^([A-Za-z0-9_]+)\.[^-]*(-\d*)?$/))) {
        const fix = m[1] + (m[2] || '-');
        return { state: 'warn', html: 'Почта нужна только до первой точки — <button type="button" class="auth-suggest" data-fill="' + esc(fix) + '">' + code(fix) + '</button>' };
      }
      if (FORMAT_RE.test(v)) return mode === 'login' ? { state: '', html: '', good: true } : { state: 'ok', html: 'Формат логина верный', good: true };
      if (/^[A-Za-z0-9_]+$/.test(v)) return { state: '', html: 'Допишите дефис и табельный номер: ' + code(v + '-1234567') };
      if (/^[A-Za-z0-9_]+-$/.test(v)) return { state: '', html: 'Допишите табельный номер без первого нуля' };
      return { state: '', html: DEFAULT_U_HINT };
    }

    let layoutNote = '';
    let checkSeq = 0, checkTimer = 0;

    function updateSwitchLink() {
      if (!switchLink) return;
      const base = switchLink.getAttribute('href').split('?')[0];
      const v = uIn.value.trim();
      switchLink.href = USERNAME_RE.test(v) ? base + '?u=' + encodeURIComponent(v) : base;
    }

    function renderUsername(remote) {
      const v = uIn.value.trim();
      const adv = formatAdvice(v);
      let state = adv.state, html = adv.html, bad = false;
      if (remote && remote.u === v) {
        if (mode === 'register' && remote.exists) {
          state = 'error'; bad = true;
          html = 'Этот логин уже зарегистрирован. ' + link('login', v, 'Войти');
        } else if (mode === 'register' && adv.good) {
          html = 'Логин свободен';
        } else if (mode === 'login' && !remote.exists) {
          state = 'warn';
          html = 'Такого логина нет. Проверьте написание или ' + link('register', v, 'зарегистрируйтесь');
        } else if (mode === 'login' && remote.external) {
          state = 'warn';
          html = 'У аккаунта пока нет пароля. Войдите через Authentik и задайте пароль в профиле';
        } else if (mode === 'login') {
          state = 'ok'; html = 'Аккаунт найден';
        }
      }
      if (layoutNote && state !== 'error') html = layoutNote + (html ? '<br>' + html : '');
      setHint(uHint, state, html);
      invalid(uIn, bad);
      uIn.classList.toggle('is-ok', state === 'ok');
    }

    function scheduleCheck() {
      clearTimeout(checkTimer);
      const v = uIn.value.trim();
      const seq = ++checkSeq;
      if (!USERNAME_RE.test(v)) return;
      checkTimer = setTimeout(async () => {
        try {
          const r = await fetch('/api/auth/username?u=' + encodeURIComponent(v), {
            headers: { 'Accept': 'application/json' }, credentials: 'same-origin' });
          if (!r.ok) return;
          const data = await r.json();
          if (seq === checkSeq && data && data.valid) renderUsername({ u: v, exists: !!data.exists, external: !!data.external });
        } catch (_) { /* подсказка не критична */ }
      }, 450);
    }

    function onUsernameInput() {
      const raw = uIn.value;
      let v = raw;
      if (/[а-яё]/i.test(v)) {
        v = fromRu(v);
        layoutNote = 'Включена русская раскладка — перевели в латиницу';
      } else {
        layoutNote = '';
      }
      v = v.replace(/[^A-Za-z0-9._@-]/g, '');
      if (v !== raw) {
        const pos = uIn.selectionStart - (raw.length - v.length);
        uIn.value = v;
        try { uIn.setSelectionRange(pos, pos); } catch (_) { /* type=text */ }
      }
      showError('');
      renderUsername(null);
      updateSwitchLink();
      scheduleCheck();
    }
    uIn.addEventListener('input', onUsernameInput);

    uHint.addEventListener('click', (e) => {
      const b = e.target.closest('.auth-suggest');
      if (!b) return;
      uIn.value = b.dataset.fill;
      uIn.focus();
      uIn.setSelectionRange(uIn.value.length, uIn.value.length);
      layoutNote = '';
      onUsernameInput();
    });

    /* пароль: раскладка, Caps Lock, требования, совпадение */
    let capsOn = false, pwLayout = false, p2Touched = false;
    if (p2In) p2In.addEventListener('blur', () => { if (p2In.value) { p2Touched = true; renderPassword2(); } });
    const reqs = {};
    form.querySelectorAll('.auth-req').forEach((el) => { reqs[el.dataset.req] = el; });

    function renderPassword() {
      const v = pIn.value;
      if (reqs.len) {
        reqs.len.classList.toggle('is-ok', v.length >= 6 && v.length <= 72);
        reqs.latin.classList.toggle('is-ok', v.length > 0 && !pwLayout);
        reqs.latin.classList.toggle('is-bad', pwLayout);
      }
      const notes = [];
      if (pwLayout) notes.push('Русская раскладка: пароль вводится латиницей');
      if (capsOn) notes.push('Включён Caps Lock');
      setHint(pHint, notes.length ? 'warn' : '', notes.join('<br>'));
      renderPassword2();
    }
    function renderPassword2() {
      if (!p2In) return;
      const a = pIn.value, b = p2In.value;
      if (!b) { setHint(p2Hint, '', ''); invalid(p2In, false); p2In.classList.remove('is-ok'); return; }
      if (a === b) { setHint(p2Hint, 'ok', 'Пароли совпадают'); invalid(p2In, false); p2In.classList.add('is-ok'); return; }
      p2In.classList.remove('is-ok');
      if (!p2Touched && (b.length < a.length || !a)) { setHint(p2Hint, '', ''); invalid(p2In, false); return; }
      setHint(p2Hint, 'error', 'Пароли не совпадают'); invalid(p2In, true);
    }
    function stripPassword(input, typed) {
      const raw = input.value;
      const v = raw.replace(/[^\x21-\x7E]/g, '');
      // Предупреждение держится, пока не начнут печатать латинские буквы или не очистят поле
      if (input === pIn) {
        if (/[а-яё]/i.test(raw)) pwLayout = true;
        else if (!v || typed !== 'insertText' || /[A-Za-z]/.test(raw.slice(-1))) pwLayout = false;
      }
      if (v !== raw) input.value = v;
    }
    function caps(e) {
      if (e.getModifierState) { capsOn = e.getModifierState('CapsLock'); renderPassword(); }
    }
    [pIn, p2In].forEach((input) => {
      if (!input) return;
      input.addEventListener('input', (e) => {
        stripPassword(input, e.inputType);
        if (input === pIn) invalid(pIn, false);
        showError('');
        renderPassword();
      });
      input.addEventListener('keydown', caps);
      input.addEventListener('keyup', caps);
    });

    /* отправка */
    function fieldError(name, msg, extraHtml) {
      const input = name === 'password2' ? p2In : name === 'password' ? pIn : uIn;
      const hint = name === 'password2' ? p2Hint : name === 'password' ? pHint : uHint;
      setHint(hint, 'error', esc(msg) + (extraHtml || ''));
      invalid(input, true);
      input.classList.remove('is-ok');
      shake(input);
      input.focus();
    }

    function validateLocal() {
      const u = uIn.value.trim(), p = pIn.value;
      if (!u) return ['username', 'Введите логин'];
      if (u.includes('@')) return ['username', formatAdvice(u).block];
      if (mode === 'register') {
        if (!USERNAME_RE.test(u)) return ['username', 'Логин: латинские буквы, цифры и . _ - (от 3 до 50)'];
        if (uIn.getAttribute('aria-invalid') === 'true') return ['username', 'Этот логин уже зарегистрирован'];
        if (p.length < 6 || p.length > 72) return ['password', 'Пароль должен быть от 6 до 72 символов'];
        if (p !== p2In.value) return ['password2', 'Пароли не совпадают'];
      } else if (!p) {
        return ['password', 'Введите пароль'];
      }
      return null;
    }

    function busy(on) {
      btn.disabled = on;
      btn.classList.toggle('is-busy', on);
      btnLabel.textContent = on ? (btn.dataset.busy || btnText) : btnText;
    }

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      showError('');
      setMessage('');
      const bad = validateLocal();
      if (bad) {
        const extra = bad[1] === 'Этот логин уже зарегистрирован' ? '. ' + link('login', uIn.value.trim(), 'Войти') : '';
        fieldError(bad[0], bad[1], extra);
        return;
      }
      uIn.value = uIn.value.trim();
      busy(true);
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), SEND_TIMEOUT_MS);
      let data = null, status = 0;
      try {
        const r = await fetch(form.action, {
          method: 'POST',
          body: new URLSearchParams(new FormData(form)),
          headers: { 'X-Requested-With': 'fetch', 'Accept': 'application/json' },
          credentials: 'same-origin',
          signal: ctl.signal,
        });
        status = r.status;
        try { data = await r.json(); } catch (_) { data = null; }
      } catch (err) {
        clearTimeout(timer);
        busy(false);
        showError(err && err.name === 'AbortError'
          ? 'Сервер долго не отвечает. Попробуйте ещё раз'
          : 'Нет связи с сервером. Проверьте сеть и попробуйте ещё раз');
        shake(btn);
        return;
      }
      clearTimeout(timer);

      if (data && data.ok && data.redirect) {
        if (mode === 'register') {
          // Шаг 2 на этой же странице: логин подставлен, курсор в пароле
          busy(false);
          pIn.value = ''; p2In.value = ''; p2Touched = false; renderPassword();
          switchTo('login', { u: uIn.value, push: true, registered: true });
          return;
        }
        btnLabel.textContent = 'Готово';
        window.location.assign(data.redirect);
        return;
      }
      busy(false);
      if (!data || typeof data.error !== 'string') {
        showError('Сервер ответил ошибкой ' + status + '. Обновите страницу и попробуйте ещё раз');
        shake(btn);
        return;
      }
      const u = uIn.value;
      let extra = '';
      if (data.code === 'user_exists') extra = ' ' + link('login', u, 'Войти');
      if (data.code === 'user_not_found') extra = ' ' + link('register', u, 'Зарегистрироваться');
      if (data.field === 'username' || data.field === 'password') {
        fieldError(data.field, data.error, extra);
        if (data.field === 'password') pIn.select();
      } else {
        showError(data.error);
        shake(btn);
      }
    });

    return {
      mode, pane, uIn, pIn,
      // Логин переносится между панелями; подсказки пересчитываются под режим
      setUsername(v) {
        if (v === uIn.value) return;
        uIn.value = v; layoutNote = '';
        invalid(uIn, false);
        renderUsername(null); updateSwitchLink(); scheduleCheck();
      },
      clearErrors() {
        [uIn, pIn, p2In].forEach((i) => i && invalid(i, false));
        renderUsername(null); renderPassword();
      },
      init() { if (uIn.value) { renderUsername(null); scheduleCheck(); updateSwitchLink(); } },
    };
  }

  const forms = {};
  ['login-form', 'register-form'].forEach((id) => {
    const f = $(id);
    if (f) forms[f.dataset.mode] = setup(f);
  });
  if (!forms.login || !forms.register) return;

  const steps = document.querySelectorAll('.auth-step');
  let current = forms.login.pane.hidden ? 'register' : 'login';

  /* ── переключение панелей ── */
  function animateHeight(change) {
    if (reduceMotion) { change(); return; }
    const h0 = card.offsetHeight;
    change();
    const h1 = card.offsetHeight;
    if (h0 === h1) return;
    card.style.height = h0 + 'px';
    void card.offsetHeight;
    card.classList.add('is-resizing');
    card.style.height = h1 + 'px';
    const done = () => { card.classList.remove('is-resizing'); card.style.height = ''; };
    card.addEventListener('transitionend', done, { once: true });
    setTimeout(done, 400);
  }

  switchTo = function (mode, opts) {
    opts = opts || {};
    const to = forms[mode], from = forms[current];
    if (!to) return;
    const u = opts.u != null ? opts.u : from.uIn.value.trim();
    if (USERNAME_RE.test(u) || !to.uIn.value) to.setUsername(USERNAME_RE.test(u) ? u : to.uIn.value);
    if (mode !== current) {
      showError('');
      if (!opts.registered) setMessage('');
      from.clearErrors();
      animateHeight(() => {
        from.pane.hidden = true;
        to.pane.hidden = false;
        to.pane.classList.remove('is-entering'); void to.pane.offsetWidth;
        if (!reduceMotion) to.pane.classList.add('is-entering');
      });
      current = mode;
      card.setAttribute('aria-labelledby', 'auth-title-' + mode);
      document.title = TITLE[mode] + ' · AuGent';
    }
    if (opts.registered) setMessage(REGISTERED);
    steps.forEach((s) => {
      const on = s.dataset.mode === mode;
      s.classList.toggle('is-active', on);
      if (on) s.setAttribute('aria-current', 'page'); else s.removeAttribute('aria-current');
      if (opts.registered && s.dataset.mode === 'register') s.classList.add('is-done');
    });
    if (opts.push !== false) {
      const q = new URLSearchParams();
      const cur = to.uIn.value.trim();
      if (USERNAME_RE.test(cur)) q.set('u', cur);
      if (opts.registered) q.set('registered', '1');
      const url = PAGE[mode] + (q.toString() ? '?' + q : '');
      if (location.pathname + location.search !== url) history.pushState({ mode }, '', url);
    }
    if (opts.focus !== false) (to.uIn.value ? to.pIn : to.uIn).focus();
  };

  // Вкладки, «Войти/Зарегистрироваться» внизу и ссылки в подсказках
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[data-mode]');
    if (!a || !card.contains(a) || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (!forms[a.dataset.mode]) return;
    e.preventDefault();
    const u = new URL(a.href, location.href).searchParams.get('u');
    switchTo(a.dataset.mode, { u: u != null ? u : undefined });
  });

  window.addEventListener('popstate', (e) => {
    const mode = (e.state && e.state.mode) || (location.pathname === PAGE.register ? 'register' : 'login');
    switchTo(mode, { push: false, focus: false });
  });
  history.replaceState({ mode: current }, '', location.href);

  /* ── старт ── */
  forms.login.init(); forms.register.init();
  if (!errBox.hidden) {
    const bad = forms[current].pane.querySelector('[aria-invalid="true"]');
    if (bad) bad.focus();
  }
})();
