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
  var BULBS = ['#ffd166', '#e63946', '#4cc9f0', '#43c463', '#ff7ac6', '#f4a261'];
  var messagesObserver = null;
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

  // Скруглённый контур: обвиваем именно границу, а не вешаем прямую нить рядом.
  function outline(x, y, w, h, r) {
    return 'M' + (x+r) + ',' + y + ' H' + (x+w-r) +
      ' Q' + (x+w) + ',' + y + ' ' + (x+w) + ',' + (y+r) +
      ' V' + (y+h-r) + ' Q' + (x+w) + ',' + (y+h) + ' ' + (x+w-r) + ',' + (y+h) +
      ' H' + (x+r) + ' Q' + x + ',' + (y+h) + ' ' + x + ',' + (y+h-r) +
      ' V' + (y+r) + ' Q' + x + ',' + y + ' ' + (x+r) + ',' + y + ' Z';
  }

  function garland(svg, d, amplitude, spacing) {
    var guide = svgEl('path', {d: d, fill: 'none', stroke: 'none'});
    svg.appendChild(guide);
    var length = guide.getTotalLength();
    var waves = Math.max(1, Math.round(length / 32));
    function point(t) {
      var p = guide.getPointAtLength((t + length) % length);
      var a = guide.getPointAtLength((t - .5 + length) % length);
      var b = guide.getPointAtLength((t + .5) % length);
      var dx = b.x-a.x, dy = b.y-a.y, norm = Math.hypot(dx, dy) || 1;
      var offset = amplitude * Math.sin(t / length * waves * Math.PI * 2);
      return {x: p.x-dy/norm*offset, y: p.y+dx/norm*offset,
              nx: -dy/norm, ny: dx/norm};
    }
    var count = Math.ceil(length / 2), wire = '';
    for (var i=0; i<count; i++) {
      var p = point(i/count*length);
      wire += (i ? ' L' : 'M') + p.x.toFixed(2) + ',' + p.y.toFixed(2);
    }
    svg.appendChild(svgEl('path', {'class':'ny-wire', d:wire+' Z'}));
    var bulbs = Math.max(4, Math.round(length/spacing));
    for (var j=0; j<bulbs; j++) {
      var q = point((j+.25)/bulbs*length), color = BULBS[j%BULBS.length];
      // Патрон и вытянутая колба поперёк нити: видна намотка вокруг кромки.
      var angle = Math.atan2(q.ny,q.nx)*180/Math.PI + (j%2 ? 180 : 0);
      var g=svgEl('g', {'class':'ny-bulb', transform:'translate('+q.x+','+q.y+') rotate('+angle+')'});
      g.style.animationDelay=(-.28*j).toFixed(2)+'s';
      g.appendChild(svgEl('ellipse', {'class':'ny-glow', cx:0, cy:0, rx:3.3, ry:3, fill:color}));
      g.appendChild(svgEl('rect', {x:-2.2, y:-.8, width:1.5, height:1.6, rx:.4, fill:'#45604e'}));
      g.appendChild(svgEl('ellipse', {cx:.6, cy:0, rx:1.8, ry:1.25, fill:color}));
      svg.appendChild(g);
    }
    guide.remove();
  }

  function renderButton() {
    var btn=document.getElementById('new-chat-btn');
    if (!btn || !btn.parentNode) return;
    var host=btn.parentNode;
    host.classList.add('ny-actions');
    var layer=host.querySelector('.ny-layer--btn');
    if (!layer) {
      layer=document.createElement('div'); layer.className='ny-layer ny-layer--btn';
      layer.setAttribute('aria-hidden','true'); host.appendChild(layer);
    }
    var hb=host.getBoundingClientRect(), bb=btn.getBoundingClientRect();
    if (!hb.width || !bb.width) return;
    var svg=svgEl('svg', {width:hb.width, height:hb.height, viewBox:'0 0 '+hb.width+' '+hb.height});
    layer.replaceChildren(svg);
    garland(svg, outline(bb.left-hb.left, bb.top-hb.top, bb.width, bb.height, 7), 2, 22);
  }

  function renderEdge() {
    var sidebar=document.querySelector('.sidebar');
    if (!sidebar) return;
    var layer=sidebar.querySelector('.ny-layer--edge');
    if (!layer) {
      layer=document.createElement('div'); layer.className='ny-layer ny-layer--edge';
      layer.setAttribute('aria-hidden','true'); sidebar.appendChild(layer);
    }
    var w=sidebar.clientWidth, h=sidebar.clientHeight;
    if (w<10 || h<30) return;
    var svg=svgEl('svg', {width:w, height:h, viewBox:'0 0 '+w+' '+h});
    layer.replaceChildren(svg);
    garland(svg, outline(4,4,w-8,h-8,5), 1.5, 32);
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
    renderButton();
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
    window.removeEventListener('resize', schedule);
    if (rafId) { cancelAnimationFrame(rafId); rafId=0; }
    var nodes = document.querySelectorAll('.sidebar .ny-layer, .ny-chat-tree, .ny-header-banner');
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
