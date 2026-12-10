/* ============================================================
   ОБЩИЙ ЧАТ (main-интерфейс, WebSocket-доставка, резерв SSE через ChatTransport)
   Отдельный модуль, не трогает основной чат с агентом.
   События приходят по WS /ws/group/{room_uid} от gateway
   (gateway <- /internal/group_message <- group-chat-consumer <- Kafka).
============================================================ */
(function () {
  // Пагинация истории общего чата: размер страницы и порог (px) от верха ленты.
  const GC_PAGE = 40;
  const GC_LOAD_EDGE = 400;
  const GC_STICK_EDGE = 120;   // ближе к низу, чем столько px — лента «прилипает»
  const GC_SERIES_GAP_MS = 10 * 60 * 1000;
  const ROOM_UID = 'global';
  // data-gateway ставит сам шаблон (cache_bust.is_sigma). Хост проверяем, только если атрибута нет:
  // main тоже бывает на *.cds.*, и тогда SSE /stream (есть только у sigma) отвечал 404.
  const IS_SIGMA = () => {
    const g = document.body?.dataset?.gateway;
    if (g) return g === 'sigma';
    return /(?:^|\.)cds\./i.test(location.hostname) || /sigma/i.test(location.hostname);
  };
  const COLLAPSE_MAX = 240; // px — порог сворачивания длинных сообщений (как у user-message)

  const GroupChat = {
    // Единый лоадер медиа «Кольцо» (media-ring.js, стили .fa-ring в chat.css).
    _ringHtml(isVideo = false) {
      return window.MediaRing ? window.MediaRing.html(isVideo) : '';
    },

    /* group_message_files.width/height/thumbhash → data-атрибуты ячейки коллажа */
    _mediaMetaAttrs(f) {
      const px = (v) => { const n = Number(v); return Number.isInteger(n) && n > 0 && n <= 65535 ? n : 0; };
      const w = px(f && f.width), h = px(f && f.height);
      const th = (f && typeof f.thumbhash === 'string' && /^[A-Za-z0-9+/]{8,64}={0,2}$/.test(f.thumbhash)) ? f.thumbhash : '';
      return (w && h ? ` data-w="${w}" data-h="${h}"` : '') + (th ? ` data-th="${th}"` : '');
    },

    /* Размер одиночной ячейки до загрузки — та же формула, что после load/loadedmetadata */
    _presizeCell(cell, minH) {
      const w = Number(cell.getAttribute('data-w')) || 0, h = Number(cell.getAttribute('data-h')) || 0;
      if (!(w > 0) || !(h > 0)) return;
      const MAX_W = 420, MAX_H = 420, MIN_W = 300;
      const r = w / h;
      let bw = MAX_W, bh = Math.round(MAX_W / r);
      if (r < MAX_W / MAX_H) { bh = MAX_H; bw = Math.round(MAX_H * r); }
      const boxW = Math.min(MAX_W, Math.max(MIN_W, bw));
      const boxH = Math.min(MAX_H, Math.max(minH, bh));
      const msgEl = cell.closest('.gc-msg--has-images');
      if (msgEl) msgEl.style.setProperty('--gc-media-w', boxW + 'px');
      cell.style.setProperty('--gc-cell-ar', `${boxW} / ${boxH}`);
      if (boxW > bw + 2 || boxH > bh + 2) cell.classList.add('gc-collage__cell--glass');
    },

    app: null,
    ws: null,
    es: null,
    opened: false,
    userId: null,
    username: null,
    messages: [],
    pinned: [],
    reconnectTimer: null,
    editingId: null,      // id редактируемого сообщения (режим правки в поле ввода)
    pinnedCursor: 0,      // текущая позиция в карусели закреплённых
    isAdmin: false,       // права админа (из /api/auth/permissions)

    _notifyTimer: null,
    _edgeNotifyTimer: null,
    _hasUnreadNotify: false,
    _sidebarObserverBound: false,
    _audioCtx: null,
    _lastSoundAt: 0,
    // непрочитанные: база с сервера + то, что видно в ленте
    _unreadBase: null,     // {unread, mark, last} из reads
    _unreadCount: 0,
    _unreadSepId: null,    // id сообщения, над которым разделитель «Непрочитанные»
    _unreadAnchor: false,  // держим разделитель на месте, пока догружаются медиа
    _connectedOnce: false,

    _isGroupTabActive() {
      const navEl = document.querySelector('.nav-item[data-tab="group"]');
      if (this.app && this.app.currentTab) {
        return this.app.currentTab === 'group';
      }
      return !!(navEl && navEl.classList.contains('active'));
    },

    _isMobileSidebarHidden() {
      if (window.innerWidth > 768) return false;
      const sidebar = document.querySelector('.sidebar');
      return !(sidebar && sidebar.classList.contains('open'));
    },

    _ensureNavElements() {
      const navEl = document.querySelector('.nav-item[data-tab="group"]');
      if (navEl) {
        if (!navEl.querySelector('.gc-nav-bg')) {
          const bg = document.createElement('span');
          bg.className = 'gc-nav-bg';
          bg.setAttribute('aria-hidden', 'true');
          bg.innerHTML = '<canvas class="gc-nav-graph"></canvas>';
          navEl.insertBefore(bg, navEl.firstChild);
        }
        if (!navEl.querySelector('.gc-nav-label')) {
          Array.from(navEl.childNodes).forEach((n) => {
            if (n.nodeType === Node.TEXT_NODE && n.textContent.trim()) {
              const lbl = document.createElement('span');
              lbl.className = 'gc-nav-label';
              lbl.textContent = n.textContent.trim();
              n.replaceWith(lbl);
            }
          });
        }
        if (!navEl.querySelector('.gc-nav-count')) {
          const cnt = document.createElement('span');
          cnt.className = 'nav-badge gc-nav-count';
          cnt.hidden = true;
          const dotEl = navEl.querySelector('.gc-nav-dot');
          if (dotEl) navEl.insertBefore(cnt, dotEl); else navEl.appendChild(cnt);
        }
        let dot = navEl.querySelector('.gc-nav-dot');
        if (!dot) {
          dot = document.createElement('span');
          dot.className = 'presence-dot gc-nav-dot';
          dot.hidden = true;
          dot.setAttribute('aria-hidden', 'true');
          navEl.appendChild(dot);
        }
      }

      if (!document.getElementById('gc-mobile-edge-notify') && document.body) {
        const edge = document.createElement('div');
        edge.id = 'gc-mobile-edge-notify';
        edge.className = 'gc-mobile-edge-notify';
        edge.setAttribute('aria-hidden', 'true');
        document.body.appendChild(edge);
      }

      this._bindSidebarObserver();
      return navEl;
    },

    _bindSidebarObserver() {
      if (this._sidebarObserverBound) return;
      const sidebar = document.querySelector('.sidebar');
      if (!sidebar) return;
      this._sidebarObserverBound = true;

      const onSidebarStateChange = () => {
        const isOpen = sidebar.classList.contains('open');
        if (isOpen) {
          // Сайдбар открыли на мобилке: убираем 5px полосу слева и показываем анимацию только на «Общем чате»
          this._stopMobileEdgeNotify();
          if (this._hasUnreadNotify && !this._isGroupTabActive() && !window.GroupNotify) {
            this._startNavItemShimmer(5000);
          }
        }
      };

      const mo = new MutationObserver(onSidebarStateChange);
      mo.observe(sidebar, { attributes: true, attributeFilter: ['class'] });
      window.addEventListener('resize', () => {
        if (window.innerWidth > 768) {
          this._stopMobileEdgeNotify();
        }
      });
    },

    _initAudioUnlock() {
      if (this._audioUnlockBound) return;
      this._audioUnlockBound = true;
      const unlock = () => {
        try {
          const Ctx = window.AudioContext || window.webkitAudioContext;
          if (!Ctx) return;
          if (!this._audioCtx) this._audioCtx = new Ctx();
          if (this._audioCtx.state === 'suspended') {
            this._audioCtx.resume().catch(() => {});
          }
        } catch (e) {}
      };
      document.addEventListener('pointerdown', unlock, { passive: true });
      document.addEventListener('keydown', unlock, { passive: true });
    },

    _playNotifySound() {
      const nowMs = Date.now();
      if (nowMs - this._lastSoundAt < 1200) return;
      this._lastSoundAt = nowMs;
      try {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return;
        if (!this._audioCtx) this._audioCtx = new Ctx();
        const ctx = this._audioCtx;
        if (ctx.state === 'suspended') {
          ctx.resume().catch(() => {});
        }
        const t0 = ctx.currentTime + 0.01;
        const filter = ctx.createBiquadFilter();
        filter.type = 'lowpass';
        filter.frequency.setValueAtTime(2400, t0);
        filter.connect(ctx.destination);

        const playTone = (freq, startOffset, duration, peakGain) => {
          const osc = ctx.createOscillator();
          const sub = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = 'sine';
          sub.type = 'triangle';
          osc.frequency.setValueAtTime(freq, t0 + startOffset);
          sub.frequency.setValueAtTime(freq * 0.5, t0 + startOffset);

          gain.gain.setValueAtTime(0.0001, t0 + startOffset);
          gain.gain.exponentialRampToValueAtTime(peakGain, t0 + startOffset + 0.018);
          gain.gain.exponentialRampToValueAtTime(0.0001, t0 + startOffset + duration);

          osc.connect(gain);
          sub.connect(gain);
          gain.connect(filter);

          osc.start(t0 + startOffset);
          sub.start(t0 + startOffset);
          osc.stop(t0 + startOffset + duration + 0.02);
          sub.stop(t0 + startOffset + duration + 0.02);
        };

        playTone(587.33, 0.0, 0.24, 0.065);
        playTone(880.0, 0.09, 0.34, 0.08);
      } catch (e) {}
    },

    _stopNavGraph() {
      window.ChatAnimations?.stopNavGraph?.();
    },

    _startNavGraph(navEl) {
      window.ChatAnimations?.startNavGraph?.(navEl);
    },

    _startNavItemShimmer(durationMs = 5000) {
      const navEl = this._ensureNavElements();
      if (!navEl) return;
      navEl.classList.add('gc-nav-notify');
      requestAnimationFrame(() => navEl.classList.add('bg-ready'));
      this._startNavGraph(navEl);

      clearTimeout(this._notifyTimer);
      this._notifyTimer = setTimeout(() => {
        navEl.classList.remove('bg-ready');
        setTimeout(() => {
          if (!navEl.classList.contains('bg-ready')) {
            navEl.classList.remove('gc-nav-notify');
            this._stopNavGraph();
          }
        }, 1000);
      }, durationMs);
    },

    _startMobileEdgeNotify(durationMs = 5000) {
      this._ensureNavElements();
      const edgeEl = document.getElementById('gc-mobile-edge-notify');
      if (!edgeEl) return;
      edgeEl.classList.add('gc-edge-active');
      requestAnimationFrame(() => edgeEl.classList.add('bg-ready'));
      window.ChatAnimations?.startMobileEdgeGraph?.(edgeEl);

      clearTimeout(this._edgeNotifyTimer);
      this._edgeNotifyTimer = setTimeout(() => {
        this._stopMobileEdgeNotify();
      }, durationMs);
    },

    _stopMobileEdgeNotify() {
      clearTimeout(this._edgeNotifyTimer);
      this._edgeNotifyTimer = null;
      const edgeEl = document.getElementById('gc-mobile-edge-notify');
      if (!edgeEl) {
        window.ChatAnimations?.stopMobileEdgeGraph?.();
        return;
      }
      edgeEl.classList.remove('bg-ready');
      setTimeout(() => {
        if (!edgeEl.classList.contains('bg-ready')) {
          edgeEl.classList.remove('gc-edge-active');
          window.ChatAnimations?.stopMobileEdgeGraph?.();
        }
      }, 1400);
    },

    _triggerNavNotification(msg) {
      const navEl = this._ensureNavElements();
      if (!navEl) return;
      if (msg && String(msg.user_id) === String(this.userId)) return;   // своё с другого устройства
      this._hasUnreadNotify = true;
      if (window.GroupNotify) {
        // стопка авторов + облачко у сайдбара / плашка над вводом (group-notify.js)
        this._playNotifySound();
        window.GroupNotify.push(msg);
        return;
      }
      const dot = navEl.querySelector('.gc-nav-dot');
      if (dot) dot.hidden = false;

      this._playNotifySound();

      if (this._isMobileSidebarHidden()) {
        // На мобилке при скрытом сайдбаре подсвечиваем левую грань экрана (5px),
        // а при открытии сайдбара покажем анимацию на плашке «Общий чат»
        this._startMobileEdgeNotify(5000);
      } else {
        this._stopMobileEdgeNotify();
        this._startNavItemShimmer(5000);
      }
    },

    _clearNavNotification() {
      this._hasUnreadNotify = false;
      clearTimeout(this._notifyTimer);
      this._notifyTimer = null;
      this._stopNavGraph();
      this._stopMobileEdgeNotify();
      window.GroupNotify?.hide();
      const navEl = document.querySelector('.nav-item[data-tab="group"]');
      if (!navEl) return;
      navEl.classList.remove('bg-ready', 'gc-nav-notify');
      const dot = navEl.querySelector('.gc-nav-dot');
      if (dot) dot.hidden = true;
    },

    init(app) {
      this.app = app;
      this.userId = app?.currentUser?.user_id ?? null;
      this.username = app?.currentUser?.username ?? null;
      this._ensureNavElements();
      this._initAudioUnlock();
      this._bindVisibilityLifecycle();
      this._connectWs();
      this._loadUnread();
    },

    open(app) {
      this.app = app;
      this.userId = app?.currentUser?.user_id ?? null;
      this.username = app?.currentUser?.username ?? null;
      this._ensureNavElements();
      this._initAudioUnlock();
      this._bindVisibilityLifecycle();
      this._clearNavNotification();
      if (!this.opened) {
        this._bindInput();
        this._bindPinnedBar();
        this.opened = true;
      }
      this._loadPermissions();
      this._initFileAttach();
      this._loadHistory();
      this._loadPinned();
      this._connectWs();
    },

    _bindVisibilityLifecycle() {
      if (this._visLifecycleBound) return;
      this._visLifecycleBound = true;
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
          clearTimeout(this._hiddenSuspendTimer);
          this._hiddenSuspendTimer = setTimeout(() => {
            if (document.visibilityState !== 'hidden') return;
            clearTimeout(this.reconnectTimer);
            this.reconnectTimer = null;
            if (this.ws) {
              try { this.ws.onclose = null; this.ws.close(); } catch (_) {}
              this.ws = null;
            }
            if (this.es) {
              try { this.es.close(); } catch (_) {}
              this.es = null;
            }
          }, 45000);
        } else if (document.visibilityState === 'visible') {
          clearTimeout(this._hiddenSuspendTimer);
          this._hiddenSuspendTimer = null;
          if (!window.__authSessionExpired) {
            this._probeAndReconnect(200);
          }
        }
      });
    },

    /* ---------- сеть ---------- */
    async _loadHistory() {
      if (window.__authSessionExpired) return;
      this._bindHistoryScroll();
      // до того как лента встанет на место, видимые строки прочтением не считаем
      window.GroupInteraction?.holdRead(true);
      let opened = false;
      const skBox = document.getElementById('gc-messages');
      if (skBox && !(this.messages && this.messages.length) && window.Skeleton) skBox.innerHTML = window.Skeleton.messages();
      try {
        const res = await fetch(`/api/group/${ROOM_UID}/messages?limit=${GC_PAGE}`, { credentials: 'include', redirect: 'manual' });
        if (window.__isAuthRedirectOrUnauthorized?.(res)) { window.__onAuthSessionExpired?.(); return; }
        if (!res.ok) return;
        const data = await res.json();
        // отметки прочтения до рендера: галочки сразу верные
        window.GroupInteraction?.onHistory(data);
        this.messages = data.messages || [];
        this._hasMoreHistory = !!data.has_more;
        this._unreadSepId = null;
        this._unreadAnchor = false;
        if (data.reads) this._setUnreadBase(data.reads);
        const target = this._firstUnreadTarget(data.reads);
        if (target) {
          opened = true;
          await this._openAtUnread(target);
        } else {
          this._stick = true;   // всё прочитано — низ ленты
          this._renderAll();
          this._maybeFillViewport();
        }
      } catch (e) { console.warn('[group] history error', e); }
      finally {
        skBox?.querySelector(':scope > .sk-wrap')?.remove();
        if (!opened) this._releaseReadHold();
        this._recountUnread();
      }
    },

    /* ---------- непрочитанные ---------- */

    _onConnected() {
      // первое подключение уже покрыто init/_loadHistory; после обрыва — догоняем
      if (this._connectedOnce) { this._loadUnread(); window.Avatars?.revalidate(); }
      this._connectedOnce = true;
    },

    async _loadUnread() {
      if (window.__authSessionExpired) return;
      try {
        const res = await fetch(`/api/group/${ROOM_UID}/unread`, { credentials: 'include', redirect: 'manual' });
        if (!res.ok) return;
        const data = await res.json();
        if (!data?.reads) return;
        window.GroupInteraction?.onHistory(data);
        // авторы и последнее сообщение для стопки и облачка — до счётчика
        if (data.preview) window.GroupNotify?.hydrate(data.preview);
        this._setUnreadBase(data.reads);
      } catch (e) { /* счётчик не критичен */ }
    },

    /* r: {unread, my_last_read_id, last_id}. Ответ, снятый раньше уже
       известного, не затирает свежую базу (last_id только растёт). */
    _setUnreadBase(r) {
      const last = Number(r?.last_id) || 0;
      if (this._unreadBase && last < this._unreadBase.last) return;
      this._unreadBase = {
        unread: Math.max(0, Number(r?.unread) || 0),
        mark: Number(r?.my_last_read_id) || 0,
        last,
      };
      this._recountUnread();
    },

    /* Счётчик = непрочитанные в ленте + непрочитанные старше ленты.
       Свои сообщения не считаем. В ленте всё точно; то, что старше,
       берём из базы сервера за вычетом уже загруженного. */
    _recountUnread() {
      const gi = window.GroupInteraction;
      const myRead = Number(gi?.myRead) || 0;
      const base = this._unreadBase;
      const me = String(this.userId);
      const mark = Math.max(base?.mark || 0, myRead);
      let loaded = 0, loadedBase = 0, oldest = null;
      for (const m of this.messages) {
        const id = Number(m.id);
        if (m._optimistic || !Number.isFinite(id) || id <= 0) continue;
        if (oldest === null || id < oldest) oldest = id;
        if (String(m.user_id) === me) continue;
        if (base && id > base.mark && id <= base.last) loadedBase++;
        if (id > mark) loaded++;
      }
      let outside = 0;
      if (base) {
        const rest = Math.max(0, base.unread - loadedBase);
        // что-то загруженное прочитано -> всё, что старше ленты, тоже прочитано
        const allOlderRead = oldest !== null ? myRead >= oldest : myRead >= base.last;
        outside = allOlderRead ? 0 : rest;
      }
      const n = loaded + outside;
      if (n === this._unreadCount && this._unreadRendered) return;
      this._unreadCount = n;
      this._unreadRendered = true;
      this._renderUnreadBadge();
      this._syncScrollArrow();
    },

    _renderUnreadBadge() {
      const navEl = this._ensureNavElements();
      const n = this._unreadCount;
      const txt = n > 99 ? '99+' : String(n);
      const cnt = navEl?.querySelector('.gc-nav-count');
      if (cnt) {
        cnt.hidden = n <= 0;
        cnt.textContent = n > 0 ? txt : '';
        navEl.classList.toggle('gc-has-count', n > 0);
      }
      window.GroupNotify?.count(n);
      const arrowCnt = document.querySelector('#gc-scroll-to-bottom-btn .gc-arrow-count');
      if (arrowCnt) {
        arrowCnt.hidden = n <= 0;
        arrowCnt.textContent = n > 0 ? txt : '';
      }
    },

    /* Первое непрочитанное. Локальная отметка может быть свежее серверной
       (дебаунс ещё не ушёл), поэтому ищем по max из двух. Если сервер
       говорит, что первое непрочитанное старше ленты, — догружаем до него. */
    _firstUnreadTarget(r) {
      if (!r || r.has_mark === false) return null;
      const me = String(this.userId);
      const mark = Math.max(Number(r.my_last_read_id) || 0, Number(window.GroupInteraction?.myRead) || 0);
      const srv = Number(r.first_unread_id) || 0;
      const oldest = this._oldestId();
      if (srv && srv > mark && oldest !== null && srv < oldest) return srv;
      for (const m of this.messages) {
        const id = Number(m.id);
        if (m._optimistic || !Number.isFinite(id)) continue;
        if (id > mark && String(m.user_id) !== me) return id;
      }
      return null;
    },

    async _openAtUnread(target) {
      const box = document.getElementById('gc-messages');
      if (!box) { this._releaseReadHold(); return; }
      this._stick = false;
      this._unreadAnchor = true;
      this._unreadSepId = target;
      this._renderAll();
      // первое непрочитанное старше страницы: догружаем, как к закрепу
      for (let i = 0; !this._findUnreadRow(box) && this._hasMoreHistory && i < 10; i++) {
        while (this._loadingOlder) await new Promise(r => setTimeout(r, 50));
        if (!(await this._loadOlder())) break;
      }
      // сообщение могли удалить: разделитель над следующим загруженным
      if (!this._findUnreadRow(box)) {
        const me = String(this.userId);
        const next = this.messages.find(m => !m._optimistic && Number(m.id) > target && String(m.user_id) !== me);
        this._unreadSepId = next ? Number(next.id) : null;
        this._renderAll();
      }
      if (!this._unreadSepId) {
        this._unreadAnchor = false;
        this._stick = true;
        this._pinBottom(box);
      } else {
        this._scrollToUnreadSep(box);
      }
      this._releaseReadHold();
    },

    _findUnreadRow(box) {
      return this._unreadSepId != null
        ? box.querySelector(`.gc-row[data-id="${this._unreadSepId}"]`) : null;
    },

    /* Разделитель — у верхнего края ленты (под плашкой закрепа).
       Если непрочитанных мало, scrollTop упирается в низ: это и есть низ ленты. */
    _scrollToUnreadSep(box) {
      box = box || document.getElementById('gc-messages');
      const sep = box?.querySelector('.gc-unread-sep');
      if (!sep) return;
      const boxRect = box.getBoundingClientRect();
      const pinBar = document.getElementById('gc-pinned');
      const inset = (pinBar && !pinBar.hidden)
        ? Math.max(0, pinBar.getBoundingClientRect().bottom - boxRect.top) + 8 : 8;
      const top = (sep.getBoundingClientRect().top - boxRect.top) + box.scrollTop - inset;
      const max = Math.max(0, box.scrollHeight - box.clientHeight);
      const target = Math.max(0, Math.min(max, Math.round(top)));
      if (Math.abs(box.scrollTop - target) > 1) {
        this._autoPinning = true;
        this._ignoreNextDateScroll = true;
        box.scrollTop = target;
        this._lastScrollTop = box.scrollTop;
        requestAnimationFrame(() => { this._autoPinning = false; this._ignoreNextDateScroll = false; });
      }
      this._syncScrollArrow(box);
      this._syncFloatingDate?.(box, false);
    },

    /* IntersectionObserver отдаёт видимость асинхронно: ждём два кадра,
       чтобы прочтение считалось по строкам на новом месте, а не по старым. */
    _releaseReadHold() {
      const gi = window.GroupInteraction;
      if (!gi?.holdRead) return;
      requestAnimationFrame(() => requestAnimationFrame(() => gi.holdRead(false)));
    },

    /* id самого старого серверного сообщения в ленте (курсор для before_id) */
    _oldestId() {
      let min = null;
      for (const m of this.messages) {
        if (m._optimistic) continue;
        const id = Number(m.id);
        if (Number.isFinite(id) && (min === null || id < min)) min = id;
      }
      return min;
    },

    /* Подгрузка предыдущей страницы. Позиция чтения сохраняется:
       держим расстояние от низа ленты, поэтому вставка сверху не сдвигает
       видимые сообщения. Возвращает true, если что-то догрузили. */
    async _loadOlder() {
      if (this._loadingOlder || !this._hasMoreHistory || window.__authSessionExpired) return false;
      const before = this._oldestId();
      if (before === null) { this._hasMoreHistory = false; return false; }
      this._loadingOlder = true;
      this._setHistoryLoader(true);
      try {
        const res = await fetch(`/api/group/${ROOM_UID}/messages?limit=${GC_PAGE}&before_id=${before}`, { credentials: 'include', redirect: 'manual' });
        if (window.__isAuthRedirectOrUnauthorized?.(res)) { window.__onAuthSessionExpired?.(); return false; }
        if (!res.ok) return false;
        const data = await res.json();
        const known = new Set(this.messages.map(m => String(m.id)));
        const older = (data.messages || []).filter(m => !known.has(String(m.id)));
        this._hasMoreHistory = !!data.has_more && older.length > 0;
        if (older.length) {
          this.messages = older.concat(this.messages);
          this._renderAll({ keepFromBottom: true });
        } else {
          this._renderAll({ keepFromBottom: true });
        }
        return older.length > 0;
      } catch (e) {
        console.warn('[group] older history error', e);
        return false;
      } finally {
        this._loadingOlder = false;
        this._setHistoryLoader(false);
      }
    },

    /* Если первая страница не заполнила ленту, скролла нет и событие scroll
       не придёт: догружаем, пока не появится прокрутка или не кончится история. */
    async _maybeFillViewport() {
      const box = document.getElementById('gc-messages');
      for (let i = 0; i < 5 && box && this._hasMoreHistory; i++) {
        if (box.scrollHeight > box.clientHeight + GC_LOAD_EDGE) break;
        if (!(await this._loadOlder())) break;
      }
    },

    _bindHistoryScroll() {
      const box = document.getElementById('gc-messages');
      if (!box || box._gcHistoryBound) return;
      box._gcHistoryBound = true;
      this._lastScrollTop = box.scrollTop;
      box.addEventListener('scroll', () => {
        // «прилипание» к низу: у низа — включаем, ушли вверх рукой — выключаем.
        // Рост контента снизу (догрузка медиа) scrollTop не уменьшает,
        // поэтому stick он не сбрасывает.
        const top = box.scrollTop;
        const dist = box.scrollHeight - top - box.clientHeight;
        if (dist <= GC_STICK_EDGE) this._stick = true;
        else if (top < this._lastScrollTop - 2 && !this._autoPinning) this._stick = false;
        this._lastScrollTop = top;
        // программный скролл к закрепу сам догружает нужные страницы
        if (this._programmaticPinScroll) return;
        if (box.scrollTop < GC_LOAD_EDGE) this._loadOlder();
      }, { passive: true });
      this._bindStickObserver(box);
      const release = () => { this._unreadAnchor = false; };
      ['wheel', 'touchstart', 'mousedown', 'keydown'].forEach(ev =>
        box.addEventListener(ev, release, { passive: true }));
    },

    /* Медиа догружаются после рендера и меняют высоту строк. Если лента
       «прилипла» к низу, после каждого изменения размеров возвращаем её
       вниз, чтобы последнее сообщение не уезжало под поле ввода. */
    _bindStickObserver(box) {
      if (!box || typeof ResizeObserver === 'undefined' || this._stickRo) return;
      this._stickRo = new ResizeObserver(() => {
        if (this._programmaticPinScroll) return;
        if (this._unreadAnchor) this._scrollToUnreadSep(box);
        else if (this._stick) this._pinBottom(box);
      });
      this._stickRo.observe(box);
    },

    _observeRows(box) {
      if (!this._stickRo || !box) return;
      this._stickRo.disconnect();
      this._stickRo.observe(box);
      box.querySelectorAll(':scope > .gc-row').forEach(r => this._stickRo.observe(r));
    },

    _pinBottom(box) {
      box = box || document.getElementById('gc-messages');
      if (!box) return;
      const target = box.scrollHeight - box.clientHeight;
      if (Math.abs(box.scrollTop - target) <= 1) return;
      this._autoPinning = true;
      this._ignoreNextDateScroll = true;
      box.scrollTop = box.scrollHeight;
      this._lastScrollTop = box.scrollTop;
      requestAnimationFrame(() => { this._autoPinning = false; this._ignoreNextDateScroll = false; });
      this._syncScrollArrow(box);
    },

    _setHistoryLoader(on) {
      const el = document.querySelector('#gc-messages .gc-history-loader');
      if (el) el.classList.toggle('is-loading', !!on);
    },

    /* Ленивая загрузка медиа: фон коллажа и превью-видео получают src,
       только когда ячейка подходит к видимой области. Превью-видео вне
       экрана ставится на паузу. */
    _observeLazyMedia(box) {
      if (!box) return;
      const nodes = box.querySelectorAll('[data-bg], video[data-src]');
      if (!nodes.length) return;
      const apply = (el) => {
        if (el.dataset.bg) {
          el.style.backgroundImage = `url('${el.dataset.bg}')`;
          el.removeAttribute('data-bg');
        }
        if (el.tagName === 'VIDEO' && el.dataset.src) {
          el.src = el.dataset.src;
          el.removeAttribute('data-src');
          if (el.autoplay) { const pr = el.play(); if (pr && pr.catch) pr.catch(() => {}); }
        }
      };
      if (typeof IntersectionObserver === 'undefined') { nodes.forEach(apply); return; }
      if (this._lazyIo) this._lazyIo.disconnect();
      this._lazyIo = new IntersectionObserver((entries) => {
        for (const en of entries) {
          const el = en.target;
          if (en.isIntersecting) {
            apply(el);
            if (el.tagName === 'VIDEO' && el.classList.contains('gc-collage__thumb-video') && el.paused && el.src) {
              const pr = el.play(); if (pr && pr.catch) pr.catch(() => {});
            }
          } else if (el.tagName === 'VIDEO' && el.classList.contains('gc-collage__thumb-video') && !el.paused) {
            el.pause();
          }
        }
      }, { root: box, rootMargin: '600px 0px' });
      box.querySelectorAll('[data-bg], video[data-src], video.gc-collage__thumb-video').forEach(el => this._lazyIo.observe(el));
    },

    async _loadPinned() {
      if (window.__authSessionExpired) return;
      try {
        const res = await fetch(`/api/group/${ROOM_UID}/pinned`, { credentials: 'include', redirect: 'manual' });
        if (window.__isAuthRedirectOrUnauthorized?.(res)) { window.__onAuthSessionExpired?.(); return; }
        if (!res.ok) return;
        const data = await res.json();
        // по позиции сообщения в ленте (по возрастанию created_at/id) — как в Telegram
        this.pinned = (data.pinned || []).slice().sort((a, b) => (a.id || 0) - (b.id || 0));
        this.pinnedCursor = Math.max(0, this.pinned.length - 1);
        this._pinnedTouchedAfterJump = true;
        this._hasEverJumpedPin = false;
        this._renderPinned();
      } catch (e) { console.warn('[group] pinned error', e); }
    },

    async _loadPermissions() {
      if (window.__authSessionExpired) return;
      // Права админа нет в currentUser (/profile/me) — тянем из отдельного эндпоинта.
      try {
        const res = await fetch('/api/auth/permissions', { credentials: 'include', redirect: 'manual' });
        if (window.__isAuthRedirectOrUnauthorized?.(res)) { window.__onAuthSessionExpired?.(); return; }
        if (!res.ok) { this.isAdmin = false; return; }
        const data = await res.json();
        this.isAdmin = !!data.is_admin;
      } catch (e) { this.isAdmin = false; }
      // перерисовать меню/плашку с учётом прав, когда ответ пришёл
      this._renderAll();
      this._renderPinned();
    },

    _scheduleReconnect(customDelayMs) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
      if (window.__authSessionExpired || document.visibilityState === 'hidden') return;
      const attempt = Math.min(this._reconnectAttempts || 0, 5);
      const delay = typeof customDelayMs === 'number'
        ? customDelayMs
        : Math.min(60000, 3000 * Math.pow(2, attempt));
      this._reconnectAttempts = (this._reconnectAttempts || 0) + 1;
      this.reconnectTimer = setTimeout(() => this._probeAndReconnect(), delay);
    },

    async _probeAndReconnect() {
      if (window.__authSessionExpired || document.visibilityState === 'hidden') return;
      if (IS_SIGMA() ? (this.es && this.es.readyState !== 2) : (this.ws && (this.ws.readyState === 0 || this.ws.readyState === 1))) return;
      try {
        const r = await fetch('/api/presence/count', {
          credentials: 'same-origin',
          cache: 'no-store',
          redirect: 'manual',
        });
        if (window.__isAuthRedirectOrUnauthorized?.(r) || r.type === 'opaqueredirect' || r.status === 401 || r.status === 302) {
          window.__onAuthSessionExpired?.();
          return;
        }
        if (!r.ok) {
          this._scheduleReconnect();
          return;
        }
      } catch (_) {
        this._scheduleReconnect();
        return;
      }
      this._connectWs();
    },

    _connectWs() {
      if (IS_SIGMA()) return this._connectSse();
      if (window.__authSessionExpired || document.visibilityState === 'hidden') return;
      if (this.ws && (this.ws.readyState === 0 || this.ws.readyState === 1)) return;
      try {
        // ChatTransport: WS, а если прокси его режет — SSE /api/group/{room}/events
        // с тем же интерфейсом. Без chat-transport.js — обычный WebSocket.
        if (window.ChatTransport?.open) {
          this.ws = window.ChatTransport.open({
            wsPath: `/ws/group/${ROOM_UID}`,
            ssePath: `/api/group/${encodeURIComponent(ROOM_UID)}/events`,
            label: `group=${ROOM_UID}`,
          });
        } else {
          const proto = location.protocol === 'https:' ? 'wss' : 'ws';
          this.ws = new WebSocket(`${proto}://${location.host}/ws/group/${ROOM_UID}`);
        }
      } catch (e) { return; }
      this.ws.onopen = () => {
        this._reconnectAttempts = 0;
        this._onConnected();
      };
      this.ws.onmessage = (ev) => {
        this._reconnectAttempts = 0;
        let data; try { data = JSON.parse(ev.data); } catch { return; }
        this._onEvent(data);
      };
      this.ws.onclose = () => {
        this.ws = null;
        this._scheduleReconnect();
      };
    },

    _connectSse() {
      if (window.__authSessionExpired || document.visibilityState === 'hidden') return;
      if (this.es && this.es.readyState !== 2) return;
      if (this.es) { try { this.es.close(); } catch (e) {} this.es = null; }
      try {
        this.es = new EventSource(`/api/group/${ROOM_UID}/stream`, { withCredentials: true });
      } catch (e) { return; }
      this.es.onopen = () => {
        this._reconnectAttempts = 0;
        this._onConnected();
      };
      this.es.addEventListener('group', (ev) => {
        this._reconnectAttempts = 0;
        let data; try { data = JSON.parse(ev.data); } catch { return; }
        this._onEvent(data);
      });
      this.es.onerror = () => {
        try { this.es.close(); } catch (e) {}
        this.es = null;
        this._scheduleReconnect();
      };
    },

    _onEvent(data) {
      const ev = data.event;
      if (ev === 'new_message' && data.message) {
        window.GroupInteraction?.onNewMessage(data.message);
        this._upsertMessage(data.message);
        if (data.message.files?.length) window.AttachmentsPanel?.refresh(`group:${ROOM_UID}`);
      } else if (ev === 'edit_message' && data.message) {
        this._upsertMessage(data.message);
        this._loadPinned();
      } else if (ev === 'delete_message') {
        this._deleteMessage(data.message_id);
      } else if (ev === 'pin_message' && data.message) {
        this._upsertMessage(data.message);
        this._loadPinned();
      } else if (ev === 'reactions') {
        // точечно патчим .gc-meta, без _renderAll (не перезапускаем лоадеры медиа)
        window.GroupInteraction?.onEvent(data);
      } else if (ev === 'read') {
        window.GroupInteraction?.onRead(data);
      } else if (ev === 'avatar' && data.user_id != null) {
        // кто-то сменил фото: комнату global слушают все вкладки, отсюда и realtime для аватаров
        window.Avatars?.refresh(data.user_id, data.sha ?? null);
      }
    },

    _upsertMessage(msg) {
      // дедуп по id или client_msg_id (своё оптимистичное -> замена)
      const byId = this.messages.findIndex(m => m.id === msg.id);
      if (byId >= 0) {
        this.messages[byId] = msg;
        if (this.opened) this._renderAll();
        return;
      }
      const byClient = msg.client_msg_id
        ? this.messages.findIndex(m => m._optimistic && m.client_msg_id === msg.client_msg_id)
        : -1;
      if (byClient >= 0) {
        this.messages[byClient] = msg;
      } else {
        this.messages.push(msg);
        if (!this._isGroupTabActive()) {
          this._triggerNavNotification(msg);
        }
      }
      if (this.opened) this._renderAll();
      this._recountUnread();
    },

    // Удаление сообщения (отыгрывается у всех на приём события delete_message).
    _deleteMessage(messageId) {
      this.messages = this.messages.filter(m => m.id !== messageId);
      this._renderAll();
      this._loadPinned();
      this._recountUnread();
    },

    async _send(text) {
      text = (text || '').trim();
      let files = [];
      try { files = window.FileAttach?.getFiles?.() || []; } catch (e) { files = []; }
      if (!text && !files.length) return;
      const clientId = 'c' + Date.now() + Math.random().toString(36).slice(2, 8);
      // оптимистичный рендер (файлы-плейсхолдеры из локальных File -> object URL)
      const optimisticFiles = files.map((f, i) => {
        const isImg = (f.type || '').startsWith('image/');
        const isVid = (f.type || '').startsWith('video/') || /\.(mp4|webm|mov|m4v|ogv|avi|mkv)$/i.test(f.name || '');
        return {
          id: 'tmpf-' + clientId + '-' + i,
          file_name: f.name, mime_type: f.type || (isVid ? 'video/mp4' : 'application/octet-stream'),
          size_bytes: f.size, is_image: isImg, is_video: isVid,
          _localUrl: (isImg || isVid) ? URL.createObjectURL(f) : null,
        };
      });
      this.messages.push({
        id: 'tmp-' + clientId, _optimistic: true, client_msg_id: clientId,
        user_id: this.userId, username: this.username, message_text: text,
        is_pinned: false, edited_at: null, created_at: new Date().toISOString(),
        files: optimisticFiles,
        // прогресс загрузки: живёт на оптимистичном сообщении, переживает
        // ререндеры _renderAll и пропадает вместе с ним при эхе new_message
        _upload: files.length && window.UploadProgress
          ? window.UploadProgress.track(() => document.querySelector(`#gc-messages .gc-row[data-id="tmp-${clientId}"]`))
          : null,
      });
      const tracker = this.messages[this.messages.length - 1]._upload;
      // вложения уехали в сообщение — композер свободен сразу
      if (files.length) {
        try { window.FileAttach?.clear?.(); } catch (e) {}
        this._syncInputBtn();
      }
      this._stick = true;   // своё сообщение — всегда прокручиваем к низу
      this._unreadAnchor = false;
      this._unreadSepId = null;
      this._renderAll();
      // 1) заливаем файлы (если есть) в OBS через chats_service
      if (files.length) {
        let ok = false;
        try {
          const fd = new FormData();
          fd.append('client_msg_id', clientId);
          files.forEach(f => fd.append('files', f));
          const url = `/api/group/${ROOM_UID}/upload`;
          const res = window.UploadProgress
            ? await window.UploadProgress.send(url, fd, {
                onProgress: (p) => tracker?.progress(p),
                onSent: () => tracker?.sent(),
              })
            : await fetch(url, { method: 'POST', credentials: 'include', body: fd });
          ok = !!(res && res.ok);
          if (!ok) console.warn('[group] upload status', res && res.status);
        } catch (e) { console.warn('[group] upload error', e); }
        if (ok) tracker?.done();
        else {
          tracker?.fail('Файл не загружен');
          try { window.FileAttach?.showToast?.(files.length === 1
            ? 'Файл не загрузился, сообщение отправлено без него.'
            : 'Файлы не загрузились, сообщение отправлено без них.'); } catch (e) {}
        }
      }
      // 2) отправляем сообщение (консюмер доклеит файлы по client_msg_id)
      // повтор с тем же client_msg_id: консюмер не вставит дубль
      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          const r = await fetch(`/api/group/${ROOM_UID}/send`, {
            method: 'POST', credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message: text, client_msg_id: clientId }),
          });
          if (r.ok || r.status < 500) break;
          console.warn('[group] send status', r.status);
        } catch (e) { console.warn('[group] send error', e); }
        await new Promise(res => setTimeout(res, 1000 * 2 ** attempt));
      }
    },

    async _delete(id) {
      try {
        await fetch('/api/group/message/delete', {
          method: 'POST', credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message_id: id }),
        });
      } catch (e) { console.warn('[group] delete error', e); }
    },

    async _pin(id, isPinned) {
      try {
        await fetch('/api/group/message/pin', {
          method: 'POST', credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message_id: id, is_pinned: isPinned }),
        });
      } catch (e) { console.warn('[group] pin error', e); }
    },

    async _submitEdit(id, newText) {
      newText = (newText || '').trim();
      if (!newText) return;
      try {
        await fetch('/api/group/message/edit', {
          method: 'POST', credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message_id: id, new_text: newText }),
        });
      } catch (e) { console.warn('[group] edit error', e); }
    },

    /* ---------- edit-режим (в поле ввода) ---------- */
    _startEdit(id) {
      const msg = this.messages.find(m => m.id === id);
      if (!msg) return;
      this.editingId = id;
      const input = document.getElementById('gc-input');
      const area = document.querySelector('.gc-input-area');
      if (area) area.classList.add('gc-editing');
      this._renderEditBanner(msg);
      if (input) {
        input.innerText = msg.message_text || '';
        input.focus();
        // курсор в конец
        try {
          const r = document.createRange();
          r.selectNodeContents(input); r.collapse(false);
          const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r);
        } catch (e) {}
      }
      this._syncInputBtn();
    },

    _cancelEdit() {
      this.editingId = null;
      const input = document.getElementById('gc-input');
      const area = document.querySelector('.gc-input-area');
      if (area) area.classList.remove('gc-editing');
      const banner = document.getElementById('gc-edit-banner');
      if (banner) banner.remove();
      if (input) input.innerHTML = '';
      this._syncInputBtn();
    },

    _renderEditBanner(msg) {
      const box = document.getElementById('gc-input-box');
      if (!box) return;
      let banner = document.getElementById('gc-edit-banner');
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'gc-edit-banner';
        banner.className = 'gc-edit-banner';
        box.insertBefore(banner, box.firstChild);
      }
      const preview = (msg.message_text || '').replace(/\s+/g, ' ').slice(0, 80);
      banner.innerHTML = `
        <svg class="gc-edit-banner__ic" viewBox="0 0 24 24" fill="none" width="16" height="16">
          <path d="M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
        <div class="gc-edit-banner__body">
          <div class="gc-edit-banner__title">Редактирование</div>
          <div class="gc-edit-banner__text">${this._esc(preview)}</div>
        </div>
        <button class="gc-edit-banner__close" type="button" aria-label="Отменить">
          <svg viewBox="0 0 24 24" fill="none" width="16" height="16"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
        </button>`;
      banner.querySelector('.gc-edit-banner__close').onclick = () => this._cancelEdit();
    },

    /* ---------- рендер ---------- */
    _esc(s) {
      return (s || '').replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      }[c]));
    },

    _fmtTime(iso) {
      if (!iso) return '';
      try {
        const d = new Date(iso);
        return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
      } catch { return ''; }
    },

    _dateInfo(iso) {
      if (!iso) return null;
      try {
        const d = new Date(iso);
        if (isNaN(d.getTime())) return null;
        const y = d.getFullYear();
        const m = d.getMonth();
        const day = d.getDate();
        const key = `${y}-${String(m + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
        const months = [
          'января', 'февраля', 'марта', 'апреля', 'мая', 'июня',
          'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'
        ];
        const nowYear = new Date().getFullYear();
        const label = (y === nowYear)
          ? `${day} ${months[m]}`
          : `${day} ${months[m]} ${y}`;
        return { key, label };
      } catch {
        return null;
      }
    },

    _ensureFloatingDatePill() {
      const inner = document.querySelector('#view-group .gc-inner');
      if (!inner) return null;
      let el = inner.querySelector('#gc-floating-date');
      if (!el) {
        el = document.createElement('div');
        el.id = 'gc-floating-date';
        el.className = 'gc-date-float';
        el.setAttribute('aria-hidden', 'true');
        el.innerHTML = '<span class="gc-date-pill" id="gc-floating-date-text"></span>';
        inner.appendChild(el);
      }
      return el;
    },

    _clearMergedDateSeps(box) {
      box = box || document.getElementById('gc-messages');
      if (!box) return;
      box.querySelectorAll('.gc-date-sep.is-merged').forEach(s => s.classList.remove('is-merged'));
    },

    _syncFloatingDate(box, isScrollEvent) {
      box = box || document.getElementById('gc-messages');
      const floatEl = this._ensureFloatingDatePill();
      if (!box || !floatEl) return;
      const pillEl = floatEl.querySelector('.gc-date-pill');
      const seps = Array.from(box.querySelectorAll('.gc-date-sep'));
      if (!seps.length || !pillEl) {
        floatEl.classList.remove('is-visible');
        this._clearMergedDateSeps(box);
        return;
      }

      const boxRect = box.getBoundingClientRect();
      const scrollbarGap = Math.max(0, box.offsetWidth - box.clientWidth);
      floatEl.style.right = scrollbarGap + 'px';
      const pinBar = document.getElementById('gc-pinned');
      const topOffset = (pinBar && !pinBar.hidden)
        ? Math.max(64, Math.round((pinBar.getBoundingClientRect().bottom - boxRect.top) + 8))
        : 64;
      floatEl.style.top = topOffset + 'px';

      const pillH = pillEl.offsetHeight || 26;
      let activeIdx = -1;
      for (let i = 0; i < seps.length; i++) {
        const sepTop = seps[i].getBoundingClientRect().top - boxRect.top;
        if (sepTop <= topOffset + 4) {
          activeIdx = i;
        } else {
          break;
        }
      }

      this._clearMergedDateSeps(box);

      if (activeIdx < 0) {
        floatEl.classList.remove('is-visible');
        floatEl.style.transform = 'translate3d(0, 0, 0)';
        clearTimeout(this._dateFloatHideTimer);
        return;
      }

      const activeSep = seps[activeIdx];
      const activeSepTop = activeSep.getBoundingClientRect().top - boxRect.top;
      const nextSep = (activeIdx + 1 < seps.length) ? seps[activeIdx + 1] : null;
      const label = activeSep.getAttribute('data-date-label') || '';

      if (pillEl.textContent !== label) {
        pillEl.textContent = label;
      }

      // Если мы остановились/дошли прямо до самой статичной плашки этого дня в потоке —
      // показываем саму статичную плашку на границе, плавающая не нужна
      if (activeSepTop >= topOffset - 4) {
        floatEl.classList.remove('is-visible');
        floatEl.style.transform = 'translate3d(0, 0, 0)';
        clearTimeout(this._dateFloatHideTimer);
        return;
      }

      // Мягкое выталкивание следующей плашкой снизу при подходе к границе
      let pushY = 0;
      if (nextSep) {
        const nextTop = nextSep.getBoundingClientRect().top - boxRect.top;
        const overlap = (topOffset + pillH + 4) - nextTop;
        if (overlap > 0 && overlap < pillH + 12) {
          pushY = -Math.round(overlap);
        }
      }
      floatEl.style.transform = `translate3d(0, ${pushY}px, 0)`;

      if (isScrollEvent) {
        floatEl.classList.add('is-visible');
        if (Math.abs(activeSepTop - topOffset) < pillH) {
          activeSep.classList.add('is-merged');
        }
        clearTimeout(this._dateFloatHideTimer);
        this._dateFloatHideTimer = setTimeout(() => {
          floatEl.classList.remove('is-visible');
          this._clearMergedDateSeps(box);
        }, 1050);
      } else if (floatEl.classList.contains('is-visible')) {
        if (Math.abs(activeSepTop - topOffset) < pillH) {
          activeSep.classList.add('is-merged');
        }
      }
    },

    _renderAll(opts) {
      const box = document.getElementById('gc-messages');
      if (!box) return;
      const keepFromBottom = !!(opts && opts.keepFromBottom);
      const fromBottom = box.scrollHeight - box.scrollTop;
      // Полный ререндер через innerHTML сбрасывает scrollTop в 0 -> если
      // пользователь пролистал вверх (читает старое) и прилетело событие
      // (new_message/edit/pin/loadPinned), его кидало в начало ленты.
      // Запоминаем позицию и держим её, если пользователь НЕ у низа.
      const prevTop = box.scrollTop;
      const nearBottom = this._stick !== undefined
        ? !!this._stick
        : box.scrollHeight - box.scrollTop - box.clientHeight < GC_STICK_EDGE;
      let lastDateKey = '';
      const chunks = [];
      if (this._hasMoreHistory) {
        chunks.push(`<div class="gc-history-loader${this._loadingOlder ? ' is-loading' : ''}" aria-hidden="true"><span></span><span></span><span></span></div>`);
      }
      for (const m of this.messages) {
        const di = this._dateInfo(m.created_at);
        if (di && di.key !== lastDateKey) {
          lastDateKey = di.key;
          chunks.push(
            `<div class="gc-date-sep" data-date-key="${di.key}" data-date-label="${this._esc(di.label)}"><span class="gc-date-pill">${this._esc(di.label)}</span></div>`
          );
        }
        if (this._unreadSepId != null && Number(m.id) === Number(this._unreadSepId)) {
          chunks.push('<div class="gc-unread-sep"><span>Непрочитанные сообщения</span></div>');
        }
        chunks.push(this._msgHtml(m, di));
      }
      box.innerHTML = chunks.join('');
      this._markSeries(box);
      this._bindMsgActions(box);
      this._bindCollages(box);
      this._initCollapsibles(box);
      this._observeLazyMedia(box);
      // innerHTML снёс оверлеи загрузки — дорисовываем незавершённые
      for (const m of this.messages) {
        const ph = m._optimistic && m._upload ? m._upload.state.phase : '';
        if (ph === 'upload' || ph === 'processing' || ph === 'error') m._upload.repaint();
      }
      this._ignoreNextDateScroll = true;
      this._autoPinning = true;
      if (keepFromBottom) box.scrollTop = box.scrollHeight - fromBottom;
      else if (nearBottom) box.scrollTop = box.scrollHeight;
      else box.scrollTop = prevTop;
      this._lastScrollTop = box.scrollTop;
      this._observeRows(box);
      requestAnimationFrame(() => { this._ignoreNextDateScroll = false; this._autoPinning = false; });
      this._syncScrollArrow(box);
      this._syncFloatingDate(box, false);
    },

    // Серия — подряд идущие чужие сообщения одного автора без разделителя даты/непрочитанных
    // и с паузой не больше GC_SERIES_GAP_MS. Как в Telegram: имя у первого, аватар у последнего.
    _markSeries(box) {
      let prev = null;
      for (const el of box.children) {
        if (!el.classList.contains('gc-row')) { prev = null; continue; }
        const same = !!prev && el.dataset.mine === '0' && prev.dataset.mine === '0'
          && !!el.dataset.uid && el.dataset.uid === prev.dataset.uid
          && Math.abs(Number(el.dataset.ts) - Number(prev.dataset.ts)) <= GC_SERIES_GAP_MS;
        el.classList.toggle('gc-row--cont', same);
        el.classList.remove('gc-row--more');
        if (prev) prev.classList.toggle('gc-row--more', same);
        prev = el;
      }
    },

    _msgHtml(m) {
      const mine = String(m.user_id) === String(this.userId);
      const cls = mine ? 'gc-msg gc-msg--mine' : 'gc-msg gc-msg--other';
      const canAdmin = this.isAdmin;
      const edited = m.edited_at ? '<span class="gc-edited">изменено</span>' : '';
      const pin = m.is_pinned ? '<span class="gc-pin-flag" title="Закреплено">★</span>' : '';
      const author = mine ? '' : `<div class="gc-author">${this._esc(m.username || 'Аноним')}</div>`;
      // аватар у чужих сообщений (avatars.js): серию подряд размечает _markSeries —
      // имя только у первого (gc-row--cont прячет), аватар только у последнего (gc-row--more прячет)
      const avatar = !mine && window.Avatars ? window.Avatars.chipHtml(m.user_id, m.username || 'Аноним', 'gc-av') : '';
      const canDel = mine || canAdmin;
      const canEdit = mine && !m._optimistic;
      const canPin = canAdmin;
      const collapseBtn = `<button class="msg-collapse-toggle" type="button" aria-expanded="false" hidden>
        <span class="msg-collapse-toggle__label">Показать больше</span>
        <svg class="msg-collapse-toggle__chevron" viewBox="0 0 12 12" width="12" height="12" fill="none" aria-hidden="true">
          <path d="M3 4.5 6 7.5 9 4.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
        </svg></button>`;
      const mediaParts = this._mediaParts(m);
      const textBlock = (m.message_text && m.message_text.trim())
        ? `<div class="gc-bubble-text message-text message-text--collapsible">${this._esc(m.message_text)}</div>${collapseBtn}`
        : '';
      const mediaTop = mediaParts.collage || '';
      const audiosHtml = mediaParts.audios || '';
      const hasImages = !!mediaTop;
      const hasAudios = !!audiosHtml;
      // Как в Telegram: документы и подпись — в одном облачке; фото/видео —
      // отдельным облачком над ним (медиа и файлы не смешиваются).
      const docsInBubble = mediaParts.docs || '';
      const hasDocs = !!docsInBubble;
      const splitMedia = hasImages && hasDocs;
      const hasCaption = !!(textBlock || docsInBubble);
      const audioOnly = hasAudios && !hasImages && !hasCaption;
      const bubbleMod = audioOnly
        ? ' gc-msg--audio-only'
        : (hasImages && !splitMedia
            ? (hasCaption ? ' gc-msg--has-images gc-msg--with-caption' : ' gc-msg--has-images gc-msg--media-only')
            : (hasDocs ? ' gc-msg--files' : ''));
      const reacts = (!m._optimistic && window.GroupInteraction) ? window.GroupInteraction.chipsHtml(m) : '';
      // медиа без подписи: реакции под облаком, снаружи, как в Telegram
      const mediaOnly = hasImages && !hasCaption && !audioOnly;
      const metaHtml = `<div class="gc-meta">${mediaOnly ? '' : reacts}${pin}${edited}<span class="gc-time">${this._fmtTime(m.created_at)}</span>${window.GroupInteraction ? window.GroupInteraction.ticksHtml(m) : ''}</div>`;
      const reactsRow = mediaOnly
        ? `<div class="gc-msg__reacts ${mine ? 'gc-msg__reacts--mine' : 'gc-msg__reacts--other'}">${reacts}</div>`
        : '';
      const innerHtml = audioOnly
        ? `${audiosHtml}${metaHtml}`
        : (hasImages && !splitMedia
            ? (hasCaption
                ? `${mediaTop}<div class="gc-msg__caption">${textBlock}${metaHtml}</div>`
                : `<div class="gc-msg__media">${mediaTop}${metaHtml}</div>`)
            : `${docsInBubble}${textBlock}${metaHtml}`);
      const attachmentMeta = `<div class="gc-meta"><span class="gc-time">${this._fmtTime(m.created_at)}</span>${window.GroupInteraction ? window.GroupInteraction.ticksHtml(m) : ''}</div>`;
      const mediaBubble = splitMedia
        ? `<div class="${cls} gc-msg--has-images gc-msg--media-only gc-msg--attachment"><div class="gc-msg__media">${mediaTop}${attachmentMeta}</div></div>`
        : '';
      const topAudios = (!audioOnly && hasAudios) ? `<div class="${cls} gc-msg--audio-only gc-msg--attachment">${audiosHtml}${attachmentMeta}</div>` : '';
      return `<div class="gc-row ${mine ? 'gc-row--mine' : ''}${avatar ? ' gc-row--av' : ''}" data-id="${m.id}" data-uid="${this._esc(String(m.user_id ?? ''))}" data-ts="${new Date(m.created_at).getTime() || 0}" data-mine="${mine ? 1 : 0}" data-pinned="${m.is_pinned ? 1 : 0}" data-can-del="${canDel ? 1 : 0}" data-can-edit="${canEdit ? 1 : 0}" data-can-pin="${canPin ? 1 : 0}">
        ${avatar}${author}
        ${topAudios}
        ${mediaBubble}
        <div class="${cls}${bubbleMod}">
          ${innerHtml}
        </div>
        ${reactsRow}
      </div>`;
    },

    /* url файла: локальный object-url (оптимистичный) либо через gateway */
    _fileUrl(f, download) {
      if (f._localUrl) return f._localUrl;
      const dl = download ? '?download=1' : '';
      return `/api/group/file/${f.id}${dl}`;
    },

    _fmtSize(bytes) {
      const b = Number(bytes) || 0;
      if (b < 1024) return b + ' Б';
      if (b < 1024 * 1024) return (b / 1024).toFixed(0) + ' КБ';
      return (b / 1024 / 1024).toFixed(1).replace('.', ',') + ' МБ';
    },

    _makeFileChip(f) {
      /* Генерирует чип файла в стиле fa-chip--bot fa-chip--card с поддержкой превью.
         Возвращает outerHTML строку для вставки в gc-files контейнер. */
      const EXT_LABEL = {
        pdf:'PDF', docx:'DOC', doc:'DOC',
        xls:'XLS', xlsx:'XLS', csv:'CSV',
        ppt:'PPT', pptx:'PPT',
        png:'PNG', jpg:'JPG', jpeg:'JPG',
        gif:'GIF', webp:'WEBP', svg:'SVG',
        mp4:'MP4', mov:'MOV', avi:'AVI',
        zip:'ZIP', rar:'RAR', '7z':'7Z',
        json:'JSON', xml:'XML', html:'HTML', py:'PY',
        js:'JS', ts:'TS', css:'CSS',
      };
      const EXT_COLOR = {
        pdf:'red', doc:'blue', docx:'blue',
        xls:'green', xlsx:'green', csv:'green',
        ppt:'orange', pptx:'orange',
        png:'purple', jpg:'purple', jpeg:'purple',
        gif:'purple', webp:'purple', svg:'purple',
        mp4:'pink', mov:'pink', avi:'pink',
        zip:'gray', rar:'gray', '7z':'gray',
        json:'yellow', xml:'yellow',
        py:'teal', js:'yellow', ts:'blue', css:'purple',
      };
      
      const name = f.file_name || 'файл';
      const ext = (name.split('.').pop() || '').toLowerCase();
      const label = EXT_LABEL[ext] || ext.toUpperCase().slice(0, 4) || 'FILE';
      const color = EXT_COLOR[ext] || 'gray';
      const size = this._fmtSize(f.size_bytes);
      const url = this._fileUrl(f);
      const dlUrl = this._fileUrl(f, 1);
      const safeName = this._esc(name);
      // многоточие режет середину имени, расширение остаётся видно (как в Telegram)
      const dot = name.lastIndexOf('.');
      const nameHtml = (dot > 0 && name.length - dot <= 6)
        ? `<span class="gc-fn-base">${this._esc(name.slice(0, dot))}</span><span class="gc-fn-ext">${this._esc(name.slice(dot))}</span>`
        : `<span class="gc-fn-base">${safeName}</span>`;
      
      // Флаг для превью: добавляем data-preview если FileTiles знает как это открыть
      const FT = window.FileTiles;
      const hasPreview = FT && typeof FT.previewTypeOf === 'function' && FT.previewTypeOf(name, f.mime_type);
      const previewAttr = hasPreview ? ' data-preview="1"' : '';
      const mimeAttr = f.mime_type ? ` data-mime="${this._esc(f.mime_type)}"` : '';
      
      return `<a class="fa-chip fa-chip--${color} fa-chip--bot fa-chip--card" href="${this._esc(dlUrl)}" download="${safeName}" title="${safeName}" rel="noopener noreferrer" data-name="${safeName}" data-url="${this._esc(url)}" data-dl-url="${this._esc(dlUrl)}"${mimeAttr}${previewAttr}>
<span class="fa-chip__ty tp-ty" data-c="${color}" aria-hidden="true">${label}</span>
<span class="fa-chip__cap"><span class="fa-chip__name">${nameHtml}</span>${size ? `<span class="fa-chip__meta">${size}</span>` : ''}</span>
<span class="fa-chip__dl-icon" aria-hidden="true">
  <svg viewBox="0 0 14 14" fill="none">
    <path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path>
  </svg>
</span></a>`;
    },

    /* коллаж картинок (как в ТГ) + плитки не-картинок */
    _isVideo(f) {
      if (!f) return false;
      if (f.is_video) return true;
      const mime = String(f.mime_type || '').toLowerCase();
      if (mime.startsWith('video/')) return true;
      const ext = String(f.file_name || '').split('.').pop().toLowerCase();
      return ['mp4', 'webm', 'mov', 'm4v', 'ogv', 'avi', 'mkv'].includes(ext);
    },

    _videoMime(f) {
      const mime = String(f?.mime_type || '').toLowerCase();
      if (mime.startsWith('video/')) return mime;
      const ext = String(f?.file_name || '').split('.').pop().toLowerCase();
      if (ext === 'webm') return 'video/webm';
      if (ext === 'mov') return 'video/quicktime';
      if (ext === 'ogv' || ext === 'ogg') return 'video/ogg';
      return 'video/mp4';
    },

    _isAudio(f) {
      if (!f) return false;
      if (window.ChatAnimations && typeof window.ChatAnimations.isPlayableAudioFile === 'function') {
        return window.ChatAnimations.isPlayableAudioFile(f, f.mime_type);
      }
      return /^audio\//i.test(String(f.mime_type || '')) || /\.(mp3|mpga|wav|wave|ogg|oga|opus|m4a|aac|flac|weba|caf|aif|aiff)$/i.test(String(f.file_name || ''));
    },

    _mediaParts(m) {
      const files = Array.isArray(m.files) ? m.files : [];
      if (!files.length) return { collage: '', audios: '', docs: '' };
      
      const visuals = files.filter(f => f && (f.is_image || (!f.is_image && this._isVideo(f))));
      const audios = files.filter(f => f && !f.is_image && !this._isVideo(f) && this._isAudio(f));
      const docs = files.filter(f => f && !f.is_image && !this._isVideo(f) && !this._isAudio(f));
      
      let collage = '';
      let audiosHtml = '';
      let docsHtml = '';
      
      if (visuals.length) {
        const n = visuals.length;
        const shown = visuals.slice(0, 4);
        const layout = n === 1 ? 'one' : n === 2 ? 'two' : n === 3 ? 'three' : 'four';
        
        const tiles = shown.map((f, i) => {
          const url = this._esc(this._fileUrl(f));
          const isVid = !f.is_image && this._isVideo(f);
          const name = this._esc(f.file_name || (isVid ? 'video.mp4' : 'image'));
          const sz = Number(f.size_bytes || f.file_size || f.size) || 0;
          const more = (n > 4 && i === 3) ? `<span class="gc-collage__more">+${n - 4}</span>` : '';
          const meta = this._mediaMetaAttrs(f);
          
          if (isVid) {
            const vmime = this._esc(this._videoMime(f));
            if (n === 1) {
              // Одиночное видео рендерится сразу с контролами в размер
              const dlUrl = url + (url.indexOf('/api/group/file/') === 0 ? '?download=1' : '');
              return `<div class="gc-collage__cell gc-collage__cell--video-single" data-img-idx="0"${meta}>
                <span class="gc-collage__bg" aria-hidden="true"></span>
                <span class="gc-collage__loader" aria-hidden="true">${GroupChat._ringHtml(true)}</span>
                <video class="gc-video" data-size="${sz}" controls preload="metadata" playsinline webkit-playsinline src="${url}">
                </video>
                <a class="image-lightbox__dl fa-card-dl-btn" href="${dlUrl}" download="${name}" title="Скачать" onclick="event.stopPropagation()">
                  <svg viewBox="0 0 14 14" fill="none"><path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
                </a>
              </div>`;
            } else {
              // Видео в сетке 2x2/3x3 - просто превью (первый кадр) + кнопка Play поверх
              const dlUrl = url + (url.indexOf('/api/group/file/') === 0 ? '?download=1' : '');
              return `<div class="gc-collage__cell gc-collage__cell--video-thumb" role="button" tabindex="0" data-lb="1" data-img-idx="${i}" title="${name}"${meta}>
                <span class="gc-collage__loader" aria-hidden="true">${GroupChat._ringHtml(true)}</span>
                <video class="gc-collage__thumb-video" data-size="${sz}" data-src="${url}" preload="metadata" autoplay playsinline webkit-playsinline muted></video>
                <span class="gc-collage__play"><svg viewBox="0 0 24 24" width="28" height="28" fill="currentColor"><path d="M8 5v14l11-7z"/></svg></span>
                ${more}
              </div>`;
            }
          } else {
            const dlUrl = url + (url.indexOf('/api/group/file/') === 0 ? '?download=1' : '');
            const dlBtn = (n === 1) ? `<a class="image-lightbox__dl fa-card-dl-btn" href="${dlUrl}" download="${name}" title="Скачать" onclick="event.stopPropagation()">
              <svg viewBox="0 0 14 14" fill="none"><path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
            </a>` : '';
            return `<div class="gc-collage__cell" role="button" tabindex="0" data-lb="1" data-img-idx="${i}"${meta}>
              <span class="gc-collage__bg" data-bg="${url}" aria-hidden="true"></span>
              <span class="gc-collage__loader" aria-hidden="true">${GroupChat._ringHtml(false)}</span>
              <img data-ring-src="${url}" data-size="${sz}" alt="${name}" decoding="async">${more}
              ${dlBtn}
            </div>`;
          }
        }).join('');
        
        // Массивы для лайтбокса
        const items = visuals.map(f => {
          return {
            url: this._fileUrl(f),
            name: f.file_name || (f.is_image ? 'image' : 'video'),
            isVideo: (!f.is_image && this._isVideo(f)),
            mime: this._videoMime(f),
            size: Number(f.size_bytes || f.file_size || f.size) || 0
          };
        });
        
        const itemsJson = this._esc(JSON.stringify(items));
        collage = `<div class="gc-collage gc-collage--${layout}" data-items="${itemsJson}">${tiles}</div>`;
      }
      
      if (audios.length && window.ChatAnimations && typeof window.ChatAnimations.renderAudioChipHtml === 'function') {
        audiosHtml = '<div class="gc-audios">' + audios.map(f => window.ChatAnimations.renderAudioChipHtml({
          name: f.file_name || 'audio',
          url: this._fileUrl(f),
          dlUrl: this._fileUrl(f, 1),
        })).join('') + '</div>';
      }

      if (docs.length) {
        docsHtml = '<div class="gc-files">' + docs.map(f => this._makeFileChip(f)).join('') + '</div>';
      }
      return { collage, audios: audiosHtml, docs: docsHtml };
    },

    _mediaHtml(m) {
      const p = this._mediaParts(m);
      return (p.audios || '') + p.collage + p.docs;
    },

    /* лайтбокс со стрелками (стиль image-lightbox основного чата) */
    _openLightbox(items, startIdx) {
      document.getElementById('image-lightbox')?.remove();
      let idx = startIdx || 0;
      const overlay = document.createElement('div');
      overlay.id = 'image-lightbox';
      overlay.className = 'image-lightbox gc-lightbox';
      overlay.innerHTML = `
        <div class="image-lightbox__box">
          <div class="image-lightbox__bar">
            <span class="image-lightbox__name"></span>
            <span class="gc-lb__counter"></span>
            <a class="image-lightbox__dl" href="" download title="Скачать">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none"><path d="M12 3v12m0 0 4-4m-4 4-4-4M5 21h14" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
            </a>
            <button class="image-lightbox__close" type="button" title="Закрыть" aria-label="Закрыть">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
            </button>
          </div>
          <div class="image-lightbox__media-container"></div>
          <button class="gc-lb__nav gc-lb__nav--prev" type="button" aria-label="Назад" ${items.length < 2 ? 'hidden' : ''}>
            <svg viewBox="0 0 24 24" width="26" height="26" fill="none"><path d="M15 5l-7 7 7 7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
          <button class="gc-lb__nav gc-lb__nav--next" type="button" aria-label="Вперёд" ${items.length < 2 ? 'hidden' : ''}>
            <svg viewBox="0 0 24 24" width="26" height="26" fill="none"><path d="M9 5l7 7-7 7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
        </div>`;
      document.body.appendChild(overlay);
      const container = overlay.querySelector('.image-lightbox__media-container');
      const nameEl = overlay.querySelector('.image-lightbox__name');
      const cntEl = overlay.querySelector('.gc-lb__counter');
      const dlEl = overlay.querySelector('.image-lightbox__dl');
      

      let scale = 1, panX = 0, panY = 0;
      let currentMedia = null;
      let renderSeq = 0;
      
      const applyTransform = () => {
        if (!currentMedia || currentMedia.tagName === 'VIDEO') return;
        currentMedia.style.transform = `translate3d(${panX}px, ${panY}px, 0) scale(${scale})`;
      };
      const resetZoom = () => { scale = 1; panX = 0; panY = 0; applyTransform(); };

      const show = () => {
        const it = items[idx];
        nameEl.textContent = it.name || '';
        
        const hasMultiple = items.length > 1;
        cntEl.textContent = hasMultiple ? `${idx + 1}/${items.length}` : '';
        if (prevBtn) { prevBtn.hidden = !hasMultiple; prevBtn.style.display = hasMultiple ? '' : 'none'; }
        if (nextBtn) { nextBtn.hidden = !hasMultiple; nextBtn.style.display = hasMultiple ? '' : 'none'; }
        
        dlEl.href = it.url + (it.url.indexOf('/api/group/file/') === 0 ? '?download=1' : '');
        dlEl.setAttribute('download', it.name || 'file');
        
        container.innerHTML = '';
        resetZoom();

        // Лоадер «Кольцо»: is-loading → is-ready / is-error; события старого медиа игнорируются
        const token = ++renderSeq;
        container.classList.remove('is-ready', 'is-error');
        container.classList.add('is-loading');
        const loader = document.createElement('div');
        loader.className = 'image-lightbox__loader';
        loader.innerHTML = GroupChat._ringHtml(!!it.isVideo) + '<span class="image-lightbox__loader-text">Не удалось загрузить</span>';
        container.appendChild(loader);
        const markReady = () => {
          if (token !== renderSeq) return;
          container.classList.remove('is-loading', 'is-error');
          container.classList.add('is-ready');
        };
        const markError = () => {
          if (token !== renderSeq) return;
          container.classList.remove('is-loading', 'is-ready');
          container.classList.add('is-error');
        };
        
        if (it.isVideo) {
          const vid = document.createElement('video');
          vid.className = 'image-lightbox__video';
          vid.controls = true;
          vid.autoplay = true;
          vid.playsInline = true;
          vid.addEventListener('loadedmetadata', markReady, { once: true });
          vid.addEventListener('loadeddata', markReady, { once: true });
          vid.addEventListener('error', markError, { once: true });
          vid.src = it.url;
          container.appendChild(vid);
          if (window.MediaRing) window.MediaRing.bindVideo(vid, loader, it.size);
          currentMedia = vid;
        } else {
          const img = document.createElement('img');
          img.className = 'image-lightbox__img';
          img.addEventListener('load', markReady, { once: true });
          img.addEventListener('error', markError, { once: true });
          container.appendChild(img);
          if (window.MediaRing) window.MediaRing.loadImage(img, it.url, loader, { total: it.size, lazy: false });
          else img.src = it.url;
          currentMedia = img;
          if (img.complete && img.naturalWidth > 0) markReady();
          
          let dragging = false, lastX, lastY;
          let touchStartDist = 0, touchStartScale = 1;
          let lastTap = 0;
          
          const clampPan = () => {
              if (scale <= 1) { panX = 0; panY = 0; return; }
              const rect = img.getBoundingClientRect();
              const boxRect = container.getBoundingClientRect();
              const maxPx = Math.max(0, (rect.width - boxRect.width) / 2);
              const maxPy = Math.max(0, (rect.height - boxRect.height) / 2);
              panX = Math.max(-maxPx, Math.min(maxPx, panX));
              panY = Math.max(-maxPy, Math.min(maxPy, panY));
          };
          
          img.addEventListener('wheel', (e) => {
            e.preventDefault();
            const step = e.deltaY < 0 ? 1.15 : (1 / 1.15);
            scale = Math.min(6, Math.max(1, scale * step));
            if (scale === 1) { panX = 0; panY = 0; } else clampPan();
            applyTransform();
          }, { passive: false });
          
          img.addEventListener('dblclick', (e) => {
                    e.stopPropagation();
                    if (scale > 1.05) resetZoom();
                    else { scale = 2.25; applyTransform(); }
                });
                img.addEventListener('mousedown', (e) => {
            if (scale <= 1) return;
            e.preventDefault(); dragging = true; lastX = e.clientX; lastY = e.clientY;
            img.style.cursor = 'grabbing';
            img.style.transition = 'none';
          });
          window.addEventListener('mousemove', (e) => {
            if (!dragging) return;
            panX += e.clientX - lastX; panY += e.clientY - lastY;
            lastX = e.clientX; lastY = e.clientY;
            clampPan(); applyTransform();
          });
          window.addEventListener('mouseup', () => {
            if (dragging) { dragging = false; img.style.cursor = scale > 1 ? 'grab' : 'zoom-in'; img.style.transition = 'transform 0.08s ease-out'; }
          });
          
          img.addEventListener('touchstart', (e) => {
              if (e.touches.length === 1) {
                  lastX = e.touches[0].clientX; lastY = e.touches[0].clientY;
                  img.style.transition = 'none';
              } else if (e.touches.length === 2) {
                  const dx = e.touches[0].clientX - e.touches[1].clientX;
                  const dy = e.touches[0].clientY - e.touches[1].clientY;
                  touchStartDist = Math.sqrt(dx*dx + dy*dy);
                  touchStartScale = scale;
                  img.style.transition = 'none';
              }
          }, { passive: false });

          img.addEventListener('touchmove', (e) => {
              if (e.touches.length === 1 && scale > 1.01) {
                  e.preventDefault();
                  panX += e.touches[0].clientX - lastX; panY += e.touches[0].clientY - lastY;
                  lastX = e.touches[0].clientX; lastY = e.touches[0].clientY;
                  clampPan(); applyTransform();
              } else if (e.touches.length === 2) {
                  e.preventDefault();
                  const dx = e.touches[0].clientX - e.touches[1].clientX;
                  const dy = e.touches[0].clientY - e.touches[1].clientY;
                  const dist = Math.sqrt(dx*dx + dy*dy);
                  scale = Math.min(6, Math.max(1, touchStartScale * (dist / touchStartDist)));
                  if (scale <= 1) { panX = 0; panY = 0; }
                  applyTransform();
              }
          }, { passive: false });

          img.addEventListener('touchend', (e) => {
              img.style.transition = 'transform 0.08s ease-out';
              if (e.touches.length === 0) {
                  const now = Date.now();
                  if (now - lastTap < 300) {
                      if (scale > 1.05) resetZoom(); else { scale = 2.5; applyTransform(); }
                      lastTap = 0;
                  } else lastTap = now;
              }
          });
          
          let swipeStartX = 0, swipeStartY = 0;
          overlay.addEventListener('touchstart', (e) => {
              if (e.touches.length === 1 && scale <= 1.01) { swipeStartX = e.touches[0].clientX; swipeStartY = e.touches[0].clientY; }
          }, { passive: true });
          overlay.addEventListener('touchend', (e) => {
              if (e.touches.length === 0 && e.changedTouches.length === 1 && scale <= 1.01 && hasMultiple && swipeStartX > 0) {
                  const dx = e.changedTouches[0].clientX - swipeStartX;
                  const dy = e.changedTouches[0].clientY - swipeStartY;
                  if (Math.abs(dx) > 55 && Math.abs(dx) > Math.abs(dy) * 1.5) nav(dx > 0 ? -1 : 1);
                  swipeStartX = 0;
              }
          });
        }
      };
      
      const prevBtn = overlay.querySelector('.gc-lb__nav--prev');
      const nextBtn = overlay.querySelector('.gc-lb__nav--next');
      const nav = (dir) => {
        idx = (idx + dir + items.length) % items.length;
        show();
      };
      if (prevBtn) prevBtn.onclick = (e) => { e.stopPropagation(); nav(-1); };
      if (nextBtn) nextBtn.onclick = (e) => { e.stopPropagation(); nav(1); };



      const close = () => {
        document.removeEventListener('keydown', onKey);
        overlay.remove();
      };
      overlay.querySelector('.image-lightbox__close').onclick = close;
      overlay.addEventListener('click', (e) => {
        if (e.target === overlay || e.target.classList.contains('image-lightbox__box') || e.target.classList.contains('image-lightbox__media-container')) {
          close();
        }
      });
      const onKey = (e) => {
        if (e.key === 'Escape') close();
        else if (e.key === 'ArrowLeft' && scale <= 1) nav(-1);
        else if (e.key === 'ArrowRight' && scale <= 1) nav(1);
      };
      document.addEventListener('keydown', onKey);
      show();
      requestAnimationFrame(() => overlay.classList.add('image-lightbox--shown'));
    },

    /* клики по плиткам коллажа -> лайтбокс со стрелками
       + анимация загрузки: ставим is-loaded на ячейку, когда img готов
       (шиммер гаснет, картинка проявляется через opacity-transition) */
    _bindCollages(root) {
      const scope = root || document;
      if (window.ChatAnimations && typeof window.ChatAnimations.bindAudioChips === 'function') {
        window.ChatAnimations.bindAudioChips(scope);
      }
      scope.querySelectorAll('.gc-collage').forEach((col) => {
        const itemsAttr = col.getAttribute('data-items');
        if (!itemsAttr) return;
        const items = JSON.parse(itemsAttr);
        const isOne = col.classList.contains('gc-collage--one');
        col.querySelectorAll('.gc-collage__cell').forEach((cell) => {
          const th = cell.getAttribute('data-th');
          if (th && window.MediaRing) window.MediaRing.placeholder(cell.querySelector('.gc-collage__loader'), th);
          if (isOne) this._presizeCell(cell, cell.classList.contains('gc-collage__cell--video-single') ? 180 : 110);
        });
        
        col.querySelectorAll('[data-lb]').forEach((cell) => {
          cell.onclick = (e) => {
            if (e.target.closest('a')) return;
            const idx = parseInt(cell.getAttribute('data-img-idx') || '0', 10) || 0;
            this._openLightbox(items, idx);
          };
          
          const img = cell.querySelector('img');
          const vidThumb = cell.querySelector('.gc-collage__thumb-video');
          
          if (img) {
            const done = () => {
              cell.classList.add('is-loaded');
              if (isOne && img.naturalWidth > 0 && img.naturalHeight > 0) {
                const MAX_W = 420; const MAX_H = 420; const MIN_W = 300; const MIN_H = 110;
                const r = img.naturalWidth / img.naturalHeight;
                let w = MAX_W, h = Math.round(MAX_W / r);
                if (r < MAX_W / MAX_H) { h = MAX_H; w = Math.round(MAX_H * r); }
                const boxW = Math.min(MAX_W, Math.max(MIN_W, w));
                const boxH = Math.min(MAX_H, Math.max(MIN_H, h));
                const msgEl = cell.closest('.gc-msg--has-images');
                if (msgEl) msgEl.style.setProperty('--gc-media-w', boxW + 'px');
                cell.style.setProperty('--gc-cell-ar', `${boxW} / ${boxH}`);
                if (boxW > w + 2 || boxH > h + 2) cell.classList.add('gc-collage__cell--glass');
              }
            };
            if (img.complete && img.naturalWidth > 0) done();
            else { img.addEventListener('load', done, { once: true }); img.addEventListener('error', done, { once: true }); }
            // загрузка с прогрессом на кольце (src задаётся только здесь)
            const rsrc = img.getAttribute('data-ring-src');
            if (rsrc) {
              img.removeAttribute('data-ring-src');
              const ldr = cell.querySelector('.gc-collage__loader');
              if (window.MediaRing) window.MediaRing.loadImage(img, rsrc, ldr, { total: img.getAttribute('data-size'), lazy: true });
              else img.src = rsrc;
            }
          } else if (vidThumb) {
            if (window.MediaRing) window.MediaRing.bindVideo(vidThumb, cell.querySelector('.gc-collage__loader'), vidThumb.getAttribute('data-size'));
            vidThumb.muted = true;
            vidThumb.defaultMuted = true;
            vidThumb.autoplay = true;
            vidThumb.playsInline = true;
            const restartPreview = () => {
              try { vidThumb.currentTime = 0; } catch (_) {}
              const pr = vidThumb.play();
              if (pr && typeof pr.catch === 'function') pr.catch(() => {});
            };
            vidThumb.addEventListener('timeupdate', () => {
              if (vidThumb.currentTime >= 5) restartPreview();
            });
            vidThumb.addEventListener('ended', restartPreview);
            const doneVid = () => {
              cell.classList.add('is-loaded');
              if (vidThumb.paused) {
                const pr = vidThumb.play();
                if (pr && typeof pr.catch === 'function') pr.catch(() => {});
              }
            };
            if (vidThumb.readyState >= 2) doneVid();
            else vidThumb.addEventListener('loadeddata', doneVid, { once: true });
          }
        });
        
        // Для одиночного видео прямо в чате
        col.querySelectorAll('.gc-collage__cell--video-single .gc-video').forEach(vid => {
          const wrap = vid.closest('.gc-collage__cell--video-single');
          if (window.MediaRing && wrap) window.MediaRing.bindVideo(vid, wrap.querySelector('.gc-collage__loader'), vid.getAttribute('data-size'));
          // кольцо гаснет по первому кадру, размеры ячейки — по метаданным
          const markLoaded = () => wrap.classList.add('is-loaded');
          if (vid.readyState >= 2) markLoaded();
          else {
            vid.addEventListener('loadeddata', markLoaded, { once: true });
            vid.addEventListener('error', markLoaded, { once: true });
            vid.addEventListener('loadedmetadata', () => setTimeout(markLoaded, 4000), { once: true });
          }
          const doneVid = () => {
            const vw = vid.videoWidth || 0, vh = vid.videoHeight || 0;
            if (vw > 0 && vh > 0) {
              const MAX_W = 420; const MAX_H = 420; const MIN_W = 300; const MIN_H = 180;
              const r = vw / vh;
              let w = MAX_W, h = Math.round(MAX_W / r);
              if (r < MAX_W / MAX_H) { h = MAX_H; w = Math.round(MAX_H * r); }
              const boxW = Math.min(MAX_W, Math.max(MIN_W, w));
              const boxH = Math.min(MAX_H, Math.max(MIN_H, h));
              const msgEl = wrap.closest('.gc-msg--has-images');
              if (msgEl) msgEl.style.setProperty('--gc-media-w', boxW + 'px');
              wrap.style.setProperty('--gc-cell-ar', `${boxW} / ${boxH}`);
              if (boxW > w + 2 || boxH > h + 2) wrap.classList.add('gc-collage__cell--glass');
            }
          };
          if (vid.readyState >= 1 && vid.videoWidth > 0) doneVid();
          else vid.addEventListener('loadedmetadata', doneVid, { once: true });
        });
      });
    },

    /* коллапс длинных сообщений — та же механика, что в основном чате */
    _initCollapsibles(root) {
      const scope = root || document;
      scope.querySelectorAll('.gc-msg .message-text--collapsible').forEach((el) => {
        el.style.maxHeight = COLLAPSE_MAX + 'px';
        const toggle = el.parentElement
          ? el.parentElement.querySelector('.msg-collapse-toggle')
          : null;
        const overflow = el.scrollHeight - el.clientHeight > 4;
        if (overflow) {
          if (toggle) {
            toggle.hidden = false;
            toggle.onclick = () => this._toggleCollapse(toggle);
          }
        } else {
          el.classList.remove('message-text--collapsible');
          el.style.maxHeight = '';
          if (toggle) toggle.remove();
        }
      });
    },

    _toggleCollapse(btn) {
      const wrap = btn.closest('.gc-msg') || btn.parentElement;
      const text = wrap ? wrap.querySelector('.message-text--collapsible') : null;
      if (!text) return;
      const expanded = text.classList.toggle('is-expanded');
      text.style.maxHeight = expanded ? 'none' : COLLAPSE_MAX + 'px';
      btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
      const label = btn.querySelector('.msg-collapse-toggle__label');
      if (label) label.textContent = expanded ? 'Свернуть' : 'Показать больше';
    },

    /* ---------- закреплённые (карусель как в Telegram) ---------- */
    _renderPinned() {
      const bar = document.getElementById('gc-pinned');
      if (!bar) return;
      const gcBox = document.getElementById('gc-messages');
      if (!this.pinned.length) {
        bar.hidden = true; bar.innerHTML = '';
        if (gcBox) gcBox.classList.remove('gc-has-pinned');
        return;
      }
      if (this.pinnedCursor < 0 || this.pinnedCursor >= this.pinned.length) this.pinnedCursor = Math.max(0, this.pinned.length - 1);
      const m = this.pinned[this.pinnedCursor];
      const canAdmin = this.isAdmin;
      const idx = this.pinnedCursor + 1;
      const total = this.pinned.length;
      const counter = total > 1 ? `<span class="gc-pinned-counter">${idx}/${total}</span>` : '';
      const text = (m.message_text || '').replace(/\s+/g, ' ');
      const unpinBtn = canAdmin
        ? `<button class="gc-pinned-unpin" type="button" title="Открепить" aria-label="Открепить">
             <svg viewBox="0 0 24 24" fill="none" width="16" height="16"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
           </button>` : '';
      bar.hidden = false;
      if (gcBox) gcBox.classList.add('gc-has-pinned');
      bar.innerHTML = `
        <div class="gc-pinned-bar" data-mid="${m.id}">
          <span class="gc-pinned-ic">
            <svg viewBox="0 0 24 24" fill="none" width="16" height="16"><path d="M9 4v6l-2 3v2h10v-2l-2-3V4M12 17v3" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </span>
          ${counter}
          <div class="gc-pinned-body">
            <div class="gc-pinned-title">Закреплённое сообщение</div>
            <div class="gc-pinned-text">${this._esc(text)}</div>
          </div>
          ${unpinBtn}
        </div>`;
    },

    _ensureScrollArrowBtn() {
      const inputArea = document.querySelector('#view-group .gc-input-area');
      if (!inputArea) return null;
      let btn = inputArea.querySelector('#gc-scroll-to-bottom-btn');
      if (!btn) {
        btn = document.createElement('button');
        btn.id = 'gc-scroll-to-bottom-btn';
        btn.type = 'button';
        btn.className = 'chat-send-btn active scroll-to-bottom';
        btn.setAttribute('aria-label', 'Прокрутить вниз');
        btn.innerHTML = `
          <svg viewBox="0 0 24 24" fill="none">
            <path d="M12 5v14M18 13l-6 6-6-6"
                  stroke="currentColor" stroke-width="2"
                  stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
          <span class="gc-arrow-count" hidden></span>`;
        btn.addEventListener('click', () => {
          const box = document.getElementById('gc-messages');
          if (box) {
            this._unreadAnchor = false;
            this._stick = true;
            box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' });
          }
          btn.classList.remove('visible');
        });
        inputArea.insertBefore(btn, inputArea.firstChild);
      }
      return btn;
    },

    _syncScrollArrow(box) {
      box = box || document.getElementById('gc-messages');
      const btn = this._ensureScrollArrowBtn();
      if (!btn) return;
      const arrowCnt = btn.querySelector('.gc-arrow-count');
      if (arrowCnt) {
        const n = this._unreadCount || 0;
        arrowCnt.hidden = n <= 0;
        arrowCnt.textContent = n > 0 ? (n > 99 ? '99+' : String(n)) : '';
      }
      if (!box) {
        btn.classList.remove('visible');
        return;
      }
      const distFromBottom = box.scrollHeight - box.scrollTop - box.clientHeight;
      // с непрочитанными ниже кадра кнопка нужна и на небольшом расстоянии
      if (distFromBottom > 500 || (this._unreadCount > 0 && distFromBottom > GC_STICK_EDGE)) {
        btn.classList.add('visible');
      } else {
        btn.classList.remove('visible');
      }
    },

    _computePinTargetTop(box, row) {
      const boxRect = box.getBoundingClientRect();
      const rowRect = row.getBoundingClientRect();
      const pinBar = document.getElementById('gc-pinned');
      const topInset = (pinBar && !pinBar.hidden)
        ? Math.max(84, (pinBar.getBoundingClientRect().bottom - boxRect.top) + 12)
        : 24;
      const availH = Math.max(100, box.clientHeight - topInset);
      const rowTopInScroll = (rowRect.top - boxRect.top) + box.scrollTop;
      const desired = rowTopInScroll - topInset - Math.max(0, (availH - rowRect.height) / 2);
      const maxScroll = Math.max(0, box.scrollHeight - box.clientHeight);
      return Math.max(0, Math.min(maxScroll, Math.round(desired)));
    },

    _syncPinnedByScroll(box) {
      box = box || document.getElementById('gc-messages');
      if (!box || !this.pinned || this.pinned.length <= 1) return;
      const distFromBottom = box.scrollHeight - box.scrollTop - box.clientHeight;
      if (distFromBottom < 36) {
        const lastIdx = this.pinned.length - 1;
        if (this.pinnedCursor !== lastIdx) {
          this.pinnedCursor = lastIdx;
          this._renderPinned();
        }
        return;
      }
      const boxRect = box.getBoundingClientRect();
      const pinBar = document.getElementById('gc-pinned');
      const topInset = (pinBar && !pinBar.hidden)
        ? Math.max(84, (pinBar.getBoundingClientRect().bottom - boxRect.top) + 12)
        : 24;
      const availH = Math.max(100, box.clientHeight - topInset);
      const probeY = box.scrollTop + topInset + availH * 0.56;

      let matchedIdx = 0;
      for (let i = 0; i < this.pinned.length; i++) {
        const p = this.pinned[i];
        const row = box.querySelector(`.gc-row[data-id="${p.id}"]`);
        if (!row) continue;
        const rowTop = (row.getBoundingClientRect().top - boxRect.top) + box.scrollTop;
        if (rowTop <= probeY) {
          matchedIdx = i;
        }
      }
      if (matchedIdx !== this.pinnedCursor) {
        this.pinnedCursor = matchedIdx;
        this._renderPinned();
      }
    },

    _cancelPinScrollAnim() {
      if (this._pinScrollRaf) {
        cancelAnimationFrame(this._pinScrollRaf);
        this._pinScrollRaf = null;
      }
      clearTimeout(this._programmaticPinScrollTimer);
      this._programmaticPinScroll = false;
    },

    _bindPinnedBar() {
      this._pinnedTouchedAfterJump = true;
      this._hasEverJumpedPin = false;
      this._lastPinJumpTarget = null;
      const box = document.getElementById('gc-messages');
      if (box && !box._gcPinScrollBound) {
        box._gcPinScrollBound = true;
        const onUserInteract = () => {
          if (this._programmaticPinScroll) {
            this._cancelPinScrollAnim();
          }
          this._userScrollActive = true;
        };
        const onScroll = () => {
          this._syncScrollArrow(box);
          this._syncFloatingDate(box, !this._ignoreNextDateScroll);
          if (this._programmaticPinScroll) return;
          if (this._lastPinJumpTarget != null && Math.abs(box.scrollTop - this._lastPinJumpTarget) < 14) {
            return;
          }
          this._pinnedTouchedAfterJump = true;
          this._lastPinJumpTarget = null;
          this._syncPinnedByScroll(box);
        };
        box.addEventListener('wheel', onUserInteract, { passive: true });
        box.addEventListener('touchmove', onUserInteract, { passive: true });
        box.addEventListener('pointerdown', onUserInteract, { passive: true });
        box.addEventListener('scroll', onScroll, { passive: true });
      }
      const bar = document.getElementById('gc-pinned');
      if (!bar || bar._gcPinClickBound) return;
      bar._gcPinClickBound = true;
      bar.addEventListener('click', (e) => {
        const unpin = e.target.closest('.gc-pinned-unpin');
        if (unpin) {
          e.stopPropagation();
          const m = this.pinned[this.pinnedCursor];
          if (m) this._pin(m.id, false);
          return;
        }
        const barEl = e.target.closest('.gc-pinned-bar');
        if (!barEl || !this.pinned.length) return;
        const msgBox = document.getElementById('gc-messages');
        const curMsg = this.pinned[this.pinnedCursor];
        const curRow = (msgBox && curMsg) ? msgBox.querySelector(`.gc-row[data-id="${curMsg.id}"]`) : null;
        const alreadyCentered = (this._hasEverJumpedPin && msgBox && curRow)
          ? Math.abs(msgBox.scrollTop - this._computePinTargetTop(msgBox, curRow)) <= 20
          : false;

        if (this._hasEverJumpedPin && (!this._pinnedTouchedAfterJump || alreadyCentered) && this.pinned.length > 1) {
          this.pinnedCursor = (this.pinnedCursor - 1 + this.pinned.length) % this.pinned.length;
        }
        this._hasEverJumpedPin = true;
        this._pinnedTouchedAfterJump = false;
        this._userScrollActive = false;
        const m = this.pinned[this.pinnedCursor];
        this._renderPinned();
        if (m) this._scrollToMessage(m.id);
      });
    },

    _flashBubble(row) {
      if (!row) return;
      const bubble = row.querySelector('.gc-msg');
      if (!bubble) return;
      if (bubble._gcFlashTimer) clearTimeout(bubble._gcFlashTimer);
      bubble.classList.remove('gc-msg--flash');
      void bubble.offsetWidth;
      bubble.classList.add('gc-msg--flash');
      bubble._gcFlashTimer = setTimeout(() => {
        bubble.classList.remove('gc-msg--flash');
      }, 1850);
    },

    async _scrollToMessage(id) {
      const box = document.getElementById('gc-messages');
      if (!box) return;
      let row = box.querySelector(`.gc-row[data-id="${id}"]`);
      // Закреп старше загруженной истории: догружаем страницы, пока не найдём.
      for (let i = 0; !row && this._hasMoreHistory && i < 50; i++) {
        if (!(await this._loadOlder())) break;
        row = box.querySelector(`.gc-row[data-id="${id}"]`);
      }
      if (!row) return;

      this._cancelPinScrollAnim();
      const startTop = box.scrollTop;
      const initialTarget = this._computePinTargetTop(box, row);
      const dist = Math.abs(startTop - initialTarget);

      this._stick = false;   // переход к закрепу — не тянем обратно вниз
      this._unreadAnchor = false;
      this._programmaticPinScroll = true;
      this._lastPinJumpTarget = initialTarget;

      if (dist <= 4) {
        box.scrollTop = initialTarget;
        this._lastPinJumpTarget = box.scrollTop;
        this._flashBubble(row);
        this._syncScrollArrow(box);
        this._programmaticPinScrollTimer = setTimeout(() => {
          this._programmaticPinScroll = false;
        }, 60);
        return;
      }

      const duration = Math.min(420, Math.max(180, Math.round(dist * 0.22)));
      const t0 = performance.now();

      const step = (now) => {
        const p = Math.min(1, (now - t0) / duration);
        const ease = 1 - Math.pow(1 - p, 3);
        const currentTarget = this._computePinTargetTop(box, row);
        box.scrollTop = Math.round(startTop + (currentTarget - startTop) * ease);
        this._syncScrollArrow(box);

        if (p < 1) {
          this._pinScrollRaf = requestAnimationFrame(step);
        } else {
          this._pinScrollRaf = null;
          const finalTarget = this._computePinTargetTop(box, row);
          box.scrollTop = finalTarget;
          this._lastPinJumpTarget = box.scrollTop;
          this._flashBubble(row);
          this._syncScrollArrow(box);
          this._programmaticPinScrollTimer = setTimeout(() => {
            this._programmaticPinScroll = false;
          }, 80);
        }
      };

      this._pinScrollRaf = requestAnimationFrame(step);
    },

    _bindMsgActions(box) {
      box.querySelectorAll('.gc-row').forEach(row => {
        row.querySelectorAll('.gc-msg, .gc-audios').forEach(el => {
          el.oncontextmenu = (e) => {
            e.preventDefault();
            this._showCtxMenu(e, row);
          };
        });
      });
      this._bindFileChips(box);
      window.GroupInteraction?.bindChips(box);
      window.GroupInteraction?.observe(box);
    },

    _bindFileChips(box) {
      /* Обработчик клика для превью файлов в группом чате.
         Если файл имеет data-preview="1", открываем его в панели превью вместо скачивания. */
      const FT = window.FileTiles;
      if (!FT || typeof FT.openFilePreview !== 'function') return;
      
      box.querySelectorAll('.fa-chip.fa-chip--card[data-preview="1"]').forEach(chip => {
        chip.addEventListener('click', (e) => {
          if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
          if (e.target.closest('.fa-chip__dl-icon')) return;
          e.preventDefault();
          FT.openFilePreview(chip);
        });
      });
    },

    _closeCtxMenu() {
      const ex = document.getElementById('gc-ctx-menu');
      if (ex) ex.remove();
      document.removeEventListener('click', this._ctxCloseHandler, true);
      document.removeEventListener('contextmenu', this._ctxCloseHandler, true);
    },

    _showCtxMenu(e, row) {
      this._closeCtxMenu();
      const GI = window.GroupInteraction;
      if (!GI) return;
      const rawId = row.dataset.id;
      const id = Number(rawId);
      const pinned = row.dataset.pinned === '1';
      const message = this.messages.find(m => String(m.id) === rawId);
      const menu = GI.openMenu(e, {
        id, message, pinned,
        canDel: row.dataset.canDel === '1',
        canEdit: row.dataset.canEdit === '1',
        canPin: row.dataset.canPin === '1',
        onAction: (act) => {
          if (act === 'del') this._delete(id);
          else if (act === 'pin') this._pin(id, !pinned);
          else if (act === 'edit') this._startEdit(id);
        },
        onClose: () => this._closeCtxMenu(),
      });
      if (!menu) return;
      this._ctxCloseHandler = (ev) => {
        if (!menu.isConnected || !menu.contains(ev.target)) this._closeCtxMenu();
      };
      setTimeout(() => {
        document.addEventListener('click', this._ctxCloseHandler, true);
        document.addEventListener('contextmenu', this._ctxCloseHandler, true);
      }, 0);
    },

    _hasPendingFiles() {
      try {
        const arr = window.FileAttach?.getFiles?.() || [];
        return Array.isArray(arr) && arr.length > 0;
      } catch (e) { return false; }
    },

    _initFileAttach() {
      // Инициализируем модуль вложений для поля общего чата (main).
      // FileAttach ищет .chat-input-box как input-box и #gc-attach-btn как кнопку.
      const attachBtn = document.getElementById('gc-attach-btn');
      const wrapper = document.querySelector('.gc-input-area');
      if (attachBtn && wrapper) {
        try { window.FileAttach?.init(attachBtn, wrapper, 'g:' + ROOM_UID); } catch (e) { /* noop */ }
      }
    },

    _syncInputBtn() {
      const input = document.getElementById('gc-input');
      const sendBtn = document.getElementById('gc-send-btn');
      if (!sendBtn) return;
      const hasText = !!(input && input.innerText.trim().length);
      const hasFiles = this._hasPendingFiles();
      const canSend = hasText || hasFiles;
      sendBtn.disabled = !canSend;
      sendBtn.classList.toggle('active', canSend);
    },

    _bindInput() {
      const input = document.getElementById('gc-input');
      const sendBtn = document.getElementById('gc-send-btn');
      const syncBtn = () => this._syncInputBtn();
      const doSend = async () => {
        if (!input) return;
        const text = input.innerText.trim();
        // режим редактирования: сохраняем правку
        if (this.editingId != null) {
          if (!text) return;
          const id = this.editingId;
          this._cancelEdit();
          await this._submitEdit(id, text);
          return;
        }
        const hasFiles = this._hasPendingFiles();
        if (!text && !hasFiles) return;
        input.innerHTML = '';
        syncBtn();
        // композер (текст и вложения) _send чистит сам до начала загрузки;
        // повторный clear() здесь стёр бы файлы, прикреплённые во время загрузки
        await this._send(text || '');
        syncBtn();
      };
      sendBtn?.addEventListener('click', doSend);
      input?.addEventListener('input', syncBtn);
      input?.addEventListener('keyup', syncBtn);
      // paste: не пускаем HTML/картинки внутрь contenteditable.
      // Картинки/файлы -> FileAttach (чипы), текст -> plain insert.
      input?.addEventListener('paste', (e) => {
        const cd = e.clipboardData || window.clipboardData;
        if (!cd) { setTimeout(syncBtn, 0); return; }
        const hasFile = Array.from(cd.items || []).some(i => i.kind === 'file');
        const text = cd.getData('text/plain') || cd.getData('text') || '';
        // всегда блокируем дефолтную вставку (иначе браузер кладёт <img>/<div style>)
        e.preventDefault();
        // файлы/картинки подхватит FileAttach своим paste-хендлером (стек),
        // здесь в поле ничего не вставляем
        if (!hasFile && text) {
          document.execCommand('insertText', false, text);
        }
        setTimeout(syncBtn, 0);
      });
      input?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doSend(); }
        else if (e.key === 'Escape' && this.editingId != null) { e.preventDefault(); this._cancelEdit(); }
      });

      syncBtn();
    },
  };

  window.GroupChat = GroupChat;
})();
