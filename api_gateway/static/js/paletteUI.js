// paletteUI.js — UI цветовой палитры в профиле.
// Строит выпадашку внутри #palette-mount (в profile-body). Управление —
// 2D-пикер: кастомная белая точка (knob) на прямоугольной карте с dot-grid.
//   ось X → Hue (0..360)
//   ось Y → Saturation (верх — насыщеннее, низ — блёклее)
// L держим из эталонного бежа, чтобы гамма оставалась «в характере» бренда.
// Реакция ТОЛЬКО при захвате точки (pointerdown, пока зажато).
// Никаких hover-анимаций — на простое наведение мышки карта не реагирует.
(function () {
  const P = window.UserPalette;
  if (!P) return;

  const mount = document.getElementById('palette-mount');
  if (!mount) return;

  // L эталона (беж #8b4513) — держим при движении по H/S.
  const baseHsl = P._util.hexToHsl(P.DEFAULT_ACCENT); // {h,s,l}

  // Диапазон насыщенности по вертикали (верх → низ).
  const S_MAX = 85;
  const S_MIN = 12;

  mount.innerHTML = [
    '<div class="palette-section" id="palette-section">',
    '  <button class="palette-toggle" id="palette-toggle" type="button" aria-expanded="false">',
    '    <span class="palette-swatch" id="palette-swatch"></span>',
    '    <span>Цвет интерфейса</span>',
    '    <svg class="palette-chevron" viewBox="0 0 20 20" fill="none">',
    '      <path d="M5 8l5 5 5-5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    '    </svg>',
    '  </button>',
    '  <div class="palette-pop">',
    '    <div class="palette-card">',
    '      <div class="palette-field" id="palette-field">',
    '        <canvas class="palette-map" id="palette-map" width="240" height="100" aria-hidden="true"></canvas>',
    '        <div class="palette-dots" id="palette-dots"></div>',
    '        <div class="palette-blob" id="palette-blob"></div>',
    '        <div class="palette-knob" id="palette-knob"></div>',
    '      </div>',
    '      <div class="palette-card-inner">',
    '        <div class="palette-preview-row">',
    '          <div class="palette-preview-chip" id="palette-chip"></div>',
    '          <div class="palette-preview-meta">',
    '            <span class="palette-preview-title">Акцент интерфейса</span>',
    '            <span class="palette-preview-hex" id="palette-hex">#8b4513</span>',
    '          </div>',
    '        </div>',
    '        <div class="palette-actions">',
    '          <button class="palette-btn palette-btn-save" id="palette-save" type="button">Сохранить</button>',
    '          <button class="palette-btn palette-btn-reset" id="palette-reset" type="button">Сбросить</button>',
    '        </div>',
    '      </div>',
    '    </div>',
    '  </div>',
    '</div>',
  ].join('');

  const section = document.getElementById('palette-section');
  const toggle  = document.getElementById('palette-toggle');
  const field   = document.getElementById('palette-field');
  const dots    = document.getElementById('palette-dots');
  const blob    = document.getElementById('palette-blob');
  const knob    = document.getElementById('palette-knob');
  const swatch  = document.getElementById('palette-swatch');
  const chip    = document.getElementById('palette-chip');
  const hexEl   = document.getElementById('palette-hex');
  const saveBtn = document.getElementById('palette-save');
  const resetBtn= document.getElementById('palette-reset');
  const mapEl   = document.getElementById('palette-map');

  function clamp01(v) { return Math.min(1, Math.max(0, v)); }

  // Нормированные координаты точки на карте (0..1). Центр = старт.
  let nx = 0.5, ny = 0.5;

  // X → Hue, Y → Saturation (верх ny=0 → S_MAX, низ ny=1 → S_MIN).
  function hueFromX(x) { return x * 360; }
  function satFromY(y) { return S_MAX - y * (S_MAX - S_MIN); }
  function xFromHue(h) { return clamp01(h / 360); }
  function yFromSat(s) { return clamp01((S_MAX - s) / (S_MAX - S_MIN)); }

  function hexFromXY(x, y) {
    return P._util.hslToHex(hueFromX(x), satFromY(y), baseHsl.l);
  }

  function placeKnob() {
    knob.style.left = (nx * 100) + '%';
    knob.style.top  = (ny * 100) + '%';
    blob.style.left = (nx * 100) + '%';
    blob.style.top  = (ny * 100) + '%';
    dots.style.setProperty('--mx', (nx * 100) + '%');
    dots.style.setProperty('--my', (ny * 100) + '%');
  }

  // HSL → [r,g,b] без строк: карта считает ~24 тыс. пикселей.
  function hslRgb(h, s, l) {
    s /= 100; l /= 100;
    const k = n => (n + h / 30) % 12;
    const a = s * Math.min(l, 1 - l);
    const f = n => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
    return [f(0) * 255, f(8) * 255, f(4) * 255];
  }

  // Карта = те же цвета, что получит --accent в текущей теме
  // (через effectiveHsl из palette.js), а не декоративный градиент.
  let mapTheme = null;
  function drawMap() {
    const theme = P.currentTheme ? P.currentTheme() : 'light';
    if (theme === mapTheme) return;
    mapTheme = theme;
    const eff = P._util.effectiveHsl;
    const W = mapEl.width, H = mapEl.height;
    const ctx = mapEl.getContext('2d');
    const img = ctx.createImageData(W, H);
    const d = img.data;
    for (let y = 0; y < H; y++) {
      const sat = satFromY(y / (H - 1));
      for (let x = 0; x < W; x++) {
        const c = eff(hueFromX(x / (W - 1)), sat, baseHsl.l, theme);
        const rgb = hslRgb(c.h, c.s, c.l);
        const i = (y * W + x) * 4;
        d[i] = rgb[0]; d[i + 1] = rgb[1]; d[i + 2] = rgb[2]; d[i + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
  }

  // Свотч, чип и точка красятся var(--accent) из CSS, так что всегда
  // совпадают с реальным акцентом интерфейса; здесь только подпись.
  function syncVisual() {
    const cur = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
    hexEl.textContent = (cur || P.getAccent() || P.DEFAULT_ACCENT).toUpperCase();
  }

  function pullFromPalette() {
    const cur = P.getAccent() || P.DEFAULT_ACCENT;
    const hsl = P._util.hexToHsl(cur) || baseHsl;
    nx = xFromHue(hsl.h);
    ny = yFromSat(hsl.s);
    placeKnob();
    drawMap();
    syncVisual();
  }
  pullFromPalette();

  // Смена темы: палитра пересчитывает --accent, карта и подпись — за ней.
  new MutationObserver(() => { drawMap(); syncVisual(); })
    .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  function setOpen(open) {
    section.classList.toggle('open', open);
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) requestAnimationFrame(placeKnob);
  }

  // Закрыли палитру, не нажав «Сохранить», — возвращаем сохранённый цвет,
  // чтобы не казалось, что цвет применился (после перезагрузки его бы не было).
  function closePalette() {
    if (!section.classList.contains('open')) return;
    setOpen(false);
    P.revert();
  }

  toggle.addEventListener('click', () => {
    if (section.classList.contains('open')) closePalette();
    else setOpen(true);
  });

  // Закрытие профиля (крестик, фон, Esc) закрывает и палитру.
  const overlay = document.getElementById('profile-overlay');
  if (overlay) {
    new MutationObserver(() => {
      if (!overlay.classList.contains('active')) closePalette();
    }).observe(overlay, { attributes: true, attributeFilter: ['class'] });
  }

  function notify(msg) {
    if (typeof window.showToast === 'function') window.showToast(msg);
  }

  // «Сохранить» активна, только когда есть что сохранять.
  function syncButtons() {
    if (saveBtn.dataset.busy) return;
    saveBtn.disabled = !P.isDirty();
  }

  // Свотч в шапке коротко «отвечает», когда палитра закрылась после сохранения.
  function pulseSwatch() {
    swatch.classList.remove('palette-swatch--saved');
    void swatch.offsetWidth;
    swatch.classList.add('palette-swatch--saved');
  }
  swatch.addEventListener('animationend', () => swatch.classList.remove('palette-swatch--saved'));

  // ── 2D-драг точки ────────────────────────────────────────────────
  let dragging = false;

  // Радиус скругления поля (синхронно с CSS border-radius:16px).
  const FIELD_RADIUS = 16;

  // Прижать точку к дуге скруглённого угла, чтобы курсор не уходил
  // в прямой угол 90°. px — координаты относительно поля, w/h — его размер.
  function clampToRounded(px, py, w, h) {
    const rad = Math.min(FIELD_RADIUS, w / 2, h / 2);
    let x = Math.min(w, Math.max(0, px));
    let y = Math.min(h, Math.max(0, py));
    // Центр ближайшего скруглённого угла (если точка в угловой зоне).
    const inLeft = x < rad, inRight = x > w - rad;
    const inTop = y < rad, inBot = y > h - rad;
    if ((inLeft || inRight) && (inTop || inBot)) {
      const ccx = inLeft ? rad : w - rad;
      const ccy = inTop ? rad : h - rad;
      const dx = x - ccx, dy = y - ccy;
      const dist = Math.hypot(dx, dy);
      if (dist > rad) {
        x = ccx + dx / dist * rad;
        y = ccy + dy / dist * rad;
      }
    }
    return { x, y };
  }

  function pointFromEvent(e) {
    const r = field.getBoundingClientRect();
    const cx = (e.touches ? e.touches[0].clientX : e.clientX);
    const cy = (e.touches ? e.touches[0].clientY : e.clientY);
    const p = clampToRounded(cx - r.left, cy - r.top, r.width, r.height);
    nx = clamp01(p.x / r.width);
    ny = clamp01(p.y / r.height);
  }

  function applyFromXY() {
    const hex = hexFromXY(nx, ny);
    P.setAccent(hex, { preview: true });
    placeKnob();
    syncVisual();    syncButtons();
  }

  function onDown(e) {
    dragging = true;
    field.classList.add('dragging');
    pointFromEvent(e);
    applyFromXY();
    e.preventDefault();
  }

  function onMove(e) {
    if (!dragging) return;
    pointFromEvent(e);
    applyFromXY();
    if (e.cancelable) e.preventDefault();
  }

  function onUp() {
    if (!dragging) return;
    dragging = false;
    field.classList.remove('dragging');
  }

  field.addEventListener('mousedown', onDown);
  field.addEventListener('touchstart', onDown, { passive: false });
  window.addEventListener('mousemove', onMove);
  window.addEventListener('touchmove', onMove, { passive: false });
  window.addEventListener('mouseup', onUp);
  window.addEventListener('touchend', onUp);
  window.addEventListener('touchcancel', onUp);

  saveBtn.addEventListener('click', async () => {
    saveBtn.dataset.busy = '1';
    saveBtn.disabled = true;
    saveBtn.textContent = 'Сохраняю…';
    const ok = await P.save();
    delete saveBtn.dataset.busy;
    saveBtn.textContent = 'Сохранить';
    if (ok) {
      setOpen(false);
      pulseSwatch();
      notify('Цвет сохранён');
    } else {
      notify('Не удалось сохранить цвет');
    }
    syncButtons();
  });

  resetBtn.addEventListener('click', async () => {
    resetBtn.disabled = true;
    const ok = await P.reset();
    resetBtn.disabled = false;
    pullFromPalette();
    if (ok) {
      setOpen(false);
      pulseSwatch();
      notify('Цвет сброшен');
    } else {
      notify('Не удалось сбросить цвет');
    }
    syncButtons();
  });

  document.addEventListener('palette:changed', () => { pullFromPalette(); syncButtons(); });
  syncButtons();
})();
