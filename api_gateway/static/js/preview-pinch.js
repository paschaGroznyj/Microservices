/**
 * Жесты масштаба в правой панели превью (PDF, DOCX, XLSX, PPTX) на тач-экранах.
 * - Два пальца: pinch с центром под пальцами, одновременно можно вести документ.
 * - Двойной тап: сброс (у офисных файлов 100%, у PDF — вписать в панель).
 * - Во время жеста по центру сверху показывается бейдж с процентом.
 * - Кнопка с текущим процентом в шапке открывает ту же капсулу − % + выпадающим меню;
 *   плавающая капсула внизу на тач-экранах скрыта (CSS в office-preview.css).
 *
 * PreviewPinch.attach(sc, host, { get, set, reset }) → detach()
 *   sc    — элемент прокрутки, host — контейнер, где лежит капсула .tpo-zoom;
 *   get() — текущий масштаб, set(z) — применить, reset() — сброс,
 *   unit  — селектор масштабируемого блока (страница, слайд, таблица): по нему точка
 *           под пальцами удерживается точно, без учёта полей и центрирования.
 */
(function () {
    'use strict';
    if (window.PreviewPinch) return;

    const SKIP_TAP = '[contenteditable="true"], [contenteditable="plaintext-only"], input, textarea, select, a[href],'
        + ' .oe-card, .tpo-zoom, .tpo-tabs, .de-bar, .oe-pin';
    const $ = (id) => document.getElementById(id);
    let cur = null;

    /* ───────── кнопка в шапке ───────── */
    function headBtn() {
        let b = $('text-preview-zm');
        if (b) return b;
        const dl = $('text-preview-dl');
        if (!dl) return null;
        b = document.createElement('button');
        b.type = 'button';
        b.id = 'text-preview-zm';
        b.className = 'tp-ib tp-zm-btn';
        b.title = 'Масштаб';
        b.setAttribute('aria-label', 'Масштаб');
        b.setAttribute('aria-expanded', 'false');
        b.hidden = true;
        b.textContent = '100%';
        dl.parentNode.insertBefore(b, dl);
        b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); setMenu(!isOpen()); });
        // Тап мимо меню закрывает его; тапы по кнопкам − % + меню не закрывают.
        document.addEventListener('pointerdown', (e) => {
            if (!isOpen()) return;
            if (e.target.closest('#text-preview-zm, .tpo-zoom')) return;
            setMenu(false);
        }, true);
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && isOpen()) setMenu(false); });
        return b;
    }
    const panel = () => $('text-preview-panel');
    const isOpen = () => !!panel()?.classList.contains('zm-open');
    function setMenu(on) {
        const p = panel(), b = $('text-preview-zm');
        if (!p) return;
        p.classList.toggle('zm-open', !!on);
        // Меню встаёт под кнопкой и раскрывается вправо: левый край капсулы = левый край кнопки,
        // если не влезает — прижимаем к правому краю панели (отступ 8px).
        if (on && b && cur) {
            const z = cur.host.querySelector('.tpo-zoom');
            const br = b.getBoundingClientRect(), hr = cur.host.getBoundingClientRect();
            const w = z ? z.offsetWidth : 0;
            cur.host.style.setProperty('--zm-r', `${Math.max(8, Math.round(hr.right - br.left - w))}px`);
        }
        if (b) { b.setAttribute('aria-expanded', on ? 'true' : 'false'); b.classList.toggle('is-on', !!on); }
    }
    function sync() {
        const b = headBtn();
        if (!b) return;
        const v = cur && cur.host.isConnected && cur.host.querySelector('.tpo-zoom .tpo-zoom__v');
        b.hidden = !v;
        if (v) b.textContent = v.textContent;
        if (!v) setMenu(false);
    }

    /* ───────── бейдж с процентом ───────── */
    function badge(st, z) {
        let el = st.badge;
        if (!el || !el.isConnected) {
            el = document.createElement('div');
            el.className = 'tp-zbadge';
            el.setAttribute('aria-hidden', 'true');
            st.host.appendChild(el);
            st.badge = el;
        }
        el.textContent = `${Math.round(z * 100)}%`;
        el.classList.add('is-on');
        clearTimeout(st.bt);
        st.bt = setTimeout(() => el.classList.remove('is-on'), 700);
    }

    /* ───────── жесты ───────── */
    function attach(sc, host, api) {
        detach();
        const st = { sc, host, api, g: null, tap: null, last: null, raf: 0, bt: 0, badge: null, tg: new Set() };
        const pt = (t) => { const r = sc.getBoundingClientRect(); return { x: t.clientX - r.left, y: t.clientY - r.top }; };
        const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
        const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

        function start2(e) {
            const a = pt(e.touches[0]), b = pt(e.touches[1]), m = mid(a, b), z = api.get();
            // Точка документа под пальцами в «немасштабированных» координатах.
            st.g = { d0: Math.max(1, dist(a, b)), z0: z, px: (sc.scrollLeft + m.x) / z, py: (sc.scrollTop + m.y) / z, m, z, el: null };
            const r0 = sc.getBoundingClientRect();
            const hit = api.unit && document.elementFromPoint(r0.left + m.x, r0.top + m.y);
            const el = hit && hit.closest(api.unit);
            if (el && sc.contains(el)) {
                const r = el.getBoundingClientRect();
                if (r.width && r.height) Object.assign(st.g, { el, fx: (r0.left + m.x - r.left) / r.width, fy: (r0.top + m.y - r.top) / r.height });
            }
            st.tap = null;
            st.last = null;
        }
        function frame() {
            st.raf = 0;
            const g = st.g;
            if (!g) return;
            api.set(g.z);
            const z = api.get();
            const r = g.el && g.el.isConnected ? g.el.getBoundingClientRect() : null;
            if (r && r.width) {
                const r0 = sc.getBoundingClientRect();
                sc.scrollLeft += r.left + g.fx * r.width - (r0.left + g.m.x);
                sc.scrollTop += r.top + g.fy * r.height - (r0.top + g.m.y);
            } else {
                sc.scrollLeft = g.px * z - g.m.x;
                sc.scrollTop = g.py * z - g.m.y;
            }
            badge(st, z);
        }
        // move/end слушаем на самих целях касания: PDF во время жеста может заменить canvas
        // под пальцем, а события от отсоединённого узла до sc уже не всплывают.
        const hook = (e) => {
            for (const t of e.changedTouches) {
                const n = t.target;
                if (!n || st.tg.has(n)) continue;
                st.tg.add(n);
                n.addEventListener('touchmove', onMove, { passive: false });
                n.addEventListener('touchend', onEnd, { passive: false });
                n.addEventListener('touchcancel', onEnd, { passive: false });
            }
        };
        const unhook = () => {
            st.tg.forEach((n) => {
                n.removeEventListener('touchmove', onMove);
                n.removeEventListener('touchend', onEnd);
                n.removeEventListener('touchcancel', onEnd);
            });
            st.tg.clear();
        };
        const onStart = (e) => {
            hook(e);
            if (e.touches.length === 1 && st.g) st.g = null;   // хвост прошлого жеста
            if (e.touches.length === 2) { e.preventDefault(); start2(e); return; }
            if (e.touches.length === 1 && !st.g) {
                const p = pt(e.touches[0]);
                st.tap = { x: p.x, y: p.y, t: performance.now(), ok: !e.target.closest(SKIP_TAP) };
            }
        };
        const onMove = (e) => {
            if (st.g && e.touches.length >= 2) {
                e.preventDefault();
                const a = pt(e.touches[0]), b = pt(e.touches[1]);
                st.g.m = mid(a, b);
                st.g.z = st.g.z0 * dist(a, b) / st.g.d0;
                if (!st.raf) st.raf = requestAnimationFrame(frame);
                return;
            }
            if (st.tap && e.touches.length === 1) {
                const p = pt(e.touches[0]);
                if (Math.hypot(p.x - st.tap.x, p.y - st.tap.y) > 10) st.tap = null;
            }
        };
        const onEnd = (e) => {
            if (!e.touches.length) unhook();
            if (st.g) {
                if (e.touches.length < 2) { st.g = null; if (st.raf) { cancelAnimationFrame(st.raf); st.raf = 0; } }
                return;
            }
            const tp = st.tap;
            st.tap = null;
            if (!tp || e.touches.length || !tp.ok || performance.now() - tp.t > 250) { st.last = null; return; }
            const prev = st.last;
            if (prev && tp.t - prev.t < 320 && Math.hypot(tp.x - prev.x, tp.y - prev.y) < 30) {
                e.preventDefault();
                st.last = null;
                api.reset();
                badge(st, api.get());
                return;
            }
            st.last = tp;
        };
        sc.addEventListener('touchstart', onStart, { passive: false });
        st.off = () => {
            sc.removeEventListener('touchstart', onStart);
            unhook();
            clearTimeout(st.bt);
            if (st.raf) cancelAnimationFrame(st.raf);
            if (st.mo) st.mo.disconnect();
        };
        cur = st;
        // Процент на кнопке в шапке повторяет значение в капсуле.
        const v = host.querySelector('.tpo-zoom .tpo-zoom__v');
        if (v) { st.mo = new MutationObserver(() => sync()); st.mo.observe(v, { childList: true, characterData: true, subtree: true }); }
        sync();
        return () => { if (cur === st) detach(); };
    }
    function detach() {
        const st = cur;
        cur = null;
        if (st) st.off();
        sync();
    }

    // Документ сменился (текст, картинка) без явного detach — прячем кнопку.
    function watch() {
        const r = $('text-preview-render'), p = panel();
        if (!r || !p) return;
        headBtn();
        let q = 0;
        new MutationObserver(() => {
            if (q) return;
            q = requestAnimationFrame(() => { q = 0; if (cur && !cur.host.isConnected) detach(); else sync(); });
        }).observe(r, { childList: true });
        new MutationObserver(() => { if (!p.classList.contains('open')) setMenu(false); })
            .observe(p, { attributes: true, attributeFilter: ['class'] });
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', watch, { once: true });
    else watch();

    window.PreviewPinch = { attach, detach, setMenu };
})();
