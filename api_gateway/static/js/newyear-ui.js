/*!
 * newyear-ui.js — новогоднее убранство сайдбара (ветка happy-new-year).
 *
 *  - гирлянда из лампочек по контуру кнопки «Новый чат» (свет идёт волной,
 *    на ховер лампочки разгораются);
 *  - обвивающая контур сайдбара гирлянда и ёлка в углу области сообщений;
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
  var BULBS = ['#199ead', '#934b3c', '#d1b338', '#a5aa3d'];
  var SOCKET = '#484743';
  var messagesObserver = null;
  var sidebarObserver = null;
  var rafId = 0;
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

  function verticalGarland(svg, x, h) {
    var amp = 3.4, per = 96, step = 2;
    function px(y) { return x + amp * Math.sin(y / per * Math.PI * 2); }
    var wire = '';
    for (var y = -6; y <= h + 6; y += step) {
      wire += (y === -6 ? 'M' : ' L') + px(y).toFixed(2) + ',' + y;
    }
    svg.appendChild(svgEl('path', {'class': 'ny-wire', d: wire}));
    var spacing = 34, rnd = prng(20261231), idx = 0;
    for (var by = 22; by < h - 16; by += spacing, idx++) {
      var side = idx % 2 ? 1 : -1;
      // перпендикуляр к проводу с небольшим наклоном вниз: лампы свисают, а не торчат
      var droop = 64 + rnd() * 18;
      var angle = side * (90 - droop);
      var g = svgEl('g', {'class': 'ny-bulb',
        transform: 'translate(' + px(by).toFixed(2) + ',' + by + ') rotate(' + angle.toFixed(1) + ')'});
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

  // Нить висит на самой границе сайдбара и области сообщений: половина
  // лампочек заходит в чат. Сайдбар обрезает overflow, поэтому слой живёт
  // в body как fixed и просто едет за правой кромкой сайдбара.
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
    var w = 28, h = Math.max(r.height, window.innerHeight);
    layer.style.left = (r.right - w / 2) + 'px';
    layer.style.top = '0px';
    layer.style.width = w + 'px';
    layer.style.height = h + 'px';
    var svg = layer.querySelector('svg') || svgEl('svg');
    svg.setAttribute('width', w); svg.setAttribute('height', h);
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    if (!svg.parentNode) layer.appendChild(svg);
    svg.replaceChildren();
    verticalGarland(svg, w / 2, h);
  }

  // Отдельный fixed-слой привязан к viewport области сообщений: не попадает
  // в flex-ленту, не скроллится с баблами и не растворяется из-за fade-top.
  function renderTree() {
    var messages=document.querySelector('.chat-messages:not(.gc-messages)');
    var tree=document.querySelector('.ny-chat-tree');
    if (blocked() || !messages || !messages.getClientRects().length) {
      if (tree) tree.hidden=true;
      return;
    }
    if (!tree) {
      tree=document.createElement('div'); tree.className='ny-chat-tree';
      tree.setAttribute('aria-hidden','true');
      tree.innerHTML=`<svg viewBox="0 0 160 220" fill="none" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="ny-fir" x1="30" y1="70" x2="132" y2="180" gradientUnits="userSpaceOnUse"><stop stop-color="#398665"/><stop offset=".5" stop-color="#1d6048"/><stop offset="1" stop-color="#103f35"/></linearGradient>
          <linearGradient id="ny-gold" x1="30" y1="0" x2="120" y2="200" gradientUnits="userSpaceOnUse"><stop stop-color="#fff0ad"/><stop offset=".5" stop-color="#e4b85c"/><stop offset="1" stop-color="#b58030"/></linearGradient>
        </defs>
        <ellipse cx="82" cy="207" rx="68" ry="8" fill="currentColor" opacity=".07"/>
        <path d="M72 172h18v33H72z" fill="#866046"/><path d="M74 177h5v26h-5z" fill="#ad7e50"/>
        <path d="M80 20C70 43 57 58 47 69l14-2C49 89 36 103 29 111l18-3C36 130 23 146 12 158l24-4-20 27c27 11 99 11 128 0l-20-27 24 4c-12-13-25-30-35-50l18 3c-9-10-23-26-33-44l15 2C102 56 89 38 80 20Z" fill="url(#ny-fir)"/>
        <path d="M80 28C70 49 61 60 53 66l15-3M64 76c-8 15-17 25-26 31l19-4M50 119c-8 15-17 27-27 35l23-5M37 163l-12 15" stroke="#78b193" stroke-opacity=".36" stroke-width="2" stroke-linecap="round"/>
        <path d="M61 65q21 13 41 4M44 104q34 23 73 4M29 151q49 26 103 3" stroke="url(#ny-gold)" stroke-width="2.3" stroke-linecap="round"/>
        <path d="m80 3 4.8 9.7 10.7 1.6-7.7 7.5 1.8 10.7L80 27.4l-9.6 5.1 1.8-10.7-7.7-7.5 10.7-1.6Z" fill="url(#ny-gold)"/>
        <g fill="#d94f5b"><circle cx="68" cy="79" r="4.3"/><circle cx="103" cy="126" r="4.7"/><circle cx="53" cy="165" r="5"/></g>
        <g fill="#efd28a"><circle cx="89" cy="52" r="3"/><circle cx="54" cy="121" r="3.8"/><circle cx="115" cy="166" r="4"/><circle cx="81" cy="142" r="3.2"/></g>
        <g fill="#80bfd0"><circle cx="91" cy="93" r="3.6"/><circle cx="72" cy="114" r="3.2"/><circle cx="87" cy="175" r="4.5"/></g>
        <g fill="#fff4ce" class="ny-tree-lights"><circle cx="75" cy="46" r="1.7"/><circle cx="58" cy="93" r="1.7"/><circle cx="97" cy="113" r="1.7"/><circle cx="39" cy="143" r="1.7"/><circle cx="94" cy="158" r="1.7"/><circle cx="124" cy="177" r="1.7"/></g>
        <rect x="20" y="186" width="33" height="23" rx="3" fill="#bd5664"/><path d="M34 186h5v23h-5z" fill="#f2d394"/>
        <path d="M36 187c-19-3-13-14-5-8l5 8c0-15 17-11 0 0Z" stroke="#f2d394" stroke-width="2"/>
        <rect x="105" y="190" width="31" height="20" rx="3" fill="#d6b66e"/><path d="M117 190h5v20h-5z" fill="#f7e5b6"/>
      </svg>`;
      document.body.appendChild(tree);
    }
    var r=messages.getBoundingClientRect(), mobile=window.innerWidth<=720;
    var w=mobile?64:128, h=w*220/160, gap=mobile?5:14;
    tree.hidden=r.height<h+gap || r.width<w+gap;
    tree.style.width=w+'px'; tree.style.height=h+'px';
    tree.style.left=(r.right-w-gap)+'px'; tree.style.top=(r.bottom-h-gap)+'px';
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
  function renderGreeting() {
    var header = document.querySelector('.chat-main > .main-header');
    if (!header) return;
    var banner = header.querySelector('.ny-header-banner');
    if (!banner) {
      banner = document.createElement('div');
      banner.className = 'ny-header-banner';
      banner.setAttribute('role', 'img');
      var actions = header.querySelector('.header-actions');
      header.insertBefore(banner, actions);
    }
    var isNewYear = Date.now() >= GREETING_AT;
    var state = isNewYear ? 'new-year' : 'upcoming';
    if (banner.dataset.greeting === state) return;
    banner.dataset.greeting = state;
    banner.setAttribute('aria-label', isNewYear ? 'С Новым 2027 годом!' : 'С наступающим Новым годом!');
    banner.replaceChildren();
    var svg = svgEl('svg', {viewBox: '0 0 340 50', 'aria-hidden': 'true', focusable: 'false'});
    var top = svgEl('text', {x: 170, y: 12, 'text-anchor': 'middle', 'class': 'ny-greeting-caption'});
    top.textContent = isNewYear ? 'С НОВЫМ' : 'С НАСТУПАЮЩИМ';
    svg.appendChild(top);
    svg.appendChild(svgEl('path', {d: 'M8 16 Q170 38 332 16', 'class': 'ny-banner-cord'}));
    [8, 332].forEach(function (x) {
      svg.appendChild(svgEl('circle', {cx: x, cy: 16, r: 2, fill: '#b29458'}));
    });
    var text = isNewYear ? '2027 ГОДОМ!' : 'НОВЫМ ГОДОМ!';
    var colors = ['#b74646', '#b08b35', '#386e58', '#40818b'];
    var step = 25, start = 170 - (text.length - 1) * step / 2;
    for (var i = 0; i < text.length; i++) {
      if (text[i] === ' ') continue;
      var x = start + i * step;
      var t = (x - 8) / 324;
      var y = 16 + 44 * t * (1 - t);
      var angle = Math.atan((44 - 88 * t) / 324) * 180 / Math.PI;
      var flag = svgEl('g', {transform: 'translate(' + x + ' ' + y + ') rotate(' + angle + ')'});
      flag.appendChild(svgEl('path', {d: 'M-10 0H10V22L0 18L-10 22Z', fill: colors[i % colors.length], 'class': 'ny-banner-flag'}));
      flag.appendChild(svgEl('path', {d: 'M-10 2H10', stroke: '#fff', 'stroke-opacity': '.22'}));
      var letter = svgEl('text', {x: 0, y: 14, 'text-anchor': 'middle', 'class': 'ny-banner-letter'});
      letter.textContent = text[i];
      flag.appendChild(letter);
      svg.appendChild(flag);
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
    renderSnow();
    renderTree();
    renderGreeting();
  }

  function schedule() {
    if (rafId) return;
    rafId = window.requestAnimationFrame(function () {
      rafId = 0;
      renderAll();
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
      var messages=document.querySelector('.chat-messages:not(.gc-messages)');
      if (messages) ro.observe(messages);
    }
    if (sidebar) {
      // мобильная шторка открывается классом .open (transform), размер не меняется
      sidebarObserver=new MutationObserver(schedule);
      sidebarObserver.observe(sidebar, {attributes:true, attributeFilter:['class', 'style']});
      // шторка едет transition'ом 250 мс: класс уже сменился, а прямоугольник ещё нет
      sidebar.addEventListener('transitionend', schedule);
    }
    var messages=document.querySelector('.chat-messages:not(.gc-messages)');
    if (messages) {
      messagesObserver=new MutationObserver(renderTree);
      messagesObserver.observe(messages, {attributes:true, attributeFilter:['class']});
    }
    window.addEventListener('resize', schedule);
  }

  function unmount() {
    if (greetingTimer) { clearTimeout(greetingTimer); greetingTimer = 0; }
    document.removeEventListener('visibilitychange', resumeGreeting);
    window.removeEventListener('focus', updateGreeting);
    if (ro) { ro.disconnect(); ro=null; }
    if (messagesObserver) { messagesObserver.disconnect(); messagesObserver=null; }
    if (sidebarObserver) { sidebarObserver.disconnect(); sidebarObserver=null; }
    var sb = document.querySelector('.sidebar');
    if (sb) sb.removeEventListener('transitionend', schedule);
    window.removeEventListener('resize', schedule);
    if (rafId) { cancelAnimationFrame(rafId); rafId=0; }
    var nodes = document.querySelectorAll('.sidebar .ny-layer, .ny-edge-fixed, .ny-chat-tree, .ny-header-banner');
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
