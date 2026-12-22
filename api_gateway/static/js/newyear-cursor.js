/*!
 * newyear-cursor.js — новогодний курсор-ёлочка
 * Логика вытащена из ChristmasCursor.global на henderson.ru (Nuxt-бандл BazoK0g3.js),
 * переписана в vanilla-JS без Vue/Nuxt.
 *
 * Что делает:
 *  - прячет системный курсор и рисует вместо него ёлочку (SVG), которая едет за мышью;
 *  - ёлочка наклоняется от боковой скорости мыши (пружинка);
 *  - при клике: анимация «нажатия» (scale 0.88) + салют из конфетти, звёздочек и золотого кольца;
 *  - над полями ввода и над элементами с [data-ny-native] возвращает нативный курсор;
 *  - выключается на тач-устройствах, при prefers-reduced-motion, на скрытой вкладке
 *    и автоматически снижает качество, если кадры медленные.
 */
(function () {
  'use strict';

  var HALF_W = 24;                  // половина ширины курсора (hotspot по центру сверху)
  var BASE_ROTATE = -26;            // базовый наклон ёлочки, град
  var MASK_CLASS = 'christmas-cursor-mask';
  var NATIVE_CLASS = 'christmas-cursor-native';
  var NATIVE_VAR = '--christmas-native-cursor';
  var MAX_SPARKS = 160;             // максимум искр конфетти
  var MAX_RINGS = 8;                // максимум колец от клика
  var MAX_STARS = 24;               // максимум звёздочек
  var MAX_CANVAS_PIXELS = 1.4e6;    // ограничение размера канваса по пикселям
  var MAX_DPR = 1.5;                // 2x давал 1.08 МБ буфера на кадр; на 260px разницы не видно
  var BURST_W = 260;                // канвас — не весь экран, а область вокруг клика (CSS px)
  var BURST_H = 260;                // 2.3 Мп на кадр давали ~33 мс на кадр в салюте
  var BURST_OFF_Y = -60;            // клик не в центре: гравитация тянет частицы вниз
  var MAX_REGION = 640;             // максимум стороны при склейке нескольких кликов
  var SLOW_FRAME_MS = 32;           // кадр дольше — считаем как «медленный»
  var SLOW_FRAMES = 8;              // столько медленных подряд → reduced-режим
  var RING_COLOR = '#e2b13c';       // кольцо от клика
  var STAR_COLORS = ['#e2b13c', '#f6ecd4'];
  var SPARK_COLORS = ['#e63946', '#ffb703', '#2a9d50', '#3a86ff', '#ff6fb5', '#ffd166'];
  var TEXT_SELECTOR = [
    'textarea:not(:disabled)',
    '[contenteditable]:not([contenteditable="false"])',
    'input:not(:disabled, [type])',
    'input:not(:disabled):is([type="text"], [type="search"], [type="email"], [type="url"], [type="tel"], [type="password"], [type="number"])'
  ].join(',');
  var NORMAL_CURSORS = { auto: 1, default: 1, pointer: 1 }; // на этих курсорах можно рисовать свой

  var SVG_PATH = 'M20 3 L28 16 L24.5 16 L32 27 L27.5 27 L35.5 39 L22.5 39 L22.5 45 L17.5 45 L17.5 39 L4.5 39 L12.5 27 L8 27 L15.5 16 L12 16 Z';
  var BALLS = [
    [18.2, 12.4, '#e2b13c'], [22.4, 14.2, '#f6ecd4'], [14, 24, '#f6ecd4'],
    [20.8, 21.6, '#d4483b'], [25.8, 24.6, '#e2b13c'], [11, 35.5, '#d4483b'],
    [17.6, 32.6, '#e2b13c'], [24.4, 35.8, '#f6ecd4'], [28.8, 32, '#d4483b']
  ];

  // ── состояние ────────────────────────────────────────────────────────────
  var root = null, sway = null, inner = null;   // DOM курсора
  var cursorEl = null;
  var canvas = null, ctx = null;
  var parked = false;                           // канвас создан, но скрыт до клика
  var canvasOk = true;                          // m
  var quality = 'full';                         // d: full | reduced
  var slowFrames = 0, slowCounter = 0;          // p, h
  var cw = 0, ch = 0;                           // b, v
  var rafId = 0, lastTs = 0;                    // y, g
  var hoverMq = null, motionMq = null;          // _, w
  var sparks = [], rings = [], stars = [];      // E, C, A
  var lastX = null, lastY = null;               // S (X), ue
  var swayTarget = 0, swayAngle = 0, swayVel = 0; // L, T, x
  var swayWritten = BASE_ROTATE;                // что уже записано в style.transform
  var cursorShown = false;                      // j
  var visibleOk = false;                        // k
  var customAllowed = false;                    // R
  var hoverTarget = null, nativeTarget = null;  // U, $
  var maskApplied = false;                      // F
  var observer = null, recheckNeeded = false;   // O, N
  var observedChain = [];                       // какие узлы уже под наблюдением
  var recheckRaf = 0;                           // W
  var region = null;                            // {x,y,w,h} окно канваса в координатах вьюпорта
  var pressAnim = null;                         // P
  var loadingPaused = false;                    // h (page:loading)
  var mounted = false;                          // s
  var pointerX = 0, pointerY = 0;               // X, ue
  var lastTx = null, lastTy = null;             // Z, V
  var token = 0;                                // I

  function rand(min, max) { return min + Math.random() * (max - min); }

  // ── канвас ───────────────────────────────────────────────────────────────
  function layoutCanvas() {
    if (!canvas || !ctx) return;
    if (!region) region = { x: 0, y: 0, w: BURST_W, h: BURST_H };
    cw = region.w;
    ch = region.h;
    var dpr = Math.min(window.devicePixelRatio || 1, quality === 'full' ? MAX_DPR : 1,
      Math.sqrt(MAX_CANVAS_PIXELS / Math.max(cw * ch, 1)));
    var w = Math.max(1, Math.round(cw * dpr));
    var h = Math.max(1, Math.round(ch * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    // размер буфера мог сброситься вместе с контекстом — трансформ ставим всегда
    ctx.setTransform(w / cw, 0, 0, h / ch, 0, 0);
    canvas.style.left = region.x + 'px';
    canvas.style.top = region.y + 'px';
    canvas.style.width = cw + 'px';
    canvas.style.height = ch + 'px';
  }

  // окно канваса вокруг клика; при быстрых кликах в разных местах — объединяем,
  // если слишком далеко, старые частицы бросаем (они всё равно почти догорели)
  function setBurstRegion(x, y) {
    var vw = window.innerWidth, vh = window.innerHeight;
    var w = Math.min(BURST_W, vw), h = Math.min(BURST_H, vh);
    var rx = Math.max(0, Math.min(x - w / 2, vw - w));
    var ry = Math.max(0, Math.min(y + BURST_OFF_Y, vh - h));
    if (region && (sparks.length || rings.length || stars.length)) {
      var ux0 = Math.min(region.x, rx), uy0 = Math.min(region.y, ry);
      var ux1 = Math.max(region.x + region.w, rx + w), uy1 = Math.max(region.y + region.h, ry + h);
      if (ux1 - ux0 <= MAX_REGION && uy1 - uy0 <= MAX_REGION) {
        region = { x: ux0, y: uy0, w: ux1 - ux0, h: uy1 - uy0 };
        return;
      }
      sparks = []; rings = []; stars = [];
    }
    region = { x: rx, y: ry, w: w, h: h };
  }

  function teardownCanvas() {
    if (canvas) {
      canvas.removeEventListener('contextlost', onContextLost);
      canvas.remove();
      canvas.width = 0;
      canvas.height = 0;
    }
    canvas = null;
    ctx = null;
    parked = false;
    region = null;
  }

  function clearAll() {
    sparks = [];
    rings = [];
    stars = [];
    teardownCanvas();
  }

  function safeResize() {
    try { layoutCanvas(); } catch (e) { canvasOk = false; clearAll(); }
  }

  // канвас больше не пересоздаётся на каждый клик: прячем и переиспользуем
  // (alloc 2500x1600 стоил ~10 мс синхронно прямо в обработчике pointerdown)
  function parkCanvas() {
    if (!canvas || parked) return;
    canvas.style.display = 'none';
    parked = true;
  }

  function ensureCanvas() {
    if (!canvasOk) return false;
    if (ctx) {
      if (parked) { canvas.style.display = ''; parked = false; }
      return true;
    }
    try {
      canvas = document.createElement('canvas');
      ctx = canvas.getContext('2d');
      if (!ctx) throw new Error('Canvas unavailable');
      canvas.className = 'christmas-cursor__canvas';
      canvas.setAttribute('aria-hidden', 'true');
      canvas.addEventListener('contextlost', onContextLost);
      document.body.appendChild(canvas);
      layoutCanvas();
      return true;
    } catch (e) {
      canvasOk = false;
      clearAll();
      return false;
    }
  }

  function onContextLost() { canvasOk = false; clearAll(); }

  function motionAllowed() { return !(motionMq && motionMq.matches); }

  // ── кадр ─────────────────────────────────────────────────────────────────
  function stopAnim() {
    if (rafId) window.cancelAnimationFrame(rafId);
    rafId = 0; lastTs = 0; slowCounter = 0;
    lastX = null; swayAngle = 0; swayTarget = 0; swayVel = 0;
    if (pressAnim && pressAnim.cancel) pressAnim.cancel();
    pressAnim = null;
    if (sway) sway.style.transform = 'rotate(' + BASE_ROTATE + 'deg)';
    swayWritten = BASE_ROTATE;
    clearAll();
  }

  function onMotionChange() { if (motionMq && motionMq.matches) stopAnim(); }

  // адаптивное качество: если кадры стабильно медленные — урезаем эффекты вдвое
  function watchFrameTime(delta) {
    if (loadingPaused || (!sparks.length && !rings.length && !stars.length)) { slowCounter = 0; return; }
    slowCounter = delta > SLOW_FRAME_MS ? slowCounter + 1 : Math.max(0, slowCounter - 1);
    if (slowCounter < SLOW_FRAMES) return;
    slowCounter = 0;
    if (quality === 'reduced') return;
    quality = 'reduced';
    sparks = sparks.slice(-MAX_SPARKS / 2);
    rings = rings.slice(-MAX_RINGS / 2);
    stars = stars.slice(-MAX_STARS / 2);
    safeResize();
  }

  function frame(ts) {
    try { step(ts); } catch (e) { onError(); }
  }

  function step(ts) {
    rafId = 0;
    if (lastTs) watchFrameTime(ts - lastTs);
    if (!motionAllowed()) { stopAnim(); return; }

    var k = lastTs ? Math.min(Math.max((ts - lastTs) / 16.667, 0.1), 3) : 1; // масштаб времени под 60 fps
    lastTs = ts;

    // пружинка наклона: swayVel тянется к цели, цель затухает
    swayVel += (swayTarget - swayAngle) * 0.16 * k;
    swayVel *= Math.pow(0.76, k);
    swayAngle += swayVel * k;
    swayTarget *= Math.pow(0.86, k);
    var deg = BASE_ROTATE + swayAngle;
    if (sway && Math.abs(deg - swayWritten) > 0.02) {
      sway.style.transform = 'rotate(' + deg + 'deg)';
      swayWritten = deg;
    }

    try { draw(k); } catch (e) { canvasOk = false; clearAll(); }

    var moving = Math.abs(swayAngle) >= 0.05 || Math.abs(swayVel) >= 0.05 || Math.abs(swayTarget) >= 0.05;
    if (sparks.length || rings.length || stars.length || moving) {
      rafId = window.requestAnimationFrame(frame);
    } else {
      lastTs = 0;
      slowCounter = 0;
      if (sway && swayWritten !== BASE_ROTATE) {
        sway.style.transform = 'rotate(' + BASE_ROTATE + 'deg)';
        swayWritten = BASE_ROTATE;
      }
    }
  }

  function draw(k) {
    if (!ctx || (!sparks.length && !rings.length && !stars.length)) return;
    var ox = region ? region.x : 0, oy = region ? region.y : 0;
    ctx.clearRect(0, 0, cw, ch);
    // save/restore на каждую частицу не нужны: состояние выставляем свойствами напрямую
    ctx.lineCap = 'round';

    // кольца
    for (var i = rings.length - 1; i >= 0; i--) {
      var r = rings[i];
      r.life += k;
      if (r.life >= r.maxLife) { rings.splice(i, 1); continue; }
      r.radius += (r.maxRadius - r.radius) * 0.2 * k;
      var ra = 1 - r.life / r.maxLife;
      ctx.globalAlpha = ra * 0.85;
      ctx.strokeStyle = r.color;
      ctx.lineWidth = r.width * (0.4 + 0.6 * ra);
      ctx.beginPath();
      ctx.arc(r.x - ox, r.y - oy, r.radius, 0, Math.PI * 2);
      ctx.stroke();
    }

    // конфетти-искры (короткие штрихи с хвостом и гравитацией)
    var damp = Math.pow(0.955, k);
    for (var j = sparks.length - 1; j >= 0; j--) {
      var s = sparks[j];
      s.life += k;
      if (s.life >= s.maxLife) { sparks.splice(j, 1); continue; }
      s.vx *= damp;
      s.vy = s.vy * damp + 0.07 * k;
      s.x += s.vx * k;
      s.y += s.vy * k;
      var sa = 1 - Math.pow(s.life / s.maxLife, 2);
      ctx.globalAlpha = sa;
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.width * (0.4 + 0.6 * sa);
      ctx.beginPath();
      ctx.moveTo(s.x - s.vx * 2.6 - ox, s.y - s.vy * 2.6 - oy);
      ctx.lineTo(s.x - ox, s.y - oy);
      ctx.stroke();
    }

    // звёздочки-снежинки (4-луч, пульсируют размером)
    for (var n = stars.length - 1; n >= 0; n--) {
      var t = stars[n];
      t.life += k;
      if (t.life >= t.maxLife) { stars.splice(n, 1); continue; }
      t.x += t.vx * k;
      t.y += t.vy * k;
      var p = t.life / t.maxLife;
      var size = t.size * (0.6 + 0.4 * Math.sin(p * Math.PI));
      ctx.globalAlpha = 1 - p;
      ctx.fillStyle = t.color;
      ctx.beginPath();
      var tx = t.x - ox, ty = t.y - oy;
      ctx.moveTo(tx, ty - size);
      ctx.quadraticCurveTo(tx, ty, tx + size, ty);
      ctx.quadraticCurveTo(tx, ty, tx, ty + size);
      ctx.quadraticCurveTo(tx, ty, tx - size, ty);
      ctx.quadraticCurveTo(tx, ty, tx, ty - size);
      ctx.fill();
    }

    ctx.globalAlpha = 1;
    if (!sparks.length && !rings.length && !stars.length) parkCanvas();
  }

  function kickAnim() {
    if (motionAllowed() && !rafId) rafId = window.requestAnimationFrame(frame);
  }

  // ── салют по клику ───────────────────────────────────────────────────────
  function burst(x, y) {
    if (!motionAllowed() || !canvasOk) return;
    setBurstRegion(x, y);
    if (!ensureCanvas()) return;
    layoutCanvas();
    var scale = quality === 'full' ? 1 : 0.5;
    var count = 28 * scale, i;
    for (i = 0; i < count; i++) {
      var a = (i / count) * Math.PI * 2 + rand(-0.08, 0.08);
      var v = rand(2.4, 4.9);
      if (sparks.length >= MAX_SPARKS * scale) sparks.shift();
      sparks.push({
        x: x, y: y, vx: Math.cos(a) * v, vy: Math.sin(a) * v,
        color: SPARK_COLORS[i % SPARK_COLORS.length],
        width: rand(1.8, 2.8), life: 0, maxLife: rand(42, 70)
      });
    }
    for (i = 0; i < 12 * scale; i++) {
      if (sparks.length >= MAX_SPARKS * scale) sparks.shift();
      var a2 = rand(0, Math.PI * 2), v2 = rand(0.8, 2.2);
      sparks.push({
        x: x, y: y, vx: Math.cos(a2) * v2, vy: Math.sin(a2) * v2,
        color: SPARK_COLORS[i % SPARK_COLORS.length],
        width: rand(1.4, 2.2), life: 0, maxLife: rand(30, 50)
      });
    }
    for (i = 0; i < 6 * scale; i++) {
      if (stars.length >= MAX_STARS * scale) stars.shift();
      stars.push({
        x: x + rand(-18, 18), y: y + rand(-18, 18),
        vx: rand(-0.4, 0.4), vy: rand(-0.6, 0.1),
        size: rand(2, 3.5), color: STAR_COLORS[i % STAR_COLORS.length],
        life: 0, maxLife: rand(28, 48)
      });
    }
    if (rings.length >= MAX_RINGS * scale) rings.shift();
    rings.push({
      x: x, y: y, radius: 2, maxRadius: rand(26, 34),
      color: RING_COLOR, width: 2, life: 0, maxLife: 26
    });
    kickAnim();
  }

  // ── нативный курсор в полях ввода ────────────────────────────────────────
  function isElement(v) { return v instanceof Element; }

  var nativePrev = null;

  function clearNative() {
    if (nativeTarget) {
      nativeTarget.classList.remove(NATIVE_CLASS);
      // возвращаем инлайновый cursor, который был до нас
      if (nativePrev && nativePrev.value) nativeTarget.style.setProperty('cursor', nativePrev.value, nativePrev.priority);
      else nativeTarget.style.removeProperty('cursor');
    }
    nativeTarget = null;
    nativePrev = null;
  }

  function nativeCursorValue(el) {
    if (isTextInput(el)) return 'text';
    var attr = el.getAttribute('data-ny-native');
    if (attr && attr !== '1' && attr !== 'true') return attr; // data-ny-native="pointer" и т.п.
    return 'auto';
  }

  function setNative(el) {
    if (nativeTarget === el) return;
    clearNative();
    nativePrev = el.style.getPropertyValue('cursor')
      ? { value: el.style.getPropertyValue('cursor'), priority: el.style.getPropertyPriority('cursor') }
      : null;
    el.classList.add(NATIVE_CLASS);
    el.style.setProperty('cursor', nativeCursorValue(el), 'important');
    nativeTarget = el;
  }

  function applyMask() {
    if (maskApplied) return;
    document.documentElement.classList.add(MASK_CLASS);
    if (window.getComputedStyle(document.documentElement).cursor !== 'none') {
      document.documentElement.classList.remove(MASK_CLASS);
      throw new Error('Cursor mask unavailable');
    }
    maskApplied = true;
  }

  function removeMask() {
    clearNative();
    document.documentElement.classList.remove(MASK_CLASS);
    maskApplied = false;
  }

  function isTextInput(el) { return el.closest(TEXT_SELECTOR); }

  // computed-стиль на каждый hover дорогой: кэшируем флаг по элементу,
  // сбрасываем весь кэш при любой мутации атрибутов в наблюдаемой цепочке
  var styleGen = 1;
  var styleCache = (typeof WeakMap === 'function') ? new WeakMap() : null;

  function bumpStyleCache() { styleGen++; }

  function wantsNative(el) {
    if (!el) return false;
    if (!styleCache) return window.getComputedStyle(el).getPropertyValue(NATIVE_VAR).trim() === '1';
    var hit = styleCache.get(el);
    if (hit && hit.g === styleGen) return hit.v;
    var v = window.getComputedStyle(el).getPropertyValue(NATIVE_VAR).trim() === '1';
    styleCache.set(el, { g: styleGen, v: v });
    return v;
  }

  function topNative(el) {
    if (!wantsNative(el)) return null;
    var cur = el;
    while (cur.parentElement && wantsNative(cur.parentElement)) cur = cur.parentElement;
    return cur;
  }

  function scheduleRecheck() {
    bumpStyleCache();
    recheckNeeded = true;
    if (!recheckRaf) recheckRaf = window.requestAnimationFrame(onRecheck);
  }

  function observeTarget(el) {
    if (typeof MutationObserver !== 'function' || !el) return;
    // собираем цепочку и сравниваем с уже отслеживаемой: обычно она не меняется,
    // и повторный disconnect + 10x observe на каждый пиксель движения не нужен
    var chain = [], cur = el;
    while (cur) { chain.push(cur); cur = cur.parentElement; }
    if (observedChain.length === chain.length) {
      var same = true;
      for (var i = 0; i < chain.length; i++) if (chain[i] !== observedChain[i]) { same = false; break; }
      if (same) return;
    }
    if (!observer) observer = new MutationObserver(scheduleRecheck);
    else observer.disconnect();
    for (var j = 0; j < chain.length; j++) {
      observer.observe(chain[j], {
        attributes: true,
        attributeFilter: ['class', 'style', 'disabled', 'readonly', 'type', 'contenteditable']
      });
    }
    observedChain = chain;
  }

  function setCustom(on) {
    customAllowed = on;
    observeTarget(hoverTarget);
    return on;
  }

  // решает, рисовать ли кастомный курсор над элементом под мышью
  function resolveTarget(el) {
    hoverTarget = el;
    recheckNeeded = false;
    customAllowed = false;
    if (!isElement(el) || !el.isConnected) { clearNative(); return false; }

    if (isTextInput(el)) { setNative(el); return setCustom(false); }

    if (nativeTarget && !nativeTarget.contains(el)) clearNative();

    // явная метка в разметке: data-ny-native (можно задать свой курсор: data-ny-native="pointer")
    var marked = el.closest('[data-ny-native]');
    if (marked && marked.getAttribute('data-ny-native') !== '0') {
      setNative(marked);
      return setCustom(false);
    }

    // CSS-переменная --christmas-native-cursor:1 (например, :disabled → not-allowed)
    var native = topNative(el);
    if (native) {
      setNative(native);
      var cur = window.getComputedStyle(el).cursor;
      if (!NORMAL_CURSORS[cur]) return setCustom(false);  // grab, zoom-in, not-allowed и т.п.
      clearNative();
    } else {
      clearNative();
    }
    return setCustom(true);
  }

  // ── показ самого курсора ─────────────────────────────────────────────────
  function hideCursor() {
    if (cursorShown && cursorEl) cursorEl.classList.remove('christmas-cursor--visible');
    cursorShown = false;
    lastTx = null; lastTy = null; lastX = null;
  }

  function placeCursor(x, y) {
    if (!cursorEl) return;
    if (x !== lastTx || y !== lastTy) {
      cursorEl.style.transform = 'translate3d(' + (x - HALF_W / 2) + 'px, ' + y + 'px, 0)';
      lastTx = x; lastTy = y;
    }
    if (!cursorShown) {
      cursorEl.classList.add('christmas-cursor--visible');
      cursorShown = true;
    }
    if (!visibleOk) {
      // страховка: если курсор почему-то невидим (нет svg, родитель скрыт) — считаем сломанным
      var svg = cursorEl.querySelector('svg');
      var cs = window.getComputedStyle(cursorEl);
      var ss = svg ? window.getComputedStyle(svg) : null;
      var rect = svg ? svg.getBoundingClientRect() : null;
      if (!svg || !cursorEl.isConnected || cs.visibility !== 'visible' || Number(cs.opacity) === 0 ||
          (ss && (ss.visibility !== 'visible' || ss.display === 'none')) || !rect || !rect.width || !rect.height) {
        throw new Error('Cursor is not visible');
      }
      visibleOk = true;
    }
  }

  function cancelRecheck() {
    if (recheckRaf && window.cancelAnimationFrame) window.cancelAnimationFrame(recheckRaf);
    recheckRaf = 0;
  }

  function refreshAtPointer() {
    resolveTarget(hoverTarget);
    cancelMove();
    if (customAllowed) placeCursor(pointerX, pointerY); else hideCursor();
  }

  function onRecheck() {
    recheckRaf = 0;
    try { refreshAtPointer(); } catch (e) { onError(); }
  }

  function savePointer(e) { pointerX = e.clientX; pointerY = e.clientY; }

  // мышь на 125–1000 Гц присылает несколько pointermove за кадр: пишем transform
  // один раз за кадр, в rAF (события и так приходят раньше rAF, лага нет)
  var pendingX = null, pendingY = null, moveRaf = 0;

  function flushMove() {
    moveRaf = 0;
    if (pendingX === null) return;
    var x = pendingX, y = pendingY;
    pendingX = null; pendingY = null;
    if (customAllowed) placeCursor(x, y); else hideCursor();
  }

  function queueMove(x, y) {
    pendingX = x; pendingY = y;
    if (!moveRaf) moveRaf = window.requestAnimationFrame(flushMove);
  }

  function cancelMove() {
    if (moveRaf && window.cancelAnimationFrame) window.cancelAnimationFrame(moveRaf);
    moveRaf = 0; pendingX = null; pendingY = null;
  }

  function onPointerOver(e) {
    if (e.pointerType !== 'mouse') return;
    applyMask();
    savePointer(e);
    if (e.target !== hoverTarget || recheckNeeded) resolveTarget(e.target);
    queueMove(e.clientX, e.clientY);
  }

  function onPointerMove(e) {
    if (e.pointerType !== 'mouse') return;
    applyMask();
    savePointer(e);
    if (e.target !== hoverTarget || recheckNeeded) resolveTarget(e.target);
    queueMove(e.clientX, e.clientY);
    if (customAllowed && motionAllowed() && lastX !== null) {
      var dx = e.clientX - lastX;
      if (dx) { // наклон ёлочки от скорости по горизонтали
        swayTarget = Math.min(Math.max(swayTarget + dx * 0.6, -14), 14);
        kickAnim();
      }
    }
    lastX = e.clientX;
  }

  function onPointerDown(e) {
    if (e.pointerType !== 'mouse') { onEmergencyStop(); return; }
    applyMask();
    cancelRecheck();
    pointerX = e.clientX; pointerY = e.clientY;
    // цель та же, что и на последнем pointermove — лишний resolve (disconnect + observe + closest + getComputedStyle) не нужен
    if (e.target !== hoverTarget || recheckNeeded) resolveTarget(e.target);
    cancelMove();
    if (customAllowed) placeCursor(pointerX, pointerY); else hideCursor();
    if (e.button !== 0 || !customAllowed || !motionAllowed()) return;
    // «нажатие»: сжатие курсора + салют
    if (pressAnim && pressAnim.cancel) pressAnim.cancel();
    pressAnim = (inner && inner.animate)
      ? inner.animate(PRESS_KEYFRAMES, PRESS_TIMING)
      : null;
    burst(e.clientX, e.clientY);
  }

  function onEmergencyStop() {
    cancelMove();
    cancelRecheck();
    if (observer) observer.disconnect();
    observedChain = [];
    recheckNeeded = false;
    bumpStyleCache();
    removeMask();
    stopAnim();
    hideCursor();
    customAllowed = false;
    hoverTarget = null;
    visibleOk = false;
  }

  function onVisibility() { if (document.hidden) onEmergencyStop(); }

  function onPageLoadingStart() { loadingPaused = true; lastTs = 0; slowCounter = 0; }
  function onPageLoadingEnd() { loadingPaused = false; lastTs = 0; slowCounter = 0; }

  function wrap(fn) {
    return function (e) { try { fn(e); } catch (err) { onError(); } };
  }

  var PRESS_KEYFRAMES = [
    { transform: 'scale(1)', offset: 0 },
    { transform: 'scale(0.88)', offset: 0.4 },
    { transform: 'scale(1)', offset: 1 }
  ];
  var PRESS_TIMING = { duration: 280, easing: 'ease-out' };

  var handlers = { over: null, move: null, down: null, stop: null, vis: null };

  function bind() {
    handlers.over = wrap(onPointerOver);
    handlers.move = wrap(onPointerMove);
    handlers.down = wrap(onPointerDown);
    handlers.stop = wrap(onEmergencyStop);
    handlers.vis = wrap(onVisibility);
    window.addEventListener('pointerover', handlers.over, { capture: true, passive: true });
    window.addEventListener('pointermove', handlers.move, { capture: true, passive: true });
    window.addEventListener('pointerdown', handlers.down, { capture: true, passive: true });
    window.addEventListener('blur', handlers.stop);
    window.addEventListener('resize', safeResize);
    document.addEventListener('mouseleave', handlers.stop);
    document.addEventListener('visibilitychange', handlers.vis);
  }

  function unbind() {
    if (!handlers.over) return;
    window.removeEventListener('pointerover', handlers.over, { capture: true });
    window.removeEventListener('pointermove', handlers.move, { capture: true });
    window.removeEventListener('pointerdown', handlers.down, { capture: true });
    window.removeEventListener('blur', handlers.stop);
    window.removeEventListener('resize', safeResize);
    document.removeEventListener('mouseleave', handlers.stop);
    document.removeEventListener('visibilitychange', handlers.vis);
    handlers = { over: null, move: null, down: null, stop: null, vis: null };
  }

  // ── монтирование ─────────────────────────────────────────────────────────
  function onError() { unmount(); }

  function buildCursor() {
    cursorEl = document.createElement('span');
    cursorEl.className = 'christmas-cursor';
    cursorEl.setAttribute('aria-hidden', 'true');
    sway = document.createElement('span');
    sway.className = 'christmas-cursor__sway';
    inner = document.createElement('span');
    inner.className = 'christmas-cursor__inner';

    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 40 52');
    svg.setAttribute('focusable', 'false');
    // белая обводка-подложка, чтобы ёлочка читалась на любом фоне
    var halo = document.createElementNS(ns, 'path');
    halo.setAttribute('d', SVG_PATH);
    halo.setAttribute('fill', '#fff');
    halo.setAttribute('stroke', '#fff');
    halo.setAttribute('stroke-linejoin', 'round');
    halo.setAttribute('stroke-width', '5');
    var body = document.createElementNS(ns, 'path');
    body.setAttribute('d', SVG_PATH);
    body.setAttribute('fill', '#2b453a');
    body.setAttribute('stroke', '#2b453a');
    body.setAttribute('stroke-linejoin', 'round');
    body.setAttribute('stroke-width', '2.6');
    svg.appendChild(halo);
    svg.appendChild(body);
    for (var i = 0; i < BALLS.length; i++) {
      var c = document.createElementNS(ns, 'circle');
      c.setAttribute('cx', BALLS[i][0]);
      c.setAttribute('cy', BALLS[i][1]);
      c.setAttribute('r', '1.45');
      c.setAttribute('fill', BALLS[i][2]);
      svg.appendChild(c);
    }
    inner.appendChild(svg);
    sway.appendChild(inner);
    cursorEl.appendChild(sway);
    document.body.appendChild(cursorEl);
    root = cursorEl;
  }

  function shouldRun() {
    return !!(hoverMq && hoverMq.matches);
  }

  function sync() {
    var want = shouldRun() && !isBlockedPage();
    if (want && !mounted) mount();
    else if (!want && mounted) unmount();
  }

  function isBlockedPage() {
    var blocked = document.documentElement.getAttribute('data-ny-off');
    return blocked === '1' || blocked === 'true';
  }

  function mount() {
    var my = ++token;
    mounted = true;
    if (!cursorEl) buildCursor();
    if (!cursorEl || !sway || !inner || typeof window.requestAnimationFrame !== 'function') {
      unmount();
      return;
    }
    try {
      canvasOk = true;
      quality = 'full';
      applyMask();
      bind();
      sway.style.transform = 'rotate(' + BASE_ROTATE + 'deg)';
      swayWritten = BASE_ROTATE;
      cursorEl.style.transform = 'translate3d(-100px, -100px, 0)';
    } catch (e) {
      if (my === token) unmount();
    }
  }

  function unmount() {
    token++;
    unbind();
    if (observer) observer.disconnect();
    observedChain = [];
    removeMask();
    recheckNeeded = false; visibleOk = false;
    cancelRecheck();
    stopAnim();
    customAllowed = false; hoverTarget = null;
    hideCursor();
    if (cursorEl && cursorEl.parentNode) cursorEl.parentNode.removeChild(cursorEl);
    cursorEl = sway = inner = null;
    root = null;
    mounted = false;
  }

  function init() {
    if (typeof window.matchMedia !== 'function' || typeof window.PointerEvent !== 'function') return;
    hoverMq = window.matchMedia('(any-hover: hover) and (any-pointer: fine)');
    motionMq = window.matchMedia('(prefers-reduced-motion: reduce)');
    if (hoverMq.addEventListener) hoverMq.addEventListener('change', sync);
    if (motionMq.addEventListener) motionMq.addEventListener('change', onMotionChange);
    document.addEventListener('ny:loading:start', onPageLoadingStart);
    document.addEventListener('ny:loading:end', onPageLoadingEnd);
    sync();
  }

  // публичное API: можно выключить/включить вручную (например, на страницах оплаты)
  window.NewYearCursor = {
    enable: function () { document.documentElement.removeAttribute('data-ny-off'); sync(); },
    disable: function () { document.documentElement.setAttribute('data-ny-off', '1'); unmount(); },
    startLoading: onPageLoadingStart,
    endLoading: onPageLoadingEnd,
    get active() { return mounted; }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
