/*!
 * newyear-ui.js — новогоднее убранство сайдбара (ветка happy-new-year).
 *
 *  - гирлянда из лампочек по контуру кнопки «Новый чат» (свет идёт волной,
 *    на ховер лампочки разгораются);
 *  - обвивающая контур сайдбара гирлянда и ёлка в углу области сообщений;
 *  - редкие медленные снежинки;
 *  - снежные шапки на верхних кромках .profile-section, #new-chat-btn и
 *    .chat-input-box (слои в body, едут по фактическим прямоугольникам).
 *
 * Всё декоративное: слои pointer-events:none, в разметку и обработчики чата
 * не вмешиваются. Размеры считаются по фактическим прямоугольникам, поэтому
 * сайдбар можно тащить за край, а мобильную шторку открывать-закрывать.
 * Выключается тем же флагом, что и курсор: <html data-ny-off="1">.
 */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var BULBS = ['#199ead', '#934b3c', '#d1b338', '#a5aa3d'];
  var SOCKET = '#484743';
  var messagesObserver = null;
  var sidebarObserver = null;
  var inputObserver = null;
  var capSeen = typeof WeakSet === 'function' ? new WeakSet() : null;
  // ── снежные шапки на верхних кромках ───────────────────────────
  // sel — селектор цели, key — имя слоя, ch — высота шапки (px),
  // inset — на сколько отступить от краёв (скруглённые углы).
  var CAP_TARGETS = [
    {sel: '.profile-section', key: 'profile', ch: 12, inset: 0, seed: 11},
    {sel: '#new-chat-btn', key: 'newchat', ch: 10, inset: 4, seed: 23},
    {sel: '#view-agent .chat-input-box', key: 'input', ch: 22, inset: 6, seed: 37}
  ];
  var CAP_BELOW = 8;               // на сколько язык сугроба заходит под кромку
  var rafId = 0;
  var capRafId = 0;
  var ro = null;
  var greetingTimer = 0;
  // Local browser time. Requested boundary is Dec 31, NOT Jan 1.
  var GREETING_AT = new Date(2026, 11, 31, 0, 0, 0).getTime();

  function svgEl(name, attrs) {
    var el = document.createElementNS(SVG_NS, name);
    if (attrs) {
      for (var k in attrs) {
        if (Object.prototype.hasOwnProperty.call(attrs, k)) el.setAttribute(k, attrs[k]);
      }
    }
    return el;
  }

  function blocked() {
    var v = document.documentElement.getAttribute('data-ny-off');
    return v === '1' || v === 'true';
  }

  // детерминированный ПСЧ: снежинки при каждой загрузке лежат одинаково
  function prng(seed) {
    var s = seed >>> 0;
    return function () {
      s = (s * 1664525 + 1013904223) >>> 0;
      return s / 4294967296;
    };
  }

  // Гирлянда крепится булавкой к нижнему правому углу кнопки «Новый чат»:
  // от левого края сайдбара идёт под кнопкой, у кромки панели плавно загибается
  // вниз и спускается вдоль границы сайдбара и чата.
  function verticalGarland(svg, geo) {
    var h = geo.h, SLANT = 9;
    // булавка — на нижнем правом углу кнопки «Новый чат»; от неё провод идёт
    // влево под кнопкой (и уходит за левый край панели), а у кромки плавно
    // закругляется и спускается вниз вдоль границы сайдбара и чата
    var pinX = geo.btn.x + geo.btn.w, pinY = geo.btn.y + geo.btn.h - 1;
    var rc = 11, yTop = pinY + rc;
    var vx = pinX + rc;                     // ось вертикального участка у верха
    var span = Math.max(1, h - yTop);
    function baseY(y) { return vx + SLANT * ((y - (yTop + h) / 2) / span); }
    var amp = 1.6, per = 76, step = 2, pts = [], cum = [], i, x, y;
    var xL = 0, xR = pinX - rc;
    for (x = xL; x <= xR; x += step) {
      // волна гаснет к булавке, чтобы на повороте не было излома
      var fade = Math.min(1, (xR - x) / per);
      pts.push([x, pinY + amp * fade * Math.sin((x - xL) / per * Math.PI * 2)]);
    }
    for (i = 1; i <= 10; i++) {
      var ang = -Math.PI / 2 + (i / 10) * Math.PI / 2;
      pts.push([pinX + rc * Math.cos(ang), pinY + rc + rc * Math.sin(ang)]);
    }
    for (y = yTop + step; y <= h + 6; y += step) pts.push([baseY(y), y]);
    cum.push(0);
    for (i = 1; i < pts.length; i++) {
      cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    }
    var total = cum[cum.length - 1];
    var wire = '';
    for (i = 0; i < pts.length; i++) {
      wire += (i ? ' L' : 'M') + pts[i][0].toFixed(2) + ',' + pts[i][1].toFixed(2);
    }
    svg.appendChild(svgEl('path', {'class': 'ny-wire', d: wire}));
    // булавка-крепление в нижнем правом углу кнопки «Новый чат»
    svg.appendChild(svgEl('circle', {cx: pinX.toFixed(2), cy: pinY, r: 2.4, fill: 'none',
      stroke: '#8a8578', 'stroke-width': 1.2, 'class': 'ny-wire-hook'}));
    svg.appendChild(svgEl('circle', {cx: pinX.toFixed(2), cy: pinY, r: .9,
      fill: '#8a8578', 'class': 'ny-wire-hook'}));
    var spacing = 34, rnd = prng(20261231), idx = 0, k = 0;
    var horLen = (pinX - rc - xL) + rc * Math.PI / 2 * .5;
    for (var dist = 24; dist < total - 8; dist += spacing, idx++) {
      while (k < cum.length - 2 && cum[k + 1] < dist) k++;
      var t = (dist - cum[k]) / Math.max(1e-6, cum[k + 1] - cum[k]);
      var bx = pts[k][0] + (pts[k + 1][0] - pts[k][0]) * t;
      var by = pts[k][1] + (pts[k + 1][1] - pts[k][1]) * t;
      var side = idx % 2 ? 1 : -1;
      // колба всегда свисает вниз, с наклоном в свою сторону (как в исходном
      // вертикальном варианте); на закруглении добавляем доворот по нормали
      // под кнопкой лампы лежат почти вдоль провода (не залезают в строку
      // меню), на вертикальном спуске — свисают поперёк кромки
      var droop = dist < horLen ? 26 + rnd() * 16 : 64 + rnd() * 18;
      var angle = side * (90 - droop);
      var g = svgEl('g', {'class': 'ny-bulb',
        transform: 'translate(' + bx.toFixed(2) + ',' + by.toFixed(2) + ') rotate(' + angle.toFixed(1) + ')'});
      g.style.animationDelay = (-.24 * idx).toFixed(2) + 's';
      g.appendChild(svgEl('rect', {x: -1.9, y: -2.6, width: 3.8, height: 3.4, rx: .8, fill: SOCKET}));
      g.appendChild(svgEl('path', {d: 'M0 .8 C2.5 .8 3.1 2.8 3.1 4.9 C3.1 7.8 1.5 9.7 0 10.9 C-1.5 9.7 -3.1 7.8 -3.1 4.9 C-3.1 2.8 -2.5 .8 0 .8 Z',
        fill: BULBS[(idx + Math.floor(rnd() * 3)) % BULBS.length],
        stroke: '#2c2b27', 'stroke-opacity': .35, 'stroke-width': .5}));
      var shine = svgEl('ellipse', {cx: -1.1, cy: 3.2, rx: .9, ry: 2.1, fill: '#fff', 'class': 'ny-bulb-shine'});
      shine.style.animationDelay = (-.24 * idx).toFixed(2) + 's';
      g.appendChild(shine);
      svg.appendChild(g);
    }
  }

  function renderEdge() {
    var sidebar = document.querySelector('.sidebar');
    var layer = document.querySelector('.ny-edge-fixed');
    if (!sidebar) { if (layer) layer.remove(); return; }
    var r = sidebar.getBoundingClientRect();
    var shown = r.right > 4 && r.width > 20;
    if (!shown) { if (layer) layer.hidden = true; return; }
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-edge-fixed';
      layer.setAttribute('aria-hidden', 'true');
      document.body.appendChild(layer);
    }
    layer.hidden = false;
    var btn = document.querySelector('#new-chat-btn');
    var br = btn ? btn.getBoundingClientRect() : null;
    if (!br || br.height <= 0) {
      br = {x: Math.max(8, r.right - 242), y: 64, width: 233, height: 32};
    }
    var h = Math.max(r.height, window.innerHeight);
    var w = Math.round(Math.max(r.right + 24, br.x + br.width + 24));
    layer.style.left = '0px';
    layer.style.top = '0px';
    layer.style.width = w + 'px';
    layer.style.height = h + 'px';
    var svg = layer.querySelector('svg') || svgEl('svg');
    svg.setAttribute('width', w); svg.setAttribute('height', h);
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    if (!svg.parentNode) layer.appendChild(svg);
    svg.replaceChildren();
    verticalGarland(svg, {h: h, sbRight: r.right,
      btn: {x: br.x, y: br.y, w: br.width, h: br.height}});
  }

  // Снежный нанос: косинусные бугры разной высоты, у скруглённых углов сходит
  // на нет. Возвращает путь, точки гребня (по x), линию низа body и taper.
  function snowPile(w, ch, seed) {
    var rnd = prng(seed);
    var n = Math.max(6, Math.min(28, Math.round(w / 24)));
    var ctrl = [], i, x;
    for (i = 0; i <= n; i++) ctrl.push(ch * (0.24 + rnd() * 0.76));
    var edge = Math.min(16, w * 0.07);
    var x0 = edge, x1 = w - edge;
    var step = (x1 - x0) / n, pts = [];
    function taperAt(px) {
      if (px <= x0 || px >= x1) return 0;
      return Math.pow(Math.sin(Math.min(1, (px - x0) / edge) * Math.PI / 2), .7) *
             Math.pow(Math.sin(Math.min(1, (x1 - px) / edge) * Math.PI / 2), .7);
    }
    for (x = 0; x <= w; x++) {
      var taper = taperAt(x);
      if (!taper) { pts.push([x, ch]); continue; }
      var t = (x - x0) / step, i0 = Math.min(n - 1, Math.floor(t)), f = t - i0;
      var sm = Math.pow(0.5 - 0.5 * Math.cos(f * Math.PI), 0.82);
      var y = ctrl[i0] * (1 - sm) + ctrl[i0 + 1] * sm;
      pts.push([x, ch - (ch - y) * taper]);
    }
    var d = 'M' + x0.toFixed(1) + ' ' + ch;
    for (i = 0; i < pts.length; i++) {
      if (pts[i][0] <= x0 || pts[i][0] >= x1) continue;
      d += ' L' + pts[i][0] + ' ' + pts[i][1].toFixed(1);
    }
    d += ' L' + x1.toFixed(1) + ' ' + ch + ' Z';
    return {d: d, pts: pts, x0: x0, rnd: rnd, body: ch, fade: taperAt};
  }

  function renderCaps() {
    var layer = document.querySelector('.ny-caps-fixed');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-caps-fixed';
      layer.setAttribute('aria-hidden', 'true');
      document.body.appendChild(layer);
    }
    var vw = window.innerWidth, vh = window.innerHeight;
    var isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    for (var t = 0; t < CAP_TARGETS.length; t++) {
      var cfg = CAP_TARGETS[t];
      var cap = layer.querySelector('.ny-cap[data-cap="' + cfg.key + '"]');
      var el = document.querySelector(cfg.sel);
      if (!el) { if (cap) cap.hidden = true; continue; }
      if (ro && capSeen && !capSeen.has(el)) { ro.observe(el); capSeen.add(el); }
      var r = el.getBoundingClientRect();
      if (r.width < 60 || r.height < 12 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) {
        if (cap) cap.hidden = true;
        continue;
      }
      if (!cap) {
        cap = document.createElement('div');
        cap.className = 'ny-cap';
        cap.setAttribute('data-cap', cfg.key);
        layer.appendChild(cap);
      }
      cap.hidden = false;
      var w = Math.round(r.width - 2 * cfg.inset);
      var ch = cfg.ch, h = ch + CAP_BELOW;
      cap.style.left = Math.round(r.left + cfg.inset) + 'px';
      cap.style.top = Math.round(r.top - ch) + 'px';
      cap.style.width = w + 'px';
      cap.style.height = h + 'px';
      var sizeKey = w + 'x' + h + (isDark ? 'd' : 'l');
      if (cap.dataset.size === sizeKey) continue;
      cap.dataset.size = sizeKey;

      var pile = snowPile(w, ch, cfg.seed);
      var svg = svgEl('svg', {width: w, height: h, viewBox: '0 0 ' + w + ' ' + h,
        'aria-hidden': 'true', focusable: 'false'});
      var defs = svgEl('defs');
      var pg = svgEl('linearGradient', {id: 'ny-pile-' + cfg.seed, gradientUnits: 'userSpaceOnUse',
        x1: '0', y1: '0', x2: '0', y2: String(pile.body + 3)});
      (isDark
        ? [['0', '#ffffff'], ['0.45', '#e6eef8'], ['1', '#a7b9cd']]
        : [['0', '#ffffff'], ['0.45', '#eef4fb'], ['1', '#b4c8dc']]
      ).forEach(function (st) {
        pg.appendChild(svgEl('stop', {offset: st[0], 'stop-color': st[1]}));
      });
      defs.appendChild(pg);
      var sg = svgEl('linearGradient', {id: 'ny-shade-' + cfg.seed, x1: '0', y1: '0', x2: '0', y2: '1'});
      var shadeCol = isDark ? '#000000' : '#5f7d99';
      [['0', isDark ? '0.42' : '0.2'], ['0.5', isDark ? '0.16' : '0.08'], ['1', '0']].forEach(function (st) {
        sg.appendChild(svgEl('stop', {offset: st[0], 'stop-color': shadeCol, 'stop-opacity': st[1]}));
      });
      defs.appendChild(sg);
      svg.appendChild(defs);
      // тень на панели под сугробом; по краям гаснет вместе со снегом
      var shade = 'M0 ' + pile.body;
      var shH = CAP_BELOW - 1, x;
      for (x = 0; x <= w; x += 4) shade += ' L' + x + ' ' + (pile.body + 1 + shH * pile.fade(x)).toFixed(2);
      shade += ' L' + w + ' ' + pile.body + ' Z';
      svg.appendChild(svgEl('path', {d: shade, 'class': 'ny-cap-shade',
        fill: 'url(#ny-shade-' + cfg.seed + ')'}));
      var pileEl = svgEl('path', {d: pile.d, 'class': 'ny-cap-pile'});
      pileEl.style.fill = 'url(#ny-pile-' + cfg.seed + ')';
      svg.appendChild(pileEl);
      // искорки внутри наноса — только там, где снег толстый
      var sparks = Math.max(2, Math.round(w / 130)), tries = 0;
      while (sparks > 0 && tries++ < 80) {
        var sx = Math.round(w * (0.08 + pile.rnd() * 0.84));
        var ty = pile.pts[sx][1];
        if (pile.body - ty < 9) continue;
        var cy = ty + (pile.body - ty) * (0.25 + pile.rnd() * 0.35);
        var dot = svgEl('circle', {cx: sx, cy: cy.toFixed(1),
          r: (0.9 + pile.rnd() * 0.7).toFixed(2), 'class': 'ny-cap-spark'});
        dot.style.animationDelay = (-pile.rnd() * 3.4).toFixed(2) + 's';
        svg.appendChild(dot);
        sparks--;
      }
      cap.replaceChildren(svg);
    }
  }

  // ── снежинки ─────────────────────────────────────────────────────
  function renderSnow() {
    var sidebar = document.querySelector('.sidebar');
    if (!sidebar) return;
    var layer = sidebar.querySelector('.ny-layer--snow');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-layer ny-layer--snow';
      layer.setAttribute('aria-hidden', 'true');
      sidebar.appendChild(layer);
    }
    var h = sidebar.clientHeight;
    if (h < 240) { layer.style.display = 'none'; return; }
    layer.style.display = '';

    while (layer.firstChild) layer.removeChild(layer.firstChild);
    var rnd = prng(20261231);
    var count = h > 700 ? 10 : 7;
    for (var i = 0; i < count; i++) {
      var size = 9 + rnd() * 7;
      var flake = document.createElement('i');
      flake.className = 'ny-flake';
      flake.setAttribute('aria-hidden', 'true');
      flake.style.left = (3 + rnd() * 88).toFixed(1) + '%';
      flake.style.setProperty('--ny-size', size.toFixed(1) + 'px');
      flake.style.setProperty('--ny-span', (h + 24) + 'px');
      flake.style.setProperty('--ny-dur', (11 + rnd() * 9).toFixed(1) + 's');
      flake.style.setProperty('--ny-delay', (-rnd() * 18).toFixed(1) + 's');
      flake.style.setProperty('--ny-drift', ((rnd() * 2 - 1) * 16).toFixed(0) + 'px');
      flake.style.setProperty('--ny-spin', (9 + rnd() * 12).toFixed(1) + 's');
      flake.style.setProperty('--ny-o', (0.26 + rnd() * 0.24).toFixed(2));
      layer.appendChild(flake);
    }
  }

  // Бумажные флажки на провисающем шнуре, как на референсе.
  // Две строки сохраняют читаемость внутри 54px шапки и на телефоне.
  // Подвеска-флажки: шнур закреплён в НИЖНИХ углах main-header (левом и правом)
  // и провисает вниз. Отдельный абсолютный слой на всю ширину шапки, в её
  // flex-раскладке не участвует и клики не перехватывает.
  function greetingText(isNewYear, w) {
    if (isNewYear) return w >= 620 ? 'С НОВЫМ 2027 ГОДОМ!' : 'С НОВЫМ 2027!';
    return w >= 620 ? 'С НАСТУПАЮЩИМ НОВЫМ ГОДОМ!' : 'С НАСТУПАЮЩИМ!';
  }

  function renderGreeting() {
    var header = document.querySelector('.chat-main > .main-header');
    if (!header) return;
    var banner = header.querySelector('.ny-header-banner');
    if (!banner) {
      banner = document.createElement('div');
      banner.className = 'ny-header-banner';
      banner.setAttribute('role', 'img');
      header.appendChild(banner);
    }
    var rect = header.getBoundingClientRect();
    var w = Math.round(rect.width), h = Math.round(rect.height);
    if (blocked() || w < 120 || h < 20) { banner.hidden = true; return; }
    banner.hidden = false;

    var isNewYear = Date.now() >= GREETING_AT;
    var state = isNewYear ? 'new-year' : 'upcoming';
    var key = state + ':' + w + 'x' + h;
    if (banner.dataset.key === key) return;
    banner.dataset.key = key;
    banner.dataset.greeting = state;
    banner.setAttribute('aria-label', isNewYear ? 'С Новым 2027 годом!' : 'С наступающим Новым годом!');
    banner.replaceChildren();

    // Провис зависит от ширины: на телефоне мельче, на десктопе заметнее.
    var sag = Math.max(12, Math.min(34, w * 0.03));
    var flagH = Math.max(11, Math.min(19, w * 0.018));
    var y0 = 1;                      // линия крепления = нижняя кромка шапки
    var svgH = Math.ceil(y0 + sag + flagH + 4);
    var svg = svgEl('svg', {width: w, height: svgH, viewBox: '0 0 ' + w + ' ' + svgH,
      'aria-hidden': 'true', focusable: 'false'});
    svg.style.top = (h - y0) + 'px';

    var e = 5;
    svg.appendChild(svgEl('path', {d: 'M' + e + ' ' + y0 + ' Q' + (w / 2) + ' ' + (y0 + 2 * sag) + ' ' + (w - e) + ' ' + y0,
      'class': 'ny-banner-cord'}));
    [e, w - e].forEach(function (x) {
      svg.appendChild(svgEl('circle', {cx: x, cy: y0, r: 2.2, 'class': 'ny-banner-pin'}));
    });

    var text = greetingText(isNewYear, w);
    var colors = ['#a9584f', '#9c8049', '#566e5c', '#5a7f86'];
    var glyphs = [];
    for (var i = 0; i < text.length; i++) {
      if (text[i] === ' ') continue;
      glyphs.push({ch: text[i], gap: i > 0 && text[i - 1] === ' '});
    }
    var n = glyphs.length;
    var pad = 20;
    // пробел между словами — увеличенный шаг, иначе флажки сливаются в одну ленту
    var gaps = 0;
    for (var g0 = 0; g0 < n; g0++) if (glyphs[g0].gap) gaps++;
    var units = (n - 1) + gaps * 0.9;
    var step = n > 1 ? (w - 2 * pad) / units : 0;
    var flagW = Math.min(24, step * 0.72);
    var rnd = prng(4711);
    var cursor = pad;
    for (var k = 0; k < n; k++) {
      if (glyphs[k].gap) cursor += step * 0.9;
      var x = cursor;
      cursor += step;
      var t = x / w;
      var y = y0 + 4 * sag * t * (1 - t);
      var angle = Math.atan(4 * sag * (1 - 2 * t) / w) * 180 / Math.PI;
      // лёгкий случайный наклон флажка + покачивание вокруг точки крепления
      var tilt = angle + (rnd() - 0.5) * 10;
      var g = svgEl('g', {transform: 'translate(' + x.toFixed(1) + ' ' + y.toFixed(1) + ') rotate(' + tilt.toFixed(2) + ')'});
      var sw = svgEl('g', {'class': 'ny-banner-swing'});
      sw.style.animationDelay = (-rnd() * 4).toFixed(2) + 's';
      sw.style.setProperty('--ny-sway', (0.7 + rnd() * 0.6).toFixed(2));
      sw.appendChild(svgEl('path', {d: 'M' + (-flagW / 2) + ' 0H' + (flagW / 2) + 'V' + flagH +
        'L0 ' + (flagH * 0.82) + 'L' + (-flagW / 2) + ' ' + flagH + 'Z',
        fill: colors[k % colors.length], 'class': 'ny-banner-flag'}));
      var letter = svgEl('text', {x: 0, y: flagH * 0.7, 'text-anchor': 'middle', 'class': 'ny-banner-letter'});
      letter.style.fontSize = Math.max(8, Math.min(11.5, flagW * 0.56)).toFixed(1) + 'px';
      letter.textContent = glyphs[k].ch;
      sw.appendChild(letter);
      g.appendChild(sw);
      svg.appendChild(g);
    }
    banner.appendChild(svg);
  }

  function updateGreeting() {
    if (greetingTimer) { clearTimeout(greetingTimer); greetingTimer = 0; }
    if (blocked()) return;
    renderGreeting();
    // setTimeout has a signed 32-bit delay limit. No polling/rAF loop.
    var remaining = GREETING_AT - Date.now();
    if (remaining > 0) greetingTimer = setTimeout(updateGreeting, Math.min(remaining, 2147483647));
  }

  function resumeGreeting() {
    if (!document.hidden) updateGreeting();
  }

  function renderAll() {
    if (blocked()) return;
    renderEdge();
    renderCaps();
    renderSnow();
    renderGreeting();
  }

  function schedule() {
    if (rafId) return;
    rafId = window.requestAnimationFrame(function () {
      rafId = 0;
      renderAll();
    });
  }

  function scheduleCaps() {
    if (capRafId) return;
    capRafId = window.requestAnimationFrame(function () {
      capRafId = 0;
      if (!blocked()) renderCaps();
    });
  }

  function mount() {
    if (ro) ro.disconnect();
    if (messagesObserver) messagesObserver.disconnect();
    if (sidebarObserver) sidebarObserver.disconnect();
    window.removeEventListener('resize', schedule);
    renderAll();
    updateGreeting();
    document.removeEventListener('visibilitychange', resumeGreeting);
    document.addEventListener('visibilitychange', resumeGreeting);
    window.removeEventListener('focus', updateGreeting);
    window.addEventListener('focus', updateGreeting);
    var sidebar = document.querySelector('.sidebar');
    if (window.ResizeObserver) {
      ro = new ResizeObserver(schedule);
      if (sidebar) ro.observe(sidebar);
      var btn = document.getElementById('new-chat-btn');
      if (btn) ro.observe(btn);
      var headerEl = document.querySelector('.chat-main > .main-header');
      if (headerEl) ro.observe(headerEl);
    }
    if (sidebar) {
      // мобильная шторка открывается классом .open (transform), размер не меняется
      sidebarObserver=new MutationObserver(schedule);
      sidebarObserver.observe(sidebar, {attributes:true, attributeFilter:['class', 'style']});
      // шторка едет transition'ом 250 мс: класс уже сменился, а прямоугольник ещё нет
      sidebar.addEventListener('transitionend', schedule);
    }
    // поле ввода пересобирается при открытии чата: следим за его контейнером,
    // чтобы шапка снега переехала на новый .chat-input-box
    var inputHost=document.querySelector('#view-agent .message-input-container');
    if (inputHost) {
      inputObserver=new MutationObserver(scheduleCaps);
      inputObserver.observe(inputHost, {childList:true});
    }
    // скролл ловим в capture: прокручивается внутренний контейнер, а не окно
    window.addEventListener('scroll', scheduleCaps, true);
    window.addEventListener('resize', schedule);
    scheduleCaps();
  }

  function unmount() {
    if (greetingTimer) { clearTimeout(greetingTimer); greetingTimer = 0; }
    document.removeEventListener('visibilitychange', resumeGreeting);
    window.removeEventListener('focus', updateGreeting);
    if (ro) { ro.disconnect(); ro=null; }
    if (messagesObserver) { messagesObserver.disconnect(); messagesObserver=null; }
    if (sidebarObserver) { sidebarObserver.disconnect(); sidebarObserver=null; }
    if (inputObserver) { inputObserver.disconnect(); inputObserver=null; }
    window.removeEventListener('scroll', scheduleCaps, true);
    var sb = document.querySelector('.sidebar');
    if (sb) sb.removeEventListener('transitionend', schedule);
    window.removeEventListener('resize', schedule);
    if (rafId) { cancelAnimationFrame(rafId); rafId=0; }
    if (capRafId) { cancelAnimationFrame(capRafId); capRafId=0; }
    if (capSeen) capSeen = new WeakSet();
    var nodes = document.querySelectorAll('.sidebar .ny-layer, .ny-edge-fixed, .ny-header-banner, .ny-caps-fixed');
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].parentNode) nodes[i].parentNode.removeChild(nodes[i]);
    }
  }

  window.NewYearUI = {
    enable: function () { document.documentElement.removeAttribute('data-ny-off'); mount(); },
    disable: function () { document.documentElement.setAttribute('data-ny-off', '1'); unmount(); },
    refresh: function () { if (!blocked()) { unmount(); mount(); } }
  };

  function init() {
    if (blocked()) return;
    mount();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
