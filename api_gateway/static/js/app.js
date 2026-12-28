/* Сообщений на страницу истории чата (первая загрузка и дозагрузка вверх/вниз). */
const HISTORY_PAGE = 10;
// CatchPM — Chat SPA

// FlowMap: путь запроса (flowmap.js). Отключить: localStorage.setItem('fm:off','1').
const _fm = (type, d) => {
    try { if (localStorage.getItem('fm:off') === '1') return; window.FlowViz?.emit(type, d || {}); } catch (_) {}
};

class ChatApp {
    constructor() {
        this.currentUser   = null;
        this.currentChat   = null;
        this.isUIReady     = false;
        this.chats         = [];
        this.currentTab    = 'agent'; // 'agent' | 'arxiv'
        this._runState = 'idle';      // idle | running | stopping
        this._activeRequestId = null;

        /* ══════════════════════════════════════════
           ВАРИАНТ 2: МУЛЬТИПЛЕКС СТРИМИНГА ПО ЧАТАМ
           Раньше весь стрим-стейт был глобальным (this._pendingBotEl,
           this._streamBuffer, this.ws, this._streamRaf ...) — один на инстанс.
           При переключении чата WS закрывался и стрим обрывался.

           Теперь на КАЖДЫЙ чат — свой объект стрима (this._streams[chatId])
           и свой сокет (this._sockets[chatId]). Уходя из стримящего чата,
           мы НЕ закрываем его сокет: он продолжает копить чанки в свой
           (открепленный от DOM) узел в фоне. При возврате — просто
           re-attach готового узла.

           Совместимость: старые методы стрима обращаются к глобальным
           this._pendingBotEl / this._streamBuffer и т.д. Мы делаем эти поля
           ПРОКСИ-геттерами на активный стрим (this._streams[currentChat]),
           а фоновые сокеты пишут напрямую в свой стрим по chatId из
           замыкания (см. connectWebSocket / _onWsMessage).
        ══════════════════════════════════════════ */
        this._streams = {};    // chatId -> объект стрима (см. _getStream)
        this._sockets = {};     // chatId -> WebSocket

        // Поля стрима, которые исторически были this._<name>. Теперь это
        // прокси на активный стрим. Список ровно повторяет то, что читают/пишут
        // методы стриминга — менять их тела не нужно.
        const STREAM_FIELDS = [
            'pendingBotEl', 'pendingBotText', 'liveBlockEl', 'reasoningWrapEl',
            'streamBuffer', 'streamShown', 'streamDone', 'streamIsFinal',
            'streamFinalData', 'streamingActive', 'streamRaf', 'lastStreamRender',
            'botAnswered', 'runStartedAt', 'reasoningDurationSec', 'reasoningTimer',
        ];
        for (const f of STREAM_FIELDS) {
            const prop = '_' + f;
            Object.defineProperty(this, prop, {
                get() {
                    const s = this._streams[this.currentChat];
                    return s ? s[f] : undefined;
                },
                set(v) {
                    // Пишем в активный стрим. Создаём его лениво.
                    const s = this._ensureStream(this.currentChat);
                    if (s) s[f] = v;
                },
                configurable: false,
                enumerable: false,
            });
        }
    }

    /* Фабрика чистого объекта стрима для одного чата. */
    _newStreamState() {
        return {
            pendingBotEl: null,
            pendingBotText: '',
            liveBlockEl: null,
            reasoningWrapEl: null,
            streamBuffer: '',
            streamShown: '',
            answerCandidateEl: null,
            answerBuffer: '',
            answerShown: '',
            answerRaf: null,
            answerProtocol: false,
            streamDone: false,
            streamIsFinal: false,
            streamFinalData: null,
            streamingActive: false,
            streamRaf: null,
            lastStreamRender: 0,
            botAnswered: false,
            runStartedAt: 0,
            reasoningDurationSec: 0,
            reasoningTimer: null,
        };
    }

    /* Возвращает (создавая при необходимости) объект стрима для чата. */
    _ensureStream(chatId) {
        if (chatId == null) return null;
        const key = String(chatId);
        if (!this._streams[key]) this._streams[key] = this._newStreamState();
        return this._streams[key];
    }

    _getStream(chatId) {
        const key = String(chatId);
        return this._streams[key] || null;
    }

    /* Прокси на активный сокет — сохраняем совместимость со старым this.ws. */
    get ws() {
        return this._sockets[this.currentChat] || null;
    }
    set ws(v) {
        if (this.currentChat == null) return;
        const key = String(this.currentChat);
        if (v == null) delete this._sockets[key];
        else this._sockets[key] = v;
    }

    /* ══════════════════════════════════════════
       INIT
    ══════════════════════════════════════════ */
    async init() {
        await this.checkAuth();
        if (!this.currentUser) {
            const isAuthentik = document.body?.dataset?.authSource === 'authentik' || this._authRedirectDetected;
            if (isAuthentik) {
                window.__onAuthSessionExpired?.({ forceReload: false });
                return;
            }
            window.location.href = '/login-page';
            return;
        }

        window.addEventListener('agent:availability', () => {
            this._syncSendButtonState();
        });

        // Передаём username в ToolsPanel, грузим каталог моделей из agent_service и подтягиваем чаты
        await Promise.all([
            window.ToolsPanel?.setUser(this.currentUser.username),
            window.ModelPicker?.loadModels?.(),
            this.loadChats(),
        ]);
        const userSettings = await window.ToolsPanel?.loadUserSettings?.();

        initMobileMenu();
        this.initTabSwitcher();
        this.initSidebarCollapse();
        this.initHelp();
        this.initChatsSectionToggle();
        this.initVisibilityReconnect();
        this.initTextPreview();
        window.SkillsPanel?.init(this);
        window.GroupChat?.init(this);
        const restored = await this._restoreSessionAfterAuthReload(userSettings);
        if (!restored) {
            await this.renderMessageInput();
        }
    }

    async _restoreSessionAfterAuthReload(userSettings = null) {
        try {
            const pendingRaw = sessionStorage.getItem('catchpm:pending_send_after_auth');
            const restoreChatId = sessionStorage.getItem('catchpm:restore_chat_id');
            sessionStorage.removeItem('catchpm:pending_send_after_auth');
            sessionStorage.removeItem('catchpm:restore_chat_id');

            if (pendingRaw) {
                const pending = JSON.parse(pendingRaw);
                if (pending && pending.text && (Date.now() - Number(pending.ts || 0) < 180_000)) {
                    const cid = pending.chatId || restoreChatId;
                    if (cid) {
                        if (!await this._ensureChatInList(cid)) {
                            this.showToast('Чат недоступен. Черновик сообщения восстановлен.');
                            await this.renderMessageInput();
                            const field = this.getInputContainer()?.querySelector('#message-input');
                            if (field) this.setInputText(field, pending.text);
                            return true;
                        }
                        await this.openChat(cid);
                    } else {
                        await this.renderMessageInput();
                    }
                    await this.sendMessage(pending.text, pending.pollAnswer || null);
                    return true;
                }
            }

            if (restoreChatId && await this._ensureChatInList(restoreChatId)) {
                await this.openChat(restoreChatId);
                return true;
            }

            const savedChatId = userSettings?.active_chat_id ? String(userSettings.active_chat_id).trim() : '';
            if (savedChatId) {
                const existsInDb = await this._ensureChatInList(savedChatId);
                if (existsInDb) {
                    await this.openChat(savedChatId, { skipSaveSettings: true });
                    return true;
                }
                window.ToolsPanel?.saveUserSettings?.({ active_chat_id: null });
            }
        } catch (e) {
            console.warn('_restoreSessionAfterAuthReload error:', e);
        }
        return false;
    }

    /* ══════════════════════════════════════════
       TEXT PREVIEW — правый сайдбар просмотра
       длинного текста. Регистрирует глобальную ссылку
       (для inline-onclick чипов) и обработчик крестика.
    ══════════════════════════════════════════ */
    initTextPreview() {
        window.__catchpmApp = this;
        this._activePreviewChipEl = null;
        this._activePreviewChipId = null;
        document.getElementById('text-preview-close')
            ?.addEventListener('click', () => this.closeTextPreview());

        const body = document.getElementById('text-preview-body');
        if (body && !body.dataset.previewBound) {
            body.dataset.previewBound = '1';
            body.addEventListener('input', () => {
                this._syncActivePreviewChipFromBody();
            });
            body.addEventListener('paste', (e) => {
                const cd = e.clipboardData || window.clipboardData;
                if (!cd) return;
                const pasted = cd.getData('text/plain') || cd.getData('text') || '';
                e.preventDefault();
                if (pasted) {
                    document.execCommand('insertText', false, pasted);
                }
                this._syncActivePreviewChipFromBody();
            });
        }
    }


    /* ══════════════════════════════════════════
       TAB SWITCHER (agent ↔ arxiv)
    ══════════════════════════════════════════ */
    initTabSwitcher() {
    document.querySelectorAll('.pill[data-tab], .nav-item[data-tab], .sidebar-skills-btn[data-tab]').forEach(btn => {
        btn.addEventListener('click', () => {
            const tab = btn.dataset.tab;
            this.switchTab(tab);
        });
    });
}

    /* ════════════════════════════════
       SIDEBAR COLLAPSE (desktop) — сворачивание
       левой панели. Кнопка в шапке сайдбара
       сворачивает, кнопка в topbar разворачивает.
    ════════════════════════════════ */
    initSidebarCollapse() {
        const layout = document.querySelector('.chat-layout');
        const collapseBtn = document.getElementById('sidebar-collapse-btn');
        const expandBtn = document.getElementById('sidebar-expand-btn');
        if (!layout) return;

        const KEY = 'catchpm:sidebar-collapsed';
        const apply = (collapsed) => {
            layout.classList.toggle('sidebar-collapsed', collapsed);
            if (expandBtn) expandBtn.hidden = !collapsed;
            if (collapseBtn) collapseBtn.setAttribute('aria-expanded', String(!collapsed));
            try { localStorage.setItem(KEY, collapsed ? '1' : '0'); } catch (e) {}
        };

        // На десктопе восстанавливаем состояние; на мобилке — отдельный механизм (mobile.js).
        if (window.innerWidth > 768) {
            let saved = '0';
            try { saved = localStorage.getItem(KEY) || '0'; } catch (e) {}
            apply(saved === '1');
        }

        collapseBtn?.addEventListener('click', () => apply(true));
        expandBtn?.addEventListener('click', () => apply(false));

        // Гамбургер в топбаре универсален: на десктопе он тоглит collapse,
        // на мобилке (<=768) открытие оверлея рулит mobile.js — его не трогаем.
        const topbarToggle = document.getElementById('mobile-menu-toggle');
        topbarToggle?.addEventListener('click', () => {
            if (window.innerWidth <= 768) return; // мобилка — отработает mobile.js
            apply(!layout.classList.contains('sidebar-collapsed'));
        });
    }

    switchTab(tab) {
        if (this.currentTab === tab) return;
        this.currentTab = tab;

        // Если уходим со стартового экрана в "Граф" без выбранного чата,
        // снимаем стартовый режим у .chat-main, иначе шапка остаётся
        // абсолютной/прозрачной и перекрывает контент графа.
        const chatMain = document.querySelector('.chat-main');
        const inputContainer = this.getInputContainer();
        if (tab === 'graph') {
            chatMain?.classList.remove('start-screen-mode');
            inputContainer?.classList.remove('start-screen-host');
        }

        // Переключаем views
        document.querySelectorAll('.view').forEach(v => v.classList.add('hidden'));
        document.getElementById(`view-${tab}`)?.classList.remove('hidden');

        // Активный pill / nav-item
        document.querySelectorAll('.pill[data-tab], .nav-item[data-tab], .sidebar-skills-btn[data-tab]').forEach(n => {
            n.classList.toggle('active', n.dataset.tab === tab);
        });

        // Заголовок шапки по активной вкладке
        const titleEl = document.getElementById("main-title");
        if (titleEl) {
            if (tab === 'skills') titleEl.textContent = 'Магазин скиллов';
            else if (tab === 'agent') titleEl.textContent = 'Агент';
            else if (tab === 'graph') titleEl.textContent = 'Граф';
            else if (tab === 'group') titleEl.textContent = 'Общий чат';
            else if (tab === 'plugins') titleEl.textContent = 'Плагины';
            else titleEl.textContent = 'AuGent';
        }

        // Таб-специфичная логика
        if (tab === 'agent') {
            this.renderMessageInput();
            // renderMessageInput может выйти на гарде (инпут уже отрисован
            // для текущего чата) и НЕ переинициализировать FileAttach.
            // После общего чата синглтон FileAttach держит контекст группы,
            // поэтому принудительно возвращаем его на инпут агента.
            this._rebindFileAttachToAgent();
            this._syncBotPlaceholder();
        }
        if (tab === 'graph') {
            console.log('INIT GRAPH')
            knowledgeGraph.init();
        }
        if (tab === 'skills') {
            chatMain?.classList.remove('start-screen-mode');
            window.SkillsPanel?.open(this);
        }
        if (tab === 'plugins') {
            chatMain?.classList.remove('start-screen-mode');
            inputContainer?.classList.remove('start-screen-host');
            window.PluginsPanel?.open();
        }
        if (tab === 'group') {
            chatMain?.classList.remove('start-screen-mode');
            window.GroupChat?.open(this);
        }
    }


    /* ══════════════════════════════════════════
       AUTH
    ══════════════════════════════════════════ */
    async checkAuth() {
        try {
            const res = await fetch('/api/auth/me', { credentials: 'include', redirect: 'manual' });
            if (res.type === 'opaqueredirect' || res.status === 302 || (res.redirected && res.url && res.url.includes('/application/o/authorize'))) {
                this._authRedirectDetected = true;
                return false;
            }
            if (!res.ok) return false;
            const data = await res.json();
            this.currentUser = data;

            const el = document.getElementById('username');
            if (el && data.username) el.textContent = data.username;
            return true;
        } catch (e) {
            console.warn('Auth check error:', e);
            return false;
        }
    }

    /* ══════════════════════════════════════════
       CHATS LIST
    ══════════════════════════════════════════ */
    /* Список чатов грузится страницами: /api/chats/page отдаёт все избранные
       и CHATS_PAGE обычных, дальше подгрузка по next_cursor, когда низ списка
       подходит к краю #chats-section. Повторный loadChats() (resync) берёт
       столько обычных, сколько уже было показано, чтобы список не схлопывался. */
    async loadChats(opts = {}) {
        const CHATS_PAGE = 40;
        const more = !!opts.more;
        if (more && (!this._chatsCursor || this._chatsLoading)) return;
        if (!more) this._chatsGen = (this._chatsGen || 0) + 1;
        const gen = this._chatsGen || 0;
        this._chatsLoading = true;
        this._syncChatsPager();
        try {
            const shown = (this.chats || []).filter(c => !c.is_favorite).length;
            const params = new URLSearchParams({
                limit: String(more ? CHATS_PAGE : Math.min(Math.max(CHATS_PAGE, shown), 200)),
            });
            if (more) params.set('cursor', this._chatsCursor);
            const include = opts.include ?? (more ? null : this.currentChat);
            if (include != null && include !== '') params.set('include', String(include));
            let data;
            for (;;) {
                const miniVersion = this._miniMutationVersion || 0;
                const res = await fetch(`/api/chats/page?${params}`, { credentials: 'include' });
                if (!res.ok || gen !== this._chatsGen) return;
                data = await res.json();
                if (gen !== this._chatsGen) return;
                if (miniVersion === (this._miniMutationVersion || 0)) break;
            }
            const page = Array.isArray(data?.chats) ? data.chats : [];
            if (more) {
                const seen = new Set((this.chats || []).map(c => String(c.id)));
                this.chats = (this.chats || []).concat(page.filter(c => !seen.has(String(c.id))));
            } else {
                this.chats = page;
            }
            this._chatsCursor = data?.next_cursor || null;
            if (!more && Number.isFinite(data?.total)) this._chatsTotal = data.total;
            this._applyRunning(page.map(c => String(c.id)), page.filter(c => c.running).map(c => String(c.id)));
            this.renderChats(this.chats);
            if (!this._runPollT) this._scheduleRunningPoll();
        } catch (e) {
            console.error('loadChats error:', e);
        } finally {
            if (gen === this._chatsGen) this._chatsLoading = false;
            this._syncChatsPager();
        }
    }

    // Чат может лежать дальше загруженных страниц (активный после F5, ссылка
    // из поиска). Догружаем только его, курсор не трогаем.
    async _ensureChatInList(chatId) {
        const id = String(chatId ?? '').trim();
        if (!id) return false;
        const has = () => (this.chats || []).some(c => !c.is_deleted && String(c.id) === id);
        if (has()) return true;
        try {
            let data;
            for (;;) {
                const miniVersion = this._miniMutationVersion || 0;
                const res = await fetch(`/api/chats/page?limit=1&include=${encodeURIComponent(id)}`, { credentials: 'include' });
                if (!res.ok) return false;
                data = await res.json();
                if (miniVersion === (this._miniMutationVersion || 0)) break;
            }
            const hit = (data?.chats || []).find(c => String(c.id) === id);
            if (!hit) return false;
            if (!has()) {
                this.chats = (this.chats || []).concat(hit);
                this.renderChats(this.chats);
            }
            return true;
        } catch (e) {
            console.warn('_ensureChatInList error:', e);
            return false;
        }
    }

    _initChatsPager() {
        const host = document.getElementById('chats-section');
        const list = document.getElementById('chat-list');
        if (!host || !list || this._chatsPagerIO) return;
        let s = document.getElementById('chat-list-more');
        if (!s) {
            s = document.createElement('div');
            s.id = 'chat-list-more';
            s.className = 'chat-list-more';
            s.setAttribute('aria-hidden', 'true');
            s.hidden = true;
        }
        // Пока идёт подгрузка, маркер показывает две строки скелетона (видны только с .is-loading)
        if (!s.firstChild && window.Skeleton) s.innerHTML = window.Skeleton.chats(2);
        this._chatsMoreEl = s;
        // Проверка по скроллу общего контейнера, не чаще раза за кадр.
        let raf = 0;
        host.addEventListener('scroll', () => {
            if (raf) return;
            raf = requestAnimationFrame(() => { raf = 0; this._checkChatsPager(); });
        }, { passive: true });
        this._chatsPagerIO = true;
        this._syncChatsPager();
    }

    _syncChatsPager() {
        const s = this._chatsMoreEl;
        if (!s) return;
        // Маркер живёт последним элементом #chat-list: renderChats перезаписывает
        // innerHTML, поэтому возвращаем его в конец после каждой отрисовки.
        const list = document.getElementById('chat-list');
        if (list && list.lastElementChild !== s) list.appendChild(s);
        s.hidden = !this._chatsCursor;
        s.classList.toggle('is-loading', !!this._chatsLoading && !!this._chatsCursor);
        // Если после подгрузки маркер всё ещё виден (страница короче окна),
        // событий scroll не будет: проверяем на следующем кадре.
        if (this._chatsCursor && !this._chatsLoading) requestAnimationFrame(() => this._checkChatsPager());
    }

    _checkChatsPager() {
        if (!this._chatsCursor || this._chatsLoading) return;
        if (document.getElementById('your-chats-block')?.classList.contains('collapsed')) return;
        const host = document.getElementById('chats-section');
        const s = this._chatsMoreEl;
        if (!host || !s || s.hidden) return;
        const hr = host.getBoundingClientRect(), sr = s.getBoundingClientRect();
        if (hr.height > 0 && sr.top <= hr.bottom + 320) this.loadChats({ more: true });
    }

    // «Агент работает» в строке чата. Источник: Redis agent:running:{chat_id} / agent:loop:{chat_id}
    // (поле running в /api/chats/page и опрос POST /api/chats/running). Локальные отметки при
    // отправке/финале только ускоряют отклик, опрос их подтверждает.
    // Только точки и актуальное сохранённое имя мини-агента.
    _runHtml(chatId) {
        const chat = (this.chats || []).find(c => String(c.id) === String(chatId));
        const name = window.ChatMiniAgents?.name(chat) || 'AetherXii';
        if (window.RunAnim) return window.RunAnim.html(chatId, name);
        return `<span class="ra-box"><span class="ra ra-dots" aria-hidden="true"><i></i><i></i><i></i></span></span>${name} работает`;
    }

    _markChatRunning(chatId, on) {
        const id = String(chatId ?? '');
        if (!id) return;
        if (!this._runningChats) this._runningChats = new Set();
        if (!this._runningLocalAt) this._runningLocalAt = {};
        this._runningLocalAt[id] = Date.now();
        const had = this._runningChats.has(id);
        if (on) this._runningChats.add(id); else this._runningChats.delete(id);
        if (had && !on) window.RunAnim?.forget(id);
        if (had && !on && id === String(this.currentChat ?? '')) window.WsLive?.refresh();
        if (had !== !!on) this._paintChatRunning(id);
        this._scheduleRunningPoll();
    }

    _paintChatRunning(id) {
        window.ChatMiniAgents?.paint(this, id, !!this._runningChats?.has(String(id)));
    }

    _scheduleRunningPoll(delay = null) {
        if (!this._runVisBound) {
            this._runVisBound = true;
            document.addEventListener('visibilitychange', () => {
                if (document.visibilityState === 'visible') this._scheduleRunningPoll(300);
            });
        }
        if (this._runPollT) clearTimeout(this._runPollT);
        const busy = !!(this._runningChats && this._runningChats.size);
        this._runPollT = setTimeout(() => this._pollRunning(), delay ?? (busy ? 5000 : 20000));
    }

    async _pollRunning() {
        this._runPollT = null;
        try {
            if (document.visibilityState === 'visible') {
                const ids = (this.chats || []).filter(c => c && !c.is_deleted)
                    .map(c => String(c.id)).slice(0, 200);
                if (ids.length) {
                    const res = await fetch('/api/chats/running', {
                        method: 'POST',
                        credentials: 'include',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ ids }),
                    });
                    if (res.ok) {
                        const data = await res.json();
                        this._applyRunning(ids, data?.running || []);
                    }
                }
            }
        } catch (e) { /* сеть: повторим на следующем тике */ }
        this._scheduleRunningPoll();
    }

    _applyRunning(ids, runningIds) {
        if (!this._runningChats) this._runningChats = new Set();
        const on = new Set((runningIds || []).map(String));
        const now = Date.now();
        for (const raw of ids || []) {
            const id = String(raw);
            // Ответ мог уйти до локальной отметки (отправка/финал) — 4 с доверяем локальной.
            if (now - (this._runningLocalAt?.[id] || 0) < 4000) continue;
            // Текущий чат с поднятой стоп-кнопкой не гасим: опрос мог не успеть за флагом.
            if (this._runState === 'running' && id === String(this.currentChat ?? '')) continue;
            const had = this._runningChats.has(id);
            const isOn = on.has(id);
            if (had === isOn) continue;
            if (isOn) this._runningChats.add(id); else {
                this._runningChats.delete(id); window.RunAnim?.forget(id);
                if (id === String(this.currentChat ?? '')) window.WsLive?.refresh();
            }
            this._paintChatRunning(id);
        }
    }

    renderChats(chats) {
        window.ChatMiniAgents?.beforeRender(this);
        const list = document.getElementById('chat-list');
        const favList = document.getElementById('chat-favorites-list');
        if (!list) return;

        const escapeHtml = (str) => {
            return (str || '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        };

        const stripHtml = (html) => {
            if (!html) return '';
            const doc = new DOMParser().parseFromString(html, 'text/html');
            return doc.body.textContent || '';
        };

        // Сверху заголовок (ручное имя → автоназвание), снизу постоянное имя мини-агента.
        // У чата без заголовка сообщение остаётся fallback заголовка, но не имени агента.
        const previewOf = (chat) => {
            const raw = (chat.last_message || '').trim();
            if (!raw || raw === 'Чат создан' || raw === 'Новый чат') return '';
            let t = stripHtml(raw)
                .replace(/```[\s\S]*?(```|$)/g, ' ')
                .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
                .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
                .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, '')
                .replace(/[*_`~|]+/g, '')
                .replace(/\s+/g, ' ')
                .trim();
            if (t.length > 140) t = t.slice(0, 140) + '…';
            return t;
        };

        const timeOf = (iso) => {
            const d = new Date(iso);
            if (!iso || isNaN(d)) return '';
            const now = new Date();
            const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
            const diff = Math.round((day(now) - day(d)) / 86400000);
            if (diff <= 0) return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
            if (diff === 1) return 'вчера';
            if (diff < 7) return d.toLocaleDateString('ru-RU', { weekday: 'short' });
            if (d.getFullYear() === now.getFullYear()) {
                return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }).replace('.', '');
            }
            return d.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: '2-digit' });
        };

        // Две буквы: начала первых двух слов («Media Pro» → «MP»), для одного слова — одна буква.
        const initialOf = (text) => {
            const words = String(text || '').match(/[\p{L}\p{N}]+/gu) || [];
            const ini = words.slice(0, 2).map(w => Array.from(w)[0]).join('');
            return ini ? ini.toUpperCase() : '#';
        };

        // Тон аватара от id чата: один и тот же чат всегда одного цвета.
        const toneOf = (id) => {
            let h = 0;
            for (const ch of String(id)) h = (h * 31 + ch.codePointAt(0)) >>> 0;
            return h % 8;
        };

        const sorted = (Array.isArray(chats) ? chats : [])
            .filter(chat => chat && !chat.is_deleted)
            .slice()
            .sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp));

        const buildList = (items) => {
            if (!items.length) {
                return '<div class="chat-item-skeleton">Нет чатов</div>';
            }
            return items.map(chat => {
                const renamed = (chat.renamed_title || '').trim();
                const auto = (chat.auto_title || '').trim();
                const preview = previewOf(chat);
                const titleRaw = renamed || auto || preview || 'Новый чат';
                const sub = window.ChatMiniAgents?.name(chat) || 'AetherXii';
                const titleCls = renamed ? 'chat-line chat-line--title chat-line--renamed' : 'chat-line chat-line--title';
                const id = escapeHtml(String(chat.id));
                const time = timeOf(chat.timestamp);
                const run = !!this._runningChats?.has(String(chat.id));
                const pvHtml = window.ChatMiniAgents?.preview(chat, run) || '';
                return `
                <div class="chat-item chat-item--c${String(chat.id) === String(this.currentChat) ? ' active' : ''}${run ? ' chat-item--running' : ''}"
                    data-chat-id="${id}">
                    <span class="chat-av" data-mini-agent-type="${window.ChatMiniAgents?.variant(chat) || 'mint'}" data-tone="${toneOf(chat.id)}" aria-hidden="true">${escapeHtml(initialOf(titleRaw))}</span>
                    <div class="chat-line-wrap">
                        <div class="${titleCls}">${escapeHtml(titleRaw)}</div>
                        ${pvHtml}
                    </div>
                    ${time ? `<time class="chat-time" datetime="${escapeHtml(String(chat.timestamp))}">${escapeHtml(time)}</time>` : '<span class="chat-time"></span>'}
                    <button class="chat-item-menu-btn" data-menu-chat-id="${id}" title="Действия" type="button">
                        <svg viewBox="0 0 20 20" fill="currentColor" width="14" height="14">
                            <circle cx="10" cy="4" r="1.5"/><circle cx="10" cy="10" r="1.5"/><circle cx="10" cy="16" r="1.5"/>
                        </svg>
                    </button>
                </div>`;
            }).join('');
        };

        const favorites = sorted.filter(c => c.is_favorite);
        const regular   = sorted.filter(c => !c.is_favorite);

        // Секция избранного — показываем/скрываем целиком
        const favSection = document.getElementById('favorites-section');
        if (favList) {
            if (favorites.length) {
                favList.innerHTML = buildList(favorites);
                if (favSection) favSection.style.display = 'flex';
            } else {
                favList.innerHTML = '';
                if (favSection) favSection.style.display = 'none';
            }
        }

        list.innerHTML = buildList(regular);
        // «Недавние» на стартовом экране берутся из этих строк
        window.StartThread?.refresh();

        // Счётчики в заголовках секций. Обычных: total с сервера минус избранные,
        // пока не всё догружено; когда курсор кончился — точное число в списке.
        const setCount = (btnId, n) => {
            const btn = document.getElementById(btnId);
            if (!btn) return;
            let el = btn.querySelector('.sec-n');
            if (!el) {
                el = document.createElement('span');
                el.className = 'sec-n';
                btn.appendChild(el);
            }
            el.textContent = n > 0 ? String(n) : '';
        };
        setCount('favorites-toggle', favorites.length);
        setCount('chats-section-toggle', this._chatsCursor
            ? Math.max((this._chatsTotal || 0) - favorites.length, regular.length)
            : regular.length);
        this._syncChatsPager();
        window.ChatMiniAgents?.hydrate(this);
    }

    /* ══════════════════════════════════════════
       UI SETUP (вешается один раз после рендера инпута)
    ══════════════════════════════════════════ */
    setupUI() {
        if (this.isUIReady) return;
        this.isUIReady = true;

        const handleChatListClick = (e) => {
            if (e.target.closest('.chat-inline-editor, .mini-agent-picker')) return;
            const menuBtn = e.target.closest('.chat-item-menu-btn');
            if (menuBtn) {
                e.stopPropagation();
                this._toggleChatDropdown(menuBtn);
                return;
            }

            const item = e.target.closest('.chat-item');
            if (!item) return;
            this.openChat(item.dataset.chatId);
        };

        document.getElementById('chat-list')?.addEventListener('click', handleChatListClick);
        document.getElementById('chat-favorites-list')?.addEventListener('click', handleChatListClick);

        document.addEventListener('click', (e) => {
            if (!e.target.closest('.chat-item-dropdown') && !e.target.closest('.chat-item-menu-btn')) {
                document.querySelectorAll('.chat-item-dropdown').forEach(d => d.remove());
            }
        });

        document.getElementById('new-chat-btn')?.addEventListener('click', () => this.startNewChat());
        document.getElementById('profile-btn')?.addEventListener('click', () => this.attachProfileHandlers());
    }

    /* ══════════════════════════════════════════
       OPEN / CREATE CHAT
    ══════════════════════════════════════════ */
    async openChat(chatId, opts = {}) {
        const sameChat = this.currentChat != null && String(this.currentChat) === String(chatId);
        if (sameChat && !opts?.targetMessageId && !opts?.targetDbId) {
            this.switchTab('agent');
            return;
        }
        const navigation = this._miniNavigationVersion = (this._miniNavigationVersion || 0) + 1;
        const isCurrentNavigation = () => this._miniNavigationVersion === navigation
            && String(this.currentChat) === String(chatId);

        // Сохраняем черновик поля ввода уходящего чата (в т.ч. стартовый
        // экран, если currentChat == null) перед сносом DOM.
        if (String(this.currentChat) !== String(chatId)) {
            this._saveInputDraft(this.currentChat);
        }

        // Сохраняем статус уходящего чата перед сносом DOM
        if (this.currentChat && this.currentChat !== chatId) {
            if (!this._chatStatuses) this._chatStatuses = {};
            // Главный статус PMыча
            const mainStatusEl = document.getElementById('agent-status-indicator');
            // Признак что уходящий чат ещё в работе — чтобы при возврате
            // мгновенно (без ожидания сети) поднять стоп-кнопку/плейсхолдер.
            const runningMeta = {
                running: this._runState === 'running',
                activeRequestId: this._activeRequestId || null,
            };
            // ВАРИАНТ 2 (мультиплекс): сокет уходящего чата НЕ закрываем, если он
            // ещё стримит — пусть достримит в фоне. Стрим-стейт этого чата живёт
            // изолированно в this._streams[oldChatId], а RAF-цикл продолжает
            // тикать по его _liveBlockEl (узел остаётся в DOM ленты этого чата
            // до момента, пока мы не очистим контейнер под новый чат — см. ниже:
            // мы ОТКРЕПЛЯЕМ узел из ленты, но НЕ обнуляем ссылки, чтобы фоновый
            // RAF дорисовывал прямо в него). При возврате re-attach.
            const oldKey = String(this.currentChat);
            const oldStream = this._getStream(oldKey);
            let streamDetached = false;
            if (oldStream && oldStream.pendingBotEl) {
                // Открепляем узел из ленты (сейчас её DOM будет очищен под новый
                // чат), но ссылки в oldStream сохраняем — фоновый RAF пишет туда.
                const el = oldStream.pendingBotEl;
                if (el.parentNode) el.parentNode.removeChild(el);
                streamDetached = true;
            }
            if (mainStatusEl || (this.subagentStates && Object.keys(this.subagentStates).length)
                || runningMeta.running || streamDetached) {
                this._chatStatuses[this.currentChat] = {
                    main: mainStatusEl?.querySelector('.status-text')?.textContent || '',
                    subagents: this.subagentStates ? { ...this.subagentStates } : {},
                    // Вариант 2: снапшот больше не нужен — узел и стрим живут в
                    // this._streams[oldKey], сокет открыт, RAF тикает в фоне.
                    stream: null,
                    ...runningMeta
                };
            }
        }

        if (String(this._noToolsWarnChatId ?? '') !== String(chatId)) {
            this._resetNoToolsWarn(chatId);
        }
        if (String(this.currentChat ?? '') !== String(chatId ?? '')) window.FlowViz?.reset?.();
        this.currentChat = chatId;
        this.subagentStates = {};
        if (!opts?.skipSaveSettings && chatId != null) {
            window.ToolsPanel?.saveUserSettings?.({ active_chat_id: String(chatId) });
        }

        // Сбрасываем run-UI прошлого чата, чтобы стоп-кнопка/плейсхолдер не
        // «протекли» в новый чат. Ниже _restoreRunningUI поднимет их заново,
        // если новый чат действительно в работе (по Redis-флагу).
        this._runState = 'idle';
        this._activeRequestId = null;
        this._botAnswered = false;
        this._loopWaiting = false;
        if (this._reserveTimer) { clearTimeout(this._reserveTimer); this._reserveTimer = null; }
        this._setSendButtonMode('send');

        const msgContainer = this.getMessagesContainer();
        if (msgContainer) {
            msgContainer.classList.remove('hidden');
            msgContainer.innerHTML = '';
        }

        document.querySelector('.chat-main-inner')?.classList.add('chat-active');

        document.querySelectorAll('.chat-item').forEach(item => {
            item.classList.toggle('active', String(item.dataset.chatId) === String(chatId));
        });

        // Переключаемся на вкладку агента если были на arxiv
        if (this.currentTab !== 'agent') {
            this.switchTab('agent');

            const titleEl = document.getElementById("main-title");
            titleEl.textContent = 'Агент';
        }

        const isNewChat = !!opts?.isNewChat;
        const targetMsgId = opts?.targetMessageId || opts?.targetDbId || null;
        if (isNewChat) {
            this._pagination = {
                chatId,
                pageSize: HISTORY_PAGE,
                loaded: 0,
                hasMore: false,
                hasNewer: false,
                oldestId: null,
                newestId: null,
                loading: false,
                loadingNewer: false,
            };
            this.renderMessages([]);
            this._initHistoryScrollLoader();
            await this.renderMessageInput();
            if (!isCurrentNavigation()) return;
        } else {
            // Скелетон ленты только если история не пришла за 100 мс, иначе он мелькает и сразу пропадает
            const cancelSk = window.Skeleton
                ? window.Skeleton.defer(msgContainer, window.Skeleton.messages(), 100, isCurrentNavigation)
                : () => {};
            const inputReady = this.renderMessageInput();
            if (!sameChat) this._restoreInputDraft(chatId);
            await Promise.all([
                targetMsgId
                    ? this.loadMessagesAround(chatId, targetMsgId, opts?.radius || 10, { dbId: opts?.targetDbId })
                    : this.loadMessages(chatId),
                inputReady
            ]).finally(cancelSk);
            if (!isCurrentNavigation()) return;
            // История не пришла (ошибка сети/доступа): скелетон не оставляем висеть
            if (isCurrentNavigation()) {
                msgContainer?.querySelector(':scope > .sk-wrap')?.remove();
            }
        }

        this.connectWebSocket(chatId);
        if (isNewChat) return;

        // ВАЖНО: раньше здесь был ранний return по наличию любого
        // .agent-message в ленте («ответ уже есть → агент свободен»).
        // Это ломало восстановление в многоходовых чатах: старые ответы
        // бота присутствуют всегда, поэтому ранний выход срабатывал даже
        // когда агент реально в работе над НОВЫМ сообщением, и
        // _restoreRunningUI (а с ним и запрос /run_status) не вызывался.
        // Теперь источник истины — Redis-флаг: всегда доходим до
        // _restoreRunningUI, он авторитетно спросит сервер и сам вызовет
        // _onRunFinished(), если работа завершена.

        // Восстанавливаем сохранённый статус если есть (чат ещё в процессе)
        const savedState = this._chatStatuses?.[chatId];
        if (savedState) {
            if (savedState.main) this._updateMainStatus(savedState.main);
            if (savedState.subagents && Object.keys(savedState.subagents).length) {
                this.subagentStates = savedState.subagents;
                this._restoreSubagentStatuses(savedState.subagents);
            }
        }

        // ВАРИАНТ 2: если этот чат стримил в фоне (сокет был открыт, RAF тикал,
        // узел откреплён) — возвращаем его узел ответа обратно в ленту. Стрим
        // продолжается без разрывов: буфер копился всё время в this._streams.
        this._reattachBackgroundStream(chatId);

        // Восстанавливаем UI «агент в работе» (стоп-кнопка, плейсхолдер).
        // Источник истины — Redis-флаг на гейтвее: переживает и переключение
        // чата, и F5. savedState даёт мгновенное восстановление без сети,
        // run_status подтверждает/синхронизирует по серверу.
        await this._restoreRunningUI(chatId, savedState);
    }

    /**
     * Восстанавливает индикацию активной генерации по чату:
     *  - стоп-кнопку (_setSendButtonMode('stop')) и _runState='running'
     *  - _activeRequestId (чтобы Stop работал даже после F5)
     *  - плейсхолдер-волну, если ответ ещё не начал приходить
     * savedState (из _chatStatuses) — быстрый оптимистичный путь при
     * переключении вкладок; run_status — авторитетная проверка по серверу.
     */
    async _restoreRunningUI(chatId, savedState = null) {
        if (chatId != null && String(this._sendingInFlightChat) === String(chatId)) return;
        const statusStream = this._ensureStream(chatId);
        const turnEpoch = statusStream?.turnEpoch || 0;
        const statusSeq = statusStream.statusSeq = (statusStream.statusSeq || 0) + 1;
        const navigation = this._miniNavigationVersion || 0;
        let running = false;
        let requestId = savedState?.activeRequestId || null;
        let serverStatus = null;

        if (savedState?.running) {
            running = true;
        }

        if (window.__authSessionExpired) return;
        try {
            const r = await fetch(`/api/chats/${chatId}/run_status`, {
                credentials: 'include',
                redirect: 'manual'
            });
            if (window.__isAuthRedirectOrUnauthorized?.(r)) {
                window.__onAuthSessionExpired?.();
                return;
            }
            if (r.ok) {
                const j = await r.json();
                serverStatus = j;
                if (j?.running || j?.loop_active) {
                    running = true;
                    requestId = j.request_id || requestId;
                } else {
                    running = false;
                }
            }
        } catch (_) { /* сеть недоступна — доверяем savedState */ }

        // A status request begun before a new send must never reset its live turn.
        if ((this._miniNavigationVersion || 0) !== navigation || String(this.currentChat) !== String(chatId) ||
            String(this._sendingInFlightChat) === String(chatId) ||
            (statusStream.turnEpoch || 0) !== turnEpoch || statusStream.statusSeq !== statusSeq) return;
        if (serverStatus) this._loopActive = !!serverStatus.loop_active;

        // FlowMap: хронология пути запроса из Redis flow:{chat_id} (пройденный путь, длительности,
        // размышления по шагам) — после F5 и переключения диалогов.
        if (localStorage.getItem('fm:off') !== '1') window.FlowViz?.restore?.(chatId, serverStatus !== null ? { running } : undefined)?.catch?.(() => {});

        const container = this.getMessagesContainer();
        const st = this._ensureStream(chatId);

        if (running && serverStatus && container) {
            const uMsgText = serverStatus.user_message || serverStatus.reasoning?.user_message;
            const uMsgId = serverStatus.user_message_id || serverStatus.reasoning?.user_message_id;
            if (uMsgText) {
                const hasById = uMsgId && container.querySelector(
                    `.user-message-wrapper[data-message-id="${uMsgId}"], .user-message-wrapper[data-id="${uMsgId}"]`
                );
                const normTarget = String(uMsgText).replace(/\s+/g, ' ').trim();
                const hasByText = [...container.querySelectorAll('.user-message .message-text, .user-message')].some(el => {
                    const normEl = (el.textContent || '').replace(/\s+/g, ' ').trim();
                    return normEl && normTarget && (normEl.includes(normTarget) || normTarget.includes(normEl));
                });
                const lastChild = container.lastElementChild;
                const botAlreadyBelow = lastChild && lastChild.classList?.contains('agent-message') && /^\d+$/.test(String(lastChild.dataset.id || ''));
                if (!hasById && !hasByText && !botAlreadyBelow) {
                    this.addMessage({
                        id: uMsgId || `msg-${Date.now()}`,
                        message_id: uMsgId || '',
                        message: uMsgText,
                        is_from_bot: false,
                        created_at: new Date().toISOString(),
                    }, false);
                }
            }
        }

        if (serverStatus?.active_requests !== undefined) {
            this._updateActiveRequestsUI(chatId, serverStatus.active_requests);
        }

        if (serverStatus?.elapsed_sec && st) {
            const elapsedSec = Math.max(1, Number(serverStatus.elapsed_sec) || 1);
            st.runStartedAt = Date.now() - (elapsedSec * 1000);
            st.reasoningDurationSec = elapsedSec;
        } else if (serverStatus?.started_at && st) {
            st.runStartedAt = Number(serverStatus.started_at) * 1000;
        }

        if (serverStatus?.reasoning) {
            this._restoreReasoningFromServer(chatId, serverStatus.reasoning, running);
        }

        if (!running) {
            const hasUnfinishedDom = !!(container && (
                container.querySelector('#agent-response-placeholder') ||
                container.querySelector('#agent-status-indicator') ||
                container.querySelector('.agent-message:not([data-id])')
            ));
            const wasRunningBeforeCheck = (
                this._runState === 'running' ||
                this._runState === 'stopping' ||
                !!(st && (st.pendingBotEl || st.reasoningWrapEl || st.streamingActive)) ||
                hasUnfinishedDom
            );
            const savedReasoningWrap = st?.reasoningWrapEl
                || st?.pendingBotEl?.querySelector('.reasoning-block')
                || container?.querySelector('.agent-message:not([data-id]) .reasoning-block')
                || null;

            if (st) {
                this._stopReasoningTimer?.(chatId, true);
                st.pendingBotEl = null;
                st.liveBlockEl = null;
                st.reasoningWrapEl = null;
                st.streamingActive = false;
                st.streamBuffer = '';
            }
            if (this._chatStatuses) delete this._chatStatuses[chatId];
            this._removeBotPlaceholder?.();
            this._clearAllStatuses?.();
            this._onRunFinished();

            if (serverStatus !== null && wasRunningBeforeCheck && !this._loadingMessagesChat) {
                await this.loadMessages(chatId);
                if (savedReasoningWrap && String(this.currentChat) === String(chatId)) {
                    savedReasoningWrap.classList.add('reasoning-collapsed', 'reasoning-done');
                    const liveEl = savedReasoningWrap.querySelector('.reasoning-live');
                    if (liveEl) liveEl.remove();
                    const freshContainer = this.getMessagesContainer();
                    const userWrappers = freshContainer?.querySelectorAll('.user-message-wrapper') || [];
                    const lastUser = userWrappers.length ? userWrappers[userWrappers.length - 1] : null;
                    let lastBot = null;
                    if (lastUser) {
                        let cur = lastUser.nextElementSibling;
                        while (cur) {
                            if (cur.classList?.contains('.agent-message') || cur.classList?.contains('agent-message')) {
                                lastBot = cur;
                                break;
                            }
                            cur = cur.nextElementSibling;
                        }
                    }
                    if (lastBot && !lastBot.querySelector('.reasoning-block')) {
                        lastBot.insertBefore(savedReasoningWrap, lastBot.firstElementChild);
                    }
                }
            }
            return;
        }

        if (container && st?.pendingBotEl) {
            this._dedupeTurnReasoningAndActions(container, st);
            this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
        }

        this._runState = 'running';
        this._activeRequestId = requestId;
        this._setSendButtonMode('stop');

        const alreadyHasFinal = container?.querySelector('.live-block');
        const hasPlaceholder = container?.querySelector('#agent-response-placeholder');
        if (container && !alreadyHasFinal && !hasPlaceholder) {
            this._createBotPlaceholder(container);
        } else if (container && hasPlaceholder && st?.pendingBotEl) {
            this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
        }
    }

    /* ══════════════════════════════════════════
       ВАРИАНТ 2: мультиплекс стриминга по чатам.
       Каждый чат стримит в СВОЙ this._streams[chatId] через СВОЙ сокет
       this._sockets[chatId]. При уходе из стримящего чата сокет НЕ
       закрывается, RAF продолжает тикать в фоне (узел ответа откреплён от
       ленты, но жив по ссылке в стриме). При возврате — re-attach узла в
       ленту: размышления и уже напечатанный текст на месте, стрим без
       разрывов, финал финализируется в своём чате.
    ══════════════════════════════════════════ */

    /**
     * Возвращает откреплённый фоновый стрим чата обратно в ленту.
     * Вызывается из openChat после loadMessages/connectWebSocket.
     * Если чат не стримил в фоне — тихо выходит.
     */
    _reattachBackgroundStream(chatId) {
        const st = this._getStream(chatId);
        if (!st || !st.pendingBotEl) return;
        // Узел уже в текущей ленте (например, только что отрисован) — не дублируем.
        const container = this.getMessagesContainer();
        if (!container) return;
        if (st.pendingBotEl.parentNode === container) return;

        // Убираем плейсхолдер-волну, если _restoreRunningUI успел её создать —
        // у нас есть реальный узел ответа.
        if (st.streamDone || st.streamIsFinal) {
            this._removeBotPlaceholder();
        }

        // Re-attach узла строго после последнего user-message (и дедуп рассуждений).
        this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
        if (!st.streamDone && !st.streamIsFinal && !container.querySelector('#agent-response-placeholder')) {
            this._createBotPlaceholder(container);
        }
        this._dedupeTurnReasoningAndActions(container, st);
        this._botAnswered = true;

        // Показываем накопленное и (пере)запускаем RAF, если он вдруг был снят
        // (например финал уже пришёл, а буфер ещё не дренирован).
        if (st.liveBlockEl) this._renderStreamPartial(chatId);
        if ((st.streamBuffer && st.streamBuffer.length) || st.streamDone) {
            this._startStreamLoop(chatId);
        }

        container.scrollTop = container.scrollHeight;
    }

    async _allocateSidebarChat(preview = 'Новый чат', proposal = null) {
        // proposal = {chat_id, mini_agent_type, mini_agent_name} от оптимистичного
        // первого сообщения: строка чата уже в сайдбаре, сервер подтверждает личность.
        const res = await fetch('/api/chats/new', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify(proposal || {})
        });
        if (!res.ok) throw new Error('Ошибка создания чата');

        const data = await res.json();
        const chatId = data.chat_id;

        if (!chatId || !data.mini_agent_type || !data.mini_agent_name) throw new Error('Не получен мини-агент чата');
        if (proposal?.chat_id && String(chatId) !== String(proposal.chat_id)) throw new Error('Сервер вернул другой chat_id');
        const identity = { mini_agent_type: data.mini_agent_type, mini_agent_name: data.mini_agent_name };
        const existing = this.chats.find(c => String(c.id) === String(chatId));
        if (existing) Object.assign(existing, identity);
        else this.chats.push({ id: chatId, last_message: preview, timestamp: new Date().toISOString(), ...identity });
        this._miniMutationVersion = (this._miniMutationVersion || 0) + 1;
        return chatId;
    }

    async createNewChat() {
        if (this._creatingSidebarChat) return null;
        this._creatingSidebarChat = true;
        const navigation = this._miniNavigationVersion || 0;
        try {
            const chatId = await this._allocateSidebarChat();
            this.renderChats(this.chats);
            if ((this._miniNavigationVersion || 0) !== navigation) return chatId;
            await this.openChat(chatId);
            return chatId;
        } finally { this._creatingSidebarChat = false; }
    }

    startNewChat() {
        this._miniNavigationVersion = (this._miniNavigationVersion || 0) + 1;
        // Сохраняем черновик поля ввода уходящего чата, чтобы недописанный
        // текст не потерялся при переходе на стартовый экран.
        this._saveInputDraft(this.currentChat);

        // ВАРИАНТ 2: сокет активного чата закрываем ТОЛЬКО если он не стримит.
        // Если чат ещё генерит ответ — оставляем его сокет открытым, пусть
        // достримит в фоне (this._streams[chatId] живёт, узел откреплён при
        // openChat). При возврате в тот чат _reattachBackgroundStream покажет.
        const cur = this.currentChat != null ? String(this.currentChat) : null;
        if (cur) {
            const st = this._getStream(cur);
            const sock = this._sockets[cur];
            const streaming = !!(st && (st.streamingActive || st.pendingBotEl));
            // ВАРИАНТ 2: если чат ещё стримит — открепляем его узел ответа из
            // ленты (сейчас она очистится), но сокет/стрим НЕ трогаем — пусть
            // достримит в фоне. При возврате _reattachBackgroundStream вернёт.
            if (st && st.pendingBotEl && st.pendingBotEl.parentNode) {
                st.pendingBotEl.parentNode.removeChild(st.pendingBotEl);
            }
            if (sock && !streaming) {
                sock._intentionalClose = true;
                sock.close();
                delete this._sockets[cur];
            }
            // Запоминаем, что этот чат ещё в работе — чтобы при возврате
            // мгновенно поднять стоп-кнопку (как в openChat).
            if (streaming || this._runState === 'running') {
                if (!this._chatStatuses) this._chatStatuses = {};
                const mainStatusEl = document.getElementById('agent-status-indicator');
                this._chatStatuses[cur] = {
                    main: mainStatusEl?.querySelector('.status-text')?.textContent || '',
                    subagents: this.subagentStates ? { ...this.subagentStates } : {},
                    stream: null,
                    running: this._runState === 'running',
                    activeRequestId: this._activeRequestId || null,
                };
            }
        }

        this._resetNoToolsWarn(null);
        this.currentChat = null;
        window.ToolsPanel?.saveUserSettings?.({ active_chat_id: null });

        // Сбрасываем run-UI, чтобы стоп-кнопка/индикатор стримящего чата не
        // «протекли» на стартовый экран. Остановить фоновый стрим можно
        // только вернувшись в его чат.
        this._runState = 'idle';
        this._activeRequestId = null;
        this._botAnswered = false;
        this._loopWaiting = false;
        if (this._reserveTimer) { clearTimeout(this._reserveTimer); this._reserveTimer = null; }
        this._setSendButtonMode('send');

        const msgContainer = this.getMessagesContainer();
        if (msgContainer) {
            msgContainer.innerHTML = '';
            msgContainer.classList.add('hidden');
        }

        document.querySelectorAll('.chat-item').forEach(i => i.classList.remove('active'));
        document.querySelector('.chat-main-inner')?.classList.remove('chat-active');

        // Переключаемся на агента если были на arxiv
        if (this.currentTab !== 'agent') {
            this.switchTab('agent');
        }

        this.renderMessageInput();
        // Восстанавливаем черновик стартового экрана (если был сохранён ранее).
        this._restoreInputDraft(null);
    }

    /* ══════════════════════════════════════════
       MESSAGES
    ══════════════════════════════════════════ */
    async loadMessages(chatId) {
        const PAGE_SIZE = HISTORY_PAGE;
        const key = String(chatId);
        const loadSeq = this._messagesLoadSeq = (this._messagesLoadSeq || 0) + 1;
        const loadStream = this._ensureStream(chatId);
        const turnEpoch = loadStream.turnEpoch || 0;
        this._loadingMessagesChat = key;
        try {
            let res;
            try {
                res = await fetch(`/api/chats/${chatId}/messages?limit=${PAGE_SIZE}&offset=0`, {
                    credentials: 'include',
                    redirect: 'manual'
                });
            } catch (_) {
                this._messagesLoadFailedChat = key;
                return false;
            }
            if (window.__isAuthRedirectOrUnauthorized?.(res)) {
                this._messagesLoadFailedChat = key;
                window.__onAuthSessionExpired?.();
                return false;
            }
            if (!res || !res.ok) {
                this._messagesLoadFailedChat = key;
                return false;
            }
            const data = await res.json();
            if (String(chatId) !== String(this.currentChat) ||
                loadSeq !== this._messagesLoadSeq || (loadStream.turnEpoch || 0) !== turnEpoch) return false; // гонка

            if (this._messagesLoadFailedChat === key) {
                this._messagesLoadFailedChat = null;
            }

            const msgs = data.messages || [];
            // Состояние пагинации по конкретному чату
            this._pagination = {
                chatId,
                pageSize: PAGE_SIZE,
                loaded: msgs.length,
                hasMore: !!data.has_more,
                hasNewer: false,
                oldestId: msgs.length ? msgs[0].id : null,
                newestId: msgs.length ? msgs[msgs.length - 1].id : null,
                loading: false,
                loadingNewer: false,
            };

            this.renderMessages(msgs);
            this._initHistoryScrollLoader();
            window.WsDiff?.init({ transport: 'ws' }).restore(chatId);
            return true;
        } finally {
            if (loadSeq === this._messagesLoadSeq) this._loadingMessagesChat = null;
        }
    }

    async loadMessagesAround(chatId, targetId, radius = 10, opts = {}) {
        const rad = Math.max(1, Number(radius) || 15);
        const key = String(chatId);
        const loadSeq = this._messagesLoadSeq = (this._messagesLoadSeq || 0) + 1;
        const loadStream = this._ensureStream(chatId);
        const turnEpoch = loadStream.turnEpoch || 0;
        this._loadingMessagesChat = key;
        try {
            let res;
            try {
                res = await fetch(
                    `/api/chats/${encodeURIComponent(chatId)}/messages?around_id=${encodeURIComponent(String(targetId))}&radius=${rad}`,
                    {
                        credentials: 'include',
                        redirect: 'manual'
                    }
                );
            } catch (_) {
                this._messagesLoadFailedChat = key;
                return false;
            }
            if (window.__isAuthRedirectOrUnauthorized?.(res)) {
                this._messagesLoadFailedChat = key;
                window.__onAuthSessionExpired?.();
                return false;
            }
            if (!res || !res.ok) {
                this._messagesLoadFailedChat = key;
                return false;
            }
            const data = await res.json();
            if (String(chatId) !== String(this.currentChat) ||
                loadSeq !== this._messagesLoadSeq || (loadStream.turnEpoch || 0) !== turnEpoch) return false;

            if (this._messagesLoadFailedChat === key) {
                this._messagesLoadFailedChat = null;
            }

            const msgs = data.messages || [];
            this._pagination = {
                chatId,
                pageSize: rad,
                loaded: msgs.length,
                hasMore: !!data.has_more,
                hasNewer: !!data.has_newer,
                oldestId: msgs.length ? msgs[0].id : null,
                newestId: msgs.length ? msgs[msgs.length - 1].id : null,
                loading: false,
                loadingNewer: false,
            };

            this.renderMessages(msgs, { scrollToBottom: false });
            this._initHistoryScrollLoader();

            const container = this.getMessagesContainer();
            if (container) {
                const resolvedMsgId = data.target_message_id || targetId;
                const resolvedDbId = opts?.dbId || data.target_id || targetId;
                const targetEl = this._findMessageElement(container, resolvedMsgId, resolvedDbId);
                if (targetEl) {
                    this._scrollToAndHighlightMessage(targetEl, { immediate: true });
                } else {
                    container.scrollTop = container.scrollHeight;
                }
            }
            return true;
        } finally {
            if (loadSeq === this._messagesLoadSeq) this._loadingMessagesChat = null;
        }
    }

    _findMessageElement(container, messageId, dbId) {
        if (!container) return null;
        const candidates = [];
        if (messageId != null && String(messageId).trim() !== '') {
            candidates.push(String(messageId).trim());
        }
        if (dbId != null && String(dbId).trim() !== '' && !candidates.includes(String(dbId).trim())) {
            candidates.push(String(dbId).trim());
        }
        for (const idVal of candidates) {
            const safe = (typeof CSS !== 'undefined' && CSS.escape)
                ? CSS.escape(idVal)
                : idVal.replace(/["\\]/g, '\\$&');
            const found = container.querySelector(
                `.user-message-wrapper[data-message-id="${safe}"], .user-message-wrapper[data-id="${safe}"], .agent-message[data-message-id="${safe}"], .agent-message[data-id="${safe}"]`
            );
            if (found) return found;
        }
        return null;
    }

    _scrollToAndHighlightMessage(el, opts = {}) {
        if (!el) return;
        const container = this.getMessagesContainer();
        const highlightNode = el.classList.contains('user-message-wrapper')
            ? (el.querySelector('.user-message') || el)
            : el;

        const doScroll = (behavior) => {
            try {
                el.scrollIntoView({ behavior, block: 'center' });
            } catch (_) {
                if (container) {
                    const top = el.offsetTop - Math.max(40, (container.clientHeight - el.offsetHeight) / 2);
                    container.scrollTop = Math.max(0, top);
                }
            }
        };

        if (opts?.immediate) {
            doScroll('auto');
            requestAnimationFrame(() => {
                doScroll('auto');
            });
        } else {
            doScroll('smooth');
        }

        if (highlightNode) {
            highlightNode.classList.remove('search-jump-highlight');
            void highlightNode.offsetWidth;
            highlightNode.classList.add('search-jump-highlight');
            if (highlightNode._searchHighlightTimer) {
                clearTimeout(highlightNode._searchHighlightTimer);
            }
            highlightNode._searchHighlightTimer = setTimeout(() => {
                highlightNode.classList.remove('search-jump-highlight');
            }, 2400);
        }
    }

    async navigateToSearchMessage(chatId, { messageId = null, dbId = null } = {}) {
        if (!chatId) return;
        const targetChatId = String(chatId).trim();
        if (!targetChatId) return;

        const isSameChat = String(this.currentChat ?? '') === targetChatId;
        if (isSameChat) {
            if (this.currentTab !== 'agent') {
                this.switchTab('agent');
                const titleEl = document.getElementById('main-title');
                if (titleEl) titleEl.textContent = 'Агент';
            }
            const container = this.getMessagesContainer();
            const existingEl = this._findMessageElement(container, messageId, dbId);
            if (existingEl) {
                this._scrollToAndHighlightMessage(existingEl, { immediate: false });
                return;
            }
            const targetKey = messageId || dbId;
            if (targetKey) {
                await this.loadMessagesAround(targetChatId, targetKey, 15, { dbId });
                return;
            }
        }

        await this.openChat(targetChatId, {
            targetMessageId: messageId || dbId || null,
            targetDbId: dbId || null,
            radius: 15,
        });
    }

    async _syncMissedMessages(chatId) {
        if (!chatId || window.__authSessionExpired) return;
        const key = String(chatId);
        if (String(this._sendingInFlightChat) === key) return;
        if (String(this.currentChat) !== key || this._loadingMessagesChat === key) return;
        if (this._pagination && String(this._pagination.chatId) === key && this._pagination.hasNewer) return;

        const container = this.getMessagesContainer();
        if (!container) return;

        const existingNodes = container.querySelectorAll('.user-message-wrapper, .agent-message[data-id]');
        if (this._messagesLoadFailedChat === key || existingNodes.length === 0) {
            await this.loadMessages(chatId);
            return;
        }

        let res;
        try {
            res = await fetch(`/api/chats/${chatId}/messages?limit=${HISTORY_PAGE}&offset=0`, {
                credentials: 'include',
                redirect: 'manual'
            });
        } catch (_) {
            return;
        }
        if (window.__isAuthRedirectOrUnauthorized?.(res)) {
            window.__onAuthSessionExpired?.();
            return;
        }
        if (!res || !res.ok) return;

        const data = await res.json();
        if (String(this.currentChat) !== key) return;
        const serverMsgs = Array.isArray(data?.messages) ? data.messages : [];
        if (!serverMsgs.length) return;

        const hasMessageInDom = (msg) => {
            if (msg.id != null) {
                const byId = container.querySelector(
                    `[data-id="${msg.id}"], [data-message-id="${msg.id}"]`
                );
                if (byId) return true;
            }
            if (msg.message_id) {
                const byUuid = container.querySelector(
                    `[data-id="${msg.message_id}"], [data-message-id="${msg.message_id}"]`
                );
                if (byUuid) return true;
            }
            if (!msg.is_from_bot && msg.message) {
                const normTarget = String(msg.message).replace(/\s+/g, ' ').trim();
                const wrappers = container.querySelectorAll('.user-message-wrapper');
                for (const w of wrappers) {
                    const txtEl = w.querySelector('.user-message .message-text, .user-message');
                    const normEl = (txtEl?.textContent || '').replace(/\s+/g, ' ').trim();
                    if (normEl && normTarget && normEl === normTarget) {
                        if (msg.id != null) w.dataset.messageId = String(msg.id);
                        if (msg.message_id) w.dataset.id = String(msg.message_id);
                        return true;
                    }
                }
            }
            return false;
        };

        const missing = serverMsgs.filter(m => {
            if (hasMessageInDom(m)) return false;
            // Если стрим ещё не завершён, но message_id уже записан — тоже пропускаем
            const st = this._getStream(key);
            if (st?.pendingBotEl && st.pendingBotEl.dataset.messageId && m.message_id &&
                String(st.pendingBotEl.dataset.messageId) === String(m.message_id)) return false;
            return true;
        });
        if (!missing.length) return;

        missing.forEach(msg => this.addMessage(msg, false));
        const st = this._getStream(key);
        if (st && st.pendingBotEl && st.pendingBotEl.parentNode === container) {
            this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
        }
        if (this._pagination && String(this._pagination.chatId) === key) {
            this._pagination.loaded = Math.max(this._pagination.loaded || 0, serverMsgs.length);
        }
        container.scrollTop = container.scrollHeight;
    }

    renderMessages(messages, opts = {}) {
        const scrollToBottom = opts?.scrollToBottom !== false;
        const container = this.getMessagesContainer();
        if (!container) return;
        const liveStream = this._getStream(this.currentChat);
        const keepLive = liveStream?.pendingBotEl && liveStream.streamingActive && !liveStream.streamDone;
        container.innerHTML = '';
        const prevSuppress = this._suppressHistoryAutoScroll;
        this._suppressHistoryAutoScroll = !scrollToBottom;
        try {
            messages.forEach(msg => this.addMessage(msg, false));
        } finally {
            this._suppressHistoryAutoScroll = prevSuppress;
        }
        if (scrollToBottom) {
            container.scrollTop = container.scrollHeight;
        }
        // History refresh must not leave the live turn streaming into detached DOM.
        if (keepLive) this._reattachBackgroundStream(this.currentChat);
        this._initMessagesFade(container);
        container._syncFade && container._syncFade();
    }

    /**
     * Дозагрузка более старых сообщений (head) при скролле вверх.
     */
    async loadOlderMessages() {
        const p = this._pagination;
        if (!p || p.loading || !p.hasMore) return;
        if (String(p.chatId) !== String(this.currentChat)) return;

        const container = this.getMessagesContainer();
        if (!container) return;

        p.loading = true;

        const prevScrollHeight = container.scrollHeight;
        const prevScrollTop = container.scrollTop;

        try {
            const url = p.oldestId != null
                ? `/api/chats/${encodeURIComponent(p.chatId)}/messages?limit=${p.pageSize}&before_id=${encodeURIComponent(p.oldestId)}`
                : `/api/chats/${encodeURIComponent(p.chatId)}/messages?limit=${p.pageSize}&offset=${p.loaded}`;
            const res = await fetch(url, { credentials: 'include' });
            if (!res.ok) { p.loading = false; return; }
            const data = await res.json();
            if (String(p.chatId) !== String(this.currentChat)) return;

            const older = data.messages || [];
            if (!older.length) {
                p.hasMore = false;
                p.loading = false;
                return;
            }

            const buffer = document.createDocumentFragment();
            const staging = document.createElement('div');
            older.forEach(msg => this._renderMessageInto(staging, msg));
            while (staging.firstChild) buffer.appendChild(staging.firstChild);
            container.insertBefore(buffer, container.firstChild);

            p.loaded += older.length;
            if (older[0]?.id != null) {
                p.oldestId = older[0].id;
            }
            p.hasMore = !!data.has_more;

            const newScrollHeight = container.scrollHeight;
            container.scrollTop = prevScrollTop + (newScrollHeight - prevScrollHeight);
        } catch (e) {
            console.error('[pagination] loadOlderMessages error', e);
        } finally {
            p.loading = false;
        }
        this._fillHistoryViewport();
    }

    /* Страница истории маленькая (HISTORY_PAGE): если она не заполнила экран, скролла нет
       и верхний триггер дозагрузки не сработает — догружаем, пока лента не станет выше окна. */
    _fillHistoryViewport() {
        const p = this._pagination, c = this.getMessagesContainer();
        if (!p || !c || p.loading || !p.hasMore || String(p.chatId) !== String(this.currentChat)) return;
        if (!c.clientHeight) return;   // лента скрыта: высоты нет, иначе выкачаем всю историю
        if (c.scrollHeight - c.clientHeight < 160) requestAnimationFrame(() => this.loadOlderMessages());
    }

    /**
     * Дозагрузка более новых сообщений (tail) при скролле вниз после прыжка из поиска.
     */
    async loadNewerMessages() {
        const p = this._pagination;
        if (!p || p.loadingNewer || !p.hasNewer || p.newestId == null) return;
        if (String(p.chatId) !== String(this.currentChat)) return;

        const container = this.getMessagesContainer();
        if (!container) return;

        p.loadingNewer = true;

        try {
            const url = `/api/chats/${encodeURIComponent(p.chatId)}/messages?limit=${p.pageSize}&after_id=${encodeURIComponent(p.newestId)}`;
            const res = await fetch(url, { credentials: 'include' });
            if (!res.ok) { p.loadingNewer = false; return; }
            const data = await res.json();
            if (String(p.chatId) !== String(this.currentChat)) return;

            const newer = data.messages || [];
            if (!newer.length) {
                p.hasNewer = false;
                p.loadingNewer = false;
                return;
            }

            const prevSuppress = this._suppressHistoryAutoScroll;
            this._suppressHistoryAutoScroll = true;
            try {
                newer.forEach(msg => this.addMessage(msg, false));
            } finally {
                this._suppressHistoryAutoScroll = prevSuppress;
            }

            p.loaded += newer.length;
            const lastMsg = newer[newer.length - 1];
            if (lastMsg?.id != null) {
                p.newestId = lastMsg.id;
            }
            p.hasNewer = !!data.has_newer;
            container._syncFade && container._syncFade();
        } catch (e) {
            console.error('[pagination] loadNewerMessages error', e);
        } finally {
            p.loadingNewer = false;
        }
    }

    /**
     * Рендерит одно сообщение из истории в произвольный контейнер
     * (используется для вставки старых сообщений сверху).
     */
    _renderMessageInto(targetContainer, message) {
        const origGetter = this.getMessagesContainer;
        this.getMessagesContainer = () => targetContainer;
        try {
            this.addMessage(message, false);
        } finally {
            this.getMessagesContainer = origGetter;
        }
    }

    _initHistoryScrollLoader() {
        const container = this.getMessagesContainer();
        if (!container) return;
        requestAnimationFrame(() => this._fillHistoryViewport());
        if (container._historyLoaderBound) return;
        container._historyLoaderBound = true;

        let ticking = false;
        container.addEventListener('scroll', () => {
            if (ticking) return;
            ticking = true;
            requestAnimationFrame(() => {
                ticking = false;
                if (container.scrollTop < 120) {
                    this.loadOlderMessages();
                }
                const distFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
                if (distFromBottom < 140) {
                    this.loadNewerMessages();
                }
            });
        }, { passive: true });
    }

    /* ══════════════════════════════════════════
       STRUCTURED UI (InteractivePoll / AskUserQuestion)
    ══════════════════════════════════════════ */
    _tryParseComponentJson(raw) {
        if (!raw || typeof raw !== 'string') return null;
        const trimmed = raw.trim();
        if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null;
        try {
            const obj = JSON.parse(trimmed);
            if (!obj || typeof obj !== 'object') return null;
            const comp = String(obj.component || obj.type || '').trim().toLowerCase();
            const opts = Array.isArray(obj.options) ? obj.options : (Array.isArray(obj.choices) ? obj.choices : null);
            if ((comp === 'interactivepoll' || comp === 'askuserquestion' || comp === 'poll') && opts && opts.length > 0) {
                return { component: 'InteractivePoll', data: { ...obj, options: opts } };
            }
            if (window.GenerativeUI && typeof window.GenerativeUI.tryParseComponentJson === 'function') {
                const genParsed = window.GenerativeUI.tryParseComponentJson(trimmed);
                if (genParsed) return genParsed;
            }
        } catch (_) {}
        return null;
    }

    _extractBalancedJsonObjects(text) {
        const results = [];
        let i = 0;
        const n = text.length;
        while (i < n) {
            const start = text.indexOf('{', i);
            if (start === -1) break;
            let depth = 0, inStr = false, esc = false, end = -1;
            for (let j = start; j < n; j++) {
                const ch = text[j];
                if (inStr) {
                    if (esc) { esc = false; }
                    else if (ch === '\\') { esc = true; }
                    else if (ch === '"') { inStr = false; }
                } else {
                    if (ch === '"') inStr = true;
                    else if (ch === '{') depth++;
                    else if (ch === '}') {
                        depth--;
                        if (depth === 0) { end = j; break; }
                    }
                }
            }
            if (end !== -1) {
                const candidate = text.slice(start, end + 1);
                const parsed = this._tryParseComponentJson(candidate);
                if (parsed) {
                    results.push({ start, end: end + 1, parsed });
                    i = end + 1;
                    continue;
                }
            }
            i = start + 1;
        }
        return results;
    }

    _extractStructuredSegments(text) {
        const src = String(text || '');
        const segments = [];
        const fenceRe = /```(?:json)?\s*([\s\S]*?)```/gi;
        let lastIdx = 0;
        let m;

        const pushPlainOrInlineJson = (chunk) => {
            if (!chunk) return;
            const inlineMatches = this._extractBalancedJsonObjects(chunk);
            if (!inlineMatches.length) {
                if (chunk.trim()) segments.push({ kind: 'md', text: chunk });
                return;
            }
            let cur = 0;
            for (const hit of inlineMatches) {
                const before = chunk.slice(cur, hit.start);
                if (before.trim()) segments.push({ kind: 'md', text: before });
                segments.push({ kind: 'component', component: hit.parsed.component, data: hit.parsed.data });
                cur = hit.end;
            }
            const after = chunk.slice(cur);
            if (after.trim()) segments.push({ kind: 'md', text: after });
        };

        while ((m = fenceRe.exec(src)) !== null) {
            const parsed = this._tryParseComponentJson(m[1]);
            if (parsed) {
                pushPlainOrInlineJson(src.slice(lastIdx, m.index));
                segments.push({ kind: 'component', component: parsed.component, data: parsed.data });
                lastIdx = m.index + m[0].length;
            }
        }
        pushPlainOrInlineJson(src.slice(lastIdx));
        return segments;
    }

    /* Рассуждения приходят плоским текстом (agent_service снимает markdown),
       поэтому одиночный перенос — это строка, а не пробел внутри абзаца. */
    _reasoningHtml(text) {
        const raw = String(text || '');
        if (typeof marked !== 'undefined' && marked && typeof marked.parse === 'function') {
            try { return marked.parse(raw, { breaks: true, gfm: true }); } catch (_) {}
        }
        return this._parseMarkdown(raw);
    }

    _parseMarkdown(mdText) {
        const raw = String(mdText || '');
        if (typeof marked !== 'undefined' && marked && typeof marked.parse === 'function') {
            try { return marked.parse(raw); } catch (_) {}
        }
        return raw
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/\n/g, '<br>');
    }

    _renderSafeMarkdownHtml(mdText) {
        const math = window.MathRender ? window.MathRender.mathProtect(mdText) : { text: mdText, items: [] };
        let html = this._parseMarkdown(math.text);
        if (typeof DOMPurify !== 'undefined') {
            html = DOMPurify.sanitize(html, {
                ADD_TAGS: ['table', 'thead', 'tbody', 'tr', 'th', 'td'],
                ADD_ATTR: ['colspan', 'rowspan', 'align']
            });
        }
        if (window.MathRender && math.items && math.items.length) {
            html = window.MathRender.mathRestoreHtml(html, math.items);
            requestAnimationFrame(() => window.MathRender.renderMathInElement(document.body));
        }
        const tmp = document.createElement('div');
        tmp.innerHTML = html;
        tmp.querySelectorAll('a[href]').forEach(a => {
            a.setAttribute('target', '_blank');
            a.setAttribute('rel', 'noopener noreferrer');
        });
        return tmp.innerHTML;
    }

    _createInteractivePollEl(data, meta = {}) {
        this._pollSeq = (this._pollSeq || 0) + 1;
        const uid = `_chat_poll_${this._pollSeq}_`;
        const botMessageId = String(meta.botMessageId || '').trim();
        const pollIndex = Number(meta.pollIndex ?? 0);
        const savedAnswer = meta.savedAnswer || null;
        const titleText = String(data.title || data.question || data.prompt || 'Выберите вариант').trim();
        const rawOpts = Array.isArray(data.options) ? data.options : [];
        const options = rawOpts.map((opt) => {
            if (typeof opt === 'string') return { label: opt, value: opt, description: '' };
            if (opt && typeof opt === 'object') {
                const lbl = String(opt.label || opt.title || opt.text || opt.value || '').trim();
                const val = String(opt.value || lbl).trim();
                const desc = opt.description ? String(opt.description).trim() : '';
                return { label: lbl, value: val, description: desc };
            }
            return { label: String(opt), value: String(opt), description: '' };
        }).filter(o => o.label);

        const allowCustom = data.allowCustom !== false;
        const placeholder = String(data.placeholder || 'Something else');
        const skipLabel = String(data.skipLabel || 'Skip');
        const sendLabel = String(data.sendLabel || 'Send');

        const root = document.createElement('div');
        root.setAttribute('data-cds', 'AskUserQuestion');
        root.setAttribute('data-gen-component', 'InteractivePoll');
        root.setAttribute('data-gen-state', 'rendered');
        root.setAttribute('role', 'region');
        root.setAttribute('aria-labelledby', `${uid}label`);
        root.tabIndex = -1;
        root.className = 'ed-poll';
        if (botMessageId) root.dataset.botMessageId = botMessageId;
        root.dataset.pollIndex = String(pollIndex);

        const header = document.createElement('div');
        header.className = 'ed-poll-header';

        const h2 = document.createElement('h2');
        h2.id = `${uid}label`;
        h2.tabIndex = -1;
        h2.className = 'ed-poll-title';
        h2.textContent = titleText;

        const minBtn = document.createElement('button');
        minBtn.type = 'button';
        minBtn.className = 'ed-poll-min-btn';
        minBtn.setAttribute('aria-label', 'Minimize');
        minBtn.title = 'Свернуть / развернуть';
        minBtn.innerHTML = `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3.5 6L8 10.5L12.5 6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        minBtn.addEventListener('click', () => {
            root.classList.toggle('is-minimized');
        });

        header.append(h2, minBtn);

        const bodyWrap = document.createElement('div');
        bodyWrap.className = 'ed-poll-body';
        const bodyInner = document.createElement('div');
        bodyInner.className = 'ed-poll-body-inner';
        const scrollBox = document.createElement('div');
        scrollBox.className = 'ed-poll-scroll';

        const listEl = document.createElement('div');
        listEl.setAttribute('role', 'listbox');
        listEl.setAttribute('aria-labelledby', `${uid}label`);
        listEl.tabIndex = -1;
        listEl.className = 'ed-poll-list';

        let answered = false;
        const optionButtons = [];
        let otherInput = null;
        let actionBtn = null;
        let actionBtnText = null;

        const markLockedUI = (selectedBtn) => {
            answered = true;
            root.classList.add('is-answered');
            optionButtons.forEach((b) => {
                b.disabled = true;
                if (b === selectedBtn) {
                    b.classList.add('is-selected');
                    b.setAttribute('aria-selected', 'true');
                    const trail = b.querySelector('.ed-poll-opt-trail');
                    if (trail) {
                        trail.innerHTML = `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3.5 8.5L6.5 11.5L12.5 4.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
                    }
                }
            });
            if (otherInput) otherInput.disabled = true;
            if (actionBtn) actionBtn.disabled = true;
        };

        const lockAndSubmit = (selectedBtn, valueToSend, extra = {}) => {
            if (answered) return;
            if (this._runState && this._runState !== 'idle') return;
            markLockedUI(selectedBtn);
            const currentBotMsgId = root.dataset.botMessageId
                || root.closest('.agent-message')?.dataset?.messageId
                || root.closest('.agent-message')?.dataset?.id
                || botMessageId
                || '';
            const pollAnswerMeta = currentBotMsgId ? {
                bot_message_id: String(currentBotMsgId),
                poll_index: pollIndex,
                selected_index: extra.selectedIndex ?? null,
                selected_value: valueToSend,
                is_custom: !!extra.isCustom,
                is_skipped: !!extra.isSkipped,
                title: titleText,
            } : null;
            this.sendMessage(valueToSend, pollAnswerMeta);
        };

        options.forEach((opt, idx) => {
            const item = document.createElement('div');
            item.className = 'ed-poll-item';

            const btn = document.createElement('button');
            btn.type = 'button';
            btn.id = `${uid}item-${idx}`;
            btn.setAttribute('role', 'option');
            btn.setAttribute('aria-selected', 'false');
            btn.tabIndex = idx === 0 ? 0 : -1;
            btn.className = 'ed-poll-opt';
            btn.dataset.optLabel = opt.label;
            btn.dataset.optValue = opt.value;

            const badge = document.createElement('span');
            badge.className = 'ed-poll-badge';
            badge.setAttribute('aria-hidden', 'true');
            badge.textContent = String(idx + 1);

            const content = document.createElement('span');
            content.className = 'ed-poll-opt-content';
            const labelSpan = document.createElement('span');
            labelSpan.className = 'ed-poll-opt-label';
            labelSpan.textContent = opt.label;
            content.appendChild(labelSpan);

            if (opt.description) {
                const descSpan = document.createElement('span');
                descSpan.className = 'ed-poll-opt-desc';
                descSpan.textContent = opt.description;
                content.appendChild(descSpan);
            }

            const trail = document.createElement('span');
            trail.className = 'ed-poll-opt-trail';
            trail.setAttribute('aria-hidden', 'true');
            trail.innerHTML = `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M6 3.5L10.5 8 6 12.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

            btn.append(badge, content, trail);

            btn.addEventListener('click', () => {
                lockAndSubmit(btn, opt.value, { selectedIndex: idx, isCustom: false, isSkipped: false });
            });

            btn.addEventListener('keydown', (e) => {
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    e.preventDefault();
                    const dir = e.key === 'ArrowDown' ? 1 : -1;
                    const nextIdx = (idx + dir + optionButtons.length) % optionButtons.length;
                    optionButtons.forEach((b, i) => { b.tabIndex = i === nextIdx ? 0 : -1; });
                    optionButtons[nextIdx]?.focus();
                }
            });

            const divider = document.createElement('div');
            divider.className = 'ed-poll-divider';
            divider.setAttribute('aria-hidden', 'true');

            item.append(btn, divider);
            listEl.appendChild(item);
            optionButtons.push(btn);
        });

        scrollBox.appendChild(listEl);

        if (allowCustom) {
            const otherWrap = document.createElement('div');
            otherWrap.className = 'ed-poll-other';

            const otherDivider = document.createElement('div');
            otherDivider.className = 'ed-poll-divider';
            otherDivider.setAttribute('aria-hidden', 'true');

            const form = document.createElement('form');
            form.className = 'ed-poll-other-form';

            const label = document.createElement('label');
            label.className = 'ed-poll-other-label';

            const otherBadge = document.createElement('span');
            otherBadge.className = 'ed-poll-badge ed-poll-other-badge';
            otherBadge.setAttribute('aria-hidden', 'true');
            otherBadge.innerHTML = `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M11.2 2.5a1.4 1.4 0 0 1 2 2L5.5 12.2l-2.8.7.7-2.8L11.2 2.5Z" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

            otherInput = document.createElement('input');
            otherInput.type = 'text';
            otherInput.className = 'ed-poll-other-input';
            otherInput.placeholder = placeholder;
            otherInput.setAttribute('aria-label', placeholder);
            otherInput.value = '';

            actionBtn = document.createElement('button');
            actionBtn.type = 'button';
            actionBtn.setAttribute('data-cds', 'Button');
            actionBtn.setAttribute('data-size', 'sm');
            actionBtn.className = 'ed-poll-action-btn';
            actionBtnText = document.createElement('span');
            actionBtnText.textContent = skipLabel;
            actionBtn.appendChild(actionBtnText);

            const updateActionBtn = () => {
                const hasVal = otherInput.value.trim().length > 0;
                actionBtnText.textContent = hasVal ? sendLabel : skipLabel;
                actionBtn.classList.toggle('is-primary', hasVal);
            };

            otherInput.addEventListener('input', updateActionBtn);

            const submitOtherOrSkip = () => {
                if (answered) return;
                const customVal = otherInput.value.trim();
                if (customVal) {
                    lockAndSubmit(null, customVal, { selectedIndex: null, isCustom: true, isSkipped: false });
                } else {
                    lockAndSubmit(
                        null,
                        'Пропустить опрос — выбери оптимальный вариант на своё усмотрение.',
                        { selectedIndex: null, isCustom: false, isSkipped: true }
                    );
                }
            };

            form.addEventListener('submit', (e) => {
                e.preventDefault();
                submitOtherOrSkip();
            });

            actionBtn.addEventListener('click', (e) => {
                e.preventDefault();
                submitOtherOrSkip();
            });

            label.append(otherBadge, otherInput, actionBtn);
            form.appendChild(label);
            otherWrap.append(otherDivider, form);
            scrollBox.appendChild(otherWrap);
        } else {
            const lastDiv = listEl.lastElementChild?.querySelector('.ed-poll-divider');
            if (lastDiv) lastDiv.remove();
        }

        root._applySavedAnswer = (ans) => {
            if (answered || !ans || typeof ans !== 'object') return;
            const selIdx = ans.selected_index != null ? Number(ans.selected_index) : null;
            const selVal = String(ans.selected_value || '').trim();
            if (selIdx != null && optionButtons[selIdx]) {
                markLockedUI(optionButtons[selIdx]);
                return;
            }
            if (!ans.is_custom && !ans.is_skipped && selVal) {
                const matched = optionButtons.find(
                    b => b.dataset.optValue === selVal || b.dataset.optLabel === selVal
                );
                if (matched) {
                    markLockedUI(matched);
                    return;
                }
            }
            if (ans.is_custom && otherInput && selVal) {
                otherInput.value = selVal;
                if (actionBtnText) actionBtnText.textContent = sendLabel;
                if (actionBtn) actionBtn.classList.add('is-primary');
            }
            markLockedUI(null);
        };

        root._syncWithUserReply = (replyText) => {
            if (answered) return;
            const norm = String(replyText || '').trim();
            if (!norm) return;
            const matchedBtn = optionButtons.find(
                b => b.dataset.optValue === norm || b.dataset.optLabel === norm
            );
            if (matchedBtn) {
                markLockedUI(matchedBtn);
            } else {
                if (otherInput && !norm.startsWith('Пропустить опрос')) {
                    otherInput.value = norm;
                    if (actionBtnText) actionBtnText.textContent = sendLabel;
                    if (actionBtn) actionBtn.classList.add('is-primary');
                }
                markLockedUI(null);
            }
        };

        if (savedAnswer) {
            root._applySavedAnswer(savedAnswer);
        }

        bodyInner.appendChild(scrollBox);
        bodyWrap.appendChild(bodyInner);
        root.append(header, bodyWrap);
        return root;
    }

    _renderBotStructuredContent(containerEl, rawText, meta = {}) {
        if (!containerEl) return;
        const src = String(rawText || '');
        const isStreaming = !!meta.isStreaming;
        const segments = window.GenerativeUI && typeof window.GenerativeUI.extractStructuredSegments === 'function'
            ? window.GenerativeUI.extractStructuredSegments(src, (r) => this._tryParseComponentJson(r), { isStreaming })
            : this._extractStructuredSegments(src);

        const hasSpecial = segments.some(s => s.kind === 'component' || s.kind === 'skeleton');
        const hadStructuredNodes = !!containerEl.querySelector(':scope > [data-seg-kind]');

        if (!hasSpecial && !hadStructuredNodes && !isStreaming) {
            if (src.trimStart().startsWith('<')) {
                let html = src;
                if (typeof DOMPurify !== 'undefined') html = DOMPurify.sanitize(html, {
                    ADD_TAGS: ['table','thead','tbody','tr','th','td'],
                    ADD_ATTR: ['colspan','rowspan','align']
                });
                const tmp = document.createElement('div');
                tmp.innerHTML = html;
                tmp.querySelectorAll('a[href]').forEach(a => {
                    a.setAttribute('target', '_blank');
                    a.setAttribute('rel', 'noopener noreferrer');
                });
                containerEl.innerHTML = tmp.innerHTML;
            } else {
                containerEl.innerHTML = this._renderSafeMarkdownHtml(src);
            }
            return;
        }

        const botMessageId = String(meta.botMessageId || '').trim();
        const pollAnswers = Array.isArray(meta.pollAnswers) ? meta.pollAnswers : [];
        let pollIdx = 0;

        const existingNodes = [...containerEl.querySelectorAll(':scope > [data-seg-kind]')];
        [...containerEl.childNodes].forEach(node => {
            if (node.nodeType === Node.TEXT_NODE) {
                node.remove();
            } else if (node.nodeType === Node.ELEMENT_NODE) {
                if (!node.hasAttribute('data-seg-kind') &&
                    !node.classList.contains('fa-bot-files') &&
                    !node.classList.contains('message-actions') &&
                    !node.classList.contains('reasoning-live') &&
                    !node.classList.contains('live-block') &&
                    !node.classList.contains('reasoning-block') &&
                    !node.classList.contains('wsd')) {
                    node.remove();
                }
            }
        });

        const firstSystemNode = containerEl.querySelector(':scope > .fa-bot-files, :scope > .message-actions, :scope > .reasoning-live');

        for (let i = 0; i < segments.length; i++) {
            const seg = segments[i];
            const curNode = existingNodes[i] || null;

            if (seg.kind === 'md') {
                if (curNode && curNode.dataset.segKind === 'md') {
                    if (curNode._rawMd !== seg.text) {
                        curNode.innerHTML = this._renderSafeMarkdownHtml(seg.text);
                        curNode._rawMd = seg.text;
                    }
                } else {
                    const mdBlock = document.createElement('div');
                    mdBlock.className = 'bot-md-segment';
                    mdBlock.dataset.segKind = 'md';
                    mdBlock._rawMd = seg.text;
                    mdBlock.innerHTML = this._renderSafeMarkdownHtml(seg.text);
                    if (curNode) containerEl.replaceChild(mdBlock, curNode);
                    else containerEl.insertBefore(mdBlock, firstSystemNode);
                }
            } else if (seg.kind === 'skeleton') {
                if (curNode && curNode.dataset.segKind === 'skeleton' && window.GenerativeUI && window.GenerativeUI.updateSkeletonEl) {
                    window.GenerativeUI.updateSkeletonEl(curNode, seg);
                } else {
                    const skelEl = window.GenerativeUI ? window.GenerativeUI.createSkeletonEl(seg) : document.createElement('div');
                    skelEl.dataset.segKind = 'skeleton';
                    if (curNode) containerEl.replaceChild(skelEl, curNode);
                    else containerEl.insertBefore(skelEl, firstSystemNode);
                }
            } else if (seg.kind === 'component') {
                let curIdx = 0;
                if (seg.component === 'InteractivePoll' || seg.component === 'AskUserQuestion' || seg.component === 'poll') {
                    curIdx = pollIdx++;
                }
                const savedAnswer = pollAnswers.find(a => Number(a.poll_index || 0) === curIdx) || null;
                const segKey = seg.component + ':' + (seg.rawKey || JSON.stringify(seg.data));

                if (curNode && curNode.dataset.segKind === 'component' && curNode._segKey === segKey) {
                    if (seg.component === 'InteractivePoll' || seg.component === 'AskUserQuestion' || seg.component === 'poll') {
                        if (botMessageId) curNode.dataset.botMessageId = botMessageId;
                        if (savedAnswer && typeof curNode._applySavedAnswer === 'function') {
                            curNode._applySavedAnswer(savedAnswer);
                        }
                    }
                } else {
                    let compEl = null;
                    if (seg.component === 'InteractivePoll' || seg.component === 'AskUserQuestion' || seg.component === 'poll') {
                        compEl = this._createInteractivePollEl(seg.data, {
                            botMessageId,
                            pollIndex: curIdx,
                            savedAnswer,
                        });
                    } else if (window.GenerativeUI && window.GenerativeUI.isGenerativeComponent(seg.component)) {
                        compEl = window.GenerativeUI.createBlockEl(seg.data);
                    } else {
                        compEl = document.createElement('div');
                    }
                    compEl.dataset.segKind = 'component';
                    compEl._segKey = segKey;
                    if (curNode && curNode.dataset.segKind === 'skeleton') {
                        compEl.classList.add('gen-ui-blk--appear');
                    }
                    if (curNode) containerEl.replaceChild(compEl, curNode);
                    else containerEl.insertBefore(compEl, firstSystemNode);
                }
            }
        }

        for (let i = segments.length; i < existingNodes.length; i++) {
            existingNodes[i].remove();
        }
    }

    addMessage(message, scroll = true, animate = false) {
        const container = this.getMessagesContainer();
        if (!container) return;

        const isBot        = message.is_from_bot;
        const hasFiles     = Array.isArray(message.files) && message.files.length > 0;
        const hasUserFiles = !isBot && hasFiles;
        const emptyNotice  = isBot
            ? (hasFiles ? '' : 'Агент завершил шаг без текстового ответа — попробуйте повторить или уточнить запрос.')
            : (hasUserFiles ? '' : 'Сообщение без текста');
        const rawContent   = (message.message && String(message.message).trim()) ? message.message : emptyNotice;
        // Убираем статус-индикатор при ответе бота (через метод, чтобы захватить субагентов)
        if (isBot) this._clearAllStatuses();

        const messageEl = document.createElement('div');
        messageEl.className = isBot ? 'agent-message' : 'user-message';

        let content = rawContent;
        if (rawContent.trimStart().startsWith('<')) {
            content = rawContent; // уже HTML — не трогаем
        } else {
            content = this._parseMarkdown(rawContent);
        }
        if (isBot) {
            if (typeof DOMPurify !== 'undefined') content = DOMPurify.sanitize(content);
            // открываем все ссылки в новой вкладке
            const tmp = document.createElement('div');
            tmp.innerHTML = content;
            tmp.querySelectorAll('a').forEach(a => {
                a.setAttribute('target', '_blank');
                a.setAttribute('rel', 'noopener noreferrer');
            });
            content = tmp.innerHTML;
        } else {
            content = this.escapeHtml(rawContent);
        }

        const time = new Date(message.created_at || Date.now())
            .toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

        if (!isBot) {
            // Длинный текст (>1000 символов) сворачиваем в чип-файлик,
            // клик по которому открывает превью в правом сайдбаре.
            // Длинный текст (Claude-style): рендерим обычным текстом,
            // но помечаем как collapsible — CSS обрежет по высоте + mask,
            // а кнопка «Показать больше/Свернуть» развернёт на месте.
            // NB: прикреплённые файлы (чипы) рендерятся НЕ внутри пузыря,
            // а над ним — вставляются в wrapper ниже (см. блок else).
            const TEXT_COLLAPSE_LIMIT = 1000;
            const isLong = rawContent && rawContent.length > TEXT_COLLAPSE_LIMIT;
            const textCls = isLong ? 'message-text message-text--collapsible' : 'message-text';
            const toggleHtml = isLong ? this._renderCollapseToggle() : '';
            messageEl.innerHTML = `<div class="${textCls}">${content}</div>${toggleHtml}<div class="timestamp">${time}</div>`;
        } else {
            messageEl.dataset.id = message.id;
            if (message.message_id) messageEl.dataset.messageId = message.message_id;
            const _botMsgKey = message.message_id || (message.id != null ? String(message.id) : '');
            if (animate) {
                messageEl.innerHTML = '';
                this._streamRenderMessage(messageEl, rawContent, container, message.files, message.message_id);
            } else {
                this._renderBotStructuredContent(messageEl, rawContent, {
                    botMessageId: _botMsgKey,
                    pollAnswers: message.poll_answers || [],
                });
                // Файлы агента из истории — вставляем после текста, перед actions
                if (message.files?.length) {
                    messageEl.appendChild(
                        this._renderBotFiles(message.files, message.message_id)
                    );
                }
            }
            this._removeBotPlaceholder();
        }
        // «Размышления» из истории: вызовы тулов (message.steps) и задачи ответа — у каждого ответа,
        // не только у последнего. Задачи встают узлом графа, отдельной карточки tc-head нет.
        if (isBot && (message.steps?.length || message.tasks?.length) && window.ReasoningRounds?.history) {
            window.ReasoningRounds.history(messageEl, message, {
                chat: message.chat_id || this.currentChat, fmt: (s) => this._formatReasoningDuration(s), caret: this._reasoningCaretSVG(),
            });
        }
        // Задачник: карточки задач из истории (message.tasks) — внутри ответа, над текстом.
        if (isBot && Array.isArray(message.tasks) && message.tasks.length && window.TaskCards) {
            queueMicrotask(() => { if (messageEl.isConnected) window.TaskCards.mount(messageEl, message.tasks); });
        }

        const actions = this.createMessageActions(message.id, rawContent, isBot, {
            messageId: message.message_id || message.id || '',
            dbId: message.id || '',
            reaction: message.reaction ?? (typeof message.reactions === 'string' ? message.reactions : null),
            createdAt: message.created_at || message.timestamp || new Date().toISOString(),
        });
        // «Использование ресурсов за ход»: tokens_usage из БД (история) или из финала хода.
        if (isBot && message.tokens_usage && window.UsageOverlay) {
            window.UsageOverlay.mount(messageEl, {
                ...message.tokens_usage,
                family: message.model_family,
                model: message.agent_model,
            });
        }

        if (isBot) {
            // Если есть placeholder и это стриминг — рендерим прямо внутрь него
            const placeholder = document.getElementById('agent-response-placeholder');
            if (animate && placeholder) {
                // Рендерим el ПРЯМО в container, placeholder просто держит место
                container.appendChild(messageEl);
                messageEl.style.opacity = '0';
                messageEl.style.transition = 'opacity 0.25s ease';
                requestAnimationFrame(() => {
                    requestAnimationFrame(() => { messageEl.style.opacity = '1'; });
                });
            } else {
                container.appendChild(messageEl);
            }
            if (!animate) {
                // История — сразу вешаем actions и hljs
                this._applyCodeHeaders(messageEl);
                messageEl.appendChild(actions);
            }
            // При animate — actions и code-header вешает _streamRenderMessage в финале
        } else {
            const _uClientMsgId = message.message_id || message.id || '';
            if (_uClientMsgId && container.querySelector(
                `.user-message-wrapper[data-message-id="${_uClientMsgId}"], .user-message-wrapper[data-id="${_uClientMsgId}"]`
            )) {
                return;
            }
            const wrapper = document.createElement('div');
            wrapper.className = 'user-message-wrapper';
            // id и message_id сообщения на wrapper — нужны для дедупа WS-эха и истории БД
            if (message.id) wrapper.dataset.id = message.id;
            if (_uClientMsgId) wrapper.dataset.messageId = _uClientMsgId;
            // Прикреплённые файлы (чипы) — НАД пузырём сообщения, а не внутри него.
            const filesHtml = this._renderMessageFiles(message.files, _uClientMsgId);
            if (filesHtml) {
                const filesWrap = document.createElement('div');
                filesWrap.innerHTML = filesHtml;
                const filesNode = filesWrap.firstElementChild;
                if (filesNode) {
                    wrapper.appendChild(filesNode);
                    window.FileTiles?.enhanceScroller(filesNode);
                }
            }
            if (message.poll_answer && typeof message.poll_answer === 'object') {
                const pa = message.poll_answer;
                const bmid = String(pa.bot_message_id || '');
                const pidx = String(pa.poll_index ?? 0);
                if (bmid) {
                    container.querySelectorAll(`.ed-poll[data-bot-message-id="${bmid}"][data-poll-index="${pidx}"]`).forEach(pollEl => {
                        pollEl._applySavedAnswer?.(pa);
                    });
                }
            }
            container.querySelectorAll('.ed-poll:not(.is-answered)').forEach(pollEl => {
                pollEl._syncWithUserReply?.(rawContent);
            });
            if (rawContent.trim() || !hasUserFiles) {
                wrapper.appendChild(messageEl);
            }
            wrapper.appendChild(actions);
            container.appendChild(wrapper);
            this._repositionActiveBotNodesAfterUser(container);

            // Claude-collapsible: после вставки в DOM проверяем реальную высоту
            this._initCollapsibles(wrapper);

            // 🚀 Fly-анимация только для новых сообщений (scroll=true), не при загрузке истории
            if (scroll) {
                this._flyMessageFromInput(wrapper, container);
            }
        }

        if (!isBot) {
            // Скролл вниз только при загрузке истории (scroll=false), если не отключён принудительно.
            // При новом сообщении (scroll=true) скроллом управляет _scrollToUserMessageAndReserve.
            if (!scroll && !this._suppressHistoryAutoScroll) container.scrollTop = container.scrollHeight;
        } else if (scroll) {
            // Сообщение агента — только для живых ws-сообщений (scroll=true)
            const distFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
            if (distFromBottom < 80) {
                container.scrollTop = container.scrollHeight;
            }
        }

        // Пересчёт тумана по краям после добавления сообщения.
        container._syncFade && container._syncFade();
    }

    /* ══════════════════════════════════════════
       SCROLL TO BOTTOM ARROW (> 500px)
    ══════════════════════════════════════════ */
    _ensureScrollArrowBtn() {
        const inputArea = this.getInputContainer()?.querySelector('.chat-input-area');
        if (!inputArea) return null;
        let btn = inputArea.querySelector('#scroll-to-bottom-btn');
        if (!btn) {
            btn = document.createElement('button');
            btn.id = 'scroll-to-bottom-btn';
            btn.type = 'button';
            btn.className = 'chat-send-btn active scroll-to-bottom';
            btn.setAttribute('aria-label', 'Прокрутить вниз');
            btn.innerHTML = `
                <svg viewBox="0 0 24 24" fill="none">
                    <path d="M12 5v14M18 13l-6 6-6-6"
                          stroke="currentColor" stroke-width="2"
                          stroke-linecap="round" stroke-linejoin="round"/>
                </svg>`;
            btn.addEventListener('click', async () => {
                const container = this.getMessagesContainer();
                if (this._pagination && String(this._pagination.chatId) === String(this.currentChat) && this._pagination.hasNewer) {
                    await this.loadMessages(this.currentChat);
                } else if (container) {
                    container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
                }
                btn.classList.remove('visible');
            });
            inputArea.insertBefore(btn, inputArea.firstChild);
        }
        return btn;
    }

    _syncScrollArrow(container) {
        container = container || this.getMessagesContainer();
        const btn = this._ensureScrollArrowBtn();
        if (!btn) return;
        if (!container || container.classList.contains('hidden')) {
            btn.classList.remove('visible');
            return;
        }
        const distFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
        btn.classList.toggle('visible', distFromBottom > 500);
    }

    /**
     * FLIP-анимация: wrapper вылетает из зоны инпута наверх к chat-messages.
     * @param {HTMLElement} wrapper   — .user-message-wrapper только что добавленный в DOM
     * @param {HTMLElement} container — .chat-messages
     */
    _flyMessageFromInput(wrapper, container) {
        // ── LAST: текущая позиция враппера (уже в DOM) ──
        const lastRect = wrapper.getBoundingClientRect();

        // ── FIRST: берём нижнюю границу инпут-контейнера ──
        const inputField = this.getInputContainer()?.querySelector('#message-input');
        const inputRect  = inputField?.getBoundingClientRect();
        if (!inputRect) return;

        // Стартовая Y — верхний край поля ввода ("рождаемся" там)
        const startY = inputRect.top;

        // Дельта: насколько надо сдвинуть вниз чтобы wrapper оказался у инпута
        const deltaY = startY - lastRect.top;

        // ── INVERT: мгновенно смещаем в стартовую позицию без transition ──
        wrapper.style.transition = 'none';
        wrapper.style.transform  = `translateY(${deltaY}px)`;
        wrapper.style.opacity    = '0.6';

        // ── PLAY: в следующем кадре — плавно возвращаем на место ──
        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                wrapper.style.transition = 'transform 0.38s cubic-bezier(0.22, 0.61, 0.36, 1), opacity 0.28s ease';
                wrapper.style.transform  = 'translateY(0)';
                wrapper.style.opacity    = '1';

                // Чистим инлайн-стили после окончания анимации
                wrapper.addEventListener('transitionend', () => {
                    wrapper.style.transition = '';
                    wrapper.style.transform  = '';
                    wrapper.style.opacity    = '';
                }, { once: true });
            });
        });
    }


    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    /* ══════════════════════════════════════════
       RENDER FILES IN HISTORY MESSAGE
    ══════════════════════════════════════════ */
    /**
     * Строит HTML-блок с чипами файлов для исторического сообщения.
     * Если файлов > 3 — показываем первые 3, остальные скрываем за кнопкой.
     *
     * @param {Array<{name: string, ext: string}>|undefined} files
     * @returns {string} HTML-строка или '' если файлов нет
     */
    /* ══════════════════════════════════════════
       TEXT CHIP — свёрнутый длинный текст (>1000 симв.)
       Рендерит чип в стиле прикреплённого файла. Оригинальный
       текст кладём в data-атрибут (base64), чтобы клик открыл его
       в правом сайдбаре без искажений. */
    _renderCollapseToggle() {
        return `<button class="msg-collapse-toggle" type="button" aria-expanded="false" hidden
        onclick="window.__catchpmApp && window.__catchpmApp._toggleCollapse(this)">
    <span class="msg-collapse-toggle__label">Показать больше</span>
    <svg class="msg-collapse-toggle__chevron" viewBox="0 0 12 12" width="12" height="12" fill="none" aria-hidden="true">
      <path d="M3 4.5 6 7.5 9 4.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>
  </button>`;
    }

    _toggleCollapse(btn) {
        const wrap = btn.closest('.user-message, .message-content, .user-message-wrapper') || btn.parentElement;
        const text = wrap ? wrap.querySelector('.message-text--collapsible') : null;
        if (!text) return;
        const expanded = text.classList.toggle('is-expanded');
        btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        const label = btn.querySelector('.msg-collapse-toggle__label');
        if (label) label.textContent = expanded ? 'Свернуть' : 'Показать больше';
    }

    _initCollapsibles(root) {
        const scope = root || document;
        const blocks = scope.querySelectorAll('.message-text--collapsible:not([data-collapse-checked])');
        blocks.forEach((el) => {
            el.dataset.collapseChecked = '1';
            const toggle = el.parentElement
                ? el.parentElement.querySelector('.msg-collapse-toggle')
                : null;
            const overflow = el.scrollHeight - el.clientHeight > 4;
            if (overflow) {
                if (toggle) toggle.hidden = false;
            } else {
                el.classList.remove('message-text--collapsible');
                if (toggle) toggle.remove();
            }
        });
    }

    _renderTextChip(rawText) {
        const chars = rawText.length;
        const lines = rawText.split('\n').length;
        // Первая непустая строка как «имя файла»
        const firstLine = (rawText.split('\n').find(l => l.trim()) || 'Текст').trim();
        const title = firstLine.length > 40 ? firstLine.slice(0, 40) + '…' : firstLine;
        const safeTitle = this.escapeHtml(title);
        const meta = `${chars} симв · ${lines} стр`;
        // base64(utf8) — безопасно переносим любой текст через data-атрибут
        let b64 = '';
        try {
            b64 = btoa(unescape(encodeURIComponent(rawText)));
        } catch (e) {
            b64 = '';
        }
        return `<div class="fa-chip fa-chip--text fa-chip--gray fa-tile fa-tile--text" role="button" tabindex="0"
     title="Открыть текст" data-text-b64="${b64}"
     onclick="window.__catchpmApp && window.__catchpmApp.openTextPreview(this)"
     onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();window.__catchpmApp && window.__catchpmApp.openTextPreview(this);}">
<span class="fa-tile__media"><span class="fa-tile__snippet">${this._chipSnippetHtml(rawText)}</span></span>
<span class="fa-tile__cap"><span class="fa-chip__name">${safeTitle}</span><span class="fa-chip__meta">${meta}</span></span>
</div>`;
    }

    /* Начало текста для превью внутри квадратного чипа (переносы — сущностью,
       чтобы markdown не разорвал HTML-блок пустой строкой). */
    _chipSnippetHtml(rawText) {
        const s = String(rawText || '').slice(0, 320);
        return this.escapeHtml(s).replace(/\r?\n/g, '&#10;');
    }

    _encodeTextB64(rawText) {
        try {
            return btoa(unescape(encodeURIComponent(rawText || '')));
        } catch (e) {
            return '';
        }
    }

    _decodeTextB64(b64) {
        if (!b64) return '';
        try {
            return decodeURIComponent(escape(atob(b64)));
        } catch (e) {
            return '';
        }
    }

    _updateChipData(chipEl, newText) {
        const text = String(newText ?? '');
        const chipId = chipEl?.getAttribute?.('data-chip-id') || null;
        if (chipId && this._pendingChips) {
            this._pendingChips.set(chipId, text);
        }
        if (!chipEl) return;

        const chars = text.length;
        const lines = chars > 0 ? text.split('\n').length : 0;
        const firstLine = (text.split('\n').find(l => l.trim()) || 'Текст').trim();
        const maxTitle = chipEl.classList.contains('input-chip') ? 32 : 40;
        const title = firstLine.length > maxTitle ? firstLine.slice(0, maxTitle) + '…' : firstLine;

        chipEl.setAttribute('data-text-b64', this._encodeTextB64(text));
        const nameEl = chipEl.querySelector('.fa-chip__name');
        if (nameEl) nameEl.textContent = title;
        const metaEl = chipEl.querySelector('.fa-chip__meta');
        if (metaEl) metaEl.textContent = `${chars} симв · ${lines} стр`;
        const snipEl = chipEl.querySelector('.fa-tile__snippet');
        if (snipEl) snipEl.textContent = text.slice(0, 320);
    }

    _syncActivePreviewChipFromBody() {
        const body = document.getElementById('text-preview-body');
        if (!body) return;
        const raw = (body.textContent || '') === ''
            ? ''
            : String(body.innerText ?? body.textContent ?? '').replace(/\r\n/g, '\n');

        let activeChip = this._activePreviewChipEl;
        if ((!activeChip || !activeChip.isConnected) && this._activePreviewChipId) {
            activeChip = document.querySelector(`.input-chip[data-chip-id="${this._activePreviewChipId}"]`);
            this._activePreviewChipEl = activeChip || null;
        }

        if (raw.trim().length === 0) {
            const chipId = this._activePreviewChipId || activeChip?.getAttribute?.('data-chip-id') || null;
            if (chipId) {
                this.removeInputChip(chipId);
            } else {
                if (activeChip) {
                    const bar = activeChip.closest('.fa-preview-bar');
                    activeChip.remove();
                    if (bar) this._syncInputPreviewBar(bar);
                }
                this.closeTextPreview();
            }
            return;
        }

        if (activeChip) {
            this._updateChipData(activeChip, raw);
        } else if (this._activePreviewChipId && this._pendingChips) {
            this._pendingChips.set(this._activePreviewChipId, raw);
        }

        const titleEl = document.getElementById('text-preview-title');
        if (titleEl) {
            const first = (raw.split('\n').find(l => l.trim()) || 'Просмотр текста').trim();
            titleEl.textContent = first.length > 60 ? first.slice(0, 60) + '…' : first;
        }

        const field = this.getInputContainer()?.querySelector('#message-input');
        if (field) {
            try { field.dispatchEvent(new Event('input')); } catch (_) {}
        }
    }

    /* Открывает правый сайдбар-превью с оригинальным текстом чипа. */
    openTextPreview(chipEl) {
        if (!chipEl) return;
        window.FileTiles?.exitFilePreview?.();
        const chipId = chipEl.getAttribute?.('data-chip-id') || null;
        let text = '';
        if (chipId && this._pendingChips && this._pendingChips.has(chipId)) {
            text = this._pendingChips.get(chipId);
        } else {
            text = this._decodeTextB64(chipEl.dataset?.textB64 || '');
        }

        if (!text || text.trim().length === 0) {
            if (chipId) {
                this.removeInputChip(chipId);
            } else {
                const bar = chipEl.closest('.fa-preview-bar');
                chipEl.remove();
                if (bar) this._syncInputPreviewBar(bar);
            }
            return;
        }

        const panel = document.getElementById('text-preview-panel');
        const body  = document.getElementById('text-preview-body');
        const titleEl = document.getElementById('text-preview-title');
        const view  = document.getElementById('view-agent');
        if (!panel || !body || !view) return;

        if (this._activePreviewChipEl && this._activePreviewChipEl !== chipEl) {
            this._activePreviewChipEl.classList.remove('is-preview-open');
        }
        this._activePreviewChipEl = chipEl;
        this._activePreviewChipId = chipId;
        chipEl.classList.add('is-preview-open');

        body.textContent = text;
        if (titleEl) {
            const first = (text.split('\n').find(l => l.trim()) || 'Просмотр текста').trim();
            titleEl.textContent = first.length > 60 ? first.slice(0, 60) + '…' : first;
        }
        panel.inert = false;
        panel.classList.add('open');
        panel.setAttribute('aria-hidden', 'false');
        body.scrollTop = 0;
        window.FileTiles?.enterTextChipPreview?.(chipEl);
    }

    /* Закрывает правый сайдбар-превью. */
    closeTextPreview() {
        window.FileTiles?.exitFilePreview?.({ deferred: true });
        const activeId = this._activePreviewChipId;
        if (this._activePreviewChipEl) {
            this._activePreviewChipEl.classList.remove('is-preview-open');
        }
        this._activePreviewChipEl = null;
        this._activePreviewChipId = null;

        const panel = document.getElementById('text-preview-panel');
        if (panel) {
            // Фокус (обычно на «Закрыть») уводим из панели до aria-hidden, иначе браузер блокирует атрибут.
            if (panel.contains(document.activeElement)) document.activeElement.blur();
            panel.classList.remove('open');
            panel.setAttribute('aria-hidden', 'true');
            panel.inert = true;
        }

        if (activeId && this._pendingChips && this._pendingChips.has(activeId)) {
            const curText = this._pendingChips.get(activeId) || '';
            if (curText.trim().length === 0) {
                this.removeInputChip(activeId);
            }
        }
    }

    _bindVideoPreviewLoop(videoEl, maxSec = 5) {
        if (!videoEl) return;
        videoEl.muted = true;
        videoEl.defaultMuted = true;
        videoEl.autoplay = true;
        videoEl.playsInline = true;
        videoEl.preload = 'auto';
        videoEl.setAttribute('muted', '');
        videoEl.setAttribute('autoplay', '');
        videoEl.setAttribute('playsinline', '');
        videoEl.setAttribute('webkit-playsinline', '');
        videoEl.dataset.previewLoop = '1';

        const restartLoop = () => {
            if (videoEl.dataset.previewLoop === '0') return;
            try { videoEl.currentTime = 0; } catch (_) {}
            const pr = videoEl.play();
            if (pr && typeof pr.catch === 'function') pr.catch(() => {});
        };
        videoEl.addEventListener('timeupdate', () => {
            if (videoEl.dataset.previewLoop === '0') return;
            if (videoEl.currentTime >= maxSec) {
                restartLoop();
            }
        });
        videoEl.addEventListener('ended', restartLoop);
        videoEl.addEventListener('loadeddata', () => {
            if (videoEl.paused && videoEl.dataset.previewLoop !== '0') {
                const pr = videoEl.play();
                if (pr && typeof pr.catch === 'function') pr.catch(() => {});
            }
        }, { once: true });
    }

    /** Пропорции карточки до загрузки по file.width/height (chat_files):
     *  та же формула, что после load / loadedmetadata, поэтому лента не прыгает. */
    _presizeMediaCard(card, file, minH) {
        const w = Number(file && file.width), h = Number(file && file.height);
        if (!card || !(w > 0) || !(h > 0)) return;
        const MAX_W = 420, MAX_H = 420, MIN_W = 300;
        const r = w / h;
        let mw, mh;
        if (r >= MAX_W / MAX_H) { mw = MAX_W; mh = Math.round(MAX_W / r); }
        else { mh = MAX_H; mw = Math.round(MAX_H * r); }
        const boxW = Math.min(MAX_W, Math.max(MIN_W, mw));
        const boxH = Math.min(MAX_H, Math.max(minH, mh));
        card.style.setProperty('--fa-card-w', boxW + 'px');
        card.style.setProperty('--fa-card-ar', `${boxW} / ${boxH}`);
    }

    _applyVideoCardAspect(videoEl) {
        if (!videoEl) return;
        const card = videoEl.closest('.fa-video-card');
        if (!card) return;
        const vw = videoEl.videoWidth || 0;
        const vh = videoEl.videoHeight || 0;
        if (vw > 0 && vh > 0) {
            const MAX_W = 420;
            const MAX_H = 420;
            const MIN_W = 300;
            const MIN_H = 180;
            const r = vw / vh;
            let vidW, vidH;
            if (r >= MAX_W / MAX_H) {
                vidW = MAX_W;
                vidH = Math.round(MAX_W / r);
            } else {
                vidH = MAX_H;
                vidW = Math.round(MAX_H * r);
            }
            const boxW = Math.min(MAX_W, Math.max(MIN_W, vidW));
            const boxH = Math.min(MAX_H, Math.max(MIN_H, vidH));
            card.style.setProperty('--fa-card-w', boxW + 'px');
            card.style.setProperty('--fa-card-ar', `${boxW} / ${boxH}`);
            if (boxW > vidW + 2 || boxH > vidH + 2) {
                card.classList.add('fa-image-card--glass');
            } else {
                card.classList.remove('fa-image-card--glass');
            }
        }
    }

    /* Gateway упаковал длинный ```json из текста в файл (api_gateway/json_pack.py)
       и вернул packed = { message, files }. Перерисовываем своё оптимистичное
       сообщение: короткий текст + плитка вложения, как будет после F5. */
    _applyPackedUserMessage(chatId, msgId, packed) {
        if (!packed || !msgId || String(this.currentChat) !== String(chatId)) return;
        const c = this.getMessagesContainer();
        const sel = `.user-message-wrapper[data-message-id="${CSS.escape(String(msgId))}"]`;
        const old = c?.querySelector(sel);
        if (!old) return;
        const next = old.nextSibling;
        old.remove();
        this.addMessage({
            message: packed.message || '', is_from_bot: false, id: msgId, message_id: msgId,
            created_at: new Date().toISOString(), files: Array.isArray(packed.files) ? packed.files : [],
        }, false);
        const nw = c.querySelector(sel);
        if (nw && next && next.parentNode === c && nw !== next) c.insertBefore(nw, next);
        // Волна могла не подняться, пока узел пересоздавался: поднимаем по общему правилу.
        this._syncBotPlaceholder();
    }

    _renderMessageFiles(files, messageId = '') {
        try {
            if (!files || !Array.isArray(files) || files.length === 0) return '';

            // Квадратные плитки с превью: картинки/видео → лайтбокс, аудио → плеер.
            if (window.FileTiles) {
                const chatId = this.currentChat;
                const mid = String(messageId || '');
                const canServe = !!(chatId && mid);
                const items = files.map((f) => {
                    const name = String((f && f.name) || 'файл');
                    // JSON Pro-разметки gateway отдал агенту, на диске его нет (json_pack.py).
                    if (f && f.kind === 'agent_json') {
                        return { name, size: f.size, type: f.type || 'application/json', nofile: true };
                    }
                    let url = (f && f.url) || '';
                    if (!url && canServe) {
                        url = `/api/chats/${encodeURIComponent(chatId)}/files/${encodeURIComponent(mid)}/${encodeURIComponent(name)}`;
                    }
                    const dlUrl = (f && f.dlUrl) || (url && !url.startsWith('blob:')
                        ? `${url}${url.includes('?') ? '&' : '?'}download=1` : url);
                    return { name, size: f && f.size, type: f && f.type, url, dlUrl };
                });
                return window.FileTiles.groupHtml(items);
            }

            const EXT_LABEL = {
                pdf:'PDF', docx:'DOC', doc:'DOC',
                xlsx:'XLS', xls:'XLS', csv:'CSV',
                pptx:'PPT', ppt:'PPT',
                txt:'TXT', md:'MD',
                png:'PNG', jpg:'JPG', jpeg:'JPG', gif:'GIF', webp:'WEBP', svg:'SVG',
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
                gif:'purple', webp:'purple', svg:'purple', bmp:'purple', avif:'purple',
                mp4:'purple', mov:'purple', avi:'purple', webm:'purple', mkv:'purple', m4v:'purple', ogv:'purple',
                zip:'gray', rar:'gray', '7z':'gray',
                json:'yellow', xml:'yellow',
                py:'teal', js:'yellow', ts:'blue', css:'purple',
            };

            const getLabel = (ext) => EXT_LABEL[ext] || ext.toUpperCase().slice(0, 4) || 'FILE';
            const getColor = (ext) => EXT_COLOR[ext] || 'gray';

            const makeChip = (f) => {
                try {
                    const rawName = (f && f.name) ? String(f.name) : 'файл';
                    const ext   = ((f && f.ext) || (rawName.includes('.') ? rawName.split('.').pop() : '') || '').toLowerCase();
                    const label = getLabel(ext);
                    const color = getColor(ext);
                    const name  = this.escapeHtml(rawName);
                    return `<div class="fa-chip fa-chip--${color} fa-chip--readonly" title="${name}">
<span class="fa-chip__icon" aria-hidden="true">
  <svg viewBox="0 0 36 44" fill="none" xmlns="http://www.w3.org/2000/svg">
    <path d="M4 0h20l12 12v28a4 4 0 0 1-4 4H4a4 4 0 0 1-4-4V4a4 4 0 0 1 4-4z" class="fa-chip__bg"/>
    <path d="M24 0l12 12H28a4 4 0 0 1-4-4V0z" class="fa-chip__fold"/>
    <text x="18" y="32" text-anchor="middle" class="fa-chip__text">${label}</text>
  </svg>
</span>
<span class="fa-chip__name">${name}</span>
</div>`;
                } catch (_) {
                    return `<div class="fa-chip fa-chip--gray fa-chip--readonly"><span class="fa-chip__name">файл</span></div>`;
                }
            };

            const VISIBLE_LIMIT = 3;
            const visible  = files.slice(0, VISIBLE_LIMIT);
            const hidden   = files.slice(VISIBLE_LIMIT);

            let chipsHtml = visible.map(makeChip).join('');

            let collapseHtml = '';
            if (hidden.length > 0) {
                const hiddenChips = hidden.map(makeChip).join('');
                const uid = `fa-collapse-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
                collapseHtml = `
<div class="fa-chips-hidden" id="${uid}">${hiddenChips}</div>
<button class="fa-chips-toggle" type="button"
        onclick="(function(btn){
            var box = document.getElementById('${uid}');
            var open = box.classList.toggle('fa-chips-hidden--open');
            btn.textContent = open ? 'Скрыть' : '+${hidden.length} файл${hidden.length === 1 ? '' : hidden.length < 5 ? 'а' : 'ов'}';
        })(this)">+${hidden.length} файл${hidden.length === 1 ? '' : hidden.length < 5 ? 'а' : 'ов'}</button>`;
            }

            return `<div class="fa-message-files">${chipsHtml}${collapseHtml}</div>`;
        } catch (err) {
            console.warn('_renderMessageFiles error:', err);
            return '';
        }
    }
    /* ══════════════════════════════════════════
       RENDER BOT FILES (под сообщением агента, над кнопкой копировать)
    ══════════════════════════════════════════ */
    /**
     * Строит DOM-узел с чипами файлов агента.
     * Каждый чип — <a download> → GET /api/chats/{chat_id}/files/{message_id}/{name}
     * При > 3 файлах — показываем первые 3, остальные прячем за «+N файлов».
     *
     * @param {Array<{name: string, ext: string}>} files
     * @param {string|undefined} messageId
     * @returns {HTMLElement}
     */
    /* Контекстное меню по файлу агента: «Открыть в редакторе» / «Скачать». */
    _showFileContextMenu(e, { name, url, chatId }) {
        document.querySelectorAll('.fa-file-ctxmenu').forEach(m => m.remove());
        const menu = document.createElement('div');
        menu.className = 'fa-file-ctxmenu';
        menu.style.cssText = `position:fixed;z-index:9999;left:${e.clientX}px;top:${e.clientY}px;`
            + 'background:#252526;border:1px solid #444;border-radius:8px;padding:4px;'
            + 'box-shadow:0 6px 24px rgba(0,0,0,.4);min-width:190px;font-size:13px;';

        const mkItem = (label, onClick) => {
            const it = document.createElement('div');
            it.textContent = label;
            it.style.cssText = 'padding:8px 12px;cursor:pointer;color:#ddd;border-radius:5px;';
            it.addEventListener('mouseenter', () => it.style.background = '#094771');
            it.addEventListener('mouseleave', () => it.style.background = 'transparent');
            it.addEventListener('click', () => { onClick(); menu.remove(); });
            return it;
        };

        menu.appendChild(mkItem('Открыть в редакторе', () => {
            const q = chatId ? `?chat_id=${encodeURIComponent(chatId)}` : '';
            window.open(`/editor${q}`, '_blank');
        }));
        menu.appendChild(mkItem('Скачать', () => {
            if (url && url !== '#') {
                const a = document.createElement('a');
                a.href = url; a.download = name; a.rel = 'noopener noreferrer';
                document.body.appendChild(a); a.click(); a.remove();
            }
        }));

        document.body.appendChild(menu);
        const close = (ev) => {
            if (!menu.contains(ev.target)) { menu.remove(); document.removeEventListener('mousedown', close); }
        };
        setTimeout(() => document.addEventListener('mousedown', close), 0);
    }

    _renderBotFiles(files, messageId) {
        const EXT_LABEL = {
            pdf:'PDF', docx:'DOC', doc:'DOC',
            xlsx:'XLS', xls:'XLS', csv:'CSV',
            pptx:'PPT', ppt:'PPT',
            txt:'TXT', md:'MD',
            png:'PNG', jpg:'JPG', jpeg:'JPG', gif:'GIF', webp:'WEBP', svg:'SVG',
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

        const getLabel = (ext) => EXT_LABEL[ext] || ext.toUpperCase().slice(0, 4) || 'FILE';
        const getColor = (ext) => EXT_COLOR[ext] || 'gray';

        const AUDIO_EXTS = new Set(['mp3', 'mpga', 'wav', 'wave', 'ogg', 'oga', 'opus', 'm4a', 'aac', 'flac', 'weba', 'caf', 'aif', 'aiff']);
        const isAudioFile = (f) => {
            if (window.ChatAnimations && typeof window.ChatAnimations.isPlayableAudioFile === 'function') {
                return window.ChatAnimations.isPlayableAudioFile(f);
            }
            let ext = (f.ext || '').toLowerCase();
            if (!ext && f.name && f.name.includes('.')) {
                ext = f.name.split('.').pop().toLowerCase();
            }
            return f.kind === 'audio' || AUDIO_EXTS.has(ext);
        };

        const makeChip = (f) => {
            const ext   = (f.ext || '').toLowerCase();
            const label = getLabel(ext);
            const color = getColor(ext);
            const name  = f.name || 'файл';
            const safeName = this.escapeHtml(name);

            // URL через gateway — авторизация по куке, проверка в chats_service
            const url = messageId
                ? `/api/chats/${this.currentChat}/files/${encodeURIComponent(messageId)}/${encodeURIComponent(name)}`
                : '#';

            if (isAudioFile(f) && window.ChatAnimations && typeof window.ChatAnimations.createAudioChip === 'function') {
                const dlUrl = url !== '#' ? `${url}?download=1` : '#';
                return window.ChatAnimations.createAudioChip({
                    name,
                    url,
                    dlUrl,
                    onContextMenu: (e) => {
                        e.preventDefault();
                        this._showFileContextMenu(e, { name, url: dlUrl, chatId: this.currentChat });
                    },
                });
            }

            const chip = document.createElement('a');
            chip.className = `fa-chip fa-chip--${color} fa-chip--bot fa-chip--card`;
            chip.href      = url;
            chip.download  = name;
            chip.title     = name;
            chip.setAttribute('rel', 'noopener noreferrer');

            // Текстовые файлы (md, код, csv, json…) открываем в панели превью, а не скачиваем.
            // Иконка-стрелка, Ctrl/Cmd/Shift/средний клик — по-прежнему скачивание.
            const FT = window.FileTiles;
            if (messageId && FT && typeof FT.previewTypeOf === 'function' && FT.previewTypeOf(name, f.type || f.mime)) {
                chip.dataset.name = name;
                chip.dataset.url = url;
                chip.dataset.dlUrl = `${url}?download=1`;
                if (f.type || f.mime) chip.dataset.mime = f.type || f.mime;
                chip.dataset.preview = '1';
                chip.addEventListener('click', (e) => {
                    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
                    if (e.target.closest('.fa-chip__dl-icon')) return;
                    e.preventDefault();
                    FT.openFilePreview(chip);
                });
            }

            // ПКМ по файлу: «Открыть в редакторе» / «Скачать».
            chip.addEventListener('contextmenu', (e) => {
                e.preventDefault();
                this._showFileContextMenu(e, { name, url, chatId: this.currentChat });
            });

            // Карточка файла агента: бейдж типа (палитра .tp-ty), имя и размер под ним.
            const sizeTxt = (window.FileTiles && typeof window.FileTiles.fmtSize === 'function') ? window.FileTiles.fmtSize(f.size) : '';
            chip.innerHTML = `
<span class="fa-chip__ty tp-ty" data-c="${color}" aria-hidden="true">${label}</span>
<span class="fa-chip__cap"><span class="fa-chip__name">${safeName}</span>${sizeTxt ? `<span class="fa-chip__meta">${sizeTxt}</span>` : ''}</span>
<span class="fa-chip__dl-icon" aria-hidden="true">
  <svg viewBox="0 0 14 14" fill="none">
    <path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5"
          stroke-linecap="round" stroke-linejoin="round"/>
  </svg>
</span>`;
            return chip;
        };

        // Картинка? kind==='image' (сгенерированные тулом generate_image)
        // ИЛИ расширение растрового изображения — рисуем превью-карточку.
        const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif']);
        const isImageFile = (f) => {
            let ext = (f.ext || '').toLowerCase();
            if (!ext && f.name && f.name.includes('.')) {
                ext = f.name.split('.').pop().toLowerCase();
            }
            return f.kind === 'image' || IMAGE_EXTS.has(ext);
        };

        const VIDEO_EXTS = new Set(['mp4', 'webm', 'mov', 'm4v', 'ogv', 'avi', 'mkv']);
        const isVideoFile = (f) => {
            let ext = (f.ext || '').toLowerCase();
            if (!ext && f.name && f.name.includes('.')) {
                ext = f.name.split('.').pop().toLowerCase();
            }
            return f.kind === 'video' || VIDEO_EXTS.has(ext);
        };
        const getVideoMime = (ext) => {
            if (ext === 'webm') return 'video/webm';
            if (ext === 'mov') return 'video/quicktime';
            if (ext === 'ogv' || ext === 'ogg') return 'video/ogg';
            return 'video/mp4';
        };

        const resolveMediaItem = (f) => {
            const isVid = !isImageFile(f) && isVideoFile(f);
            const name = f.name || (isVid ? 'video.mp4' : 'image');
            const ext = (f.ext || (name.includes('.') ? name.split('.').pop() : '') || (isVid ? 'mp4' : 'png')).toLowerCase();
            if (isVid) {
                const streamUrl = messageId
                    ? `/api/chats/${this.currentChat}/files/${encodeURIComponent(messageId)}/${encodeURIComponent(name)}`
                    : '#';
                const dlUrl = streamUrl !== '#' ? `${streamUrl}?download=1` : '#';
                return {
                    isVideo: true,
                    name,
                    ext,
                    url: streamUrl,
                    dlUrl,
                    mime: getVideoMime(ext),
                    file: f,
                };
            }
            const imageKeyQs = f.image_key
                ? `?image_key=${encodeURIComponent(f.image_key)}`
                : '';
            const dbImageUrl = messageId
                ? `/api/chats/${this.currentChat}/image/${encodeURIComponent(messageId)}/${encodeURIComponent(name)}${imageKeyQs}`
                : '#';
            const fileUrl = messageId
                ? `/api/chats/${this.currentChat}/files/${encodeURIComponent(messageId)}/${encodeURIComponent(name)}`
                : '#';
            const preferFileEndpoint = (f.kind === 'file' && !f.image_key);
            const url = preferFileEndpoint ? fileUrl : dbImageUrl;
            const fallbackUrl = preferFileEndpoint ? dbImageUrl : fileUrl;
            return {
                isVideo: false,
                name,
                ext,
                url,
                fallbackUrl,
                dlUrl: url,
                imageKey: f.image_key || null,
                file: f,
            };
        };

        const makeImageCard = (item, idx, allItems) => {
            const name = item.name || 'image';
            const safeName = this.escapeHtml(name);
            const url = item.url;
            const fallbackUrl = item.fallbackUrl;

            const card = document.createElement('div');
            card.className = 'fa-image-card';
            card.title = name;

            const bg = document.createElement('span');
            bg.className = 'fa-image-card__bg';
            bg.setAttribute('aria-hidden', 'true');

            const img = document.createElement('img');
            img.className = 'fa-image-card__img';
            img.alt = safeName;
            img.loading = 'lazy';
            card.classList.add('fa-image-card--loading');
            this._presizeMediaCard(card, item.file, 110);
            let triedFallback = false;
            const applyCardAspect = () => {
                card.classList.remove('fa-image-card--loading');
                card.classList.remove('fa-image-card--error');
                const activeSrc = img.currentSrc || img.src || url;
                if (!/^blob:/.test(activeSrc)) item.url = activeSrc;
                if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                    const MAX_W = 420;
                    const MAX_H = 420;
                    const MIN_W = 300;
                    const MIN_H = 110;
                    const r = img.naturalWidth / img.naturalHeight;
                    let imgW, imgH;
                    if (r >= MAX_W / MAX_H) {
                        imgW = MAX_W;
                        imgH = Math.round(MAX_W / r);
                    } else {
                        imgH = MAX_H;
                        imgW = Math.round(MAX_H * r);
                    }
                    const boxW = Math.min(MAX_W, Math.max(MIN_W, imgW));
                    const boxH = Math.min(MAX_H, Math.max(MIN_H, imgH));
                    card.style.setProperty('--fa-card-w', boxW + 'px');
                    card.style.setProperty('--fa-card-ar', `${boxW} / ${boxH}`);
                    if (boxW > imgW + 2 || boxH > imgH + 2) {
                        if (activeSrc && activeSrc !== '#') {
                            bg.style.backgroundImage = `url("${activeSrc.replace(/"/g, '\"')}")`;
                            if (item._dlBtn) item._dlBtn.href = item.dlUrl || activeSrc;
                        }
                        card.classList.add('fa-image-card--glass');
                    } else {
                        card.classList.remove('fa-image-card--glass');
                    }
                }
            };
            if (img.complete && img.naturalWidth > 0) {
                applyCardAspect();
            } else {
                img.addEventListener('load', applyCardAspect);
            }
            img.addEventListener('error', () => {
                if (!triedFallback && fallbackUrl && fallbackUrl !== '#' && fallbackUrl !== img.getAttribute('src')) {
                    triedFallback = true;
                    img.src = fallbackUrl;
                    return;
                }
                card.classList.remove('fa-image-card--loading');
                card.classList.add('fa-image-card--error');
            });

            card.addEventListener('click', () => this._openMediaLightbox(allItems, idx));
            if (typeof this._showFileContextMenu === 'function') {
                card.addEventListener('contextmenu', (e) => {
                    e.preventDefault();
                    this._showFileContextMenu(e, { name, url: item.url, chatId: this.currentChat });
                });
            }

            const overlay = document.createElement('div');
            overlay.className = 'fa-image-card__overlay';
            overlay.innerHTML = `
<span class="fa-image-card__zoom" aria-hidden="true">
  <svg viewBox="0 0 24 24" fill="none"><circle cx="11" cy="11" r="7" stroke="currentColor" stroke-width="1.8"/><path d="M20 20l-3.5-3.5M11 8v6M8 11h6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
</span>`;

            const dlBtn = document.createElement('a');
            dlBtn.className = 'image-lightbox__dl fa-card-dl-btn';
            dlBtn.href = item.dlUrl || item.url;
            dlBtn.download = safeName;
            dlBtn.title = 'Скачать';
            dlBtn.innerHTML = '<svg viewBox="0 0 14 14" fill="none"><path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
            dlBtn.addEventListener('click', (e) => e.stopPropagation());

            // Обновляем ссылку при фолбэке
            item._dlBtn = dlBtn;

            const skel = document.createElement('div');
            skel.className = 'fa-image-card__skeleton fa-media-loader';
            skel.innerHTML = this._mediaRingHtml(false);

            card.appendChild(bg);
            card.appendChild(skel);
            card.appendChild(img);
            if (window.MediaRing) window.MediaRing.loadImage(img, url, skel, { total: item.file && item.file.size, hash: item.file && item.file.thumbhash });
            else img.src = url;
            card.appendChild(overlay);
            if (!allItems || allItems.length <= 1) { card.appendChild(dlBtn); }
            return card;
        };

        const makeVideoCard = (item, idx, allItems) => {
            const name = item.name || 'video.mp4';
            const streamUrl = item.url;
            const dlUrl = item.dlUrl;

            const card = document.createElement('div');
            card.className = 'fa-image-card fa-video-card fa-image-card--loading';
            card.title = name;
            this._presizeMediaCard(card, item.file, 180);

            const bg = document.createElement('span');
            bg.className = 'fa-image-card__bg';
            bg.setAttribute('aria-hidden', 'true');

            const skel = document.createElement('div');
            skel.className = 'fa-image-card__skeleton fa-media-loader';
            skel.innerHTML = this._mediaRingHtml(true);

            const video = document.createElement('video');
            video.className = 'fa-video-card__video';
            video.src = streamUrl;
            const source = document.createElement('source');
            source.src = streamUrl;
            source.type = item.mime;
            video.appendChild(source);

            this._bindVideoPreviewLoop(video, 5);

            if (window.MediaRing) window.MediaRing.bindVideo(video, skel, item.file && item.file.size, item.file && item.file.thumbhash);

            const onMeta = () => this._applyVideoCardAspect(video);
            if (video.readyState >= 1 && video.videoWidth > 0) {
                onMeta();
            } else {
                video.addEventListener('loadedmetadata', onMeta, { once: true });
            }
            // лоадер снимаем по первому кадру (loadeddata), как у картинки по load:
            // на loadedmetadata кадра ещё нет и вместо кольца видна пустая подложка
            const onFrame = () => card.classList.remove('fa-image-card--loading');
            if (video.readyState >= 2) onFrame();
            else video.addEventListener('loadeddata', onFrame, { once: true });
            video.addEventListener('error', () => {
                card.classList.remove('fa-image-card--loading');
            }, { once: true });

            const playBadge = document.createElement('span');
            playBadge.className = 'fa-collage__play';
            playBadge.setAttribute('aria-hidden', 'true');
            playBadge.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
            
            const dlBtn = document.createElement('a');
            dlBtn.className = 'image-lightbox__dl fa-card-dl-btn';
            dlBtn.href = dlUrl;
            dlBtn.download = name;
            dlBtn.title = 'Скачать';
            dlBtn.innerHTML = '<svg viewBox="0 0 14 14" fill="none"><path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
            dlBtn.addEventListener('click', (e) => e.stopPropagation());

            card.addEventListener('click', () => this._openMediaLightbox(allItems, idx));
            if (typeof this._showFileContextMenu === 'function') {
                card.addEventListener('contextmenu', (e) => {
                    e.preventDefault();
                    this._showFileContextMenu(e, { name, url: dlUrl, chatId: this.currentChat });
                });
            }

            card.appendChild(bg);
            card.appendChild(skel);
            card.appendChild(video);
            card.appendChild(playBadge);
            if (!allItems || allItems.length <= 1) { card.appendChild(dlBtn); }
            return card;
        };

        const makeMediaCollage = (allItems) => {
            const n = allItems.length;
            const shown = allItems.slice(0, 4);
            const layout = n === 2 ? 'two' : n === 3 ? 'three' : 'four';
            const collage = document.createElement('div');
            collage.className = `fa-media-collage fa-media-collage--${layout}`;

            shown.forEach((item, i) => {
                const cell = document.createElement('button');
                cell.type = 'button';
                cell.className = 'fa-collage__cell fa-collage__cell--loading' + (item.isVideo ? ' fa-collage__cell--video' : '');
                cell.title = item.name || '';

                const skel = document.createElement('div');
                skel.className = 'fa-image-card__skeleton fa-media-loader';
                skel.innerHTML = this._mediaRingHtml(item.isVideo);
                cell.appendChild(skel);

                if (item.isVideo) {
                    const video = document.createElement('video');
                    video.className = 'fa-collage__video';
                    video.src = item.url;
                    const source = document.createElement('source');
                    source.src = item.url;
                    source.type = item.mime;
                    video.appendChild(source);

                    this._bindVideoPreviewLoop(video, 5);

                    if (window.MediaRing) window.MediaRing.bindVideo(video, skel, item.file && item.file.size, item.file && item.file.thumbhash);

                    const onLoaded = () => cell.classList.remove('fa-collage__cell--loading');
                    if (video.readyState >= 2) onLoaded();
                    else {
                        video.addEventListener('loadeddata', onLoaded, { once: true });
                        video.addEventListener('error', onLoaded, { once: true });
                    }
                    cell.appendChild(video);

                    const playBadge = document.createElement('span');
                    playBadge.className = 'fa-collage__play';
                    playBadge.setAttribute('aria-hidden', 'true');
                    playBadge.innerHTML = '<svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
                    cell.appendChild(playBadge);
                } else {
                    const bg = document.createElement('span');
                    bg.className = 'fa-image-card__bg';
                    bg.setAttribute('aria-hidden', 'true');
                    if (item.url && item.url !== '#') {
                        bg.style.backgroundImage = `url("${item.url.replace(/"/g, '\"')}")`;
                    }
                    cell.appendChild(bg);

                    const img = document.createElement('img');
                    img.className = 'fa-collage__img';
                    img.alt = this.escapeHtml(item.name || 'image');
                    img.loading = 'lazy';
                    if (window.MediaRing) window.MediaRing.loadImage(img, item.url, skel, { total: item.file && item.file.size, hash: item.file && item.file.thumbhash });
                    else img.src = item.url;
                    let triedFallback = false;
                    const onImgLoad = () => {
                        cell.classList.remove('fa-collage__cell--loading');
                        const activeSrc = img.currentSrc || img.src || item.url;
                        if (!/^blob:/.test(activeSrc)) item.url = activeSrc;
                        if (activeSrc && activeSrc !== '#') {
                            bg.style.backgroundImage = `url("${activeSrc.replace(/"/g, '\"')}")`;
                            if (item._dlBtn) item._dlBtn.href = item.dlUrl || activeSrc;
                        }
                    };
                    if (img.complete && img.naturalWidth > 0) onImgLoad();
                    else img.addEventListener('load', onImgLoad);
                    img.addEventListener('error', () => {
                        if (!triedFallback && item.fallbackUrl && item.fallbackUrl !== '#' && item.fallbackUrl !== img.getAttribute('src')) {
                            triedFallback = true;
                            img.src = item.fallbackUrl;
                            return;
                        }
                        cell.classList.remove('fa-collage__cell--loading');
                        cell.classList.add('fa-image-card--error');
                    });
                    cell.appendChild(img);

                    if (!(n > 4 && i === 3)) {
                        const overlay = document.createElement('div');
                        overlay.className = 'fa-image-card__overlay';
                        overlay.innerHTML = `
<span class="fa-image-card__zoom" aria-hidden="true">
  <svg viewBox="0 0 24 24" fill="none"><circle cx="11" cy="11" r="7" stroke="currentColor" stroke-width="1.8"/><path d="M20 20l-3.5-3.5M11 8v6M8 11h6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
</span>`;
                        cell.appendChild(overlay);
                    }
                }

                if (n > 4 && i === 3) {
                    const more = document.createElement('span');
                    more.className = 'fa-collage__more';
                    more.textContent = `+${n - 4}`;
                    cell.appendChild(more);
                } else {
                    
                }

                cell.addEventListener('click', () => this._openMediaLightbox(allItems, i));
                if (typeof this._showFileContextMenu === 'function') {
                    cell.addEventListener('contextmenu', (e) => {
                        e.preventDefault();
                        this._showFileContextMenu(e, {
                            name: item.name,
                            url: item.isVideo ? item.dlUrl : item.url,
                            chatId: this.currentChat
                        });
                    });
                }

                collage.appendChild(cell);
            });

            return collage;
        };

        // Разделяем на визуальные медиафайлы (в порядке следования) и обычные файлы.
        const visualFiles = files.filter(f => isImageFile(f) || isVideoFile(f));
        const otherFiles = files.filter(f => !isImageFile(f) && !isVideoFile(f));

        const wrap = document.createElement('div');
        wrap.className = 'fa-bot-files';

        if (visualFiles.length) {
            if (visualFiles.some(isImageFile)) this._removeImageGenSkeleton();
            const mediaItems = visualFiles.map(resolveMediaItem);
            const gallery = document.createElement('div');
            gallery.className = 'fa-image-gallery';
            if (mediaItems.length === 1) {
                const single = mediaItems[0];
                gallery.appendChild(single.isVideo
                    ? makeVideoCard(single, 0, mediaItems)
                    : makeImageCard(single, 0, mediaItems));
            } else {
                gallery.appendChild(makeMediaCollage(mediaItems));
            }
            wrap.appendChild(gallery);
        }

        // > 3 файлов: страницы по 3 чипа, листаются по горизонтали (как fa-tiles__track).
        const PAGE_SIZE = 3;
        const chips = otherFiles.map(f => makeChip(f));
        if (chips.length > PAGE_SIZE && window.FileTiles?.pager) {
            const pg = window.FileTiles.pager(chips, PAGE_SIZE);
            window.FileTiles.edgeFade?.(pg.querySelector('.fa-pager__track'));
            wrap.appendChild(pg);
        } else if (chips.length) {
            // Ряд карточек: на ПК в одну линию со скроллом по X, на мобиле столбиком.
            const row = document.createElement('div');
            row.className = 'fa-chip-row';
            chips.forEach(c => row.appendChild(c));
            wrap.appendChild(row);
            window.FileTiles?.edgeFade?.(row);
        }

        return wrap;
    }

    /* ══════════════════════════════════════════
       CHAT DROPDOWN (три точки)
    ══════════════════════════════════════════ */
    _toggleChatDropdown(btn) {
        const existing = document.querySelector('.chat-item-dropdown');
        if (existing) {
            existing.remove();
            if (existing.dataset.forChat === btn.dataset.menuChatId) return;
        }

        const chatId = btn.dataset.menuChatId;
        const chat = this.chats.find(c => String(c.id) === String(chatId)) || {};

        const dropdown = document.createElement('div');
        dropdown.className = 'chat-item-dropdown';
        dropdown.dataset.forChat = btn.dataset.menuChatId;

        const makeItem = (className, text, iconSvg, onClick) => {
            const item = document.createElement('button');
            item.className = className;
            item.type = 'button';
            item.innerHTML = `<span class="chat-item-dropdown-icon" aria-hidden="true">${iconSvg}</span><span class="chat-item-dropdown-text">${text}</span>`;
            item.addEventListener('click', (e) => {
                e.stopPropagation();
                dropdown.remove();
                onClick();
            });
            return item;
        };

        const iconEdit = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M12 20h9"/><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/></svg>';
        const iconStar = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M12 3.8l2.56 5.2 5.74.84-4.15 4.05.98 5.72L12 16.9 6.87 19.6l.98-5.72L3.7 9.84l5.74-.84L12 3.8z"/></svg>';
        const iconTrash = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M3 6h18"/><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" d="M10 11v6M14 11v6"/></svg>';

        dropdown.appendChild(makeItem('chat-item-dropdown-action', 'Переименовать чат', iconEdit, () => this._renameChat(chatId, chat)));
        const agentSection = document.createElement('div');
        agentSection.className = 'chat-item-dropdown-section';
        agentSection.textContent = 'Мини-агент';
        dropdown.appendChild(agentSection);
        dropdown.appendChild(makeItem('chat-item-dropdown-action', 'Переименовать агента', iconEdit, () => window.ChatMiniAgents?.edit(this, chatId, 'agent')));
        const iconShape = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M12 3 21 9 18 20H6L3 9Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>';
        dropdown.appendChild(makeItem('chat-item-dropdown-action', 'Изменить форму', iconShape, () => window.ChatMiniAgents?.choose(this, chatId)));
        const divider = document.createElement('div');
        divider.className = 'chat-item-dropdown-divider';
        dropdown.appendChild(divider);
        dropdown.appendChild(makeItem('chat-item-dropdown-action', chat.is_favorite ? 'Убрать из избранного' : 'В избранное', iconStar, () => this._favoriteChat(chatId, !chat.is_favorite)));
        dropdown.appendChild(makeItem('chat-item-dropdown-delete', 'Удалить', iconTrash, () => this._deleteChat(chatId)));

        dropdown.addEventListener('keydown', e => {
            if (e.key === 'Escape') {
                e.preventDefault(); e.stopPropagation(); dropdown.remove(); btn.focus({ preventScroll: true });
                return;
            }
            if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
            e.preventDefault(); e.stopPropagation();
            const items = [...dropdown.querySelectorAll('button')];
            const current = items.indexOf(document.activeElement);
            const next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1
                : (current + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
            items[next]?.focus({ preventScroll: true });
        });
        window.AnchoredPopup.attach(dropdown, btn);
        dropdown.querySelector('button')?.focus({ preventScroll: true });
    }

    _renameChat(chatId) {
        return window.ChatMiniAgents?.edit(this, chatId, 'chat');
    }

    async _favoriteChat(chatId, isFavorite) {
        try {
            await fetch(`/api/chats/${chatId}/favorite`, {
                method: 'POST',
                credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_favorite: isFavorite })
            });

            const card = document.querySelector(`.chat-item[data-chat-id="${chatId}"]`);
            if (card) {
                card.classList.add('chat-item-moving');
                setTimeout(() => card.classList.remove('chat-item-moving'), 280);
            }

            this.chats = this.chats.map(c => c.id === chatId ? { ...c, is_favorite: isFavorite } : c);
            this.renderChats(this.chats);
        } catch (err) {
            console.error('favoriteChat error:', err);
        }
    }

    _deleteChat(chatId) {
        // Убираем старую модалку если была
        document.getElementById('delete-chat-modal-overlay')?.remove();

        const overlay = document.createElement('div');
        overlay.id = 'delete-chat-modal-overlay';
        overlay.className = 'delete-chat-modal-overlay';

        overlay.innerHTML = `
<div class="delete-chat-modal">
    <div class="delete-chat-modal__icon">
        <span class="chat-item-dropdown-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
                <path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M3 6h18"/>
                <path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/>
                <path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>
                <path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" d="M10 11v6M14 11v6"/>
            </svg>
        </span>
    </div>
    <div class="delete-chat-modal__title">Удалить чат?</div>
    <p class="delete-chat-modal__text">Это действие необратимо. История сообщений будет удалена.</p>
    <div class="delete-chat-modal__actions">
        <button class="delete-chat-modal__cancel" type="button">Отмена</button>
        <button class="delete-chat-modal__confirm" type="button">Удалить</button>
    </div>
</div>`;

        overlay.querySelector('.delete-chat-modal__cancel').addEventListener('click', () => overlay.remove());
        overlay.addEventListener('click', (e) => { if (e.target === overlay) overlay.remove(); });
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape') overlay.remove(); }, { once: true });

        overlay.querySelector('.delete-chat-modal__confirm').addEventListener('click', async () => {
            overlay.remove();
            try {
                await fetch(`/api/chats/${chatId}/delete`, {
                    method: 'POST',
                    credentials: 'include',
                });
            } catch (err) {
                console.error('deleteChat error:', err);
            }
            // Убираем из локального списка и перерисовываем только сайдбар
            this.chats = this.chats.filter(c => c.id !== chatId);
            if (this._chatsTotal) this._chatsTotal--;
            this.renderChats(this.chats);
            // Чат удалён — выбрасываем его черновик ввода.
            this._clearInputDraft(chatId);
            // Сбрасываем интерфейс ТОЛЬКО если удалили именно открытый чат
            if (this.currentChat === chatId) {
                this.currentChat = null;
                window.ToolsPanel?.saveUserSettings?.({ active_chat_id: null });
                if (this.ws) {
                    this._wsIntentionalClose = true;
                    this.ws.close();
                    this.ws = null;
                }
                const messagesContainer = document.querySelector('.chat-messages');
                if (messagesContainer) {
                    messagesContainer.innerHTML = ''; 
                }
                document.querySelectorAll('.chat-item').forEach(i => i.classList.remove('active'));
                document.querySelector('.chat-main-inner')?.classList.remove('chat-active');
                // Сбрасываем dataset чтобы renderMessageInput не пропустил рендер
                const inputContainer = this.getInputContainer();
                if (inputContainer) delete inputContainer.dataset.renderedChat;
                await this.renderMessageInput();
            }
        });

        document.body.appendChild(overlay);
    }

    generateChatId() {
        // UUID v4 — глобально уникальный id чата, исключает коллизии.
        if (window.crypto && crypto.randomUUID) {
            return crypto.randomUUID();
        }
        // Фолбэк для старых браузеров (RFC4122 v4).
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
            const r = (Math.random() * 16) | 0;
            const v = c === 'x' ? r : (r & 0x3) | 0x8;
            return v.toString(16);
        });
    }

    /* ══════════════════════════════════════════
       SEND
    ══════════════════════════════════════════ */
    async sendMessage(customText = null, pollAnswer = null) {
        const isCustom = typeof customText === 'string';
        const container = this.getInputContainer();
        const field   = container?.querySelector('#message-input');
        const sendBtn = container?.querySelector('#send-btn');
        if (!field && !isCustom) return;

        let _sendChatId = this.currentChat;
        let navigation = this._miniNavigationVersion || 0;
        let allocation = null;
        const isCurrentSend = () => (this._miniNavigationVersion || 0) === navigation
            && String(this.currentChat) === String(_sendChatId);
        const draft = !isCustom && field ? (field.tagName === 'TEXTAREA' ? field.value : {
            html: field.innerHTML,
            chips: [...(this._pendingChips || [])],
            asFile: [...(this._fileChips || [])],
        }) : null;
        const preserveDraft = () => {
            if (!draft) return;
            if (!this._inputDrafts) this._inputDrafts = {};
            const key = this._inputDraftKey(_sendChatId);
            const saved = this._inputDrafts[key];
            if (!saved || (typeof saved === 'object' && !saved.html && !saved.chips?.length && !saved.asFile?.length)) {
                this._inputDrafts[key] = draft;
            }
        };

        if (!isCustom && this._runState === 'running') {
            await this.stopCurrentRun();
            return;
        }
        if (this._runState !== 'idle') return;

        const text = isCustom ? customText.trim() : this.getInputText();
        const hasAttached = !isCustom && this.hasAttachedFiles();
        if (!text && !hasAttached) return;

        if (!isCustom && text && /^\/(chat-id|workspaces)$/i.test(text.trim())) {
            await this._executeSlashCommand(text.trim().toLowerCase());
            return;
        }

        if (!this.isAgentAvailable()) {
            await window.ModelPicker?.loadModels?.(true);
            if (!isCurrentSend()) return;
            if (!this.isAgentAvailable()) {
                this.showToast('Сервис агента недоступен. Отправка запросов временно отключена.');
                this._syncSendButtonState();
                return;
            }
        }

        const attachedMeta = hasAttached ? (window.FileAttach?.getFilesMeta?.() || []) : [];
        const chatPreviewText = text || (attachedMeta[0]?.name ? `📎 ${attachedMeta[0].name}` : 'Файл');

        if (!this.currentChat) {
            if (!isCustom && field) {
                this.clearInput(field);
                this._clearInputDraft(null);
            }
            const newChatId = this.generateChatId();
            const identity = window.ChatMiniAgents?.randomIdentity?.() || {};
            const dropNode = window.StartThread?.prepareDrop?.();
            this._sendingInFlightChat = String(newChatId);
            _sendChatId = newChatId;
            // Экран переключаем сразу, как в main. Запись чата и мини-агента идёт
            // фоном; send_message ниже ждёт её, чтобы агент уже знал своё имя.
            allocation = this._allocateSidebarChat(chatPreviewText, { chat_id: newChatId, ...identity })
                .then(() => {
                    const chat = this.chats.find(c => String(c.id) === String(newChatId));
                    if (chat && (chat.mini_agent_type !== identity.mini_agent_type
                        || chat.mini_agent_name !== identity.mini_agent_name)) this.renderChats(this.chats);
                })
                .catch(error => console.error('New chat allocation failed:', error));
            this.chats.push({
                id: newChatId,
                last_message: chatPreviewText,
                timestamp: new Date().toISOString(),
                ...identity
            });
            this.renderChats(this.chats);
            window.FileAttach?.moveTo?.('a:' + this._inputDraftKey(newChatId));
            const opening = this.openChat(newChatId, { isNewChat: true });
            navigation = this._miniNavigationVersion || 0;
            await opening;
            if (!isCurrentSend()) {
                preserveDraft();
                if (String(this._sendingInFlightChat) === String(_sendChatId)) this._sendingInFlightChat = null;
                return;
            }
            dropNode?.(newChatId);
        } else {
            const existing = this.chats.find(c => c.id === this.currentChat);
            if (existing) {
                existing.last_message = chatPreviewText;
                existing.last_from_bot = false;
                existing.timestamp = new Date().toISOString();
                this.renderChats(this.chats);
            }
        }

        this._botAnswered = false;
        this._hardResetStreamState(this.currentChat);

        const msgId = `msg-${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
        const _optimisticFiles = isCustom ? [] : (window.FileAttach?.getPreviewItems?.() ?? window.FileAttach?.getFilesMeta() ?? []);
        // Снимок вложений: композер очищается сразу после отправки, а файлы
        // грузятся уже из сообщения в ленте (с анимацией прогресса).
        const _filesSnap = (isCustom || window.QueryMode?.isModel()) ? [] : (window.FileAttach?.getFiles?.() ?? []);
        const _filesMetaSnap = isCustom ? [] : (window.FileAttach?.getFilesMeta?.() ?? []);
        _fm('send', { chat: this.currentChat });
        this.addMessage({ message: text, is_from_bot: false, id: msgId, created_at: new Date().toISOString(), files: _optimisticFiles });
        this._scrollToUserMessageAndReserve();

        // Если ни одна категория инструментов не выбрана — агент работает
        // с ограниченным функционалом. Подсказываем облачком прямо в ленте.
        try {
            const _selTools = window.ToolsPanel?.getSelectedCategories() ?? [];
            if (_selTools.length === 0) this._showNoToolsHint();
        } catch (_) {}

        if (!isCustom && field) {
            this.clearInput(field);
            // Черновик отправлен — чистим и стартовый ключ, и ключ этого чата.
            this._clearInputDraft(null);
            this._clearInputDraft(this.currentChat);
        }
        sendBtn?.classList.remove('active');
        let _upTracker = null;
        if (_filesSnap.length) {
            window.FileAttach?.clear();
            this.getInputContainer()?.querySelector('#attach-btn')?.classList.remove('has-files');
            _upTracker = window.UploadProgress?.track(() =>
                this.getMessagesContainer()?.querySelector(`.user-message-wrapper[data-message-id="${msgId}"]`) || null) || null;
        }
        const _curSt = this._ensureStream(this.currentChat);
        if (_curSt) {
            _curSt.runStartedAt = Date.now();
            _curSt.reasoningDurationSec = 1;
        }

        this._runState = 'running';
        this._markChatRunning(this.currentChat, true);
        this._loopWaiting = false;
        this._setSendButtonMode('stop');
        this._sendingInFlightChat = String(_sendChatId);
        this._sendingInFlightNavigation = navigation;
        // The optimistic message is committed; navigation only gates response UI updates.

        try {
            await this._waitForWS();
            if (allocation) await allocation;

            // ВАЖНО: файлы заливаем ДО отправки сообщения. Иначе на сервере
            // возникает гонка — kafka-сообщение долетает мгновенно и
            // wait_for_files стартует раньше, чем upload_files успеет
            // закодировать/сохранить картинку (для тяжёлых png не влезали
            // в 20с ожидания → images=[] → analyze/generate работали впустую).
            // Текстовые файлы лёгкие и успевали случайно — отсюда «git.txt
            // подгрузился, а картинка нет». Теперь порядок детерминирован.
            // Загрузка может не пройти (контур режет или держит вложения).
            // Сообщение уходит в любом случае: has_files только при успехе,
            // иначе агент ждал бы файлы впустую. Имена недошедших файлов
            // уходят в files_failed, агент скажет о них пользователю.
            let _hasFiles = false;
            let _filesFailed = [];
            if (_filesSnap.length > 0) {
                const _upRes = await window.FileAttach?.upload(this.currentChat, msgId, {
                    files:      _filesSnap,
                    onProgress: (p) => _upTracker?.progress(p),
                    onSent:     () => _upTracker?.sent(),
                });
                _hasFiles = !!(_upRes && _upRes.ok);
                if (_hasFiles) _upTracker?.done();
                else {
                    _filesFailed = _filesSnap.map(f => f.name);
                    _upTracker?.fail(_upRes ? `Не загружено (ошибка ${_upRes.status})` : 'Не загружено: нет связи');
                }
            }

            const resp = await fetch('/api/chats/send_message', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                redirect: 'manual',
                body: JSON.stringify({
                    chat_id:        _sendChatId,
                    message:        text,
                    message_id:     msgId,
                    task_ids:       window.TaskHint?.consume(_sendChatId, text),   // ручной триггер задачника
                    type_query:     window.QueryMode?.get() ?? 'agent',   // agent | model (MauDel без тулов)
                    agent_model:    window.ModelPicker?.getModel() ?? 'coder',
                    reasoning_level: window.ModelPicker?.getReasoningLevel?.() ?? null,
                    selected_tools: window.ToolsPanel?.getSelectedCategories() ?? [],
                    context_size:   window.ToolsPanel?.getContextSize()   ?? 'medium',
                    loop:            window.ToolsPanel?.getLoopEnabled() ?? false,
                    loop_instruction: window.ToolsPanel?.getLoopEnabled() ? text : '',
                    has_files:      _hasFiles,
                    files:          _hasFiles ? _filesMetaSnap : [],
                    ...(_filesFailed.length ? { files_failed: _filesFailed } : {}),
                    timezone_name:  (Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/Moscow'),
                    tz_offset_minutes: new Date().getTimezoneOffset(),
                    ...(pollAnswer ? { poll_answer: pollAnswer } : {})
                })
            });
            if (!isCurrentSend()) return;
            if (window.__isAuthRedirectOrUnauthorized?.(resp)) {
                try {
                    sessionStorage.setItem('catchpm:pending_send_after_auth', JSON.stringify({
                        chatId: _sendChatId,
                        text: text,
                        pollAnswer: pollAnswer || null,
                        ts: Date.now()
                    }));
                    sessionStorage.setItem('catchpm:restore_chat_id', String(_sendChatId || ''));
                } catch (_) {}
                window.__onAuthSessionExpired?.({ forceReload: true });
                return;
            }
            try {
                const j = await resp.clone().json();
                if (!isCurrentSend()) return;
                this._activeRequestId = j?.request_id || null;
                if (j?.packed) this._applyPackedUserMessage(_sendChatId, msgId, j.packed);
                if (j?.request_id) _fm('gateway', { chat: this.currentChat, request_id: j.request_id });
                if (j?.active_requests !== undefined) {
                    this._updateActiveRequestsUI(this.currentChat, j.active_requests);
                }
            } catch (_) {
                if (isCurrentSend()) this._activeRequestId = null;
            }
        } catch (err) {
            console.error('sendMessage error:', err);
            _upTracker?.fail('Не отправлено');
            if (!isCurrentSend()) return;
            this._runState = 'idle';
            this._markChatRunning(this.currentChat, false);
            this._setSendButtonMode('send');
            this._activeRequestId = null;
        } finally {
            if (this._sendingInFlightNavigation === navigation) {
                this._sendingInFlightChat = null;
                this._sendingInFlightNavigation = null;
            }
        }
    }

    /**
     * После отправки сообщения пользователя:
     * 1. Скроллит chat-messages так, чтобы сообщение было у верхней границы (+ небольшой margin)
     * 2. Создаёт растущий placeholder под ответ бота
     * 3. Удаляет placeholder когда бот начинает отвечать
     */
    _scrollToUserMessageAndReserve() {
        const msgContainer = this.getMessagesContainer();
        if (!msgContainer) return;

        // Находим последний wrapper пользователя
        const wrappers = msgContainer.querySelectorAll('.user-message-wrapper');
        const lastWrapper = wrappers[wrappers.length - 1];
        if (!lastWrapper) return;

        const TOP_MARGIN = 16; // px от верхней границы chat-messages

        // Ждём окончания fly-анимации (0.38s = 380ms) и скроллим.
        // Таймер привязан к чату: если за 400 мс переключили чат или ответ
        // уже пришёл, волну не создаём.
        const reserveChat = String(this.currentChat);
        if (this._reserveTimer) clearTimeout(this._reserveTimer);
        this._reserveTimer = setTimeout(() => {
            this._reserveTimer = null;
            if (String(this.currentChat) !== reserveChat) return;
            // Ответ send_message с packed (JSON правок документа, картинки, видео
            // ушёл в файл) пересоздаёт узел сообщения. Берём актуальный, иначе
            // таймер выходил и волна ожидания не появлялась.
            let wrapper = lastWrapper;
            if (!wrapper.isConnected) {
                const all = msgContainer.querySelectorAll('.user-message-wrapper');
                wrapper = all[all.length - 1];
                if (!wrapper) return;
            }
            const containerRect = msgContainer.getBoundingClientRect();
            const wrapperRect   = wrapper.getBoundingClientRect();

            // Целевой scrollTop: сообщение оказывается у верха + отступ
            const targetScrollTop = msgContainer.scrollTop
                + (wrapperRect.top - containerRect.top)
                - TOP_MARGIN;

            msgContainer.scrollTo({ top: targetScrollTop, behavior: 'smooth' });

            // Волна под ответ бота — только если #send-btn горит «Стопом»
            this._syncBotPlaceholder();
        }, 400); // чуть позже fly-анимации
    }

    /**
     * Создаёт placeholder-блок под ответ бота.
     * Блок растёт вместе с контентом контейнера.
     * Удаляется автоматически когда бот начинает реально отвечать.
     */
    _createBotPlaceholder(msgContainer) {
        const st = this._resolveStream(this.currentChat);
        if (!this._isRunIndicatorOn()) return;
        if (this._botAnswered && (st?.streamDone || st?.streamIsFinal)) return;

        this._removeBotPlaceholder();

        const placeholder = document.createElement('div');
        placeholder.id = 'agent-response-placeholder';
        placeholder.className = 'agent-placeholder';
        placeholder.innerHTML = this._waveIndicatorSVG();

        const userWrappers = msgContainer.querySelectorAll('.user-message-wrapper');
        const lastUser = userWrappers.length ? userWrappers[userWrappers.length - 1] : null;
        let activeBotEl = (st?.pendingBotEl && st.pendingBotEl.parentNode === msgContainer) ? st.pendingBotEl : null;
        if (!activeBotEl && lastUser) {
            let cur = lastUser.nextElementSibling;
            while (cur) {
                if (cur.classList?.contains('agent-message')) {
                    activeBotEl = cur;
                    break;
                }
                cur = cur.nextElementSibling;
            }
        }

        const taskRun = this._taskRunChat === String(this.currentChat) && !st?.pendingBotEl && !!activeBotEl;
        if (taskRun) {
            // Ход по задаче: агентский ответ уже стоит после последнего пользовательского — волна под ним.
            placeholder.classList.add('agent-placeholder--cont');
            msgContainer.appendChild(placeholder);
        } else if (activeBotEl && activeBotEl.parentNode === msgContainer) {
            msgContainer.insertBefore(placeholder, activeBotEl);
        } else if (lastUser && lastUser.nextSibling) {
            msgContainer.insertBefore(placeholder, lastUser.nextSibling);
        } else {
            msgContainer.appendChild(placeholder);
        }

        this._initPlaceholderGraph(placeholder);
        if (localStorage.getItem('fm:off') !== '1') window.FlowViz?.bindPlaceholder(placeholder);
        requestAnimationFrame(() => placeholder.classList.add('bg-ready'));

        msgContainer.scrollTop = msgContainer.scrollHeight;
    }

    /** Убирает placeholder. target — конкретный узел (для отложенного удаления);
     *  без него снимается текущий живой плейсхолдер. id снимаем сразу, чтобы
     *  гаснущий узел не находился querySelector'ами нового хода или чата. */
    _removeBotPlaceholder(target = null) {
        if (this._placeholderGuardTimer) {
            clearTimeout(this._placeholderGuardTimer);
            this._placeholderGuardTimer = null;
        }
        const ph = target || document.getElementById('agent-response-placeholder');
        if (!ph) return;
        this._stopPlaceholderGraph(ph);
        if (ph.id === 'agent-response-placeholder') ph.removeAttribute('id');
        ph.classList.add('placeholder-hide');
        setTimeout(() => ph.remove(), 300);
    }

    /** #send-btn горит в режиме «Стоп» (active + stop-mode): агент работает. */
    _isRunIndicatorOn() {
        const btn = this.getInputContainer()?.querySelector('#send-btn');
        return !!(btn && btn.classList.contains('active') && btn.classList.contains('stop-mode'));
    }

    /** Единое правило: волна-плейсхолдер живёт ровно пока #send-btn в режиме
     *  active + stop-mode. Вызывается из _setSendButtonMode/_syncSendButtonState
     *  и при возврате на вкладку агента. */
    _syncBotPlaceholder() {
        const container = this.getMessagesContainer();
        if (!container || !this.currentChat) return;
        const live = container.querySelector('#agent-response-placeholder');
        if (this._isRunIndicatorOn()) {
            if (this._loopWaiting) return;   // самоцикл между тиками: стоп горит, волну не поднимаем
            if (this._reserveTimer) return;  // сразу после отправки волну создаст таймер скролла
            if (live && !live.dataset.finishing) return;
            const st = this._resolveStream(this.currentChat);
            if (st?.streamDone || st?.streamIsFinal) return;
            this._createBotPlaceholder(container);
            return;
        }
        if (live && !live.dataset.finishing) this._removeBotPlaceholder(live);
    }

    /* ══════════════════════════════════════════
       ГЕНЕРАЦИЯ ИЗОБРАЖЕНИЙ: скелетон + лайтбокс
    ══════════════════════════════════════════ */

    /** Показывает скелетон генерации картинки в ленте (лоадер «Кольцо» + подпись).
     *  Живёт, пока тул generate_image работает; снимается, когда пришли
     *  реальные файлы (в _renderBotFiles) или ответ финализирован. */
    _showImageGenSkeleton() {
        const container = this.getMessagesContainer();
        if (!container) return;
        if (document.getElementById('image-gen-skeleton')) return;

        const skel = document.createElement('div');
        skel.id = 'image-gen-skeleton';
        skel.className = 'fa-image-gen-skeleton';
        skel.innerHTML = `
<div class="fa-image-card fa-image-card--gen">
  <div class="fa-image-card__skeleton fa-media-loader">${this._mediaRingHtml(false)}</div>
  <div class="fa-gen-caption">
    <span class="fa-gen-dot"></span>
    <span class="fa-gen-caption__text">Генерация изображения…</span>
  </div>
</div>`;
        container.appendChild(skel);
        container.scrollTop = container.scrollHeight;
    }

    _removeImageGenSkeleton() {
        const el = document.getElementById('image-gen-skeleton');
        if (!el) return;
        el.classList.add('fa-image-gen-skeleton--hide');
        setTimeout(() => el.remove(), 250);
    }

    /** Открывает картинку или галерею медиа в модальном лайтбоксе. */
    _openImageLightbox(url, name, imageKey) {
        this._openMediaLightbox([{
            isVideo: false,
            url,
            dlUrl: url,
            name: name || 'image',
            imageKey: imageKey || null,
        }], 0);
    }

    // Единый лоадер медиа «Кольцо» (media-ring.js, стили .fa-ring в chat.css).
    _mediaRingHtml(isVideo = false) {
        return window.MediaRing ? window.MediaRing.html(isVideo) : '';
    }

    _openMediaLightbox(items, startIdx = 0) {
        if (!Array.isArray(items) || !items.length) return;
        document.getElementById('image-lightbox')?.remove();

        let idx = Math.max(0, Math.min(items.length - 1, Number(startIdx) || 0));

        const buildDlName = (rawName, key, isVideo) => {
            const fallback = isVideo ? 'video.mp4' : 'image';
            const nm = String(rawName || fallback);
            let ext = nm.includes('.') ? nm.split('.').pop().toLowerCase() : (isVideo ? 'mp4' : 'jpg');
            if (!/^[a-z0-9]{2,5}$/.test(ext)) ext = isVideo ? 'mp4' : 'jpg';
            return key ? `img_${String(key).slice(0, 8)}.${ext}` : nm;
        };

        const overlay = document.createElement('div');
        overlay.id = 'image-lightbox';
        overlay.className = 'image-lightbox gc-lightbox';

        const box = document.createElement('div');
        box.className = 'image-lightbox__box';

        const bar = document.createElement('div');
        bar.className = 'image-lightbox__bar';
        bar.innerHTML = `
<span class="image-lightbox__name"></span>
<span class="image-lightbox__dim" title="Разрешение"></span>
<span class="gc-lb__counter"></span>
<a class="image-lightbox__dl" href="#" download title="Скачать">
  <svg viewBox="0 0 14 14" fill="none"><path d="M7 2v7M4 6l3 3 3-3M2 11h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
</a>
<button class="image-lightbox__close" type="button" title="Закрыть" aria-label="Закрыть">
  <svg viewBox="0 0 24 24" fill="none"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
</button>`;

        const mediaContainer = document.createElement('div');
        mediaContainer.className = 'image-lightbox__media-container';

        const prevBtn = document.createElement('button');
        prevBtn.type = 'button';
        prevBtn.className = 'gc-lb__nav gc-lb__nav--prev';
        prevBtn.setAttribute('aria-label', 'Назад');
        if (items.length < 2) prevBtn.hidden = true;
        prevBtn.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26" fill="none"><path d="M15 5l-7 7 7 7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

        const nextBtn = document.createElement('button');
        nextBtn.type = 'button';
        nextBtn.className = 'gc-lb__nav gc-lb__nav--next';
        nextBtn.setAttribute('aria-label', 'Вперёд');
        if (items.length < 2) nextBtn.hidden = true;
        nextBtn.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26" fill="none"><path d="M9 5l7 7-7 7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

        box.appendChild(bar);
        box.appendChild(mediaContainer);
        box.appendChild(prevBtn);
        box.appendChild(nextBtn);
        overlay.appendChild(box);
        document.body.appendChild(overlay);

        const nameEl = bar.querySelector('.image-lightbox__name');
        const dimEl = bar.querySelector('.image-lightbox__dim');
        const cntEl = bar.querySelector('.gc-lb__counter');
        const dlEl = bar.querySelector('.image-lightbox__dl');
        // Pro-разметка файлов агента (media-pro.js): кнопка перед «Скачать»
        const mediaPro = window.MediaPro?.bindLightbox({
            bar, before: dlEl, app: this,
            getItem: () => items[idx],
            getSrc: () => mediaContainer.querySelector('img')?.src || items[idx]?.url,
            closeLightbox: () => close(),
        });

        const revokeObjUrl = () => {
            if (overlay._objUrl) {
                URL.revokeObjectURL(overlay._objUrl);
                overlay._objUrl = null;
            }
        };

        let renderToken = 0;
        const showCurrent = () => {
            renderToken += 1;
            const myToken = renderToken;
            revokeObjUrl();
            mediaContainer.innerHTML = '';

            const it = items[idx] || {};
            const isVid = !!it.isVideo;
            const dlName0 = buildDlName(it.name, it.imageKey, isVid);
            nameEl.textContent = dlName0;
            nameEl.title = it.imageKey || dlName0;
            dimEl.textContent = '…';
            cntEl.textContent = items.length > 1 ? `${idx + 1}/${items.length}` : '';
            mediaPro?.refresh();
            const href0 = (isVid ? (it.dlUrl || it.url) : it.url) || '#';
            dlEl.setAttribute('href', href0);
            dlEl.setAttribute('download', dlName0);

            mediaContainer.classList.remove('is-ready', 'is-error');
            mediaContainer.classList.add('is-loading');
            const loader = document.createElement('div');
            loader.className = 'image-lightbox__loader';
            loader.setAttribute('role', 'status');
            loader.setAttribute('aria-label', 'Загрузка');
            loader.innerHTML = this._mediaRingHtml(isVid) + '<span class="image-lightbox__loader-text">Не удалось загрузить</span>';
            mediaContainer.appendChild(loader);
            const markReady = () => {
                if (myToken !== renderToken) return;
                mediaContainer.classList.remove('is-loading', 'is-error');
                mediaContainer.classList.add('is-ready');
            };
            const markError = () => {
                if (myToken !== renderToken) return;
                mediaContainer.classList.remove('is-loading');
                mediaContainer.classList.add('is-error');
            };

            if (isVid) {
                const video = document.createElement('video');
                video.className = 'image-lightbox__video';
                video.controls = true;
                video.autoplay = true;
                video.playsInline = true;
                video.setAttribute('playsinline', '');
                video.setAttribute('webkit-playsinline', '');
                video.src = it.url || '';
                if (it.mime) {
                    const source = document.createElement('source');
                    source.src = it.url || '';
                    source.type = it.mime;
                    video.appendChild(source);
                }
                video.addEventListener('loadedmetadata', () => {
                    if (myToken !== renderToken) return;
                    if (video.videoWidth && video.videoHeight) {
                        dimEl.textContent = `${video.videoWidth}×${video.videoHeight}`;
                    } else {
                        dimEl.textContent = '';
                    }
                });
                video.addEventListener('error', () => {
                    if (myToken !== renderToken) return;
                    dimEl.textContent = '';
                });
                video.addEventListener('loadedmetadata', markReady, { once: true });
                video.addEventListener('loadeddata', markReady, { once: true });
                video.addEventListener('error', markError, { once: true });
                mediaContainer.appendChild(video);
                if (window.MediaRing) window.MediaRing.bindVideo(video, loader, it.file && it.file.size);
            } else {
                const img = document.createElement('img');
                img.className = 'image-lightbox__img';
                img.alt = this.escapeHtml(dlName0);
                img.addEventListener('load', () => { if (img.naturalWidth > 0) markReady(); });
                // при fetch-фоллбэке src меняется; ошибку считаем финальной только для прямого url
                img.addEventListener('error', markError);
                img.addEventListener('load', () => {
                    if (myToken !== renderToken) return;
                    if (img.naturalWidth && img.naturalHeight) {
                        dimEl.textContent = `${img.naturalWidth}×${img.naturalHeight}`;
                    } else {
                        dimEl.textContent = '';
                    }
                });
                img.addEventListener('error', () => {
                    if (myToken !== renderToken) return;
                    dimEl.textContent = '';
                });

                const applyKey = (key) => {
                    if (!key || myToken !== renderToken) return;
                    const dlName = buildDlName(it.name, key, false);
                    nameEl.textContent = dlName;
                    nameEl.title = key;
                    dlEl.setAttribute('download', dlName);
                };

                const MR = window.MediaRing;
                const hit = MR && MR.cached(it.url);
                if (hit) {
                    // уже загружена карточкой/коллажем — без повторного запроса
                    img.src = hit;
                    applyKey(MR.keyOf(it.url));
                } else if (MR) {
                    MR.fetchProgress(it.url, {
                        total: it.file && it.file.size,
                        onProgress: (l, t) => { if (myToken === renderToken) MR.setProgress(loader, l, t); },
                    }).then(({ blob, imageKey: key }) => {
                        const objUrl = URL.createObjectURL(blob);
                        MR.track(it.url, objUrl, blob.size, key);   // кеш владеет blob, отзовёт при вытеснении
                        if (myToken !== renderToken) return;
                        img.src = objUrl;
                        dlEl.setAttribute('href', objUrl);
                        applyKey(key);
                    }).catch(() => {
                        if (myToken !== renderToken) return;
                        MR.reset(loader);
                        img.src = it.url;
                    });
                } else {
                    img.src = it.url;
                }
                

                                // --- ЗУМ И МОБИЛЬНЫЕ ЖЕСТЫ ---

                                let scale = 1, panX = 0, panY = 0;

                                const applyTransform = () => {

                                    img.style.transform = `translate(${panX}px, ${panY}px) scale(${scale})`;

                                };

                                const resetZoom = () => {

                                    scale = 1; panX = 0; panY = 0;

                                    img.style.transition = 'transform 0.2s ease-out';

                                    applyTransform();

                                };

                                

                                let dragging = false, lastX, lastY;

                                let touchStartDist = 0, touchStartScale = 1;

                                let lastTap = 0;

                                

                                const clampPan = () => {

                                    if (scale <= 1) { panX = 0; panY = 0; return; }

                                    const rect = img.getBoundingClientRect();

                                    const boxRect = mediaContainer.getBoundingClientRect();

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

                                        clampPan(); applyTransform();

                                    }

                                }, { passive: false });

                

                                img.addEventListener('touchend', (e) => {

                                    if (e.touches.length === 0) {

                                        const now = Date.now();

                                        if (now - lastTap < 300) {

                                            if (scale > 1.05) resetZoom();

                                            else { scale = 2.25; applyTransform(); }

                                        }

                                        lastTap = now;

                                        if (scale <= 1) resetZoom();

                                        img.style.transition = 'transform 0.08s ease-out';

                                    }

                                });

                                // -----------------------------

                
                mediaContainer.appendChild(img);
            }
        };

        const nav = (delta) => {
            if (items.length < 2) return;
            idx = (idx + delta + items.length) % items.length;
            showCurrent();
        };

        prevBtn.addEventListener('click', (e) => { e.stopPropagation(); nav(-1); });
        nextBtn.addEventListener('click', (e) => { e.stopPropagation(); nav(1); });

        const close = () => {
            overlay.classList.add('image-lightbox--hide');
            setTimeout(() => overlay.remove(), 200);
            document.removeEventListener('keydown', onKey);
            revokeObjUrl();
        };
        const onKey = (e) => {
            if (window.MediaPro?.isOpen()) return;   // клавиши забирает Pro-редактор
            if (e.code === 'KeyP' && !e.ctrlKey && !e.metaKey && !e.altKey
                && !/^(INPUT|TEXTAREA|SELECT)$/.test(e.target?.tagName || '')) { mediaPro?.open(); return; }
            if (e.key === 'Escape') close();
            else if (e.key === 'ArrowLeft') nav(-1);
            else if (e.key === 'ArrowRight') nav(1);
        };

        overlay.addEventListener('click', (e) => {
            if (e.target === overlay || e.target === box || e.target === mediaContainer) close();
        });
        bar.querySelector('.image-lightbox__close').addEventListener('click', close);
        bar.querySelector('.image-lightbox__dl').addEventListener('click', (e) => e.stopPropagation());
        document.addEventListener('keydown', onKey);

        showCurrent();
        requestAnimationFrame(() => overlay.classList.add('image-lightbox--shown'));
    }


    /* ══════════════════════════════════════════
       WEBSOCKET
    ══════════════════════════════════════════ */
    connectWebSocket(chatId) {
        const key = String(chatId);

        // ВАРИАНТ 2: если для ЭТОГО чата уже есть живой сокет — не пересоздаём.
        // (могли вернуться в фоновый стримящий чат — его сокет держим открытым)
        const existing = this._sockets[key];
        if (existing &&
            (existing.readyState === WebSocket.OPEN ||
             existing.readyState === WebSocket.CONNECTING)) {
            return;
        }

        const st = this._ensureStream(key);
        if (!st.streamingActive && !st.reasoningWrapEl) {
            st.pendingBotEl   = null;
            st.pendingBotText = '';
        }

        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const wasReconnect = (this._wsReconnectAttempts || 0) > 0;
        // ChatTransport (chat-transport.js): WebSocket, при блокировке — SSE с тем же интерфейсом.
        const ws = window.ChatTransport
            ? window.ChatTransport.connect(chatId)
            : new WebSocket(`${protocol}//${window.location.host}/ws/chat/${chatId}`);
        this._sockets[key] = ws;

        ws.onopen = () => {
            this._wsReconnectAttempts = 0;
            const needResync = wasReconnect || this._wasOfflineOrDisconnected || this._messagesLoadFailedChat === key;
            this._wasOfflineOrDisconnected = false;
            if (needResync) {
                this.loadChats?.().catch(() => {});
            }
            if (String(this.currentChat) === key && String(this._sendingInFlightChat) !== key && (needResync || this._runState === 'running' || this._runState === 'stopping')) {
                (async () => {
                    if (needResync) {
                        await this._syncMissedMessages(key).catch(() => {});
                    }
                    await this._restoreRunningUI(key).catch(() => {});
                })();
            }
        };

        ws.onmessage = (event) => this._onWsMessage(key, event);
        ws.onerror   = (e) => console.warn(`WS error chat=${key}:`, e);
        ws.onclose   = (event) => this._onWsClose(key, ws, event);
    }

    /* Обработчик входящих сообщений WS конкретного чата (замкнут на chatId).
       Пишет в стрим ЭТОГО чата (this._streams[chatId]) напрямую — поэтому
       фоновый чат стримит корректно, даже когда открыт другой. */
    _applyRealtimeContext(chatId, msg) {
        window.MemoryPanel?.update(String(chatId), msg.message_id, msg.context);
        window.AttachmentsPanel?.refresh(String(chatId));
    }

    _onWsMessage(chatId, event) {
            const key = String(chatId);
            const st = this._ensureStream(key);
            // Активен ли этот чат сейчас на экране — только для него трогаем
            // общий UI (статусы, скелетоны, скролл). Фоновый пишет в свой узел.
            const isActive = String(this.currentChat) === key;
            const msg = JSON.parse(event.data);

            // FlowMap: служебные события пути запроса (accepted / agent_start / tool_*).
            // Ловим до ветки chunk — у них нет текста, пузырь ответа не нужен.
            // «Изменённые файлы»: diff workspace после тула (ws-diff.js, transport 'ws').
            if (msg.type === 'ws_diff') {
                if (isActive) window.WsDiff?.handle(msg);
                return;
            }

            if (msg.type === 'flow') {
                if (msg.ev === 'context_usage') { this._applyRealtimeContext(key, msg); return; }
                if (isActive) _fm(msg.ev, { ...msg, chat: key, id: msg.call_id || undefined });
                window.ReasoningRounds?.flow(key, msg, () => this._flowReasoningBody(key, msg));
                return;
            }

            if (msg.type === 'agent_status') {
                // Задачник: агент разбужен результатом задачи. Это продолжение прошлого ответа:
                // ход ведём как обычный (стоп работает, request_id известен), вместо старой
                // статус-строки со спиннером — та же волна ожидания и граф размышлений.
                if (msg.task_trigger) {
                    if (!isActive) return;
                    this._beginTaskTriggerRun(key, msg);
                    return;
                }
                // Статус-строку и скелетон рисуем только для АКТИВНОГО чата.
                if (!isActive) return;
                this.updateStatus(msg.status);
                // Скелетон генерации: только на статусы тула generate_image
                // (tool_status_messages.py), а не на любое слово «картинка».
                const status = (msg.status || '').toLowerCase();
                if (/^(генерирую изображение|рисую картинку|прорабатываю детали и свет|собираю композицию)/.test(status)) {
                    this._showImageGenSkeleton();
                }
                return;
            }

            // Автогенерированный заголовок чата — обновляем строку чата в сайдбаре в реалтайме.
            // Задачник: событие фоновой задачи. Карточка — внутри ответа своего хода,
            // после .reasoning-block (если есть), над текстом ответа.
            if (msg.type === 'task_update') {
                if (isActive && window.TaskCards) {
                    window.TaskCards.upsert(this.getMessagesContainer(), msg.task, { pendingEl: st?.pendingBotEl });
                }
                window.TaskHint?.note(this, msg.chat_id, msg.task);   // ручной триггер: подсказка в поле ввода
                return;
            }

            if (msg.type === 'title_update') {
                const cid = msg.chat_id != null ? String(msg.chat_id) : null;
                const t = (msg.auto_title || '').trim();
                if (cid && t) {
                    let touched = false;
                    this.chats = (this.chats || []).map(c => {
                        if (String(c.id) === cid) { touched = true; return { ...c, auto_title: t }; }
                        return c;
                    });
                    if (touched) this.renderChats(this.chats);
                }
                return;
            }
            if (this._handleAnswerFrame(key, msg)) return;

            // Дедупликация: пользовательское сообщение уже показано оптимистично
            if (!msg.is_from_bot) {
                // Эхо пользовательского сообщения рисуем ТОЛЬКО в активном чате.
                // Иначе сообщение, отправленное в другой чат (например, из /editor),
                // приходит по фоновому сокету и ложно дорисовывается в открытый чат.
                if (!isActive) return;
                // Основной ключ дедупа — message_id (совпадает с клиентским msgId,
                // который бэк возвращает в эхе). Надёжно для длинного текста-чипа,
                // где textContent не содержит полного сообщения.
                const _echoBox = this.getMessagesContainer();
                if (!_echoBox) return;
                if (msg.message_id) {
                    // Есть message_id — дедуп только по нему. Текст не сравниваем: повтор того же
                    // вопроса или короткое «привет» иначе терялись на второй вкладке.
                    if (_echoBox.querySelector(`.user-message-wrapper[data-message-id="${msg.message_id}"], .user-message-wrapper[data-id="${msg.message_id}"]`)) {
                        return;
                    }
                } else {
                    // Fallback для эха без message_id: точное совпадение с последним сообщением пользователя.
                    const _normEcho = String(msg.message || '').replace(/\s+/g, ' ').trim();
                    const _lastU = [..._echoBox.querySelectorAll('.user-message-wrapper')].pop();
                    const _lastTxt = (_lastU?.querySelector('.user-message .message-text, .user-message')?.textContent || '').replace(/\s+/g, ' ').trim();
                    if (_normEcho && _lastTxt === _normEcho) return;
                }
                this.addMessage(msg, true, false);
                // Запрос отправлен из другой вкладки/браузера: стоп-кнопку и волну здесь никто
                // не поднял — берём состояние из run_status (гейтвей ставит его до broadcast эха).
                if (String(this._sendingInFlightChat) !== key && this._runState !== 'running') {
                    this._restoreRunningUI(key).catch(() => {});
                }
                return;
            }

            // Задачник: финал ответа — карточки хода (включая временную группу без ответа)
            // собираются в ответ на то же место, что и после F5. Таймер: дать финализации пузыря отработать.
            const isFinalBotMsg = msg.is_from_bot && msg.chunk === undefined && !msg.kind && (msg.done || msg.message !== undefined);
            if (isFinalBotMsg) _fm('done', { chat: key });
            // Финал ответа: закрыть в графе вызовы, чей tool_end потерялся (иначе таймер тикает до конца хода).
            if (isFinalBotMsg) window.ReasoningRounds?.flow(key, { ev: 'done', ok: true }, () => this._resolveStream(key)?.reasoningWrapEl || null);
            if (isFinalBotMsg) window.MemoryPanel?.update(key, msg.message_id, msg.context);
            if (isFinalBotMsg) window.AttachmentsPanel?.refresh(key);
            if (isFinalBotMsg && msg.tokens_usage && window.UsageOverlay) {
                const _usage = { ...msg.tokens_usage, model: msg.agent_model };
                if (st.pendingBotEl) window.UsageOverlay.mount(st.pendingBotEl, _usage);
                if (isActive) setTimeout(() => {
                    const box = this.getMessagesContainer();
                    if (!box) return;
                    const ids = [msg.message_id, msg.id].filter(v => v != null && v !== '').map(String);
                    const bots = [...box.querySelectorAll(':scope > .agent-message')];
                    const el = bots.find(b => ids.includes(String(b.dataset.messageId || '')) || ids.includes(String(b.dataset.id || '')))
                        || bots[bots.length - 1];
                    if (el && !el.dataset.usage) window.UsageOverlay.mount(el, _usage);
                }, 120);
            }
            if (isFinalBotMsg && isActive && window.TaskCards) {
                const _tcBox = this.getMessagesContainer();
                setTimeout(() => window.TaskCards.settle(_tcBox, msg), 60);
            }

            // Финал стриминга: если уже был живой стриминг (_pendingBotEl),
            // а пришло целое Kafka-сообщение того же ответа — не создаём новый
            // пузырь через addMessage, а даём финализировать существующий ниже.
            // (ветка msg.message при живом _pendingBotEl это уже делает корректно)

            // ── Стриминг ответа бота ──────────────────────────────
            // msg.chunk  — фрагмент текста (стриминг)
            // msg.done   — финальный флаг (конец ответа)
            // msg.message — полный текст (если сервер шлёт сразу целиком)
            //
            // ВАЖНО (Вариант 2): пишем в st.* (стрим ЭТОГО чата), НЕ в this._*.
            // this._* — прокси на активный чат; для фонового чата они бы указали
            // не туда. Узел ответа фонового чата держим ОТКРЕПЛЁННЫМ от DOM:
            // рендерим прямо в st.pendingBotEl, при возврате делаем appendChild.

            // Контейнер ленты нужен только активному чату (для скролла).
            const container = isActive ? this.getMessagesContainer() : null;

            if (msg.active_requests !== undefined) {
                this._updateActiveRequestsUI(key, msg.active_requests);
            }

            // ── Управляющие маркеры стриминга (kind без нового текста) ──
            if (msg.kind === 'reasoning_end') {
                if (isActive) _fm('think_end', { chat: key });
                this._commitReasoningBlock(key);
                return;
            }
            if (msg.kind === 'final_commit') {
                _fm('answer', { chat: key });
                this._promoteLiveToFinal(key);
                return;
            }

            if (msg.chunk !== undefined) {
                if (!st.runStartedAt) st.runStartedAt = Date.now();
                // Чанк другого запуска не дописываем в чужую мысль: закрываем её отдельным шагом.
                const chunkRid = msg.id != null ? String(msg.id) : '';
                if (st.liveBlockEl && !st.streamIsFinal && msg.chunk && chunkRid
                    && st.liveBlockRid && chunkRid !== st.liveBlockRid) {
                    this._commitReasoningBlock(key);
                }
                if (isActive && container) {
                    this._dedupeTurnReasoningAndActions(container, st, msg.id);
                }
                if (!st.liveBlockEl) {
                    if (!st.pendingBotEl) {
                        st.pendingBotEl = document.createElement('div');
                        st.pendingBotEl.className = 'agent-message';
                        st.pendingBotEl.dataset.id = msg.id || '';
                        if (isActive && container && this._loadingMessagesChat !== key) {
                            st.pendingBotEl.style.opacity = '0';
                            st.pendingBotEl.style.transition = 'opacity 0.25s ease';
                            this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
                            requestAnimationFrame(() => requestAnimationFrame(() => {
                                if (st.pendingBotEl) st.pendingBotEl.style.opacity = '1';
                            }));
                            this._clearAllStatuses();
                        }
                        st.botAnswered = true;
                        st.streamingActive = true;
                        st.streamIsFinal   = false;
                    } else if (isActive && container && this._loadingMessagesChat !== key) {
                        st.pendingBotEl.querySelectorAll(':scope > .reasoning-live').forEach(r => r.remove());
        st.pendingBotEl.querySelectorAll(':scope > .message-actions').forEach(a => a.remove());
                        this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
                    }
                    if (!st.streamIsFinal) {
                        this._ensureReasoningWrap(key);
                    }
                    st.liveBlockEl = document.createElement('div');
                    st.liveBlockRid = chunkRid;
                    st.liveBlockEl.className = st.streamIsFinal ? 'live-block' : 'reasoning-live';
                    // Живую мысль прячет CSS, пока «Размышления» свёрнуты; раскрытый блок показывает её сразу.
                    st.pendingBotEl.appendChild(st.liveBlockEl);
                    st.streamBuffer = '';
                    st.streamShown  = '';
                    st.streamDone   = false;
                    this._startStreamLoop(key);
                }

                st.streamBuffer += msg.chunk;
                this._startStreamLoop(key);
                if (!st.streamIsFinal) {
                    // FlowMap: текст размышлений для оверлея по тапу на блок «думает».
                    if (isActive && msg.chunk) _fm('think_text', { chat: key, text: msg.chunk });
                    this._setReasoningHeaderLabel(key, (st.streamShown || '') + (st.streamBuffer || ''), false);
                }

            } else if (msg.done || msg.message !== undefined) {
                const fullText = msg.message ?? st.pendingBotText;
                const incomingDbId = msg.id != null ? String(msg.id) : null;
                const incomingReqId = msg.message_id ? String(msg.message_id) : null;
                if (isActive && container && !st.pendingBotEl) {
                    const existingBot = [...container.querySelectorAll(':scope > .agent-message')].find(el => {
                        const eid = String(el.dataset.id || '');
                        const emid = String(el.dataset.messageId || '');
                        return (incomingDbId && eid === incomingDbId)
                            || (incomingReqId && (eid === incomingReqId || emid === incomingReqId));
                    });
                    if (existingBot) {
                        if (incomingDbId) existingBot.dataset.id = incomingDbId;
                        if (incomingReqId) existingBot.dataset.messageId = incomingReqId;
                        if (!existingBot.querySelector(':scope > .message-actions')) {
                            existingBot.appendChild(this.createMessageActions(existingBot.dataset.id, fullText, true, {
                                messageId: existingBot.dataset.messageId || msg.message_id || existingBot.dataset.id || '',
                                dbId: msg.id || existingBot.dataset.id || '',
                                reaction: msg.reaction ?? (typeof msg.reactions === 'string' ? msg.reactions : null),
                                createdAt: msg.created_at || new Date().toISOString(),
                            }));
                        }
                        this._removeBotPlaceholder();
                        this._clearAllStatuses();
                        st.streamingActive = false;
                        this._onRunFinished(msg.loop === true);
                        return;
                    }
                }
                if (isActive && container && st.pendingBotEl) {
                    this._dedupeTurnReasoningAndActions(container, st, msg.id || msg.message_id);
                }

                if (st.answerCandidateEl) {
                    this._handleAnswerFrame(key, { kind: 'answer_end', chunk: fullText });
                }
                if (st.pendingBotEl) {
                    st.streamIsFinal = true;
                    if (!st.liveBlockEl) {
                        st.liveBlockEl = document.createElement('div');
                        st.liveBlockEl.className = 'live-block';
                        st.liveBlockEl.style.whiteSpace = '';
                        st.pendingBotEl.appendChild(st.liveBlockEl);
                        st.streamShown = '';
                        st.streamBuffer = '';
                    } else {
                        st.liveBlockEl.className = 'live-block';
                        st.liveBlockEl.style.whiteSpace = '';
                        st.liveBlockEl.style.display = '';
                    }
                    st.streamShown = fullText;
                    st.streamBuffer = '';

                    st.streamFinalData = {
                        fullText,
                        files: msg.files,
                        message_id: msg.message_id,
                        loop: msg.loop === true,
                    };
                    st.streamDone = true;
                    // Проставляем message_id сразу, чтобы resync не продублировал узел
                    if (msg.message_id) st.pendingBotEl.dataset.messageId = msg.message_id;
                    if (incomingDbId) st.pendingBotEl.dataset.id = incomingDbId;
                    this._startStreamLoop(key);
                } else if (isActive) {
                    // Целое сообщение без стриминга — обычный addMessage (только активный)
                    this.addMessage({ ...msg, message: fullText }, true, true);
                    st.botAnswered = true;
                    this._removeBotPlaceholder();
                    this._clearAllStatuses();
                    st.streamingActive = false;
                    if (this._chatStatuses) delete this._chatStatuses[key];
                    this._onRunFinished(msg.loop === true);
                } else {
                    // Фоновый чат без живого стрима, но пришёл финал — сохраняем
                    // как готовый узел, чтобы отрисовать при возврате.
                    const el = document.createElement('div');
                    el.className = 'agent-message';
                    el.dataset.id = msg.message_id || msg.id || '';
                    st.pendingBotEl = el;
                    st.liveBlockEl = document.createElement('div');
                    st.liveBlockEl.className = 'live-block';
                    st.liveBlockEl.style.whiteSpace = '';
                    el.appendChild(st.liveBlockEl);
                    st.streamShown = fullText;
                    st.streamBuffer = '';
                    st.streamFinalData = { fullText, files: msg.files, message_id: msg.message_id, loop: msg.loop === true };
                    st.streamDone = true;
                    this._finalizeStream(key);
                }
            }
    }

    /* Обработчик закрытия WS конкретного чата. */
    _onWsClose(chatId, ws, event) {
            const key = String(chatId);
            const st = this._getStream(key);
            const isActive = String(this.currentChat) === key;

            // Если это НЕ актуальный сокет для чата (уже пересоздан) — игнор.
            if (this._sockets[key] && this._sockets[key] !== ws) return;

            // При обрыве/переподключении WS НЕ финализируем незавершённый узел и НЕ вешаем
            // .message-actions посреди рассуждений — иначе блок рассуждений расщепится
            // на два с .message-actions между ними. Финализируем только если ответ уже помечен done.
            if (st && st.pendingBotEl && st.streamDone) {
                this._finalizeStream(key);
            }

            // Намеренное закрытие (переключение чата и т.п.) — не переподключаемся.
            if (ws._intentionalClose) {
                delete this._sockets[key];
                return;
            }

            // Автопереподключение (только для АКТИВНОГО чата):
            // - только если закрытие не было намеренным
            // - только если не нормальное закрытие (code 1000)
            // Фоновые чаты не реконнектим — если их сокет упал, стрим финализируется
            // тем, что накопили; лишние соединения не плодим.
            const isNormalClose = event.code === 1000;
            if (!isNormalClose) {
                this._wasOfflineOrDisconnected = true;
            }
            delete this._sockets[key];
            if (isActive && this.currentChat && !isNormalClose && !window.__authSessionExpired && document.visibilityState !== 'hidden') {
                clearTimeout(this._wsReconnectTimer);
                this._wsReconnectAttempts = (this._wsReconnectAttempts || 0) + 1;
                // Exponential backoff: 2s, 4s, 8s, 16s, cap 30s
                const delay = Math.min(2000 * Math.pow(2, this._wsReconnectAttempts - 1), 30000);
                this._wsReconnectTimer = setTimeout(async () => {
                    if (window.__authSessionExpired || document.visibilityState === 'hidden') return;
                    if (String(this.currentChat) === key) {
                        try {
                            const r = await fetch('/api/presence/count', {
                                credentials: 'same-origin',
                                cache: 'no-store',
                                redirect: 'manual'
                            });
                            if (window.__isAuthRedirectOrUnauthorized?.(r)) {
                                window.__onAuthSessionExpired?.();
                                return;
                            }
                        } catch (_) {}
                        this.connectWebSocket(this.currentChat);
                    }
                }, delay);
            } else {
                // Штатное закрытие — сбрасываем счётчик попыток
                this._wsReconnectAttempts = 0;
            }
    }

    _discardAnswerCandidate(chatId) {
        const st = this._resolveStream(chatId);
        if (!st) return;
        if (st.answerRaf != null) cancelAnimationFrame(st.answerRaf);
        st.answerRaf = null;
        st.answerCandidateEl?.remove();
        st.answerCandidateEl = null;
        st.answerBuffer = '';
        st.answerShown = '';
    }

    _ensureAnswerCandidate(chatId, frame = {}) {
        const st = this._resolveStream(chatId);
        const container = this._isActiveChat(chatId) ? this.getMessagesContainer() : null;
        if (!st.runStartedAt) st.runStartedAt = Date.now();
        if (!st.pendingBotEl) {
            st.pendingBotEl = document.createElement('div');
            st.pendingBotEl.className = 'agent-message';
            st.pendingBotEl.dataset.id = frame.id || '';
        }
        if (container && this._loadingMessagesChat !== String(chatId)) {
            this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
            this._dedupeTurnReasoningAndActions(container, st, frame.id);
        }
        if (!st.answerCandidateEl) {
            st.answerCandidateEl = document.createElement('div');
            st.answerCandidateEl.className = 'live-block answer-candidate';
            st.pendingBotEl.appendChild(st.answerCandidateEl);
        }
        st.botAnswered = true;
        st.streamingActive = true;
        return st.answerCandidateEl;
    }

    _startAnswerLoop(chatId) {
        const st = this._resolveStream(chatId);
        if (!st || st.answerRaf != null || !st.answerCandidateEl || !st.answerBuffer) return;
        st.answerRaf = requestAnimationFrame(() => {
            st.answerRaf = null;
            if (!st.answerCandidateEl) return;
            st.answerShown += st.answerBuffer;
            st.answerBuffer = '';
            const container = this._isActiveChat(chatId) ? this.getMessagesContainer() : null;
            const nearBottom = container && container.scrollHeight - container.scrollTop - container.clientHeight < 80;
            this._renderBotStructuredContent(st.answerCandidateEl, st.answerShown, {
                botMessageId: st.pendingBotEl?.dataset?.messageId || st.pendingBotEl?.dataset?.id || '',
                isStreaming: true,
            });
            if (nearBottom) container.scrollTop = container.scrollHeight;
        });
    }

    _handleAnswerFrame(chatId, frame) {
        if (!['answer_delta', 'answer_reset', 'answer_end'].includes(frame.kind)) return false;
        const st = this._resolveStream(chatId);
        st.answerProtocol = true;
        if (frame.kind === 'answer_reset') {
            this._discardAnswerCandidate(chatId);
            return true;
        }
        this._ensureAnswerCandidate(chatId, frame);
        if (frame.kind === 'answer_delta') {
            st.answerBuffer += String(frame.chunk ?? '');
            this._startAnswerLoop(chatId);
            return true;
        }
        const answerText = String(frame.chunk ?? ((st.answerShown || '') + (st.answerBuffer || '')));
        if (st.answerRaf != null) cancelAnimationFrame(st.answerRaf);
        st.answerRaf = null;
        this._commitReasoningBlock(chatId);
        if (st.streamRaf != null) cancelAnimationFrame(st.streamRaf);
        st.streamRaf = null;
        if (st.liveBlockEl && st.liveBlockEl !== st.answerCandidateEl) st.liveBlockEl.remove();
        st.liveBlockEl = st.answerCandidateEl;
        st.liveBlockEl.className = 'live-block';
        st.liveBlockEl.style.whiteSpace = '';
        st.answerCandidateEl = null;
        st.answerBuffer = '';
        st.answerShown = '';
        st.streamShown = answerText;
        st.streamBuffer = '';
        st.streamIsFinal = true;
        st.streamDone = false;
        this._stopReasoningTimer(chatId);
        this._renderStreamPartial(chatId);
        return true;
    }


    /* Резолвер стрима: если передан chatId — работаем с ЕГО стримом (нужно
       для фонового чата); иначе — активный (через прокси / currentChat).
       Возвращает объект стрима, либо null. */
    _resolveStream(chatId) {
        if (chatId != null) return this._ensureStream(chatId);
        return this._ensureStream(this.currentChat);
    }

    /* Активен ли данный чат на экране (для скролла/DOM в ленте). */
    _isActiveChat(chatId) {
        if (chatId == null) return true;
        return String(this.currentChat) === String(chatId);
    }

    _startStreamLoop(chatId) {
        const st = this._resolveStream(chatId);
        if (!st || st.streamRaf != null || (!st.streamBuffer && !st.streamDone)) return;
        st.streamRaf = requestAnimationFrame((ts) => {
            st.streamRaf = null;
            if (!st.liveBlockEl) return;
            st.streamShown += st.streamBuffer;
            st.streamBuffer = '';
            st.lastStreamRender = ts;
            this._renderStreamPartial(chatId);
            if (st.streamDone) this._finalizeStream(chatId);
        });
    }

    _renderStreamPartial(chatId) {
        const st = this._resolveStream(chatId);
        if (!st || !st.liveBlockEl) return;
        const container = this._isActiveChat(chatId) ? this.getMessagesContainer() : null;

        if (st.streamIsFinal || st.streamDone || st.liveBlockEl.classList.contains('live-block')) {
            st.liveBlockEl.style.whiteSpace = '';
            const data = st.streamFinalData || {};
            this._renderBotStructuredContent(st.liveBlockEl, st.streamShown || '', {
                botMessageId: data.message_id || st.pendingBotEl?.dataset?.messageId || st.pendingBotEl?.dataset?.id || '',
                pollAnswers: data.poll_answers || [],
                isStreaming: true,
            });
        } else {
            st.liveBlockEl.style.whiteSpace = 'pre-wrap';
            st.liveBlockEl.textContent = st.streamShown || '';
        }

        if (container) {
            const distFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
            if (distFromBottom < 80) container.scrollTop = container.scrollHeight;
        }
    }

    /* SVG-каретка (Tabler chevron-right). Один стиль на весь свёрток —
       поворачивается через CSS-transform при раскрытии. */
    _reasoningCaretSVG() {
        return `<svg class="reasoning-caret" viewBox="0 0 24 24" width="12" height="12" `
             + `fill="none" stroke="currentColor" stroke-width="2" `
             + `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">`
             + `<path d="M9 6l6 6-6 6"/></svg>`;
    }

    /* Живой индикатор ожидания/размышления: граф из трёх точек,
       соединённых линией. Крутится рывками: быстрый прокрут → пауза →
       быстрый прокрут → пауза (CSS keyframes).
       На финале индикатор просто замирает и плавно гаснет. */
    _waveIndicatorSVG() {
        return window.ChatAnimations?.waveIndicatorSVG?.()
            || '<div class="wave-indicator"><canvas class="placeholder-graph" aria-hidden="true"></canvas></div>';
    }

    _stopPlaceholderGraph(owner = null) {
        window.ChatAnimations?.stopPlaceholderGraph?.(owner);
    }

    _initPlaceholderGraph(placeholder) {
        window.ChatAnimations?.initPlaceholderGraph?.(placeholder);
    }

    _flattenWaveIndicator(placeholder = null) {
        window.ChatAnimations?.flattenWaveIndicator?.(placeholder);
    }

    _formatReasoningDuration(sec) {
        const s = Math.max(1, Math.round(Number(sec) || 1));
        if (s < 60) return `${s} сек.`;
        const m = Math.floor(s / 60);
        const rem = s % 60;
        return rem > 0 ? `${m} мин. ${rem} сек.` : `${m} мин.`;
    }

    _updateActiveRequestsUI(chatId, count) {
        if (count === undefined || count === null) return;
        const n = Math.max(0, Number(count) || 0);
        this._activeRequestsCount = n;
        const st = this._resolveStream(chatId);
        if (st) st.activeRequestsCount = n;
        const liveEl = document.getElementById('presence-overlay-live');
        if (liveEl) {
            liveEl.textContent = String(n);
            liveEl.classList.toggle('is-busy', n > 0);
        }
    }

    _setReasoningHeaderLabel(chatId, text, isFinal = false) {
        const st = this._resolveStream(chatId);
        const root = st?.reasoningWrapEl || st?.pendingBotEl?.querySelector('.reasoning-block');
        if (!root) return;
        const labelEl = root.querySelector('.reasoning-header .reasoning-label');
        if (!labelEl) return;
        if (isFinal) {
            labelEl.textContent = 'Размышления';
            return;
        }
        const clean = String(text || '')
            .replace(/<[^>]+>/g, ' ')
            .replace(/[`*~#>]+/g, '')
            .replace(/\s+/g, ' ')
            .trim();
        labelEl.textContent = clean || 'Размышления';
    }

    _updateReasoningDurationUI(chatId, overrideSec = null) {
        const st = this._resolveStream(chatId);
        if (!st) return;
        let sec = overrideSec;
        if (sec == null) {
            if (st.runStartedAt) {
                sec = Math.max(1, Math.round((Date.now() - st.runStartedAt) / 1000));
            } else {
                sec = Math.max(1, Number(st.reasoningDurationSec) || 1);
            }
        }
        st.reasoningDurationSec = sec;
        const label = this._formatReasoningDuration(sec);
        const root = st.pendingBotEl || st.reasoningWrapEl;
        if (root) {
            root.querySelectorAll('[data-reasoning-duration]').forEach(el => {
                el.textContent = label;
            });
        }
    }

    _startReasoningTimer(chatId) {
        const st = this._resolveStream(chatId);
        if (!st) return;
        if (!st.runStartedAt) st.runStartedAt = Date.now();
        this._updateReasoningDurationUI(chatId);
        if (st.reasoningTimer) return;
        st._pollTick = 0;
        st.reasoningTimer = setInterval(() => {
            this._updateReasoningDurationUI(chatId);
            st._pollTick = (st._pollTick || 0) + 1;
            if (st._pollTick % 3 === 0 && chatId && !window.__authSessionExpired && document.visibilityState !== 'hidden') {
                fetch(`/api/chats/${chatId}/run_status`, { credentials: 'include', redirect: 'manual' })
                    .then(r => {
                        if (window.__isAuthRedirectOrUnauthorized?.(r)) {
                            window.__onAuthSessionExpired?.();
                            return null;
                        }
                        return r.ok ? r.json() : null;
                    })
                    .then(j => {
                        if (j && j.active_requests !== undefined) {
                            this._updateActiveRequestsUI(chatId, j.active_requests);
                        }
                    })
                    .catch(() => {});
            }
        }, 1000);
    }

    _stopReasoningTimer(chatId, finalSec = null) {
        const st = this._resolveStream(chatId);
        if (!st) return;
        if (st.reasoningTimer) {
            clearInterval(st.reasoningTimer);
            st.reasoningTimer = null;
        }
        this._updateReasoningDurationUI(chatId, finalSec);
        this._setReasoningHeaderLabel(chatId, 'Размышления', true);
        if (st.reasoningWrapEl) {
            st.reasoningWrapEl.setAttribute('data-state', 'done');
        }
    }

    /* Гарантирует, что узел ответа/рассуждений бота стоит строго ПОСЛЕ последнего .user-message-wrapper */
    _ensureBotAfterLastUserMessage(container, botEl) {
        if (!container || !botEl) return;
        const placeholder = container.querySelector('#agent-response-placeholder');
        const userWrappers = container.querySelectorAll('.user-message-wrapper');
        const lastUser = userWrappers.length ? userWrappers[userWrappers.length - 1] : null;
        if (botEl.parentNode !== container) {
            container.appendChild(botEl);
        } else if (lastUser && (lastUser.compareDocumentPosition(botEl) & Node.DOCUMENT_POSITION_PRECEDING)) {
            container.appendChild(botEl);
        }
        // Плашка #agent-response-placeholder всегда строго СВЕРХУ рассуждений (перед botEl)
        if (placeholder && placeholder.parentNode === container && botEl.parentNode === container) {
            container.insertBefore(placeholder, botEl);
        }
    }

    /* Если новое .user-message добавилось в контейнер, где уже висел ранний узел рассуждений/плейсхолдер —
       переносим плейсхолдер и активный узел бота строго НИЖЕ этого user-message (плейсхолдер сверху рассуждений). */
    _repositionActiveBotNodesAfterUser(container) {
        if (!container) return;
        const placeholder = container.querySelector('#agent-response-placeholder');
        if (placeholder && placeholder.parentNode === container) {
            container.appendChild(placeholder);
        }
        const st = this._resolveStream(this.currentChat);
        const botId = String(st?.pendingBotEl?.dataset?.id || '');
        const isCommittedDbMsg = /^\d+$/.test(botId);
        if (st?.pendingBotEl && st.pendingBotEl.parentNode === container && st.streamingActive && !st.streamDone && !isCommittedDbMsg) {
            container.appendChild(st.pendingBotEl);
        }
        if (placeholder && placeholder.parentNode === container && st?.pendingBotEl && st.pendingBotEl.parentNode === container && st.streamingActive && !st.streamDone && !isCommittedDbMsg) {
            container.insertBefore(placeholder, st.pendingBotEl);
        }
    }

    /* Защита от двойного рендеринга .reasoning-block и расщепления через промежуточный .message-actions */
    _dedupeTurnReasoningAndActions(container, st, incomingId = null) {
        if (!container) return;
        const userWrappers = container.querySelectorAll('.user-message-wrapper');
        const lastUser = userWrappers.length ? userWrappers[userWrappers.length - 1] : null;

        const botCandidates = [];
        if (lastUser) {
            let cur = lastUser.nextElementSibling;
            while (cur) {
                if (cur.classList?.contains('agent-message')) botCandidates.push(cur);
                cur = cur.nextElementSibling;
            }
        } else {
            container.querySelectorAll(':scope > .agent-message').forEach(el => {
                if (el.querySelector('.reasoning-block, .reasoning-live') || String(el.dataset.id || '').startsWith('msg-')) {
                    botCandidates.push(el);
                }
            });
        }

        if (!botCandidates.length) return;

        const primary = (st?.pendingBotEl && botCandidates.includes(st.pendingBotEl))
            ? st.pendingBotEl
            : botCandidates[0];

        const primaryId = String(primary.dataset.id || '');
        const isDbCommittedNode = /^\d+$/.test(primaryId);
        if (st && (!st.pendingBotEl || !container.contains(st.pendingBotEl)) && !isDbCommittedNode) {
            const hasActiveStreamChild = !!primary.querySelector('.reasoning-block, .reasoning-live, .live-block');
            const matchesIncoming = incomingId && primaryId === String(incomingId);
            if (hasActiveStreamChild && (primaryId.startsWith('msg-') || matchesIncoming)) {
                st.pendingBotEl = primary;
            }
        }

        // Сливаем дублирующиеся .agent-message одного хода воедино
        if (botCandidates.length > 1) {
            for (let i = 1; i < botCandidates.length; i++) {
                const dup = botCandidates[i];
                if (dup === primary) continue;
                const dupReasoning = dup.querySelector('.reasoning-block');
                const dupLive = dup.querySelector('.reasoning-live, .live-block');
                const isSplitTurn = dupReasoning || dupLive || String(dup.dataset.id || '').startsWith('msg-');
                if (!isSplitTurn) continue;

                while (dup.firstChild) {
                    primary.appendChild(dup.firstChild);
                }
                dup.remove();
            }
        }

        // Дедупликация .reasoning-block внутри primary: оставляем ровно ОДИН блок
        const rBlocks = [...primary.querySelectorAll('.reasoning-block')];
        if (rBlocks.length > 0) {
            const firstWrap = rBlocks[0];
            const firstBody = firstWrap.querySelector('.reasoning-body');
            const seenSteps = new Set(
                [...(firstBody?.querySelectorAll('.reasoning-step') || [])].map(s => s.textContent.trim())
            );
            for (let i = 1; i < rBlocks.length; i++) {
                const extra = rBlocks[i];
                extra.querySelectorAll('.reasoning-step').forEach(step => {
                    const key = step.textContent.trim();
                    if (key && !seenSteps.has(key) && firstBody) {
                        seenSteps.add(key);
                        firstBody.appendChild(step);
                    }
                });
                extra.remove();
            }
            if (st && st.pendingBotEl === primary) {
                st.reasoningWrapEl = firstWrap;
            }
            if (primary.firstElementChild !== firstWrap) {
                primary.insertBefore(firstWrap, primary.firstElementChild);
            }
        }

        // Удаляем промежуточные .message-actions, если ответ ещё не завершён или если есть дубликаты
        const actionsList = [...primary.querySelectorAll(':scope > .message-actions')];
        if (st && st.pendingBotEl === primary && !st.streamDone) {
            actionsList.forEach(a => a.remove());
        } else if (actionsList.length > 1) {
            for (let i = 0; i < actionsList.length - 1; i++) {
                actionsList[i].remove();
            }
        }
    }

    _restoreReasoningFromServer(chatId, reasoningState, isRunning) {
        if (!reasoningState) return;
        const steps = Array.isArray(reasoningState.steps) ? reasoningState.steps.filter(Boolean) : [];
        const liveText = (reasoningState.live_text || '').trim();
        if (!steps.length && !liveText) return;

        const container = this.getMessagesContainer();
        if (!container) return;
        const st = this._ensureStream(chatId);

        const durSec = Math.max(1, Number(reasoningState.duration_sec || reasoningState.elapsed_sec || st?.reasoningDurationSec || 1));
        if (st) {
            st.reasoningDurationSec = durSec;
            if (!st.runStartedAt && reasoningState.started_at) {
                st.runStartedAt = Number(reasoningState.started_at) * 1000;
            }
        }

        if (isRunning) {
            this._dedupeTurnReasoningAndActions(container, st, reasoningState.request_id);
            if (!st.pendingBotEl) {
                st.pendingBotEl = document.createElement('div');
                st.pendingBotEl.className = 'agent-message';
                st.pendingBotEl.dataset.id = reasoningState.request_id || '';
                this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
                st.botAnswered = true;
                st.streamingActive = true;
            } else {
                this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
            }
            const body = this._ensureReasoningWrap(chatId);
            if (body) {
                const existingTexts = new Set(
                    [...body.querySelectorAll('.reasoning-step')].map(el => el.textContent.trim())
                );
                steps.forEach(rawStep => {
                    const step = document.createElement('div');
                    step.className = 'reasoning-step';
                    step.setAttribute('data-cds', 'Prose');
                    step.setAttribute('data-prose-font', 'sans');
                    step.setAttribute('data-prose-size', 'inherit');
                    step.style.whiteSpace = 'pre-wrap';
                    step.textContent = String(rawStep);
                    const t = step.textContent.trim();
                    if (t && !existingTexts.has(t)) {
                        existingTexts.add(t);
                        body.appendChild(step);
                    }
                });
            }
            window.ReasoningRounds?.restore(chatId, body);
            if (reasoningState.is_final) {
                this._stopReasoningTimer(chatId, durSec);
            } else {
                const latestStep = liveText || (steps.length ? steps[steps.length - 1] : '');
                if (latestStep) {
                    this._setReasoningHeaderLabel(chatId, latestStep, false);
                }
                this._startReasoningTimer(chatId);
            }
        } else if (steps.length) {
            const userWrappers = container.querySelectorAll('.user-message-wrapper');
            const lastUser = userWrappers.length ? userWrappers[userWrappers.length - 1] : null;
            let targetBotEl = null;
            if (lastUser) {
                let cur = lastUser.nextElementSibling;
                while (cur) {
                    if (cur.classList?.contains('agent-message')) {
                        targetBotEl = cur;
                        break;
                    }
                    cur = cur.nextElementSibling;
                }
            }
            const histWrap = targetBotEl?.querySelector(':scope > .reasoning-block[data-rr-hist]');
            if (histWrap) {
                const hb = histWrap.querySelector('.reasoning-body');
                steps.forEach(rawStep => {
                    const step = document.createElement('div');
                    step.className = 'reasoning-step';
                    step.style.whiteSpace = 'pre-wrap';
                    step.textContent = String(rawStep);
                    hb.appendChild(step);
                });
                histWrap.setAttribute('data-rr-chat', String(chatId));
                const tm = histWrap.querySelector('.reasoning-timer');
                if (tm && durSec) tm.textContent = this._formatReasoningDuration(durSec);
                window.ReasoningRounds?.restore(chatId, hb);
            } else if (targetBotEl && !targetBotEl.querySelector('.reasoning-block')) {
                const wrap = document.createElement('div');
                wrap.className = 'reasoning-block reasoning-collapsed';
                wrap.setAttribute('data-cds', 'TurnStatus');
                wrap.setAttribute('data-state', 'done');
                wrap.innerHTML = `
                    <div class="reasoning-header" data-cds-row="">
                        <span class="reasoning-label">Размышления</span>
                        <span class="reasoning-timer" data-reasoning-duration="">${this._formatReasoningDuration(durSec)}</span>
                        ${this._reasoningCaretSVG()}
                    </div>
                    <div class="reasoning-body" data-cds-row-panel=""></div>
                `;
                wrap.querySelector('.reasoning-header')?.addEventListener('click', () => {
                    wrap.classList.toggle('reasoning-collapsed');
                });
                const body = wrap.querySelector('.reasoning-body');
                steps.forEach(rawStep => {
                    const step = document.createElement('div');
                    step.className = 'reasoning-step';
                    step.setAttribute('data-cds', 'Prose');
                    step.setAttribute('data-prose-font', 'sans');
                    step.setAttribute('data-prose-size', 'inherit');
                    step.style.whiteSpace = 'pre-wrap';
                    step.textContent = String(rawStep);
                    body.appendChild(step);
                });
                targetBotEl.insertBefore(wrap, targetBotEl.firstElementChild);
                window.ReasoningRounds?.restore(chatId, body);
                window.TaskCards?.place?.(targetBotEl);
            }
        }
    }

    /* Гарантирует существование ЕДИНОГО свёртка «Размышления» для текущего
       ответа и возвращает его .reasoning-body — контейнер, куда дописываются
       все мысли между вызовами тулз. Не плодим блок на каждый шаг. */
    /* «Размышления» по первому tool_start. Плашка раньше создавалась только живым
       текстом мысли (kind=live). Claude (adaptive thinking, imitate_tool_status: false)
       на простых шагах зовёт тул без thinking и без текста — тогда вызовы копились в
       pending ReasoningRounds и блок не появлялся вовсе (или только с первой мыслью).
       GPT/Gemini это закрывает имитация статуса. Здесь: тул идёт → пузырь и свёрток есть. */
    _flowReasoningBody(chatId, f) {
        const st = this._resolveStream(chatId);
        const el = st?.reasoningWrapEl || st?.pendingBotEl?.querySelector('.reasoning-block') || null;
        if (el) {
            // A history render may have detached the parent while WS kept updating it.
            if (this._isActiveChat(chatId) && st.pendingBotEl && !st.pendingBotEl.isConnected &&
                this._loadingMessagesChat !== String(chatId)) {
                const box = this.getMessagesContainer();
                if (box) this._ensureBotAfterLastUserMessage(box, st.pendingBotEl);
            }
            return el;
        }
        if (!st || !f || f.ev !== 'tool_start' || st.streamIsFinal) return null;
        const key = String(chatId);
        const container = this._isActiveChat(chatId) ? this.getMessagesContainer() : null;
        if (!st.runStartedAt) st.runStartedAt = Date.now();
        if (!st.pendingBotEl) {
            st.pendingBotEl = document.createElement('div');
            st.pendingBotEl.className = 'agent-message';
            st.pendingBotEl.dataset.id = f.request_id || '';
            if (container && this._loadingMessagesChat !== key) {
                this._dedupeTurnReasoningAndActions(container, st, f.request_id);
                this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
                this._clearAllStatuses();
            }
            st.botAnswered = true;
            st.streamingActive = true;
        }
        const body = this._ensureReasoningWrap(chatId);
        return body ? body.closest('.reasoning-block') : null;
    }

    _ensureReasoningWrap(chatId) {
        const st = this._resolveStream(chatId);
        if (!st) return null;
        const container = this._isActiveChat(chatId) ? this.getMessagesContainer() : null;
        if (container) {
            this._dedupeTurnReasoningAndActions(container, st);
        }
        if (!st.reasoningWrapEl && st.pendingBotEl) {
            const existingWrap = st.pendingBotEl.querySelector('.reasoning-block');
            if (existingWrap) st.reasoningWrapEl = existingWrap;
        }
        if (st.reasoningWrapEl && st.pendingBotEl?.contains(st.reasoningWrapEl)) {
            const body = st.reasoningWrapEl.querySelector('.reasoning-body');
            this._startReasoningTimer(chatId);
            return body;
        }
        const wrap = document.createElement('div');
        wrap.className = 'reasoning-block reasoning-collapsed';
        wrap.setAttribute('data-cds', 'TurnStatus');
        wrap.setAttribute('data-rr-chat', String(chatId));
        wrap.innerHTML = `
            <div class="reasoning-header" data-cds-row="">
                <span class="reasoning-label">Размышления</span>
                <span class="reasoning-timer" data-reasoning-duration="">${this._formatReasoningDuration(st.reasoningDurationSec || 1)}</span>
                ${this._reasoningCaretSVG()}
            </div>
            <div class="reasoning-body" data-cds-row-panel=""></div>
        `;
        const header = wrap.querySelector('.reasoning-header');
        header?.addEventListener('click', () => {
            wrap.classList.toggle('reasoning-collapsed');
        });
        if (st.pendingBotEl) {
            st.pendingBotEl.querySelectorAll(':scope > .reasoning-live').forEach(r => r.remove());
        st.pendingBotEl.querySelectorAll(':scope > .message-actions').forEach(a => a.remove());
            if (st.liveBlockEl && st.pendingBotEl.contains(st.liveBlockEl)) {
                st.pendingBotEl.insertBefore(wrap, st.liveBlockEl);
            } else {
                st.pendingBotEl.insertBefore(wrap, st.pendingBotEl.firstElementChild);
            }
            if (container) {
                this._ensureBotAfterLastUserMessage(container, st.pendingBotEl);
            }
        }
        st.reasoningWrapEl = wrap;
        window.TaskCards?.place?.(st.pendingBotEl);   // задачи — сразу после рассуждений
        this._startReasoningTimer(chatId);
        return wrap.querySelector('.reasoning-body');
    }

    /* Текущий живой блок был размышлением перед тулзой. Дописываем его текст
       в ЕДИНЫЙ свёрток «Размышления» и убираем живой блок. Мысли из разных
       шагов копятся в одном свёртке как параграфы, а не отдельными блоками. */
    _commitReasoningBlock(chatId) {
        const st = this._resolveStream(chatId);
        if (!st || !st.liveBlockEl || st.streamIsFinal) return;

        // Дренаж буфера: забираем всю накопленную мысль сразу
        st.streamShown = (st.streamShown || '') + (st.streamBuffer || '');
        st.streamBuffer = '';
        if (st.streamRaf) { cancelAnimationFrame(st.streamRaf); st.streamRaf = null; }

        const text = st.streamShown;
        const liveEl = st.liveBlockEl;
        // Отвязываем ссылки СРАЗУ, чтобы новые чанки не сыпались в лопающийся блок.
        // Сам DOM-узел (liveEl) убираем чуть позже — после анимации «лопания».
        st.liveBlockEl = null;
        st.streamShown = '';
        st.streamDone  = false;

        // Пустую мысль не сохраняем — живой блок просто убираем без пузыря.
        if (!text.trim()) {
            liveEl.remove();
            return;
        }

        liveEl.remove();

        const body = this._ensureReasoningWrap(chatId);
        const step = document.createElement('div');
        step.className = 'reasoning-step reasoning-step--pop';
        step.setAttribute('data-cds', 'Prose');
        step.setAttribute('data-prose-font', 'sans');
        step.setAttribute('data-prose-size', 'inherit');
        step.style.whiteSpace = 'pre-wrap';
        step.textContent = text;
        const stepPlain = step.textContent.trim();
        const alreadyExists = [...body.querySelectorAll('.reasoning-step')].some(
            s => s.textContent.trim() === stepPlain
        );
        if (!alreadyExists) {
            body.appendChild(step);
        }
        if (stepPlain && !st.streamIsFinal && !st.streamDone) {
            this._setReasoningHeaderLabel(chatId, text, false);
        }

        const container = this._isActiveChat(chatId) ? this.getMessagesContainer() : null;
        const nearBottom = () => {
            if (!container) return false;
            return (container.scrollHeight - container.scrollTop - container.clientHeight) < 120;
        };
        if (nearBottom() && container) {
            container.scrollTop = container.scrollHeight;
        }
    }

    /* Живой блок оказался финальным ответом — повышаем его стиль
       с приглушённого reasoning-live до обычного (основной шрифт). */
    _promoteLiveToFinal(chatId) {
        const st = this._resolveStream(chatId);
        if (!st) return;
        if (st?.answerProtocol) {
            this._commitReasoningBlock(chatId);
            this._stopReasoningTimer(chatId);
            return;
        }
        this._stopReasoningTimer(chatId);
        st.streamIsFinal = true;
        if (st.liveBlockEl) {
            st.liveBlockEl.className = 'live-block';
            st.liveBlockEl.style.whiteSpace = '';
            st.liveBlockEl.style.display = '';
            // Форсим немедленный ре-рендер уже видимого текста, чтобы новый
            // (обычный) стиль применился сразу, а не «дожидался» финализации.
            // Иначе финал визуально досыпается в приглушённом reasoning-стиле.
            this._renderStreamPartial(chatId);
        }
    }

    /* Жёсткий сброс всего стрим-состояния БЕЗ финализации DOM.
       Вызывается перед отправкой нового сообщения: если ссылки на элементы
       прошлого ответа ещё живы (finalizeStream не отработал), отвязываем их —
       чтобы чанки нового ответа не дописывались в предыдущий пузырь бота.
       DOM прошлого ответа при этом не трогаем (он уже показан пользователю),
       только «дорисовываем» его в обычный стиль на случай залипшего reasoning. */
    _hardResetStreamState(chatId) {
        // ВАЖНО (мультиплекс, Вариант 2): сбрасываем стрим ТОЛЬКО указанного
        // чата. Если chatId не передан — берём текущий. Фоновые стримящие
        // чаты этот сброс не трогает — их пузыри и буферы живут в своих
        // this._streams[chatId] и дописываются из фоновых сокетов.
        const st = this._resolveStream(chatId);
        if (!st) return;
        // Invalidate in-flight history/status snapshots of the previous turn.
        st.turnEpoch = (st.turnEpoch || 0) + 1;
        st.runStartedAt = 0;
        st.reasoningDurationSec = 0;
        this._discardAnswerCandidate(chatId);
        st.answerProtocol = false;
        if (st.streamRaf) {
            cancelAnimationFrame(st.streamRaf);
            st.streamRaf = null;
        }
        if (st.reasoningTimer) {
            clearInterval(st.reasoningTimer);
            st.reasoningTimer = null;
        }
        // Если прошлый живой блок так и остался в reasoning-стиле — нормализуем,
        // чтобы предыдущий ответ не выглядел как незавершённое размышление.
        if (st.liveBlockEl && st.liveBlockEl.classList.contains('reasoning-live')) {
            st.liveBlockEl.className = 'live-block';
            st.liveBlockEl.style.whiteSpace = '';
        }
        st.pendingBotEl    = null;
        st.liveBlockEl     = null;
        st.reasoningWrapEl = null;
        st.pendingBotText  = '';
        st.streamBuffer    = '';
        st.streamShown     = '';
        st.streamDone      = false;
        st.streamIsFinal   = false;
        st.streamFinalData = null;
        st.streamingActive = false;
    }

    _finalizeStream(chatId) {
        const st = this._resolveStream(chatId);
        if (!st || !st.pendingBotEl) return;
        if (st.answerCandidateEl) {
            this._handleAnswerFrame(chatId, {
                kind: 'answer_end',
                chunk: st.streamFinalData?.fullText ?? st.answerShown + st.answerBuffer,
            });
        }
        const key = chatId != null ? String(chatId) : String(this.currentChat);
        const isActive = this._isActiveChat(key);

        // Страховка: если генерация картинки завершилась (успех или ошибка),
        // а превью так и не пришло — снимаем висящий скелетон на финале.
        // Скелетон/статусы — общий UI, трогаем только для активного чата.
        if (isActive) this._removeImageGenSkeleton();

        const data = st.streamFinalData || {};
        const rawFullText = data.fullText ?? st.streamShown ?? '';
        const fullText = (rawFullText && String(rawFullText).trim())
            ? rawFullText
            : (data.files?.length ? '' : 'Агент завершил шаг без текстового ответа — попробуйте повторить или уточнить запрос.');

        // Финальный полный рендер финального ответа — в живой блок (если он есть).
        // reasoning-блоки остаются выше нетронутыми.
        const targetBlock = st.liveBlockEl || (() => {
            const b = document.createElement('div');
            b.className = 'live-block';
            st.pendingBotEl.appendChild(b);
            return b;
        })();
        // Гарантия: финальный ответ всегда в обычном стиле, даже если маркер
        // final_commit не пришёл (например обрыв WS) — снимаем reasoning-стиль.
        targetBlock.className = 'live-block';
        targetBlock.style.whiteSpace = '';
        if (data.message_id) st.pendingBotEl.dataset.messageId = data.message_id;

        this._renderBotStructuredContent(targetBlock, fullText, {
            botMessageId: data.message_id || st.pendingBotEl?.dataset?.messageId || st.pendingBotEl?.dataset?.id || '',
            pollAnswers: data.poll_answers || [],
        });

        // Файлы / actions вешаем на общую обёртку ответа. Работает и для
        // фонового чата — узел откреплён, но полностью готов к вставке.
        if (data.files?.length) {
            st.pendingBotEl.appendChild(
                this._renderBotFiles(data.files, data.message_id)
            );
        }
        if (data.message_id) {
            st.pendingBotEl.dataset.id = data.message_id;
        }
        this._stopReasoningTimer(chatId);
        const activeContainer = this._isActiveChat(key) ? this.getMessagesContainer() : null;
        if (activeContainer) {
            this._ensureBotAfterLastUserMessage(activeContainer, st.pendingBotEl);
            this._dedupeTurnReasoningAndActions(activeContainer, st);
        }
        this._applyCodeHeaders(st.pendingBotEl);
        st.pendingBotEl.querySelectorAll(':scope > .reasoning-live').forEach(r => r.remove());
        st.pendingBotEl.querySelectorAll(':scope > .message-actions').forEach(a => a.remove());
        const actions = this.createMessageActions(st.pendingBotEl.dataset.id, fullText, true, {
            messageId: data.message_id || st.pendingBotEl.dataset.messageId || st.pendingBotEl.dataset.id || '',
            dbId: data.id || '',
            reaction: data.reaction ?? (typeof data.reactions === 'string' ? data.reactions : null),
            createdAt: data.created_at || new Date().toISOString(),
        });
        st.pendingBotEl.appendChild(actions);
        st.pendingBotEl.style.transition = '';
        st.pendingBotEl.style.opacity    = '';

        this._discardAnswerCandidate(chatId);
        st.answerProtocol = false;

        // Сброс всего стрим-состояния ЭТОГО чата
        st.pendingBotEl    = null;
        st.liveBlockEl     = null;
        st.reasoningWrapEl = null;   // критично: иначе следующий ответ приклеится к старому свёртку
        st.pendingBotText  = '';
        st.streamBuffer    = '';
        st.streamShown     = '';
        st.streamDone      = false;
        st.streamIsFinal   = false;
        st.streamFinalData = null;
        st.streamingActive = false;
        st.botAnswered     = true;
        if (st.streamRaf) { cancelAnimationFrame(st.streamRaf); st.streamRaf = null; }

        // Общий UI (плейсхолдер-волна, статусы, стоп-кнопка) — только для
        // активного чата. Для фонового финал тихо сложился в откреплённый узел.
        if (isActive) {
            // Гасим конкретный узел: за 500 мс мог появиться плейсхолдер
            // нового хода или другого чата, его отложенное удаление не трогает.
            const _ph = this.getMessagesContainer()?.querySelector('#agent-response-placeholder') || null;
            if (_ph) {
                _ph.dataset.finishing = '1';
                this._flattenWaveIndicator(_ph);
                setTimeout(() => this._removeBotPlaceholder(_ph), 500);
            }
            this._clearAllStatuses();
            this._onRunFinished(data.loop === true);
        } else {
            this._closeIdleBackgroundSse(key);
        }
        if (this._chatStatuses) delete this._chatStatuses[key];
    }

    /* Фоновый чат дописал ответ. По SSE его канал занимает одно из 6 соединений
       HTTP/1.1 на хост, и после финала он больше не нужен: при возврате openChat
       подключится заново и подтянет историю и run_status. WS-каналы не трогаем. */
    _closeIdleBackgroundSse(key) {
        const sock = this._sockets[key];
        if (!sock || sock.transport !== 'sse' || this._isActiveChat(key)) return;
        sock._intentionalClose = true;
        try { sock.close(); } catch (_) {}
        delete this._sockets[key];
    }

    _setSendButtonMode(mode = 'send') {
        const container = this.getInputContainer();
        const sendBtn = container?.querySelector('#send-btn');
        if (!sendBtn) return;
        if (mode === 'stop') {
            // «Агент работает» в сайдбаре — вместе со стоп-кнопкой (agent:running), не ждём flow/опроса.
            if (this.currentChat != null && !this._runningChats?.has(String(this.currentChat))) {
                this._markChatRunning(this.currentChat, true);
            }
            sendBtn.disabled = false;
            sendBtn.classList.add('active', 'stop-mode');
            sendBtn.setAttribute('aria-label', 'Остановить');
            sendBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
            this._syncBotPlaceholder();
            return;
        }
        sendBtn.classList.remove('stop-mode');
        sendBtn.setAttribute('aria-label', 'Отправить');
        sendBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none"><path d="M5 12h14M13 6l6 6-6 6" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const agentUp = this.isAgentAvailable();
        const canSend = agentUp && (this.getInputText().length > 0 || this.hasAttachedFiles());
        sendBtn.disabled = !canSend;
        sendBtn.classList.toggle('active', canSend);
        sendBtn.classList.toggle('agent-offline', !agentUp);
        sendBtn.title = !agentUp ? 'Сервис агента недоступен' : '';
        this._syncBotPlaceholder();
    }

    isAgentAvailable() {
        if (!window.ModelPicker || typeof window.ModelPicker.isAgentAvailable !== 'function') {
            return true;
        }
        return window.ModelPicker.isAgentAvailable();
    }

    hasAttachedFiles() {
        try {
            const files = window.FileAttach?.getFiles?.() || [];
            return Array.isArray(files) && files.length > 0;
        } catch (_) {
            return false;
        }
    }

    _syncSendButtonState() {
        const container = this.getInputContainer();
        const sendBtn = container?.querySelector('#send-btn');
        if (!sendBtn) return;
        if (this._runState !== 'idle') {
            sendBtn.disabled = false;
            sendBtn.classList.add('active', 'stop-mode');
            this._syncBotPlaceholder();
            return;
        }
        sendBtn.classList.remove('stop-mode');
        const agentUp = this.isAgentAvailable();
        const canSend = agentUp && (this.getInputText().length > 0 || this.hasAttachedFiles());
        sendBtn.classList.toggle('active', canSend);
        sendBtn.classList.toggle('agent-offline', !agentUp);
        sendBtn.disabled = !canSend;
        sendBtn.title = !agentUp ? 'Сервис агента недоступен' : '';
        this._syncBotPlaceholder();
    }

    /** Ход, запущенный результатом фоновой задачи (task_gw → agent_status.task_trigger).
     *  Пользователь сообщение не отправлял: сбрасываем состояние прошлого ответа, чтобы
     *  волна ожидания поднялась под ним, и помечаем ход как running — тогда стоп-кнопка
     *  шлёт настоящий request_id. Старую строку «Проверяю результат задачи…» не рисуем. */
    _beginTaskTriggerRun(chatId, msg) {
        document.getElementById('agent-status-indicator')?.remove();
        this._botAnswered = false;
        this._taskRunChat = String(chatId);
        const st = this._ensureStream(chatId);
        if (st) {
            st.streamDone = false;
            st.streamIsFinal = false;
            st.runStartedAt = Date.now();
            st.reasoningDurationSec = 1;
        }
        if (msg.request_id) this._activeRequestId = msg.request_id;
        this._runState = 'running';
        this._markChatRunning(chatId, true);
        this._loopWaiting = false;
        this._setSendButtonMode('stop');
        const ph = document.getElementById('agent-response-placeholder');
        if (ph) {
            ph.dataset.task = '1';
            ph.title = msg.status || '';
        }
    }

    async stopCurrentRun() {
        if (this._runState !== 'running') return;
        this._runState = 'stopping';
        _fm('done', { chat: this.currentChat, ok: false });
        {   // Граф размышлений: прерванные вызовы замораживаем, ставим ⊗; таймер шапки стоп.
            const key = String(this.currentChat);
            const s = this._resolveStream(key);
            window.ReasoningRounds?.stop(key, () => s?.reasoningWrapEl || s?.pendingBotEl?.querySelector('.reasoning-block') || null);
            try { this._stopReasoningTimer(key); } catch (_) {}
        }
        try {
            await fetch('/api/chats/stop_message', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ request_id: this._activeRequestId || '__loop__', chat_id: this.currentChat })
            });
        } catch (e) {
            console.warn('stopCurrentRun error:', e);
        }
    }

    _onRunFinished(keepRunning = false) {
        // Вариант A (самоцикл): если финальный ответ помечен loop:true и
        // пользователь НЕ нажимал стоп — петля жива, следующий тик придёт
        // через консьюмер. Кнопку-стоп НЕ гасим, держим running.
        // Как только придёт финал без loop (обычный ход) или после стопа
        // (_runState==='stopping') — гасим как обычно.
        if (keepRunning && this._runState === 'running') {
            // держим стоп-кнопку, request_id текущего тика больше не актуален
            // (следующий тик придёт со своим), но стоп гасим по chat_id — ок.
            this._loopWaiting = true;
            this._setSendButtonMode('stop');
            return;
        }
        this._runState = 'idle';
        this._taskRunChat = null;
        this._markChatRunning(this.currentChat, false);
        this._loopWaiting = false;
        this._activeRequestId = null;
        this._setSendButtonMode('send');
    }

    updateStatus(statusText) {
        // Пока идёт живой стриминг финального ответа — статусы тулов больше
        // не показываем и не воскрешаем. Асинхронные статусы, прилетевшие
        // после первого чанка, игнорируем полностью.
        if (this._streamingActive) return;

        const container = this.getMessagesContainer();
        if (!container) return;

        // Определяем: субагент [name] или PMыч
        const subMatch = statusText.match(/^\[([^\]]+)\]\s*(.*)/);
        if (subMatch) {
            this._updateSubagentStatus(subMatch[1], subMatch[2], container);
        } else {
            this._updateMainStatus(statusText, container);
        }
    }

     _updateMainStatus(statusText, container) {
        container = container || this.getMessagesContainer();
        if (!container) return;

        let el = document.getElementById('agent-status-indicator');
        if (!el) {
            el = document.createElement('div');
            el.id = 'agent-status-indicator';
            el.className = 'agent-status agent-status--main';
            container.appendChild(el);
        }
        el.innerHTML = `
            <span class="status-spinner"></span>
            <span class="status-text">${this.escapeHtml(statusText)}</span>
        `;
    }

    _updateSubagentStatus(agentName, text, container) {
        container = container || this.getMessagesContainer();
        if (!container) return;

        if (!this.subagentStates) this.subagentStates = {};

        // Общий wrap для всех субагентов — вставляем перед статусом PMыча
        let wrap = document.getElementById('subagent-status-wrap');
        if (!wrap) {
            wrap = document.createElement('div');
            wrap.id = 'subagent-status-wrap';
            wrap.className = 'subagent-status-wrap';
            const mainStatus = document.getElementById('agent-status-indicator');
            if (mainStatus) {
                container.insertBefore(wrap, mainStatus);
            } else {
                container.appendChild(wrap);
            }
        }

        const blockId = `subagent-status-${agentName}`;
        let block = document.getElementById(blockId);
        if (!block) {
            block = document.createElement('details');
            block.id = blockId;
            block.className = 'subagent-status-block';
            block.open = true;

            const summary = document.createElement('summary');
            summary.className = 'subagent-status-summary';
            summary.innerHTML = `
                <span class="subagent-summary-arrow">▶</span>
                <span class="subagent-badge">${this.escapeHtml(agentName)}</span>
                <span class="subagent-status-text" id="${blockId}-text"></span>
            `;
            const log = document.createElement('div');
            log.className = 'subagent-log';
            log.id = `${blockId}-log`;
            block.appendChild(summary);
            block.appendChild(log);
            wrap.appendChild(block);

            this.subagentStates[agentName] = { steps: [], done: false };
        }

        // Обновляем текст в summary
        const textEl = document.getElementById(`${blockId}-text`);
        if (textEl) textEl.textContent = text;

        // Добавляем шаг в лог
        const logEl = document.getElementById(`${blockId}-log`);
        if (logEl) {
            const step = document.createElement('div');
            step.className = 'subagent-log-step';
            step.textContent = text;
            logEl.appendChild(step);
        }

        // Сохраняем состояние
        if (this.subagentStates[agentName]) {
            this.subagentStates[agentName].steps.push(text);
            if (text.startsWith('✅')) {
                this.subagentStates[agentName].done = true;
                block.classList.add('subagent-status-block--done');
                // Сворачиваем завершённый блок через небольшую паузу
                setTimeout(() => { block.open = false; }, 1200);
            }
        }

        container.scrollTop = container.scrollHeight;
    }

    _restoreSubagentStatuses(states) {
        const container = this.getMessagesContainer();
        if (!container) return;

        // Убираем старый wrap если есть
        document.getElementById('subagent-status-wrap')?.remove();

        const wrap = document.createElement('div');
        wrap.id = 'subagent-status-wrap';
        wrap.className = 'subagent-status-wrap subagent-status-wrap--restored';

        for (const [agentName, state] of Object.entries(states)) {
            if (!state.steps.length) continue;
            const block = document.createElement('details');
            block.id = `subagent-status-${agentName}`;
            block.className = 'subagent-status-block' + (state.done ? ' subagent-status-block--done' : '');
            block.open = false; // восстановленные — свёрнуты

            const lastStep = state.steps[state.steps.length - 1] || '';
            block.innerHTML = `
                <summary class="subagent-status-summary">
                    <span class="subagent-summary-arrow">▶</span>
                    <span class="subagent-badge">${this.escapeHtml(agentName)}</span>
                    <span class="subagent-status-text">${this.escapeHtml(lastStep)}</span>
                </summary>
                <div class="subagent-log">
                    ${state.steps.map(s => `<div class="subagent-log-step">${this.escapeHtml(s)}</div>`).join('')}
                </div>
            `;
            wrap.appendChild(block);
        }

        if (wrap.children.length) container.appendChild(wrap);
    }

    _clearAllStatuses() {
        document.getElementById('agent-status-indicator')?.remove();
        document.getElementById('subagent-status-wrap')?.remove();
        this.subagentStates = {};
    }

    /* ══════════════════════════════════════════
       RENDER INPUT
    ══════════════════════════════════════════ */
    // Принудительно перепривязать FileAttach к инпуту агента.
    // Нужно при возврате с общего чата: renderMessageInput мог выйти
    // на гарде и не вызвать FileAttach.init(), из-за чего скрепка/drop/paste
    // остаются в контексте общего чата (файл уходил не в тот раздел).
    _rebindFileAttachToAgent() {
        const container = this.getInputContainer();
        if (!container) return;
        const attachBtn = container.querySelector('#attach-btn')
                       || container.querySelector('#start-attach-btn');
        if (!attachBtn) return; // стартовый экран без инпута — нечего привязывать
        try { window.FileAttach?.init(attachBtn, container, 'a:' + this._inputDraftKey(this.currentChat)); } catch (e) { /* noop */ }
    }

    async renderMessageInput() {
        const container = this.getInputContainer();
        if (!container) return;
        if (!this.currentChat) { window.MemoryPanel?.unmount(); window.AttachmentsPanel?.unmount(); window.WsLive?.unmount(); }

        // Гард: не перерисовывать если экран уже соответствует состоянию
        const hasStart     = !!container.querySelector('.chat-start-screen');
        const hasActive    = !!container.querySelector('.chat-input-area');
        const renderedChat = container.dataset.renderedChat;
        const chatMain = document.querySelector('.chat-main');

        // Синхронизация режимов перед гард-выходами
        if (!this.currentChat) {
            container.classList.add('start-screen-host');
            chatMain?.classList.add('start-screen-mode');
        } else {
            container.classList.remove('start-screen-host');
            chatMain?.classList.remove('start-screen-mode');
        }

        // Стартовый экран уже есть и чат не выбран — пропускаем
        if (!this.currentChat && hasStart) return;
        // Инпут активного чата уже есть И это тот же чат — пропускаем
        if (this.currentChat && hasActive && renderedChat === String(this.currentChat)) {
            window.MemoryPanel?.mount(this.currentChat);
            window.AttachmentsPanel?.mount(this.currentChat);
            window.WsLive?.mount(this.currentChat);
            return;
        }
        // Если чат выбран, но рендерился стартовый — рендерим инпут (смена состояния)

        container.classList.add('rending');

        // name может прийти литералом "Unknown" (нет заголовка X-Authentik-Name),
        // такое значение пропускаем и берём username.
        const rawName = this.currentUser?.name?.trim();
        const firstName = (rawName && rawName !== 'Unknown')
            ? rawName.split(/\s+/)[0]
            : '';
        const username = firstName
                      || this.currentUser?.username
                      || 'друг';

        if (!this.currentChat) {
            // ── СТАРТОВЫЙ ЭКРАН ──────────────────────
            container.classList.add('start-screen-host');
            document.querySelector('.chat-main')?.classList.add('start-screen-mode');
            container.innerHTML = `
<div class="chat-start-screen">

    <div class="start-bg" aria-hidden="true">
        <canvas id="start-graph"></canvas>
    </div>

    <div class="start-body">
        <div class="start-header">
            <p class="start-greeting">Привет, <span class="username">${this.escapeHtml(username)}</span></p>
            <h1 class="start-title">Чем могу помочь?</h1>
        </div>

        <div class="start-input-area">
            <div class="start-input-box" id="start-input-box">
                <div
                    class="start-input-field"
                    id="message-input"
                    contenteditable="true"
                    data-placeholder="Спросите что-нибудь..."
                    role="textbox"
                    aria-multiline="true"
                    aria-label="Поле ввода"
                ></div>
                <div class="start-input-footer">
                    <!-- tools-trigger вставляется сюда через ToolsPanel.inject() -->
                    <button class="attach-btn" id="start-attach-btn" title="Прикрепить файл" type="button">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19
                                     a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"
                                  stroke="currentColor" stroke-width="2"
                                  stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                    </button>
                    <button class="start-send-btn" id="send-btn" disabled aria-label="Отправить">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M5 12h14M13 6l6 6-6 6"
                                  stroke="currentColor" stroke-width="2"
                                  stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                    </button>
                </div>
            </div>
        </div>
    </div>

    <p class="start-footer-note">Агент может ошибаться — перепроверяйте важную информацию</p>

</div>`;
        } else {
            // ── АКТИВНЫЙ ЧАТ ─────────────────────────
            window.StartThread?.unmount();
            container.classList.remove('start-screen-host');
            document.querySelector('.chat-main')?.classList.remove('start-screen-mode');
            container.innerHTML = `
<div class="chat-input-area">
    <div class="chat-input-box" id="chat-input-box">

        <div
            class="chat-input-field"
            id="message-input"
            contenteditable="true"
            data-placeholder="Напишите сообщение..."
            role="textbox"
            aria-multiline="true"
            aria-label="Поле ввода"
        ></div>

        <div class="chat-input-footer">
            <button class="attach-btn" id="attach-btn" title="Прикрепить файл" type="button">
                <svg viewBox="0 0 24 24" fill="none">
                    <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19
                             a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"
                          stroke="currentColor" stroke-width="2"
                          stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
            </button>

            <button class="chat-send-btn" id="send-btn" disabled aria-label="Отправить">
                <svg viewBox="0 0 24 24" fill="none">
                    <path d="M5 12h14M13 6l6 6-6 6"
                          stroke="currentColor" stroke-width="2"
                          stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
            </button>
        </div>

    </div>
    <span class="input-footer-note">Агент может ошибаться — перепроверяйте важную информацию</span>
</div>`;
        }

        this.setupUI();
        this.attachInputHandlers();
        this.attachHintActions();
        this.attachProfileHandlers();

        // Инжектируем кнопку тулов и пикер модели в футер инпута
        window.ToolsPanel?.inject(container);
        window.ModelPicker?.inject(container);
        window.QueryMode?.inject(container);
        // «Итоги года»: кнопка в футере поля ввода (year-review.js)
        window.YearReview?.inject?.(container);
        // Память чата: строка под полем, полоска контекста, карточка (memory-panel.js)
        window.MemoryPanel?.mount(this.currentChat);
        window.AttachmentsPanel?.mount(this.currentChat);

        // Посимвольная анимация start-header
        // Запоминаем для какого чата отрендерили
        container.dataset.renderedChat = this.currentChat ? String(this.currentChat) : '';

        if (!this.currentChat) {
            this._animateStartHeader(container);
            this._initStartGraph(container);
        } else {
            this._syncScrollArrow();
        }

        // Пересобранный инпут рождается с disabled-кнопкой: возвращаем режим
        // «Стоп», если агент в работе, и синхронизируем волну.
        this._setSendButtonMode(this._runState !== 'idle' ? 'stop' : 'send');
        setTimeout(() => container.classList.remove('rending'), 0);
    }

    /* ══════════════════════════════════════════
       TYPEWRITER: start-header
    ══════════════════════════════════════════ */
    /* ══════════════════════════════════════════
       TYPEWRITER: agent-message (пословно)
    ══════════════════════════════════════════ */
    async _streamRenderMessage(el, rawText, container, files, messageId) {
        let accumulated = '';
        let cursor = 0;
        const totalLen = (rawText || '').length;
        const BASE_STEP = 14;
        const DELAY = 20;

        let userScrolled = false;
        const onScroll = () => {
            const distFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
            userScrolled = distFromBottom > 60;
        };
        container.addEventListener('scroll', onScroll, { passive: true });

        while (cursor < totalLen) {
            const rem = rawText.slice(cursor);
            const step = (window.GenerativeUI && typeof window.GenerativeUI.computeStreamStep === 'function')
                ? window.GenerativeUI.computeStreamStep(accumulated, rem, BASE_STEP)
                : BASE_STEP;
            const chunk = rem.slice(0, step || 1);
            accumulated += chunk;
            cursor += (step || 1);

            this._renderBotStructuredContent(el, accumulated, {
                botMessageId: messageId || el?.dataset?.messageId || el?.dataset?.id || '',
                isStreaming: cursor < totalLen,
            });

            if (!userScrolled && container) {
                container.scrollTop = container.scrollHeight;
            }
            await this._sleep(DELAY);
        }

        container.removeEventListener('scroll', onScroll);

        this._renderBotStructuredContent(el, rawText, {
            botMessageId: messageId || el?.dataset?.messageId || el?.dataset?.id || '',
        });
        this._applyCodeHeaders(el);

        // 🎯 Файлы агента — добавляем ПОСЛЕ цикла, раз цикл больше не перезапишет innerHTML
        if (files?.length) {
            const existingFiles = el.querySelector('.fa-bot-files');
            if (!existingFiles) {
                el.appendChild(this._renderBotFiles(files, messageId));
            }
        }

        const existingActions = el.querySelector('.message-actions');
        if (!existingActions) {
            const msgId = el.dataset.id;
            const actions = this.createMessageActions(msgId, rawText, true, {
                messageId: messageId || el.dataset.messageId || msgId || '',
                dbId: msgId || '',
                createdAt: new Date().toISOString(),
            });
            el.appendChild(actions);
        }
        window.TaskCards?.place?.(el);   // ответ дописан — карточки задач над .message-actions

        // Убираем placeholder и статусы через методы (с clearTimeout гарда)
        this._removeBotPlaceholder();
        this._clearAllStatuses();
        el.style.transition = '';
        el.style.opacity = '';
    }

    _applyCodeHeaders(el) {
        el.querySelectorAll('pre code').forEach(block => {
            if (block.dataset.highlighted) return;
            hljs.highlightElement(block);

            const pre = block.parentElement;
            if (!pre || pre.querySelector('.code-header')) return;

            const langClass = [...block.classList].find(c => c.startsWith('language-'));
            const lang = langClass ? langClass.replace('language-', '') : 'code';

            const copyIcon = `<svg viewBox="0 0 24 24" fill="none" width="14" height="14">
                <rect x="9" y="9" width="11" height="13" rx="2" stroke="currentColor" stroke-width="1.8"/>
                <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"
                    stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
            </svg>`;
            const checkIcon = `<svg viewBox="0 0 24 24" fill="none" width="14" height="14">
                <path d="M5 13l4 4L19 7" stroke="currentColor" stroke-width="2"
                    stroke-linecap="round" stroke-linejoin="round"/>
            </svg>`;

            const copyCodeBtn = document.createElement('button');
            copyCodeBtn.className = 'code-copy-btn';
            copyCodeBtn.title = 'Копировать код';
            copyCodeBtn.innerHTML = copyIcon;
            copyCodeBtn.addEventListener('click', async () => {
                await navigator.clipboard.writeText(block.innerText);
                copyCodeBtn.innerHTML = checkIcon;
                copyCodeBtn.classList.add('copied');
                setTimeout(() => {
                    copyCodeBtn.innerHTML = copyIcon;
                    copyCodeBtn.classList.remove('copied');
                }, 1500);
            });

            const header = document.createElement('div');
            header.className = 'code-header';
            header.innerHTML = `<span class="code-lang">${lang}</span>`;
            header.appendChild(copyCodeBtn);

            pre.style.position = 'relative';
            pre.insertBefore(header, block);
        });
    }


    _sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }

    /** Ждёт пока this.ws перейдёт в OPEN (max 5s) */
    _waitForWS(timeout = 3500) {
        return new Promise((resolve) => {
            if (!this.currentChat) return resolve();
            if (!this.ws ||
                this.ws.readyState === WebSocket.CLOSED ||
                this.ws.readyState === WebSocket.CLOSING) {
                try {
                    this.connectWebSocket(this.currentChat);
                } catch (_) {
                    return resolve();
                }
            }
            if (!this.ws || this.ws.readyState === WebSocket.OPEN) return resolve();
            const deadline = Date.now() + timeout;
            let reconnectedOnce = false;
            const check = () => {
                if (!this.ws || this.ws.readyState === WebSocket.OPEN) return resolve();
                if (this.ws.readyState === WebSocket.CLOSED ||
                    this.ws.readyState === WebSocket.CLOSING) {
                    if (!reconnectedOnce && this.currentChat && !window.__authSessionExpired) {
                        reconnectedOnce = true;
                        try { this.connectWebSocket(this.currentChat); } catch (_) {}
                    } else {
                        return resolve();
                    }
                }
                if (Date.now() > deadline) return resolve();
                setTimeout(check, 50);
            };
            check();
        });
    }

    _animateStartHeader(container) {
        window.ChatAnimations?.animateStartHeader?.(container);
    }

    _initStartGraph(container) {
        window.ChatAnimations?.initStartGraph?.(container);
        window.StartThread?.mount(container.querySelector('.chat-start-screen .start-body'));
    }

    /* ══════════════════════════════════════════
       INPUT HANDLERS
    ══════════════════════════════════════════ */
    // Получить текст из поля — поддержка и textarea и contenteditable
    getInputText() {
        const container = this.getInputContainer();
        const field = container?.querySelector('#message-input');
        if (!field) return '';
        const raw = (field.tagName === 'TEXTAREA')
            ? field.value
            : this._readInputWithChips(field);
        // Снимаем невидимые маркеры скилл-блока (skills.js _setSkillInInput),
        // чтобы они не улетали в агента.
        return raw.replace(/\u2063\[\/?skill\]\u2063/g, '').trim();
    }

    /* Собирает финальный текст из contenteditable, подставляя вместо
       чипов-плейсхолдеров (свёрнутый длинный текст) их полное содержимое.
       Чип хранит текст в this._pendingChips по data-chip-id. Так пользователь
       может печатать текст ДО и ПОСЛЕ чипа — порядок сохранится. */
    _readInputWithChips(field) {
        if (!this._pendingChips || this._pendingChips.size === 0) {
            return (field.innerText || field.textContent || '').replace(/\u00A0/g, ' ');
        }
        let out = '';
        const usedChipIds = new Set();
        const walk = (node) => {
            node.childNodes.forEach((n) => {
                if (n.nodeType === Node.TEXT_NODE) {
                    out += n.textContent.replace(/\u00A0/g, ' ');
                } else if (n.nodeType === Node.ELEMENT_NODE) {
                    const chipId = n.getAttribute && n.getAttribute('data-chip-id');
                    if (chipId && this._pendingChips.has(chipId)) {
                        usedChipIds.add(chipId);
                        out += this._pendingChips.get(chipId);
                    } else if (n.tagName === 'BR') {
                        out += '\n';
                    } else if (n.classList && n.classList.contains('fa-chip')) {
                        // пропускаем визуальную метку
                    } else {
                        const isBlock = n.tagName === 'DIV' || n.tagName === 'P';
                        if (isBlock && out.length > 0 && !out.endsWith('\n')) {
                            out += '\n';
                        }
                        walk(n);
                    }
                }
            });
        };
        walk(field);

        for (const [chipId, chipText] of this._pendingChips.entries()) {
            if (!usedChipIds.has(chipId) && chipText) {
                if (out.length > 0 && !out.endsWith('\n') && !/\s$/.test(out)) {
                    out += '\n';
                }
                out += chipText;
            }
        }
        return out;
    }

    /* ── Черновики поля ввода per-chat ──────────────────────────────
       При переключении между чатами (и на стартовый экран) недописанный
       текст поля #message-input сохраняется и восстанавливается по ключу
       чата. Ключ '__start__' — стартовый экран (currentChat == null).
       Чипы вставленного текста сохраняются чипами и остаются в своём чате. */
    _inputDraftKey(chatId) {
        return (chatId == null || chatId === '') ? '__start__' : String(chatId);
    }

    // Текст и чипы вставленного текста — в input-drafts.js (общий с app_sigma.js).
    _saveInputDraft(chatId) { window.InputDrafts?.save(this, chatId); }

    _restoreInputDraft(chatId) { window.InputDrafts?.restore(this, chatId); }

    _clearInputDraft(chatId) {
        if (!this._inputDrafts) return;
        delete this._inputDrafts[this._inputDraftKey(chatId)];
    }

    setInputText(field, text) {
        if (field.tagName === 'TEXTAREA') {
            field.value = text;
            field.dispatchEvent(new Event('input'));
        } else {
            field.innerText = text;
            field.dispatchEvent(new Event('input'));
            // Ставим курсор в конец
            const range = document.createRange();
            const sel   = window.getSelection();
            range.selectNodeContents(field);
            range.collapse(false);
            sel.removeAllRanges();
            sel.addRange(range);
        }
    }

    _ensureInputPreviewBar(field) {
        const box = field?.closest?.('.chat-input-box, .start-input-box, .gc-input-wrapper')
                 || this.getInputContainer()?.querySelector('.chat-input-box, .start-input-box, .gc-input-wrapper');
        if (!box) return null;
        let bar = box.querySelector('.fa-preview-bar');
        if (!bar) {
            bar = document.createElement('div');
            bar.className = 'fa-preview-bar';
            box.insertBefore(bar, box.firstChild);
        }
        if (window.FileTiles) window.FileTiles.enhanceScroller(bar, { wheel: true });
        return bar;
    }

    _syncInputPreviewBar(barOrField) {
        const bar = (barOrField && barOrField.classList?.contains('fa-preview-bar'))
            ? barOrField
            : this._ensureInputPreviewBar(barOrField);
        if (!bar) return;
        const hasChips = bar.querySelector('.fa-chip:not(.fa-tile--leave)') !== null;
        if (hasChips && !bar.classList.contains('fa-preview-bar--visible')) void bar.offsetHeight;
        bar.classList.toggle('fa-preview-bar--visible', hasChips);
    }

    removeInputChip(chipId) {
        if (!chipId) return;
        if (this._pendingChips) {
            this._pendingChips.delete(chipId);
        }
        if (this._activePreviewChipId === chipId) {
            this._activePreviewChipId = null;
            this.closeTextPreview();
        }
        const container = this.getInputContainer() || document;
        const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
        container.querySelectorAll(`.input-chip[data-chip-id="${chipId}"]`).forEach(el => {
            const bar = el.closest('.fa-preview-bar');
            if (!reduce && el.classList.contains('fa-tile')) {
                el.classList.remove('fa-tile--enter');
                el.classList.add('fa-tile--leave');
                if (bar) this._syncInputPreviewBar(bar);
                setTimeout(() => {
                    el.remove();
                    if (bar) this._syncInputPreviewBar(bar);
                }, 200);
            } else {
                el.remove();
                if (bar) this._syncInputPreviewBar(bar);
            }
        });
        const field = container.querySelector('#message-input') || document.getElementById('message-input');
        if (field) {
            field.querySelectorAll(`.input-chip-anchor[data-chip-id="${chipId}"], [data-chip-id="${chipId}"]`).forEach(el => el.remove());
            this._syncInputPreviewBar(field);
            try { field.dispatchEvent(new Event('input')); } catch (_) {}
        }
    }

    clearInput(field) {
        if (this._activePreviewChipId) {
            this._activePreviewChipId = null;
            this.closeTextPreview();
        }
        if (this._pendingChips) this._pendingChips.clear();
        this._chipSeq = 0;
        if (field) {
            if (field.tagName === 'TEXTAREA') {
                field.value = '';
                field.style.height = 'auto';
            } else {
                field.innerHTML = '';
            }
        }
        const roots = new Set([field?.closest?.('.chat-input-box, .start-input-box'), this.getInputContainer(), document]);
        roots.forEach(r => {
            if (!r || !r.querySelectorAll) return;
            r.querySelectorAll('.fa-preview-bar .input-chip').forEach(el => el.remove());
            r.querySelectorAll('.fa-preview-bar').forEach(bar => this._syncInputPreviewBar(bar));
        });
    }

    /* Превращает чип вставленного текста в прикреплённый .txt-файл.
       Файл помечается forceFile: gateway не положит его текст в промпт даже
       если он короче лимита, агент получит его как документ (media_id). */
    convertInputChipToFile(chipId) {
        const text = this._pendingChips?.get(chipId);
        if (text == null || !window.FileAttach?.addFiles) return false;
        const d = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        // Имя — по первой непустой строке текста, без запрещённых в именах символов.
        const firstLine = (text.split('\n').find(l => l.trim()) || '').trim();
        const base = firstLine.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 40).trim()
            || `text-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
        const name = `${base}.txt`;
        const file = new File([text], name, { type: 'text/plain', lastModified: d.getTime() });
        if (!window.FileAttach.addFiles([file], { forceFile: true })) return false;
        this.removeInputChip(chipId);
        return true;
    }

    /* Вставляет свёрнутый длинный текст как чип в полосу .fa-preview-bar,
       а в поле ввода (#message-input) на текущую позицию каретки помещает
       невидимый якорь .input-chip-anchor, чтобы сохранялся точный порядок
       между текстом и вставленными чипами. */
    _insertInputChip(field, rawText, opts = {}) {
        if (!this._pendingChips) this._pendingChips = new Map();
        this._chipSeq = (this._chipSeq || 0) + 1;
        // restoreId: чип из черновика чата (InputDrafts) — якорь уже стоит в поле
        const chipId = opts.restoreId || ('ic-' + Date.now() + '-' + this._chipSeq);
        this._pendingChips.set(chipId, rawText);

        const chars = rawText.length;
        const lines = rawText.length ? rawText.split('\n').length : 0;
        const firstLine = (rawText.split('\n').find(l => l.trim()) || 'Текст').trim();
        const title = firstLine.length > 32 ? firstLine.slice(0, 32) + '…' : firstLine;
        const safeTitle = this.escapeHtml(title);
        const b64 = this._encodeTextB64(rawText);

        const chip = document.createElement('div');
        chip.className = 'fa-chip fa-chip--text fa-chip--gray fa-tile fa-tile--text fa-tile--enter input-chip';
        chip.setAttribute('role', 'button');
        chip.setAttribute('tabindex', '0');
        chip.setAttribute('data-chip-id', chipId);
        chip.setAttribute('data-text-b64', b64);
        chip.setAttribute('title', 'Открыть текст');
        chip.innerHTML =
            '<span class="fa-tile__media"><span class="fa-tile__snippet">' + this._chipSnippetHtml(rawText) + '</span></span>' +
            '<span class="fa-tile__cap"><span class="fa-chip__name">' + safeTitle + '</span>' +
            '<span class="fa-chip__meta">' + chars + ' симв · ' + lines + ' стр</span></span>' +
            (window.FileAttach?.addFiles
                ? '<button class="fa-chip__tofile" type="button"' +
                  ' title="Отправить файлом: текст не попадёт в промпт модели, агент разберёт его как документ"' +
                  ' aria-label="Отправить вставленный текст файлом">' +
                  '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true">' +
                  '<path d="M4 1.75h5.2L12.5 5v8.25a1 1 0 0 1-1 1h-7.5a1 1 0 0 1-1-1V2.75a1 1 0 0 1 1-1Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>' +
                  '<path d="M9 1.9V5.2h3.3M5.6 8.4h4.8M5.6 11h3.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>' +
                  '</svg></button>'
                : '') +
            '<button class="fa-chip__remove" type="button" title="Удалить" aria-label="Удалить вставленный текст">' +
            '<svg viewBox="0 0 14 14" fill="none">' +
            '<path d="M3 3l8 8M11 3L3 11" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>' +
            '</svg></button>';

        const removeBtn = chip.querySelector('.fa-chip__remove');
        const toFileBtn = chip.querySelector('.fa-chip__tofile');
        if (toFileBtn) {
            toFileBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                this.convertInputChipToFile(chipId);
            });
        }
        if (removeBtn) {
            removeBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                this.removeInputChip(chipId);
            });
        }
        chip.addEventListener('click', () => this.openTextPreview(chip));
        chip.addEventListener('keydown', (e) => {
            if (e.target === removeBtn || e.target === toFileBtn) return;
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                this.openTextPreview(chip);
            }
        });

        const bar = this._ensureInputPreviewBar(field);
        if (bar) {
            const _track = window.FileTiles ? window.FileTiles.trackOf(bar) : bar;
            _track.appendChild(chip);
            this._syncInputPreviewBar(bar);
            if (_track !== bar) requestAnimationFrame(() => _track.scrollTo({ left: _track.scrollWidth, behavior: 'smooth' }));
        }

        if (opts.restoreId) return;

        const anchor = document.createElement('span');
        anchor.className = 'input-chip-anchor';
        anchor.setAttribute('data-chip-id', chipId);
        anchor.setAttribute('contenteditable', 'false');
        anchor.setAttribute('aria-hidden', 'true');

        const sel = window.getSelection();
        let range;
        if (sel && sel.rangeCount && field.contains(sel.anchorNode)) {
            range = sel.getRangeAt(0);
            const preservedAnchors = [];
            try {
                const frag = range.cloneContents();
                frag.querySelectorAll?.('.input-chip-anchor[data-chip-id]')?.forEach(a => {
                    const clone = a.cloneNode(true);
                    preservedAnchors.push(clone);
                });
            } catch (_) {}
            range.deleteContents();
            for (const pa of preservedAnchors) {
                range.insertNode(pa);
                range.setStartAfter(pa);
                range.collapse(true);
            }
        } else {
            range = document.createRange();
            range.selectNodeContents(field);
            range.collapse(false);
        }
        range.insertNode(anchor);
        range.setStartAfter(anchor);
        range.collapse(true);
        if (sel) {
            sel.removeAllRanges();
            sel.addRange(range);
        }
        field.focus();
    }

    /* Сбрасывает активное inline-форматирование в поле ввода: снимает
       bold/italic/underline и «выводит» каретку из code/pre/span-обёрток,
       вставляя нейтральный текстовый узел на текущую позицию. Вызывается
       после Shift+Enter, чтобы залипший стиль прервался с новой строки. */
    _resetInputFormatting() {
        const sel = window.getSelection();
        if (!sel || !sel.rangeCount) return;
        // Снимаем возможные активные команды форматирования
        ['bold', 'italic', 'underline', 'strikeThrough'].forEach(cmd => {
            if (document.queryCommandState && document.queryCommandState(cmd)) {
                document.execCommand(cmd, false, null);
            }
        });
        // Каретка могла остаться внутри <code>/<pre>/<span>: поднимаем её
        // на уровень поля, вставив пустой inline-контейнер обычного стиля.
        const range = sel.getRangeAt(0);
        let node = range.startContainer;
        const field = document.getElementById('message-input');
        if (!field) return;
        let inFormatted = false;
        while (node && node !== field) {
            if (node.nodeType === 1) {
                const tag = node.tagName.toLowerCase();
                if (['code', 'pre', 'span', 'b', 'i', 'u', 'strong', 'em', 'font'].includes(tag)) {
                    inFormatted = true;
                }
            }
            node = node.parentNode;
        }
        if (inFormatted) {
            // Вставляем нейтральный маркер-узел вне форматированной обёртки,
            // ставим каретку в него — дальнейший ввод пойдёт обычным стилем.
            const marker = document.createElement('span');
            marker.className = 'fmt-reset';
            marker.appendChild(document.createTextNode('\u200b')); // zero-width
            // Вставляем в конец поля (после текущего блока)
            field.appendChild(marker);
            const r = document.createRange();
            r.setStart(marker.firstChild, 1);
            r.collapse(true);
            sel.removeAllRanges();
            sel.addRange(r);
        }
    }


    /* ══════════════════════════════════════════
       SLASH COMMANDS (/chat-id, /workspaces)
    ══════════════════════════════════════════ */
    _getSlashCommands() {
        return [
            {
                cmd: '/chat-id',
                name: 'chat-id',
                icon: `<svg viewBox="0 0 20 20" fill="none" width="16" height="16"><path d="M7.5 3.5L5.5 16.5M14.5 3.5L12.5 16.5M3.5 7.5H16.5M3 12.5H16" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/></svg>`,
            },
            {
                cmd: '/workspaces',
                name: 'workspaces',
                icon: `<svg viewBox="0 0 20 20" fill="none" width="16" height="16"><rect x="2.75" y="3.5" width="14.5" height="13" rx="2.5" stroke="currentColor" stroke-width="1.6"/><path d="M7.5 3.5V16.5M2.75 8H7.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>`,
            },
        ];
    }

    _getInputAreaEl() {
        const container = this.getInputContainer();
        return container?.querySelector('.chat-input-area, .start-input-area') || null;
    }

    _getInputBoxEl() {
        const container = this.getInputContainer();
        return container?.querySelector('#chat-input-box, #start-input-box, .chat-input-box, .start-input-box') || null;
    }

    _syncSlashCommandMenu() {
        const raw = (this.getInputText() || '').trim();
        if (!/^\/[^\s]*$/.test(raw)) {
            this._closeSlashCommandMenu();
            return;
        }
        const query = raw.slice(1).toLowerCase();
        const commands = this._getSlashCommands().filter(
            c => c.name.startsWith(query) || c.cmd.startsWith(raw.toLowerCase())
        );
        if (!commands.length) {
            this._closeSlashCommandMenu();
            return;
        }
        this._slashFiltered = commands;
        if (typeof this._slashActiveIdx !== 'number' || this._slashActiveIdx >= commands.length || this._slashActiveIdx < 0) {
            this._slashActiveIdx = 0;
        }
        this._renderSlashCommandMenu();
    }

    _renderSlashCommandMenu() {
        const area = this._getInputAreaEl();
        if (!area) return;
        const commands = this._slashFiltered || [];
        if (!commands.length) {
            this._closeSlashCommandMenu();
            return;
        }
        let popover = area.querySelector('.slash-cmd-popover');
        if (!popover) {
            popover = document.createElement('div');
            popover.className = 'slash-cmd-popover';
            popover.setAttribute('role', 'menu');
            area.appendChild(popover);
        }
        const activeIdx = Math.min(Math.max(0, this._slashActiveIdx || 0), commands.length - 1);
        const itemsHtml = commands.map((c, idx) => {
            const hl = idx === activeIdx ? ' data-highlighted=""' : '';
            return `<div role="menuitem" tabindex="-1" data-cmd="${this.escapeHtml(c.cmd)}" data-idx="${idx}" class="slash-cmd-item cds-reset flex w-full items-center gap-xs compact:px-2 comfortable:px-2.5 py-[calc((var(--cds-h-control)-var(--cds-leading-body))/2)] rounded text-body font-normal font-control [--cds-shortcut-cap-ink:var(--cds-text-muted)] select-none outline-none focus-visible:outline-hidden data-[disabled]:opacity-disabled data-[disabled]:pointer-events-none data-[disabled]:focus-visible:shadow-focus text-primary data-[highlighted]:bg-fill-ghost-hover"${hl}><div class="slash-cmd-icon flex size-icon shrink-0 items-center justify-center opacity-50"><span data-cds="Icon" aria-hidden="true" style="font-size: calc(1.25rem * var(--cds-rem-scale, 1)); font-weight: 433.3;">${c.icon}</span></div><span class="slash-cmd-name min-w-0 flex-1 truncate">${this.escapeHtml(c.name)}</span></div>`;
        }).join('');

        popover.innerHTML = `<div class="slash-cmd-scroll relative min-h-0 overflow-y-auto overflow-x-hidden scroll-fade-y rounded-[inherit] border-b-[length:var(--cds-ring-inner)] border-transparent forced-colors:border-b-0 p-[var(--cds-menu-gutter,0.25rem)]"><div class="slash-cmd-list flex flex-col">${itemsHtml}</div></div>`;

        popover.querySelectorAll('.slash-cmd-item').forEach(item => {
            item.addEventListener('mouseenter', () => {
                const idx = Number(item.dataset.idx || 0);
                this._slashActiveIdx = idx;
                popover.querySelectorAll('.slash-cmd-item').forEach((el, i) => {
                    if (i === idx) el.setAttribute('data-highlighted', '');
                    else el.removeAttribute('data-highlighted');
                });
            });
            item.addEventListener('mousedown', (e) => {
                e.preventDefault();
                const cmd = item.dataset.cmd;
                if (cmd) this._executeSlashCommand(cmd);
            });
        });
    }

    _closeSlashCommandMenu() {
        this._slashFiltered = null;
        this._slashActiveIdx = 0;
        const container = this.getInputContainer();
        container?.querySelectorAll('.slash-cmd-popover').forEach(el => el.remove());
    }

    _isSlashMenuOpen() {
        const area = this._getInputAreaEl();
        return Boolean(area?.querySelector('.slash-cmd-popover') && this._slashFiltered?.length);
    }

    _handleSlashKeydown(e) {
        if (this._isSlashMenuOpen()) {
            const len = this._slashFiltered.length;
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                this._slashActiveIdx = ((this._slashActiveIdx || 0) + 1) % len;
                this._renderSlashCommandMenu();
                return true;
            }
            if (e.key === 'ArrowUp') {
                e.preventDefault();
                this._slashActiveIdx = ((this._slashActiveIdx || 0) - 1 + len) % len;
                this._renderSlashCommandMenu();
                return true;
            }
            if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
                e.preventDefault();
                const chosen = this._slashFiltered[this._slashActiveIdx || 0] || this._slashFiltered[0];
                if (chosen) this._executeSlashCommand(chosen.cmd);
                return true;
            }
            if (e.key === 'Escape') {
                e.preventDefault();
                this._closeSlashCommandMenu();
                return true;
            }
        } else if (e.key === 'Escape') {
            const area = this._getInputAreaEl();
            const card = area?.querySelector('.slash-cmd-card');
            if (card) {
                e.preventDefault();
                card.remove();
                return true;
            }
        }
        return false;
    }

    async _executeSlashCommand(cmd) {
        const container = this.getInputContainer();
        const field   = container?.querySelector('#message-input');
        const sendBtn = container?.querySelector('#send-btn');
        this._closeSlashCommandMenu();
        if (field) {
            this.clearInput(field);
            if (typeof this._clearInputDraft === 'function') {
                this._clearInputDraft(null);
                this._clearInputDraft(this.currentChat);
            } else if (this._inputDrafts) {
                delete this._inputDrafts[this._inputDraftKey(this.currentChat)];
                delete this._inputDrafts['__start__'];
            }
        }
        if (sendBtn && this._runState === 'idle') {
            sendBtn.classList.remove('active');
            sendBtn.disabled = true;
        }
        const normalized = String(cmd || '').trim().toLowerCase();
        if (normalized === '/chat-id') {
            this._showChatIdSlashCard();
        } else if (normalized === '/workspaces') {
            await this._showWorkspacesSlashCard();
        }
    }

    _mountSlashCard() {
        const area = this._getInputAreaEl();
        const box  = this._getInputBoxEl();
        if (!area || !box) return null;
        area.querySelectorAll('.slash-cmd-card').forEach(el => el.remove());
        const card = document.createElement('div');
        card.className = 'slash-cmd-card';
        area.insertBefore(card, box);
        return card;
    }

    _showChatIdSlashCard() {
        const card = this._mountSlashCard();
        if (!card) return;
        const chatId = this.currentChat ? String(this.currentChat) : '';
        const copySvg = `<svg viewBox="0 0 20 20" fill="none" width="14" height="14"><rect x="7" y="7" width="9.5" height="9.5" rx="2" stroke="currentColor" stroke-width="1.6"/><path d="M4.5 13H4a1.5 1.5 0 0 1-1.5-1.5V4A1.5 1.5 0 0 1 4 2.5h7.5A1.5 1.5 0 0 1 13 4v.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>`;
        const checkSvg = `<svg viewBox="0 0 20 20" fill="none" width="14" height="14"><path d="M4 10.5l4 4L16 6.5" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const closeSvg = `<svg viewBox="0 0 20 20" fill="none" width="15" height="15"><path d="M5.5 5.5l9 9M14.5 5.5l-9 9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>`;

        card.innerHTML = `
            <div class="slash-card-row">
                <div class="slash-card-info">
                    <span class="slash-card-badge">/chat-id</span>
                    <span class="slash-card-value ${chatId ? '' : 'is-muted'}">${chatId ? this.escapeHtml(chatId) : 'Чат ещё не создан (отправьте сообщение)'}</span>
                </div>
                <div class="slash-card-actions">
                    ${chatId ? `<button type="button" class="slash-card-copy-btn" title="Скопировать chat_id">${copySvg}<span>Копировать</span></button>` : ''}
                    <button type="button" class="slash-card-close-btn" title="Закрыть" aria-label="Закрыть">${closeSvg}</button>
                </div>
            </div>`;

        card.querySelector('.slash-card-close-btn')?.addEventListener('click', () => card.remove());
        const copyBtn = card.querySelector('.slash-card-copy-btn');
        if (copyBtn && chatId) {
            copyBtn.addEventListener('click', async () => {
                try {
                    await navigator.clipboard.writeText(chatId);
                } catch (_) {
                    const ta = document.createElement('textarea');
                    ta.value = chatId;
                    document.body.appendChild(ta);
                    ta.select();
                    document.execCommand('copy');
                    ta.remove();
                }
                copyBtn.classList.add('copied');
                copyBtn.innerHTML = `${checkSvg}<span>Скопировано</span>`;
                setTimeout(() => {
                    if (!copyBtn.isConnected) return;
                    copyBtn.classList.remove('copied');
                    copyBtn.innerHTML = `${copySvg}<span>Копировать</span>`;
                }, 1600);
            });
        }
    }

    async _showWorkspacesSlashCard() {
        const card = this._mountSlashCard();
        if (!card) return;
        const closeSvg = `<svg viewBox="0 0 20 20" fill="none" width="15" height="15"><path d="M5.5 5.5l9 9M14.5 5.5l-9 9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>`;
        const wsSvg = `<svg viewBox="0 0 20 20" fill="none" width="15" height="15"><rect x="2.75" y="3.5" width="14.5" height="13" rx="2.5" stroke="currentColor" stroke-width="1.6"/><path d="M7.5 3.5V16.5M2.75 8H7.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>`;
        const extSvg = `<svg viewBox="0 0 20 20" fill="none" width="14" height="14"><path d="M6 14L14 6M8 6h6v6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const checkSvg = `<svg viewBox="0 0 14 14" fill="none" width="11" height="11"><path d="M2.5 7.2L5.6 10.3L11.5 3.8" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const keySvg = `<svg viewBox="0 0 20 20" fill="none" width="15" height="15" aria-hidden="true"><circle cx="7" cy="12.5" r="3.6" stroke="currentColor" stroke-width="1.6"/><path d="M9.6 10L16.5 3.2M14 5.7l2 2M12.2 7.5l1.6 1.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const trashSvg = `<svg viewBox="0 0 20 20" fill="none" width="14" height="14" aria-hidden="true"><path d="M4 6h12M8 6V4.5h4V6M6 6l.7 10h6.6L14 6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        const eyeSvg = `<svg viewBox="0 0 20 20" fill="none" width="15" height="15" aria-hidden="true"><path d="M2 10s3-5.5 8-5.5S18 10 18 10s-3 5.5-8 5.5S2 10 2 10z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="10" cy="10" r="2.4" stroke="currentColor" stroke-width="1.5"/></svg>`;

        const initialOnlyCurrent = Boolean(this._slashWsOnlyCurrentChat);

        card.innerHTML = `
            <div class="slash-card-header">
                <div class="slash-card-info">
                    <span class="slash-card-badge">/workspaces</span>
                    <span class="slash-card-value is-muted">${window.Skeleton ? window.Skeleton.inline(132) : 'Загрузка областей…'}</span>
                </div>
                <div class="slash-card-actions">
                    <label class="slash-ws-filter" title="Показать воркспейсы только для текущего чата">
                        <input type="checkbox" class="slash-ws-filter-cb" ${initialOnlyCurrent ? 'checked' : ''}>
                        <span class="slash-ws-filter-box" aria-hidden="true">${checkSvg}</span>
                        <span class="slash-ws-filter-label">Текущий чат</span>
                    </label>
                    <button type="button" class="slash-card-close-btn" title="Закрыть" aria-label="Закрыть">${closeSvg}</button>
                </div>
            </div>
            <div class="slash-ws-list">${window.Skeleton ? window.Skeleton.rows(3) : ''}</div>`;

        card.querySelector('.slash-card-close-btn')?.addEventListener('click', () => card.remove());
        const filterCb = card.querySelector('.slash-ws-filter-cb');

        let workspaces = [];
        try {
            let resp = await fetch('/api/chats/workspaces', { credentials: 'include' });
            if (!resp.ok) {
                resp = await fetch('/api/editor/workspaces', { credentials: 'include' });
            }
            if (resp.ok) {
                const data = await resp.json();
                workspaces = Array.isArray(data?.workspaces) ? data.workspaces : [];
            }
        } catch (_) {}

        if (!card.isConnected) return;
        const statusEl = card.querySelector('.slash-card-header .slash-card-value');
        const listEl   = card.querySelector('.slash-ws-list');
        if (!listEl) return;

        const renderList = () => {
            const onlyCurrent = Boolean(filterCb?.checked);
            this._slashWsOnlyCurrentChat = onlyCurrent;
            const curChatId = this.currentChat !== null && this.currentChat !== undefined
                ? String(this.currentChat).trim()
                : '';

            if (!workspaces.length) {
                if (statusEl) {
                    statusEl.textContent = 'Нет активных областей редактора';
                    statusEl.classList.add('is-muted');
                }
                listEl.innerHTML = '';
                listEl.style.display = 'none';
                return;
            }

            const filtered = onlyCurrent
                ? workspaces.filter(w => curChatId && String(w.chat_id ?? '').trim() === curChatId)
                : workspaces;

            if (statusEl) {
                statusEl.classList.remove('is-muted');
                statusEl.textContent = onlyCurrent
                    ? `Области текущего чата (${filtered.length} из ${workspaces.length})`
                    : `Области редактора (${workspaces.length})`;
            }

            listEl.style.display = '';
            if (!filtered.length) {
                listEl.innerHTML = `<div class="slash-ws-empty">${
                    curChatId
                        ? 'В текущем чате нет привязанных областей редактора'
                        : 'Откройте чат, чтобы отфильтровать области по текущему чату'
                }</div>`;
                return;
            }

            const formatWsTtl = (w) => {
                const isPerm = Boolean(
                    w.is_permanent || w.immortal || w.ttl_text === 'бессрочно' ||
                    (w.ttl_hours !== undefined && w.ttl_hours !== null && Number(w.ttl_hours) <= 0)
                );
                if (isPerm) {
                    return { text: '∞ бессрочно', cls: ' is-permanent', title: 'Бессрочное хранение (.ws_hold)' };
                }
                let remSec = (typeof w.remaining_seconds === 'number') ? w.remaining_seconds : null;
                if (remSec === null && w.expires_at) {
                    const expMs = Date.parse(w.expires_at);
                    if (!Number.isNaN(expMs)) {
                        remSec = Math.max(0, Math.floor((expMs - Date.now()) / 1000));
                    }
                }
                const ttlHours = Number(w.ttl_hours) > 0 ? Number(w.ttl_hours) : 24;
                if (remSec === null && w.created_at) {
                    const baseMs = Date.parse(w.updated_at || w.created_at);
                    if (!Number.isNaN(baseMs)) {
                        remSec = Math.max(0, Math.floor((baseMs + ttlHours * 3600 * 1000 - Date.now()) / 1000));
                    }
                }
                if (remSec !== null) {
                    const h = Math.floor(remSec / 3600);
                    const m = Math.floor((remSec % 3600) / 60);
                    const label = h > 0 ? (m > 0 ? `${h}ч ${m}м` : `${h}ч`) : (m > 0 ? `${m}м` : `${remSec}с`);
                    const cls = remSec < 1800 ? ' is-crit' : (remSec < 3600 ? ' is-warn' : '');
                    return { text: label, cls, title: `Время жизни области: осталось ~${label} (TTL ${ttlHours}ч)` };
                }
                return { text: `${ttlHours}ч`, cls: '', title: `Время жизни области: TTL ${ttlHours}ч` };
            };

            listEl.innerHTML = filtered.map((w, idx) => {
                const wsId = String(w.workspace_id || '');
                const title = String(w.title || wsId);
                const wsChatId = w.chat_id !== null && w.chat_id !== undefined ? String(w.chat_id).trim() : '';
                const isCurrentChatWs = Boolean(curChatId && wsChatId && wsChatId === curChatId);
                const targetChat = wsChatId || curChatId || '';
                const href = `/editor?workspace_id=${encodeURIComponent(wsId)}${targetChat ? `&chat_id=${encodeURIComponent(targetChat)}` : ''}`;
                const ttlInfo = formatWsTtl(w);
                const isOpen = openWsId === wsId;
                const cached = secretsCache.get(wsId);
                const cnt = Array.isArray(cached) ? cached.length : 0;
                return `
                    <div class="slash-ws-row${isCurrentChatWs ? ' is-current-chat' : ''}${isOpen ? ' is-open' : ''}" data-ws="${this.escapeHtml(wsId)}">
                        <div class="slash-ws-item">
                            <a class="slash-ws-link" href="${this.escapeHtml(href)}" target="_blank" rel="noopener noreferrer" title="Открыть область в редакторе">
                                <div class="slash-ws-main">
                                    <span class="slash-ws-icon">${wsSvg}</span>
                                    <span class="slash-ws-title">${this.escapeHtml(title)}</span>
                                    ${isCurrentChatWs ? '<span class="slash-ws-chat-pill">этот чат</span>' : ''}
                                </div>
                                <div class="slash-ws-meta">
                                    <span class="slash-ws-ttl${ttlInfo.cls}" title="${this.escapeHtml(ttlInfo.title)}">${this.escapeHtml(ttlInfo.text)}</span>
                                    <span class="slash-ws-id">${this.escapeHtml(wsId)}</span>
                                    <span class="slash-ws-ext" aria-hidden="true">${extSvg}</span>
                                </div>
                            </a>
                            <button type="button" class="slash-ws-key-btn${cnt ? ' has-keys' : ''}" aria-expanded="${isOpen}" aria-controls="sws-sec-${idx}" title="Секретные ключи области" aria-label="Секретные ключи области ${this.escapeHtml(title)}">${keySvg}<span class="slash-ws-key-count"${cnt ? '' : ' hidden'}>${cnt}</span></button>
                        </div>
                        <div class="slash-ws-secrets" id="sws-sec-${idx}"${isOpen ? '' : ' hidden'}></div>
                    </div>`;
            }).join('');

            listEl.querySelectorAll('.slash-ws-row').forEach(row => {
                const wsId = row.dataset.ws || '';
                row.querySelector('.slash-ws-key-btn')?.addEventListener('click', () => {
                    openWsId = openWsId === wsId ? null : wsId;
                    listEl.querySelectorAll('.slash-ws-row').forEach(r => {
                        const on = r.dataset.ws === openWsId;
                        r.classList.toggle('is-open', on);
                        r.querySelector('.slash-ws-key-btn')?.setAttribute('aria-expanded', String(on));
                        const panel = r.querySelector('.slash-ws-secrets');
                        if (panel) panel.hidden = !on;
                    });
                    if (openWsId === wsId) openSecrets(row);
                });
                if (openWsId === wsId) openSecrets(row);
            });
        };

        // ── Секреты области: имя + значение, наружу из песочницы приходят только имя и хвост ──
        const SECRET_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;
        const secretsCache = new Map();
        let openWsId = null;

        const setKeyCount = (row, list) => {
            const btn = row.querySelector('.slash-ws-key-btn');
            const badge = btn?.querySelector('.slash-ws-key-count');
            if (!btn || !badge) return;
            const n = Array.isArray(list) ? list.length : 0;
            btn.classList.toggle('has-keys', n > 0);
            badge.hidden = n === 0;
            badge.textContent = String(n);
        };

        const apiSecrets = async (method, wsId, body, name) => {
            const qs = `workspace_id=${encodeURIComponent(wsId)}${name ? `&name=${encodeURIComponent(name)}` : ''}`;
            const opts = { method, credentials: 'include', cache: 'no-store', headers: {} };
            if (body) {
                opts.headers['Content-Type'] = 'application/json';
                opts.body = JSON.stringify(body);
            }
            const resp = await fetch(method === 'PUT' ? '/api/editor/secrets' : `/api/editor/secrets?${qs}`, opts);
            let data = null;
            try { data = await resp.json(); } catch (_) {}
            if (!resp.ok) {
                const detail = data && typeof data.detail === 'string' ? data.detail : `Ошибка ${resp.status}`;
                throw new Error(detail);
            }
            return Array.isArray(data?.secrets) ? data.secrets : [];
        };

        const renderSecrets = (row, list, errText) => {
            const panel = row.querySelector('.slash-ws-secrets');
            if (!panel) return;
            const wsId = row.dataset.ws || '';
            const items = Array.isArray(list) ? list : [];
            const listHtml = items.length
                ? items.map(it => {
                    const nm = String(it.name || '');
                    const tail = String(it.last4 || '');
                    return `
                        <div class="sws-item" data-name="${this.escapeHtml(nm)}">
                            <span class="sws-ico" aria-hidden="true">${keySvg}</span>
                            <code class="sws-name" title="Код агента: os.environ[&quot;${this.escapeHtml(nm)}&quot;]">${this.escapeHtml(nm)}</code>
                            <span class="sws-mask" title="${tail ? 'Последние 4 символа значения' : 'Значение короче 5 символов: хвост не показывается'}">••••${this.escapeHtml(tail)}</span>
                            <button type="button" class="sws-del" title="Удалить ключ" aria-label="Удалить ключ ${this.escapeHtml(nm)}">${trashSvg}</button>
                        </div>`;
                }).join('')
                : '<div class="sws-empty">Ключей пока нет</div>';
            panel.innerHTML = `
                <div class="sws-hint">Агент читает ключ как переменную окружения: <code>os.environ["ИМЯ"]</code> или <code>$ИМЯ</code>. Значение хранится только в области, в файлах и редакторе его не видно.</div>
                <div class="sws-list">${listHtml}</div>
                <form class="sws-form" autocomplete="off" novalidate>
                    <input class="sws-in sws-in-name" name="sws_name" type="text" placeholder="ИМЯ_ПЕРЕМЕННОЙ" maxlength="64" spellcheck="false" autocapitalize="characters" autocomplete="off" data-lpignore="true" data-1p-ignore aria-label="Имя переменной">
                    <span class="sws-val-wrap">
                        <input class="sws-in sws-in-val" name="sws_value" type="password" placeholder="Значение ключа" maxlength="16384" spellcheck="false" autocomplete="new-password" data-lpignore="true" data-1p-ignore aria-label="Значение ключа">
                        <button type="button" class="sws-eye" title="Показать значение" aria-label="Показать значение" aria-pressed="false">${eyeSvg}</button>
                    </span>
                    <button type="submit" class="sws-save">Добавить</button>
                </form>
                <div class="sws-msg${errText ? ' is-err' : ''}" role="status" aria-live="polite">${errText ? this.escapeHtml(errText) : ''}</div>`;

            const form = panel.querySelector('.sws-form');
            const nameIn = panel.querySelector('.sws-in-name');
            const valIn = panel.querySelector('.sws-in-val');
            const saveBtn = panel.querySelector('.sws-save');
            const msgEl = panel.querySelector('.sws-msg');
            const eye = panel.querySelector('.sws-eye');
            const names = new Set(items.map(it => String(it.name || '')));
            const showMsg = (t, isErr) => {
                msgEl.textContent = t || '';
                msgEl.classList.toggle('is-err', Boolean(isErr && t));
            };

            nameIn.addEventListener('input', () => {
                const v = nameIn.value.trim();
                saveBtn.textContent = names.has(v) ? 'Заменить' : 'Добавить';
                nameIn.classList.toggle('is-bad', Boolean(v) && !SECRET_NAME_RE.test(v));
                if (msgEl.classList.contains('is-err')) showMsg('');
            });
            eye.addEventListener('click', () => {
                const show = valIn.type === 'password';
                valIn.type = show ? 'text' : 'password';
                eye.setAttribute('aria-pressed', String(show));
                eye.title = show ? 'Скрыть значение' : 'Показать значение';
                eye.classList.toggle('is-on', show);
            });
            form.addEventListener('submit', async (e) => {
                e.preventDefault();
                const nm = nameIn.value.trim();
                const val = valIn.value;
                if (!SECRET_NAME_RE.test(nm)) {
                    nameIn.classList.add('is-bad');
                    nameIn.focus();
                    showMsg('Имя: латиница, цифры и _, не с цифры, до 64 символов', true);
                    return;
                }
                if (!val) {
                    valIn.focus();
                    showMsg('Введите значение ключа', true);
                    return;
                }
                saveBtn.disabled = true;
                showMsg('Сохраняю…');
                try {
                    const next = await apiSecrets('PUT', wsId, { workspace_id: wsId, name: nm, value: val });
                    valIn.value = '';
                    secretsCache.set(wsId, next);
                    setKeyCount(row, next);
                    renderSecrets(row, next);
                    const m = row.querySelector('.sws-msg');
                    if (m) m.textContent = names.has(nm) ? `Ключ ${nm} заменён` : `Ключ ${nm} добавлен`;
                    row.querySelector('.sws-in-name')?.focus();
                } catch (err) {
                    saveBtn.disabled = false;
                    showMsg(err.message || 'Не удалось сохранить', true);
                }
            });
            panel.querySelectorAll('.sws-item').forEach(itEl => {
                const nm = itEl.dataset.name || '';
                const del = itEl.querySelector('.sws-del');
                let armTimer = null;
                del?.addEventListener('click', async () => {
                    // удаление необратимо (значение назад не прочитать) — второй клик подтверждает
                    if (!del.classList.contains('is-armed')) {
                        del.classList.add('is-armed');
                        del.innerHTML = '<span>Удалить?</span>';
                        armTimer = setTimeout(() => {
                            if (!del.isConnected) return;
                            del.classList.remove('is-armed');
                            del.innerHTML = trashSvg;
                        }, 3000);
                        return;
                    }
                    clearTimeout(armTimer);
                    del.disabled = true;
                    try {
                        const next = await apiSecrets('DELETE', wsId, null, nm);
                        secretsCache.set(wsId, next);
                        setKeyCount(row, next);
                        renderSecrets(row, next);
                        const m = row.querySelector('.sws-msg');
                        if (m) m.textContent = `Ключ ${nm} удалён`;
                    } catch (err) {
                        del.disabled = false;
                        showMsg(err.message || 'Не удалось удалить', true);
                    }
                });
            });
        };

        const openSecrets = async (row) => {
            const wsId = row.dataset.ws || '';
            const panel = row.querySelector('.slash-ws-secrets');
            if (!panel || !wsId) return;
            const cached = secretsCache.get(wsId);
            if (Array.isArray(cached)) {
                renderSecrets(row, cached);
            } else {
                panel.innerHTML = `<div class="sws-loading">${window.Skeleton ? window.Skeleton.rows(2) : 'Загрузка ключей…'}</div>`;
                try {
                    const list = await apiSecrets('GET', wsId);
                    secretsCache.set(wsId, list);
                    if (!row.isConnected) return;
                    setKeyCount(row, list);
                    renderSecrets(row, list);
                } catch (err) {
                    if (!row.isConnected) return;
                    renderSecrets(row, [], err.message || 'Не удалось загрузить ключи');
                }
            }
            if (!row.isConnected || openWsId !== wsId) return;
            panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        };

        filterCb?.addEventListener('change', renderList);
        renderList();
    }

    attachInputHandlers() {
        const container = this.getInputContainer();
        const field   = container?.querySelector('#message-input');
        const sendBtn = container?.querySelector('#send-btn');
        if (!field || !sendBtn) return;

        const onInput = () => {
            this._syncSlashCommandMenu();
            if (this._runState !== "idle") {
                sendBtn.disabled = false;
                sendBtn.classList.add('active', 'stop-mode');
                return;
            }
            sendBtn.classList.remove('stop-mode');
            const agentUp = this.isAgentAvailable();
            const canSend = agentUp && (this.getInputText().length > 0 || this.hasAttachedFiles());
            sendBtn.classList.toggle('active', canSend);
            sendBtn.classList.toggle('agent-offline', !agentUp);
            sendBtn.disabled = !canSend;
            sendBtn.title = !agentUp ? 'Сервис агента недоступен' : '';
        };

        field.addEventListener('input', onInput);

        // Вставка ДЛИННОГО текста (>1000 симв) в поле ввода: вместо простыни
        // текста втыкаем компактный чип, полный текст храним отдельно.
        // Пользователь может печатать текст до и после чипа.
        // Короткий текст вставляется ПРИНУДИТЕЛЬНО как plain-text: без этого
        // браузер тянет из буфера text/html (цвета/шрифты/pre-code из IDE),
        // и в поле оказывается разноцветный код. Нам нужен только чистый текст.
        const INPUT_COLLAPSE_LIMIT = 1000;
        field.addEventListener('paste', (e) => {
            if (field.contentEditable !== 'true') return;
            const cd = e.clipboardData || window.clipboardData;
            // Берём именно plain-text из буфера, игнорируя text/html.
            const pasted = cd ? (cd.getData('text/plain') || cd.getData('text') || '') : '';
            if (!pasted) {
                // Нет текстовой части (например, только картинка/файл) —
                // блокируем дефолтную HTML-вставку, файлами займётся FileAttach.
                e.preventDefault();
                return;
            }
            e.preventDefault();
            if (pasted.length > INPUT_COLLAPSE_LIMIT) {
                // Длинный текст — сворачиваем в чип.
                this._insertInputChip(field, pasted);
            } else {
                // Короткий — вставляем как обычный текст без форматирования.
                document.execCommand('insertText', false, pasted);
            }
            onInput();
        });

        field.addEventListener('keydown', (e) => {
            if (this._handleSlashKeydown(e)) {
                return;
            }
            if ((e.key === 'Backspace' || e.key === 'Delete') && field.contentEditable === 'true') {
                const sel = window.getSelection();
                if (sel && sel.rangeCount) {
                    const r = sel.getRangeAt(0);
                    if (sel.isCollapsed) {
                        const sc = r.startContainer;
                        const so = r.startOffset;
                        if (e.key === 'Backspace') {
                            let prev = null;
                            if (sc.nodeType === Node.TEXT_NODE) {
                                if (so === 0) prev = sc.previousSibling;
                            } else if (sc.nodeType === Node.ELEMENT_NODE) {
                                prev = so > 0 ? sc.childNodes[so - 1] : null;
                            }
                            while (prev && prev.nodeType === Node.TEXT_NODE && prev.textContent.length === 0) {
                                prev = prev.previousSibling;
                            }
                            if (prev && prev.nodeType === Node.ELEMENT_NODE && prev.classList?.contains('input-chip-anchor')) {
                                while (prev.previousSibling && prev.previousSibling.nodeType === Node.ELEMENT_NODE && prev.previousSibling.classList?.contains('input-chip-anchor')) {
                                    prev = prev.previousSibling;
                                }
                                const nr = document.createRange();
                                nr.setStartBefore(prev);
                                nr.collapse(true);
                                sel.removeAllRanges();
                                sel.addRange(nr);
                            }
                        } else if (e.key === 'Delete') {
                            let next = null;
                            if (sc.nodeType === Node.TEXT_NODE) {
                                if (so === sc.textContent.length) next = sc.nextSibling;
                            } else if (sc.nodeType === Node.ELEMENT_NODE) {
                                next = so < sc.childNodes.length ? sc.childNodes[so] : null;
                            }
                            while (next && next.nodeType === Node.TEXT_NODE && next.textContent.length === 0) {
                                next = next.nextSibling;
                            }
                            if (next && next.nodeType === Node.ELEMENT_NODE && next.classList?.contains('input-chip-anchor')) {
                                while (next.nextSibling && next.nextSibling.nodeType === Node.ELEMENT_NODE && next.nextSibling.classList?.contains('input-chip-anchor')) {
                                    next = next.nextSibling;
                                }
                                const nr = document.createRange();
                                nr.setStartAfter(next);
                                nr.collapse(true);
                                sel.removeAllRanges();
                                sel.addRange(nr);
                            }
                        }
                    } else {
                        try {
                            const frag = r.cloneContents();
                            const anchors = Array.from(frag.querySelectorAll?.('.input-chip-anchor[data-chip-id]') || []);
                            if (anchors.length > 0) {
                                e.preventDefault();
                                r.deleteContents();
                                for (const a of anchors) {
                                    const clone = a.cloneNode(true);
                                    r.insertNode(clone);
                                    r.setStartAfter(clone);
                                    r.collapse(true);
                                }
                                sel.removeAllRanges();
                                sel.addRange(r);
                                onInput();
                                return;
                            }
                        } catch (_) {}
                    }
                }
            }
            const isMobileViewport = window.matchMedia && window.matchMedia('(max-width: 900px)').matches;
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                if (isMobileViewport && field.contentEditable === 'true') {
                    document.execCommand('insertLineBreak');
                    this._resetInputFormatting();
                    onInput();
                    return;
                }
                if (!this.isAgentAvailable()) {
                    this.showToast('Сервис агента недоступен. Отправка запросов временно отключена.');
                    return;
                }
                if (this._runState === "idle" && !sendBtn.disabled) this.sendMessage();
                return;
            }
            // Shift+Enter в contenteditable: перенос строки + СБРОС активного
            // форматирования, чтобы «залипший» стиль (код/SQL/HTML) прервался
            // с новой строки. Вставленный ранее контент сохраняет свой стиль,
            // но дальнейший ввод после Shift+Enter идёт обычным текстом.
            if (e.key === 'Enter' && e.shiftKey && field.contentEditable === 'true') {
                e.preventDefault();
                document.execCommand('insertLineBreak');
                this._resetInputFormatting();
                onInput();
            }
        });

        // Placeholder для contenteditable
        if (field.contentEditable === 'true') {
            field.addEventListener('focus', () => field.classList.add('focused'));
            field.addEventListener('blur',  () => field.classList.remove('focused'));
        }

        sendBtn.onclick = () => this.sendMessage();
        this._setSendButtonMode(this._runState === "idle" ? "send" : "stop");

        // Кнопка прикрепления файла
        const attachBtn = container?.querySelector('#attach-btn')
                       || container?.querySelector('#start-attach-btn');
        window.FileAttach?.init(attachBtn, container, 'a:' + this._inputDraftKey(this.currentChat));
        // Живые области чата: кольца на скрепке (ws-live.js)
        if (this.currentChat) window.WsLive?.mount(this.currentChat); else window.WsLive?.unmount();
    }


    /* ══════════════════════════════════════════
       VISIBILITY / ONLINE RECONNECT
    ══════════════════════════════════════════ */
    initVisibilityReconnect() {
        // Жив ли сокет АКТИВНОГО чата. Источник истины — this._sockets[key],
        // а не легаси-поле this.ws (при мультиплексе оно почти всегда undefined).
        const activeWsAlive = () => {
            const key = String(this.currentChat);
            const ws = this._sockets && this._sockets[key];
            return ws && (ws.readyState === WebSocket.OPEN ||
                          ws.readyState === WebSocket.CONNECTING);
        };

        // Пересоздать сокет при необходимости и ВСЕГДА авторитетно
        // пересинхронизировать UI по серверу: при обрыве сети onclose гасит
        // Stop-кнопку и открывает ввод, а генерация на бэке продолжается.
        // _restoreRunningUI спросит Redis /run_status и поднимет Stop/плейсхолдер,
        // если агент всё ещё в работе — ровно как это делает F5.
        const resync = async (reason, forceSyncMessages = false) => {
            if (window.__authSessionExpired) return;
            const needSync = forceSyncMessages || this._wasOfflineOrDisconnected || !activeWsAlive() ||
                (this.currentChat && this._messagesLoadFailedChat === String(this.currentChat));
            this._wasOfflineOrDisconnected = false;

            if (needSync || !this.chats?.length) {
                this.loadChats?.().catch(() => {});
            }
            if (!this.currentChat) return;

            if (needSync) {
                await this._syncMissedMessages(this.currentChat).catch(() => {});
            }
            if (window.__authSessionExpired) return;
            await this._restoreRunningUI(this.currentChat).catch(() => {});
            if (window.__authSessionExpired) return;
            if (!activeWsAlive()) {
                console.log(`[WS] ${reason} — reconnecting chat=${this.currentChat}`);
                this.connectWebSocket(this.currentChat);
            }
        };

        window.addEventListener('offline', () => {
            this._wasOfflineOrDisconnected = true;
        });

        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') {
                resync('Tab became visible', true);
            }
        });

        window.addEventListener('pageshow', () => {
            if (document.visibilityState === 'visible') {
                resync('Page show', true);
            }
        });

        window.addEventListener('focus', () => {
            if (document.visibilityState === 'visible' && (this._wasOfflineOrDisconnected || !activeWsAlive() || (this.currentChat && this._messagesLoadFailedChat === String(this.currentChat)))) {
                resync('Window focus', true);
            }
        });

        window.addEventListener('online', () => {
            resync('Network back online', true);
        });
    }

    initChatsSectionToggle() {
        // Делегируем на document — кнопки гарантированно найдутся
        document.addEventListener('click', (e) => {
            // Ваши чаты — toggle (независимо от избранного)
            const chatsBtn = e.target.closest('#chats-section-toggle');
            if (chatsBtn) {
                // Коллапсим ТОЛЬКО блок "Ваши чаты", а не весь #chats-section,
                // чтобы избранное оставалось отдельной независимой единицей.
                const block = document.getElementById('your-chats-block');
                if (!block) return;
                const isCollapsed = block.classList.toggle('collapsed');
                chatsBtn.setAttribute('aria-expanded', String(!isCollapsed));
                return;
            }

            // Избранное — toggle
            const favBtn = e.target.closest('#favorites-toggle');
            if (favBtn) {
                const section = document.getElementById('favorites-section');
                if (!section) return;
                const isCollapsed = section.classList.toggle('collapsed');
                favBtn.setAttribute('aria-expanded', String(!isCollapsed));
            }
        });

        // Верхний туман появляется только при прокрутке общего списка.
        // В начальном положении сверху fade нет (только постоянный fade справа).
        const scrollHost = document.getElementById('chats-section');
        if (scrollHost) {
            const syncScrolled = () => {
                if (scrollHost.scrollTop > 4) {
                    scrollHost.setAttribute('data-scrolled', '');
                } else {
                    scrollHost.removeAttribute('data-scrolled');
                }
            };
            scrollHost.addEventListener('scroll', syncScrolled, { passive: true });
            syncScrolled();
        }
        this._initChatsPager();
    }

    initHelp() {
        const overlay  = document.getElementById('help-overlay');
        const openBtn  = document.getElementById('open-help');
        const closeBtn = document.getElementById('help-close');
        if (!overlay || !openBtn) return;

        // Управление только через класс help-visible
        // display:none/flex задаётся в CSS (.help-page / .help-page.help-visible)
        // атрибут [hidden] в HTML нужен только как дефолт до первого открытия,
        // его убираем при первом open и больше не трогаем

        const open = () => {
            overlay.removeAttribute('hidden');          // снять дефолтный [hidden] если есть
            overlay.classList.add('help-visible');      // display:flex + opacity:1
        };

        const close = () => {
            overlay.classList.remove('help-visible');   // display:none + opacity:0
        };

        openBtn.addEventListener('click', open);
        closeBtn?.addEventListener('click', close);

        // Закрыть по Escape
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && overlay.classList.contains('help-visible')) close();
        });
    }

    showToast(text) {
        let toast = document.getElementById('pm-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'pm-toast';
            document.body.appendChild(toast);
        }
        toast.textContent = text;
        toast.classList.add('visible');
        clearTimeout(this._toastTimer);
        this._toastTimer = setTimeout(() => toast.classList.remove('visible'), 3000);
    }

    attachHintActions() {
        const container = this.getInputContainer();
        const field = container?.querySelector('#message-input');
        if (!field) return;

        container.querySelectorAll('.hint-chip, .hint-item').forEach(chip => {
            chip.addEventListener('click', () => {
                const prompt = chip.dataset.prompt;
                if (!prompt) return;
                this.setInputText(field, prompt);
                field.focus();
                chip.classList.add('hint-clicked');
                setTimeout(() => chip.classList.remove('hint-clicked'), 300);
            });
        });
    }

    /* ══════════════════════════════════════════
       PROFILE MODAL
    ══════════════════════════════════════════ */
    attachProfileHandlers() {
        const btn     = document.getElementById('profile-button');
        const overlay = document.getElementById('profile-overlay');
        const close   = document.getElementById('profile-close-btn');
        if (!btn || !overlay) return;

        btn.onclick = () => {
            overlay.classList.add('active');
            // Раздел Telegram-чатов (только админ): подтягиваем свежий список
            // при каждом открытии профиля — иконки тулов к этому моменту готовы.
            try { window.TgChats?.init?.(); } catch (_) {}
        };
        close?.addEventListener('click', () => overlay.classList.remove('active'));
        overlay.addEventListener('click', (e) => { if (e.target === overlay) overlay.classList.remove('active'); });
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape') overlay.classList.remove('active'); });

        document.getElementById('save-token-btn')?.addEventListener('click', async () => {
            const token = document.getElementById('scrapingdog-token')?.value;
            try {
                await fetch('/api/user/api-token', {
                    method: 'POST',
                    credentials: 'include',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider: 'scrapingdog', token })
                });
            } catch (e) { console.log('token save stub'); }
        });
    }

    /* ══════════════════════════════════════════
       ACTIONS (copy + reactions + bot time)
    ══════════════════════════════════════════ */
    _parseMessageDate(raw) {
        if (!raw) return new Date();
        if (raw instanceof Date) return raw;
        if (typeof raw === 'number') return new Date(raw);
        const s = String(raw).trim();
        if (!s) return new Date();
        if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(s) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(s)) {
            return new Date(s.replace(' ', 'T') + 'Z');
        }
        const d = new Date(s);
        return Number.isNaN(d.getTime()) ? new Date() : d;
    }

    _formatBotMessageTime(rawCreatedAt) {
        const msgDate = this._parseMessageDate(rawCreatedAt);
        const diffMs = Math.max(0, Date.now() - msgDate.getTime());
        const oneHourMs = 60 * 60 * 1000;
        if (diffMs < oneHourMs) {
            const mins = Math.max(1, Math.floor(diffMs / 60000));
            return `${mins} мин назад`;
        }
        return msgDate.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    }

    _ensureMessageTimeTicker() {
        if (this._msgTimeTicker) return;
        this._msgTimeTicker = setInterval(() => {
            document.querySelectorAll('.message-actions .message-time[data-created-at]').forEach(el => {
                const iso = el.dataset.createdAt;
                if (iso) el.textContent = this._formatBotMessageTime(iso);
            });
        }, 30000);
    }

    _componentDataToMarkdown(data) {
        if (!data || typeof data !== 'object') return '';
        const title = String(data.title || data.question || '').trim().replace(/^["«]+|["»]+$/g, '');
        const desc = String(data.description || data.subtitle || '').trim().replace(/^["«]+|["»]+$/g, '');
        const lines = [];
        if (title) lines.push(`### ${title}`);
        if (desc) lines.push(desc);
        return lines.join('\n');
    }

    _formatMessageForCopy(rawText) {
        const src = String(rawText || '');
        if (!src) return '';

        const unescapeJsonStr = (s) => {
            if (!s) return '';
            try { return JSON.parse(`"${s}"`); } catch (_) { return s.replace(/\\"/g, '"').replace(/\\n/g, ' '); }
        };

        const replaceJsonCandidate = (candidate) => {
            const parsed = this._tryParseComponentJson(candidate);
            if (parsed && parsed.data) {
                return { matched: true, md: this._componentDataToMarkdown(parsed.data) };
            }
            if (/"component"\s*:\s*"(?:DataTable|Chart|MetricCards|InteractivePoll|AskUserQuestion|poll|pie|bar|line|scatter|metric_cards|metrics|data_table|table)"/i.test(candidate)) {
                const tMatch = candidate.match(/"(?:title|question)"\s*:\s*"((?:[^"\\]|\\.)*)"/i);
                const dMatch = candidate.match(/"(?:description|subtitle)"\s*:\s*"((?:[^"\\]|\\.)*)"/i);
                const title = tMatch ? unescapeJsonStr(tMatch[1]).trim() : '';
                const desc = dMatch ? unescapeJsonStr(dMatch[1]).trim() : '';
                return { matched: true, md: this._componentDataToMarkdown({ title, description: desc }) };
            }
            return { matched: false, md: '' };
        };

        const stripInlineComponents = (chunk) => {
            if (!chunk) return '';
            const inlineMatches = this._extractBalancedJsonObjects(chunk);
            if (!inlineMatches.length) return chunk;
            let out = '';
            let cur = 0;
            for (const hit of inlineMatches) {
                out += chunk.slice(cur, hit.start);
                const md = this._componentDataToMarkdown(hit.parsed && hit.parsed.data);
                if (md) {
                    if (out && !out.endsWith('\n\n')) out = out.replace(/\s*$/, '\n\n');
                    out += md + '\n\n';
                }
                cur = hit.end;
            }
            out += chunk.slice(cur);
            return out;
        };

        const fenceRe = /```(?:json)?\s*([\s\S]*?)```/gi;
        let result = '';
        let lastIdx = 0;
        let m;
        while ((m = fenceRe.exec(src)) !== null) {
            const check = replaceJsonCandidate(m[1]);
            if (check.matched) {
                result += stripInlineComponents(src.slice(lastIdx, m.index));
                if (check.md) {
                    if (result && !result.endsWith('\n\n')) result = result.replace(/[ \t]*\n?$/, '\n\n');
                    result += check.md + '\n\n';
                }
                lastIdx = m.index + m[0].length;
            }
        }
        result += stripInlineComponents(src.slice(lastIdx));
        return result.replace(/\n{3,}/g, '\n\n').trim();
    }

    // Ветка чата от ответа агента: POST /api/chats/{chat}/fork {point}.
    // point — data-id ответа (chats.id или message_id), сервер сам найдёт строку
    // в цепочке текущего чата. История родителя наследуется по ссылке.
    async _forkChatFrom(point, btn) {
        const chatId = this.currentChat;
        point = String(point || '').trim();
        if (!chatId || !point || btn?.disabled) return;
        if (btn) { btn.disabled = true; btn.classList.add('busy'); }
        try {
            const resp = await fetch(`/api/chats/${encodeURIComponent(chatId)}/fork`, {
                method: 'POST',
                credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ point }),
            });
            let data = {};
            try { data = await resp.json(); } catch (_) { /* пустое тело */ }
            if (!resp.ok || !data.chat_id) {
                const msg = resp.status === 404
                    ? 'Ответ ещё не сохранён, попробуйте через пару секунд'
                    : (typeof data.detail === 'string' ? data.detail : 'Не удалось создать ветку');
                this.showToast(msg);
                return;
            }
            const newId = String(data.chat_id);
            const parent = (this.chats || []).find(c => String(c.id) === String(chatId));
            if (!(this.chats || []).some(c => String(c.id) === newId)) {
                this.chats = [{
                    id: newId,
                    last_message: parent?.last_message || '',
                    last_from_bot: true,
                    timestamp: data.created_at || new Date().toISOString(),
                    is_deleted: false,
                    is_favorite: false,
                    renamed_title: null,
                    auto_title: data.auto_title || 'Ветка',
                    mini_agent_type: data.mini_agent_type,
                    mini_agent_name: data.mini_agent_name,
                }, ...(this.chats || [])];
                this._miniMutationVersion = (this._miniMutationVersion || 0) + 1;
                this.renderChats(this.chats);
            }
            this.showToast('Создана ветка');
            await this.openChat(newId);
        } catch (err) {
            console.warn('[fork] failed:', err);
            this.showToast('Не удалось создать ветку');
        } finally {
            if (btn) { btn.disabled = false; btn.classList.remove('busy'); }
        }
    }

    createMessageActions(messageId, messageText, isBot, meta = {}) {
        const div = document.createElement('div');
        div.className = isBot ? 'message-actions' : 'user-actions';
        div.dataset.messageId = messageId ?? '';

        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'action-button copy-button';
        copyBtn.title = 'Копировать';

        const iconSVG = `<svg class="action-icon" viewBox="0 0 24 24" fill="none">
            <rect x="9" y="9" width="11" height="13" rx="2" stroke="currentColor" stroke-width="1.8"/>
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"
                stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
        </svg>`;

        copyBtn.innerHTML = iconSVG;

        copyBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            await navigator.clipboard.writeText(this._formatMessageForCopy(messageText));
            const checkSVG = `<svg class="action-icon" viewBox="0 0 24 24" fill="none">
                <path d="M5 13l4 4L19 7" stroke="currentColor" stroke-width="2"
                    stroke-linecap="round" stroke-linejoin="round"/>
            </svg>`;
            copyBtn.innerHTML = checkSVG;
            copyBtn.classList.add('copied');
            setTimeout(() => {
                copyBtn.classList.remove('copied');
                copyBtn.innerHTML = iconSVG;
            }, 1500);
        });

        div.appendChild(copyBtn);

        if (!isBot) {
            const skillsCount = document.createElement('span');
            skillsCount.className = 'user-skills-count';
            skillsCount.title = 'Выбранные скиллы';
            const selSize = window.SkillsPanel?._selectedIds?.size || 0;
            const selLimit = window.SkillsPanel?._selectedLimit || 5;
            skillsCount.textContent = `${selSize}/${selLimit}`;
            div.appendChild(skillsCount);
        }

        if (isBot) {
            const likeSvg = `<svg class="action-icon" viewBox="0 0 24 24" fill="none">
                <path d="M7 22V11M2 13v7a2 2 0 0 0 2 2h12.4a2 2 0 0 0 1.96-1.61l1.38-7A2 2 0 0 0 17.78 11H14V6.5a2.5 2.5 0 0 0-2.5-2.5L7 11H4a2 2 0 0 0-2 2z"
                    stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>`;
            const dislikeSvg = `<svg class="action-icon" viewBox="0 0 24 24" fill="none">
                <path d="M17 2v11M22 11V4a2 2 0 0 0-2-2H7.6a2 2 0 0 0-1.96 1.61l-1.38 7A2 2 0 0 0 6.22 13H10v4.5a2.5 2.5 0 0 0 2.5 2.5L17 13h3a2 2 0 0 0 2-2z"
                    stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>`;

            const likeBtn = document.createElement('button');
            likeBtn.type = 'button';
            likeBtn.className = 'action-button reaction-button like-button';
            likeBtn.title = 'Нравится';
            likeBtn.dataset.reaction = 'like';
            likeBtn.innerHTML = likeSvg;

            const dislikeBtn = document.createElement('button');
            dislikeBtn.type = 'button';
            dislikeBtn.className = 'action-button reaction-button dislike-button';
            dislikeBtn.title = 'Не нравится';
            dislikeBtn.dataset.reaction = 'dislike';
            dislikeBtn.innerHTML = dislikeSvg;

            const initReaction = String(meta.reaction || '').trim().toLowerCase();
            if (initReaction === 'like') {
                likeBtn.classList.add('active');
            } else if (initReaction === 'dislike') {
                dislikeBtn.classList.add('active');
            }

            const sendReaction = async (targetReaction) => {
                const isAlreadyActive =
                    (targetReaction === 'like' && likeBtn.classList.contains('active')) ||
                    (targetReaction === 'dislike' && dislikeBtn.classList.contains('active'));
                const nextReaction = isAlreadyActive ? null : targetReaction;

                likeBtn.classList.toggle('active', nextReaction === 'like');
                dislikeBtn.classList.toggle('active', nextReaction === 'dislike');

                const parentMsg = div.closest('.agent-message');
                const resolvedMsgId =
                    meta.messageId ||
                    parentMsg?.dataset?.messageId ||
                    parentMsg?.dataset?.id ||
                    messageId ||
                    '';
                const resolvedDbId =
                    meta.dbId ||
                    parentMsg?.dataset?.id ||
                    messageId ||
                    '';
                const chatId = this.currentChat;
                if (!chatId || (!resolvedMsgId && !resolvedDbId)) return;

                try {
                    await fetch(`/api/chats/${encodeURIComponent(chatId)}/reaction`, {
                        method: 'POST',
                        credentials: 'include',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            chat_id: String(chatId),
                            message_id: String(resolvedMsgId),
                            id: String(resolvedDbId),
                            reaction: nextReaction,
                        }),
                    });
                } catch (err) {
                    console.warn('[reaction] failed to save:', err);
                }
            };

            likeBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                sendReaction('like');
            });
            dislikeBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                sendReaction('dislike');
            });

            div.appendChild(likeBtn);
            div.appendChild(dislikeBtn);

            // «Ветка»: новый чат с историей до этого ответа включительно.
            const forkBtn = document.createElement('button');
            forkBtn.type = 'button';
            forkBtn.className = 'action-button fork-button';
            forkBtn.title = 'Ветка от этого ответа';
            forkBtn.setAttribute('aria-label', 'Ветка от этого ответа');
            forkBtn.innerHTML = `<svg class="action-icon" viewBox="0 0 24 24" fill="none">
                <circle cx="6" cy="5" r="2.2" stroke="currentColor" stroke-width="1.8"/>
                <circle cx="6" cy="19" r="2.2" stroke="currentColor" stroke-width="1.8"/>
                <circle cx="18" cy="7" r="2.2" stroke="currentColor" stroke-width="1.8"/>
                <path d="M6 7.2v9.6M18 9.2c0 4.3-5.2 4-10.4 7.9"
                    stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>`;
            forkBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                const parentMsg = div.closest('.agent-message');
                const point = meta.dbId || parentMsg?.dataset?.id || meta.messageId
                    || parentMsg?.dataset?.messageId || messageId || '';
                this._forkChatFrom(point, forkBtn);
            });
            div.appendChild(forkBtn);

            const createdAtIso = this._parseMessageDate(meta.createdAt || new Date()).toISOString();
            const timeEl = document.createElement('span');
            timeEl.className = 'message-time';
            timeEl.dataset.createdAt = createdAtIso;
            timeEl.textContent = this._formatBotMessageTime(createdAtIso);
            div.appendChild(timeEl);

            this._ensureMessageTimeTicker();
            // Чип usage: из meta или из data-usage пузыря (actions пересоздаются при финализации).
            queueMicrotask(() => window.UsageOverlay?.decorate(div, meta.usage));
        }

        return div;
    }

    /* ══════════════════════════════════════════
       HELPERS
    ══════════════════════════════════════════ */
    /* ══════════════════════════════════════════
       NO-TOOLS HINT (облачко в ленте)
       Показывается когда юзер шлёт запрос, а ни одна
       категория инструментов не выбрана. Закрывается
       по «Хорошо» или крестику. Не дублируется.
    ══════════════════════════════════════════ */
    _resetNoToolsWarn(chatId = null) {
        this._noToolsWarnCount = 0;
        this._noToolsWarnChatId = chatId != null ? String(chatId) : null;
        try { sessionStorage.removeItem('catchpm:no_tools_warn_count'); } catch (_) {}
        if (this._noToolsCleanup) {
            this._noToolsCleanup(true);
        }
    }

    _showNoToolsHint() {
        try { sessionStorage.removeItem('catchpm:no_tools_warn_count'); } catch (_) {}
        const curChatKey = this.currentChat != null ? String(this.currentChat) : null;
        if (curChatKey !== (this._noToolsWarnChatId ?? null)) {
            this._noToolsWarnCount = 0;
            this._noToolsWarnChatId = curChatKey;
        }
        let warnCount = Number(this._noToolsWarnCount) || 0;
        if (warnCount >= 2) return;
        warnCount += 1;
        this._noToolsWarnCount = warnCount;

        const inputContainer = this.getInputContainer();
        const triggerBtn = inputContainer?.querySelector('.tools-trigger-btn.attach-btn, .tools-trigger-btn')
            || document.querySelector('.chat-input-footer .tools-trigger-btn, .start-input-footer .tools-trigger-btn');
        if (!triggerBtn) return;

        if (this._noToolsCleanup) {
            this._noToolsCleanup(true);
        }

        document.querySelectorAll('.tools-trigger-btn').forEach(btn => {
            btn.classList.add('tools-trigger-btn--alert');
        });

        const hint = document.createElement('div');
        hint.className = 'no-tools-hint';
        hint.setAttribute('role', 'status');
        hint.innerHTML = `
            <span class="no-tools-hint__dot" aria-hidden="true"></span>
            <div class="no-tools-hint__body">
                <div class="no-tools-hint__title">Инструменты не выбраны</div>
                <div class="no-tools-hint__text">Нажмите на ключ, чтобы включить поиск, файлы и запуск кода</div>
            </div>
            <span class="no-tools-hint__arrow" aria-hidden="true"></span>
        `;
        document.body.appendChild(hint);

        const positionHint = () => {
            const activeBtn = this.getInputContainer()?.querySelector('.tools-trigger-btn')
                || triggerBtn;
            if (!activeBtn || !activeBtn.isConnected) return;
            const rect = activeBtn.getBoundingClientRect();
            const hintRect = hint.getBoundingClientRect();
            const margin = 8;
            const gap = 10;

            let left = rect.left + rect.width / 2 - 28;
            if (left < margin) left = margin;
            if (left + hintRect.width > window.innerWidth - margin) {
                left = window.innerWidth - hintRect.width - margin;
            }
            const top = Math.max(margin, rect.top - hintRect.height - gap);
            const arrowX = Math.max(14, Math.min(hintRect.width - 14, (rect.left + rect.width / 2) - left));

            hint.style.left = `${Math.round(left)}px`;
            hint.style.top = `${Math.round(top)}px`;
            hint.style.setProperty('--arrow-left', `${Math.round(arrowX)}px`);
        };

        positionHint();
        requestAnimationFrame(() => {
            positionHint();
            hint.classList.add('no-tools-hint--in');
        });

        let closed = false;
        const cleanup = (immediate = false) => {
            if (closed) return;
            closed = true;
            if (this._noToolsTimer) {
                clearTimeout(this._noToolsTimer);
                this._noToolsTimer = null;
            }
            window.removeEventListener('resize', positionHint);
            window.removeEventListener('scroll', positionHint, true);
            triggerBtn.removeEventListener('click', onTriggerClick);
            document.querySelectorAll('.tools-trigger-btn--alert').forEach(btn => {
                btn.classList.remove('tools-trigger-btn--alert');
            });
            if (immediate) {
                hint.remove();
            } else {
                hint.classList.add('no-tools-hint--closing');
                setTimeout(() => hint.remove(), 200);
            }
            if (this._noToolsCleanup === cleanup) {
                this._noToolsCleanup = null;
            }
        };

        const onTriggerClick = () => cleanup(false);
        triggerBtn.addEventListener('click', onTriggerClick, { once: true });
        hint.addEventListener('click', (e) => {
            e.stopPropagation();
            cleanup(false);
            const activeBtn = this.getInputContainer()?.querySelector('.tools-trigger-btn') || triggerBtn;
            activeBtn?.click();
        });

        window.addEventListener('resize', positionHint);
        window.addEventListener('scroll', positionHint, true);
        this._noToolsCleanup = cleanup;
        this._noToolsTimer = setTimeout(() => cleanup(false), 5000);
    }

    getMessagesContainer() {
        return document.getElementById('view-agent')?.querySelector('.chat-messages');
    }

    /* Туман по краям области сообщений: fade-top когда есть что скрыть сверху,
       fade-bottom когда контент уходит вниз под message-input-container.
       Вешается один раз на контейнер; классы переставляются по scrollTop. */
    _initMessagesFade(container) {
        container = container || this.getMessagesContainer();
        if (!container || container._fadeBound) return;
        container._fadeBound = true;

        const sync = () => {
            const scrollable = container.scrollHeight - container.clientHeight > 4;
            const atTop = container.scrollTop <= 4;
            const atBottom =
                container.scrollHeight - container.scrollTop - container.clientHeight <= 4;
            container.classList.toggle('fade-top', scrollable && !atTop);
            container.classList.toggle('fade-bottom', scrollable && !atBottom);
            this._syncScrollArrow(container);
        };

        // rAF-throttle на scroll: не чаще одного пересчёта layout на кадр.
        let fadeTicking = false;
        const onScrollSync = () => {
            if (fadeTicking) return;
            fadeTicking = true;
            requestAnimationFrame(() => { fadeTicking = false; sync(); });
        };

        container.addEventListener('scroll', onScrollSync, { passive: true });
        container._syncFade = sync;
        // Пересчёт при изменении содержимого/размеров (новые сообщения, ресайз)
        if (window.ResizeObserver) {
            const ro = new ResizeObserver(sync);
            ro.observe(container);
        }
        sync();
    }

    getInputContainer() {
        return document.getElementById('view-agent')?.querySelector('.message-input-container');
    }
}

/* ── Точка входа ──────────────────────────── */
const app = window.__catchpmApp || new ChatApp();
if (!window.__catchpmApp) {
    app.init();
}
export default app;
