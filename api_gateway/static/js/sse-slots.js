/* sse-slots.js — лимит SSE-соединений на HTTP/1.1.
 * Chrome держит не больше 6 соединений на хост, общих для всех вкладок.
 * Каждый EventSource занимает одно навсегда; при 6 открытых fetch и F5 висят.
 * Все EventSource этого origin делят SLOTS слотов через Web Locks,
 * 2 соединения всегда остаются под запросы и навигацию. На h2/h3 модуль выключен.
 */
(function () {
  'use strict';
  const Native = window.EventSource;
  if (!Native || !navigator.locks || Native.__slotted) return;

  const nav = performance.getEntriesByType && performance.getEntriesByType('navigation')[0];
  const proto = (nav && nav.nextHopProtocol) || '';
  if (/^h[23]/.test(proto)) return; // мультиплексирование, лимита нет

  const SLOTS = 4;
  const LOCK = 'augent-sse-slot-';
  const RETRY_MS = 1000;
  const live = new Set(); // порядок вставки = от старых к новым

  const sameOrigin = (url) => {
    try { return new URL(url, location.href).origin === location.origin; }
    catch (_) { return false; }
  };
  const canRun = () => document.visibilityState === 'visible';

  class SlottedEventSource extends EventTarget {
    constructor(url, init) {
      // чужой origin не делит наш лимит: отдаём обычный EventSource
      if (!sameOrigin(url)) return new Native(url, init);
      super();
      this.url = new URL(url, location.href).href;
      this.withCredentials = !!(init && init.withCredentials);
      this.readyState = 0;
      this.onopen = null;
      this.onmessage = null;
      this.onerror = null;
      this._init = init;
      this._types = new Set(['open', 'message', 'error']);
      this._es = null;
      this._release = null;
      this._waiting = false;
      this._closed = false;
      this._fwd = (e) => this._forward(e);
      live.add(this);
      this._acquire(true);
    }

    addEventListener(type, fn, opts) {
      super.addEventListener(type, fn, opts);
      if (!this._types.has(type)) {
        this._types.add(type);
        if (this._es) this._es.addEventListener(type, this._fwd);
      }
    }

    close() {
      this._closed = true;
      this.readyState = 2;
      live.delete(this);
      this._drop();
    }

    _forward(e) {
      let ev;
      if (e.type === 'open') {
        this.readyState = 1;
        ev = new Event('open');
      } else if (e.type === 'error') {
        // 0: нативный EventSource сам переподключается, 2: закрыт окончательно
        this.readyState = this._es ? this._es.readyState : 0;
        if (this.readyState === 2) {
          this._closed = true;
          live.delete(this);
          this._drop();
        }
        ev = new Event('error');
      } else {
        ev = new MessageEvent(e.type, {
          data: e.data, lastEventId: e.lastEventId, origin: e.origin,
        });
      }
      this.dispatchEvent(ev);
      const h = this['on' + e.type];
      if (typeof h === 'function' && (e.type === 'open' || e.type === 'message' || e.type === 'error')) {
        h.call(this, ev);
      }
    }

    _connect(release) {
      this._release = release;
      const es = new Native(this.url, this._init);
      this._types.forEach((t) => es.addEventListener(t, this._fwd));
      this._es = es;
    }

    _drop() {
      if (this._es) { this._es.close(); this._es = null; }
      if (this._release) { this._release(); this._release = null; }
    }

    _suspend() {
      if (this._closed) return;
      this._drop();
      this.readyState = 0; // для приложения это «переподключается»
    }

    _tryLock(i) {
      return new Promise((done) => {
        navigator.locks.request(LOCK + i, { ifAvailable: true }, (lock) => {
          if (!lock || this._closed || this._es || !canRun()) { done(false); return; }
          done(true);
          // блокировка держится, пока _drop не вызовет release
          return new Promise((release) => this._connect(release));
        }).catch(() => done(false));
      });
    }

    async _acquire(fresh) {
      if (this._waiting || this._closed || this._es) return;
      this._waiting = true;
      try {
        while (!this._closed && !this._es && canRun()) {
          for (let i = 0; i < SLOTS && !this._es; i++) await this._tryLock(i);
          if (this._es) break;
          if (fresh) {
            fresh = false;
            if (this._preempt()) continue;
          }
          await new Promise((r) => setTimeout(r, RETRY_MS));
        }
      } finally {
        this._waiting = false;
      }
    }

    // Новый канал (обычно активный чат) вытесняет самый старый канал своей вкладки
    _preempt() {
      for (const other of live) {
        if (other !== this && other._es) {
          other._suspend();
          setTimeout(() => other._acquire(false), RETRY_MS * 3);
          return true;
        }
      }
      return false;
    }
  }

  Object.assign(SlottedEventSource, { CONNECTING: 0, OPEN: 1, CLOSED: 2, __slotted: true });
  Object.assign(SlottedEventSource.prototype, { CONNECTING: 0, OPEN: 1, CLOSED: 2 });
  window.EventSource = SlottedEventSource;

  document.addEventListener('visibilitychange', () => {
    live.forEach((s) => (canRun() ? s._acquire(false) : s._suspend()));
  });
  // F5, закрытие, уход в bfcache: освобождаем соединения сразу
  addEventListener('pagehide', () => live.forEach((s) => s._suspend()));
  addEventListener('pageshow', (e) => {
    if (e.persisted) live.forEach((s) => s._acquire(false));
  });
})();
