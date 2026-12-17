/**
 * OfficePreview — превью DOCX / XLSX / PPTX в правой панели (#text-preview-render).
 *
 *   docx(render, buf)  — docx-preview (+ JSZip): страницы A4, вписываются по ширине панели
 *   xlsx(render, buf)  — SheetJS: таблица с заголовками A/B/C и 1/2/3, вкладки листов снизу
 *   pptx(render, buf)  — pptx-to-html (ESM): слайды столбиком, вписываются по ширине
 *   close()            — снять наблюдатели и освободить blob-ссылки
 *   state()            — текущий документ для режима правки (office-edit.js)
 *
 * Зум: кнопки −/100%/+ в углу и Ctrl+колесо (100% — по ширине панели для docx/pptx).
 * События: officepreview:render (отрисован лист xlsx / документ), officepreview:zoom.
 * Режим правки (office-edit.js) тоже грузится лениво, после первой успешной отрисовки.
 *
 * Библиотеки (~0,8 МБ вместе) грузятся только при первом открытии файла своего типа:
 * классические UMD — через <script>, ESM — через import(), как pdf.js в text-preview-view.js.
 * Всё, что приходит из файла в виде HTML-строк, проходит через DOMPurify.
 */
(() => {
    'use strict';
    if (window.OfficePreview) return;

    const V = '/static/js/vendor/office';
    const URLS = {
        jszip: `${V}/jszip.min.js`,
        docx: `${V}/docx-preview.min.js`,
        xlsx: `${V}/xlsx.core.min.js`,
        pptx: `${V}/pptx-to-html.min.mjs`,
        export: '/static/js/office-export.js',
    };
    const XLSX_ROWS = 1000;   // строк на лист в превью
    const XLSX_COLS = 60;     // колонок на лист
    const PAD = 18;           // поля вокруг страниц и слайдов
    const ZMIN = 0.5, ZMAX = 3;
    const EDIT_JS = '/static/js/office-edit.js';

    const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const plural = (n, a, b, c) => (window.TPView?.plural || ((x) => c))(n, a, b, c);

    /* ───────────── Ленивая загрузка ───────────── */
    const scripts = new Map();
    function loadScript(src) {
        if (!scripts.has(src)) {
            scripts.set(src, new Promise((resolve, reject) => {
                const s = document.createElement('script');
                s.src = src; s.async = true;
                s.onload = () => resolve();
                s.onerror = () => { scripts.delete(src); s.remove(); reject(new Error(`не загрузился ${src.split('/').pop()}`)); };
                document.head.appendChild(s);
            }));
        }
        return scripts.get(src);
    }
    let pptxP = null;
    const loaders = {
        // docx-preview ищет JSZip в window, поэтому строго по очереди
        docx: () => (window.docx?.renderAsync ? Promise.resolve() : loadScript(URLS.jszip).then(() => loadScript(URLS.docx))),
        xlsx: () => (window.XLSX?.read ? Promise.resolve() : loadScript(URLS.xlsx)),
        pptx: () => {
            if (!pptxP) pptxP = import(URLS.pptx).catch((err) => { pptxP = null; throw err; });
            return pptxP;
        },
    };

    const sanitize = (html) => {
        const P = window.DOMPurify;
        if (!P) throw new Error('DOMPurify недоступен');
        return P.sanitize(html, { ADD_DATA_URI_TAGS: ['img'], FORBID_TAGS: ['style', 'form', 'input', 'button', 'iframe'] });
    };

    /* ───────────── Общий каркас ───────────── */
    let ST = null;
    function close() {
        const st = ST;
        ST = null;
        if (!st) return;
        st.dead = true;
        [st.ro, ...(st.obs || [])].forEach((o) => { try { o && o.disconnect(); } catch (_) {} });
        try { st.pinch && st.pinch(); } catch (_) {}
        (st.urls || []).forEach((u) => { try { URL.revokeObjectURL(u); } catch (_) {} });
    }
    const emit = (name, detail) => { try { document.dispatchEvent(new CustomEvent(name, { detail })); } catch (_) {} };
    function begin(render, kind, buf) {
        close();
        const st = { dead: false, ro: null, urls: [], kind, uz: 1, apply: null, hash: hashBuf(buf), buf };
        ST = st;
        render.innerHTML = `<div class="tpo tpo--${kind}"><div class="tpo-sc" tabindex="0"></div></div>`;
        st.root = render.firstElementChild;
        st.sc = st.root.querySelector('.tpo-sc');
        zoomUi(st);
        return st;
    }
    // FNV-1a по байтам файла (для больших — с шагом): правки привязываются к версии файла.
    function hashBuf(buf) {
        if (!buf) return '';
        const b = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
        const step = Math.max(1, Math.floor(b.length / 2000000));
        let h = 2166136261 >>> 0;
        for (let i = 0; i < b.length; i += step) { h ^= b[i]; h = Math.imul(h, 16777619) >>> 0; }
        return h.toString(16) + ':' + b.length;
    }

    /* ───────────── Зум ───────────── */
    function zoomUi(st) {
        const z = document.createElement('div');
        z.className = 'tpo-zoom';
        z.innerHTML = '<button type="button" data-z="-" title="Уменьшить (Ctrl+колесо)" aria-label="Уменьшить">'
            + '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.5 8h9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg></button>'
            + '<button type="button" data-z="0" class="tpo-zoom__v" title="Сбросить масштаб">100%</button>'
            + '<button type="button" data-z="+" title="Увеличить (Ctrl+колесо)" aria-label="Увеличить">'
            + '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.5 8h9M8 3.5v9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg></button>';
        st.root.appendChild(z);
        st.zoomEl = z;
        z.addEventListener('click', (e) => {
            const b = e.target.closest('button');
            if (!b) return;
            const k = b.dataset.z;
            setZoom(st, k === '0' ? 1 : st.uz * (k === '+' ? 1.25 : 0.8));
        });
        st.sc.addEventListener('wheel', (e) => {
            if (!(e.ctrlKey || e.metaKey)) return;
            e.preventDefault();
            setZoom(st, st.uz * Math.exp(-Math.max(-60, Math.min(60, e.deltaY)) / 300));
        }, { passive: false });
        // Тач: pinch двумя пальцами и двойной тап (100%), см. preview-pinch.js.
        if (window.PreviewPinch) {
            st.pinch = window.PreviewPinch.attach(st.sc, st.root, {
                get: () => st.uz, set: (v) => setZoom(st, v), reset: () => setZoom(st, 1),
                unit: '.tpo-slide, .tpo-grid, [style*="zoom"]',
            });
        }
    }
    function setZoom(st, z) {
        if (!st || st.dead) return;
        z = Math.min(ZMAX, Math.max(ZMIN, Math.round(z * 100) / 100));
        if (Math.abs(z - 1) < 0.03) z = 1;
        if (z === st.uz) return;
        const sc = st.sc;
        const fy = (sc.scrollTop + sc.clientHeight / 2) / Math.max(1, sc.scrollHeight);
        const fx = (sc.scrollLeft + sc.clientWidth / 2) / Math.max(1, sc.scrollWidth);
        st.uz = z;
        if (st.apply) st.apply();
        sc.scrollTop = fy * sc.scrollHeight - sc.clientHeight / 2;
        sc.scrollLeft = fx * sc.scrollWidth - sc.clientWidth / 2;
        const v = st.zoomEl && st.zoomEl.querySelector('.tpo-zoom__v');
        if (v) v.textContent = `${Math.round(z * 100)}%`;
        st.root.classList.toggle('is-zoomed', z !== 1);
        emit('officepreview:zoom', { kind: st.kind, zoom: z });
    }

    // office-edit.js — после первой отрисовки, тоже лениво
    function loadEdit() {
        const v = document.querySelector('meta[name="app-build-id"]')?.content;
        loadScript(EDIT_JS + (v ? `?v=${encodeURIComponent(v)}` : '')).catch((e) => console.warn('[office-preview]', e.message));
    }
    // Вписать элементы шириной natW по ширине прокрутки: CSS zoom сохраняет поток и скролл.
    function fitWidth(st, items, natW) {
        const run = () => {
            if (st.dead) return;
            const avail = st.sc.clientWidth - PAD * 2;
            if (avail <= 0) return;
            const z = Math.min(1, avail / natW) * st.uz;
            items().forEach((el) => { el.style.zoom = String(z); el.style.setProperty('--oe-z', String(z)); });
        };
        st.apply = run;
        run();
        st.ro = new ResizeObserver(() => requestAnimationFrame(run));
        st.ro.observe(st.sc);
    }
    // Ссылки из документа: только http(s)/mailto и в новой вкладке, якоря внутри документа оставляем.
    function safeLinks(root) {
        root.querySelectorAll('a[href]').forEach((a) => {
            const h = a.getAttribute('href') || '';
            if (h.startsWith('#')) return;
            if (!/^(https?:|mailto:)/i.test(h)) { a.removeAttribute('href'); return; }
            a.target = '_blank'; a.rel = 'noopener noreferrer';
        });
    }

    /* ───────────── DOCX ───────────── */
    async function docx(render, buf) {
        await loaders.docx();
        const st = begin(render, 'docx', buf);
        const styles = document.createElement('div');
        const body = document.createElement('div');
        body.className = 'tpo-doc';
        st.sc.append(styles, body);
        await window.docx.renderAsync(buf, body, styles, {
            className: 'docx', inWrapper: true, breakPages: true, ignoreLastRenderedPageBreak: true,
            experimental: true, useBase64URL: true, renderHeaders: true, renderFooters: true,
            renderFootnotes: true, renderEndnotes: true, renderComments: false, debug: false,
        });
        if (st.dead) return null;
        safeLinks(body);
        const pages = () => [...body.querySelectorAll('section.docx')];
        const natW = Math.max(1, ...pages().map((p) => p.offsetWidth));
        fitWidth(st, pages, natW);
        emit('officepreview:render', { kind: 'docx' });
        loadEdit();
        return { pages: pages().length };
    }

    /* ───────────── XLSX ───────────── */
    function colName(c) { let s = ''; c++; while (c > 0) { const m = (c - 1) % 26; s = String.fromCharCode(65 + m) + s; c = Math.floor((c - 1) / 26); } return s; }
    function sheetHtml(X, ws) {
        if (!ws || !ws['!ref']) return { html: '<div class="tpo-empty">Лист пустой</div>', more: false };
        const rg = X.utils.decode_range(ws['!ref']);
        const r1 = Math.min(rg.e.r, rg.s.r + XLSX_ROWS - 1), c1 = Math.min(rg.e.c, rg.s.c + XLSX_COLS - 1);
        const more = rg.e.r > r1 || rg.e.c > c1;
        const skip = new Set(), span = new Map();
        (ws['!merges'] || []).forEach((m) => {
            if (m.s.r > r1 || m.s.c > c1) return;
            span.set(`${m.s.r}:${m.s.c}`, [Math.min(m.e.r, r1) - m.s.r + 1, Math.min(m.e.c, c1) - m.s.c + 1]);
            for (let r = m.s.r; r <= Math.min(m.e.r, r1); r++) for (let c = m.s.c; c <= Math.min(m.e.c, c1); c++) if (r !== m.s.r || c !== m.s.c) skip.add(`${r}:${c}`);
        });
        const cols = ws['!cols'] || [];
        let h = '<table class="tpo-grid"><colgroup><col class="tpo-rh">';
        for (let c = rg.s.c; c <= c1; c++) {
            const w = cols[c] && (cols[c].wpx || (cols[c].wch ? cols[c].wch * 7 + 10 : 0));
            h += `<col style="width:${Math.round(Math.min(480, Math.max(48, w || 80)))}px">`;
        }
        h += '</colgroup><thead><tr><th class="tpo-corner"></th>';
        for (let c = rg.s.c; c <= c1; c++) h += `<th>${colName(c)}</th>`;
        h += '</tr></thead><tbody>';
        for (let r = rg.s.r; r <= r1; r++) {
            h += `<tr><th>${r + 1}</th>`;
            for (let c = rg.s.c; c <= c1; c++) {
                const k = `${r}:${c}`;
                if (skip.has(k)) continue;
                const cell = ws[X.utils.encode_cell({ r, c })];
                const sp = span.get(k);
                const attr = (sp ? `${sp[0] > 1 ? ` rowspan="${sp[0]}"` : ''}${sp[1] > 1 ? ` colspan="${sp[1]}"` : ''}` : '')
                    + (cell && (cell.t === 'n' || cell.t === 'd') ? ' class="is-num"' : cell && cell.t === 'e' ? ' class="is-err"' : '');
                const v = cell ? (cell.w != null ? cell.w : cell.v) : '';
                const a = X.utils.encode_cell({ r, c });
                h += `<td data-a="${a}"${cell && cell.f ? ` data-f="${esc(cell.f)}"` : ''}${attr}>${esc(v)}</td>`;
            }
            h += '</tr>';
        }
        h += '</tbody></table>';
        return { html: h, more, total: [rg.e.r - rg.s.r + 1, rg.e.c - rg.s.c + 1] };
    }
    async function xlsx(render, buf, opts = {}) {
        await loaders.xlsx();
        const X = window.XLSX;
        const wb = X.read(buf, { type: 'array', sheetRows: XLSX_ROWS + 1, cellDates: true, dense: false });
        const st = begin(render, 'xlsx', buf);
        const names = wb.SheetNames || [];
        st.sheets = names; st.sheet = 0;
        st.apply = () => { const t = st.sc.querySelector('.tpo-grid'); if (t) t.style.zoom = st.uz === 1 ? '' : String(st.uz); };
        const tabs = document.createElement('div');
        tabs.className = 'tpo-tabs';
        tabs.setAttribute('role', 'tablist');
        tabs.innerHTML = names.map((n, i) => `<button type="button" class="tpo-tab" role="tab" data-i="${i}" title="${esc(n)}">${esc(n)}</button>`).join('');
        st.root.appendChild(tabs);
        const show = (i) => {
            if (st.dead) return;
            const out = sheetHtml(X, wb.Sheets[names[i]]);
            st.sc.innerHTML = out.html;
            st.sheet = i;
            st.apply();
            st.sc.scrollTop = 0; st.sc.scrollLeft = 0;
            tabs.querySelectorAll('.tpo-tab').forEach((b, j) => { b.classList.toggle('is-on', j === i); b.setAttribute('aria-selected', j === i ? 'true' : 'false'); });
            tabs.querySelector('.is-on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
            if (opts.onNote) opts.onNote(out.more ? `Показаны первые ${XLSX_ROWS} строк и ${XLSX_COLS} колонок листа. Полный файл можно скачать.` : '');
            emit('officepreview:render', { kind: 'xlsx', sheet: i, name: names[i] });
        };
        st.show = show;
        tabs.addEventListener('click', (e) => {
            const b = e.target.closest('.tpo-tab');
            if (b) show(Number(b.dataset.i));
        });
        // Тень у правого/левого края, пока лист прокручивается по горизонтали
        const edge = () => {
            const sc = st.sc, max = sc.scrollWidth - sc.clientWidth;
            st.root.classList.toggle('is-ovr-r', max > 2 && sc.scrollLeft < max - 2);
            st.root.classList.toggle('is-ovr-l', sc.scrollLeft > 2);
        };
        st.sc.addEventListener('scroll', edge, { passive: true });
        if (window.ResizeObserver) { const ro = new ResizeObserver(edge); ro.observe(st.sc); (st.obs || (st.obs = [])).push(ro); }
        tabs.addEventListener('click', () => requestAnimationFrame(edge));
        show(0);
        requestAnimationFrame(edge);
        loadEdit();
        return { sheets: names.length };
    }

    /* ───────────── PPTX ───────────── */
    // Размер слайда из ppt/presentation.xml (EMU), чтобы не сплющить 4:3 и нестандартные форматы.
    async function slideSize(buf) {
        try {
            if (!window.JSZip) await loadScript(URLS.jszip);
            const zip = await window.JSZip.loadAsync(buf);
            const xml = await zip.file('ppt/presentation.xml')?.async('string');
            const m = xml && /<p:sldSz\b[^>]*\bcx="(\d+)"[^>]*\bcy="(\d+)"/.exec(xml);
            if (m) return [Number(m[1]), Number(m[2])];
        } catch (_) {}
        return [12192000, 6858000];
    }
    // pptx-to-html не наследует размер шрифта плейсхолдеров из макета/мастера (lstStyle, txStyles):
    // текст без явного sz рисуется ~18px вместо 32pt. Перед рендером проставляем sz прямо в a:rPr.
    const NS_A = 'http://schemas.openxmlformats.org/drawingml/2006/main';
    const NS_P = 'http://schemas.openxmlformats.org/presentationml/2006/main';
    const relTarget = async (zip, path, type) => {
        const dir = path.replace(/[^/]+$/, ''), rels = await zip.file(`${dir}_rels/${path.split('/').pop()}.rels`)?.async('string');
        const m = rels && new RegExp(`Target="([^"]+)"[^>]*Type="[^"]*/${type}"|Type="[^"]*/${type}"[^>]*Target="([^"]+)"`).exec(rels);
        if (!m) return null;
        const parts = (dir + (m[1] || m[2])).split('/'), out = [];
        parts.forEach((p) => { if (p === '..') out.pop(); else if (p && p !== '.') out.push(p); });
        return out.join('/');
    };
    const phOf = (sp) => { const ph = sp.getElementsByTagNameNS(NS_P, 'ph')[0]; return ph ? { type: ph.getAttribute('type') || 'body', idx: ph.getAttribute('idx') } : null; };
    const styleKind = (t) => (t === 'title' || t === 'ctrTitle' ? 'title' : ['body', 'obj', 'subTitle'].includes(t) ? 'body' : 'other');
    const lvlSizes = (el) => {   // lstStyle/txStyles → {1: 3200, 2: 2800, …}
        const o = {};
        if (!el) return o;
        for (let i = 1; i <= 9; i++) {
            const l = el.getElementsByTagNameNS(NS_A, `lvl${i}pPr`)[0];
            const d = l && l.getElementsByTagNameNS(NS_A, 'defRPr')[0];
            if (d && d.getAttribute('sz')) o[i] = Number(d.getAttribute('sz'));
        }
        return o;
    };
    const phSizes = (doc) => {   // плейсхолдеры макета/мастера: [{type, idx, sizes}]
        if (!doc) return [];
        return [...doc.getElementsByTagNameNS(NS_P, 'sp')].map((sp) => {
            const ph = phOf(sp);
            return ph && { ...ph, sizes: lvlSizes(sp.getElementsByTagNameNS(NS_A, 'lstStyle')[0]) };
        }).filter(Boolean);
    };
    const findPh = (list, ph) => list.find((x) => ph.idx != null && x.idx === ph.idx) || list.find((x) => x.type === ph.type);
    async function normalizePptx(buf) {
        if (!window.JSZip) await loadScript(URLS.jszip);
        const zip = await window.JSZip.loadAsync(buf);
        const parse = async (p) => { const s = p && await zip.file(p)?.async('string'); return s ? new DOMParser().parseFromString(s, 'application/xml') : null; };
        const cache = new Map();
        const once = (p) => { if (!cache.has(p)) cache.set(p, parse(p)); return cache.get(p); };
        let changed = false;
        for (const path of Object.keys(zip.files).filter((p) => /^ppt\/slides\/slide\d+\.xml$/.test(p))) {
            const doc = await parse(path);
            if (!doc) continue;
            const layoutP = await relTarget(zip, path, 'slideLayout');
            const masterP = layoutP && await relTarget(zip, layoutP, 'slideMaster');
            const [layout, master] = await Promise.all([once(layoutP), once(masterP)]);
            const lay = phSizes(layout), mas = phSizes(master);
            const tx = master && master.getElementsByTagNameNS(NS_P, 'txStyles')[0];
            const txs = tx ? { title: lvlSizes(tx.getElementsByTagNameNS(NS_P, 'titleStyle')[0]), body: lvlSizes(tx.getElementsByTagNameNS(NS_P, 'bodyStyle')[0]), other: lvlSizes(tx.getElementsByTagNameNS(NS_P, 'otherStyle')[0]) } : {};
            let dirty = false;
            for (const sp of doc.getElementsByTagNameNS(NS_P, 'sp')) {
                const ph = phOf(sp);
                if (!ph) continue;
                const own = lvlSizes(sp.getElementsByTagNameNS(NS_A, 'lstStyle')[0]);
                const l = findPh(lay, ph), m = findPh(mas, l ? { type: l.type, idx: l.idx } : ph);
                const kind = styleKind(ph.type === 'body' && l ? l.type : ph.type);
                const fa = sp.getElementsByTagNameNS(NS_A, 'normAutofit')[0];
                const scale = fa && fa.getAttribute('fontScale') ? Number(fa.getAttribute('fontScale')) / 100000 : 1;
                for (const p of sp.getElementsByTagNameNS(NS_A, 'p')) {
                    const pPr = p.getElementsByTagNameNS(NS_A, 'pPr')[0];
                    const lvl = (pPr && Number(pPr.getAttribute('lvl'))) + 1 || 1;
                    const sz = own[lvl] || l?.sizes[lvl] || m?.sizes[lvl] || txs[kind]?.[lvl];
                    if (!sz) continue;
                    for (const r of p.getElementsByTagNameNS(NS_A, 'r')) {
                        let rPr = r.getElementsByTagNameNS(NS_A, 'rPr')[0];
                        if (rPr && rPr.getAttribute('sz')) continue;
                        if (!rPr) { rPr = doc.createElementNS(NS_A, 'a:rPr'); r.insertBefore(rPr, r.firstChild); }
                        rPr.setAttribute('sz', String(Math.round(sz * scale)));
                        dirty = true;
                    }
                }
            }
            if (dirty) { zip.file(path, new XMLSerializer().serializeToString(doc)); changed = true; }
        }
        return changed ? zip.generateAsync({ type: 'arraybuffer' }) : buf;
    }
    async function pptx(render, buf) {
        const orig = buf;
        try { buf = await normalizePptx(buf); } catch (e) { console.warn('[office-preview] pptx normalize:', e); }
        const [mod, size, shapes] = await Promise.all([loaders.pptx(), slideSize(buf), pptxShapes(orig).catch((e) => { console.warn('[office-preview] pptx shapes:', e); return []; })]);
        const W = 960, H = Math.round(W * size[1] / size[0]);
        const slides = await mod.pptxToHtml(buf, { width: W, height: H, scaleToFit: true, letterbox: true });
        const st = begin(render, 'pptx', orig);
        if (st.dead) return null;
        st.pptx = { cx: size[0], cy: size[1], W, H, shapes };
        const list = document.createElement('div');
        list.className = 'tpo-slides';
        list.innerHTML = slides.map((s, i) =>
            `<figure class="tpo-slide" style="width:${W}px;height:${H}px" aria-label="Слайд ${i + 1}">${sanitize(s)}</figure>`
            + `<figcaption class="tpo-cap">${i + 1}</figcaption>`).join('');
        st.sc.appendChild(list);
        safeLinks(list);
        fitWidth(st, () => [...list.querySelectorAll('.tpo-slide')], W);
        emit('officepreview:render', { kind: 'pptx' });
        loadEdit();
        return { slides: slides.length };
    }

    // Фигуры слайдов из XML (в порядке презентации): id/name из cNvPr, геометрия в EMU, текст.
    // Нужны режиму правки, чтобы сопоставить блок на экране с фигурой в файле.
    const ch = (el, name) => el && [...el.children].find((c) => c.localName === name);
    function xfrmOf(el) {
        const x = ch(ch(el, 'spPr') || ch(el, 'grpSpPr'), 'xfrm') || ch(el, 'xfrm');
        const off = ch(x, 'off'), ext = ch(x, 'ext');
        return off && ext ? { x: +off.getAttribute('x'), y: +off.getAttribute('y'), w: +ext.getAttribute('cx'), h: +ext.getAttribute('cy') } : null;
    }
    const textOf = (el) => [...el.getElementsByTagNameNS(NS_A, 'p')].map((p) => [...p.getElementsByTagNameNS(NS_A, 't')].map((t) => t.textContent).join('')).join('\n');
    async function pptxShapes(buf) {
        if (!window.JSZip) await loadScript(URLS.jszip);
        const zip = await window.JSZip.loadAsync(buf);
        const xml = async (p) => { const s = p && await zip.file(p)?.async('string'); return s ? new DOMParser().parseFromString(s, 'application/xml') : null; };
        const pres = await xml('ppt/presentation.xml');
        const rels = await xml('ppt/_rels/presentation.xml.rels');
        const tgt = {};
        if (rels) [...rels.getElementsByTagName('Relationship')].forEach((r) => { tgt[r.getAttribute('Id')] = r.getAttribute('Target'); });
        let paths = pres ? [...pres.getElementsByTagNameNS(NS_P, 'sldId')].map((s) => tgt[s.getAttributeNS('http://schemas.openxmlformats.org/officeDocument/2006/relationships', 'id')]).filter(Boolean)
            .map((t) => t.startsWith('/') ? t.slice(1) : 'ppt/' + t.replace(/^\.\//, '')) : [];
        if (!paths.length) paths = Object.keys(zip.files).filter((p) => /^ppt\/slides\/slide\d+\.xml$/.test(p)).sort((a, b) => parseInt(a.match(/\d+/)) - parseInt(b.match(/\d+/)));
        const cache = new Map();
        const once = (p) => { if (!cache.has(p)) cache.set(p, xml(p)); return cache.get(p); };
        const phGeo = (doc, ph) => {
            if (!doc || !ph) return null;
            const sps = [...doc.getElementsByTagNameNS(NS_P, 'sp')].map((sp) => ({ sp, ph: phOf(sp) })).filter((x) => x.ph);
            const hit = sps.find((x) => ph.idx != null && x.ph.idx === ph.idx) || sps.find((x) => x.ph.type === ph.type);
            return hit ? xfrmOf(hit.sp) : null;
        };
        const out = [];
        for (const path of paths) {
            const doc = await xml(path);
            const tree = doc && doc.getElementsByTagNameNS(NS_P, 'spTree')[0];
            if (!tree) { out.push([]); continue; }
            const layoutP = await relTarget(zip, path, 'slideLayout');
            const masterP = layoutP && await relTarget(zip, layoutP, 'slideMaster');
            const list = [];
            for (const el of tree.children) {
                if (!['sp', 'pic', 'graphicFrame', 'grpSp', 'cxnSp'].includes(el.localName)) continue;
                const nv = el.getElementsByTagNameNS(NS_P, 'cNvPr')[0];
                const ph = el.localName === 'sp' ? phOf(el) : null;
                let geo = xfrmOf(el);
                if (!geo && ph) geo = phGeo(await once(layoutP), ph) || phGeo(await once(masterP), ph);
                list.push({ id: nv ? Number(nv.getAttribute('id')) : null, name: nv ? nv.getAttribute('name') || '' : '', kind: el.localName,
                    ph: ph ? ph.type : null, geo, own: !!xfrmOf(el), text: textOf(el) });
            }
            out.push(list);
        }
        return out;
    }

    function state() {
        const st = ST;
        if (!st || st.dead) return null;
        return { kind: st.kind, root: st.root, sc: st.sc, hash: st.hash, buf: st.buf, zoom: st.uz, sheets: st.sheets, sheet: st.sheet, pptx: st.pptx,
            showSheet: st.show ? (i) => st.show(i) : null };
    }

    window.OfficePreview = { docx, xlsx, pptx, close, state, zoom: (z) => setZoom(ST, z), load: (k) => loaders[k](),
        // jszip / export — для скачивания документа с правками (office-edit.js)
        lib: (k) => (k === 'jszip' ? (window.JSZip ? Promise.resolve() : loadScript(URLS.jszip))
            : k === 'export' ? (window.OfficeExport ? Promise.resolve() : loadScript(URLS.jszip).then(() => loadScript(URLS.export))) : Promise.reject(new Error(k))), TYPES: ['docx', 'xlsx', 'pptx'] };
})();
