/* office-edit.js — режим правки DOCX / XLSX / PPTX в правой панели превью (#text-preview-panel).
 *
 * Грузится лениво из office-preview.js после первой отрисовки офисного файла (CSS подтягивает сам).
 * Кнопка «Править» в шапке панели включает режим:
 *   DOCX — текст абзацев правится прямо на странице;
 *   XLSX — клик по ячейке: значение или формула (=…), Enter — сохранить, Esc — отменить, Tab — дальше;
 *   PPTX — блоки слайда перетаскиваются мышью/пальцем или стрелками (Shift — шаг 10 px);
 *   везде — «Комментарий» (или Alt+клик): номерная метка в любом месте документа + текст для агента.
 * Правки копятся в sessionStorage (по чату и файлу, с хешем версии файла). «Отправить агенту» собирает
 * текстовый промпт и JSON office_edit_request (как document_edit_request в doc-edit.js и
 * image/video_edit_request в media-pro.js) и отправляет его через app.sendMessage.
 * Длинный JSON json_pack.py на gateway превращает во вложение office_edit_request.json.
 */
(function () {
    'use strict';
    if (window.OfficeEdit) return;

    const STORE_KEY = 'officeedit:v1';
    const TYPES = new Set(['docx', 'xlsx', 'pptx']);
    const FMT = { docx: 'Word', xlsx: 'Excel', pptx: 'PowerPoint' };
    const EMU_CM = 360000;
    const IC = {
        pen: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" aria-hidden="true"><path d="M10.6 2.6l2.8 2.8M2.5 13.5l.6-3.1 7.9-7.9a1.4 1.4 0 012 0l.5.5a1.4 1.4 0 010 2l-7.9 7.9-3.1.6z" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        check: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        send: '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true"><path d="M8 13V3M3.5 7.5L8 3l4.5 4.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        undo: '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true"><path d="M3 6.5h6.5a3.5 3.5 0 010 7H6M3 6.5L6 3.5M3 6.5l3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        pin: '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true"><path d="M3 3.5h10a1 1 0 011 1v6a1 1 0 01-1 1H7l-3 2.5v-2.5H3a1 1 0 01-1-1v-6a1 1 0 011-1z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
        x: '<svg viewBox="0 0 14 14" width="12" height="12" fill="none" aria-hidden="true"><path d="M3.5 3.5l7 7M10.5 3.5l-7 7" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    };

    const $ = (id) => document.getElementById(id);
    const app = () => window.__catchpmApp || null;
    const OP = () => window.OfficePreview || null;
    const toast = (t) => { const a = app(); if (a && typeof a.showToast === 'function') a.showToast(t); else console.info('[office-edit]', t); };
    const plural = (n, one, few, many) => {
        const m10 = n % 10, m100 = n % 100;
        if (m10 === 1 && m100 !== 11) return one;
        if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
        return many;
    };
    const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const clip = (s, n = 300) => { s = String(s ?? ''); return s.length > n ? s.slice(0, n) + '…' : s; };
    const cm = (emu) => (Math.round(emu / EMU_CM * 100) / 100).toString().replace('.', ',');

    function parseUrl(url) {
        const m = String(url || '').match(/\/api\/chats\/([^/]+)\/(?:image|files)\/([^/?#]+)\/([^/?#]+)/);
        if (!m) return null;
        const dec = (x) => { try { return decodeURIComponent(x); } catch (_) { return x; } };
        return { chat: dec(m[1]), message_id: dec(m[2]), name: dec(m[3]) };
    }
    function chatId() { const a = app(); return (a && a.currentChat != null) ? String(a.currentChat) : ''; }
    function gatewayName() { return (document.body && document.body.dataset.gateway) === 'sigma' ? 'Sigma' : 'CatchPM'; }
    function supportsPlain() {
        const d = document.createElement('div');
        try { d.contentEditable = 'plaintext-only'; } catch (_) { return false; }
        return d.contentEditable === 'plaintext-only';
    }
    const CE = supportsPlain() ? 'plaintext-only' : 'true';

    // CSS режима — тоже лениво, вместе со скриптом
    (function css() {
        if (document.querySelector('link[data-oe-css]')) return;
        const src = document.currentScript && document.currentScript.src;
        const v = src && new URL(src, location.href).search;
        const l = document.createElement('link');
        l.rel = 'stylesheet'; l.href = '/static/css/office-edit.css' + (v || ''); l.dataset.oeCss = '1';
        document.head.appendChild(l);
    })();

    /* ── Хранилище ────────────────────────────────────────────── */
    // DOCS[key] = { chat, name, message_id, url, format, hash,
    //               edits: {k: {...}}  — docx: p<N>, xlsx: <лист>!<A1>, pptx: s<N>:<shape_id|#i>
    //               comments: [{id, anchor, pos, text}] }
    let DOCS = {}, NOTE = {};
    try { const raw = JSON.parse(sessionStorage.getItem(STORE_KEY) || '{}'); DOCS = raw.docs || {}; NOTE = raw.note || {}; } catch (_) {}
    function save() { try { sessionStorage.setItem(STORE_KEY, JSON.stringify({ docs: DOCS, note: NOTE })); } catch (_) {} syncDlBtn(); }
    const liveComments = (d) => (d.comments || []).filter((c) => (c.text || '').trim());
    const docCount = (d) => Object.keys(d.edits || {}).length + liveComments(d).length;
    const chatDocs = (chat) => Object.values(DOCS).filter((d) => d.chat === chat && docCount(d) > 0);

    /* ── Состояние ────────────────────────────────────────────── */
    const S = { on: false, key: '', doc: null, file: null, st: null, kind: '', pin: false, card: null, cardFor: null, drag: null };
    const ORIG = new WeakMap();     // абзац docx → исходный текст (DOM живёт, пока файл открыт)
    let btn = null, bar = null;

    function editable(f) {
        if (!f || !TYPES.has(f.type) || f.isLocal || !f.loaded) return false;
        const st = OP()?.state();
        return !!(st && st.kind === f.type && (f.url || f.dlUrl));
    }
    function keyFor(f) {
        const m = parseUrl(f.url || f.dlUrl) || {};
        return [m.chat || chatId(), m.message_id || '', f.name].join('::');
    }

    function ensureHeaderBtn() {
        if (btn && btn.isConnected) return btn;
        const head = document.querySelector('#text-preview-panel .text-preview-header');
        if (!head) return null;
        btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'text-preview-oedit';
        btn.className = 'glass-mode-btn tp-edit-btn';
        btn.hidden = true;
        btn.setAttribute('aria-pressed', 'false');
        btn.innerHTML = `<span class="tp-edit-btn__ic">${IC.pen}</span><span class="tp-edit-btn__lbl">Править</span><b class="tp-edit-btn__n" hidden></b>`;
        head.insertBefore(btn, $('text-preview-dl') || $('text-preview-close'));
        btn.addEventListener('click', (e) => { e.preventDefault(); toggle(); });
        return btn;
    }
    function syncBtn() {
        const b = ensureHeaderBtn();
        if (!b) return;
        const f = window.FileTiles?.currentFile?.();
        b.hidden = !editable(f);
        b.classList.toggle('is-active', S.on);
        b.setAttribute('aria-pressed', S.on ? 'true' : 'false');
        const t = S.on ? 'Выйти из режима правки' : 'Править: изменить документ и оставить комментарии для агента';
        b.title = t; b.setAttribute('aria-label', t);
        b.querySelector('.tp-edit-btn__lbl').textContent = S.on ? 'Готово' : 'Править';
        const ic = b.querySelector('.tp-edit-btn__ic');
        if (ic.dataset.on !== String(S.on)) { ic.innerHTML = S.on ? IC.check : IC.pen; ic.dataset.on = String(S.on); }
        const n = chatDocs(chatId()).reduce((s, d) => s + docCount(d), 0);
        const badge = b.querySelector('.tp-edit-btn__n');
        badge.hidden = !n || S.on;
        badge.textContent = String(n);
        syncDlBtn();
    }

    function toggle(force) {
        const next = typeof force === 'boolean' ? force : !S.on;
        if (next === S.on) return;
        if (next) enter(); else leave();
    }

    function enter() {
        const f = window.FileTiles?.currentFile?.();
        if (!editable(f)) return;
        const st = OP().state();
        const m = parseUrl(f.url || f.dlUrl) || {};
        const key = keyFor(f);
        let d = DOCS[key];
        if (!d || d.hash !== st.hash) {
            d = DOCS[key] = { chat: m.chat || chatId(), name: f.name, message_id: m.message_id || null,
                url: f.url || f.dlUrl, format: f.type, hash: st.hash, edits: {}, comments: [] };
        }
        Object.assign(S, { on: true, key, doc: d, file: f, st, kind: f.type, pin: false });
        $('text-preview-panel').classList.add('text-preview-panel--editing', 'text-preview-panel--oedit');
        st.root.classList.add('is-oe', `is-oe--${f.type}`);
        decorate();
        ensureBar();
        syncBar();
        syncBtn();
    }

    function leave() {
        if (!S.on) return;
        flushFocused();
        closeCard();
        undecorate();
        const panel = $('text-preview-panel');
        if (panel) panel.classList.remove('text-preview-panel--editing', 'text-preview-panel--oedit');
        if (S.st && S.st.root) S.st.root.classList.remove('is-oe', 'is-oe--docx', 'is-oe--xlsx', 'is-oe--pptx', 'is-pin');
        if (bar) bar.hidden = true;
        const wrap = document.querySelector('#text-preview-panel .text-preview-wrap');
        if (wrap) {
            wrap.style.removeProperty('--oe-tabs-bot');
            wrap.style.removeProperty('--de-bar-pad');
            wrap.style.removeProperty('--de-zoom-bot');
        }
        Object.assign(S, { on: false, key: '', doc: null, file: null, st: null, kind: '', pin: false, drag: null });
        save();
        syncBtn();
    }

    function flushFocused() {
        const a = document.activeElement;
        if (!a || !S.on || !a.classList) return;
        if (a.classList.contains('oe-p')) commitPara(a);
        else if (a.classList.contains('oe-cell-ed')) finishCell(a, true);
    }

    function decorate() {
        if (S.kind === 'docx') decorateDocx();
        else if (S.kind === 'xlsx') decorateSheet();
        else if (S.kind === 'pptx') decoratePptx();
        renderPins();
    }
    function undecorate() {
        const root = S.st && S.st.root;
        if (!root) return;
        root.querySelectorAll('.oe-p').forEach((p) => { p.removeAttribute('contenteditable'); p.classList.remove('oe-p'); });
        root.querySelectorAll('td.oe-cell-ed').forEach((td) => finishCell(td, true));
        root.querySelectorAll('td.oe-cell').forEach((td) => td.classList.remove('oe-cell'));
        root.querySelectorAll('.oe-layer, .oe-pin').forEach((el) => el.remove());
        root.querySelectorAll('td[data-oe-pin]').forEach((td) => { td.removeAttribute('data-oe-pin'); td.removeAttribute('data-oe-cid'); });
    }

    /* ── DOCX: абзацы ─────────────────────────────────────────── */
    function docxParas() {
        const root = S.st.root;
        let ps = [...root.querySelectorAll('section.docx > article p')];
        if (!ps.length) ps = [...root.querySelectorAll('section.docx p')].filter((p) => !p.closest('header, footer'));
        return ps;
    }
    function paraCtx(p) {
        const td = p.closest('td');
        if (!td) return null;
        let top = td.closest('table');
        while (top.parentElement && top.parentElement.closest('table')) top = top.parentElement.closest('table');
        const tables = [...S.st.root.querySelectorAll('section.docx table')].filter((t) => !(t.parentElement && t.parentElement.closest('table')));
        const tr = td.parentElement;
        return { table: tables.indexOf(top) + 1, row: [...tr.parentElement.children].indexOf(tr) + 1, col: [...tr.children].indexOf(td) + 1 };
    }
    function decorateDocx() {
        const d = S.doc;
        docxParas().forEach((p, i) => {
            if (!ORIG.has(p)) ORIG.set(p, p.textContent);
            p.dataset.oeP = String(i + 1);
            const e = d.edits[`p${i + 1}`];
            if (e && p.textContent !== e.after) p.textContent = e.after;
            p.classList.add('oe-p');
            p.classList.toggle('is-chg', !!e);
            p.setAttribute('contenteditable', CE);
            p.spellcheck = false;
        });
    }
    function commitPara(p) {
        if (!S.on || !S.doc) return;
        const n = Number(p.dataset.oeP);
        const k = `p${n}`, o = ORIG.get(p) ?? '', v = p.textContent.replace(/\u00a0/g, ' ');
        if (v === o.replace(/\u00a0/g, ' ')) delete S.doc.edits[k];
        else {
            const e = { op: 'replace_text', paragraph: n, before: o, after: v };
            const ctx = paraCtx(p);
            if (ctx) e.table = ctx;
            const sec = p.closest('section.docx');
            if (sec) e.page = [...S.st.root.querySelectorAll('section.docx')].indexOf(sec) + 1;
            S.doc.edits[k] = e;
        }
        p.classList.toggle('is-chg', !!S.doc.edits[k]);
        save(); syncBar();
    }

    /* ── XLSX: ячейки ─────────────────────────────────────────── */
    const sheetName = () => (S.st.sheets || [])[S.st.sheet] || `Лист ${S.st.sheet + 1}`;
    function decorateSheet() {
        if (!S.on || S.kind !== 'xlsx') return;
        const sh = sheetName();
        S.st.root.querySelectorAll('td[data-a]').forEach((td) => {
            const e = S.doc.edits[`${sh}!${td.dataset.a}`];
            if (e) { td.textContent = e.after; td.classList.add('is-chg'); markCell(td, e.after); }
            td.classList.add('oe-cell');
        });
        renderPins();
    }
    function startCell(td) {
        if (td.classList.contains('oe-cell-ed')) return;
        S.st.root.querySelectorAll('td.oe-cell-ed').forEach((x) => finishCell(x, true));
        const k = `${sheetName()}!${td.dataset.a}`;
        const e = S.doc.edits[k];
        td._oe = { k, shown: td.textContent, before: e ? e.before : td.textContent, f: e ? (e.before_formula || '').replace(/^=/, '') : td.dataset.f };
        if (!e && td.dataset.f) td.textContent = '=' + td.dataset.f;
        td.classList.add('oe-cell-ed');
        td.setAttribute('contenteditable', CE);
        td.spellcheck = false;
        td.focus();
        const r = document.createRange(); r.selectNodeContents(td);
        const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    }
    function finishCell(td, commit) {
        const o = td._oe;
        td.removeAttribute('contenteditable');
        td.classList.remove('oe-cell-ed');
        if (!o) return;
        td._oe = null;
        if (!commit) { td.textContent = o.shown; return; }
        const v = td.textContent.replace(/\u00a0/g, ' ').trim();
        const same = v === o.before || (o.f && v === '=' + o.f);
        const i = o.k.lastIndexOf('!');
        if (same) {
            delete S.doc.edits[o.k];
            td.textContent = o.before;
            td.classList.remove('is-chg');
        } else {
            const e = { op: 'set_cell', sheet: o.k.slice(0, i), cell: o.k.slice(i + 1), before: o.before, after: v };
            if (o.f) e.before_formula = '=' + o.f;
            if (v.startsWith('=')) e.formula = true;
            S.doc.edits[o.k] = e;
            td.textContent = v;
            td.classList.add('is-chg');
            markCell(td, v);
        }
        save(); syncBar();
    }
    // Новое значение: число — вправо, формула — моноширинно (пересчитать её в браузере нечем)
    function markCell(td, v) {
        td.classList.toggle('is-f', v.startsWith('='));
        td.classList.toggle('is-num', !v.startsWith('=') && /^[-+]?[\d\s\u00a0]*[.,]?\d+%?$/.test(v));
    }
    function moveCell(td, dr, dc) {
        const X = window.XLSX;
        if (!X) return null;
        const p = X.utils.decode_cell(td.dataset.a);
        const nb = X.utils.encode_cell({ r: Math.max(0, p.r + dr), c: Math.max(0, p.c + dc) });
        return S.st.root.querySelector(`td[data-a="${nb}"]`);
    }

    /* ── PPTX: блоки ──────────────────────────────────────────── */
    // Геометрия слайда: k — px внутреннего слайда на EMU, sc/ox/oy — вписывание (letterbox) в figure.
    function slideGeo(fig) {
        const P = S.st.pptx;
        const sl = fig.querySelector('.slide') || fig.firstElementChild;
        const iw = (sl && parseFloat(sl.style.width)) || P.W;
        const tm = sl && /scale\(([\d.]+)/.exec(sl.style.transform || '');
        const sc = tm ? Number(tm[1]) : P.W / iw;
        return { sl, k: iw / P.cx, sc, ox: (sl && parseFloat(sl.style.left)) || 0, oy: (sl && parseFloat(sl.style.top)) || 0 };
    }
    const shapeKey = (si, sh, j) => `s${si + 1}:${sh.id != null ? sh.id : '#' + j}`;
    function decoratePptx() {
        const P = S.st.pptx;
        if (!P) return;
        [...S.st.root.querySelectorAll('.tpo-slide')].forEach((fig, si) => {
            const g = slideGeo(fig);
            const layer = document.createElement('div');
            layer.className = 'oe-layer';
            layer.dataset.slide = String(si);
            fig.appendChild(layer);
            const kids = g.sl ? [...g.sl.querySelectorAll('*')].filter((el) => el.style && el.style.left && el.style.width)
                .map((el) => ({ el, x: parseFloat(el.style.left), y: parseFloat(el.style.top), w: parseFloat(el.style.width), h: parseFloat(el.style.height) })) : [];
            (P.shapes[si] || []).forEach((sh, j) => {
                if (!sh.geo || sh.geo.w <= 0 || sh.geo.h <= 0) return;
                if (sh.geo.w >= P.cx * 0.98 && sh.geo.h >= P.cy * 0.98 && !sh.text) return;   // фон на весь слайд
                const ix = sh.geo.x * g.k, iy = sh.geo.y * g.k, iw = sh.geo.w * g.k, ih = sh.geo.h * g.k;
                const near = (a, b) => Math.abs(a - b) < 2.5;
                const match = kids.filter((c) => near(c.x, ix) && near(c.y, iy) && near(c.w, iw) && near(c.h, ih)).map((c) => c.el);
                const h = document.createElement('div');
                h.className = 'oe-shape';
                h.tabIndex = 0;
                h.dataset.k = shapeKey(si, sh, j);
                h.setAttribute('role', 'button');
                const label = sh.name || sh.kind;
                h.setAttribute('aria-label', `Блок «${label}». Перетащите мышью или сдвиньте стрелками`);
                h.title = `${label}${sh.text ? ' — ' + clip(sh.text.replace(/\n/g, ' '), 60) : ''}`;
                Object.assign(h.style, { left: `${g.ox + ix * g.sc}px`, top: `${g.oy + iy * g.sc}px`, width: `${iw * g.sc}px`, height: `${ih * g.sc}px` });
                h.innerHTML = `<button type="button" class="oe-shape__undo" title="Вернуть на место" aria-label="Вернуть на место" tabindex="-1">${IC.undo}</button>`;
                h._oe = { sh, si, g, match, dx: 0, dy: 0 };
                layer.appendChild(h);
                const e = S.doc.edits[h.dataset.k];
                if (e) placeShape(h, e.to.x - e.from.x, e.to.y - e.from.y);
            });
        });
    }
    // dx/dy — сдвиг в EMU от исходной позиции фигуры
    function placeShape(h, dx, dy) {
        const { g, match } = h._oe;
        const on = !!(dx || dy);
        h.style.translate = on ? `${dx * g.k * g.sc}px ${dy * g.k * g.sc}px` : '';
        match.forEach((el) => { el.style.translate = on ? `${dx * g.k}px ${dy * g.k}px` : ''; });
        h.classList.toggle('is-chg', on);
        h._oe.dx = dx; h._oe.dy = dy;
    }
    function commitShape(h) {
        const { sh, si, dx, dy } = h._oe;
        const k = h.dataset.k;
        if (!dx && !dy) delete S.doc.edits[k];
        else {
            const e = { op: 'move', slide: si + 1, shape_id: sh.id, name: sh.name, kind: sh.kind };
            if (sh.ph) { e.placeholder = sh.ph; e.inherited_position = !sh.own; }
            if (sh.text) e.text = clip(sh.text, 160);
            e.from = { x: Math.round(sh.geo.x), y: Math.round(sh.geo.y) };
            e.to = { x: Math.round(sh.geo.x + dx), y: Math.round(sh.geo.y + dy) };
            e.size = { cx: Math.round(sh.geo.w), cy: Math.round(sh.geo.h) };
            S.doc.edits[k] = e;
        }
        save(); syncBar();
    }

    /* ── Комментарии (метки) ──────────────────────────────────── */
    let cid = 0;
    const newId = () => `c${Date.now().toString(36)}${(cid++).toString(36)}`;
    function anchorLabel(a) {
        if (!a) return 'Документ';
        if (a.cell) return `Лист «${a.sheet}», ${a.cell}`;
        if (a.slide) return `Слайд ${a.slide}` + (a.shape ? `, блок «${a.shape.name || a.shape.kind}»` : '');
        if (a.paragraph) return `Абзац ${a.paragraph}` + (a.table ? ` (таблица ${a.table.table}, строка ${a.table.row}, столбец ${a.table.col})` : '');
        if (a.page) return `Страница ${a.page}`;
        return 'Документ';
    }
    // Координаты клика в CSS-пикселях элемента host, учитывая zoom на нём или предке
    function localXY(host, e) {
        const r = host.getBoundingClientRect();
        const z = r.width / (host.offsetWidth || r.width) || 1;
        return { x: Math.round((e.clientX - r.left) / z), y: Math.round((e.clientY - r.top) / z) };
    }
    function addPinAt(e) {
        const root = S.st.root;
        let c = null;
        if (S.kind === 'docx') {
            const sec = e.target.closest('section.docx');
            if (!sec) return null;
            const page = [...root.querySelectorAll('section.docx')].indexOf(sec) + 1;
            const anchor = { page };
            const p = e.target.closest('p.oe-p');
            if (p) {
                anchor.paragraph = Number(p.dataset.oeP);
                anchor.quote = clip(p.textContent, 200);
                const ctx = paraCtx(p);
                if (ctx) anchor.table = ctx;
            }
            c = { id: newId(), anchor, pos: { page, ...localXY(sec, e) }, text: '' };
        } else if (S.kind === 'xlsx') {
            const td = e.target.closest('td[data-a]');
            if (!td) return null;
            const sheet = sheetName();
            const ex = S.doc.comments.find((x) => x.anchor.sheet === sheet && x.anchor.cell === td.dataset.a);
            if (ex) return ex;
            c = { id: newId(), anchor: { sheet, cell: td.dataset.a, value: clip(td.textContent, 200) }, text: '' };
        } else if (S.kind === 'pptx') {
            const fig = e.target.closest('.tpo-slide');
            if (!fig) return null;
            const si = [...root.querySelectorAll('.tpo-slide')].indexOf(fig);
            const xy = localXY(fig, e);
            const g = slideGeo(fig);
            const ex = (xy.x - g.ox) / g.sc / g.k, ey = (xy.y - g.oy) / g.sc / g.k;
            const anchor = { slide: si + 1, x: Math.round(ex), y: Math.round(ey) };
            const hit = (S.st.pptx.shapes[si] || []).filter((s) => s.geo && ex >= s.geo.x && ex <= s.geo.x + s.geo.w && ey >= s.geo.y && ey <= s.geo.y + s.geo.h).pop();
            if (hit) {
                anchor.shape = { id: hit.id, name: hit.name, kind: hit.kind };
                if (hit.text) anchor.shape.text = clip(hit.text, 160);
            }
            c = { id: newId(), anchor, pos: { slide: si, ...xy }, text: '' };
        }
        if (!c) return null;
        S.doc.comments.push(c);
        save();
        renderPins();
        return c;
    }
    function renderPins() {
        if (!S.on) return;
        const root = S.st.root;
        root.querySelectorAll('.oe-pin').forEach((el) => el.remove());
        root.querySelectorAll('td[data-oe-pin]').forEach((td) => { td.removeAttribute('data-oe-pin'); td.removeAttribute('data-oe-cid'); });
        S.doc.comments.forEach((c, i) => {
            const n = String(i + 1);
            if (S.kind === 'xlsx') {
                if (c.anchor.sheet !== sheetName()) return;
                const td = root.querySelector(`td[data-a="${c.anchor.cell}"]`);
                if (td) { td.dataset.oePin = n; td.dataset.oeCid = c.id; }
                return;
            }
            const host = S.kind === 'docx' ? root.querySelectorAll('section.docx')[c.pos.page - 1]
                : root.querySelectorAll('.tpo-slide')[c.pos.slide];
            if (!host) return;
            const pin = document.createElement('button');
            pin.type = 'button';
            pin.className = 'oe-pin' + (c.text.trim() ? '' : ' is-empty');
            pin.dataset.cid = c.id;
            pin.textContent = n;
            pin.title = c.text.trim() ? clip(c.text, 120) : 'Комментарий';
            pin.style.left = `${c.pos.x}px`; pin.style.top = `${c.pos.y}px`;
            host.appendChild(pin);
        });
        if (S.card) placeCard();
    }
    function pinEl(c) {
        const root = S.st && S.st.root;
        if (!root) return null;
        return root.querySelector(`.oe-pin[data-cid="${c.id}"]`) || root.querySelector(`td[data-oe-cid="${c.id}"]`);
    }
    function grow(ta) { ta.style.height = 'auto'; ta.style.height = `${Math.min(200, ta.scrollHeight)}px`; }
    function openCard(c) {
        closeCard(c);
        const root = S.st.root;
        const card = document.createElement('div');
        card.className = 'oe-card';
        const i = S.doc.comments.indexOf(c) + 1;
        const q = c.anchor.quote || c.anchor.value || (c.anchor.shape && c.anchor.shape.text) || '';
        card.innerHTML = `<div class="oe-card__h"><b class="oe-card__n">${i}</b><span class="oe-card__a">${esc(anchorLabel(c.anchor))}</span>`
            + `<button type="button" class="oe-card__x" title="Удалить комментарий" aria-label="Удалить комментарий">${IC.x}</button></div>`
            + (q ? `<div class="oe-card__q">${esc(clip(q.replace(/\n/g, ' '), 140))}</div>` : '')
            + '<textarea class="oe-card__ta" rows="2" placeholder="Что поправить здесь?"></textarea>';
        root.appendChild(card);
        const ta = card.querySelector('.oe-card__ta');
        ta.value = c.text;
        ta.addEventListener('input', () => {
            c.text = ta.value; grow(ta); save(); syncBar();
            const p = pinEl(c);
            if (p && p.classList.contains('oe-pin')) { p.classList.toggle('is-empty', !c.text.trim()); p.title = clip(c.text, 120); }
        });
        card.querySelector('.oe-card__x').addEventListener('click', () => removeComment(c));
        S.card = card; S.cardFor = c;
        root.querySelectorAll('.is-on[data-cid], td.is-pin-on').forEach((p) => p.classList.remove('is-on', 'is-pin-on'));
        const pe = pinEl(c);
        if (pe) pe.classList.add(pe.tagName === 'TD' ? 'is-pin-on' : 'is-on');
        placeCard();
        grow(ta);
        ta.focus({ preventScroll: true });
    }
    function placeCard() {
        const card = S.card, c = S.cardFor;
        if (!card || !c) return;
        const p = pinEl(c);
        if (!p) { card.style.visibility = 'hidden'; return; }
        const rr = S.st.root.getBoundingClientRect(), pr = p.getBoundingClientRect();
        const cw = card.offsetWidth, chh = card.offsetHeight;
        let x = pr.right - rr.left + 8, y = pr.top - rr.top - 4;
        if (x + cw > rr.width - 8) x = pr.left - rr.left - cw - 8;
        if (x < 8) { x = Math.max(8, Math.min(rr.width - cw - 8, pr.left - rr.left + pr.width / 2 - cw / 2)); y = pr.bottom - rr.top + 8; }
        y = Math.max(8, Math.min(y, rr.height - chh - 8));
        card.style.visibility = (pr.bottom > rr.top && pr.top < rr.bottom) ? '' : 'hidden';
        card.style.left = `${Math.round(x)}px`; card.style.top = `${Math.round(y)}px`;
    }
    function closeCard(except) {
        const c = S.cardFor;
        if (S.card) S.card.remove();
        S.card = null; S.cardFor = null;
        if (S.st && S.st.root) S.st.root.querySelectorAll('.is-on[data-cid], td.is-pin-on').forEach((p) => p.classList.remove('is-on', 'is-pin-on'));
        if (c && c !== except && S.doc && !c.text.trim()) removeComment(c);
    }
    function removeComment(c) {
        if (!S.doc) return;
        S.doc.comments = S.doc.comments.filter((x) => x !== c);
        if (S.cardFor === c) { if (S.card) S.card.remove(); S.card = null; S.cardFor = null; }
        save(); renderPins(); syncBar();
    }
    function setPin(on) {
        S.pin = !!on;
        if (S.st && S.st.root) S.st.root.classList.toggle('is-pin', S.pin);
        const b = bar && bar.querySelector('.oe-pinbtn');
        if (b) { b.classList.toggle('is-on', S.pin); b.setAttribute('aria-pressed', S.pin ? 'true' : 'false'); }
    }

    /* ── Нижняя панель ────────────────────────────────────────── */
    const TOUCH = window.matchMedia && window.matchMedia('(hover: none)').matches;
    const HINT = TOUCH ? {
        docx: 'Нажмите на абзац и правьте текст. «Комментарий» — заметка к месту.',
        xlsx: 'Нажмите на ячейку: значение или формула (=…). «Комментарий» — заметка к ячейке.',
        pptx: 'Перетаскивайте блоки пальцем. «Комментарий» — заметка к месту.',
    } : {
        docx: 'Щёлкните в абзац и правьте текст. «Комментарий» или Alt+клик — заметка к месту.',
        xlsx: 'Клик по ячейке — новое значение или формула (=…). Enter — сохранить, Esc — отменить.',
        pptx: 'Перетаскивайте блоки мышью, стрелки сдвигают выбранный блок. «Комментарий» — заметка к месту.',
    };
    function ensureBar() {
        if (bar && bar.isConnected) { bar.hidden = false; return bar; }
        const wrap = document.querySelector('#text-preview-panel .text-preview-wrap');
        if (!wrap) return null;
        bar = document.createElement('div');
        bar.className = 'de-bar oe-bar';
        bar.innerHTML =
            '<div class="oe-bar__hint"></div>' +
            '<div class="de-bar__row">' +
            `<button type="button" class="oe-pinbtn" aria-pressed="false" title="Комментарий: щёлкните в нужное место документа">${IC.pin}<span>Комментарий</span></button>` +
            '<span class="de-bar__sum"></span>' +
            `<button type="button" class="de-bar__reset" title="Сбросить правки этого файла">${IC.undo}<span>Сбросить</span></button>` +
            '</div>' +
            '<div class="de-bar__compose">' +
            '<textarea class="de-bar__note" rows="1" placeholder="Общий комментарий к правкам (необязательно)"></textarea>' +
            `<button type="button" class="de-bar__send" title="Отправить правки агенту (Ctrl+Enter)" aria-label="Отправить правки агенту">${IC.send}</button>` +
            '</div>' +
            `<button type="button" class="de-bar__fold" aria-expanded="true" title="Свернуть панель" aria-label="Свернуть панель">${FOLD_IC}</button>`;
        wrap.appendChild(bar);
        const note = bar.querySelector('.de-bar__note');
        note.addEventListener('input', () => { NOTE[chatId()] = note.value; grow(note); save(); syncBar(); });
        bar.querySelector('.oe-pinbtn').addEventListener('click', () => setPin(!S.pin));
        bar.querySelector('.de-bar__reset').addEventListener('click', resetDoc);
        bar.querySelector('.de-bar__send').addEventListener('click', send);
        bindFold();
        return bar;
    }
    // Счётчик по открытому файлу + сколько файлов чата ещё ждут отправки (уходят одним сообщением)
    function summary(docs) {
        const cur = S.doc && docCount(S.doc) ? [S.doc] : [];
        const parts = countParts(cur);
        const other = docs.filter((d) => d !== S.doc).length;
        if (other) parts.push(`ещё${NB}${other}${NB}${plural(other, 'файл', 'файла', 'файлов')} с${NB}правками`);
        return parts;
    }
    const NB = '\u00a0';
    function countParts(docs) {
        let t = 0, c = 0, m = 0, x = 0;
        docs.forEach((d) => {
            Object.values(d.edits).forEach((e) => { if (e.op === 'move') m++; else if (e.op === 'set_cell') x++; else t++; });
            c += liveComments(d).length;
        });
        const parts = [];
        if (t) parts.push(`${t}${NB}${plural(t, 'абзац', 'абзаца', 'абзацев')}`);
        if (x) parts.push(`${x}${NB}${plural(x, 'ячейка', 'ячейки', 'ячеек')}`);
        if (m) parts.push(`${m}${NB}${plural(m, 'перемещение', 'перемещения', 'перемещений')}`);
        if (c) parts.push(`${c}${NB}${plural(c, 'комментарий', 'комментария', 'комментариев')}`);
        return parts;
    }
    /* Сворачивание нижней панели в узкую полоску; состояние общее для текстов и офисных файлов */
    const FOLD_KEY = 'deBarFolded';
    const FOLD_IC = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
    function isFolded() { try { return localStorage.getItem(FOLD_KEY) === '1'; } catch (_) { return false; } }
    function applyFold(folded) {
        if (!bar) return;
        bar.classList.toggle('is-collapsed', folded);
        const b = bar.querySelector('.de-bar__fold');
        if (b) {
            const t = folded ? 'Развернуть панель' : 'Свернуть панель';
            b.setAttribute('aria-expanded', String(!folded));
            b.title = t; b.setAttribute('aria-label', t);
        }
        bar.title = folded ? 'Развернуть панель правок' : '';
    }
    function setFold(folded, focus) {
        try { localStorage.setItem(FOLD_KEY, folded ? '1' : '0'); } catch (_) {}
        if (folded) (() => { if (S.pin) setPin(false); })();
        applyFold(folded);
        syncBarMetrics();
        if (focus && !folded) { const n = bar.querySelector('.de-bar__note'); if (n) n.focus(); }
    }
    function bindFold() {
        bar.querySelector('.de-bar__fold').addEventListener('click', (e) => { e.stopPropagation(); const c = bar.classList.contains('is-collapsed'); setFold(!c, c); });
        bar.addEventListener('click', (e) => { if (bar.classList.contains('is-collapsed')) { e.stopPropagation(); setFold(false, true); } });
        applyFold(isFolded());
    }
    function syncBarMetrics() {
        const wrap = bar && bar.parentElement;
        if (!wrap) return;
        const bh = (!bar.hidden && bar.offsetHeight) ? bar.offsetHeight : 0;
        const baseBot = window.innerWidth <= 520 ? 10 : 14;
        const tabs = S.kind === 'xlsx' && S.st && S.st.root ? S.st.root.querySelector('.tpo-tabs') : null;
        const tabsH = tabs ? tabs.offsetHeight : 0;
        const bot = baseBot + tabsH;
        wrap.style.setProperty('--oe-tabs-bot', `${bot}px`);
        wrap.style.setProperty('--de-bar-pad', bh ? `${bh + bot + 24}px` : '0px');
        // Если бар центрирован и достаточно места по бокам — зум остаётся у низа на одной линии с баром;
        // если узко (мобилка или неразвёрнутая панель) — поднимаем зум над баром, чтобы не наехал.
        const overlapX = bh && wrap.clientWidth - bar.offsetWidth < 290;
        wrap.style.setProperty('--de-zoom-bot', overlapX ? `${bh + bot + 10}px` : `${bot}px`);
    }
    function syncBar() {
        if (!bar || !S.on) { syncBtn(); return; }
        bar.hidden = false;
        const chat = chatId();
        const docs = chatDocs(chat);
        const parts = summary(docs);
        bar.querySelector('.oe-bar__hint').textContent = HINT[S.kind] || '';
        bar.querySelector('.de-bar__sum').textContent = parts.length ? parts.join(' · ') : 'Правок пока нет';
        bar.querySelector('.de-bar__reset').disabled = !(S.doc && docCount(S.doc));
        const note = bar.querySelector('.de-bar__note');
        if (document.activeElement !== note) { note.value = NOTE[chat] || ''; grow(note); }
        bar.querySelector('.de-bar__send').disabled = !docs.length;
        setPin(S.pin);
        syncBtn();
        syncBarMetrics();
    }
    function resetDoc() {
        if (!S.doc || !docCount(S.doc)) return;
        if (!window.confirm(`Сбросить все правки в «${S.doc.name}»?`)) return;
        closeCard();
        S.doc.edits = {}; S.doc.comments = [];
        save();
        if (S.kind === 'docx') docxParas().forEach((p) => { if (ORIG.has(p) && p.textContent !== ORIG.get(p)) p.textContent = ORIG.get(p); p.classList.remove('is-chg'); });
        if (S.kind === 'xlsx' && S.st.showSheet) S.st.showSheet(S.st.sheet);
        if (S.kind === 'pptx') S.st.root.querySelectorAll('.oe-shape').forEach((h) => placeShape(h, 0, 0));
        renderPins();
        syncBar();
    }

    /* ── Сборка запроса ───────────────────────────────────────── */
    function quoteBlock(label, text) {
        const lines = clip(text).split('\n');
        const pad = ' '.repeat(label.length + 5);
        return [`   ${label}: «${lines[0]}`].concat(lines.slice(1).map((l) => pad + l)).join('\n') + '»';
    }
    const cellOrder = (a) => { const m = /^([A-Z]+)(\d+)$/.exec(a) || []; let c = 0; for (const ch of m[1] || '') c = c * 26 + ch.charCodeAt(0) - 64; return Number(m[2] || 0) * 100000 + c; };
    function sortedEdits(d) {
        const list = Object.values(d.edits);
        if (d.format === 'docx') return list.sort((a, b) => a.paragraph - b.paragraph);
        if (d.format === 'pptx') return list.sort((a, b) => a.slide - b.slide || a.from.y - b.from.y || a.from.x - b.from.x);
        return list.sort((a, b) => (a.sheet === b.sheet ? cellOrder(a.cell) - cellOrder(b.cell) : 0));
    }
    function moveText(e) {
        const dx = e.to.x - e.from.x, dy = e.to.y - e.from.y, p = [];
        if (dx) p.push(`${dx > 0 ? 'вправо' : 'влево'} на ${cm(Math.abs(dx))} см`);
        if (dy) p.push(`${dy > 0 ? 'вниз' : 'вверх'} на ${cm(Math.abs(dy))} см`);
        return p.join(' и ');
    }
    function buildRequest(chat) {
        const docs = chatDocs(chat);
        const note = (NOTE[chat] || '').trim();
        const L = [], payloadDocs = [];
        L.push(docs.length > 1 ? 'Правки к офисным документам из чата.' : 'Правки к офисному документу из чата.');
        docs.forEach((d) => {
            const edits = sortedEdits(d);
            const comments = liveComments(d).map((c) => ({ anchor: c.anchor, comment: c.text.trim() }));
            payloadDocs.push({ file: { name: d.name, format: d.format, message_id: d.message_id, url: d.url }, edits, comments });
            L.push('', `Файл ${FMT[d.format] || d.format}: ${d.name}` + (d.message_id ? ` (сообщение ${d.message_id})` : ''));
            let i = 0;
            edits.forEach((e) => {
                i++;
                if (e.op === 'replace_text') {
                    const where = `Абзац ${e.paragraph}` + (e.table ? ` (таблица ${e.table.table}, строка ${e.table.row}, столбец ${e.table.col})` : '') + (e.page ? `, стр. ${e.page}` : '');
                    L.push(`${i}. ${where} — ${e.after.trim() ? 'заменить текст' : 'удалить текст абзаца'}`);
                    L.push(quoteBlock('было', e.before));
                    if (e.after.trim()) L.push(quoteBlock('стало', e.after));
                } else if (e.op === 'set_cell') {
                    const what = !e.after ? 'очистить' : e.formula ? 'записать формулу' : 'записать значение';
                    L.push(`${i}. Лист «${e.sheet}», ${e.cell} — ${what}`);
                    L.push(quoteBlock('было', e.before_formula ? `${e.before_formula} (значение ${e.before})` : e.before));
                    if (e.after) L.push(quoteBlock('стало', e.after));
                } else if (e.op === 'move') {
                    L.push(`${i}. Слайд ${e.slide}, блок «${e.name || e.kind}»${e.shape_id != null ? ` (id ${e.shape_id})` : ''} — сдвинуть ${moveText(e)}`);
                    if (e.text) L.push(quoteBlock('текст блока', clip(e.text.replace(/\n/g, ' / '), 120)));
                    L.push(`   новая позиция: x=${e.to.x}, y=${e.to.y} EMU (было x=${e.from.x}, y=${e.from.y})`);
                }
            });
            comments.forEach((c) => {
                i++;
                L.push(`${i}. ${anchorLabel(c.anchor)} — ${c.comment}`);
                const q = c.anchor.quote || c.anchor.value || (c.anchor.shape && c.anchor.shape.text);
                if (q) L.push(quoteBlock(c.anchor.value != null ? 'значение' : 'текст', clip(q.replace(/\n/g, ' / '), 160)));
            });
        });
        if (note) L.push('', `Общий комментарий: ${note}`);
        L.push('', 'Внеси изменения в исходный файл, комментарии выполни. Остальное содержимое и оформление не меняй.');
        L.push('Пришли обновлённые файлы целиком, с теми же именами.');
        L.push('', 'Полная разметка — в JSON (office_edit_request).');
        const payload = {
            kind: 'office_edit_request', version: 1,
            context: { source: gatewayName(), chat_id: chat || null },
            notes: {
                docx: 'paragraph — порядковый номер абзаца (w:p) в теле документа с 1, включая абзацы в ячейках таблиц; before — исходный текст, after — новый; ориентир — before',
                xlsx: 'sheet — имя листа, cell — адрес A1; after с «=» в начале — формула; before_formula — формула, которая была в ячейке',
                pptx: 'slide — номер слайда с 1; shape_id — p:cNvPr/@id фигуры; from/to — a:off в EMU, size — a:ext; inherited_position — позиция шла из макета, a:xfrm нужно добавить в фигуру',
                comments: 'anchor — место комментария: docx paragraph/page, xlsx sheet/cell, pptx slide + x/y в EMU и фигура под меткой',
            },
            units: { length: 'EMU', emu_per_cm: EMU_CM, emu_per_px: 9525 },
            documents: payloadDocs,
            prompt: note,
            output: { same_name: true, full_file: true, keep_formatting: true },
        };
        return { text: L.join('\n'), payload, docs };
    }

    let sending = false;
    async function send() {
        if (sending) return;
        flushFocused();
        const a = app();
        const chat = chatId();
        if (!a || typeof a.sendMessage !== 'function') { toast('Чат недоступен'); return; }
        if (a._runState && a._runState !== 'idle') { toast('Агент ещё отвечает. Дождитесь ответа и отправьте правки.'); return; }
        if (!chat) { toast('Откройте чат, чтобы отправить правки'); return; }
        const req = buildRequest(chat);
        if (!req.docs.length) return;
        const body = req.text + '\n\n```json\n' + JSON.stringify(req.payload, null, 2) + '\n```';
        const b = bar && bar.querySelector('.de-bar__send');
        if (b) b.disabled = true;
        sending = true;
        let ok = true;
        try { await a.sendMessage(body); } catch (e) { ok = false; console.error('[office-edit] send', e); }
        sending = false;
        if (!ok) { toast('Не удалось отправить правки'); syncBar(); return; }
        Object.keys(DOCS).forEach((k) => { if (req.docs.includes(DOCS[k])) delete DOCS[k]; });
        delete NOTE[chat];
        save();
        leave();
        const close = $('text-preview-close');
        if (close) close.click();
    }

    /* ── Скачать: исходный или с правками (#text-preview-dl) ──── */
    // Без правок кнопка качает исходник как обычно (file-tiles.js). С правками — меню из двух пунктов;
    // изменённый файл собирает office-export.js (грузится по первому запросу) прямо из байтов превью.
    let dlMenu = null;
    function dlDoc() {
        const f = window.FileTiles?.currentFile?.();
        if (!editable(f)) return null;
        if (S.on) flushFocused();
        const st = OP().state();
        const d = DOCS[keyFor(f)];
        if (!st || !st.buf || !d || d.hash !== st.hash || !Object.keys(d.edits || {}).length) return null;
        return { f, st, d };
    }
    function splitName(name) {
        const m = /^(.*?)(\.[^.]+)?$/.exec(String(name || 'document'));
        return { base: m[1] || 'document', ext: m[2] || '' };
    }
    function saveBlob(blob, name) {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url; a.download = name; a.rel = 'noopener'; a.hidden = true;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => { try { URL.revokeObjectURL(url); } catch (_) {} }, 60000);
    }
    function closeDlMenu() {
        if (!dlMenu) return;
        dlMenu.remove();
        dlMenu = null;
        const b = $('text-preview-dl');
        if (b) b.setAttribute('aria-expanded', 'false');
    }
    async function downloadEdited(x) {
        const { f, st, d } = x;
        const { base, ext } = splitName(f.name);
        try {
            await OP().lib('export');
            const r = await window.OfficeExport.build(f.type, st.buf, d);
            if (!r.applied) { toast('Правки не удалось перенести в файл, скачайте исходный'); return; }
            saveBlob(r.blob, `${base} (с правками)${ext || '.' + f.type}`);
            if (r.skipped) toast(`В файл не попало ${r.skipped} ${plural(r.skipped, 'правка', 'правки', 'правок')}: не нашлось место в документе`);
        } catch (e) {
            console.error('[office-edit] export', e);
            toast('Не получилось собрать файл с правками');
        }
    }
    function openDlMenu(btnEl, x) {
        closeDlMenu();
        const n = Object.keys(x.d.edits).length;
        const what = { docx: plural(n, 'абзац', 'абзаца', 'абзацев'), xlsx: plural(n, 'ячейка', 'ячейки', 'ячеек'), pptx: plural(n, 'перемещение', 'перемещения', 'перемещений') }[x.f.type];
        const m = document.createElement('div');
        m.className = 'oe-dl';
        m.setAttribute('role', 'menu');
        m.setAttribute('aria-label', 'Какой файл скачать');
        m.innerHTML = `<button type="button" role="menuitem" class="oe-dl__it" data-v="edited"><b>С правками</b><span>${n}\u00a0${what}</span></button>`
            + `<button type="button" role="menuitem" class="oe-dl__it" data-v="orig"><b>Исходный</b><span>как загружен в чат</span></button>`;
        document.body.appendChild(m);
        const r = btnEl.getBoundingClientRect();
        const w = m.offsetWidth;
        m.style.top = `${Math.round(r.bottom + 6)}px`;
        m.style.left = `${Math.round(Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)))}px`;
        m.addEventListener('click', (e) => {
            const it = e.target.closest('.oe-dl__it');
            if (!it) return;
            e.preventDefault();
            closeDlMenu();
            if (it.dataset.v === 'edited') downloadEdited(x);
            else saveBlob(new Blob([x.st.buf], { type: (window.OfficeExport && window.OfficeExport.MIME[x.f.type]) || 'application/octet-stream' }), x.f.name);
        });
        m.addEventListener('keydown', (e) => {
            const its = [...m.querySelectorAll('.oe-dl__it')];
            const i = its.indexOf(document.activeElement);
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); its[(i + (e.key === 'ArrowDown' ? 1 : its.length - 1)) % its.length].focus(); }
        });
        dlMenu = m;
        btnEl.setAttribute('aria-expanded', 'true');
        m.querySelector('.oe-dl__it').focus({ preventScroll: true });
    }
    // window + capture: раньше обработчика file-tiles.js (он висит на document)
    window.addEventListener('click', (e) => {
        const a = e.target && e.target.closest ? e.target.closest('#text-preview-dl') : null;
        if (!a) return;
        const x = dlDoc();
        if (!x) { closeDlMenu(); return; }
        e.preventDefault();
        e.stopPropagation();
        if (dlMenu) closeDlMenu(); else openDlMenu(a, x);
    }, true);
    document.addEventListener('pointerdown', (e) => {
        if (dlMenu && !dlMenu.contains(e.target) && !(e.target.closest && e.target.closest('#text-preview-dl'))) closeDlMenu();
    }, true);
    document.addEventListener('keydown', (e) => {
        if (dlMenu && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); const b = $('text-preview-dl'); closeDlMenu(); if (b) b.focus(); }
    }, true);
    window.addEventListener('resize', closeDlMenu);
    document.addEventListener('filepreview:state', closeDlMenu);
    function syncDlBtn() {
        const b = $('text-preview-dl');
        if (!b) return;
        const f = window.FileTiles?.currentFile?.();
        const st = editable(f) ? OP().state() : null;
        const d = st ? DOCS[keyFor(f)] : null;
        const on = !!(d && d.hash === st.hash && Object.keys(d.edits || {}).length);
        b.classList.toggle('has-oe-edits', on);
        if (on) { b.setAttribute('aria-haspopup', 'menu'); b.title = 'Скачать: с правками или исходный'; b.setAttribute('aria-label', b.title); }
        else if (b.getAttribute('aria-haspopup')) { b.removeAttribute('aria-haspopup'); b.removeAttribute('aria-expanded'); b.title = 'Скачать'; b.setAttribute('aria-label', 'Скачать'); }
    }

    /* ── События ──────────────────────────────────────────────── */
    const inRoot = (t) => !!(S.on && S.st && S.st.root && t && t.closest && S.st.root.contains(t));
    document.addEventListener('filepreview:state', (e) => {
        const ph = e.detail && e.detail.phase;
        if ((ph === 'open' || ph === 'exit') && S.on) leave();
        syncBtn();
    });
    document.addEventListener('officepreview:render', (e) => {
        if (S.on && S.kind === 'xlsx' && e.detail && e.detail.kind === 'xlsx') { closeCard(); decorateSheet(); }
        syncBtn();
    });
    document.addEventListener('officepreview:zoom', () => { if (S.card) placeCard(); });
    document.addEventListener('scroll', (e) => {
        if (S.card && e.target && e.target.classList && e.target.classList.contains('tpo-sc')) placeCard();
    }, true);
    window.addEventListener('resize', () => { if (S.card) placeCard(); syncBarMetrics(); });
    // Когда панель разворачивают/сужают (#text-preview-wide) или меняют ширину ручкой (.tp-grip),
    // ширина wrap меняется анимацией width без window.resize — отслеживаем через ResizeObserver.
    if (typeof ResizeObserver === 'function') {
        const ro = new ResizeObserver(() => {
            if (!S.on) return;
            if (S.card) placeCard();
            syncBarMetrics();
        });
        const p = document.getElementById('text-preview-panel');
        if (p) ro.observe(p);
    }

    document.addEventListener('pointerdown', (e) => {
        if (!S.on) return;
        const t = e.target;
        if (S.card && !S.card.contains(t)) {
            const onPin = t.closest && t.closest('.oe-pin, td[data-oe-cid]');
            if (!onPin) {
                const keep = (S.pin || e.altKey) && inRoot(t);
                closeCard();
                if (!keep) return;
            }
        }
        if (!inRoot(t) || t.closest('.oe-card, .tpo-zoom, .tpo-tabs')) return;
        const pin = t.closest('.oe-pin');
        if (pin) {
            e.preventDefault();
            const c = S.doc.comments.find((x) => x.id === pin.dataset.cid);
            if (c) openCard(c);
            return;
        }
        const pinTd = t.closest('td[data-oe-cid]');
        if (pinTd && !S.pin && !e.altKey && !pinTd.classList.contains('oe-cell-ed')) {
            const r = pinTd.getBoundingClientRect();
            if (e.clientX > r.right - 16 && e.clientY < r.top + 16) {   // уголок-метка ячейки
                e.preventDefault();
                const c = S.doc.comments.find((x) => x.id === pinTd.dataset.oeCid);
                if (c) openCard(c);
                return;
            }
        }
        if (S.pin || e.altKey) {
            e.preventDefault(); e.stopPropagation();
            const c = addPinAt(e);
            if (c) openCard(c);
            return;
        }
        // PPTX: перетаскивание блока
        const h = S.kind === 'pptx' && t.closest('.oe-shape');
        if (h && !t.closest('.oe-shape__undo') && e.button === 0) {
            e.preventDefault();
            S.st.root.querySelectorAll('.oe-shape.is-oe-sel').forEach((x) => { if (x !== h) x.classList.remove('is-oe-sel'); });
            h.classList.add('is-oe-sel');
            h.focus({ preventScroll: true });
            const fig = h.closest('.tpo-slide');
            const vz = fig.getBoundingClientRect().width / (fig.offsetWidth || 1) || 1;
            S.drag = { h, sx: e.clientX, sy: e.clientY, dx0: h._oe.dx, dy0: h._oe.dy, vz, moved: false, id: e.pointerId };
            try { h.setPointerCapture(e.pointerId); } catch (_) {}
        }
    }, true);
    document.addEventListener('pointermove', (e) => {
        const d = S.drag;
        if (!d || e.pointerId !== d.id) return;
        const mx = (e.clientX - d.sx) / d.vz, my = (e.clientY - d.sy) / d.vz;
        if (!d.moved && Math.hypot(mx, my) < 3) return;
        d.moved = true;
        d.h.classList.add('is-drag');
        const g = d.h._oe.g, per = 1 / (g.k * g.sc);   // EMU на px figure
        placeShape(d.h, Math.round(d.dx0 + mx * per), Math.round(d.dy0 + my * per));
    });
    const endDrag = (e) => {
        const d = S.drag;
        if (!d || (e && e.pointerId !== d.id)) return;
        S.drag = null;
        d.h.classList.remove('is-drag');
        if (d.moved) commitShape(d.h);
    };
    document.addEventListener('pointerup', endDrag);
    document.addEventListener('pointercancel', endDrag);

    document.addEventListener('click', (e) => {
        if (!S.on) return;
        const t = e.target;
        const u = t.closest && t.closest('.oe-shape__undo');
        if (u && inRoot(u)) { e.preventDefault(); const h = u.closest('.oe-shape'); placeShape(h, 0, 0); commitShape(h); return; }
        if (S.kind === 'xlsx' && !S.pin && !e.altKey && inRoot(t) && !t.closest('.oe-card')) {
            const td = t.closest('td[data-a]');
            if (td) startCell(td);
        }
    });
    document.addEventListener('input', (e) => {
        const t = e.target;
        if (S.on && t && t.classList && t.classList.contains('oe-p')) commitPara(t);
    });
    document.addEventListener('focusout', (e) => {
        const t = e.target;
        if (!S.on || !t || !t.classList) return;
        if (t.classList.contains('oe-p')) commitPara(t);
        else if (t.classList.contains('oe-cell-ed')) finishCell(t, true);
        else if (t.classList.contains('oe-shape')) t.classList.remove('is-oe-sel');
    });
    document.addEventListener('paste', (e) => {
        if (!S.on || CE === 'plaintext-only') return;
        const t = e.target && e.target.closest ? e.target.closest('.oe-p, td.oe-cell-ed') : null;
        if (!t) return;
        e.preventDefault();
        document.execCommand('insertText', false, (e.clipboardData && e.clipboardData.getData('text/plain')) || '');
    });
    document.addEventListener('keydown', (e) => {
        if (!S.on) return;
        const t = e.target;
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && t && t.closest && t.closest('#text-preview-panel')) {
            e.preventDefault(); e.stopPropagation(); send(); return;
        }
        if (!t || !t.classList) return;
        if (t.classList.contains('oe-p')) {
            if (e.key === 'Enter') e.preventDefault();           // абзац остаётся абзацем
            if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); t.blur(); }
            return;
        }
        if (t.classList.contains('oe-cell-ed')) {
            if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finishCell(t, false); return; }
            if (e.key === 'Enter' || e.key === 'Tab') {
                e.preventDefault(); e.stopPropagation();
                finishCell(t, true);
                const nx = e.key === 'Tab' ? moveCell(t, 0, e.shiftKey ? -1 : 1) : moveCell(t, e.shiftKey ? -1 : 1, 0);
                if (nx) startCell(nx);
            }
            return;
        }
        if (t.classList.contains('oe-shape') && /^Arrow/.test(e.key)) {
            e.preventDefault(); e.stopPropagation();
            const g = t._oe.g, step = (e.shiftKey ? 10 : 1) / (g.k * g.sc);
            const dx = t._oe.dx + (e.key === 'ArrowRight' ? step : e.key === 'ArrowLeft' ? -step : 0);
            const dy = t._oe.dy + (e.key === 'ArrowDown' ? step : e.key === 'ArrowUp' ? -step : 0);
            placeShape(t, Math.round(dx), Math.round(dy));
            commitShape(t);
            return;
        }
        if (t.classList.contains('oe-card__ta') && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeCard(); return; }
        if (e.key === 'Escape' && S.pin) { e.preventDefault(); e.stopPropagation(); setPin(false); }
    }, true);

    ensureHeaderBtn();
    syncBtn();

    window.OfficeEdit = { toggle, buildRequest: () => buildRequest(chatId()), get state() { return S; } };
})();
