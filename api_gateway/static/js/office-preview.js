/**
 * OfficePreview — превью DOCX / XLSX / PPTX в правой панели (#text-preview-render).
 *
 *   docx(render, buf)  — docx-preview (+ JSZip): страницы A4, вписываются по ширине панели
 *   xlsx(render, buf)  — SheetJS: таблица с заголовками A/B/C и 1/2/3, вкладки листов снизу
 *   pptx(render, buf)  — pptx-to-html (ESM): слайды столбиком, вписываются по ширине
 *   close()            — снять наблюдатели и освободить blob-ссылки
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
    };
    const XLSX_ROWS = 1000;   // строк на лист в превью
    const XLSX_COLS = 60;     // колонок на лист
    const PAD = 18;           // поля вокруг страниц и слайдов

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
        (st.urls || []).forEach((u) => { try { URL.revokeObjectURL(u); } catch (_) {} });
    }
    function begin(render, kind) {
        close();
        const st = { dead: false, ro: null, urls: [], kind };
        ST = st;
        render.innerHTML = `<div class="tpo tpo--${kind}"><div class="tpo-sc" tabindex="0"></div></div>`;
        st.root = render.firstElementChild;
        st.sc = st.root.querySelector('.tpo-sc');
        return st;
    }
    // Вписать элементы шириной natW по ширине прокрутки: CSS zoom сохраняет поток и скролл.
    function fitWidth(st, items, natW) {
        const run = () => {
            if (st.dead) return;
            const avail = st.sc.clientWidth - PAD * 2;
            if (avail <= 0) return;
            const z = Math.min(1, avail / natW);
            items().forEach((el) => { el.style.zoom = String(z); });
        };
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
        const st = begin(render, 'docx');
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
                h += `<td${attr}>${esc(v)}</td>`;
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
        const st = begin(render, 'xlsx');
        const names = wb.SheetNames || [];
        const tabs = document.createElement('div');
        tabs.className = 'tpo-tabs';
        tabs.setAttribute('role', 'tablist');
        tabs.innerHTML = names.map((n, i) => `<button type="button" class="tpo-tab" role="tab" data-i="${i}" title="${esc(n)}">${esc(n)}</button>`).join('');
        st.root.appendChild(tabs);
        const show = (i) => {
            if (st.dead) return;
            const out = sheetHtml(X, wb.Sheets[names[i]]);
            st.sc.innerHTML = out.html;
            st.sc.scrollTop = 0; st.sc.scrollLeft = 0;
            tabs.querySelectorAll('.tpo-tab').forEach((b, j) => { b.classList.toggle('is-on', j === i); b.setAttribute('aria-selected', j === i ? 'true' : 'false'); });
            tabs.querySelector('.is-on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
            if (opts.onNote) opts.onNote(out.more ? `Показаны первые ${XLSX_ROWS} строк и ${XLSX_COLS} колонок листа. Полный файл можно скачать.` : '');
        };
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
        try { buf = await normalizePptx(buf); } catch (e) { console.warn('[office-preview] pptx normalize:', e); }
        const [mod, size] = await Promise.all([loaders.pptx(), slideSize(buf)]);
        const W = 960, H = Math.round(W * size[1] / size[0]);
        const slides = await mod.pptxToHtml(buf, { width: W, height: H, scaleToFit: true, letterbox: true });
        const st = begin(render, 'pptx');
        if (st.dead) return null;
        const list = document.createElement('div');
        list.className = 'tpo-slides';
        list.innerHTML = slides.map((s, i) =>
            `<figure class="tpo-slide" style="width:${W}px;height:${H}px" aria-label="Слайд ${i + 1}">${sanitize(s)}</figure>`
            + `<figcaption class="tpo-cap">${i + 1}</figcaption>`).join('');
        st.sc.appendChild(list);
        safeLinks(list);
        fitWidth(st, () => [...list.querySelectorAll('.tpo-slide')], W);
        return { slides: slides.length };
    }

    window.OfficePreview = { docx, xlsx, pptx, close, load: (k) => loaders[k](), TYPES: ['docx', 'xlsx', 'pptx'] };
})();
