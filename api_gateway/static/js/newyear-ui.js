/*!
 * newyear-ui.js — новогоднее убранство сайдбара (ветка happy-new-year).
 *
 *  - гирлянда из лампочек по контуру кнопки «Новый чат» (свет идёт волной,
 *    на ховер лампочки разгораются);
 *  - вертикальная гирлянда с лампочками и ёлочкой по правому краю сайдбара;
 *  - редкие медленные снежинки.
 *
 * Всё декоративное: слои pointer-events:none, в разметку и обработчики чата
 * не вмешиваются. Размеры считаются по фактическим прямоугольникам, поэтому
 * сайдбар можно тащить за край, а мобильную шторку открывать-закрывать.
 * Выключается тем же флагом, что и курсор: <html data-ny-off="1">.
 */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var BULBS = ['#ffd166', '#e63946', '#4cc9f0', '#43c463', '#ff7ac6', '#f4a261'];
  var EDGE_BULBS = ['#ffd166', '#e63946', '#4cc9f0', '#43c463'];
  var TREE_W = 16;
  var TREE_H = 34;

  var layers = null;
  var rafId = 0;
  var ro = null;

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

  // ── гирлянда вокруг кнопки «Новый чат» ────────────────────────────
  function renderButton() {
    var btn = document.getElementById('new-chat-btn');
    if (!btn || !btn.parentNode) return;
    var host = btn.parentNode;
    host.classList.add('ny-actions');

    var layer = host.querySelector('.ny-layer--btn');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-layer ny-layer--btn';
      layer.setAttribute('aria-hidden', 'true');
      host.appendChild(layer);
    }

    var hb = host.getBoundingClientRect();
    var bb = btn.getBoundingClientRect();
    if (!hb.width || !hb.height || !bb.width || !bb.height) return;

    var x = bb.left - hb.left;
    var y = bb.top - hb.top;
    var w = bb.width;
    var h = bb.height;
    var r = 7;

    // контур по рамке кнопки — по нему раскладываем лампочки
    var d = 'M' + (x + r) + ',' + y +
      ' H' + (x + w - r) +
      ' A' + r + ',' + r + ' 0 0 1 ' + (x + w) + ',' + (y + r) +
      ' V' + (y + h - r) +
      ' A' + r + ',' + r + ' 0 0 1 ' + (x + w - r) + ',' + (y + h) +
      ' H' + (x + r) +
      ' A' + r + ',' + r + ' 0 0 1 ' + x + ',' + (y + h - r) +
      ' V' + (y + r) +
      ' A' + r + ',' + r + ' 0 0 1 ' + (x + r) + ',' + y + ' Z';

    var svg = svgEl('svg', {
      viewBox: '0 0 ' + hb.width + ' ' + hb.height,
      width: hb.width,
      height: hb.height
    });
    var wire = svgEl('path', { 'class': 'ny-wire', d: d });
    svg.appendChild(wire);
    while (layer.firstChild) layer.removeChild(layer.firstChild);
    layer.appendChild(svg);

    var total = wire.getTotalLength();
    if (!total) return;
    var n = Math.max(8, Math.round(total / 24));
    for (var i = 0; i < n; i++) {
      var p = wire.getPointAtLength(total * (i + 0.5) / n);
      var g = svgEl('g', { 'class': 'ny-bulb', fill: BULBS[i % BULBS.length] });
      g.style.animationDelay = (-0.28 * i).toFixed(2) + 's';
      g.appendChild(svgEl('circle', { 'class': 'ny-glow', cx: p.x, cy: p.y, r: 4.6 }));
      g.appendChild(svgEl('circle', { cx: p.x, cy: p.y, r: 1.85 }));
      svg.appendChild(g);
    }
  }

  // ── вертикальная гирлянда + ёлочка по правому краю ────────────────
  function treeGroup(x, y) {
    // ёлочка в локальных координатах TREE_W×TREE_H, прижата низом к y + TREE_H
    var g = svgEl('g', { 'class': 'ny-tree', transform: 'translate(' + x + ',' + y + ')' });
    g.appendChild(svgEl('path', {
      'class': 'ny-tree__tier',
      d: 'M' + (TREE_W / 2) + ',0 L' + (TREE_W / 2 + 4.1) + ',9.5 H' + (TREE_W / 2 - 4.1) + ' Z'
    }));
    g.appendChild(svgEl('path', {
      'class': 'ny-tree__tier',
      d: 'M' + (TREE_W / 2) + ',5.5 L' + (TREE_W / 2 + 6.4) + ',18.5 H' + (TREE_W / 2 - 6.4) + ' Z'
    }));
    g.appendChild(svgEl('path', {
      'class': 'ny-tree__tier',
      d: 'M' + (TREE_W / 2) + ',12.5 L' + TREE_W + ',28.5 H0 Z'
    }));
    g.appendChild(svgEl('rect', {
      'class': 'ny-tree__trunk', x: TREE_W / 2 - 1.2, y: 28.5, width: 2.4, height: 4.5, rx: .6
    }));
    var star = svgEl('path', {
      'class': 'ny-tree__star',
      d: 'M8,-1.5 L9,1.2 L11.6,1.4 L9.4,2.9 L10.1,5.6 L8,3.9 L5.9,5.6 L6.6,2.9 L4.4,1.4 L7,1.2 Z'
    });
    g.appendChild(star);

    // огоньки на ветках
    var pts = [[8, 7.6], [6.4, 14], [9.8, 13.4], [5, 22.5], [8.4, 21.4], [11.6, 23]];
    for (var i = 0; i < pts.length; i++) {
      var b = svgEl('circle', {
        'class': 'ny-bulb',
        cx: pts[i][0], cy: pts[i][1], r: 1.05,
        fill: BULBS[(i + 2) % BULBS.length]
      });
      b.style.animationDelay = (-0.45 * i).toFixed(2) + 's';
      g.appendChild(b);
    }
    return g;
  }

  function renderEdge() {
    var sidebar = document.querySelector('.sidebar');
    if (!sidebar) return;
    var layer = sidebar.querySelector('.ny-layer--edge');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-layer ny-layer--edge';
      layer.setAttribute('aria-hidden', 'true');
      sidebar.appendChild(layer);
    }

    var w = layer.clientWidth || 8;
    var h = layer.clientHeight;
    if (h < 90) { layer.style.display = 'none'; return; }
    layer.style.display = '';

    var cx = w / 2;
    var wireH = h - TREE_H + 3;   // нить доводим до верхушки ёлки
    if (wireH < 40) wireH = h - 6;

    var amp = 2;
    var phase = 0.8;
    var d = '';
    var lastX = 0;
    for (var y = 0; y <= wireH; y += 4) {
      var px = cx + amp * Math.sin(y * 0.048 + phase);
      d += (y ? ' L' : 'M') + px.toFixed(2) + ',' + y;
      lastX = px;
    }

    var svg = svgEl('svg', { viewBox: '0 0 ' + w + ' ' + h, width: w, height: h });
    svg.appendChild(svgEl('path', { 'class': 'ny-edge-wire', d: d }));

    // лампочки с шариками через каждые три
    var step = 30;
    var idx = 0;
    for (var yy = 14; yy < wireH - 6; yy += step) {
      var bx = cx + amp * Math.sin(yy * 0.048 + phase);
      var color = EDGE_BULBS[idx % EDGE_BULBS.length];
      if (idx % 3 === 2) {
        // ёлочный шарик
        var orn = svgEl('g', { 'class': 'ny-edge-ornament ny-bulb' });
        orn.style.animationDelay = (-0.5 * idx).toFixed(2) + 's';
        orn.appendChild(svgEl('circle', { 'class': 'ny-glow', cx: bx, cy: yy, r: 3.6, fill: color }));
        orn.appendChild(svgEl('circle', { cx: bx, cy: yy, r: 2.6, fill: color }));
        orn.appendChild(svgEl('circle', { 'class': 'ny-edge-ornament__shine', cx: bx - 1, cy: yy - 1, r: .9 }));
        svg.appendChild(orn);
      } else {
        var g = svgEl('g', { 'class': 'ny-bulb', fill: color });
        g.style.animationDelay = (-0.5 * idx).toFixed(2) + 's';
        g.appendChild(svgEl('circle', { 'class': 'ny-glow', cx: bx, cy: yy, r: 3.2 }));
        g.appendChild(svgEl('circle', { cx: bx, cy: yy, r: 1.9 }));
        svg.appendChild(g);
      }
      idx++;
    }

    // в узкой колонке центровать нечем: ставим правым краем к внутреннему краю
    svg.appendChild(treeGroup(w - 6 - TREE_W, h - TREE_H));

    while (layer.firstChild) layer.removeChild(layer.firstChild);
    layer.appendChild(svg);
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

  function renderAll() {
    if (blocked()) return;
    renderButton();
    renderEdge();
    renderSnow();
  }

  function schedule() {
    if (rafId) return;
    rafId = window.requestAnimationFrame(function () {
      rafId = 0;
      renderAll();
    });
  }

  function mount() {
    renderAll();
    var sidebar = document.querySelector('.sidebar');
    if (window.ResizeObserver) {
      ro = new ResizeObserver(schedule);
      if (sidebar) ro.observe(sidebar);
      var btn = document.getElementById('new-chat-btn');
      if (btn) ro.observe(btn);
    }
    window.addEventListener('resize', schedule);
  }

  function unmount() {
    var nodes = document.querySelectorAll('.sidebar .ny-layer');
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].parentNode) nodes[i].parentNode.removeChild(nodes[i]);
    }
    var host = document.querySelector('.ny-actions');
    if (host) host.classList.remove('ny-actions');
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
