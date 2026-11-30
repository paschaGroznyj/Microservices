/**
 * chat-transport.js — канал событий чата с агентом: WebSocket, резерв SSE.
 *
 * ChatTransport.connect(chatId) возвращает объект с интерфейсом WebSocket
 * (readyState, onopen/onmessage/onerror/onclose, close, send), поэтому app.js
 * работает с ним как с обычным сокетом.
 *
 * Режим auto (по умолчанию): сначала WebSocket /ws/chat/{id}. Если рукопожатие
 * не прошло или не уложилось в WS_OPEN_TIMEOUT_MS, канал сам переключается на
 * EventSource /api/chats/{id}/events, onclose при этом не вызывается. Сбой WS
 * запоминается на WS_BLOCK_MS: следующие подключения сразу идут через SSE.
 *
 * ChatTransport.open({ wsPath, ssePath, label }) — тот же канал для других
 * потоков, например общего чата: /ws/group/{room} → /api/group/{room}/events.
 * Отметка о блокировке WS общая: если прокси режет WebSocket, то для всех.
 *
 * Принудительный режим: ?rt=sse|ws в адресе страницы или
 * localStorage['augent.rt.transport'] = 'sse' | 'ws' | 'auto'.
 */
(function () {
    'use strict';

    const CONNECTING = 0, OPEN = 1, CLOSING = 2, CLOSED = 3;   // как у WebSocket
    const WS_OPEN_TIMEOUT_MS = 4000;
    const WS_BLOCK_MS = 10 * 60 * 1000;
    const MODE_KEY = 'augent.rt.transport';
    const BLOCK_KEY = 'augent.rt.wsBlockedUntil';

    function lsGet(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
    function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }
    function lsDel(k) { try { localStorage.removeItem(k); } catch (_) {} }

    function getMode() {
        let m = null;
        try { m = new URLSearchParams(location.search).get('rt'); } catch (_) {}
        m = (m || lsGet(MODE_KEY) || window.__CHAT_TRANSPORT || 'auto').toLowerCase();
        return (m === 'ws' || m === 'sse') ? m : 'auto';
    }
    function hasEventSource() { return typeof window.EventSource !== 'undefined'; }
    function wsBlocked() { return Number(lsGet(BLOCK_KEY) || 0) > Date.now(); }
    function markWsBlocked() { lsSet(BLOCK_KEY, String(Date.now() + WS_BLOCK_MS)); }
    function clearWsBlock() { lsDel(BLOCK_KEY); }

    function wsUrl(path) {
        const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
        return `${proto}//${location.host}${path}`;
    }
    function chatTarget(chatId) {
        return {
            wsPath: `/ws/chat/${chatId}`,
            ssePath: `/api/chats/${encodeURIComponent(chatId)}/events`,
            label: `chat=${chatId}`,
            chatId: String(chatId),
        };
    }

    class ChatChannel {
        constructor(target) {
            const t = (target && typeof target === 'object') ? target : chatTarget(target);
            this.chatId = t.chatId ?? null;
            this._wsPath = t.wsPath;
            this._ssePath = t.ssePath;
            this.label = t.label || t.wsPath;
            this.readyState = CONNECTING;
            this.transport = null;      // 'ws' | 'sse' после подключения
            this.fellBack = false;      // true — WS не поднялся, работаем через SSE
            this.onopen = this.onmessage = this.onerror = this.onclose = null;
            this._ws = null;
            this._es = null;
            this._closing = false;

            const mode = getMode();
            if (mode === 'sse' || (mode === 'auto' && wsBlocked() && hasEventSource())) {
                this._startSse();
            } else {
                this._startWs(mode);
            }
        }

        _emit(type, ev) {
            const fn = this['on' + type];
            if (typeof fn === 'function') {
                try { fn.call(this, ev); } catch (e) { console.error(`[RT] on${type}`, e); }
            }
        }

        _opened(transport) {
            if (this.readyState === OPEN) return;
            this.transport = transport;
            this.readyState = OPEN;
            this._emit('open', { type: 'open', transport });
        }

        _closed(ev) {
            if (this.readyState === CLOSED) return;
            this.readyState = CLOSED;
            this._emit('close', ev);
        }

        _startWs(mode) {
            const ws = new WebSocket(wsUrl(this._wsPath));
            this._ws = ws;
            let opened = false;

            const fail = (reason) => {
                if (this._ws !== ws) return;
                clearTimeout(timer);
                ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
                try { ws.close(); } catch (_) {}
                this._ws = null;
                if (this._closing) { this._closed({ code: 1000, reason: 'closed', wasClean: true }); return; }
                if (mode === 'ws' || !hasEventSource()) {
                    this._closed({ code: 1006, reason, wasClean: false });
                    return;
                }
                markWsBlocked();
                this.fellBack = true;
                console.warn(`[RT] WebSocket недоступен (${reason}), переключаюсь на SSE ${this.label}`);
                this._startSse();
            };

            const timer = setTimeout(() => { if (!opened) fail('timeout'); }, WS_OPEN_TIMEOUT_MS);

            ws.onopen = () => {
                if (this._ws !== ws) return;
                opened = true;
                clearTimeout(timer);
                clearWsBlock();
                this._opened('ws');
            };
            ws.onmessage = (e) => { if (this._ws === ws) this._emit('message', e); };
            // До открытия ошибку обрабатывает onclose → fail, после — отдаём наверх.
            ws.onerror = (e) => { if (opened && this._ws === ws) this._emit('error', e); };
            ws.onclose = (e) => {
                if (this._ws !== ws) return;
                if (!opened) { fail('handshake'); return; }
                clearTimeout(timer);
                this._ws = null;
                this._closed(e);
            };
        }

        _startSse() {
            const es = new EventSource(this._ssePath, { withCredentials: true });
            this._es = es;
            this.transport = 'sse';

            const stop = (ev) => {
                if (this._es !== es) return;
                es.onopen = es.onmessage = es.onerror = null;
                try { es.close(); } catch (_) {}
                this._es = null;
                this._closed(ev);
            };

            es.onopen = () => { if (this._es === es) this._opened('sse'); };
            es.onmessage = (e) => { if (this._es === es) this._emit('message', { data: e.data, type: 'message' }); };
            // Сервер снял подписку (переполнение очереди) — переподключение с досинхронизацией.
            es.addEventListener('reconnect', () => stop({ code: 1012, reason: 'sse reconnect', wasClean: false }));
            // Свой автоповтор EventSource не используем: app.js переподключает
            // (и groupChat.js) с backoff, проверкой сессии и досинхронизацией, как для WS.
            es.onerror = (e) => {
                if (this._es !== es) return;
                this._emit('error', e);
                stop({ code: 1006, reason: 'sse error', wasClean: false });
            };
        }

        send(data) {
            // Канал односторонний: команды уходят обычными HTTP-запросами.
            if (this._ws && this.readyState === OPEN) this._ws.send(data);
        }

        close(code = 1000, reason = '') {
            if (this.readyState === CLOSED) return;
            this._closing = true;
            if (this._ws) {
                this.readyState = CLOSING;
                try { this._ws.close(code, reason); } catch (_) { this._ws = null; this._closed({ code, reason, wasClean: true }); }
                return;
            }
            if (this._es) {
                const es = this._es;
                es.onopen = es.onmessage = es.onerror = null;
                try { es.close(); } catch (_) {}
                this._es = null;
            }
            this.readyState = CLOSING;
            // Как у WebSocket: onclose приходит асинхронно.
            setTimeout(() => this._closed({ code, reason, wasClean: true }), 0);
        }
    }
    ChatChannel.CONNECTING = CONNECTING;
    ChatChannel.OPEN = OPEN;
    ChatChannel.CLOSING = CLOSING;
    ChatChannel.CLOSED = CLOSED;

    window.ChatTransport = {
        connect: (chatId) => new ChatChannel(chatTarget(chatId)),
        open: (target) => new ChatChannel(target),
        mode: getMode,
        isWsBlocked: wsBlocked,
        resetWsBlock: clearWsBlock,
        ChatChannel,
    };
})();
