/*!
 * newyear-ui.js — новогоднее убранство сайдбара (ветка happy-new-year).
 *
 *  - гирлянда из лампочек по контуру кнопки «Новый чат» (свет идёт волной,
 *    на ховер лампочки разгораются);
 *  - обвивающая контур сайдбара гирлянда и ёлка в углу области сообщений;
 *  - редкие медленные снежинки;
 *  - снежные шапки только в сайдбаре: .profile-section, #new-chat-btn;
 *  - интерьер активного чата: ель справа, окно с котом слева и ковёр на полу.
 *
 * Всё декоративное: слои pointer-events:none, в разметку и обработчики чата
 * не вмешиваются. Размеры считаются по фактическим прямоугольникам, поэтому
 * сайдбар можно тащить за край, а мобильную шторку открывать-закрывать.
 * Полностью выключается флагом: <html data-ny-off="1">.
 */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var BULBS = ['#199ead', '#934b3c', '#d1b338', '#a5aa3d'];
  var SOCKET = '#484743';
  var messagesObserver = null;
  var sidebarObserver = null;
  var layoutObserver = null;
  var trackRafId = 0;
  var trackUntil = 0;
  var inputObserver = null;
  var treeThemeObserver = null;
  var capSeen = typeof WeakSet === 'function' ? new WeakSet() : null;
  // ── снежные шапки на верхних кромках ───────────────────────────
  // sel — селектор цели, key — имя слоя, ch — высота шапки (px),
  // inset — на сколько отступить от краёв (скруглённые углы).
  var CAP_TARGETS = [
    {sel: '.profile-section', key: 'profile', ch: 6, inset: 4, seed: 11},
    {sel: '#new-chat-btn', key: 'newchat', ch: 5, inset: 2, seed: 23}
  ];
  var CAP_BELOW = 5;               // место для концов, спускающихся по скруглениям
  var rafId = 0;
  var capRafId = 0;
  var treeRafId = 0;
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
    var h = geo.h;
    // булавка — на нижнем правом углу кнопки «Новый чат»; от неё провод идёт
    // влево под кнопкой (и уходит за левый край панели), а у кромки плавно
    // закругляется и спускается вниз вдоль границы сайдбара и чата
    var pinX = geo.btn.x + geo.btn.w, pinY = geo.btn.y + geo.btn.h - 1;
    var rc = 11, yTop = pinY + rc;
    var vx = pinX + rc;                     // ось вертикального участка у верха
    // Gentle S-curves: 6px each side of the axis. Ease out of the corner
    // with a vertical tangent; all bulbs are sampled from this same path.
    function baseY(y) {
      var distance = y - yTop;
      var fade = Math.min(1, Math.max(0, distance / 48));
      fade = fade * fade * (3 - 2 * fade);
      return vx + 6 * fade * Math.sin(distance * Math.PI * 2 / 188);
    }
    var amp = 1.6, per = 76, step = 2, pts = [], cum = [], i, x, y;
    var xL = 0, xR = pinX;
    for (x = xL; x <= xR; x += step) {
      // волна гаснет к булавке, чтобы на повороте не было излома
      var fade = Math.min(1, (xR - x) / per);
      pts.push([x, pinY + amp * fade * Math.sin((x - xL) / per * Math.PI * 2)]);
    }
    pts.push([pinX, pinY]);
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
      var lean = dist < horLen ? 0 : -Math.atan2(
        pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1]) * 180 / Math.PI;
      var angle = side * (90 - droop) + lean;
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

  // Horizontal shift of the sidebar from its CSS transform (phone drawer slide).
  // During a transition getComputedStyle returns this frame's value.
  function shiftX(el) {
    var t = getComputedStyle(el).transform;
    if (!t || t === 'none') return 0;
    var m = /matrix(3d)?\(([^)]+)\)/.exec(t);
    if (!m) return 0;
    var v = m[2].split(',');
    return parseFloat(m[1] ? v[12] : v[4]) || 0;
  }

  // Phone drawer: .sidebar is position:fixed and slides with a transform
  // transition that runs on the compositor. Following it from rAF lags as soon
  // as the main thread is busy, so the decor layers get the same transition and
  // the drawer's end state while the class flips: both start in one frame.
  var LIST_SPLIT = /,(?![^(]*\))/;
  function drawerState(sb) {
    var cs = getComputedStyle(sb);
    if (cs.position !== 'fixed') return null;
    var props = cs.transitionProperty.split(LIST_SPLIT).map(function (s) { return s.trim(); });
    var durs = cs.transitionDuration.split(LIST_SPLIT), eases = cs.transitionTimingFunction.split(LIST_SPLIT);
    var i = props.indexOf('transform');
    if (i < 0) i = props.indexOf('all');
    var open = sb.classList.contains('open');
    return {open: open, x: open ? 0 : -sb.offsetWidth,
      dur: i < 0 ? '0s' : durs[i % durs.length].trim(),
      ease: i < 0 ? 'ease' : eases[i % eases.length].trim()};
  }

  function placeDecor(layer, sb, drawer, dx) {
    if (drawer) {
      layer.style.transition = 'transform ' + drawer.dur + ' ' + drawer.ease +
        ', visibility 0s linear ' + (drawer.open ? '0s' : drawer.dur);
      layer.style.visibility = drawer.open ? '' : 'hidden';
      layer.style.transform = 'translate3d(' + drawer.x + 'px,0,0)';
      layer.style.opacity = '';
      return;
    }
    layer.style.transition = '';
    layer.style.visibility = '';
    layer.style.transform = Math.abs(dx) > .01 ? 'translate3d(' + dx.toFixed(2) + 'px,0,0)' : '';
    var op = parseFloat(getComputedStyle(sb).opacity);
    layer.style.opacity = op < .999 ? op.toFixed(3) : '';
  }

  // Garland and snow caps sit right after .chat-layout. On phones the drawer
  // (.sidebar, z-index 900) is earlier in the DOM and every dialog (profile 900,
  // logout 950, search 960 ...) is later, so with the same z-index the decor is
  // above the drawer and under the dialogs. On desktop CSS drops it to 35.
  function mountDecor(layer) {
    var anchor = document.querySelector('.chat-layout');
    if (anchor && anchor.parentNode) {
      if (layer.previousElementSibling !== anchor || layer.parentNode !== anchor.parentNode) {
        anchor.parentNode.insertBefore(layer, anchor.nextSibling);
      }
    } else if (!layer.parentNode) {
      document.body.appendChild(layer);
    }
  }

  function renderEdge() {
    var sidebar = document.querySelector('.sidebar');
    var layer = document.querySelector('.ny-edge-fixed');
    if (!sidebar) { if (layer) layer.remove(); return; }
    var r = sidebar.getBoundingClientRect();
    var drawer = drawerState(sidebar);
    var dx = shiftX(sidebar);
    // A closed drawer keeps the layer (visibility:hidden, shifted out with it),
    // otherwise there is no start state for the next slide-in transition.
    var shown = drawer ? r.width > 20 : r.right > 4 && r.width > 20;
    if (!shown) { if (layer) layer.hidden = true; return; }
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-edge-fixed';
      layer.setAttribute('aria-hidden', 'true');
    }
    if (!layer.parentNode) mountDecor(layer);
    layer.hidden = false;
    // The garland is drawn at the sidebar's untransformed place; placeDecor
    // then moves the layer exactly like the sidebar.
    var right = r.right - dx;
    var btn = document.querySelector('#new-chat-btn');
    var br = btn ? btn.getBoundingClientRect() : null;
    var bx = br && br.height > 0 ? br.x - dx : Math.max(8, right - 242);
    var by = br && br.height > 0 ? br.y : 64;
    var bw = br && br.height > 0 ? br.width : 233;
    var bh = br && br.height > 0 ? br.height : 32;
    var h = Math.max(r.height, window.innerHeight);
    var w = Math.round(Math.max(right + 24, bx + bw + 24));
    layer.style.left = '0px';
    layer.style.top = '0px';
    layer.style.width = w + 'px';
    layer.style.height = h + 'px';
    placeDecor(layer, sidebar, drawer, dx);
    // Rebuild only when the geometry changes: a rebuild restarts the lamp
    // animations, and the tracker below calls this on every transition frame.
    var key = [w, h, bx, by, bw, bh].map(function (v) { return Math.round(v * 2) / 2; }).join(':');
    var svg = layer.querySelector('svg');
    if (svg && layer.dataset.key === key) return;
    layer.dataset.key = key;
    svg = svg || svgEl('svg');
    svg.setAttribute('width', w); svg.setAttribute('height', h);
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    if (!svg.parentNode) layer.appendChild(svg);
    svg.replaceChildren();
    verticalGarland(svg, {h: h, sbRight: right,
      btn: {x: bx, y: by, w: bw, h: bh}});
  }

  // Shallow, unequal drifts. The lower edge follows the target's actual
  // rounded top corners; the two ends turn down onto that edge, never float
  // at the height of the flat top or project past the rounded element.
  function snowPile(w, ch, cfg, edge) {
    var rnd = prng(cfg.seed);
    // Deliberately unequal footprints and small bare gaps, not one white
    // ribbon with identical waves running over the entire edge.
    var patches = {
      profile: [[0,.49, [[.35,.27,.76],[.71,.19,.30]]], [.67,1, [[.62,.31,.60]]]],
      newchat: [[0,.74, [[.30,.32,.88],[.72,.17,.34]]], [.84,1, [[.55,.34,.49]]]]
    }[cfg.key];
    function drop(x, radius) {
      if (!radius || x >= radius.x) return 0;
      var t = (radius.x - x) / radius.x;
      return radius.y * (1-Math.sqrt(Math.max(0,1-t*t)));
    }
    function support(x) {
      return ch + Math.max(drop(x+edge.left,edge.tl), drop(w-x+edge.right,edge.tr)) + .35;
    }
    function curve(points, underside) {
      var d='';
      for (var n=0;n<points.length-1;n++) {
        var a=points[Math.max(0,n-1)], b=points[n];
        var c=points[n+1], e=points[Math.min(points.length-1,n+2)];
        var x1=b[0]+(c[0]-a[0])/6, y1=b[1]+(c[1]-a[1])/6;
        var x2=c[0]-(e[0]-b[0])/6, y2=c[1]-(e[1]-b[1])/6;
        if (n===0) { x1=b[0]; y1=b[1]+(underside?1:-1)*Math.abs(c[1]-b[1])*.6; }
        if (n===points.length-2) { x2=c[0]; y2=c[1]+(underside?1:-1)*Math.abs(b[1]-c[1])*.6; }
        d+=' C'+x1.toFixed(2)+' '+y1.toFixed(2)+' '+x2.toFixed(2)+' '+y2.toFixed(2)+' '+c[0].toFixed(2)+' '+c[1].toFixed(2);
      }
      return d;
    }
    return patches.map(function (patch) {
      var start=w*patch[0], span=w*(patch[1]-patch[0]);
      var mounds=patch[2].map(function (p) {
        return {x:p[0]+(rnd()-.5)*.045, radius:p[1], height:ch*p[2]*(.92+rnd()*.16)};
      });
      var top=[],bottom=[],steps=Math.max(24,Math.ceil(span/1.5));
      for (var k=0;k<=steps;k++) {
        var t=k/steps,x=start+span*t,depth=ch*.04;
        for (var j=0;j<mounds.length;j++) {
          var z=(t-mounds[j].x)/mounds[j].radius;
          depth+=mounds[j].height*Math.exp(-z*z*1.6);
        }
        // Round, short runouts: the tangent turns down onto the support,
        // including along its corner radius. No long pointed raised tails.
        var f=Math.sqrt(Math.max(0,Math.sin(t*Math.PI))),base=support(x);
        top.push([x,base-Math.min(ch-.25,depth)*f]);
        bottom.push([x,base+(.28+.12*Math.sin(t*Math.PI*2+cfg.seed))*f]);
      }
      return 'M'+start.toFixed(2)+' '+top[0][1].toFixed(2)+curve(top,false)+curve(bottom.reverse(),true)+' Z';
    }).join(' ');
  }

  function capRadius(value, r) {
    var parts=value.split(/\s+/);
    function px(part, size) { return Math.max(0,parseFloat(part)||0)*(part.indexOf('%')>=0?size/100:1); }
    return {x:Math.min(r.width/2,px(parts[0],r.width)),
      y:Math.min(r.height,px(parts[1]||parts[0],r.height))};
  }

  function renderCaps() {
    var layer = document.querySelector('.ny-caps-fixed');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-caps-fixed';
      layer.setAttribute('aria-hidden', 'true');
    }
    if (!layer.parentNode) mountDecor(layer);
    // Both targets live in the sidebar: the layer moves and fades with it.
    var sb = document.querySelector('.sidebar');
    var sr = sb ? sb.getBoundingClientRect() : null;
    var drawer = sb ? drawerState(sb) : null;
    var dx = sb ? shiftX(sb) : 0;
    layer.hidden = !!sr && !(sr.width > 20 && (drawer || sr.right > 4));
    if (layer.hidden) return;
    if (sb) placeDecor(layer, sb, drawer, dx);
    var vw = window.innerWidth, vh = window.innerHeight;
    var isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    for (var t = 0; t < CAP_TARGETS.length; t++) {
      var cfg = CAP_TARGETS[t];
      var cap = layer.querySelector('.ny-cap[data-cap="' + cfg.key + '"]');
      var el = document.querySelector(cfg.sel);
      if (!el) { if (cap) cap.hidden = true; continue; }
      if (ro && capSeen && !capSeen.has(el)) { ro.observe(el); capSeen.add(el); }
      var r = el.getBoundingClientRect();
      // compare in the sidebar's untransformed place: the layer itself is shifted
      if (r.width < 60 || r.height < 12 || r.bottom < 0 || r.top > vh || r.right - dx < 0 || r.left - dx > vw) {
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
      var style = getComputedStyle(el);
      var edge = {tl:capRadius(style.borderTopLeftRadius,r), tr:capRadius(style.borderTopRightRadius,r)};
      edge.left = Math.max(cfg.inset,edge.tl.x*.45);
      edge.right = Math.max(cfg.inset,edge.tr.x*.45);
      var w = r.width-edge.left-edge.right;
      var ch = cfg.ch, h = ch+CAP_BELOW;
      cap.style.left = (r.left-dx+edge.left).toFixed(2)+'px';
      cap.style.top = (r.top-ch).toFixed(2)+'px';
      cap.style.width = w.toFixed(2)+'px';
      cap.style.height = h+'px';
      var sizeKey = [w,h,edge.left,edge.right,edge.tl.x,edge.tl.y,edge.tr.x,edge.tr.y,isDark].join(':');
      if (cap.dataset.size === sizeKey) continue;
      cap.dataset.size = sizeKey;

      var svg = svgEl('svg', {width: w, height: h, viewBox: '0 0 ' + w + ' ' + h,
        'aria-hidden': 'true', focusable: 'false'});
      svg.appendChild(svgEl('path', {d: snowPile(w, ch, cfg, edge), 'class': 'ny-cap-pile'}));
      cap.replaceChildren(svg);
    }
  }

  // Tree is a background child of the active inner chat, grounded at its
  // bottom edge. It can sit behind the input but never above its controls.
  // Левый бордовый подарок у ели — вход в «Итоги года» (static/js/year-review.js).
  // Подарок вынесен из newyear-tree.svg в newyear-gift.svg (pvport/build_festive_tree.py)
  // и лежит тем же фоном за чатом. Кликабельна только видимая часть: то, что
  // не закрыто полем ввода и пунктами строки статуса.
  var GIFT_BOX = [96, 374, 88, 63];   // в единицах newyear-tree.svg (300×448)
  var GIFT_SRC = '/static/img/newyear-gift.svg?v=20261223-gift1#';

  function hideGift() {
    var art = document.querySelector('.ny-chat-gift'), hit = document.querySelector('.ny-gift-hit');
    if (art) art.hidden = true;
    if (hit) hit.hidden = true;
  }

  function giftBurst(host, x, y) {
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var hr = host.getBoundingClientRect();
    var b = document.createElement('div');
    b.className = 'ny-gift-burst';
    b.setAttribute('aria-hidden', 'true');
    b.style.left = (x - hr.left).toFixed(1) + 'px';
    b.style.top = (y - hr.top).toFixed(1) + 'px';
    var colors = ['#e9b949', '#ef9a96', '#8fd0bf', '#ffd27a', '#c2576f', '#f6e7bf'];
    for (var i = 0; i < 16; i++) {
      var p = document.createElement('i');
      var a = -Math.PI / 2 + (Math.random() - .5) * Math.PI * 1.25;
      var d = 34 + Math.random() * 46;
      p.style.setProperty('--bx', (Math.cos(a) * d).toFixed(1) + 'px');
      p.style.setProperty('--by', (Math.sin(a) * d).toFixed(1) + 'px');
      p.style.background = colors[i % colors.length];
      p.style.animationDelay = (Math.random() * 60).toFixed(0) + 'ms';
      b.appendChild(p);
    }
    host.appendChild(b);
    setTimeout(function () { if (b.parentNode) b.parentNode.removeChild(b); }, 900);
  }

  function renderGift(host, r, width, height, theme) {
    var art = document.querySelector('.ny-chat-gift');
    var hit = document.querySelector('.ny-gift-hit');
    if (!art) {
      art = document.createElement('div');
      art.className = 'ny-chat-gift';
      art.setAttribute('aria-hidden', 'true');
      var img = document.createElement('img');
      img.alt = '';
      img.draggable = false;
      img.decoding = 'async';
      img.setAttribute('width', '88');
      img.setAttribute('height', '63');
      art.appendChild(img);
    }
    if (!hit) {
      hit = document.createElement('button');
      hit.type = 'button';
      hit.className = 'ny-gift-hit';
      hit.setAttribute('aria-label', 'Итоги года');
      var tip = document.createElement('span');
      tip.className = 'ny-gift-tip';
      tip.textContent = 'Итоги года';
      hit.appendChild(tip);
      var hot = function (on) { var a = document.querySelector('.ny-chat-gift'); if (a) a.classList.toggle('is-hot', on); };
      hit.addEventListener('pointerenter', function () { hot(true); });
      hit.addEventListener('pointerleave', function () { hot(false); });
      hit.addEventListener('focus', function () { hot(true); });
      hit.addEventListener('blur', function () { hot(false); });
      hit.addEventListener('click', function () {
        if (!window.YearReview || !window.YearReview.open) return;
        var a = document.querySelector('.ny-chat-gift');
        var g = (a || hit).getBoundingClientRect();
        if (a) { a.classList.remove('is-pop'); void a.offsetWidth; a.classList.add('is-pop'); }
        giftBurst(hit.parentElement || document.body, g.left + g.width / 2, g.top + g.height * .3);
        window.YearReview.open({ origin: { x: g.left + g.width / 2, y: g.top + g.height / 2 }, returnFocus: hit });
      });
    }
    // after the tree in DOM order: same z-index, painted above the fir
    if (art.parentElement !== host || art.previousElementSibling !== host.querySelector('.ny-chat-tree')) {
      var fir = host.querySelector('.ny-chat-tree');
      host.insertBefore(art, fir ? fir.nextSibling : null);
    }
    if (hit.parentElement !== host) host.appendChild(hit);
    art.hidden = false;
    if (art.dataset.theme !== theme) {
      art.querySelector('img').src = GIFT_SRC + theme;
      art.dataset.theme = theme;
    }
    var k = width / 300;
    var gw = GIFT_BOX[2] * k, gh = GIFT_BOX[3] * k;
    var right = width - (GIFT_BOX[0] + GIFT_BOX[2]) * k, bottom = height - (GIFT_BOX[1] + GIFT_BOX[3]) * k;
    art.style.width = gw.toFixed(2) + 'px';
    art.style.height = gh.toFixed(2) + 'px';
    art.style.right = right.toFixed(2) + 'px';
    art.style.bottom = bottom.toFixed(2) + 'px';
    // free vertical span of the gift: cut out everything that covers it
    var x0 = r.right - right - gw, x1 = r.right - right, y1 = r.bottom - bottom, y0 = y1 - gh;
    var spans = [[y0, y1]];
    host.querySelectorAll('.chat-input-box, .mm-sline > *').forEach(function (el) {
      var b = el.getBoundingClientRect();
      if (!b.width || !b.height || b.right <= x0 || b.left >= x1) return;
      var out = [];
      spans.forEach(function (sp) {
        if (b.bottom <= sp[0] || b.top >= sp[1]) { out.push(sp); return; }
        if (b.top > sp[0]) out.push([sp[0], b.top]);
        if (b.bottom < sp[1]) out.push([b.bottom, sp[1]]);
      });
      spans = out;
    });
    var best = null;
    spans.forEach(function (sp) { if (!best || sp[1] - sp[0] > best[1] - best[0]) best = sp; });
    // итоги ещё закрыты этому пользователю — подарок остаётся картинкой
    var yr = window.YearReview;
    var usable = !!(yr && yr.canOpen && yr.canOpen() && best && best[1] - best[0] >= Math.max(18, gh * .45));
    hit.hidden = !usable;
    art.classList.toggle('is-live', usable);
    if (!usable) return;
    hit.style.width = gw.toFixed(2) + 'px';
    hit.style.height = (best[1] - best[0]).toFixed(2) + 'px';
    hit.style.right = right.toFixed(2) + 'px';
    hit.style.bottom = (r.bottom - best[1]).toFixed(2) + 'px';
    hit.setAttribute('data-tip', x1 + 132 <= r.right ? 'right' : 'left');
  }

  function renderTree() {
    var layer = document.querySelector('.ny-chat-tree');
    var host = document.querySelector('#view-agent .chat-main-inner.chat-active');
    var box = host && host.querySelector('.chat-messages:not(.gc-messages)');
    var hide = function () { if (layer) layer.hidden = true; hideGift(); };
    if (!host || !box || document.hidden || !box.getClientRects().length ||
        getComputedStyle(box).visibility === 'hidden') { hide(); return; }
    for (var parent = host; parent; parent = parent.parentElement) {
      if (parent.hidden || getComputedStyle(parent).display === 'none') { hide(); return; }
    }
    var r = host.getBoundingClientRect();
    if (r.width < 260 || r.height < 210) { hide(); return; }
    var mobile = window.innerWidth <= 768;
    var header = document.querySelector('.chat-main > .main-header');
    var hr = header ? header.getBoundingClientRect() : null;
    var topLimit = Math.max(r.top + 16, hr ? hr.bottom + 58 : 0);
    var height = Math.min(mobile ? 364 : 560, r.bottom - topLimit, r.width * 448 / 300 * .87);
    var width = height * 300 / 448;
    if (height < 130) { hide(); return; }
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-chat-tree';
      layer.setAttribute('aria-hidden', 'true');
      var img = document.createElement('img');
      img.className = 'ny-tree-art';
      img.alt = '';
      img.draggable = false;
      img.decoding = 'async';
      img.setAttribute('width', '300');
      img.setAttribute('height', '448');
      layer.appendChild(img);
      // Lights and glints live in a separate small SVG: an animated SVG image
      // is repainted whole on every frame, so the dense needles stay static.
      var lights = img.cloneNode(false);
      lights.className = 'ny-tree-lights';
      layer.appendChild(lights);
    }
    if (layer.parentElement !== host) {
      if (layer.parentElement) layer.parentElement.classList.remove('ny-tree-host');
      host.appendChild(layer);
    }
    if (!host.classList.contains('ny-tree-host')) host.classList.add('ny-tree-host');
    layer.hidden = false;
    var theme = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    if (layer.dataset.theme !== theme) {
      layer.querySelector('.ny-tree-art').src = '/static/img/newyear-tree.svg?v=20261223-gift1#' + theme;
      layer.querySelector('.ny-tree-lights').src = '/static/img/newyear-tree-lights.svg?v=20261223-festive4#' + theme;
      layer.dataset.theme = theme;
    }
    layer.style.width = width.toFixed(2) + 'px';
    layer.style.height = height.toFixed(2) + 'px';
    // Agent replies and mm-sline deliberately do not cut holes in the tree.
    // Keep only user-bubble cutouts; no generic message selector, since a
    // generic wrapper can also contain an agent reply.
    renderGift(host, r, width, height, theme);
    var left = r.right - width, top = r.bottom - height, holes = [];
    function exclude(rect, pad, limit) {
      var x0 = Math.max(left, rect.left - pad), x1 = Math.min(r.right, rect.right + pad);
      var y0 = Math.max(top, rect.top - pad, limit ? limit.top : top);
      var y1 = Math.min(r.bottom, rect.bottom + pad, limit ? limit.bottom : r.bottom);
      if (x1 > x0 && y1 > y0) holes.push([x0-left, y0-top, x1-left, y1-top]);
    }
    var br = box.getBoundingClientRect();
    var messages = box.querySelectorAll('.user-message');
    for (var m = 0; m < messages.length; m++) {
      var mr = messages[m].getBoundingClientRect();
      if (mr.width && mr.bottom > top && mr.top < br.bottom) exclude(mr, 5, br);
    }
    if (!holes.length) { layer.style.clipPath = ''; return; }
    // Union the holes into disjoint horizontal strips. Even-odd clipping
    // must not paint the image back in overlapping/nested message rectangles.
    var ys = [];
    holes.forEach(function (hole) { ys.push(hole[1], hole[3]); });
    ys.sort(function (a,b) { return a-b; });
    var d = 'M0 0H' + width.toFixed(2) + 'V' + height.toFixed(2) + 'H0Z';
    for (var row = 0; row < ys.length - 1; row++) {
      var y0 = ys[row], y1 = ys[row+1];
      if (y1-y0 < .01) continue;
      var intervals = holes.filter(function (hole) { return hole[1] < y1 && hole[3] > y0; })
        .map(function (hole) { return [hole[0], hole[2]]; })
        .sort(function (a,b) { return a[0]-b[0]; });
      var merged = [];
      intervals.forEach(function (interval) {
        var last = merged[merged.length-1];
        if (last && interval[0] <= last[1]) last[1] = Math.max(last[1], interval[1]);
        else merged.push(interval.slice());
      });
      merged.forEach(function (interval) {
        d += 'M' + interval[0].toFixed(2) + ' ' + y0.toFixed(2) + 'H' + interval[1].toFixed(2) +
          'V' + y1.toFixed(2) + 'H' + interval[0].toFixed(2) + 'Z';
      });
    }
    layer.style.clipPath = 'path(evenodd, "' + d + '")';
  }

  // ── Вид из окна: деревенская улица и небо по часам браузера ─────────
  // Рама, стекло с морозом, бумажные снежинки и кот остаются картинкой
  // newyear-window.svg, стекло в ней прозрачное. Улица под стеклом — inline
  // SVG, поэтому свет меняется без перезагрузки картинки. Солнце и луна
  // считаются по упрощённым формулам (как в suncalc, точность около градуса)
  // для места из часового пояса браузера, шаг 15 минут; между шагами цвета и
  // светила плывут CSS-переходом (.ny-window-sky в newyear-ui.css).
  var SKY_STEP = 15 * 60 * 1000;
  var RAD = Math.PI / 180;
  var skyTimer = 0;
  var skyTimerSlot = 0;
  var skyClock = null;              // фиксированное время для стенда: NewYearUI.sky(date)
  var SKY_PLACES = {
    'Europe/Kaliningrad': [54.71, 20.51], 'Europe/Moscow': [55.76, 37.62], 'Europe/Simferopol': [44.95, 34.1],
    'Europe/Kirov': [58.6, 49.66], 'Europe/Volgograd': [48.71, 44.51], 'Europe/Astrakhan': [46.35, 48.04],
    'Europe/Saratov': [51.53, 46.03], 'Europe/Ulyanovsk': [54.32, 48.4], 'Europe/Samara': [53.2, 50.15],
    'Europe/Minsk': [53.9, 27.57], 'Asia/Yekaterinburg': [56.84, 60.6], 'Asia/Omsk': [54.99, 73.37],
    'Asia/Novosibirsk': [55.03, 82.92], 'Asia/Barnaul': [53.35, 83.77], 'Asia/Tomsk': [56.49, 84.95],
    'Asia/Novokuznetsk': [53.76, 87.11], 'Asia/Krasnoyarsk': [56.01, 92.87], 'Asia/Irkutsk': [52.29, 104.3],
    'Asia/Chita': [52.03, 113.5], 'Asia/Yakutsk': [62.03, 129.73], 'Asia/Vladivostok': [43.12, 131.89],
    'Asia/Sakhalin': [46.96, 142.73], 'Asia/Magadan': [59.56, 150.8], 'Asia/Kamchatka': [53.02, 158.65],
    'Asia/Almaty': [43.24, 76.89], 'Asia/Tashkent': [41.3, 69.24]
  };

  function skyPlace() {
    var tz = '';
    try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) {}
    var p = SKY_PLACES[tz];
    if (p) return {lat: p[0], lng: p[1], tz: tz};
    // Unknown zone: mid-Russia latitude, longitude from the UTC offset.
    var off = -new Date().getTimezoneOffset() / 60;
    return {lat: 55, lng: Math.max(-180, Math.min(180, off * 15)), tz: tz || 'utc-offset'};
  }

  var OBLIQ = RAD * 23.4397;
  function eqRa(l, b) { return Math.atan2(Math.sin(l) * Math.cos(OBLIQ) - Math.tan(b) * Math.sin(OBLIQ), Math.cos(l)); }
  function eqDec(l, b) { return Math.asin(Math.sin(b) * Math.cos(OBLIQ) + Math.cos(b) * Math.sin(OBLIQ) * Math.sin(l)); }
  function sunEq(d) {
    var M = RAD * (357.5291 + 0.98560028 * d);
    var L = M + RAD * (1.9148 * Math.sin(M) + 0.02 * Math.sin(2 * M) + 0.0003 * Math.sin(3 * M)) + RAD * 102.9372 + Math.PI;
    return {ra: eqRa(L, 0), dec: eqDec(L, 0)};
  }
  function moonEq(d) {
    var L = RAD * (218.316 + 13.176396 * d), M = RAD * (134.963 + 13.064993 * d), F = RAD * (93.272 + 13.229350 * d);
    var l = L + RAD * 6.289 * Math.sin(M), b = RAD * 5.128 * Math.sin(F);
    return {ra: eqRa(l, b), dec: eqDec(l, b), dist: 385001 - 20905 * Math.cos(M)};
  }
  // Altitude (deg), compass azimuth (deg, 0 = north, 90 = east), parallactic angle (rad).
  function skyHorizon(eq, d, place) {
    var phi = RAD * place.lat, H = RAD * (280.16 + 360.9856235 * d + place.lng) - eq.ra;
    var alt = Math.asin(Math.sin(phi) * Math.sin(eq.dec) + Math.cos(phi) * Math.cos(eq.dec) * Math.cos(H));
    var az = Math.atan2(Math.sin(H), Math.cos(H) * Math.sin(phi) - Math.tan(eq.dec) * Math.cos(phi));
    var pa = Math.atan2(Math.sin(H), Math.tan(phi) * Math.cos(eq.dec) - Math.sin(eq.dec) * Math.cos(H));
    return {alt: alt / RAD, az: (az / RAD + 540) % 360, pa: pa};
  }
  function skyState(date, place) {
    var d = date.getTime() / 864e5 - 10957.5;            // days since J2000.0
    var s = sunEq(d), m = moonEq(d);
    var sun = skyHorizon(s, d, place), moon = skyHorizon(m, d, place);
    moon.alt -= 0.95 * Math.cos(moon.alt * RAD);          // lunar parallax
    var sd = 149598000;
    var phi = Math.acos(Math.max(-1, Math.min(1, Math.sin(s.dec) * Math.sin(m.dec) +
      Math.cos(s.dec) * Math.cos(m.dec) * Math.cos(s.ra - m.ra))));
    var inc = Math.atan2(sd * Math.sin(phi), m.dist - sd * Math.cos(phi));
    var angle = Math.atan2(Math.cos(s.dec) * Math.sin(s.ra - m.ra),
      Math.sin(s.dec) * Math.cos(m.dec) - Math.cos(s.dec) * Math.sin(m.dec) * Math.cos(s.ra - m.ra));
    // limb: zenith angle of the bright limb, anticlockwise (angle - parallactic angle)
    return {sun: sun, moon: moon, frac: (1 + Math.cos(inc)) / 2,
      phase: 0.5 + 0.5 * inc * (angle < 0 ? -1 : 1) / Math.PI, limb: angle - moon.pa};
  }

  function smooth(a, b, x) {
    var t = Math.max(0, Math.min(1, (x - a) / (b - a)));
    return t * t * (3 - 2 * t);
  }
  function hexRgb(h) { var n = parseInt(h.slice(1), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; }
  function mixHex(a, b, t) {
    var x = hexRgb(a), y = hexRgb(b), out = '#';
    for (var i = 0; i < 3; i++) out += ('0' + Math.round(x[i] + (y[i] - x[i]) * t).toString(16)).slice(-2);
    return out;
  }

  // Colours of the street by sun altitude; keys are interpolated, the moonlit
  // set lifts a clear night with a bright moon (snow reflects it).
  var SKY_VARS = ['sky-top', 'sky-mid', 'sky-hor', 'far2', 'far', 'snow', 'snow-shade', 'wall', 'wall2',
    'wall-line', 'roof', 'roof-shade', 'trim', 'shutter', 'wood', 'brick', 'birch', 'bark', 'smoke', 'church', 'dome'];
  var SKY_PAL = {
    night: ['#121f3f', '#1a2c55', '#283f6c', '#22375e', '#17243f', '#6a7fa5', '#50648c', '#3a2d2a', '#343a3e',
      '#271d1b', '#8a9ec2', '#5f7399', '#9aa8c0', '#26394a', '#3a302d', '#3b2a2c', '#a9b6cc', '#1a2030', '#6f7f9e', '#7186a8', '#3e4d6a'],
    moonlit: ['#16284f', '#1f3868', '#2f4a7c', '#304c78', '#1e2f50', '#94a9cc', '#7085ae', '#47372f', '#3f474b',
      '#2d221e', '#b3c3df', '#8195bb', '#b6c3d8', '#2e4558', '#45382f', '#47312f', '#c6d0e2', '#1d2434', '#8a99b7', '#98aaca', '#4c5c7c'],
    blue: ['#1f3566', '#34508a', '#6f7aae', '#34507d', '#22324f', '#8497bf', '#6578a3', '#46352d', '#3e4547',
      '#30231e', '#a3b4d6', '#7488b0', '#b4bfd3', '#2e4558', '#463830', '#4a3330', '#c0cadb', '#1f2533', '#8a98b5', '#8e9fc0', '#4b5a78'],
    dusk: ['#3a5a95', '#8a8fbf', '#eaa287', '#6a6f93', '#3c4362', '#c4c3dc', '#9c9fc2', '#5e4033', '#565b5c',
      '#3f2b22', '#ddd6ea', '#a9a9cb', '#d9d5e2', '#3c5868', '#5a4335', '#6a3f35', '#ddd7e2', '#2c2a30', '#b9b6cc', '#c7bfd4', '#5d5f80'],
    golden: ['#6693c9', '#b6c3dc', '#f5c592', '#9aa5b8', '#56627a', '#f2e2d2', '#d4c2bd', '#87573a', '#77806f',
      '#603d27', '#fbeee2', '#dccbc6', '#f4ebe0', '#3f7480', '#77563f', '#8b4a3a', '#f3ebe2', '#2e2b2a', '#e9dfd8', '#e6d3bb', '#b88d45'],
    day: ['#6fa6da', '#a6c9e8', '#dce9f2', '#a9bccb', '#63798d', '#f1f5f9', '#cad7e4', '#8e5e3e', '#7d8a78',
      '#66432b', '#fbfdff', '#d2deea', '#f6f3ec', '#3f7a86', '#7b5b43', '#8b4c3c', '#f1efe9', '#2c2a28', '#e7ecf1', '#e8d9c0', '#c2953f'],
    high: ['#5b9ad8', '#9cc5ea', '#d6e8f4', '#a9bccb', '#63798d', '#f3f7fa', '#cbd8e5', '#8e5e3e', '#7d8a78',
      '#66432b', '#fdfeff', '#d4e0ec', '#f6f3ec', '#3f7a86', '#7b5b43', '#8b4c3c', '#f1efe9', '#2c2a28', '#e7ecf1', '#e8d9c0', '#c2953f']
  };
  var SKY_KEYS = [[-18, 'night'], [-9, 'blue'], [-3, 'dusk'], [3, 'golden'], [12, 'day'], [25, 'high']];

  function mixPal(a, b, t) { return a.map(function (c, i) { return mixHex(c, b[i], t); }); }
  function skyPalette(alt) {
    if (alt <= SKY_KEYS[0][0]) return SKY_PAL[SKY_KEYS[0][1]].slice();
    for (var i = 1; i < SKY_KEYS.length; i++) {
      if (alt <= SKY_KEYS[i][0]) {
        var a = SKY_KEYS[i - 1], b = SKY_KEYS[i];
        return mixPal(SKY_PAL[a[1]], SKY_PAL[b[1]], smooth(a[0], b[0], alt));
      }
    }
    return SKY_PAL[SKY_KEYS[SKY_KEYS.length - 1][1]].slice();
  }

  // Window faces south: east on the left, west on the right. The sun and the
  // moon are drawn only in the two upper panes, where neither the cat nor the
  // house covers them: azimuth 60..180 fills the left pane, 180..300 the right
  // one (the body crosses the mullion at due south), altitude 0..65 goes from
  // the transom up to the top rail. Below 0 it sinks behind the transom.
  // Pane edges follow the glass, which rises to the right by .245 per px.
  var SKY_PANES = [{x0: 70, x1: 146, a0: 60, a1: 180, top: 114.8, rail: 223.8, base: 50},
    {x0: 184, x1: 262, a0: 180, a1: 300, top: 85.1, rail: 194.1, base: 171}];
  function skyXY(az, alt, r) {
    var pane = SKY_PANES[az < 180 ? 0 : 1];
    // The outer ends are not clamped: low in the north-east or north-west the
    // body slides on under the side frame instead of stopping at its edge
    var t = (az - pane.a0) / (pane.a1 - pane.a0);
    t = az < 180 ? Math.min(1, t) : Math.max(0, t);
    var x = pane.x0 + (pane.x1 - pane.x0) * t;
    var sx = Math.max(pane.base, Math.min(pane.base + 108, x)) - pane.base;
    var top = pane.top - .245 * sx + r + 8;
    var rail = pane.rail - .245 * sx - r - 4;
    // the winter sun stays low in the pane, a high moon reaches the top rail
    // Height is counted from one level for both panes, so a lower sun is lower
    // on screen too, then kept inside the pane: a high moon rides the top rail.
    var g = alt >= 0 ? Math.min(1, Math.pow(Math.sin(Math.min(90, alt) * RAD) / .906, .7)) : 0;
    var y = alt >= 0 ? Math.max(top, Math.min(rail, 205 - 135 * g)) : Math.min(rail + r + 5, rail - alt * 3);
    var fade = smooth(28, 40, az) * (1 - smooth(320, 332, az));
    return [x, y, fade];
  }

  function moonPath(f, r) {
    var rx = Math.abs(1 - 2 * f) * r;
    return 'M0 ' + (-r) + 'A' + r + ' ' + r + ' 0 0 1 0 ' + r +
      'A' + rx.toFixed(2) + ' ' + r + ' 0 0 ' + (f < .5 ? 0 : 1) + ' 0 ' + (-r) + 'Z';
  }

  // Static street, built once. Coordinates are the window image's own
  // 340x460 viewBox; the glass quad is where the frame image shows through.
  function buildWindowView() {
    var rnd = prng(20261223), i, x, y, out = [];
    var v = function (k) { return 'var(--ws-' + k + ')'; };
    out.push('<svg class="ny-window-sky is-instant" viewBox="0 0 340 460" fill="none" aria-hidden="true" focusable="false">',
      '<defs><clipPath id="nyws-glass"><path d="M49 114.5L279 58.4V304.6L49 360.5Z"/></clipPath>',
      '<linearGradient id="nyws-sky" gradientUnits="userSpaceOnUse" x1="0" y1="56" x2="0" y2="252">',
      '<stop offset="0" stop-color="' + v('sky-top') + '"/><stop offset=".6" stop-color="' + v('sky-mid') + '"/>',
      '<stop offset="1" stop-color="' + v('sky-hor') + '"/></linearGradient>',
      '<radialGradient id="nyws-sunglow"><stop offset="0" stop-color="' + v('sun-glow') + '" stop-opacity=".95"/>',
      '<stop offset=".32" stop-color="' + v('sun-glow') + '" stop-opacity=".38"/><stop offset="1" stop-color="' + v('sun-glow') + '" stop-opacity="0"/></radialGradient>',
      '<radialGradient id="nyws-moonglow"><stop offset="0" stop-color="#e8f0ff" stop-opacity=".6"/><stop offset="1" stop-color="#e8f0ff" stop-opacity="0"/></radialGradient>',
      '<radialGradient id="nyws-warm"><stop offset="0" stop-color="#ffc56b" stop-opacity=".8"/><stop offset="1" stop-color="#ffb04a" stop-opacity="0"/></radialGradient>',
      '</defs><g clip-path="url(#nyws-glass)">',
      '<rect x="40" y="50" width="252" height="322" fill="url(#nyws-sky)"/>');
    var stars = '';
    for (i = 0; i < 34; i++) {
      x = 52 + rnd() * 224; y = 64 + rnd() * 150;
      if (y < 114.78 - .245 * (x - 50) + 4) continue;
      stars += '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + (.4 + rnd() * .75).toFixed(2) + '"/>';
    }
    out.push('<g class="nyws-stars" fill="#f5f8ff" opacity="' + v('stars') + '">' + stars + '</g>');
    out.push('<g class="nyws-body nyws-sun" opacity="' + v('sun-o') + '"><circle r="30" fill="url(#nyws-sunglow)" opacity="' + v('sun-glow-o') + '"/>',
      '<circle r="7.5" fill="' + v('sun') + '"/></g>',
      '<g class="nyws-body nyws-moon" opacity="' + v('moon-o') + '"><circle r="22" fill="url(#nyws-moonglow)" opacity="' + v('moon-glow-o') + '"/>',
      '<g class="nyws-moon-disk"><circle r="7.2" fill="' + v('moon-dark') + '" opacity=".5"/><path class="nyws-moon-lit" fill="' + v('moon') + '" d="M0 -7.2Z"/></g></g>');
    // Far hills and the forest edge on the horizon (y 252). The horizon is
    // level: the view is far away, only the glass is on the receding wall.
    out.push('<path d="M38 244Q100 238.5 160 242.5T292 239.5V258H38Z" fill="' + v('far2') + '"/>');
    var fd = 'M38 253', fx = 38;
    while (fx < 292) {
      var fw = 3.6 + rnd() * 4.6, fh = 3 + rnd() * 7;
      fd += 'L' + (fx + fw * .5).toFixed(1) + ' ' + (252 - fh).toFixed(1) + 'L' + (fx + fw).toFixed(1) + ' ' + (252.6 - rnd() * 1.6).toFixed(1);
      fx += fw * (.62 + rnd() * .3);
    }
    out.push('<path d="' + fd + 'L292 258L38 258Z" fill="' + v('far') + '"/>');
    // snow field and a soft band at the horizon
    out.push('<path d="M38 252Q120 248.5 190 251.5T292 249.5V372H38Z" fill="' + v('snow') + '"/>',
      '<path d="M38 252Q120 248.5 190 251.5T292 249.5V254Q200 258 120 254T38 257.5Z" fill="' + v('snow-shade') + '" opacity=".45"/>');
    // small church far away, between the mullion and the izba
    out.push('<g transform="translate(187 252) scale(.86) translate(-187 -252)">',
      '<rect x="181" y="238" width="12" height="14" fill="' + v('church') + '"/>',
      '<path d="M179.8 239L187 233.4L194.2 239Z" fill="' + v('roof-shade') + '"/>',
      '<rect x="184.8" y="227.4" width="4.4" height="7" fill="' + v('church') + '"/>',
      '<path d="M187 219.6C190 222 191.6 224 190.6 226.4C190 227.7 188.6 228.2 187 228.2C185.4 228.2 184 227.7 183.4 226.4C182.4 224 184 222 187 219.6Z" fill="' + v('dome') + '"/>',
      '<path d="M187 214.6V219.8M185.5 216.4H188.5" stroke="' + v('dome') + '" stroke-width=".75"/>',
      '<path d="M187 242.5V249" stroke="' + v('wall-line') + '" stroke-width="1.6" opacity=".55"/>', '</g>');
    // a far house left of the cat, its window lights up in the evening
    out.push('<rect x="54" y="251" width="19" height="10" fill="' + v('wall2') + '"/>',
      '<path d="M54 254.5H73M54 258H73" stroke="' + v('wall-line') + '" stroke-width=".5" opacity=".45"/>',
      '<path d="M51.5 252L63.5 243.4L75.5 252Z" fill="' + v('roof') + '"/>',
      '<path d="M63.5 243.4L75.5 252L73.6 252.8L63.5 245.6Z" fill="' + v('roof-shade') + '"/>',
      '<circle cx="63.5" cy="256" r="8" fill="url(#nyws-warm)" opacity="' + v('far-win-o') + '"/>',
      '<rect x="61" y="253.6" width="5" height="4.6" fill="' + v('far-win') + '" stroke="' + v('trim') + '" stroke-width=".8"/>',
      '<path d="M50 261.5Q62 257.5 78 260.5V266H50Z" fill="' + v('snow') + '"/>');
    // the izba: smoke, chimney, snowy roof, carved gable boards, log walls,
    // two windows with carved frames (nalichniki) and shutters
    out.push('<path d="M222.5 236C219.5 229 225 224 221 216.5C217.5 210 222 203 217 195.5" stroke="' + v('smoke') + '" stroke-width="3.2" stroke-linecap="round" opacity=".5"/>',
      '<path d="M221 222C215 216.5 219.5 208 213.5 200.5" stroke="' + v('smoke') + '" stroke-width="2" stroke-linecap="round" opacity=".3"/>',
      '<rect x="219.6" y="236.5" width="5.8" height="14" fill="' + v('brick') + '"/>',
      '<path d="M218.8 237.4Q222.5 233.6 226.2 237.4Z" fill="' + v('roof') + '"/>',
      '<path d="M211 268L235 240.5L259 268Z" fill="' + v('wall') + '"/>',
      '<path d="M222 268V255.6M229 268V247.6M241 268V247.6M248 268V255.6" stroke="' + v('wall-line') + '" stroke-width=".55" opacity=".45"/>',
      '<circle cx="235" cy="257" r="9" fill="url(#nyws-warm)" opacity="' + v('win-o') + '"/>',
      '<path d="M231.6 260.5V256.4Q235 251.6 238.4 256.4V260.5Z" fill="' + v('win') + '" stroke="' + v('trim') + '" stroke-width="1.1"/>',
      '<path d="M233.6 241.5H236.4V252.4L235 254.4L233.6 252.4Z" fill="' + v('trim') + '"/>',
      '<path d="M235 240.4L206.5 271M235 240.4L263.5 271" stroke="' + v('trim') + '" stroke-width="1.5"/>',
      '<path d="M235 234L200.6 270.4L205.6 272.2L235 240.4Z" fill="' + v('roof') + '"/>',
      '<path d="M235 234L269.4 270.4L264.4 272.2L235 240.4Z" fill="' + v('roof-shade') + '"/>',
      '<path d="M210 260.6q1.4 3 2.8 .2M216.6 253.6q1.4 3 2.8 .2M250.6 253.6q1.4 3 2.8 .2M257.2 260.6q1.4 3 2.8 .2" stroke="' + v('trim') + '" stroke-width="1"/>',
      '<rect x="208" y="268" width="54" height="32" fill="' + v('wall') + '"/>');
    var logs = '', ends = '';
    for (y = 272.5; y < 300; y += 4.6) {
      logs += 'M208 ' + y.toFixed(1) + 'H262';
      ends += '<circle cx="206.8" cy="' + (y - 2.3).toFixed(1) + '" r="2"/><circle cx="263.2" cy="' + (y - 2.3).toFixed(1) + '" r="2"/>';
    }
    out.push('<path d="' + logs + '" stroke="' + v('wall-line') + '" stroke-width=".6" opacity=".5"/>',
      '<g fill="' + v('wall') + '" stroke="' + v('wall-line') + '" stroke-width=".5">' + ends + '</g>');
    [222, 248].forEach(function (cx) {
      // the left window goes dark at eleven, the right one stays lit
      var w = cx === 222 ? 'late-win' : 'win';
      out.push('<circle cx="' + cx + '" cy="284" r="13" fill="url(#nyws-warm)" opacity="' + v(w + '-o') + '"/>',
        '<rect x="' + (cx - 10.6) + '" y="277.4" width="3.6" height="14" fill="' + v('shutter') + '"/>',
        '<rect x="' + (cx + 7) + '" y="277.4" width="3.6" height="14" fill="' + v('shutter') + '"/>',
        '<rect x="' + (cx - 5.4) + '" y="277.6" width="10.8" height="13.6" fill="' + v(w) + '"/>',
        '<path d="M' + cx + ' 277.6V291.2M' + (cx - 5.4) + ' 283.6H' + (cx + 5.4) + '" stroke="' + v('trim') + '" stroke-width=".9"/>',
        '<rect x="' + (cx - 6.4) + '" y="276.8" width="12.8" height="15.2" stroke="' + v('trim') + '" stroke-width="1.4"/>',
        '<path d="M' + (cx - 8.4) + ' 276.8L' + cx + ' 270.2L' + (cx + 8.4) + ' 276.8Z" fill="' + v('trim') + '"/>',
        '<circle cx="' + cx + '" cy="274.4" r="1.1" fill="' + v('shutter') + '"/>',
        '<path d="M' + (cx - 8.4) + ' 292.2H' + (cx + 8.4) + 'M' + (cx - 6) + ' 294.4q1.5 1.8 3 0q1.5 1.8 3 0q1.5 1.8 3 0q1.5 1.8 3 0" stroke="' + v('trim') + '" stroke-width="1.2"/>');
    });
    out.push('<path d="M200 301Q218 295.5 236 299T272 297V310H200Z" fill="' + v('snow') + '"/>',
      '<ellipse cx="222" cy="303.5" rx="12" ry="2.8" fill="url(#nyws-warm)" opacity="' + v('late-win-o') + '"/>',
      '<ellipse cx="248" cy="303.5" rx="12" ry="2.8" fill="url(#nyws-warm)" opacity="' + v('pool-o') + '"/>');
    // picket fence in front of the izba, a gate gap, snow on the posts
    var pickets = '', caps = '';
    for (x = 196; x < 280; x += 4.6) {
      if (x > 230 && x < 240) continue;
      pickets += 'M' + x.toFixed(1) + ' 314V303.2l1.2 -2l1.2 2V314Z';
      caps += '<circle cx="' + (x + 1.2).toFixed(1) + '" cy="301.6" r="1.15"/>';
    }
    out.push('<path d="M196 305.6H231M240 305.6H280M196 310H231M240 310H280" stroke="' + v('wood') + '" stroke-width="1"/>',
      '<path d="' + pickets + '" fill="' + v('wood') + '"/>',
      '<g fill="' + v('snow') + '">' + caps + '</g>',
      '<path d="M171 315Q205 308.5 236 312.5T292 307V372H171Z" fill="' + v('snow') + '"/>',
      '<path d="M171 315Q205 308.5 236 312.5T292 307" stroke="' + v('snow-shade') + '" stroke-width="1.2" opacity=".5"/>');
    var flakes = '';
    for (i = 0; i < 26; i++) {
      x = 52 + rnd() * 224; y = 70 + rnd() * 270;
      flakes += '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + (.55 + rnd() * .8).toFixed(2) + '"/>';
    }
    out.push('<g fill="#ffffff" opacity=".7">' + flakes + '</g>', '</g></svg>');
    return out.join('');
  }

  function currentTheme() {
    return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  }

  function v1(pal, lit) { return mixHex(mixHex(pal[1], '#5f7488', .5), '#ffc46a', lit); }

  function paintWindowView(view, theme) {
    if (!view) return;
    var now = skyClock ? skyClock.getTime() : Date.now();
    var slot = Math.floor(now / SKY_STEP) * SKY_STEP;
    scheduleSkyTick(slot);
    var key = slot + ':' + theme;
    if (view.dataset.key === key) return;
    var first = !view.dataset.key;
    view.dataset.key = key;
    var place = skyPlace(), st = skyState(new Date(slot), place);
    var sunAlt = st.sun.alt, moonAlt = st.moon.alt;
    // the moon lights the street only once the twilight is gone
    var moonlit = (1 - smooth(-16, -8, sunAlt)) * st.frac * smooth(-1, 12, moonAlt);
    var pal = mixPal(skyPalette(sunAlt), SKY_PAL.moonlit, moonlit * .75);
    // dark theme: the whole view a notch dimmer, warm lights stay as they are
    // low sun: a pinker horizon in the morning, a golden one in the afternoon
    var low = (1 - smooth(4, 12, sunAlt)) * smooth(-4, 0, sunAlt);
    if (low > 0) pal[2] = mixHex(pal[2], st.sun.az < 180 ? '#efb2b6' : '#f8bf72', .4 * low);
    if (theme === 'dark') pal = pal.map(function (c) { return mixHex(c, '#0b1222', .17); });
    var set = function (k, val) { view.style.setProperty('--ws-' + k, val); };
    for (var i = 0; i < SKY_VARS.length; i++) set(SKY_VARS[i], pal[i]);
    var high = smooth(0, 14, sunAlt), night = 1 - smooth(-4, 6, sunAlt), lit = 1 - smooth(-2, 6, sunAlt);
    set('stars', ((1 - smooth(-14, -6, sunAlt)) * (1 - .4 * moonlit)).toFixed(3));
    var sp = skyXY(st.sun.az, sunAlt, 7.5), mp = skyXY(st.moon.az, moonAlt, 7.2);
    set('sun-o', (smooth(-1.2, .8, sunAlt) * sp[2]).toFixed(3));
    set('sun', mixHex('#ffb46e', '#fff6dc', high));
    set('sun-glow', mixHex('#ff9150', '#fff1c4', high));
    set('sun-glow-o', (.5 + .35 * (1 - high)).toFixed(3));
    set('moon-o', (smooth(-2, .5, moonAlt) * (.42 + .58 * night) * mp[2]).toFixed(3));
    set('moon', mixHex('#eef2f7', '#fbf5e2', night));
    set('moon-dark', mixHex(pal[0], '#56688e', .35));
    set('moon-glow-o', ((1 - smooth(-6, 2, sunAlt)) * st.frac * .9).toFixed(3));
    set('win', mixHex(mixHex(pal[1], '#5f7488', .5), '#ffc46a', lit));
    set('win-o', lit.toFixed(3));
    set('pool-o', (lit * .75).toFixed(3));
    // the far neighbours go to bed at eleven and get up at six
    var hour = new Date(slot).getHours(), farOn = hour >= 6 && hour < 23;
    set('far-win', farOn ? mixHex(mixHex(pal[1], '#5f7488', .5), '#ffc46a', lit) : mixHex(pal[1], '#5f7488', .5));
    set('far-win-o', (farOn ? lit : 0).toFixed(3));
    set('late-win', farOn ? v1(pal, lit) : mixHex(pal[1], '#5f7488', .5));
    set('late-win-o', (farOn ? lit : 0).toFixed(3));
    view.querySelector('.nyws-sun').style.transform = 'translate(' + sp[0].toFixed(1) + 'px,' + sp[1].toFixed(1) + 'px)';
    view.querySelector('.nyws-moon').style.transform = 'translate(' + mp[0].toFixed(1) + 'px,' + mp[1].toFixed(1) + 'px)';
    // lit side drawn toward +x, then turned to the bright limb's real direction
    var rot = Math.atan2(-Math.cos(st.limb), -Math.sin(st.limb)) / RAD;
    view.querySelector('.nyws-moon-disk').setAttribute('transform', 'rotate(' + rot.toFixed(1) + ')');
    view.querySelector('.nyws-moon-lit').setAttribute('d', moonPath(st.frac, 7.2));
    var ds = view.dataset;
    ds.slot = new Date(slot).toISOString();
    ds.place = place.tz + ' ' + place.lat + ',' + place.lng;
    ds.sunAlt = sunAlt.toFixed(2); ds.sunAz = st.sun.az.toFixed(2);
    ds.moonAlt = moonAlt.toFixed(2); ds.moonAz = st.moon.az.toFixed(2);
    ds.moonFrac = st.frac.toFixed(4); ds.moonPhase = st.phase.toFixed(4); ds.moonRot = rot.toFixed(1);
    if (first) {
      view.classList.add('is-instant');
      window.requestAnimationFrame(function () {
        window.requestAnimationFrame(function () { view.classList.remove('is-instant'); });
      });
    }
  }

  function scheduleSkyTick(slot) {
    if (skyClock) { if (skyTimer) { clearTimeout(skyTimer); skyTimer = 0; } return; }
    if (skyTimer && skyTimerSlot === slot) return;
    if (skyTimer) clearTimeout(skyTimer);
    skyTimerSlot = slot;
    skyTimer = setTimeout(function () {
      skyTimer = 0;
      if (!blocked()) paintWindowView(document.querySelector('.ny-window-sky'), currentTheme());
    }, Math.max(1000, slot + SKY_STEP - Date.now() + 400));
  }

  // A winter window on the left wall faces the cold sidebar. The rug and
  // fir remain on the floor; the sill belongs to the wall, not the composer.

  function buildRoomDepthSvg(w, h, windowTop, windowW, windowH, theme, fir) {
    // Keep the accepted left-wall/window projection. Turn the far wall a
    // little toward us: its baseboard falls to the right, sharpening the
    // visible junction without widening the band or moving the corner.
    var SLOPE = 0.245, BACK_SLOPE = 0.055;
    var PLINTH = 5.5, CAP = 1.5, SHADE = 3, SEAM_STEP = 104;
    // Leave a full stretch of wall after the window, not a corner pressed
    // against the trim. Extend the existing floor line into the depth so the
    // floor below the window stays put when the corner moves right.
    var windowFloorX = Math.round(14 + windowW + 6);
    var windowFloorY = Math.round(windowTop + windowH - 2);
    var wallReturn = Math.min(160, Math.max(112, windowW * 0.48));
    var cornerX = Math.round(14 + windowW + wallReturn);
    var leftY0 = windowFloorY + windowFloorX * SLOPE;
    var cornerY = leftY0 - cornerX * SLOPE;
    var backY = function (x) { return cornerY + (x - cornerX) * BACK_SLOPE; };
    var farY = backY(w);
    // Reading corner on the far wall. The chair asset is drawn in this very
    // projection (front, top and right faces visible); its anchor is the
    // back-left floor point, so it sits on the far baseboard, back to the wall.
    var CHAIR = {w: 369, h: 340, ax: 117.0, ay: 288.0, unitW: 236.0, top: 268.0};
    var chairS = Math.min(1.02, Math.max(0.7, h * 0.27 / CHAIR.top));
    var lampScale = Math.min(1.7, Math.max(1.25, 1.55 * chairS / 0.85));
    // The chair stands next to the fir: its right edge stops a short gap
    // before the fir's ink at the chair's height, and the reading sconce on
    // its right must still clear the crown. FIR_LEFT is the leftmost ink of
    // newyear-tree.svg + its lights overlay per 1/112 of height (both themes, pvport/tree_contour.py).
    var FIR_LEFT = [
      1, 1, 1, .908, .888, .878, .873, .873, .873, .875, .882, .895, .893, .89, .868, .868,
      .875, .875, .883, .837, .835, .835, .823, .837, .813, .815, .798, .822, .817, .805, .805, .798,
      .803, .758, .737, .733, .733, .743, .76, .755, .748, .747, .747, .708, .68, .685, .657, .657,
      .64, .627, .64, .642, .645, .633, .575, .553, .555, .523, .527, .507, .512, .522, .515, .505,
      .507, .533, .533, .538, .463, .445, .417, .418, .395, .398, .387, .388, .398, .398, .405, .372,
      .308, .287, .285, .278, .28, .29, .287, .285, .282, .282, .262, .175, .153, .152, .165, .168,
      .177, .15, .153, .157, .152, .202, .292, .317, .317, .328, .328, .328, .425, .807, .945, 1];
    var firLeftAt = function (y0, y1) {
      if (!fir || !(fir.h > 0) || y0 > fir.y + fir.h) return Infinity;
      // Above the crown, keep clear of the tip: nothing hangs over the star.
      y1 = Math.max(y1, fir.y + fir.h * 8 / 112);
      var i0 = Math.max(0, Math.floor((y0 - fir.y) / fir.h * 112));
      var i1 = Math.min(111, Math.floor((y1 - fir.y) / fir.h * 112));
      var m = 1;
      for (var i = i0; i <= i1; i++) m = Math.min(m, FIR_LEFT[i]);
      return fir.x + m * fir.w;
    };
    var chairMin = cornerX + 46;
    var chairX = cornerX + Math.max(46, (w - cornerX) * 0.15);
    if (fir && fir.h > 0) {
      var fitX = chairX;
      for (var pass = 0; pass < 3; pass++) {  // backY tilts slightly with x
        var fitTop = backY(fitX) - CHAIR.ay * chairS;
        // Chair ink spans 5-95% of the asset height; its right edge is at 95.7% of the width (pvport/chair_profile.py).
        var byChair = firLeftAt(fitTop + CHAIR.h * chairS * 0.05, fitTop + CHAIR.h * chairS * 0.95) - 16 * chairS - (CHAIR.w * 0.957 - CHAIR.ax) * chairS;
        var fitSx = fitX + (CHAIR.unitW + 82) * chairS, fitSy = backY(fitSx) - 250 * chairS;
        var bySconce = firLeftAt(fitSy - 24 * lampScale, fitSy + 24 * lampScale) - 24 * chairS - 12 * lampScale - (CHAIR.unitW + 82) * chairS;
        var byEdge = w - 72 - 12 * lampScale - (CHAIR.unitW + 82) * chairS;
        fitX = Math.min(byChair, bySconce, byEdge);
      }
      if (isFinite(fitX)) chairX = fitX;
    }
    chairX = Math.max(chairMin, chairX);
    var chairY = backY(chairX);
    var chairLeft = chairX - CHAIR.ax * chairS, chairTop = chairY - CHAIR.ay * chairS;
    var chairW = CHAIR.w * chairS, chairH = CHAIR.h * chairS;
    var chairMid = chairX + CHAIR.unitW * chairS * 0.5;
    var chairBackTop = backY(chairMid) - (CHAIR.top + 5) * chairS;
    // Shelf higher above the chair; it shrinks (or is dropped) rather than
    // run into the header pennants on short screens.
    var SHELF_MIN_TOP = 122;
    var shelfW = Math.min(232, CHAIR.unitW * chairS * 0.92);
    var shelfH = shelfW * 122 / 232;
    var shelfGap = Math.max(44, 92 * chairS);
    var shelfRoom = chairBackTop - shelfGap - SHELF_MIN_TOP;
    if (shelfRoom < shelfH) { shelfH = Math.max(0, shelfRoom); shelfW = shelfH * 232 / 122; }
    var showShelf = shelfW >= 100;
    var shelfLeft = chairMid - 18 * chairS - shelfW * 0.5;  // over the chair's visual centre
    var shelfTop = Math.max(SHELF_MIN_TOP, chairBackTop - shelfGap - shelfH);
    // Reading sconce at the sitter's shoulder on the right: the wall plate is
    // just right of the chair, the arm reaches toward the viewer and the
    // shade hangs over the right armrest at head height.
    var sconceX = chairX + (CHAIR.unitW + 82) * chairS;
    var sconceY = backY(sconceX) - 250 * chairS;
    var lampX = sconceX - 24 * lampScale;
    var lampY = sconceY - 8 * lampScale;
    var num = function (v) { return String(Math.round(v * 10) / 10); };
    var poly = function (pts, attrs) {
      return '<polygon points="' + pts.map(function (p) { return num(p[0]) + ',' + num(p[1]); }).join(' ') + '" ' + attrs + '/>';
    };
    // Bands along the floor line; top/bottom are heights above that line.

    // Wall-to-wall rug: a rectangle in floor coordinates (u along the far
    // wall, v toward the viewer along the left-wall floor line), mapped by
    // one affine matrix. Only the far and left borders are ever on screen.
    var RUG_WALL = 56, RUG_BACK = 34;
    var rugBX = cornerX + RUG_WALL - RUG_BACK;
    var rugBY = cornerY + RUG_WALL * BACK_SLOPE + RUG_BACK * SLOPE;
    var rugV = Math.ceil((h - rugBY) / SLOPE + 120);
    var rugU = Math.ceil((w - rugBX) + rugV + 120);
    var rugM = 'matrix(1 ' + BACK_SLOPE + ' -1 ' + SLOPE + ' ' + num(rugBX) + ' ' + num(rugBY) + ')';
    var leftBand = function (top, bottom) {
      return [[0, leftY0 - top], [cornerX, cornerY - top], [cornerX, cornerY - bottom], [0, leftY0 - bottom]];
    };
    var backBand = function (top, bottom) {
      return [[cornerX, cornerY - top], [w, farY - top], [w, farY - bottom], [cornerX, cornerY - bottom]];
    };

    var isDark = (theme === 'dark');
    var cWallLeft = isDark ? 'rgba(12, 16, 22, 0.48)' : 'rgba(232, 227, 218, 0.32)';
    var cWallBack = isDark ? 'rgba(16, 20, 26, 0.22)' : 'rgba(244, 240, 234, 0.14)';
    var cCornerShade = isDark ? 'rgba(4, 6, 9, 0.42)' : 'rgba(170, 160, 145, 0.22)';
    var cFloorTop = isDark ? 'rgba(28, 22, 19, 0.42)' : 'rgba(232, 222, 206, 0.42)';
    var cFloorBottom = isDark ? 'rgba(14, 10, 8, 0.60)' : 'rgba(215, 202, 184, 0.55)';
    var cPlinth = isDark ? '#3f2f23' : '#c7ae8c';
    var cPlinthCap = isDark ? '#6b5541' : '#e6d7c1';
    var cPlinthShade = isDark ? 'rgba(0, 0, 0, 0.34)' : 'rgba(120, 105, 85, 0.14)';
    var cSeam = isDark ? 'rgba(197, 153, 105, 0.08)' : 'rgba(130, 100, 70, 0.07)';
    var cBrass = isDark ? '#c9a24a' : '#9c7434';
    var cBrassDark = isDark ? '#5e4522' : '#a8834a';
    var cShadeTop = isDark ? '#fbe3a8' : '#f9e9c6';
    var cShadeBottom = isDark ? '#e8a14d' : '#e3ad66';
    var cShadeEdge = isDark ? '#7a4c1f' : '#9a6a32';
    var cLampInner = isDark ? '#fff4d6' : '#fffaf0';
    var cLampGlow = isDark ? '#f2b35e' : '#efc27a';
    // less glow on the wall, more of the light lands on the chair
    var lampCore = isDark ? 0.12 : 0.06;
    var lampSpill = isDark ? 0.15 : 0.08;
    var cMountShadow = isDark ? 'rgba(0, 0, 0, 0.45)' : 'rgba(80, 60, 40, 0.22)';
    var cTreeGlow = isDark ? '#f59e0b' : '#d97706';
    var rug = isDark
      ? {edge: '#1d1415', base: '#38272a', border: '#2b302e', thread: '#5e5041', red: '#53302c', motif: '#4a3135', accent: '#584131', op: 0.94, fringe: '#5f5244'}
      : {edge: '#9c6f5d', base: '#e1cdbb', border: '#c49d88', thread: '#f1e5d1', red: '#87977f', motif: '#cdac95', accent: '#bd917a', op: 0.82, fringe: '#d9c8ad'};
    var cReadGlow = isDark ? '#f7b866' : '#ffb04a';
    var readCore = isDark ? 0.34 : 0.26;
    var cWinGlow = isDark ? '#93c5fd' : '#bfdbfe';

    // Depth seams share the left-wall axis. Every far endpoint is exactly
    // on the newly tilted far baseboard, never protruding through the wall.
    var seams = '';
    for (var sx = cornerX + SEAM_STEP; sx < w + (h - farY) / SLOPE; sx += SEAM_STEP) {
      var x0, y0;
      if (sx <= w) { x0 = sx; y0 = backY(sx); }
      else { x0 = w; y0 = farY + (sx - w) * SLOPE; }
      if (y0 >= h) break;
      var x1 = x0 - (h - y0) / SLOPE, y1 = h;
      if (x1 < 0) { y1 = y0 + x0 * SLOPE; x1 = 0; }
      seams += '<line x1="' + num(x0) + '" y1="' + num(y0) + '" x2="' + num(x1) + '" y2="' + num(y1) + '"/>';
    }

    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '" fill="none" data-back-slope="' + BACK_SLOPE + '">' +
      '<defs>' +
        '<pattern id="nyr-rug-border" width="52" height="52" x="6" y="6" patternUnits="userSpaceOnUse">' +
          '<rect width="52" height="52" fill="' + rug.border + '"/>' +
          '<path d="M26 6L46 26L26 46L6 26Z" stroke="' + rug.thread + '" stroke-width="3"/>' +
          '<path d="M26 15L37 26L26 37L15 26Z" fill="' + rug.red + '"/>' +
          '<path d="M26 21v10M21 26h10" stroke="' + rug.thread + '" stroke-width="2.6"/>' +
          '<path d="M0 0L7 7M52 0L45 7M0 52L7 45M52 52L45 45" stroke="' + rug.thread + '" stroke-width="2" opacity=".55"/>' +
        '</pattern>' +
        // Field: plain woven ground with a faint warp running along the depth
        // axis, plus an inner ornamental band. Every repeated element follows
        // one of the two floor axes, so nothing reads as a screen-aligned grid.
        '<pattern id="nyr-rug-weave" width="14" height="420" x="64" y="64" patternUnits="userSpaceOnUse">' +
          '<rect width="14" height="420" fill="' + rug.base + '"/>' +
          '<path d="M7 0V420" stroke="' + rug.motif + '" stroke-width="5"/>' +
        '</pattern>' +
        '<pattern id="nyr-rug-band" width="34" height="34" x="150" y="150" patternUnits="userSpaceOnUse">' +
          '<rect width="34" height="34" fill="' + rug.motif + '"/>' +
          '<path d="M17 5L29 17L17 29L5 17Z" fill="' + rug.accent + '"/>' +
          '<path d="M17 12L22 17L17 22L12 17Z" fill="' + rug.base + '"/>' +
        '</pattern>' +
        '<filter id="nyr-read-blur" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="' + num(26 * chairS) + '"/></filter>' +
        '<radialGradient id="nyr-tree-ambience" cx="' + (w - 60) + '" cy="' + (h - 100) + '" r="' + Math.min(w * 0.45, 520) + '" gradientUnits="userSpaceOnUse">' +
          '<stop offset="0%" stop-color="' + cTreeGlow + '" stop-opacity="0.18"/>' +
          '<stop offset="45%" stop-color="' + cTreeGlow + '" stop-opacity="0.06"/>' +
          '<stop offset="100%" stop-color="' + cTreeGlow + '" stop-opacity="0"/>' +
        '</radialGradient>' +
        '<radialGradient id="nyr-win-ambience" cx="' + num(14 + windowW * 0.4) + '" cy="' + num(windowTop + windowH * 0.4) + '" r="' + num(windowW * 1.1) + '" gradientUnits="userSpaceOnUse">' +
          '<stop offset="0%" stop-color="' + cWinGlow + '" stop-opacity="0.12"/>' +
          '<stop offset="50%" stop-color="' + cWinGlow + '" stop-opacity="0.04"/>' +
          '<stop offset="100%" stop-color="' + cWinGlow + '" stop-opacity="0"/>' +
        '</radialGradient>' +
        '<radialGradient id="nyr-lamp-glow" cx="' + num(lampX) + '" cy="' + num(lampY) + '" r="180" gradientUnits="userSpaceOnUse">' +
          '<stop offset="0%" stop-color="' + cLampGlow + '" stop-opacity="' + lampCore + '"/>' +
          '<stop offset="40%" stop-color="' + cLampGlow + '" stop-opacity="' + (lampCore * 0.3).toFixed(3) + '"/>' +
          '<stop offset="100%" stop-color="' + cLampGlow + '" stop-opacity="0"/>' +
        '</radialGradient>' +
        '<radialGradient id="nyr-lamp-up" cx="0.5" cy="0.5" r="0.5" fx="0.5" fy="0.9">' +
          '<stop offset="0%" stop-color="' + cLampGlow + '" stop-opacity="' + (lampSpill * 0.75).toFixed(3) + '"/>' +
          '<stop offset="55%" stop-color="' + cLampGlow + '" stop-opacity="' + (lampSpill * 0.22).toFixed(3) + '"/>' +
          '<stop offset="100%" stop-color="' + cLampGlow + '" stop-opacity="0"/>' +
        '</radialGradient>' +
        '<linearGradient id="nyr-lamp-shade" x1="0" y1="0" x2="0" y2="1">' +
          '<stop offset="0%" stop-color="' + cShadeTop + '"/>' +
          '<stop offset="100%" stop-color="' + cShadeBottom + '"/>' +
        '</linearGradient>' +
        '<linearGradient id="nyr-corner" x1="' + (cornerX - 18) + '" y1="0" x2="' + (cornerX + 14) + '" y2="0" gradientUnits="userSpaceOnUse">' +
          '<stop offset="0%" stop-color="' + cCornerShade + '" stop-opacity="0"/>' +
          '<stop offset="56%" stop-color="' + cCornerShade + '" stop-opacity="0.75"/>' +
          '<stop offset="100%" stop-color="' + cCornerShade + '" stop-opacity="0"/>' +
        '</linearGradient>' +
        '<linearGradient id="nyr-floor" x1="0" y1="' + cornerY + '" x2="0" y2="' + h + '" gradientUnits="userSpaceOnUse">' +
          '<stop offset="0%" stop-color="' + cFloorTop + '"/>' +
          '<stop offset="100%" stop-color="' + cFloorBottom + '"/>' +
        '</linearGradient>' +
      '</defs>' +
      poly([[0, 0], [cornerX, 0], [cornerX, cornerY], [0, leftY0]], 'fill="' + cWallLeft + '"') +
      poly([[cornerX, 0], [w, 0], [w, farY], [cornerX, cornerY]], 'fill="' + cWallBack + '"') +
      '<rect x="' + (cornerX - 18) + '" y="0" width="32" height="' + cornerY + '" fill="url(#nyr-corner)"/>' +
      '<line x1="' + cornerX + '" y1="0" x2="' + cornerX + '" y2="' + cornerY + '" stroke="' + cCornerShade + '" stroke-width="1.2" opacity="0.65"/>' +
      poly([[0, leftY0], [cornerX, cornerY], [w, farY], [w, h], [0, h]], 'fill="url(#nyr-floor)"') +
      '<g stroke="' + cSeam + '" stroke-width="1">' + seams + '</g>' +
      '<g class="ny-room-rug" data-rug="wall-to-wall" transform="' + rugM + '" opacity="' + rug.op + '">' +
        '<g stroke="' + rug.fringe + '" stroke-width="1.6" stroke-linecap="round" opacity=".8">' + (function () {
          var s = '';
          for (var fv = 14; fv < rugV; fv += 9) s += '<path d="M0 ' + fv + 'h-9"/>';
          return s;
        })() + '</g>' +
        '<rect width="' + rugU + '" height="' + rugV + '" fill="' + rug.edge + '"/>' +
        '<rect x="64" y="64" width="' + (rugU - 64) + '" height="' + (rugV - 64) + '" fill="url(#nyr-rug-weave)"/>' +
        '<rect x="150" y="150" width="' + (rugU - 150) + '" height="34" fill="url(#nyr-rug-band)"/>' +
        '<rect x="150" y="150" width="34" height="' + (rugV - 150) + '" fill="url(#nyr-rug-band)"/>' +
        '<path d="M140 ' + rugV + 'V140H' + rugU + 'M194 ' + rugV + 'V194H' + rugU + '" stroke="' + rug.accent + '" stroke-width="3" opacity=".8"/>' +
        '<rect x="6" y="6" width="' + (rugU - 6) + '" height="52" fill="url(#nyr-rug-border)"/>' +
        '<rect x="6" y="6" width="52" height="' + (rugV - 6) + '" fill="url(#nyr-rug-border)"/>' +
        '<path d="M58 ' + rugV + 'V58H' + rugU + '" stroke="' + rug.thread + '" stroke-width="4" opacity=".75"/>' +
      '</g>' +
      '<path d="M' + num(rugBX + rugU) + ' ' + num(rugBY + rugU * BACK_SLOPE) + 'L' + num(rugBX) + ' ' + num(rugBY) + 'L' + num(rugBX - rugV) + ' ' + num(rugBY + rugV * SLOPE) + '" stroke="' + cPlinthShade + '" stroke-width="2" transform="translate(-0.6 -1)"/>' +
      poly(leftBand(0, -SHADE), 'fill="' + cPlinthShade + '"') +
      poly(backBand(0, -SHADE), 'fill="' + cPlinthShade + '"') +
      poly(leftBand(PLINTH, 0), 'class="ny-plinth" data-wall="left" fill="' + cPlinth + '"') +
      poly(backBand(PLINTH, 0), 'class="ny-plinth" data-wall="back" fill="' + cPlinth + '"') +
      poly(leftBand(PLINTH, PLINTH - CAP), 'fill="' + cPlinthCap + '"') +
      poly(backBand(PLINTH, PLINTH - CAP), 'fill="' + cPlinthCap + '"') +
      '<line x1="' + cornerX + '" y1="' + num(cornerY - PLINTH) + '" x2="' + cornerX + '" y2="' + cornerY + '" stroke="' + cCornerShade + '" stroke-width="1"/>' +
      '<circle cx="' + num(14 + windowW * 0.4) + '" cy="' + num(windowTop + windowH * 0.4) + '" r="' + num(windowW * 1.1) + '" fill="url(#nyr-win-ambience)"/>' +
      '<circle cx="' + (w - 60) + '" cy="' + (h - 100) + '" r="' + Math.min(w * 0.45, 520) + '" fill="url(#nyr-tree-ambience)"/>' +
      '<circle cx="' + num(lampX) + '" cy="' + num(lampY) + '" r="180" fill="url(#nyr-lamp-glow)"/>' +
      '<ellipse cx="' + num(lampX) + '" cy="' + num(lampY - 40 * lampScale) + '" rx="30" ry="44" fill="url(#nyr-lamp-up)"/>' +
            '<g class="ny-room-reading-corner" aria-hidden="true">' +
        '<image class="ny-room-chair" data-anchor="' + num(chairX) + ',' + num(chairY) + '" x="' + num(chairLeft) + '" y="' + num(chairTop) + '" width="' + num(chairW) + '" height="' + num(chairH) + '" href="/static/img/newyear-chair.svg?v=20261223-wall1#' + theme + '"/>' +
        (showShelf ? '<g class="ny-room-shelf" transform="matrix(1 ' + BACK_SLOPE + ' 0 1 ' + num(shelfLeft) + ' ' + num(shelfTop) + ')">' +
          '<image width="' + num(shelfW) + '" height="' + num(shelfH) + '" href="/static/img/newyear-wall-shelf.svg?v=20261223-reading1#' + theme + '"/>' +
        '</g>' : '') +
        // warm reading light falling from the shade onto the right armrest
        // clipped to the chair's own alpha, so it does not haze the wall
        '<mask id="nyr-chair-mask" maskUnits="userSpaceOnUse" x="' + num(chairLeft) + '" y="' + num(chairTop) + '" width="' + num(chairW) + '" height="' + num(chairH) + '" style="mask-type:alpha">' +
          '<image x="' + num(chairLeft) + '" y="' + num(chairTop) + '" width="' + num(chairW) + '" height="' + num(chairH) + '" href="/static/img/newyear-chair.svg?v=20261223-wall1#' + theme + '"/>' +
        '</mask>' +
        '<g mask="url(#nyr-chair-mask)"><ellipse class="ny-room-read-light" cx="' + num(lampX - 118 * chairS) + '" cy="' + num(lampY + 168 * chairS) + '" rx="' + num(104 * chairS) + '" ry="' + num(92 * chairS) + '" fill="' + cReadGlow + '" opacity="' + readCore + '" filter="url(#nyr-read-blur)"/></g>' +
        '<g class="ny-room-sconce" data-scale="' + num(lampScale) + '" transform="translate(' + num(sconceX) + ',' + num(sconceY) + ') scale(' + num(lampScale) + ')">' +
          '<rect x="2.6" y="-4" width="6" height="14" rx="3" fill="' + cMountShadow + '"/>' +
          '<rect x="1.5" y="-5" width="5" height="13" rx="2.5" fill="' + cBrassDark + '" stroke="' + cBrass + '" stroke-width="0.9"/>' +
          '<circle cx="4" cy="1.5" r="1" fill="' + cBrass + '"/>' +
          // swing arm toward the viewer (down-left in this projection), elbow, socket
          '<path d="M3,2 L-12,5.7 Q-22.5,8.2 -24,3.6 L-24,-1.6" stroke="' + cBrass + '" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<circle cx="-12" cy="5.7" r="1.4" fill="' + cBrassDark + '" stroke="' + cBrass + '" stroke-width="0.6"/>' +
          '<ellipse cx="-24" cy="-2" rx="2.4" ry="0.9" fill="' + cBrassDark + '" stroke="' + cBrass + '" stroke-width="0.5"/>' +
          '<path d="M-30.5,-16 L-17.5,-16 L-13.5,-2 L-34.5,-2 Z" fill="url(#nyr-lamp-shade)" stroke="' + cShadeEdge + '" stroke-width="0.8" stroke-linejoin="round"/>' +
          '<path d="M-27,-16 L-28.5,-2 M-21,-16 L-19.5,-2" stroke="' + cShadeEdge + '" stroke-width="0.5" opacity="0.35"/>' +
          '<path d="M-34.5,-2 Q-24,0.6 -13.5,-2" stroke="' + cShadeTop + '" stroke-width="1"/>' +
          '<ellipse cx="-24" cy="-16" rx="6.5" ry="1.8" fill="' + cLampInner + '" stroke="' + cShadeEdge + '" stroke-width="0.6"/>' +
        '</g>' +
      '</g>' +
    '</svg>';
  }

  function renderRoom() {
    var layer = document.querySelector('.ny-chat-window');
    var rug = document.querySelector('.ny-chat-rug');
    var roomBg = document.querySelector('.ny-chat-room');
    var host = document.querySelector('#view-agent .chat-main-inner.chat-active');
    var tree = host && host.querySelector('.ny-chat-tree');
    if (rug && rug.parentNode) rug.parentNode.removeChild(rug);  // replaced by the in-room rug
    var clearMark = function (keep) {
      document.querySelectorAll('.ny-room-on').forEach(function (el) { if (el !== keep) el.classList.remove('ny-room-on'); });
    };
    var hide = function () {
      if (layer) layer.hidden = true;
      if (roomBg) roomBg.hidden = true;
      clearMark(null);
    };
    if (!host || !tree || tree.hidden || document.hidden || !host.getClientRects().length) {
      hide(); return;
    }
    var r = host.getBoundingClientRect();
    if (window.innerWidth <= 768 || r.width < 800 || r.height < 430) { hide(); return; }
    var width = Math.min(320, r.width * .30, r.height * .50 * 340 / 460);
    var height = width * 460 / 340;
    if (width < 170) { hide(); return; }
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'ny-chat-window';
      layer.setAttribute('aria-hidden', 'true');
      // street and sky first, the frame image with its clear glass on top
      layer.insertAdjacentHTML('beforeend', buildWindowView());
      var img = document.createElement('img');
      img.className = 'ny-window-art';
      img.alt = '';
      img.draggable = false;
      img.decoding = 'async';
      img.setAttribute('width', '340');
      img.setAttribute('height', '460');
      layer.appendChild(img);
    }
    if (layer.parentElement !== host) host.appendChild(layer);
    var theme = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    if (layer.dataset.theme !== theme) {
      layer.querySelector('.ny-window-art').src = '/static/img/newyear-window.svg?v=20261223-village1#' + theme;
      layer.dataset.theme = theme;
    }
    paintWindowView(layer.querySelector('.ny-window-sky'), theme);
    layer.style.width = width.toFixed(2) + 'px';
    layer.style.height = height.toFixed(2) + 'px';
    layer.style.top = Math.max(90, r.height * .17).toFixed(2) + 'px';
    layer.hidden = false;

    if (!roomBg) {
      roomBg = document.createElement('div');
      roomBg.className = 'ny-chat-room';
      roomBg.setAttribute('aria-hidden', 'true');
    }
    if (roomBg.parentElement !== host) host.insertBefore(roomBg, host.firstChild);
    var tr = tree.getBoundingClientRect();
    var fir = {x: tr.left - r.left, y: tr.top - r.top, w: tr.width, h: tr.height};
    var key = theme + ':' + Math.round(r.width) + 'x' + Math.round(r.height) + ':' + Math.round(width) +
      ':' + Math.round(fir.x) + ',' + Math.round(fir.y) + ',' + Math.round(fir.h);
    if (roomBg.dataset.key !== key) {
      roomBg.dataset.key = key;
      roomBg.innerHTML = buildRoomDepthSvg(r.width, r.height, parseFloat(layer.style.top), width, height, theme, fir);
    }
    roomBg.hidden = false;
    clearMark(host);
    host.classList.add('ny-room-on');
  }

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
    // Same height, same flakes: rebuilding would restart every fall.
    if (layer.dataset.h === String(h) && layer.firstChild) return;
    layer.dataset.h = String(h);

    while (layer.firstChild) layer.removeChild(layer.firstChild);
    var rnd = prng(20261231);
    var count = h > 700 ? 10 : 7;
    for (var i = 0; i < count; i++) {
      var size = 9 + rnd() * 7;
      var flake = document.createElement('i');
      flake.className = 'ny-flake';
      flake.setAttribute('aria-hidden', 'true');
      // The layer stops 14px short of the edge (CSS), so the resize handle
      // strip and the garland along it stay free; 2-82% keeps the flake and its
      // drift inside the layer instead of clipping it at that line.
      flake.style.left = (2 + rnd() * 80).toFixed(1) + '%';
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
    if (!blocked()) { renderTree(); renderRoom(); }
  }

  function renderAll() {
    if (blocked()) return;
    renderEdge();
    renderCaps();
    renderSnow();
    renderGreeting();
    renderTree(); renderRoom();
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
      if (!blocked()) { renderCaps(); renderTree(); renderRoom(); }
    });
  }

  // Streaming messages must not restart the sidebar snow / garland animations.
  function scheduleTree() {
    if (treeRafId) return;
    treeRafId = window.requestAnimationFrame(function () {
      treeRafId = 0;
      if (!blocked()) { renderTree(); renderRoom(); }
    });
  }

  // Garland and caps are outside the sidebar, so they must change in the same
  // painted frame as it. Observer callbacks run before paint, so they render
  // the light layers directly; the heavy room/tree work stays on rAF.
  function renderSidebarDecor() {
    if (blocked()) return;
    renderEdge();
    renderCaps();
  }

  // Transitions (phone drawer slide, animated width) move the sidebar for
  // several frames. rAF callbacks read this frame's transition value, so the
  // layers keep up frame by frame; the loop stops once the rect is still.
  function trackSidebar() {
    trackUntil = performance.now() + 800;
    if (trackRafId) return;
    var still = 0, last = '';
    trackRafId = window.requestAnimationFrame(function step(now) {
      trackRafId = 0;
      if (blocked()) return;
      renderSidebarDecor();
      var sb = document.querySelector('.sidebar');
      var r = sb ? sb.getBoundingClientRect() : null;
      var sig = r ? [r.left, r.width, getComputedStyle(sb).opacity].join(':') : '';
      still = sig === last ? still + 1 : 0;
      last = sig;
      if (now < trackUntil && still < 4) trackRafId = window.requestAnimationFrame(step);
      else schedule();
    });
  }

  function onSidebarChange() {
    renderSidebarDecor();
    trackSidebar();
    schedule();
  }

  function onSidebarTransition(e) {
    if (e.target === e.currentTarget) trackSidebar();
  }

  function onResize() {
    renderSidebarDecor();
    schedule();
  }

  function mount() {
    if (ro) ro.disconnect();
    if (layoutObserver) layoutObserver.disconnect();
    if (messagesObserver) messagesObserver.disconnect();
    if (sidebarObserver) sidebarObserver.disconnect();
    if (inputObserver) inputObserver.disconnect();
    if (treeThemeObserver) treeThemeObserver.disconnect();
    window.removeEventListener('resize', schedule);
    renderAll();
    updateGreeting();
    document.removeEventListener('visibilitychange', resumeGreeting);
    document.addEventListener('visibilitychange', resumeGreeting);
    window.removeEventListener('focus', updateGreeting);
    window.addEventListener('focus', updateGreeting);
    treeThemeObserver = new MutationObserver(schedule);
    treeThemeObserver.observe(document.documentElement, {attributes:true, attributeFilter:['data-theme']});
    var sidebar = document.querySelector('.sidebar');
    if (window.ResizeObserver) {
      ro = new ResizeObserver(onResize);
      if (sidebar) ro.observe(sidebar);
      var btn = document.getElementById('new-chat-btn');
      if (btn) ro.observe(btn);
      var headerEl = document.querySelector('.chat-main > .main-header');
      if (headerEl) ro.observe(headerEl);
      var messagesEl = document.querySelector('#view-agent .chat-messages:not(.gc-messages)');
      var inputEl = document.querySelector('#view-agent .message-input-container');
      if (messagesEl) ro.observe(messagesEl);
      var innerEl = document.querySelector('#view-agent .chat-main-inner');
      if (innerEl) ro.observe(innerEl);
      if (inputEl) ro.observe(inputEl);
    }
    if (sidebar) {
      // мобильная шторка открывается классом .open (transform), размер не меняется
      sidebarObserver=new MutationObserver(onSidebarChange);
      sidebarObserver.observe(sidebar, {attributes:true, attributeFilter:['class', 'style']});
      // шторка едет transition'ом 250 мс: класс уже сменился, а прямоугольник ещё
      // нет, поэтому гирлянду и шапки ведёт trackSidebar кадр за кадром
      sidebar.addEventListener('transitionrun', onSidebarTransition);
      sidebar.addEventListener('transitionend', schedule);
    }
    // Desktop collapse toggles .sidebar-collapsed on .chat-layout, not on the sidebar.
    var layoutEl = document.querySelector('.chat-layout');
    if (layoutEl) {
      layoutObserver = new MutationObserver(onSidebarChange);
      layoutObserver.observe(layoutEl, {attributes:true, attributeFilter:['class']});
    }
    // Composer rebuilds affect the tree mask; the room stays on the floor.
    var inputHost=document.querySelector('#view-agent .message-input-container');
    if (inputHost) {
      inputObserver=new MutationObserver(scheduleCaps);
      inputObserver.observe(inputHost, {childList:true, subtree:true});
    }
    var view = document.querySelector('#view-agent');
    if (view) {
      messagesObserver = new MutationObserver(scheduleTree);
      messagesObserver.observe(view, {attributes:true, attributeFilter:['class', 'style', 'hidden']});
      var inner = view.querySelector('.chat-main-inner');
      if (inner) messagesObserver.observe(inner, {attributes:true, attributeFilter:['class', 'style', 'hidden']});
      var messages = view.querySelector('.chat-messages:not(.gc-messages)');
      if (messages) messagesObserver.observe(messages, {
        childList:true, subtree:true, attributes:true, attributeFilter:['class', 'hidden']
      });
    }
    // скролл ловим в capture: прокручивается внутренний контейнер, а не окно
    window.addEventListener('scroll', scheduleCaps, true);
    window.addEventListener('resize', schedule);
    document.addEventListener('yearreview:access', scheduleTree);
    scheduleCaps();
  }

  function unmount() {
    if (greetingTimer) { clearTimeout(greetingTimer); greetingTimer = 0; }
    if (skyTimer) { clearTimeout(skyTimer); skyTimer = 0; }
    document.removeEventListener('visibilitychange', resumeGreeting);
    window.removeEventListener('focus', updateGreeting);
    if (ro) { ro.disconnect(); ro=null; }
    if (messagesObserver) { messagesObserver.disconnect(); messagesObserver=null; }
    if (sidebarObserver) { sidebarObserver.disconnect(); sidebarObserver=null; }
    if (layoutObserver) { layoutObserver.disconnect(); layoutObserver=null; }
    if (trackRafId) { cancelAnimationFrame(trackRafId); trackRafId=0; }
    if (inputObserver) { inputObserver.disconnect(); inputObserver=null; }
    if (treeThemeObserver) { treeThemeObserver.disconnect(); treeThemeObserver=null; }
    window.removeEventListener('scroll', scheduleCaps, true);
    var sb = document.querySelector('.sidebar');
    if (sb) { sb.removeEventListener('transitionend', schedule); sb.removeEventListener('transitionrun', onSidebarTransition); }
    window.removeEventListener('resize', schedule);
    document.removeEventListener('yearreview:access', scheduleTree);
    if (rafId) { cancelAnimationFrame(rafId); rafId=0; }
    if (capRafId) { cancelAnimationFrame(capRafId); capRafId=0; }
    if (treeRafId) { cancelAnimationFrame(treeRafId); treeRafId=0; }
    if (capSeen) capSeen = new WeakSet();
    document.querySelectorAll('.ny-tree-host').forEach(function (el) { el.classList.remove('ny-tree-host'); });
    document.querySelectorAll('.ny-room-on').forEach(function (el) { el.classList.remove('ny-room-on'); });
    var nodes = document.querySelectorAll('.sidebar .ny-layer, .ny-edge-fixed, .ny-header-banner, .ny-caps-fixed, .ny-chat-tree, .ny-chat-gift, .ny-gift-hit, .ny-gift-burst, .ny-chat-window, .ny-chat-rug, .ny-chat-room');
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].parentNode) nodes[i].parentNode.removeChild(nodes[i]);
    }
  }

  window.NewYearUI = {
    enable: function () { document.documentElement.removeAttribute('data-ny-off'); mount(); },
    disable: function () { document.documentElement.setAttribute('data-ny-off', '1'); unmount(); },
    refresh: function () { if (!blocked()) { unmount(); mount(); } },
    // Stand/QA: show the window view at a fixed moment (Date, ISO string or
    // ms); null returns to the browser clock. Returns the computed sky state.
    sky: function (when) {
      skyClock = when == null ? null : new Date(when);
      var view = document.querySelector('.ny-window-sky');
      if (!view) return null;
      delete view.dataset.key;
      paintWindowView(view, currentTheme());
      return Object.assign({}, view.dataset);
    }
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
