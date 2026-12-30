/* Раздел «Плагины»: устройства Device Bridge, загрузка клиента и окно подключения.
   Токен хранится только в памяти и sessionStorage текущей вкладки. */
(function () {
  'use strict';

  const SS_ID = 'augent.device_id', SS_TOKEN = 'augent.device_token';
  const shared = () => window.__auGentDeviceBridge || (window.__auGentDeviceBridge = {});
  const dev = { list: [], loaded: false, busy: false, showOffline: false, deleting: {}, error: '' };
  const rel = { data: null, at: 0, loading: null, detOpen: '' };
  let downloadMenu = null;
  let modal = null, pollTimer = null, request = null, failures = 0, ui = null, fillModalDl = null;
  const REFRESH_MS = 3000, RELEASE_TTL_MS = 10 * 60 * 1000;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function svg(path, size) {
    const ns = 'http://www.w3.org/2000/svg';
    const s = document.createElementNS(ns, 'svg');
    s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('width', size || 16); s.setAttribute('height', size || 16);
    s.setAttribute('fill', 'none'); s.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS(ns, 'path');
    p.setAttribute('d', path); p.setAttribute('stroke', 'currentColor'); p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round'); p.setAttribute('stroke-linejoin', 'round');
    s.appendChild(p); return s;
  }
  const ICON = {
    info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 16.5v-5M12 7.8v.01',
    plus: 'M12 5v14M5 12h14', close: 'M18 6L6 18M6 6l12 12', copy: 'M9 9h10v10H9zM5 15V5h10', ok: 'M5 12l5 5L20 7',
    chev: 'm9 6 6 6-6 6', trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
    dl: 'M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19h14', up: 'M12 19V6m0 0-5 5m5-5 5 5',
    eye: 'M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12zm10 3a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
    eyeOff: 'M3 3l18 18M10.6 5.1A10 10 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3.2 4M6.6 6.6C3.7 8.4 2 12 2 12s3.6 7 10 7a9.6 9.6 0 0 0 5.4-1.6M9.9 9.9a3 3 0 0 0 4.2 4.2',
  };
  /* Логотипы ОС: постоянные строки, пользовательские данные сюда не попадают. */
  const OS_SVG = {
    windows: '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M0 3.449 9.75 2.1v9.451H0m10.949-9.602L24 0v11.4H10.949M0 12.6h9.75v9.451L0 20.699M10.949 12.6H24V24l-12.9-1.801"/></svg>',
    macos: '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12.152 6.896c-.948 0-2.415-1.078-3.96-1.04-2.04.027-3.91 1.183-4.961 3.014-2.117 3.675-.546 9.103 1.519 12.09 1.013 1.454 2.208 3.09 3.792 3.039 1.52-.065 2.09-.987 3.935-.987 1.831 0 2.35.987 3.96.948 1.637-.026 2.676-1.48 3.676-2.948 1.156-1.688 1.636-3.325 1.662-3.415-.039-.013-3.182-1.221-3.22-4.857-.026-3.04 2.48-4.494 2.597-4.559-1.429-2.09-3.623-2.324-4.39-2.376-2-.156-3.675 1.09-4.61 1.09zM15.53 3.83c.843-1.012 1.4-2.427 1.245-3.83-1.207.052-2.662.805-3.532 1.818-.78.896-1.454 2.338-1.273 3.714 1.338.104 2.715-.688 3.559-1.701"/></svg>',
    android: '<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="currentColor"><path d="M5 9.6a7 7 0 0 1 14 0z"/><path d="M5 10.6h14v7.6a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 18.2z"/><rect x="1.4" y="10.8" width="2.6" height="6.6" rx="1.3"/><rect x="20" y="10.8" width="2.6" height="6.6" rx="1.3"/><rect x="7.7" y="18.4" width="2.7" height="4.6" rx="1.35"/><rect x="13.6" y="18.4" width="2.7" height="4.6" rx="1.35"/></g><path fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" d="M8.4 4.3 7.1 2.1M15.6 4.3l1.3-2.2"/></svg>',
    linux: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2.5" y="4" width="19" height="16" rx="3" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="m7 9.5 3 2.5-3 2.5M12.5 15h4.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };
  OS_SVG.ios = OS_SVG.macos;

  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; }
    catch (_) {
      const ta = el('textarea'); ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      let ok = false; try { ok = document.execCommand('copy'); } catch (_) {}
      ta.remove(); return ok;
    }
  }

  /* ── Device Bridge API ─────────────────────────────────────── */
  const HTTP_REASON = {
    401: 'Войдите в AuGent заново.',
    403: 'Запрос отклонён сервером (проверка Origin/HTTPS).',
    404: 'Устройство или маршрут не найдены.',
    409: 'Устройство офлайн или функция выключена в клиенте.',
    422: 'Сервер отклонил данные.',
    429: 'Слишком много запросов, повторите позже.',
    502: 'Gateway недоступен.',
    503: 'Сервис недоступен.',
    504: 'Устройство не ответило вовремя.',
  };

  async function api(path, opts) {
    const o = Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts || {});
    o.headers = Object.assign({ 'X-Device-Bridge': '1' }, o.body ? { 'Content-Type': 'application/json' } : {}, o.headers || {});
    let r;
    try { r = await fetch(path, o); }
    catch (_) { throw new Error('Сеть недоступна.'); }
    // Response bodies are not shown: the status code is enough and safe.
    if (!r.ok) throw new Error('HTTP ' + r.status + '. ' + (HTTP_REASON[r.status] || 'Ошибка сервера.'));
    const data = await r.json();
    return data;
  }

  function savedCreds() {
    const s = shared();
    try {
      s.deviceId = s.deviceId || sessionStorage.getItem(SS_ID);
      s.token = s.token || sessionStorage.getItem(SS_TOKEN);
    } catch (_) {}
    return s.deviceId && s.token ? { deviceId: s.deviceId, token: s.token } : null;
  }

  function storeCreds(deviceId, token) {
    const s = shared(); s.deviceId = deviceId; s.token = token;
    try { sessionStorage.setItem(SS_ID, deviceId); sessionStorage.setItem(SS_TOKEN, token); } catch (_) {}
  }

  function detectPlatform() {
    const nav = navigator;
    const uad = (nav.userAgentData && nav.userAgentData.platform) || '';
    const ua = nav.userAgent || '';
    const p = nav.platform || '';
    // Android отдаёт navigator.platform = "Linux armv8l", поэтому проверяем его раньше Linux.
    if (/android/i.test(uad) || /android/i.test(ua)) return 'android';
    const src = uad || p;
    // iPadOS 13+ притворяется Mac; у настоящих Mac maxTouchPoints = 0.
    if (/^ios$/i.test(uad) || /iphone|ipad|ipod/i.test(ua) || (/mac/i.test(src) && nav.maxTouchPoints > 1)) return 'ios';
    return /win/i.test(src) ? 'windows' : /mac/i.test(src) ? 'macos' : 'linux';
  }

  const PLATFORM_LABEL = { windows: 'Windows', macos: 'macOS', linux: 'Linux', android: 'Android', ios: 'iOS' };
  const MOBILE_PLATFORMS = { android: 1, ios: 1 };
  // Платформы, для которых есть сборка клиента в релизе.
  const BUILT = { windows: 1, macos: 1 };

  function osIcon(key, cls) {
    const k = OS_SVG[key] ? key : 'windows';
    const s = el('span', 'pl-os pl-os--' + k + (cls ? ' ' + cls : ''));
    s.innerHTML = OS_SVG[k];
    return s;
  }
  function btn(text, cls, icon) {
    const b = el('button', 'pl-btn' + (cls ? ' ' + cls : '')); b.type = 'button';
    if (icon) b.append(svg(icon, 15));
    if (text) b.append(document.createTextNode(text));
    return b;
  }
  function iconBtn(icon, label) { const b = btn(null, 'pl-btn--icon', icon); b.title = label; b.setAttribute('aria-label', label); return b; }
  function meta(parts) {
    const m = el('div', 'pl-row__meta');
    parts.filter(Boolean).forEach((t, i) => { if (i) m.append(el('span', 'pl-sep', '·')); m.append(el('span', 'pl-nw', t)); });
    return m;
  }
  const mb = b => (b / 1048576).toFixed(1).replace('.', ',') + ' МБ';
  function shortDate(iso) {
    const d = iso ? new Date(iso) : null;
    return d && !isNaN(d) ? d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }).replace('.', '') : '';
  }

  /* ── Release ───────────────────────────────────────────────── */
  // Ссылка уже проверена на сервере; здесь страховка от неожиданного ответа.
  const DL_RE = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/releases\/download\//;
  function validRelease(r) {
    return r && r.available !== false && typeof r.download_url === 'string' && DL_RE.test(r.download_url) ? r : null;
  }
  function release() {
    const r = rel.data;
    if (!r) return null;
    return validRelease(r.platforms?.windows) || (r.available ? validRelease(r) : null);
  }
  function macReleases() {
    const m = rel.data?.platforms?.macos;
    return { arm64: validRelease(m?.arm64), x64: validRelease(m?.x64) };
  }
  function hasRelease() {
    const m = macReleases(); return !!(release() || m.arm64 || m.x64);
  }

  function loadRelease(force) {
    if (rel.loading) return rel.loading;
    if (!force && rel.data && !rel.data.error && Date.now() - rel.at < RELEASE_TTL_MS) return Promise.resolve();
    rel.loading = api('/api/plugins/bridge/latest')
      .then(d => { rel.data = d && typeof d === 'object' ? d : { available: false }; })
      .catch(() => { if (!hasRelease()) rel.data = { available: false, error: true }; })
      .finally(() => { rel.at = Date.now(); rel.loading = null; renderDownload(); renderDevices(); syncModalStatus(); });
    return rel.loading;
  }

  /* ── Section ───────────────────────────────────────────────── */
  function root() { return document.getElementById('plugins-devices'); }

  function active() {
    return !document.hidden && (!!modal || !document.getElementById('view-plugins')?.classList.contains('hidden'));
  }

  function schedule() {
    clearTimeout(pollTimer); pollTimer = null;
    if (active()) pollTimer = setTimeout(() => loadDevices(true), Math.min(30000, REFRESH_MS * 2 ** Math.min(failures, 3)));
  }

  function forgetCreds(deviceId) {
    const creds = savedCreds();
    if (!creds || creds.deviceId !== deviceId) return;
    const state = shared(); delete state.deviceId; delete state.token;
    try { sessionStorage.removeItem(SS_ID); sessionStorage.removeItem(SS_TOKEN); } catch (_) {}
    if (modal?.dataset.deviceId === deviceId) closeModal();
  }

  function loadDevices(quiet) {
    if (request) return request;
    dev.busy = true;
    if (!quiet) renderDevices();
    request = (async () => {
      try {
        const data = await api('/api/devices');
        const all = data.devices || [];
        const creds = savedCreds();
        if (creds && !all.some(d => d.device_id === creds.deviceId && d.status !== 'revoked')) forgetCreds(creds.deviceId);
        dev.list = all.filter(d => d.status !== 'revoked');
        dev.error = ''; dev.loaded = true; failures = 0;
      } catch (e) {
        dev.error = e.message; dev.loaded = true; failures++;
      } finally {
        dev.busy = false; request = null; renderDevices(); syncModalStatus(); schedule();
      }
    })();
    return request;
  }

  async function removeOffline(d) {
    if (d.status === 'online' || dev.deleting[d.device_id]) return;
    if (!window.confirm('Удалить офлайн-устройство «' + d.name + '»? Его токен будет отозван. Для подключения понадобится новая регистрация.')) return;
    dev.deleting[d.device_id] = true; renderDevices();
    try {
      await api('/api/devices/' + encodeURIComponent(d.device_id) + '?offline_only=true', { method: 'DELETE' });
      forgetCreds(d.device_id);
      dev.list = dev.list.filter(x => x.device_id !== d.device_id);
      // Wait for a pre-existing refresh, then fetch after DELETE so a stale
      // pre-delete response cannot resurrect the removed row.
      if (request) await request;
      await loadDevices(true);
    } catch (e) {
      dev.error = e.message;
      // A connect can win the race with DELETE; re-read but retain the error.
      const message = e.message;
      if (request) await request;
      await loadDevices(true); dev.error = message;
    } finally {
      delete dev.deleting[d.device_id]; renderDevices(); schedule();
    }
  }

  // Каркас строится один раз: опрос раз в 3 с перерисовывает только список,
  // поэтому «+ Подключить» и раскрытое «О файле» не теряют фокус и состояние.
  function ensureUi() {
    const box = root();
    if (!box) return null;
    if (ui && ui.box === box && box.contains(ui.conn)) return ui;
    const conn = el('div', 'pl-gsec');
    const label = el('div', 'pl-glabel');
    const count = el('span', null, 'Подключение'); count.setAttribute('aria-live', 'polite');
    const add = el('button', 'pl-glink pl-glink--hover'); add.type = 'button'; add.id = 'plugins-connect';
    add.append(svg(ICON.plus, 14), document.createTextNode('Подключить'));
    add.addEventListener('click', openModal);
    label.append(count, add);
    const list = el('section', 'pl-group'); list.id = 'plugins-device-list';
    conn.append(label, list);
    const dl = el('div', 'pl-dlsec'); dl.id = 'plugins-download';
    box.replaceChildren(conn, dl);
    ui = { box, conn, count, list, dl, key: '', dlKey: '' };
    return ui;
  }

  const online = () => dev.list.filter(d => d.status === 'online');

  function deviceRow(d) {
    const on = d.status === 'online';
    const row = el('div', 'pl-row' + (on ? '' : ' is-off')); row.dataset.id = d.device_id;
    const ic = osIcon(d.platform, 'pl-os--tile');
    const dot = el('span', 'pl-dot' + (on ? ' is-on' : '')); dot.title = on ? 'Онлайн' : 'Офлайн';
    ic.append(dot);
    const info = el('div', 'pl-row__info');
    const name = el('div', 'pl-row__name', d.name || 'Устройство'); name.title = (d.name ? d.name + ' · ' : '') + d.device_id;
    const m = meta([PLATFORM_LABEL[d.platform] || d.platform, on ? null : 'офлайн', on && d.version ? 'v' + d.version : null]);
    const r = release();
    if (on && d.update_available && r) {
      const u = el('a', 'pl-upd'); u.href = r.download_url; u.rel = 'noopener';
      u.title = 'Скачать обновление ' + r.version;
      u.append(svg(ICON.up, 12), document.createTextNode(r.version));
      m.append(u);
    }
    info.append(name, m);
    const act = el('div', 'pl-row__act');
    if (!on) {
      const busy = !!dev.deleting[d.device_id];
      const del = iconBtn(ICON.trash, busy ? 'Удаление…' : 'Удалить устройство и отозвать токен');
      del.dataset.deleteDevice = d.device_id; del.disabled = busy;
      del.addEventListener('click', () => removeOffline(d));
      act.append(del);
    }
    row.append(ic, info, act);
    return row;
  }

  function renderDevices() {
    const u = ensureUi();
    if (!u) return;
    const r = release();
    const key = JSON.stringify([dev.loaded, dev.error, dev.showOffline, dev.deleting, r && r.version,
      dev.list.map(d => [d.device_id, d.name, d.platform, d.status, d.version, d.update_available, d.created_at])]);
    if (key === u.key) return;
    u.key = key;
    const on = online();
    const off = dev.list.filter(d => d.status !== 'online').sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
    const count = 'Подключение' + (dev.list.length ? ' · ' + (on.length ? on.length + ' онлайн' : 'все офлайн') : '');
    if (u.count.textContent !== count) u.count.textContent = count;
    u.conn.classList.toggle('is-empty', dev.loaded && !dev.list.length);

    const items = [];
    if (dev.error) items.push(el('div', 'pl-empty pl-empty--err', dev.error));
    if (!dev.loaded) items.push(el('div', 'pl-empty', 'Загрузка устройств…'));
    else if (!dev.list.length) { if (!dev.error) items.push(el('div', 'pl-empty', 'Устройств пока нет. Скачайте клиент и нажмите «Подключить».')); }
    else {
      on.forEach(d => items.push(deviceRow(d)));
      if (!on.length) items.push(el('div', 'pl-empty', 'Нет устройств онлайн. Запустите Device Bridge на ПК.'));
      if (off.length) {
        const tg = el('button', 'pl-more'); tg.type = 'button';
        tg.setAttribute('aria-expanded', String(dev.showOffline));
        tg.append(svg(ICON.chev, 14), document.createTextNode('Офлайн · ' + off.length));
        tg.addEventListener('click', () => { dev.showOffline = !dev.showOffline; renderDevices(); u.list.querySelector('.pl-more')?.focus(); });
        items.push(tg);
        if (dev.showOffline) off.forEach(d => items.push(deviceRow(d)));
      }
    }
    u.list.replaceChildren(...items);
  }

  // Одна всплывашка «О файле» и одно меню загрузки открыты одновременно.
  function closeFileInfo() {
    if (!rel.detOpen) return;
    const b = document.getElementById(rel.detOpen);
    if (b) {
      b.setAttribute('aria-expanded', 'false'); b.classList.remove('is-open');
      const p = document.getElementById(b.getAttribute('aria-controls')); if (p) p.hidden = true;
    }
    rel.detOpen = '';
  }
  function closeDownloadMenu(focus) {
    if (!downloadMenu) return;
    const { button, menu } = downloadMenu;
    menu.hidden = true; button.setAttribute('aria-expanded', 'false'); downloadMenu = null;
    if (focus && button.isConnected) button.focus();
  }
  // Всплывашка «О файле» не сдвигает экран: fixed-позиция, место выбирается
  // по факту — снизу от кнопки, если не влезает, то сверху; по горизонтали
  // сдвигается, чтобы не выйти за окно.
  function placeInfoPop(p, b) {
    const pad = 8, gap = 6, r = b.getBoundingClientRect();
    const vw = window.innerWidth, vh = window.innerHeight;
    p.style.left = '0px'; p.style.top = '0px';
    const w = p.offsetWidth, h = p.offsetHeight;
    let top = r.bottom + gap;
    if (top + h > vh - pad) {
      const above = r.top - gap - h;
      top = above >= pad ? above : Math.max(pad, vh - pad - h);
    }
    let left = r.left + r.width / 2 - w / 2;
    left = Math.min(Math.max(pad, left), Math.max(pad, vw - pad - w));
    p.style.top = Math.round(top) + 'px';
    p.style.left = Math.round(left) + 'px';
  }
  function repositionInfo() {
    if (!rel.detOpen) return;
    const b = document.getElementById(rel.detOpen);
    const p = b && document.getElementById(b.getAttribute('aria-controls'));
    if (b && p && !p.hidden) placeInfoPop(p, b);
  }
  document.addEventListener('scroll', repositionInfo, true);
  window.addEventListener('resize', repositionInfo);
  document.addEventListener('click', e => {
    if (downloadMenu && !downloadMenu.wrap.contains(e.target)) closeDownloadMenu(false);
    if (rel.detOpen && !e.target.closest('.pl-info')) closeFileInfo();
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (downloadMenu) { e.preventDefault(); e.stopImmediatePropagation(); closeDownloadMenu(true); }
    else if (rel.detOpen) {
      const b = document.getElementById(rel.detOpen);
      closeFileInfo(); b?.focus(); e.preventDefault(); e.stopImmediatePropagation();
    }
  }, true);

  function checksum(r, label) {
    if (typeof r.sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(r.sha256)) return null;
    const row = el('div', 'pl-det__sha');
    const code = el('code', null, r.sha256.slice(0, 8) + '…' + r.sha256.slice(-4)); code.title = r.sha256;
    const cp = iconBtn(ICON.copy, 'Скопировать SHA-256' + (label ? ' · ' + label : ''));
    cp.addEventListener('click', async () => {
      const ok = await copyText(r.sha256);
      cp.replaceChildren(svg(ok ? ICON.ok : ICON.copy, 15)); cp.title = ok ? 'Скопировано' : 'Не удалось скопировать';
      setTimeout(() => { if (cp.isConnected) { cp.replaceChildren(svg(ICON.copy, 15)); cp.title = 'Скопировать SHA-256'; } }, 1800);
    });
    row.append(el('span', null, label || 'SHA-256'), code, cp); return row;
  }
  function fileInfo(r, platform, variants) {
    const mac = platform === 'macos';
    const id = 'plugins-file-details' + (mac ? '-macos' : '');
    const wrap = el('span', 'pl-info');
    const b = el('button', 'pl-info__btn'); b.type = 'button'; b.id = id;
    b.title = 'О файле'; b.setAttribute('aria-label', 'О файле · ' + (mac ? 'macOS' : 'Windows'));
    const panel = 'plugins-file-panel' + (mac ? '-macos' : ''); b.setAttribute('aria-controls', panel);
    b.append(svg(ICON.info, 15));
    const p = el('div', 'pl-info__pop'); p.id = panel;
    if (mac) {
      for (const [key, text] of [['arm64', 'Apple Silicon'], ['x64', 'Intel']]) {
        const item = variants[key]; if (!item) continue;
        p.append(el('p', 'pl-info__file', text + ' · v' + item.version + (item.size ? ' · ' + mb(item.size) : '')));
        const sha = checksum(item, 'SHA-256'); if (sha) p.append(sha);
      }
      p.append(el('p', null, 'Распакуйте ZIP и перенесите DeviceBridge.app в «Программы». Сборка пока без подписи Apple Developer ID и notarization: после блокировки разрешите запуск в «Конфиденциальность и безопасность → Всё равно открыть». Для скриншотов разрешите «Запись экрана» и перезапустите клиент.'));
    } else {
      const sha = checksum(r); if (sha) p.append(sha);
      p.append(el('p', null, 'Клиент пока не подписан. Если Windows покажет SmartScreen, нажмите «Подробнее» → «Выполнить в любом случае».'));
    }
    const set = o => {
      if (o) { closeDownloadMenu(false); closeFileInfo(); }
      rel.detOpen = o ? id : ''; p.hidden = !o;
      b.setAttribute('aria-expanded', String(o)); b.classList.toggle('is-open', o);
    };
    p.hidden = rel.detOpen !== id; b.setAttribute('aria-expanded', String(!p.hidden)); b.classList.toggle('is-open', !p.hidden);
    b.addEventListener('click', e => { e.stopPropagation(); set(p.hidden); if (!p.hidden) placeInfoPop(p, b); });
    p.addEventListener('click', e => e.stopPropagation()); wrap.append(b, p); return wrap;
  }

  function macDownload(variants, compact) {
    const wrap = el('div', 'pl-c__action' + (compact ? ' pl-c__action--compact' : ''));
    const b = btn('Скачать для macOS', 'pl-btn--primary pl-c__btn', ICON.dl);
    b.id = compact ? 'plugins-download-mac-modal' : 'plugins-download-mac';
    b.setAttribute('aria-haspopup', 'menu'); b.setAttribute('aria-expanded', 'false');
    const menu = el('div', 'pl-c__menu'); menu.id = b.id + '-menu'; menu.hidden = true;
    menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', 'Процессор Mac');
    b.setAttribute('aria-controls', menu.id);
    const down = svg('m6 9 6 6 6-6', 14); down.classList.add('pl-c__chev'); b.append(down);
    for (const [arch, text, hint] of [['arm64', 'Apple Silicon', 'M-серия'], ['x64', 'Intel', 'x86_64']]) {
      const r = variants[arch]; if (!r) continue;
      const a = el('a', 'pl-c__option'); a.href = r.download_url; a.rel = 'noopener'; a.tabIndex = -1;
      a.id = 'plugins-download-mac-' + (arch === 'arm64' ? 'arm' : 'x64') + (compact ? '-modal' : '');
      a.setAttribute('role', 'menuitem'); a.dataset.arch = arch;
      const textBox = el('span', 'pl-c__option-info');
      textBox.append(el('span', 'pl-c__option-title', text + (arch === 'arm64' ? ' (M-серия)' : '')),
        el('span', 'pl-c__option-meta', ['v' + r.version, r.size ? mb(r.size) : '', r.prerelease ? 'Preview' : hint].filter(Boolean).join(' · ')));
      a.append(textBox, svg(ICON.dl, 15));
      a.addEventListener('click', () => closeDownloadMenu(false)); menu.append(a);
    }
    const options = () => [...menu.querySelectorAll('[role="menuitem"]')];
    const open = focusLast => {
      closeDownloadMenu(false); closeFileInfo(); menu.classList.remove('is-up'); menu.hidden = false;
      b.setAttribute('aria-expanded', 'true'); downloadMenu = { button: b, menu, wrap };
      const bounds = b.closest('.pl-wrap')?.getBoundingClientRect();
      const bottom = Math.min(window.innerHeight, bounds?.bottom || window.innerHeight);
      if (menu.getBoundingClientRect().bottom > bottom - 12) menu.classList.add('is-up');
      const items = options(); (focusLast ? items.at(-1) : items[0])?.focus({ preventScroll: true });
    };
    b.addEventListener('click', e => { e.stopPropagation(); if (downloadMenu?.button === b) closeDownloadMenu(false); else open(false); });
    b.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); open(e.key === 'ArrowUp'); }
    });
    menu.addEventListener('keydown', e => {
      const items = options(); const at = items.indexOf(document.activeElement);
      const direction = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (direction || e.key === 'Home' || e.key === 'End') {
        e.preventDefault(); const next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1 : (at + direction + items.length) % items.length;
        items[next]?.focus();
      } else if (e.key === 'Tab') closeDownloadMenu(false);
    });
    wrap.append(b, menu); return wrap;
  }

  function renderDownload() {
    const u = ensureUi(); if (!u || !rel.data) return;
    const r = release(), mac = macReleases();
    const key = JSON.stringify([r, mac, rel.data.error]); if (key === u.dlKey) return; u.dlKey = key;
    closeDownloadMenu(false); closeFileInfo();
    const label = el('div', 'pl-glabel'); label.append(el('span', null, 'Скачать клиент'));
    const winRow = el('div', 'pl-c__row'); winRow.dataset.platform = 'windows';
    const card = el('section', 'pl-group pl-c');
    const main = el('div', 'pl-c__main'), info = el('div', 'pl-c__info');
    const title = el('div', 'pl-c__title', 'Device Bridge для Windows'); info.append(title);
    main.append(osIcon('windows', 'pl-os--big'), info);
    if (r) {
      title.append(fileInfo(r, 'windows'));
      info.append(meta(['v' + r.version, r.size ? mb(r.size) : '', shortDate(r.published_at), r.stale ? 'Данные из кеша' : '']));
      const a = el('a', 'pl-btn pl-btn--primary pl-c__btn'); a.href = r.download_url; a.rel = 'noopener'; a.id = 'plugins-download-win';
      a.append(svg(ICON.dl, 15), document.createTextNode('Скачать для Windows')); main.append(a);
    } else info.append(meta([rel.data.error ? 'Не удалось получить версию, попробуйте позже' : 'Сборка пока недоступна']));
    winRow.append(main); card.append(winRow);
    if (rel.data.platforms?.macos || mac.arm64 || mac.x64) {
      const macRow = el('div', 'pl-c__row'); macRow.dataset.platform = 'macos';
      const row = el('div', 'pl-c__main'), mi = el('div', 'pl-c__info');
      const mt = el('div', 'pl-c__title', 'Device Bridge для macOS'); mi.append(mt);
      row.append(osIcon('macos', 'pl-os--big'), mi);
      const variants = [mac.arm64, mac.x64].filter(Boolean);
      if (variants.length) {
        mt.append(fileInfo(variants[0], 'macos', mac));
        const versions = [...new Set(variants.map(x => x.version))];
        mi.append(meta([versions.length === 1 ? 'v' + versions[0] : 'Разные версии для процессоров',
          variants.some(x => x.prerelease) ? (variants.every(x => x.prerelease) ? 'Preview' : 'Есть preview') : '',
          shortDate(variants[0].published_at), variants.some(x => x.stale) ? 'Данные из кеша' : '']));
        row.append(macDownload(mac));
      } else mi.append(meta([rel.data.error ? 'Не удалось получить версию, попробуйте позже' : 'Сборка пока недоступна']));
      macRow.append(row); card.append(macRow);
    }
    u.dl.replaceChildren(label, card);
  }

  /* ── Registration modal ────────────────────────────────────── */
  function closeModal() {
    if (!modal) return;
    clearTimeout(pollTimer); pollTimer = null;
    document.removeEventListener('keydown', onKey, true);
    closeDownloadMenu(false);
    modal.remove(); modal = null; fillModalDl = null;
    const add = document.getElementById('plugins-connect');
    if (add) add.focus();
    schedule();
  }

  function onKey(e) { if (e.key === 'Escape' && modal && !modal.dataset.busy) { e.stopPropagation(); closeModal(); } }

  function shell(title) {
    const ov = el('div', 'modal-overlay pl-modal'); ov.id = 'plugins-register-modal';
    const card = el('div', 'modal-card pl-modal__card');
    card.setAttribute('role', 'dialog'); card.setAttribute('aria-modal', 'true'); card.setAttribute('aria-label', title);
    const grip = el('div', 'plm-grip'); grip.setAttribute('aria-hidden', 'true');
    const h = el('div', 'modal-header');
    const close = el('button', 'modal-close'); close.type = 'button'; close.setAttribute('aria-label', 'Закрыть');
    close.append(svg(ICON.close, 16)); close.addEventListener('click', () => { if (!ov.dataset.busy) closeModal(); });
    h.append(el('h3', null, title), close);
    const body = el('div', 'modal-body'), foot = el('div', 'modal-footer');
    card.append(grip, h, body, foot); ov.append(card);
    ov.addEventListener('mousedown', e => { if (e.target === ov && !ov.dataset.busy) closeModal(); });
    return { ov, body, foot };
  }

  function openModal() {
    if (modal) return;
    const creds = savedCreds();
    if (creds) showToken(creds, true); else showForm();
    document.addEventListener('keydown', onKey, true);
    loadRelease();
  }

  function mount(s) {
    if (modal) modal.replaceWith(s.ov); else document.body.append(s.ov);
    modal = s.ov;
  }

  function label(text) { const l = el('div', 'plm-label'); l.append(el('span', null, text)); return l; }
  const defaultName = k => (PLATFORM_LABEL[k] || 'My') + (MOBILE_PLATFORMS[k] ? ' device' : ' desktop');

  function showForm(preset) {
    clearTimeout(pollTimer); pollTimer = null;
    const s = shell('Подключить устройство');
    let platform = PLATFORM_LABEL[preset] ? preset : detectPlatform();
    const form = el('form', 'plm-form'); form.noValidate = true; form.id = 'pl-reg-form';
    const seg = el('div', 'plm-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-label', 'Платформа');
    const note = el('div', 'plm-note'); note.hidden = true;
    const nameIn = el('input', 'plm-input'); nameIn.id = 'pl-dev-name'; nameIn.maxLength = 128; nameIn.required = true; nameIn.autocomplete = 'off';
    nameIn.setAttribute('aria-label', 'Имя устройства');
    nameIn.value = defaultName(platform);
    const pick = k => {
      if (nameIn.value === defaultName(platform)) nameIn.value = defaultName(k);
      platform = k;
      seg.querySelectorAll('.plm-seg__i').forEach(b => {
        const on = b.dataset.p === k; b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1;
      });
      note.textContent = BUILT[k] ? '' : 'Клиента для ' + PLATFORM_LABEL[k] + ' пока нет';
      note.hidden = !!BUILT[k];
    };
    const keys = Object.keys(PLATFORM_LABEL);
    keys.forEach(k => {
      const b = el('button', 'plm-seg__i'); b.type = 'button'; b.dataset.p = k; b.setAttribute('role', 'radio');
      b.append(osIcon(k), el('span', null, PLATFORM_LABEL[k]));
      b.addEventListener('click', () => pick(k));
      b.addEventListener('keydown', e => {
        const dir = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
        if (!dir) return;
        e.preventDefault();
        const next = keys[(keys.indexOf(platform) + dir + keys.length) % keys.length];
        pick(next); seg.querySelector('[data-p="' + next + '"]').focus();
      });
      seg.append(b);
    });
    const err = el('div', 'plm-err'); err.hidden = true; err.setAttribute('role', 'alert');
    form.append(label('Платформа'), seg, note, label('Имя'), nameIn, err);
    s.body.append(form);
    pick(platform);
    const cancel = btn('Отмена', 'pl-btn--ghost'); cancel.addEventListener('click', closeModal);
    const ok = btn('Получить токен', 'pl-btn--primary'); ok.type = 'submit'; ok.setAttribute('form', 'pl-reg-form');
    s.foot.append(cancel, ok);
    const lock = on => { ok.disabled = cancel.disabled = nameIn.disabled = on; seg.querySelectorAll('button').forEach(b => { b.disabled = on; }); };
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const name = nameIn.value.trim();
      if (!name || name.length > 128) { err.textContent = 'Имя должно содержать от 1 до 128 символов.'; err.hidden = false; nameIn.focus(); return; }
      if (s.ov.dataset.busy) return;
      s.ov.dataset.busy = '1'; lock(true);
      ok.textContent = 'Получаем токен…'; err.hidden = true;
      try {
        const data = await api('/api/devices', { method: 'POST', body: JSON.stringify({ name, platform }) });
        if (typeof data.device_id !== 'string' || !data.device_id || typeof data.token !== 'string' || !data.token)
          throw new Error('Неожиданный ответ сервера. Обновите список: устройство могло создаться.');
        storeCreds(data.device_id, data.token);
        delete s.ov.dataset.busy;
        showToken({ deviceId: data.device_id, token: data.token, name, platform }, false);
        loadDevices(true);
      } catch (ex) {
        delete s.ov.dataset.busy;
        lock(false); ok.textContent = 'Получить токен';
        err.textContent = ex.message; err.hidden = false;
      }
    });
    mount(s);
    nameIn.focus(); nameIn.select();
  }

  function showToken(creds, reopened) {
    const s = shell(reopened ? 'Токен устройства' : 'Устройство добавлено');
    s.ov.dataset.deviceId = creds.deviceId;
    const known = dev.list.find(d => d.device_id === creds.deviceId);
    const platform = creds.platform || (known && known.platform) || detectPlatform();

    const g = el('section', 'pl-group plm-dev');
    const row = el('div', 'pl-row'); row.id = 'pl-reg-row';
    const ic = osIcon(platform, 'pl-os--tile'); ic.append(el('span', 'pl-dot'));
    const info = el('div', 'pl-row__info');
    const n = el('div', 'pl-row__name', creds.name || (known && known.name) || 'Устройство'); n.title = creds.deviceId;
    const status = el('div', 'pl-row__meta plm-status'); status.setAttribute('aria-live', 'polite');
    info.append(n, status);
    row.append(ic, info); g.append(row);

    // Скрытое состояние: заглушка фиксированной длины, а не обрезанный секрет.
    const MASK = '\u2022'.repeat(16);
    const box = el('div', 'plm-tok');
    const tok = el('code', 'plm-tok__in'); tok.id = 'pl-dev-token'; tok.tabIndex = 0; tok.setAttribute('aria-label', 'Токен устройства');
    const eye = el('button', 'plm-tok__eye'); eye.type = 'button';
    const setMasked = m => {
      tok.textContent = m ? MASK : creds.token; tok.dataset.masked = m ? '1' : '0';
      eye.replaceChildren(svg(m ? ICON.eye : ICON.eyeOff, 16));
      eye.title = m ? 'Показать' : 'Скрыть'; eye.setAttribute('aria-label', eye.title);
    };
    eye.addEventListener('click', () => setMasked(tok.dataset.masked === '0'));
    setMasked(true);
    box.append(tok, eye);
    const copy = btn('', 'pl-btn--primary plm-tok__copy'); copy.id = 'pl-copy-token';
    const copyLabel = el('span', null, 'Копировать');
    copy.append(svg(ICON.copy, 15), copyLabel);
    copy.addEventListener('click', async () => {
      const ok = await copyText(creds.token);
      if (!ok) { setMasked(false); tok.focus(); window.getSelection()?.selectAllChildren(tok); }
      copyLabel.textContent = ok ? 'Скопировано' : 'Выделено, нажмите Ctrl+C';
      copy.classList.toggle('is-ok', ok); copy.firstChild.replaceWith(svg(ok ? ICON.ok : ICON.copy, 15));
      setTimeout(() => {
        if (!copy.isConnected) return;
        copyLabel.textContent = 'Копировать'; copy.classList.remove('is-ok'); copy.firstChild.replaceWith(svg(ICON.copy, 15));
      }, 1800);
    });
    const tokRow = el('div', 'plm-tokrow'); tokRow.append(box, copy);

    const steps = el('ol', 'plm-steps'); steps.id = 'pl-reg-steps';
    ['Откройте Device Bridge на ПК', 'Вставьте токен и нажмите «Подключить»'].forEach(t => steps.append(el('li', null, t)));
    const dl = el('div', 'plm-dl'); dl.id = 'pl-reg-dl';
    const fillDl = () => {
      if (dl.childElementCount || !BUILT[platform]) return;
      if (platform === 'macos') {
        const mac = macReleases();
        if (mac.arm64 || mac.x64) dl.append(macDownload(mac, true));
      } else {
        const r = release(); if (!r) return;
        const a = el('a', 'pl-link'); a.href = r.download_url; a.rel = 'noopener';
        a.append(svg(ICON.dl, 14), document.createTextNode('Скачать клиент'));
        dl.append(el('span', null, 'Нет клиента?'), a, el('span', 'plm-muted', 'v' + r.version));
      }
    };
    fillModalDl = fillDl;
    s.body.append(g, label('Токен'), tokRow,
      el('p', 'plm-hint', 'Действует 30 дней и хранится только в этой вкладке. Не\u00a0отправляйте его в чат.'), steps, dl);
    if (reopened) {
      const again = btn('Новое устройство', 'pl-btn--ghost');
      again.addEventListener('click', () => showForm(platform));
      s.foot.append(again);
    }
    const done = btn('Готово'); done.id = 'pl-reg-done'; done.addEventListener('click', closeModal);
    s.foot.append(done);
    mount(s);
    syncModalStatus();
    schedule();
    copy.focus();
  }

  function syncModalStatus() {
    const row = document.getElementById('pl-reg-row');
    if (!row || !modal) return;
    const d = dev.list.find(x => x.device_id === modal.dataset.deviceId);
    const on = !dev.error && !!d && d.status === 'online';
    const state = dev.error ? 'err' : on ? 'on' : 'wait';
    row.dataset.state = state;
    row.querySelector('.pl-dot').className = 'pl-dot is-' + state;
    const st = row.querySelector('.plm-status');
    const text = on ? 'Подключено' : dev.error ? 'Нет связи с сервером, повторяем…' : 'Ждём подключения клиента…';
    if (st.textContent !== text) st.textContent = text;
    const steps = document.getElementById('pl-reg-steps');
    if (steps) steps.hidden = on;
    const dl = document.getElementById('pl-reg-dl');
    if (dl) { if (fillModalDl) fillModalDl(); dl.hidden = on || !dl.childElementCount; }
    // Одна основная кнопка: пока ждём — «Копировать», после подключения — «Готово».
    const done = document.getElementById('pl-reg-done');
    if (done) done.classList.toggle('pl-btn--primary', on);
    const copy = document.getElementById('pl-copy-token');
    if (copy) copy.classList.toggle('pl-btn--primary', !on);
  }

  document.addEventListener('visibilitychange', () => {
    if (active()) loadDevices(true); else { clearTimeout(pollTimer); pollTimer = null; }
  });
  window.addEventListener('online', () => { if (active()) { loadDevices(true); loadRelease(); } });
  window.addEventListener('focus', () => { if (active()) loadDevices(true); });
  const view = document.getElementById('view-plugins');
  if (view) new MutationObserver(() => {
    if (active()) schedule(); else { clearTimeout(pollTimer); pollTimer = null; }
  }).observe(view, { attributes: true, attributeFilter: ['class'] });

  window.PluginsPanel = {
    open() { if (!dev.loaded) renderDevices(); loadRelease(); return loadDevices(dev.loaded); },
    reload() { loadRelease(true); return loadDevices(false); },
  };
})();