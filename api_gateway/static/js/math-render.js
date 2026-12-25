(function () {
    'use strict';

    const KATEX_LOCAL_URL = '/static/js/vendor/katex/katex.esm.min.js';
    const KATEX_LOCAL_CSS = '/static/js/vendor/katex/katex.min.css';
    const KATEX_CDN = 'https://cdn.jsdelivr.net/npm/katex@0.19.1/dist';
    const KATEX_CDN_URL = `${KATEX_CDN}/katex.mjs`;
    const KATEX_CDN_CSS = `${KATEX_CDN}/katex.min.css`;

    const MATH_MAX = 5000;
    const MATH_INLINE_MAX = 1000;
    const MATH_BLOCK_MAX = 20000;

    const MT_A = '\uE000';
    const MT_B = '\uE001';
    const MT_RE = /\uE000(\d+)\uE001/g;

    const isWs = (ch) => ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r';

    let katexPromise = null;
    function loadKatex() {
        if (!katexPromise) {
            if (!document.querySelector('link[data-katex-css]')) {
                const link = document.createElement('link');
                link.rel = 'stylesheet';
                link.href = KATEX_LOCAL_CSS;
                link.dataset.katexCss = '1';
                link.onerror = () => { link.href = KATEX_CDN_CSS; };
                document.head.appendChild(link);
            }
            katexPromise = import(KATEX_LOCAL_URL)
                .then(m => m.default || m)
                .catch(() => import(KATEX_CDN_URL).then(m => m.default || m))
                .catch(err => {
                    katexPromise = null;
                    throw err;
                });
        }
        return katexPromise;
    }

    const FENCE_RE = / {0,3}(`{3,}|~{3,})[^\n]*/y;

    function mathProtect(src) {
        const items = [];
        if (!src || !/[$]|\\[([]/.test(src)) return { text: src || '', items };
        const n = src.length, out = [];
        let i = 0, last = 0;
        const put = (end, tex, display) => {
            out.push(src.slice(last, i), MT_A + items.length + MT_B);
            items.push({ tex, display, raw: src.slice(i, end) });
            i = last = end;
        };

        while (i < n && items.length < MATH_MAX) {
            const c = src[i];
            if (c === '\n' || i === 0) {
                const start = i === 0 ? 0 : i + 1;
                FENCE_RE.lastIndex = start;
                const m = FENCE_RE.exec(src);
                if (m) {
                    const fence = m[1], fch = fence[0], flen = fence.length;
                    const closeRe = new RegExp(`^ {0,3}${fch}{${flen},}[ \\t]*$`, 'm');
                    closeRe.lastIndex = FENCE_RE.lastIndex;
                    const cm = closeRe.exec(src.slice(FENCE_RE.lastIndex));
                    i = cm ? FENCE_RE.lastIndex + cm.index + cm[0].length : n;
                    continue;
                }
            }
            if (c === '`') {
                let cnt = 1;
                while (i + cnt < n && src[i + cnt] === '`') cnt++;
                const ticks = src.slice(i, i + cnt);
                const j = src.indexOf(ticks, i + cnt);
                i = j < 0 ? n : j + cnt;
                continue;
            }
            if (c === '\\') {
                const d = src[i + 1];
                if (d === '(' || d === '[') {
                    const endTok = d === '(' ? '\\)' : '\\]';
                    const j = src.indexOf(endTok, i + 2);
                    const lim = d === '(' ? MATH_INLINE_MAX : MATH_BLOCK_MAX;
                    if (j > i + 2 && j - i <= lim && src.slice(i + 2, j).trim()) {
                        put(j + 2, src.slice(i + 2, j), d === '[');
                        continue;
                    }
                }
                i += 2;
                continue;
            }
            if (c === '$') {
                if (src[i + 1] === '$') {
                    const j = src.indexOf('$$', i + 2);
                    if (j > i + 2 && j - i <= MATH_BLOCK_MAX && src.slice(i + 2, j).trim()) {
                        put(j + 2, src.slice(i + 2, j), true);
                        continue;
                    }
                    i += 2;
                    continue;
                }
                if (src[i + 1] && !isWs(src[i + 1])) {
                    let j = i + 1, ok = -1;
                    const lim = Math.min(n, i + MATH_INLINE_MAX);
                    while (j < lim) {
                        const ch = src[j];
                        if (ch === '\\') { j += 2; continue; }
                        if (ch === '`' || (ch === '\n' && src[j + 1] === '\n')) break;
                        if (ch === '$') {
                            if (src[j + 1] === '$') break;
                            if (!isWs(src[j - 1]) && !/[0-9]/.test(src[j + 1] || '')) ok = j;
                            break;
                        }
                        j++;
                    }
                    if (ok > 0) {
                        put(ok + 1, src.slice(i + 1, ok), false);
                        continue;
                    }
                }
                i++;
                continue;
            }
            i++;
        }
        if (!items.length) return { text: src, items };
        out.push(src.slice(last));
        return { text: out.join(''), items };
    }

    function mathRestoreHtml(html, items) {
        if (!items || !items.length) return html;
        return html.replace(MT_RE, (match, idx) => {
            const it = items[+idx];
            if (!it) return match;
            const escRaw = it.raw.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
            const cls = it.display ? 'md-math md-math--block is-pending' : 'md-math md-math--inline is-pending';
            return `<span class="${cls}" data-tex="${encodeURIComponent(it.tex)}">${escRaw}</span>`;
        });
    }

    function syncWideMath(el) {
        const max = el.scrollWidth - el.clientWidth;
        el.classList.toggle('is-wide', max > 1);
        el.classList.toggle('at-start', el.scrollLeft <= 1);
        el.classList.toggle('at-end', el.scrollLeft >= max - 1);
    }

    function renderMathInElement(root) {
        const target = root || document.body;
        if (!target) return;
        const elements = target.querySelectorAll('.md-math.is-pending');
        if (!elements.length) return;

        loadKatex().then(katex => {
            elements.forEach(sp => {
                if (!sp.isConnected) return;
                const tex = decodeURIComponent(sp.getAttribute('data-tex') || '');
                const isBlock = sp.classList.contains('md-math--block');
                try {
                    katex.render(tex, sp, {
                        displayMode: isBlock,
                        throwOnError: false,
                        strict: 'ignore',
                        trust: false,
                        maxExpand: 1000,
                        maxSize: 50,
                    });
                    sp.classList.remove('is-pending');
                    if (sp.querySelector('.katex-error')) sp.classList.add('is-error');
                    if (isBlock) syncWideMath(sp);
                } catch (err) {
                    sp.classList.replace('is-pending', 'is-raw');
                }
            });
        }).catch(err => {
            console.warn('[math-render] KaTeX render error:', err);
            elements.forEach(sp => sp.classList.replace('is-pending', 'is-raw'));
        });
    }

    window.MathRender = {
        mathProtect,
        mathRestoreHtml,
        renderMathInElement,
        loadKatex
    };
})();
