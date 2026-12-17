/* office-export.js — сборка изменённого DOCX / XLSX / PPTX из правок режима «Править» (office-edit.js).
 *
 * Грузится лениво: только когда пользователь скачивает документ с правками.
 * Правит XML внутри исходного архива (JSZip), остальное содержимое файла не трогает:
 *   DOCX — текст абзаца: новый текст в первом прогоне (его оформление сохраняется), остальные прогоны убираются;
 *   XLSX — значение / формула ячейки, стиль ячейки сохраняется; при формулах — пересчёт при открытии;
 *   PPTX — a:off фигуры; для плейсхолдеров с позицией из макета добавляется свой a:xfrm.
 * Комментарии-метки в файл не пишутся: они адресованы агенту.
 *
 * window.OfficeExport.build(kind, buf, doc) → Promise<{ blob, applied, skipped }>
 */
(() => {
    'use strict';
    if (window.OfficeExport) return;

    const NS_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main';
    const NS_S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main';
    const NS_A = 'http://schemas.openxmlformats.org/drawingml/2006/main';
    const NS_P = 'http://schemas.openxmlformats.org/presentationml/2006/main';
    const NS_R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships';
    const NS_XML = 'http://www.w3.org/XML/1998/namespace';
    const MIME = {
        docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    };

    const kids = (el, ns, name) => (el ? [...el.children].filter((c) => c.namespaceURI === ns && c.localName === name) : []);
    const kid = (el, ns, name) => kids(el, ns, name)[0] || null;
    const all = (el, ns, name) => (el ? [...el.getElementsByTagNameNS(ns, name)] : []);

    async function readXml(zip, path) {
        const f = zip.file(path);
        if (!f) return null;
        const s = await f.async('string');
        const decl = (/^\uFEFF?\s*(<\?xml[^>]*\?>)/.exec(s) || [])[1] || '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
        const doc = new DOMParser().parseFromString(s, 'application/xml');
        if (doc.getElementsByTagName('parsererror').length) throw new Error(`битый XML: ${path}`);
        return { doc, decl, path };
    }
    function writeXml(zip, x) {
        const body = new XMLSerializer().serializeToString(x.doc).replace(/^<\?xml[^>]*\?>\s*/, '');
        zip.file(x.path, `${x.decl}\r\n${body}`);
    }
    // Элемент с тем же префиксом, что у образца (или у корня документа)
    function mk(doc, ns, name, like) {
        const pre = (like && like.namespaceURI === ns ? like.prefix : null) ?? (doc.documentElement.namespaceURI === ns ? doc.documentElement.prefix : null);
        return doc.createElementNS(ns, pre ? `${pre}:${name}` : name);
    }
    function relsOf(x) {
        const m = {};
        if (x) [...x.doc.getElementsByTagName('Relationship')].forEach((r) => { m[r.getAttribute('Id')] = r.getAttribute('Target'); });
        return m;
    }
    const resolve = (base, t) => (t.startsWith('/') ? t.slice(1) : base + t.replace(/^\.\//, ''));
    const norm = (s) => String(s ?? '').replace(/[\s\u00a0\u200b]+/g, '');
    function closestNs(el, ns, name, stop) {
        for (let a = el.parentElement; a && a !== stop; a = a.parentElement) if (a.namespaceURI === ns && a.localName === name) return a;
        return null;
    }

    /* ───────────── DOCX ───────────── */
    // Абзацы тела в порядке документа, как их рисует docx-preview (без дублей из mc:Fallback и текстовых полей)
    function docxParas(body) {
        return all(body, NS_W, 'p').filter((p) => {
            for (let a = p.parentElement; a && a !== body; a = a.parentElement) {
                if (a.localName === 'Fallback' || a.localName === 'txbxContent') return false;
            }
            return true;
        });
    }
    const ownRuns = (p) => all(p, NS_W, 'r').filter((r) => closestNs(r, NS_W, 'p') === p && !closestNs(r, NS_W, 'del', p));
    function paraText(p) {
        let s = '';
        ownRuns(p).forEach((r) => [...r.children].forEach((c) => {
            if (c.namespaceURI !== NS_W) return;
            if (c.localName === 't') s += c.textContent;
            else if (c.localName === 'tab') s += '\t';
            else if (c.localName === 'br' || c.localName === 'cr') s += '\n';
        }));
        return s;
    }
    const TEXTY = new Set(['t', 'tab', 'br', 'cr', 'noBreakHyphen', 'softHyphen', 'sym']);
    function setParaText(doc, p, text) {
        const runs = ownRuns(p).filter((r) => [...r.children].some((c) => c.namespaceURI === NS_W && TEXTY.has(c.localName)));
        let first = runs[0];
        runs.forEach((r) => {
            [...r.children].forEach((c) => { if (c.namespaceURI === NS_W && TEXTY.has(c.localName)) c.remove(); });
            if (r !== first && ![...r.children].some((c) => c.localName !== 'rPr')) r.remove();
        });
        if (!first) {
            first = mk(doc, NS_W, 'r', p);
            const pr = kid(kid(p, NS_W, 'pPr'), NS_W, 'rPr');
            if (pr) {
                const rpr = mk(doc, NS_W, 'rPr', p);
                [...pr.children].filter((c) => !['ins', 'del', 'moveFrom', 'moveTo', 'rPrChange'].includes(c.localName)).forEach((c) => rpr.appendChild(c.cloneNode(true)));
                first.appendChild(rpr);
            }
            p.appendChild(first);
        }
        String(text).split('\n').forEach((line, i) => {
            if (i) first.appendChild(mk(doc, NS_W, 'br', p));
            line.split('\t').forEach((part, j) => {
                if (j) first.appendChild(mk(doc, NS_W, 'tab', p));
                if (!part) return;
                const t = mk(doc, NS_W, 't', p);
                t.setAttributeNS(NS_XML, 'xml:space', 'preserve');
                t.textContent = part;
                first.appendChild(t);
            });
        });
    }
    async function docx(zip, d) {
        const x = await readXml(zip, 'word/document.xml');
        const body = x && kid(x.doc.documentElement, NS_W, 'body');
        if (!body) throw new Error('в файле нет word/document.xml');
        const paras = docxParas(body);
        const texts = paras.map((p) => norm(paraText(p)));
        let applied = 0, skipped = 0;
        const used = new Set();
        Object.values(d.edits || {}).filter((e) => e.op === 'replace_text').sort((a, b) => a.paragraph - b.paragraph).forEach((e) => {
            const want = norm(e.before), at = e.paragraph - 1;
            let i = at;
            if (!(i >= 0 && i < paras.length && texts[i] === want && !used.has(i))) {
                // Номер разошёлся с XML — берём абзац с тем же исходным текстом, ближайший к номеру
                const hits = texts.map((t, k) => (t === want && !used.has(k) ? k : -1)).filter((k) => k >= 0);
                i = hits.length ? hits.reduce((a, b) => (Math.abs(b - at) < Math.abs(a - at) ? b : a)) : -1;
            }
            if (i < 0) { skipped++; return; }
            used.add(i);
            setParaText(x.doc, paras[i], e.after);
            applied++;
        });
        if (applied) writeXml(zip, x);
        return { applied, skipped };
    }

    /* ───────────── XLSX ───────────── */
    const colNum = (a) => { let c = 0; for (const ch of /^[A-Z]+/.exec(a)[0]) c = c * 26 + ch.charCodeAt(0) - 64; return c; };
    const rowNum = (a) => Number(/\d+$/.exec(a)[0]);
    function numberOf(v) {
        let s = String(v).replace(/[\s\u00a0]+/g, '');
        const pct = s.endsWith('%');
        if (pct) s = s.slice(0, -1);
        if (/^[-+]?\d+,\d+$/.test(s)) s = s.replace(',', '.');
        if (!/^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(s)) return null;
        const n = Number(s);
        return Number.isFinite(n) ? (pct ? n / 100 : n) : null;
    }
    function cellEl(doc, data, ref) {
        const rn = rowNum(ref), cn = colNum(ref);
        let row = kids(data, NS_S, 'row').find((r) => Number(r.getAttribute('r')) === rn);
        if (!row) {
            row = mk(doc, NS_S, 'row', data);
            row.setAttribute('r', String(rn));
            const after = kids(data, NS_S, 'row').find((r) => Number(r.getAttribute('r')) > rn);
            data.insertBefore(row, after || null);
        }
        let c = kids(row, NS_S, 'c').find((x) => x.getAttribute('r') === ref);
        if (!c) {
            c = mk(doc, NS_S, 'c', row);
            c.setAttribute('r', ref);
            const after = kids(row, NS_S, 'c').find((x) => colNum(x.getAttribute('r') || 'A1') > cn);
            row.insertBefore(c, after || null);
            row.removeAttribute('spans');
        }
        return c;
    }
    function setCell(doc, c, v) {
        [...c.children].forEach((k) => { if (['f', 'v', 'is'].includes(k.localName)) k.remove(); });
        c.removeAttribute('t');
        if (v === '') return 'value';
        if (v.startsWith('=') && v.length > 1) {
            const f = mk(doc, NS_S, 'f', c);
            f.textContent = v.slice(1);
            c.appendChild(f);
            return 'formula';
        }
        const n = numberOf(v);
        if (n != null) {
            const el = mk(doc, NS_S, 'v', c);
            el.textContent = String(n);
            c.appendChild(el);
            return 'value';
        }
        c.setAttribute('t', 'inlineStr');
        const is = mk(doc, NS_S, 'is', c), t = mk(doc, NS_S, 't', c);
        t.setAttributeNS(NS_XML, 'xml:space', 'preserve');
        t.textContent = v;
        is.appendChild(t);
        c.appendChild(is);
        return 'value';
    }
    // Цепочка вычислений после правки устарела: убираем её, Excel пересоберёт сам
    async function dropCalcChain(zip, rels) {
        if (!zip.file('xl/calcChain.xml')) return;
        zip.remove('xl/calcChain.xml');
        if (rels) {
            [...rels.doc.getElementsByTagName('Relationship')].filter((r) => /calcChain/.test(r.getAttribute('Type') || '')).forEach((r) => r.remove());
            writeXml(zip, rels);
        }
        const ct = await readXml(zip, '[Content_Types].xml');
        if (ct) {
            [...ct.doc.getElementsByTagName('Override')].filter((o) => /calcChain\.xml$/.test(o.getAttribute('PartName') || '')).forEach((o) => o.remove());
            writeXml(zip, ct);
        }
    }
    const WB_AFTER_CALC = ['oleSize', 'customWorkbookViews', 'pivotCaches', 'smartTagPr', 'smartTagTypes', 'webPublishing', 'fileRecoveryPr', 'webPublishObjects', 'extLst'];
    async function xlsx(zip, d) {
        const wb = await readXml(zip, 'xl/workbook.xml');
        if (!wb) throw new Error('в файле нет xl/workbook.xml');
        const relsX = await readXml(zip, 'xl/_rels/workbook.xml.rels');
        const rels = relsOf(relsX);
        const paths = {};
        all(wb.doc, NS_S, 'sheet').forEach((s) => {
            const t = rels[s.getAttributeNS(NS_R, 'id') || s.getAttribute('r:id')];
            if (t) paths[s.getAttribute('name')] = resolve('xl/', t);
        });
        const bySheet = {};
        Object.values(d.edits || {}).filter((e) => e.op === 'set_cell').forEach((e) => { (bySheet[e.sheet] = bySheet[e.sheet] || []).push(e); });
        let applied = 0, skipped = 0, formula = false;
        for (const [name, list] of Object.entries(bySheet)) {
            const x = paths[name] && await readXml(zip, paths[name]);
            const data = x && kid(x.doc.documentElement, NS_S, 'sheetData');
            if (!data) { skipped += list.length; continue; }
            list.forEach((e) => {
                if (!/^[A-Z]+\d+$/.test(e.cell || '')) { skipped++; return; }
                const c = cellEl(x.doc, data, e.cell);
                if (kid(c, NS_S, 'f') || e.before_formula) formula = true;
                if (setCell(x.doc, c, String(e.after ?? '')) === 'formula') formula = true;
                applied++;
            });
            writeXml(zip, x);
        }
        if (applied) {
            await dropCalcChain(zip, relsX);
            // Кэш формул в файле устарел: просим Excel / LibreOffice пересчитать книгу при открытии
            const root = wb.doc.documentElement;
            let calc = kid(root, NS_S, 'calcPr');
            if (!calc) {
                calc = mk(wb.doc, NS_S, 'calcPr', root);
                const after = [...root.children].find((c) => WB_AFTER_CALC.includes(c.localName));
                root.insertBefore(calc, after || null);
            }
            if (!calc.getAttribute('calcId')) calc.setAttribute('calcId', '191029');
            calc.setAttribute('fullCalcOnLoad', '1');
            writeXml(zip, wb);
        }
        return { applied, skipped, formula };
    }

    /* ───────────── PPTX ───────────── */
    const SHAPES = ['sp', 'pic', 'graphicFrame', 'grpSp', 'cxnSp'];
    async function slidePaths(zip) {
        const pres = await readXml(zip, 'ppt/presentation.xml');
        const rels = relsOf(await readXml(zip, 'ppt/_rels/presentation.xml.rels'));
        let paths = pres ? all(pres.doc, NS_P, 'sldId').map((s) => rels[s.getAttributeNS(NS_R, 'id')]).filter(Boolean).map((t) => resolve('ppt/', t)) : [];
        if (!paths.length) paths = Object.keys(zip.files).filter((p) => /^ppt\/slides\/slide\d+\.xml$/.test(p)).sort((a, b) => parseInt(a.match(/\d+/)) - parseInt(b.match(/\d+/)));
        return paths;
    }
    function xfrmHost(doc, el) {
        if (el.localName === 'graphicFrame') return { host: el, ns: NS_P };
        const prName = el.localName === 'grpSp' ? 'grpSpPr' : 'spPr';
        let pr = kid(el, NS_P, prName);
        if (!pr) {
            pr = mk(doc, NS_P, prName, el);
            const nv = [...el.children].find((c) => /^nv/.test(c.localName));
            el.insertBefore(pr, nv ? nv.nextSibling : el.firstChild);
        }
        return { host: pr, ns: NS_A };
    }
    function moveShape(doc, el, e) {
        const { host, ns } = xfrmHost(doc, el);
        let xf = kid(host, ns, 'xfrm');
        if (!xf) {
            xf = ns === NS_A ? doc.createElementNS(NS_A, 'a:xfrm') : mk(doc, NS_P, 'xfrm', el);
            const nv = ns === NS_P ? [...host.children].find((c) => /^nv/.test(c.localName)) : null;
            host.insertBefore(xf, nv ? nv.nextSibling : host.firstChild);
        }
        let off = kid(xf, NS_A, 'off'), ext = kid(xf, NS_A, 'ext');
        if (!off) { off = doc.createElementNS(NS_A, 'a:off'); xf.insertBefore(off, xf.firstChild); }
        if (!ext && e.size) {
            ext = doc.createElementNS(NS_A, 'a:ext');
            ext.setAttribute('cx', String(e.size.cx)); ext.setAttribute('cy', String(e.size.cy));
            off.after(ext);
        }
        off.setAttribute('x', String(Math.round(e.to.x)));
        off.setAttribute('y', String(Math.round(e.to.y)));
    }
    async function pptx(zip, d) {
        const paths = await slidePaths(zip);
        const bySlide = {};
        Object.entries(d.edits || {}).filter(([, e]) => e.op === 'move').forEach(([k, e]) => { (bySlide[e.slide] = bySlide[e.slide] || []).push([k, e]); });
        let applied = 0, skipped = 0;
        for (const [n, list] of Object.entries(bySlide)) {
            const x = paths[n - 1] && await readXml(zip, paths[n - 1]);
            const tree = x && all(x.doc, NS_P, 'spTree')[0];
            if (!tree) { skipped += list.length; continue; }
            const shapes = [...tree.children].filter((c) => SHAPES.includes(c.localName));
            list.forEach(([k, e]) => {
                let el = null;
                if (e.shape_id != null) el = shapes.find((s) => Number(all(s, NS_P, 'cNvPr')[0]?.getAttribute('id')) === Number(e.shape_id)) || null;
                if (!el) { const m = /:#(\d+)$/.exec(k); if (m) el = shapes[Number(m[1])] || null; }
                if (!el) { skipped++; return; }
                moveShape(x.doc, el, e);
                applied++;
            });
            writeXml(zip, x);
        }
        return { applied, skipped };
    }

    const BUILD = { docx, xlsx, pptx };
    async function build(kind, buf, d) {
        if (!BUILD[kind]) throw new Error(`формат ${kind} не поддерживается`);
        if (!window.JSZip) throw new Error('JSZip не загружен');
        const zip = await window.JSZip.loadAsync(buf);
        const r = await BUILD[kind](zip, d);
        const blob = await zip.generateAsync({ type: 'blob', mimeType: MIME[kind], compression: 'DEFLATE', compressionOptions: { level: 6 } });
        return { blob, applied: r.applied, skipped: r.skipped };
    }

    window.OfficeExport = { build, MIME };
})();
