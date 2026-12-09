// palette.js — персональная цветовая палитра пользователя.
//
// Модель (по договорённости): красим ПОКА только базовый акцент --accent.
// Из одного тона генерим согласованные производные (--accent-hover,
// --accent-muted, --text-on-accent). Хранится ОДНА палитра; в тёмной теме
// тон пересчитывается программно (инверсия светлоты в HSL), чтобы
// бренд-оттенок оставался узнаваемым и юзер настраивал один раз.
//
// Слои применения:
//   1) window.__USER_PALETTE__ — gateway кладёт значение из БД в chat.html,
//      поэтому любой браузер сразу открывается в цвете пользователя.
//   2) localStorage('user_palette', с uid) — кэш для страниц без (1).
//   3) GET /api/preferences — сверка: без (1), при возврате на вкладку.
//   4) PUT /api/preferences (Redis+БД) — на "Сохранить"; storage-событие
//      переносит цвет в другие вкладки этого браузера.
//
// Публичный API window.UserPalette: applyFromStorage(), syncFromServer(),
// setAccent(hex, {preview}), save(), reset(), revert(), isDirty(), onThemeChange().
(function () {
  const root = document.documentElement;
  const LS_KEY = 'user_palette';

  // Дефолтный беж — совпадает с :root в theme.css (--accent light).
  const DEFAULT_ACCENT = '#8b4513';

  // ── цветовые утилиты ─────────────────────────────────────────────
  function clamp(v, a, b) { return Math.min(b, Math.max(a, v)); }

  function hexToRgb(hex) {
    let h = String(hex || '').trim().replace('#', '');
    if (h.length === 3) h = h.split('').map(c => c + c).join('');
    const n = parseInt(h, 16);
    if (isNaN(n) || h.length !== 6) return null;
    return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
  }

  function rgbToHex(r, g, b) {
    const to = (x) => clamp(Math.round(x), 0, 255).toString(16).padStart(2, '0');
    return '#' + to(r) + to(g) + to(b);
  }

  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    let h, s, l = (max + min) / 2;
    if (max === min) { h = s = 0; }
    else {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      switch (max) {
        case r: h = (g - b) / d + (g < b ? 6 : 0); break;
        case g: h = (b - r) / d + 2; break;
        default: h = (r - g) / d + 4;
      }
      h /= 6;
    }
    return { h: h * 360, s: s * 100, l: l * 100 };
  }

  function hslToRgb(h, s, l) {
    h /= 360; s /= 100; l /= 100;
    let r, g, b;
    if (s === 0) { r = g = b = l; }
    else {
      const hue2rgb = (p, q, t) => {
        if (t < 0) t += 1;
        if (t > 1) t -= 1;
        if (t < 1 / 6) return p + (q - p) * 6 * t;
        if (t < 1 / 2) return q;
        if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
        return p;
      };
      const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
      const p = 2 * l - q;
      r = hue2rgb(p, q, h + 1 / 3);
      g = hue2rgb(p, q, h);
      b = hue2rgb(p, q, h - 1 / 3);
    }
    return { r: r * 255, g: g * 255, b: b * 255 };
  }

  function hexToHsl(hex) {
    const rgb = hexToRgb(hex);
    if (!rgb) return null;
    return rgbToHsl(rgb.r, rgb.g, rgb.b);
  }

  function hslToHex(h, s, l) {
    const { r, g, b } = hslToRgb(h, s, l);
    return rgbToHex(r, g, b);
  }

  // Контрастный текст на акценте: по относительной яркости.
  function textOn(hex) {
    const rgb = hexToRgb(hex);
    if (!rgb) return '#ffffff';
    const lum = (0.299 * rgb.r + 0.587 * rgb.g + 0.114 * rgb.b) / 255;
    return lum > 0.6 ? '#0d0d0d' : '#ffffff';
  }

  // ── генерация набора токенов из одного акцента ───────────────────
  // theme: 'light' | 'dark'. В dark инвертируем светлоту (H,S держим),
  // чтобы тот же тон читался на тёмном фоне.
  // Карта нейтральных токенов относительно эталонного акцента #8b4513 (H=25).
  // dH — сдвиг Hue от акцента (беж чуть желтее рыжего); s — целевая
  // насыщенность (мягкая, 14..23%); lL — светлота в light, lD — в dark.
  // Значения выведены из дефолтных беж/тёмных токенов theme.css: при H=25
  // генератор воспроизводит исходную гамму 1:1.
  const NEUTRALS = [
    // key,             dH,   s,    lL,    lD
    ['--bg',            15.0, 23.1, 97.5,  5.1],
    ['--surface2',      11.0, 17.2, 94.3,  10.2],
    ['--surface3',      11.0, 21.7, 91.0,  13.3],
    ['--border',        10.0, 16.2, 85.5,  16.5],
    ['--border-light',  11.0, 21.7, 91.0,  13.3],
    ['--sidebar-bg',    11.0, 17.2, 94.3,  6.7],
    ['--sidebar-hover', 10.0, 20.7, 88.6,  11.8],
    ['--sidebar-active',13.6, 17.1, 83.9,  14.5],
    ['--input-border',  11.9, 14.3, 82.2,  18.0],
    ['--surface',       11.0, 12.0, 99.0,  7.8],
  ];

  // H/S/L акцента, который реально попадёт в --accent для темы.
  // Нужен и buildTokens, и карте пикера (paletteUI), чтобы карта
  // показывала ровно те цвета, что получит интерфейс.
  function effectiveHsl(h, s, l, theme) {
    if (theme === 'dark') return { h, s: clamp(s, 25, 90), l: clamp(100 - l, 45, 78) };
    return { h, s, l: clamp(l, 22, 55) };
  }

  function buildTokens(accentHex, theme) {
    const hsl = hexToHsl(accentHex) || hexToHsl(DEFAULT_ACCENT);
    const hue = hsl.h; // исходный тон юзера — от него строим всю нейтральную гамму.
    const { h, s, l } = effectiveHsl(hsl.h, hsl.s, hsl.l, theme);

    const base = hslToHex(h, s, l);
    const hover = hslToHex(h, s, clamp(theme === 'dark' ? l - 8 : l - 6, 5, 92));
    const muted = hslToHex(h, clamp(s - 12, 0, 100),
                           clamp(theme === 'dark' ? l - 4 : l + 18, 5, 92));

    const out = {
      '--accent': base,
      '--accent-hover': hover,
      '--accent-muted': muted,
      '--text-on-accent': textOn(base),
      '--input-focus': base,
    };

    // Нейтрали: тот же тон (hue + dH), мягкая насыщенность, фикс светлота.
    // В dark снижаем s (тёмный фон легче уходит в цвет) — тонируем слабее.
    const dark = (theme === 'dark');
    for (const [key, dH, sN, lL, lD] of NEUTRALS) {
      const hN = ((hue + dH) % 360 + 360) % 360;
      const sVal = dark ? clamp(sN * 0.5, 0, 100) : sN;
      const lVal = dark ? lD : lL;
      out[key] = hslToHex(hN, sVal, lVal);
    }

    return out;
  }


  // ── применение к DOM ─────────────────────────────────────────────
  function currentTheme() {
    return root.getAttribute('data-theme') || 'light';
  }

  // Текущий "исходный" акцент, который выбрал юзер (light-эталон).
  let accentHex = DEFAULT_ACCENT;

  function applyTokens(accent) {
    const theme = currentTheme();
    const tokens = buildTokens(accent, theme);
    for (const k in tokens) root.style.setProperty(k, tokens[k]);
  }

  function clearTokens() {
    ['--accent', '--accent-hover', '--accent-muted', '--text-on-accent',
     '--bg', '--surface', '--surface2', '--surface3', '--border',
     '--border-light', '--sidebar-bg', '--sidebar-hover', '--sidebar-active',
     '--input-border', '--input-focus']
      .forEach(k => root.style.removeProperty(k));
  }

  // ── хранилище ────────────────────────────────────────────────────
  // Кэш браузера помечен id пользователя: на общем компьютере чужой цвет
  // не подхватится. Источник истины — сервер, кэш нужен только для первого
  // кадра там, где gateway не подставил палитру (editor.html, сбой auth).
  const UID = (window.__USER_ID__ != null) ? String(window.__USER_ID__) : null;

  function loadLocal() {
    try {
      const raw = localStorage.getItem(LS_KEY);
      if (!raw) return null;
      const p = JSON.parse(raw);
      if (!p || !p['--accent']) return null;
      if (UID && p.uid != null && String(p.uid) !== UID) return null;
      return p['--accent'];
    } catch (e) { return null; }
  }

  function saveLocal(accent) {
    try {
      const v = { '--accent': accent };
      if (UID) v.uid = UID;
      localStorage.setItem(LS_KEY, JSON.stringify(v));
    } catch (e) { /* приватный режим и т.п. */ }
  }

  function clearLocal() {
    try { localStorage.removeItem(LS_KEY); } catch (e) {}
  }

  // Последний цвет, подтверждённый сервером (null — цвет по умолчанию).
  // Всё, что отличается от него, — несохранённый предпросмотр.
  let savedHex = null;
  let lastSync = 0;

  function fire(accent) {
    document.dispatchEvent(new CustomEvent('palette:changed', { detail: { accent } }));
  }

  // Применить сохранённое значение (с сервера, из другой вкладки).
  // Несохранённый предпросмотр не перетираем.
  function adoptSaved(a) {
    const dirty = isDirty();
    savedHex = a || null;
    if (dirty) return;
    if (a) { accentHex = a; applyTokens(a); }
    else { accentHex = DEFAULT_ACCENT; clearTokens(); }
    fire(accentHex);
  }

  function isDirty() {
    return (accentHex || DEFAULT_ACCENT).toLowerCase() !== (savedHex || DEFAULT_ACCENT).toLowerCase();
  }

  // ── публичный API ────────────────────────────────────────────────
  // Синхронно на старте — до первого рендера (см. inline-вызов в head).
  function applyFromStorage() {
    const a = loadLocal();
    if (a) { accentHex = a; savedHex = a; applyTokens(a); }
  }

  // Сверка с сервером. Обновляет и localStorage.
  async function syncFromServer() {
    lastSync = Date.now();
    try {
      const r = await fetch('/api/preferences', { credentials: 'same-origin' });
      if (!r.ok) return;
      const data = await r.json();
      const a = ((data && data.palette) || {})['--accent'] || null;
      if (a) saveLocal(a); else clearLocal();
      if (a !== savedHex) adoptSaved(a);
    } catch (e) { /* не критично: останется текущий цвет */ }
  }

  // preview=true — только визуально (движение ползунка), без записи.
  function setAccent(hex, opts) {
    const rgb = hexToRgb(hex);
    if (!rgb) return;
    accentHex = hex;
    applyTokens(hex);
    if (!opts || !opts.preview) saveLocal(hex);
  }

  // Сохранить на сервер (Redis+БД). Кэш браузера — только после успеха,
  // иначе этот браузер показывал бы цвет, которого нет на других.
  async function save() {
    const hex = accentHex;
    try {
      const r = await fetch('/api/preferences', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ palette: { '--accent': hex } }),
      });
      if (!r.ok) return false;
      savedHex = hex;
      saveLocal(hex);
      return true;
    } catch (e) { return false; }
  }

  // Сброс к дефолтному бежу (на сервере и локально).
  async function reset() {
    accentHex = DEFAULT_ACCENT;
    clearTokens();
    fire(DEFAULT_ACCENT);
    try {
      const r = await fetch('/api/preferences', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ palette: {} }),
      });
      if (!r.ok) return false;
      savedHex = null;
      clearLocal();
      return true;
    } catch (e) { return false; }
  }

  // Отменить несохранённый предпросмотр: вернуть сохранённый цвет.
  function revert() {
    if (!isDirty()) return false;
    if (savedHex) { accentHex = savedHex; applyTokens(savedHex); }
    else { accentHex = DEFAULT_ACCENT; clearTokens(); }
    fire(accentHex);
    return true;
  }

  // При переключении light/dark пересчитать токены под новую тему.
  // ВАЖНО: пересчитываем ДЛЯ ЛЮБОГО акцента, включая дефолтный.
  // Раньше была жёсткая завязка accentHex !== DEFAULT_ACCENT: если юзер
  // ничего не менял (либо выбрал цвет, равный дефолту), токены
  // не пересчитывались — и сайдбары/чаты оставались со старой гаммой.
  function onThemeChange() {
    if (accentHex) applyTokens(accentHex);
    else clearTokens();
  }

  function getAccent() { return accentHex; }

  window.UserPalette = {
    applyFromStorage,
    syncFromServer,
    setAccent,
    getAccent,
    save,
    reset,
    revert,
    isDirty,
    getSaved: () => savedHex,
    onThemeChange,
    DEFAULT_ACCENT,
    currentTheme,
    _util: { hexToHsl, hslToHex, hexToRgb, rgbToHex, effectiveHsl },
  };

  // Старт (скрипт в head, до body-рендера). Палитра из шаблона — это
  // значение из БД, оно главнее кэша браузера. Без неё (editor.html, сбой
  // auth) берём кэш и сверяемся с сервером после загрузки.
  const SSR = window.__USER_PALETTE__;
  if (SSR && typeof SSR === 'object') {
    const a = SSR['--accent'] || null;
    if (a) { accentHex = a; savedHex = a; applyTokens(a); saveLocal(a); }
    else clearLocal();
    lastSync = Date.now();
  } else {
    applyFromStorage();
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', syncFromServer, { once: true });
    else syncFromServer();
  }

  // Цвет сменили в другой вкладке этого браузера.
  window.addEventListener('storage', (e) => {
    if (e.key !== LS_KEY) return;
    adoptSaved(e.newValue ? loadLocal() : null);
  });

  // Цвет могли сменить на другом устройстве: сверяемся, когда вкладка
  // снова видна, но не чаще раза в минуту.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && Date.now() - lastSync > 60000) syncFromServer();
  });
})();
