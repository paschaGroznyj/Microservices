/* Ник в профиле: карандаш в строке .hero-username, правка прямо в строке.
   Ник хранится отдельно (users.display_name), username не меняется.
   Enter или уход фокуса сохраняет, Esc отменяет, пустое поле сбрасывает ник. */
(function () {
  const MAX = 32;
  const ICON = {
    edit: '<path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17v3z"/><path d="M13.5 6.5l3 3"/>',
    ok: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  };
  const st = { username: '', nick: null, enabled: false, editing: false, busy: false };
  let row, val, btn, err, input;

  const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;

  function els() {
    if (row) return true;
    row = document.getElementById('modal-username-row');
    val = document.getElementById('modal-username');
    btn = document.getElementById('modal-nick-edit');
    err = document.getElementById('modal-nick-err');
    if (!row || !val || !btn) return false;
    btn.addEventListener('mousedown', (e) => e.preventDefault()); // не терять фокус поля до клика
    btn.addEventListener('click', () => (st.editing ? commit() : start()));
    return true;
  }

  function setBtn(kind) {
    btn.innerHTML = svg(ICON[kind]);
    const label = kind === 'ok' ? 'Сохранить ник' : 'Изменить ник';
    btn.setAttribute('aria-label', label);
    btn.title = label;
  }

  function showErr(msg) {
    if (!err) return;
    err.textContent = msg || '';
    err.hidden = !msg;
    if (input) input.setAttribute('aria-invalid', msg ? 'true' : 'false');
  }

  function render() {
    val.textContent = st.nick || st.username;
    row.title = st.nick ? 'Логин: ' + st.username : '';
    row.classList.toggle('has-nick', !!st.nick);
    btn.hidden = !st.enabled;
    setBtn('edit');
  }

  function start() {
    if (!st.enabled || st.editing) return;
    st.editing = true;
    row.classList.add('is-edit');
    input = document.createElement('input');
    input.className = 'hu-input';
    input.type = 'text';
    input.maxLength = MAX;
    input.value = st.nick || '';
    input.placeholder = st.username;
    input.autocomplete = 'off';
    input.spellcheck = false;
    input.setAttribute('aria-label', 'Ник. Пустое поле вернёт логин');
    input.setAttribute('enterkeyhint', 'done');
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); commit(); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); stop(); }
    });
    input.addEventListener('input', () => showErr(''));
    input.addEventListener('blur', () => { if (st.editing && !st.busy) commit(); });
    val.hidden = true;
    val.after(input);
    setBtn('ok');
    input.focus();
    input.select();
  }

  function stop() {
    st.editing = false;
    row.classList.remove('is-edit', 'is-busy');
    if (input) input.remove();
    input = null;
    val.hidden = false;
    showErr('');
    render();
  }

  async function commit() {
    if (!st.editing || st.busy) return;
    const v = input.value.replace(/\s+/g, ' ').trim();
    if (v === (st.nick || '') || v === st.username && !st.nick) return stop();
    st.busy = true;
    row.classList.add('is-busy');
    input.readOnly = true;
    try {
      const res = await fetch('/api/profile/display-name', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ display_name: v || null }),
      });
      let data = {};
      try { data = await res.json(); } catch { /* пустое тело */ }
      if (!res.ok) throw new Error(data.detail || 'Не удалось сохранить ник');
      st.nick = data.display_name || null;
      st.busy = false;
      stop();
      if (typeof window.showToast === 'function') window.showToast(st.nick ? 'Ник сохранён' : 'Ник сброшен');
    } catch (e) {
      st.busy = false;
      row.classList.remove('is-busy');
      input.readOnly = false;
      showErr(typeof e.message === 'string' && e.message !== 'Failed to fetch' ? e.message : 'Нет связи, попробуйте ещё раз');
      input.focus();
    }
  }

  window.ProfileNick = {
    apply(username, nick, enabled) {
      if (!els()) return false;
      if (st.editing) stop();
      st.username = username || '';
      st.nick = nick || null;
      st.enabled = !!enabled;
      render();
      return true;
    },
    shown() { return st.nick || st.username; },
  };
})();
