/* Persistent identity comes from chats_service; never generate it from the title or localStorage. */
(function (global) {
    'use strict';
    const catalog = Object.freeze([
        ['mint', 'Mint', '#80CDAC'], ['purple', 'Lumi', '#9F72FB'],
        ['pink', 'Plusha', '#F176B2'], ['blue', 'Bip', '#6A94FC'],
        ['green', 'Klepa', '#8BCB80'], ['peach', 'Persik', '#FEBDA0'],
        ['yellow', 'Luchik', '#FED46C'], ['teal', 'Kaplya', '#4AC1BE']
    ].map(([type, label, color]) => Object.freeze({type, label, color})));
    const escape = text => String(text ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    const name = chat => /^[A-Za-z][A-Za-z0-9]{0,31}$/.test(chat?.mini_agent_name || '') ? chat.mini_agent_name : 'AetherXii';
    // Те же списки, что в chat_mini_agent_default_name() (09_chat_mini_agents.sql):
    // клиент сразу рисует нового агента, сервер сохраняет ровно эту личность.
    const NAME_HEADS = Object.freeze(['Aether', 'Exa', 'Zyra', 'Nova', 'Orion', 'Vega', 'Astra', 'Nyx']);
    const NAME_TAILS = Object.freeze(['Xii', 'Aeon', 'Nova', 'Lux', 'Vox', 'Ion', 'Zen', 'Nex']);
    const pick = list => list[Math.floor(Math.random() * list.length)];
    const randomIdentity = () => ({mini_agent_type: pick(catalog).type, mini_agent_name: pick(NAME_HEADS) + pick(NAME_TAILS)});
    const variant = chat => catalog.some(c => c.type === chat?.mini_agent_type) ? chat.mini_agent_type : 'mint';
    const find = (app, id) => (app.chats || []).find(c => String(c.id) === String(id));
    const rowOf = id => Array.from(document.querySelectorAll('.sidebar .chat-item--c[data-chat-id]')).find(el => el.dataset.chatId === String(id));
    const content = (chat, working) => working
        ? `<span class="mini-agent-working">${global.RunAnim ? global.RunAnim.html(chat?.id, name(chat)) : `<span class="ra-box"><span class="ra ra-dots" aria-hidden="true"><i></i><i></i><i></i></span></span><span class="mini-agent-run-label"><span class="mini-agent-run-name">${escape(name(chat))}</span> <span class="mini-agent-run-verb">работает</span></span>`}</span>`
        : `<span class="mini-agent-name">${escape(name(chat))}</span>`;
    function preview(chat, working) {
        return `<div class="chat-line chat-line--preview chat-line--agent">${content(chat, working)}</div>`;
    }
    function paint(app, id, working) {
        for (const row of document.querySelectorAll('.sidebar .chat-item--c[data-chat-id]')) {
            if (row.dataset.chatId !== String(id)) continue;
            row.classList.toggle('chat-item--running', working);
            const el = row.querySelector('.chat-line--preview');
            if (el && !el.querySelector('.chat-inline-editor')) el.innerHTML = content(find(app, id), working);
        }
    }
    function menuFocus(id) { rowOf(id)?.querySelector('.chat-item-menu-btn')?.focus({preventScroll:true}); }
    function beforeRender(app) {
        const e = app._miniEdit;
        const input = e && rowOf(e.id)?.querySelector('.chat-inline-input');
        if (input && input.closest('.chat-inline-editor')?.dataset.kind === e.field) {
            e.value = input.value;
            e.selection = [input.selectionStart, input.selectionEnd];
            if (!e.busy && !e.restoreFocus) e.focus = document.activeElement === input;
        }
        const p = app._miniPicker;
        const strip = p && rowOf(p.id)?.querySelector('.mini-agent-strip');
        if (strip) {
            p.scroll = strip.scrollLeft;
            if (!p.busy && !p.restoreFocus) p.focused = strip.contains(document.activeElement) ? document.activeElement.dataset.variant : null;
        }
    }
    function hydrate(app) {
        if (app._miniEdit) renderEditor(app);
        if (app._miniPicker) renderPicker(app);
    }
    function redraw(app) { app.renderChats(app.chats); }
    async function request(url, body) {
        const r = await fetch(url, {method:'POST', credentials:'include', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
        let data = {};
        try { data = await r.json(); } catch (_) { /* A proxy can return an HTML error page. */ }
        if (!r.ok) throw new Error(r.status === 404 ? 'Чат недоступен. Обновите список.' : r.status === 422 ? 'Проверьте имя: одно слово латиницей, до 32 символов.' : 'Не удалось сохранить. Попробуйте ещё раз.');
        return data;
    }
    function merge(app, id, update) {
        app._miniMutationVersion = (app._miniMutationVersion || 0) + 1;
        app.chats = app.chats.map(c => String(c.id) === String(id) ? {...c, ...update} : c);
    }
    function cancelEdit(app) {
        const e = app._miniEdit;
        if (!e || e.busy) return;
        app._miniEdit = null;
        redraw(app);
        menuFocus(e.id);
    }
    function edit(app, id, field) {
        if (app._miniEdit?.busy || app._miniPicker?.busy) return;
        const row = rowOf(id), chat = find(app, id);
        if (!row || !chat) return;
        app._miniPicker = null;
        if (String(app._miniEdit?.id) === String(id) && app._miniEdit?.field === field) {
            app._miniEdit.focus = app._miniEdit.restoreFocus = true;
            redraw(app); return;
        }
        const initial = field === 'agent' ? name(chat) : (row.querySelector('.chat-line--title')?.textContent?.trim() || 'Новый чат');
        app._miniEdit = {id:String(id), field, value:initial, initial, focus:true, selection:[0, initial.length]};
        redraw(app);
    }
    function renderEditor(app) {
        const e = app._miniEdit, row = rowOf(e.id);
        if (!row) return; // A transient list refresh must not discard the draft.
        const target = row.querySelector(e.field === 'agent' ? '.chat-line--preview' : '.chat-line--title');
        if (!target || target.querySelector('.chat-inline-editor')) return;
        const form = document.createElement('form');
        form.className = 'chat-inline-editor';
        form.dataset.kind = e.field;
        const input = document.createElement('input');
        input.className = 'chat-inline-input'; input.type = 'text'; input.value = e.value;
        input.maxLength = e.field === 'agent' ? 32 : 200;
        input.setAttribute('aria-label', e.field === 'agent' ? 'Имя мини-агента' : 'Название чата');
        input.autocomplete = 'off'; input.spellcheck = false;
        input.disabled = !!e.busy;
        const save = document.createElement('button');
        save.type = 'submit'; save.className = 'chat-inline-save'; save.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true"><path d="M5 12l5 5L19 7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg>'; save.disabled = !!e.busy;
        save.setAttribute('aria-label', 'Сохранить');
        const cancel = document.createElement('button');
        cancel.type = 'button'; cancel.className = 'chat-inline-cancel'; cancel.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg>'; cancel.disabled = !!e.busy;
        cancel.setAttribute('aria-label', 'Отменить'); cancel.onclick = () => cancelEdit(app);
        form.append(input, save, cancel);
        target.replaceChildren(form);
        row.classList.add('chat-item--editing');
        let error = row.querySelector('.chat-inline-error');
        if (!error) { error = document.createElement('div'); error.className = 'chat-inline-error'; error.setAttribute('role','alert'); row.querySelector('.chat-line-wrap').append(error); }
        error.textContent = e.error || (e.busy ? 'Сохраняем…' : '');
        input.setAttribute('aria-invalid', e.error ? 'true' : 'false');
        for (const type of ['click','dblclick','pointerdown']) form.addEventListener(type, ev => ev.stopPropagation());
        input.addEventListener('input', () => { e.value = input.value; e.error = ''; error.textContent = ''; input.setAttribute('aria-invalid','false'); });
        input.addEventListener('keydown', ev => { if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); cancelEdit(app); } });
        form.addEventListener('submit', async ev => {
            ev.preventDefault(); ev.stopPropagation();
            if (e.busy || app._miniEdit !== e) return;
            const value = input.value.trim();
            if (!value || (e.field === 'agent' && !/^[A-Za-z][A-Za-z0-9]{0,31}$/.test(value))) {
                e.error = e.field === 'agent' ? 'Одно слово латиницей, 1–32 символа. Можно цифры.' : 'Введите название чата.';
                input.setAttribute('aria-invalid','true'); error.textContent = e.error; return;
            }
            e.value = value;
            if (value === e.initial) { cancelEdit(app); return; }
            e.restoreFocus = true; e.busy = true; input.disabled = save.disabled = cancel.disabled = true; error.textContent = 'Сохраняем…';
            try {
                const result = await request(`/api/chats/${encodeURIComponent(e.id)}/${e.field === 'agent' ? 'mini-agent' : 'rename'}`,
                    e.field === 'agent' ? {mini_agent_name:value} : {new_title:value});
                merge(app, e.id, e.field === 'agent' ? {mini_agent_name:result.mini_agent_name, mini_agent_type:result.mini_agent_type} : {renamed_title:value});
                if (app._miniEdit === e) app._miniEdit = null;
                redraw(app); menuFocus(e.id);
            } catch (err) {
                e.busy = false; e.error = err.message; e.focus = true;
                redraw(app);
            }
        });
        if (e.focus && !e.busy) {
            e.restoreFocus = false;
            input.focus({preventScroll:true});
            const [a,b] = e.selection || [input.value.length,input.value.length]; input.setSelectionRange(a,b);
        }
    }
    function choose(app, id) {
        if (app._miniEdit?.busy || app._miniPicker?.busy || !rowOf(id)) return;
        app._miniEdit = null;
        app._miniPicker = {id:String(id), scroll:0, first:true};
        redraw(app);
    }
    function closePicker(app) {
        const p = app._miniPicker;
        if (!p || p.busy) return;
        app._miniPicker = null; redraw(app); menuFocus(p.id);
    }
    function renderPicker(app) {
        const p = app._miniPicker, row = rowOf(p.id), chat = find(app,p.id);
        if (!row || !chat || row.querySelector('.mini-agent-picker')) return;
        const panel = document.createElement('section'); panel.className = 'mini-agent-picker'; panel.setAttribute('aria-label','Форма мини-агента');
        panel.innerHTML = '<div class="mini-agent-picker__head"><span>Форма агента</span><button type="button" class="mini-agent-prev" aria-label="Предыдущие формы"><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><polyline fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" points="15,6 9,12 15,18"/></svg></button><button type="button" class="mini-agent-next" aria-label="Следующие формы"><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><polyline fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" points="9,6 15,12 9,18"/></svg></button><button type="button" class="mini-agent-close" aria-label="Закрыть выбор формы"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg></button></div><div class="mini-agent-strip" role="listbox" aria-label="Формы мини-агента" aria-orientation="horizontal"></div><div class="mini-agent-picker__status" role="status" aria-live="polite"></div>';
        const strip = panel.querySelector('.mini-agent-strip');
        const selected = variant(chat);
        for (const item of catalog) {
            const button = document.createElement('button'); button.type = 'button'; button.className = 'mini-agent-option'; button.dataset.variant = item.type;
            button.setAttribute('role','option'); button.setAttribute('aria-selected', String(selected === item.type));
            button.setAttribute('aria-label', item.label); button.disabled = !!p.busy;
            button.tabIndex = (p.focused || selected) === item.type ? 0 : -1;
            button.innerHTML = `<span class="bb-avatar mini-agent-option__avatar" style="--bb-tint:${item.color}" aria-hidden="true">${global.BlobBots?.svg(item.type,{state:'awake'}) || ''}</span><span>${item.label}</span>`;
            button.onclick = async () => {
                if (p.busy || item.type === variant(find(app,p.id))) return;
                p.restoreFocus = true; p.busy = true; p.error = ''; p.focused = item.type; p.scroll = strip.scrollLeft;
                strip.querySelectorAll('button').forEach(b => b.disabled = true); panel.querySelector('.mini-agent-picker__status').textContent = 'Сохраняем…';
                try {
                    const data = await request(`/api/chats/${encodeURIComponent(p.id)}/mini-agent`, {mini_agent_type:item.type});
                    merge(app, p.id, {mini_agent_type:data.mini_agent_type, mini_agent_name:data.mini_agent_name});
                } catch (err) { p.error = err.message; }
                finally { p.busy = false; redraw(app); }
            };
            button.addEventListener('keydown', ev => {
                const keys = ['ArrowLeft','ArrowRight','Home','End'];
                if (!keys.includes(ev.key)) return;
                ev.preventDefault(); ev.stopPropagation();
                const buttons = [...strip.querySelectorAll('button')], index = buttons.indexOf(button);
                const next = ev.key === 'Home' ? 0 : ev.key === 'End' ? buttons.length-1 : (index + (ev.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
                buttons.forEach((b,i) => b.tabIndex = i === next ? 0 : -1);
                p.focused = buttons[next].dataset.variant; buttons[next].focus({preventScroll:true}); buttons[next].scrollIntoView({block:'nearest',inline:'nearest',behavior:'smooth'});
            });
            strip.append(button);
        }
        for (const type of ['click','pointerdown']) panel.addEventListener(type, e => e.stopPropagation());
        panel.addEventListener('keydown', ev => { if (ev.key === 'Escape') { ev.stopPropagation(); closePicker(app); } });
        panel.querySelector('.mini-agent-close').onclick = () => closePicker(app);
        panel.querySelector('.mini-agent-prev').onclick = () => strip.scrollBy({left:-160,behavior:'smooth'});
        panel.querySelector('.mini-agent-next').onclick = () => strip.scrollBy({left:160,behavior:'smooth'});
        strip.addEventListener('wheel', ev => {
            if (Math.abs(ev.deltaX) >= Math.abs(ev.deltaY) || ev.ctrlKey) return;
            const d = ev.deltaY * (ev.deltaMode === 1 ? 20 : ev.deltaMode === 2 ? strip.clientWidth : 1);
            if ((d > 0 && strip.scrollLeft + strip.clientWidth < strip.scrollWidth-1) || (d < 0 && strip.scrollLeft > 0)) { ev.preventDefault(); strip.scrollLeft += d; }
        }, {passive:false});
        panel.querySelector('.mini-agent-picker__status').textContent = p.error || 'Выбор сохраняется для этого чата';
        row.append(panel); strip.scrollLeft = p.scroll || 0;
        if (!p.busy && (p.first || p.focused)) {
            const button = [...strip.children].find(b => b.dataset.variant === (p.focused || selected));
            button?.focus({preventScroll:true}); button?.scrollIntoView({block:'nearest',inline:'nearest'});
            if (document.activeElement === button) {
                p.focused = button.dataset.variant;
                p.first = false; p.restoreFocus = false;
            }
        }
    }
    global.ChatMiniAgents = Object.freeze({catalog, name, variant, randomIdentity, preview, paint, beforeRender, hydrate, edit, choose});
})(window);
