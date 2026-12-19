/**
 * FileTiles — квадратные плитки вложений (130×130).
 *
 * Превью рендерится внутри квадрата, подпись лежит поверх нижнего края,
 * рамок нет. Один рендер для полосы ввода (FileAttach) и для истории
 * сообщений пользователя (app.js _renderMessageFiles).
 *
 *   tileHtml(file, opts)       — HTML одной плитки
 *   groupHtml(files, opts)     — блок .fa-message-files с плитками
 *   enhanceScroller(host, o)   — горизонтальная прокрутка + стрелки, вернёт track
 *   trackOf(host)              — контейнер, в который кладутся плитки
 *   stopAudioFor(el)           — остановить звук, если он играет внутри el
 *
 * file = { name, size?, type?, url?, dlUrl? }
 * Клики делегированы: картинка/видео → лайтбокс с перелистыванием по
 * соседним плиткам, аудио → проигрывание в самой плитке, документ → скачать.
 */
(() => {
    'use strict';
    if (window.FileTiles) return;

    const EXT_LABEL = {
        pdf: 'PDF', docx: 'DOC', doc: 'DOC', xlsx: 'XLS', xls: 'XLS', csv: 'CSV',
        pptx: 'PPT', ppt: 'PPT', txt: 'TXT', md: 'MD',
        png: 'PNG', jpg: 'JPG', jpeg: 'JPG', gif: 'GIF', webp: 'WEBP', svg: 'SVG',
        mp4: 'MP4', mov: 'MOV', avi: 'AVI', webm: 'WEBM',
        mp3: 'MP3', wav: 'WAV', ogg: 'OGG', m4a: 'M4A', flac: 'FLAC', opus: 'OPUS', aac: 'AAC',
        zip: 'ZIP', rar: 'RAR', '7z': '7Z',
        json: 'JSON', xml: 'XML', html: 'HTML', py: 'PY', js: 'JS', ts: 'TS', css: 'CSS',
    };
    const EXT_COLOR = {
        pdf: 'red', doc: 'blue', docx: 'blue', xls: 'green', xlsx: 'green', csv: 'green',
        ppt: 'orange', pptx: 'orange', zip: 'gray', rar: 'gray', '7z': 'gray',
        json: 'yellow', xml: 'yellow', py: 'teal', js: 'yellow', ts: 'blue', css: 'purple',
    };
    const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'avif', 'ico']);
    const VIDEO_EXTS = new Set(['mp4', 'webm', 'mov', 'm4v', 'ogv', 'avi', 'mkv']);
    const AUDIO_EXTS = new Set(['mp3', 'mpga', 'wav', 'wave', 'ogg', 'oga', 'opus', 'm4a', 'aac', 'flac', 'weba', 'aif', 'aiff']);
    const OPEN_IN_TAB_EXTS = new Set(['pdf', 'txt']);

    const IC = {
        play: '<svg class="fa-tile__ic fa-tile__ic--play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.2c0-1.1 1.2-1.8 2.2-1.2l9.6 6c.9.6.9 1.9 0 2.4l-9.6 6c-1 .6-2.2-.1-2.2-1.2V5.2Z" fill="currentColor"/></svg>',
        pause: '<svg class="fa-tile__ic fa-tile__ic--pause" viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="5" width="4" height="14" rx="1.6" fill="currentColor"/><rect x="13.5" y="5" width="4" height="14" rx="1.6" fill="currentColor"/></svg>',
        close: '<svg viewBox="0 0 14 14" fill="none" aria-hidden="true"><path d="M3 3l8 8M11 3L3 11" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
        left: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M14.5 6l-6 6 6 6" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        right: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M9.5 6l6 6-6 6" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    };

    const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const extOf = (name) => {
        const n = String(name || '');
        const i = n.lastIndexOf('.');
        return i > 0 ? n.slice(i + 1).toLowerCase() : '';
    };

    function kindOf(name, mime) {
        const ext = extOf(name);
        const m = String(mime || '').toLowerCase();
        if (m.startsWith('image/') || IMAGE_EXTS.has(ext)) return 'image';
        if (m.startsWith('video/') || VIDEO_EXTS.has(ext)) return 'video';
        if (m.startsWith('audio/') || AUDIO_EXTS.has(ext)) return 'audio';
        return 'doc';
    }
    const labelOf = (name) => {
        const e = extOf(name);
        return EXT_LABEL[e] || (e ? e.toUpperCase().slice(0, 4) : 'FILE');
    };
    function colorOf(name, kind) {
        if (kind === 'image' || kind === 'video') return 'purple';
        if (kind === 'audio') return 'teal';
        return EXT_COLOR[extOf(name)] || 'gray';
    }
    function fmtSize(bytes) {
        const b = Number(bytes);
        if (!isFinite(b) || b <= 0) return '';
        if (b < 1024) return `${b} Б`;
        if (b < 1024 * 1024) return b < 10 * 1024 ? `${(b / 1024).toFixed(1).replace('.', ',')} КБ` : `${Math.round(b / 1024)} КБ`;
        return `${(b / 1024 / 1024).toFixed(b < 10 * 1024 * 1024 ? 1 : 0)} МБ`;
    }
    function tileHtml(file, opts = {}) {
        const f = file || {};
        const name = String(f.name || 'файл');
        const url = String(f.url || '');
        let kind = kindOf(name, f.type);
        if (kind !== 'doc' && !url) kind = 'doc';
        const color = colorOf(name, kind);
        const label = labelOf(name);
        const meta = [label, fmtSize(f.size)].filter(Boolean).join(' · ');

        let media;
        if (kind === 'image') {
            media = `<img class="fa-tile__img" src="${esc(url)}" alt="" loading="lazy" decoding="async" draggable="false">`;
        } else if (kind === 'video') {
            media = `<video class="fa-tile__video" src="${esc(url)}#t=0.1" preload="metadata" muted playsinline disablepictureinpicture tabindex="-1"></video><span class="fa-tile__badge">${IC.play}</span>`;
        } else if (kind === 'audio') {
            media = `<span class="fa-tile__audio"><button class="fa-tile__play fa-audio-play" type="button" tabindex="-1" aria-label="Воспроизвести">${IC.play}${IC.pause}</button>`
                + `<canvas class="fa-tile__viz fa-audio-viz" role="slider" tabindex="0" aria-label="Перемотка: ${esc(name)}" aria-valuemin="0" aria-valuemax="0" aria-valuenow="0" aria-valuetext="0:00 из 0:00"></canvas></span>`;
        } else {
            media = `<span class="fa-tile__label">${esc(label)}</span>`;
        }

        const cls = ['fa-chip', `fa-chip--${color}`, 'fa-tile', `fa-tile--${kind}`];
        if (opts.readonly) cls.push('fa-chip--readonly');
        if (opts.enter) cls.push('fa-tile--enter');
        const idxAttr = opts.idx != null ? ` data-idx="${Number(opts.idx)}"` : '';
        const attrs = [
            `class="${cls.join(' ')}"`, 'role="button"', 'tabindex="0"',
            `title="${esc(name)}"`, `data-kind="${kind}"`, `data-name="${esc(name)}"`,
            `data-url="${esc(url)}"`, `data-meta="${esc(meta)}"`,
        ];
        if (f.type) attrs.push(`data-mime="${esc(f.type)}"`);
        if (f.dlUrl) attrs.push(`data-dl-url="${esc(f.dlUrl)}"`);
        if (f.nofile) attrs.push('data-nofile="1"');
        if (kind === 'audio') attrs.push(`data-audio-url="${esc(url)}"`, `data-audio-name="${esc(name)}"`);
        const metaHtml = kind === 'audio'
            ? `<span class="fa-tile__meta"><span class="fa-tile__meta-txt">${esc(meta)}</span><span class="fa-tile__time"><b class="cur">0:00</b><span class="fa-audio-dur"> / 0:00</span></span></span>`
            : `<span class="fa-tile__meta">${esc(meta)}</span>`;
        const removeBtn = opts.removable
            ? `<button class="fa-chip__remove" type="button" aria-label="Убрать ${esc(name)}"${idxAttr}>${IC.close}</button>`
            : '';
        return `<div ${attrs.join(' ')}${idxAttr}><span class="fa-tile__media">${media}</span>`
            + `<span class="fa-tile__cap"><span class="fa-chip__name">${esc(name)}</span>${metaHtml}</span>`
            + `${removeBtn}</div>`;
    }

    function groupHtml(files, opts = {}) {
        const list = Array.isArray(files) ? files : [];
        if (!list.length) return '';
        const tiles = list.map((f) => tileHtml(f, { readonly: true, ...opts })).join('');
        return `<div class="fa-message-files fa-tiles"><div class="fa-tiles__track">${tiles}</div></div>`;
    }

    /* ── Горизонтальная прокрутка ─────────────────────────────── */
    const trackOf = (host) => (host && host.__faTiles && host.__faTiles.track) || host;

    function enhanceScroller(host, opts = {}) {
        if (!host) return null;
        if (host.__faTiles) { host.__faTiles.update(); return host.__faTiles.track; }
        host.classList.add('fa-tiles');
        let track = host.querySelector(':scope > .fa-tiles__track');
        if (!track) {
            track = document.createElement('div');
            track.className = 'fa-tiles__track';
            Array.from(host.children).forEach((ch) => track.appendChild(ch));
            host.appendChild(track);
        }
        const mk = (dir) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.tabIndex = -1;
            b.className = `fa-tiles__nav fa-tiles__nav--${dir}`;
            b.setAttribute('aria-label', dir === 'prev' ? 'Прокрутить влево' : 'Прокрутить вправо');
            b.innerHTML = dir === 'prev' ? IC.left : IC.right;
            b.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                const step = Math.max(140, Math.round(track.clientWidth * 0.8));
                track.scrollBy({ left: dir === 'prev' ? -step : step, behavior: 'smooth' });
            });
            host.appendChild(b);
        };
        mk('prev');
        mk('next');

        const update = () => {
            const max = track.scrollWidth - track.clientWidth;
            const over = max > 2;
            host.classList.toggle('is-overflow', over);
            host.classList.toggle('has-prev', over && track.scrollLeft > 2);
            host.classList.toggle('has-next', over && track.scrollLeft < max - 2);
        };
        track.addEventListener('scroll', update, { passive: true });
        if (opts.wheel) {
            // В полосе ввода вертикальное колесо листает плитки по горизонтали.
            track.addEventListener('wheel', (e) => {
                if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
                if (track.scrollWidth - track.clientWidth <= 2) return;
                e.preventDefault();
                track.scrollLeft += e.deltaY;
            }, { passive: false });
        }
        try { new ResizeObserver(update).observe(track); } catch (_) {}
        try { new MutationObserver(() => requestAnimationFrame(update)).observe(track, { childList: true }); } catch (_) {}
        host.__faTiles = { track, update };
        requestAnimationFrame(update);
        return track;
    }

    /* ── Пейджер чипов агента: блоки по N, горизонтальный scroll-snap ── */
    function pager(chips, size = 3) {
        const root = document.createElement('div');
        root.className = 'fa-pager';
        const track = document.createElement('div');
        track.className = 'fa-pager__track';
        const pages = [];
        for (let i = 0; i < chips.length; i += size) {
            const page = document.createElement('div');
            page.className = 'fa-pager__page';
            chips.slice(i, i + size).forEach((c) => page.appendChild(c));
            track.appendChild(page);
            pages.push(page);
        }
        root.appendChild(track);

        const total = chips.length;
        const foot = document.createElement('div');
        foot.className = 'fa-pager__foot';
        const mkNav = (dir) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = `fa-pager__nav fa-pager__nav--${dir}`;
            b.setAttribute('aria-label', dir === 'prev' ? 'Предыдущие файлы' : 'Следующие файлы');
            b.innerHTML = dir === 'prev' ? IC.left : IC.right;
            b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); go(cur + (dir === 'prev' ? -1 : 1)); });
            return b;
        };
        const prev = mkNav('prev');
        const next = mkNav('next');
        const dots = document.createElement('div');
        dots.className = 'fa-pager__dots';
        const dotEls = pages.map((_, i) => {
            const d = document.createElement('button');
            d.type = 'button';
            d.className = 'fa-pager__dot';
            d.setAttribute('aria-label', `Страница ${i + 1}`);
            d.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); go(i); });
            dots.appendChild(d);
            return d;
        });
        const count = document.createElement('span');
        count.className = 'fa-pager__count';
        foot.append(prev, dots, next, count);
        root.appendChild(foot);

        let cur = 0;
        const sync = () => {
            const w = track.clientWidth || 1;
            cur = Math.max(0, Math.min(pages.length - 1, Math.round(track.scrollLeft / w)));
            dotEls.forEach((d, i) => d.classList.toggle('is-on', i === cur));
            prev.disabled = cur === 0;
            next.disabled = cur === pages.length - 1;
            const from = cur * size + 1;
            const to = Math.min(total, from + size - 1);
            count.textContent = `${from}–${to} из ${total}`;
            // Высота трека = высота текущей страницы (последняя может быть короче).
            track.style.height = pages[cur].offsetHeight ? pages[cur].offsetHeight + 'px' : '';
        };
        const go = (i) => {
            i = Math.max(0, Math.min(pages.length - 1, i));
            track.scrollTo({ left: i * track.clientWidth, behavior: 'smooth' });
        };
        let raf = 0;
        track.addEventListener('scroll', () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(sync); }, { passive: true });
        try { new ResizeObserver(() => sync()).observe(track); } catch (_) {}
        pages.forEach((p) => { try { new ResizeObserver(() => sync()).observe(p); } catch (_) {} });
        requestAnimationFrame(sync);
        sync();
        return root;
    }

    /* ── Затухание краёв горизонтального ряда: классы is-ov-l / is-ov-r, пока есть куда скроллить ── */
    function edgeFade(el) {
        if (!el || el._edgeFade) return el;
        el._edgeFade = true;
        const upd = () => {
            const max = el.scrollWidth - el.clientWidth;
            el.classList.toggle('is-ov-l', max > 1 && el.scrollLeft > 1);
            el.classList.toggle('is-ov-r', max > 1 && el.scrollLeft < max - 1);
        };
        el.addEventListener('scroll', upd, { passive: true });
        try { new ResizeObserver(upd).observe(el); } catch (_) {}
        requestAnimationFrame(upd);
        return el;
    }

    /* ── Аудио внутри плитки: тот же матричный визуализатор, что у fa-audio-viz ── */
    function bindAudioTile(t) {
        if (!t) return null;
        if (t.dataset.audioBound === '1') return t._audioState || null;
        const anim = window.ChatAnimations;
        if (!anim || typeof anim.bindAudioChip !== 'function') return null;
        anim.bindAudioChip(t);
        const s = t._audioState;
        if (s && s.audio) {
            s.audio.addEventListener('play', () => t.classList.add('fa-tile--active'));
            s.audio.addEventListener('error', () => {
                if (!s.audio.getAttribute('src') || !t.isConnected) return;
                try { s.setPlaying(false); } catch (_) {}
                t.classList.remove('fa-tile--active');
                t.classList.add('fa-tile--broken');
                const txt = t.querySelector('.fa-tile__meta-txt');
                if (txt) txt.textContent = 'Файл недоступен';
            });
        }
        return s || null;
    }
    function bindAudioTiles(root) {
        const scope = root && root.querySelectorAll ? root : document;
        if (scope.matches && scope.matches('.fa-tile--audio')) bindAudioTile(scope);
        scope.querySelectorAll('.fa-tile--audio:not([data-audio-bound="1"])').forEach(bindAudioTile);
    }
    function stopAudioFor(el) {
        if (!el) return;
        const tiles = el.matches && el.matches('.fa-tile--audio')
            ? [el]
            : Array.from(el.querySelectorAll ? el.querySelectorAll('.fa-tile--audio') : []);
        tiles.forEach((t) => {
            const s = t._audioState;
            if (s && s.playing) { try { s.setPlaying(false); } catch (_) {} }
        });
    }
    function toggleTileAudio(t) {
        const s = bindAudioTile(t);
        if (s && typeof s.setPlaying === 'function') s.setPlaying(!s.playing);
    }
    if (typeof MutationObserver === 'function') {
        const mo = new MutationObserver((list) => {
            for (const m of list) {
                for (const n of m.addedNodes) if (n.nodeType === 1) bindAudioTiles(n);
            }
        });
        const start = () => { bindAudioTiles(document); mo.observe(document.body, { childList: true, subtree: true }); };
        if (document.body) start(); else document.addEventListener('DOMContentLoaded', start, { once: true });
    }

    /* ── Лайтбокс для картинок/видео ──────────────────────────── */
    function openLightbox(t) {
        const scope = t.closest('.fa-tiles__track') || t.parentElement || document;
        const tiles = Array.from(scope.querySelectorAll('.fa-tile[data-kind="image"], .fa-tile[data-kind="video"]'));
        const items = tiles.map((x) => ({
            isVideo: x.dataset.kind === 'video',
            url: x.dataset.url,
            dlUrl: x.dataset.dlUrl || x.dataset.url,
            name: x.dataset.name || '',
            imageKey: null,
        }));
        const idx = Math.max(0, tiles.indexOf(t));
        const app = window.__catchpmApp;
        if (app && typeof app._openMediaLightbox === 'function') {
            app._openMediaLightbox(items, idx);
        } else if (items[idx]) {
            window.open(items[idx].url, '_blank', 'noopener');
        }
    }

    function downloadDoc(t) {
        const url = t.dataset.dlUrl || t.dataset.url;
        if (!url) return;
        const name = t.dataset.name || '';
        if (url.startsWith('blob:') && OPEN_IN_TAB_EXTS.has(extOf(name))) {
            window.open(url, '_blank', 'noopener');
            return;
        }
        const a = document.createElement('a');
        a.href = url;
        a.download = name;
        a.rel = 'noopener';
        document.body.appendChild(a);
        a.click();
        a.remove();
    }

    /* ── Превью текстовых файлов в правой панели (#text-preview-panel) ── */
    const PV_MD = new Set(['md', 'markdown', 'mdx']);
    const PV_JSON = new Set(['json', 'jsonl', 'ndjson', 'geojson', 'ipynb']);
    const PV_CSV = new Set(['csv', 'tsv']);
    const PV_HTML = new Set(['html', 'htm']);
    // CSP для srcdoc: инлайн-скрипты и стили документа, шрифты Google Fonts, картинки data:/blob:.
    // Остальная сеть (fetch, XHR, внешние скрипты) закрыта.
    const PV_HTML_CSP = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        + 'script-src \'unsafe-inline\'; style-src \'unsafe-inline\' https://fonts.googleapis.com; '
        + 'font-src data: https://fonts.gstatic.com; img-src data: blob:; media-src data: blob:">';
    // Документ «на весь экран»: height: 100vh / 100dvh (min-height и max-height не считаются).
    const PV_SLIDE_RE = /(?<![-\w])height\s*:\s*100d?vh/i;
    // Холст фиксированного размера: html/body { width: 1920px; height: 1080px }. Такой документ
    // всегда вписываем по ширине панели, иначе в iframe виден только левый верхний угол.
    function fixedCanvas(html) {
        const css = (html.match(/<style\b[^>]*>([\s\S]*?)<\/style>/gi) || []).join('\n').replace(/url\([^)]*\)/gi, '');
        const re = /(?:^|[}\s,])(?:html|body)\b[^{}]*\{([^}]*)\}/gi;
        let m;
        while ((m = re.exec(css))) {
            const w = /(?<![-\w])width\s*:\s*(\d{3,5})px/i.exec(m[1]), h = /(?<![-\w])height\s*:\s*(\d{3,5})px/i.exec(m[1]);
            if (w && h && +w[1] >= 300 && +h[1] >= 200) return { w: +w[1], h: +h[1] };
        }
        return null;
    }
    // CSP ставим внутрь <head>: meta перед <!DOCTYPE> переводит документ в quirks mode.
    function withCsp(html) {
        const m = /<head\b[^>]*>/i.exec(html) || /<!doctype[^>]*>/i.exec(html);
        if (!m) return PV_HTML_CSP + html;
        const at = m.index + m[0].length;
        return html.slice(0, at) + PV_HTML_CSP + html.slice(at);
    }
    const PV_CODE = {
        py: 'python', js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript',
        ts: 'typescript', tsx: 'typescript', css: 'css', scss: 'scss', less: 'less',
        sql: 'sql', sh: 'bash', bash: 'bash', zsh: 'bash', yml: 'yaml', yaml: 'yaml',
        toml: 'ini', ini: 'ini', cfg: 'ini', conf: 'ini', env: 'bash', xml: 'xml',
        go: 'go', rs: 'rust', java: 'java', kt: 'kotlin', c: 'c', h: 'c', cpp: 'cpp',
        hpp: 'cpp', cs: 'csharp', php: 'php', rb: 'ruby', swift: 'swift', lua: 'lua',
        r: 'r', diff: 'diff', patch: 'diff', dockerfile: 'dockerfile', makefile: 'makefile',
        vue: 'xml', svelte: 'xml', graphql: 'graphql', proto: 'protobuf',
    };
    const PV_TEXT = new Set(['txt', 'log', 'text', 'rst', 'tex', 'srt', 'vtt', 'gitignore', 'editorconfig']);
    const PV_MAX_BYTES = 2 * 1024 * 1024;
    const PV_PDF_MAX_BYTES = 60 * 1024 * 1024;
    // Офисные форматы: файл целиком, рендер в браузере (office-preview.js, библиотеки лениво).
    const PV_OFFICE = { docx: 'docx', docm: 'docx', xlsx: 'xlsx', xlsm: 'xlsx', pptx: 'pptx', pptm: 'pptx' };
    const PV_OFFICE_MIME = {
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation': 'pptx',
    };
    const PV_OFFICE_MAX_BYTES = 30 * 1024 * 1024;
    const isOffice = (type) => type === 'docx' || type === 'xlsx' || type === 'pptx';
    // Ноутбук с картинками весит мегабайты из-за base64 в outputs, обрезанный JSON не разбирается.
    const PV_MAX_BYTES_EXT = { ipynb: 25 * 1024 * 1024 };
    const pvMaxBytes = (name) => PV_MAX_BYTES_EXT[extOf(name)] || PV_MAX_BYTES;
    const PV_HL_MAX = 200 * 1024;
    const PV_CSV_ROWS = 500;

    // Тип превью файла: pdf | docx | xlsx | pptx | md | json | csv | html | code | text | null (рендерить нечего).
    function previewTypeOf(name, mime) {
        const n = String(name || '').toLowerCase();
        const base = n.split('/').pop();
        let ext = extOf(base);
        if (!ext && (base === 'dockerfile' || base === 'makefile')) ext = base;
        if (!ext && base.startsWith('.')) ext = base.slice(1);
        const m = String(mime || '').toLowerCase();
        if ((ext === 'pdf' || m === 'application/pdf') && window.TPView) return 'pdf';
        if (window.OfficePreview) {
            const off = PV_OFFICE[ext] || (!ext && PV_OFFICE_MIME[m]);
            if (off) return off;
        }
        if (PV_MD.has(ext)) return 'md';
        if (PV_JSON.has(ext)) return 'json';
        if (PV_CSV.has(ext)) return 'csv';
        if (PV_HTML.has(ext)) return 'html';
        if (Object.prototype.hasOwnProperty.call(PV_CODE, ext)) return 'code';
        if (PV_TEXT.has(ext)) return 'text';
        if (m === 'text/markdown') return 'md';
        if (m === 'application/json') return 'json';
        if (m === 'text/csv') return 'csv';
        if (m.startsWith('text/')) return 'text';
        return null;
    }
    const PV_HAS_RENDER = new Set(['md', 'json', 'csv', 'html']);

    function hl(text, lang) {
        const h = window.hljs;
        if (h && lang && text.length <= PV_HL_MAX && h.getLanguage && h.getLanguage(lang)) {
            try { return h.highlight(text, { language: lang, ignoreIllegals: true }).value; } catch (_) {}
        }
        return esc(text);
    }

    function pvEls() {
        return {
            panel: document.getElementById('text-preview-panel'),
            body: document.getElementById('text-preview-body'),
            render: document.getElementById('text-preview-render'),
            title: document.getElementById('text-preview-title'),
            modes: document.getElementById('text-preview-modes'),
            note: document.getElementById('text-preview-note'),
        };
    }
    // Кнопка «Скачать» всегда зафиксирована в шапке text-preview-header.
    // Shared panel must live in the source view, not the hidden Agent tab.
    let previewHostObserver = null;
    function mountPreviewFor(source) {
        const panel = document.getElementById('text-preview-panel');
        const host = source?.closest('.view') || document.querySelector('.view:not(.hidden)')
            || document.getElementById('view-agent');
        if (!panel || !host) return;
        if (previewHostObserver) previewHostObserver.disconnect();
        if (panel.parentElement !== host) {
            window.TPView?.setWide(false);
            host.appendChild(panel); // preserve existing controls and their handlers
        }
        previewHostObserver = new MutationObserver(() => {
            if (!host.classList.contains('hidden') || !panel.classList.contains('open')) return;
            const app = window.__catchpmApp;
            if (app?.closeTextPreview) app.closeTextPreview();
            else {
                exitFilePreview();
                panel.classList.remove('open');
                panel.setAttribute('aria-hidden', 'true');
                panel.setAttribute('inert', '');
                window.TPView?.setWide(false);
            }
        });
        previewHostObserver.observe(host, { attributes: true, attributeFilter: ['class'] });
    }

    function placeDlBtn() {
        const a = document.getElementById('text-preview-dl');
        const head = document.querySelector('#text-preview-panel .text-preview-header');
        if (!a || !head) return;
        const close = document.getElementById('text-preview-close');
        if (a.parentElement !== head) head.insertBefore(a, close || null);
    }
    const TPV = () => window.TPView || null;
    function linesOf(text) {
        if (!text) return 0;
        const n = text.split('\n').length;
        return text.endsWith('\n') ? n - 1 : n;
    }
    function fileMeta() {
        const size = fmtSize(FP.totalSize);
        if (FP.type === 'pdf') return [FP.pages ? `${FP.pages} стр.` : '', size].filter(Boolean).join(' · ');
        if (isOffice(FP.type)) return [FP.officeMeta || '', size].filter(Boolean).join(' · ');
        if (FP.type === 'html') return size;
        // JSON показывается отформатированным: число строк исходника (часто 1) только путает
        if (FP.type === 'json') return size;
        if (!FP.loaded) return size;
        const n = linesOf(FP.text);
        const tv = TPV();
        const ln = tv ? `${n} ${tv.plural(n, 'строка', 'строки', 'строк')}` : `${n} стр`;
        return [ln, size].filter(Boolean).join(' · ');
    }
    function syncHead() {
        const tv = TPV();
        if (!tv) return;
        if (!FP.type) { tv.head(null); return; }
        tv.head({ name: FP.name, type: FP.type, label: labelOf(FP.name), color: colorOf(FP.name, 'doc'), meta: fileMeta() });
    }
    function setNote(text, isErr) {
        const { note } = pvEls();
        if (!note) return;
        note.hidden = !text;
        note.textContent = text || '';
        note.classList.toggle('is-error', !!isErr);
    }

    const FP = { token: 0, tile: null, type: null, text: '', loaded: false, truncated: false, totalSize: 0, name: '', modePref: {}, textChip: null, textMode: 'raw' };

    // Состояние файлового превью для модулей-надстроек (doc-edit.js).
    function emitFp(phase) {
        try { document.dispatchEvent(new CustomEvent('filepreview:state', { detail: { phase } })); } catch (_) {}
    }
    function currentFile() {
        if (!FP.tile || !FP.type) return null;
        const t = FP.tile;
        return {
            tile: t, name: FP.name, type: FP.type, text: FP.text, loaded: FP.loaded,
            truncated: FP.truncated, totalSize: FP.totalSize,
            url: t.dataset.url || '', dlUrl: t.dataset.dlUrl || '', mime: t.dataset.mime || '',
            isLocal: t._faFile instanceof Blob,
        };
    }

    function exitFilePreview(opts = {}) {
        const { panel, body, render, modes } = pvEls();
        if (FP.tile) FP.tile.classList.remove('is-preview-open');
        const wasFile = !!(panel && panel.classList.contains('text-preview-panel--file'));
        const wasTextChip = !!FP.textChip;
        FP.token++;
        FP.tile = null; FP.type = null; FP.text = ''; FP.loaded = false;
        FP.textChip = null; FP.textMode = 'raw'; FP.pages = 0; FP.officeMeta = '';
        TPV()?.closePdf();
        window.OfficePreview?.close();
        emitFp('exit');
        if (!wasFile && !wasTextChip) return;
        const tok = FP.token;
        const reset = () => {
            if (tok !== FP.token) return; // за это время открыли что-то новое
            panel.classList.remove('text-preview-panel--file');
            if (body) {
                body.setAttribute('contenteditable', 'true');
                body.setAttribute('aria-label', 'Редактируемый текст');
                body.hidden = false;
                body.classList.remove('is-code');
                if (opts.deferred && wasFile && !wasTextChip) body.textContent = '';
            }
            if (render) { render.hidden = true; render.innerHTML = ''; render.className = 'text-preview-body text-preview-render'; }
            placeDlBtn(false);
            if (modes) modes.hidden = true;
            setNote('');
            TPV()?.head(null);
        };
        if (opts.deferred) setTimeout(reset, 300); else reset();
    }

    function sniffTextContent(raw) {
        const t = String(raw || '').trim();
        if (!t) return 'md';
        if ((t.startsWith('{') && t.endsWith('}')) || (t.startsWith('[') && t.endsWith(']'))) {
            try { JSON.parse(t); return 'json'; } catch (_) {}
        }
        if (/^<!doctype\s+html/i.test(t) || /^<html[\s>]/i.test(t)) return 'html';
        return 'md';
    }

    function renderTextChipPreview() {
        const { panel, body, render, title, modes } = pvEls();
        if (!panel || !body || !render) return;
        const mode = FP.textMode === 'preview' ? 'preview' : 'raw';
        if (modes) {
            modes.hidden = false;
            modes.querySelectorAll('[data-body-mode]').forEach((b) => {
                const on = b.dataset.bodyMode === mode;
                b.classList.toggle('is-active', on);
                b.setAttribute('aria-pressed', on ? 'true' : 'false');
            });
        }
        if (mode === 'raw') {
            panel.classList.remove('text-preview-panel--file');
            render.hidden = true;
            render.innerHTML = '';
            render.className = 'text-preview-body text-preview-render';
            body.hidden = false;
            body.setAttribute('contenteditable', 'true');
            placeDlBtn(false);
            setNote('');
            return;
        }
        const raw = String(body.innerText ?? body.textContent ?? '').replace(/\r\n/g, '\n');
        const tType = sniffTextContent(raw);
        const out = buildRendered(tType, raw, (title && title.textContent) || 'text.md');
        panel.classList.add('text-preview-panel--file');
        placeDlBtn(true);
        body.hidden = true;
        render.className = `text-preview-body text-preview-render text-preview-render--${out.cls}`;
        render.hidden = false;
        if (out.node) { render.innerHTML = ''; render.appendChild(out.node); } else render.innerHTML = out.html;
        if (out.after) out.after(render);
        setNote(out.note || '', !!out.err);
        render.scrollTop = 0;
    }

    function enterTextChipPreview(chipEl) {
        mountPreviewFor(chipEl);
        exitFilePreview();
        FP.textChip = chipEl || true;
        FP.textMode = 'raw';
        renderTextChipPreview();
    }

    function pvSource(t) {
        const file = t && t._faFile;
        if (file instanceof Blob) return { blob: file };
        const url = (t && (t.dataset.url || t.dataset.dlUrl)) || '';
        return { url };
    }

    async function openFilePreview(t) {
        const type = previewTypeOf(t.dataset.name, t.dataset.mime);
        if (!type) return false;
        const { panel, body, render, title, modes } = pvEls();
        if (!panel || !body || !render) return false;
        mountPreviewFor(t);
        const app = window.__catchpmApp;
        // Закрыть чип вставленного текста, если он был открыт в панели.
        if (app && app._activePreviewChipEl) {
            app._activePreviewChipEl.classList.remove('is-preview-open');
            app._activePreviewChipEl = null;
            app._activePreviewChipId = null;
        }
        if (FP.tile && FP.tile !== t) FP.tile.classList.remove('is-preview-open');
        const tok = ++FP.token;
        FP.tile = t; FP.type = type; FP.text = ''; FP.loaded = false;
        FP.textChip = null; FP.textMode = 'raw';
        FP.truncated = false; FP.totalSize = 0; FP.name = t.dataset.name || 'файл'; FP.pages = 0; FP.officeMeta = '';
        TPV()?.closePdf();
        window.OfficePreview?.close();
        t.classList.add('is-preview-open');

        panel.classList.add('text-preview-panel--file');
        placeDlBtn(true);
        body.setAttribute('contenteditable', 'false');
        body.setAttribute('aria-label', 'Содержимое файла');
        if (title) title.textContent = FP.name;
        syncHead();
        if (modes) modes.hidden = !PV_HAS_RENDER.has(type);
        syncModeBtns();
        render.hidden = true; render.innerHTML = '';
        body.hidden = false; body.classList.remove('is-code');
        const SK = window.Skeleton;
        if (SK) body.innerHTML = (type === 'pdf' || type === 'docx' || type === 'pptx') ? SK.pdf() : (type === 'md' || type === 'html' || type === 'xlsx') ? SK.doc() : SK.code();
        else body.textContent = 'Загружаю…';
        setNote('');
        panel.inert = false;
        panel.classList.add('open');
        panel.setAttribute('aria-hidden', 'false');
        emitFp('open');

        if (type === 'pdf') return openPdfPreview(t, tok);
        if (isOffice(type)) return openOfficePreview(t, tok, type);

        let text = '';
        const maxBytes = pvMaxBytes(FP.name);
        FP.maxBytes = maxBytes;
        try {
            const src = pvSource(t);
            let blob = src.blob || null;
            if (!blob) {
                if (!src.url) throw new Error('нет ссылки на файл');
                const headers = src.url.startsWith('blob:') ? {} : { Range: `bytes=0-${maxBytes - 1}` };
                const r = await fetch(src.url, { headers, credentials: 'same-origin' });
                if (!r.ok) throw new Error(`HTTP ${r.status}`);
                const cr = r.headers.get('Content-Range');
                const m = cr && cr.match(/\/(\d+)\s*$/);
                blob = await r.blob();
                FP.totalSize = m ? Number(m[1]) : blob.size;
            } else {
                FP.totalSize = blob.size;
            }
            if (blob.size > maxBytes) blob = blob.slice(0, maxBytes);
            FP.truncated = FP.totalSize > maxBytes;
            text = await blob.text();
        } catch (err) {
            if (tok !== FP.token) return true;
            body.textContent = '';
            setNote(`Не удалось загрузить файл: ${err && err.message ? err.message : err}`, true);
            return true;
        }
        if (tok !== FP.token) return true;
        if (text.slice(0, 4096).includes('\u0000')) {
            body.textContent = '';
            if (modes) modes.hidden = true;
            setNote('Похоже на бинарный файл, текстовое превью недоступно.', true);
            return true;
        }
        FP.text = text.replace(/\r\n/g, '\n');
        FP.loaded = true;
        syncHead();
        renderFilePreview();
        body.scrollTop = 0; render.scrollTop = 0;
        emitFp('loaded');
        return true;
    }

    // PDF: файл целиком (без Range), рендер через pdf.js — подгружается только здесь.
    async function openPdfPreview(t, tok) {
        const { body, render } = pvEls();
        const fail = (msg) => {
            if (tok !== FP.token) return true;
            body.hidden = false; body.textContent = '';
            render.hidden = true; render.innerHTML = '';
            setNote(msg, true);
            return true;
        };
        let buf;
        try {
            const src = pvSource(t);
            let blob = src.blob || null;
            if (!blob) {
                if (!src.url) throw new Error('нет ссылки на файл');
                const r = await fetch(src.url, { credentials: 'same-origin' });
                if (!r.ok) throw new Error(`HTTP ${r.status}`);
                const len = Number(r.headers.get('Content-Length') || 0);
                if (len > PV_PDF_MAX_BYTES) throw new Error(`файл больше ${fmtSize(PV_PDF_MAX_BYTES)}, скачайте его`);
                blob = await r.blob();
            }
            if (blob.size > PV_PDF_MAX_BYTES) throw new Error(`файл больше ${fmtSize(PV_PDF_MAX_BYTES)}, скачайте его`);
            FP.totalSize = blob.size;
            buf = new Uint8Array(await blob.arrayBuffer());
        } catch (err) {
            return fail(`Не удалось загрузить файл: ${err && err.message ? err.message : err}`);
        }
        if (tok !== FP.token) return true;
        body.hidden = true; body.textContent = '';
        render.className = 'text-preview-body text-preview-render text-preview-render--pdf';
        render.hidden = false;
        syncHead();
        try {
            const res = await TPV().pdf(render, buf);
            if (tok !== FP.token || !res) return true;
            FP.pages = res.pages;
        } catch (err) {
            return fail(`PDF не открылся: ${err && err.message ? err.message : err}`);
        }
        FP.loaded = true;
        syncHead();
        emitFp('loaded');
        return true;
    }

    // DOCX / XLSX / PPTX: файл целиком, рендер в office-preview.js (библиотеки грузятся здесь, при первом открытии).
    async function openOfficePreview(t, tok, type) {
        const { body, render } = pvEls();
        const fail = (msg) => {
            if (tok !== FP.token) return true;
            window.OfficePreview?.close();
            body.hidden = false; body.textContent = '';
            render.hidden = true; render.innerHTML = '';
            setNote(msg, true);
            return true;
        };
        const OP = window.OfficePreview;
        // Библиотеку начинаем грузить параллельно со скачиванием файла.
        const libP = OP.load(type).catch((err) => err);
        let buf;
        try {
            const src = pvSource(t);
            let blob = src.blob || null;
            if (!blob) {
                if (!src.url) throw new Error('нет ссылки на файл');
                const r = await fetch(src.url, { credentials: 'same-origin' });
                if (!r.ok) throw new Error(`HTTP ${r.status}`);
                const len = Number(r.headers.get('Content-Length') || 0);
                if (len > PV_OFFICE_MAX_BYTES) throw new Error(`файл больше ${fmtSize(PV_OFFICE_MAX_BYTES)}, скачайте его`);
                blob = await r.blob();
            }
            if (blob.size > PV_OFFICE_MAX_BYTES) throw new Error(`файл больше ${fmtSize(PV_OFFICE_MAX_BYTES)}, скачайте его`);
            FP.totalSize = blob.size;
            buf = await blob.arrayBuffer();
        } catch (err) {
            return fail(`Не удалось загрузить файл: ${err && err.message ? err.message : err}`);
        }
        if (tok !== FP.token) return true;
        const libErr = await libP;
        if (tok !== FP.token) return true;
        if (libErr instanceof Error) return fail(`Не удалось загрузить просмотрщик: ${libErr.message}`);
        syncHead();
        const name = { docx: 'Документ', xlsx: 'Таблица', pptx: 'Презентация' }[type];
        let res;
        try {
            // Render должен быть видимым до разбора: страницы меряются по реальной ширине панели.
            // Скелетон переносим в него, пока библиотека не заменит содержимое.
            render.className = 'text-preview-body text-preview-render text-preview-render--office';
            render.innerHTML = body.innerHTML;
            body.hidden = true; body.textContent = '';
            render.hidden = false;
            res = await OP[type](render, buf, { onNote: (text) => { if (tok === FP.token) setNote(text); } });
        } catch (err) {
            return fail(`${name} не открылся: ${err && err.message ? err.message : err}`);
        }
        if (tok !== FP.token || !res) return true;
        body.hidden = true; body.textContent = '';
        render.hidden = false;
        const pl = TPV()?.plural || ((n, a, b, c) => c);
        if (type === 'docx') FP.officeMeta = `${res.pages} стр.`;
        if (type === 'pptx') FP.officeMeta = `${res.slides} ${pl(res.slides, 'слайд', 'слайда', 'слайдов')}`;
        if (type === 'xlsx') FP.officeMeta = `${res.sheets} ${pl(res.sheets, 'лист', 'листа', 'листов')}`;
        FP.loaded = true;
        syncHead();
        emitFp('loaded');
        return true;
    }

    function curMode() {
        if (!PV_HAS_RENDER.has(FP.type)) return 'preview';
        return FP.modePref[FP.type] || 'preview';
    }
    function syncModeBtns() {
        const { modes } = pvEls();
        if (!modes) return;
        const mode = curMode();
        modes.querySelectorAll('[data-body-mode]').forEach((b) => {
            const on = b.dataset.bodyMode === mode;
            b.classList.toggle('is-active', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
    }

    function renderFilePreview() {
        const { body, render } = pvEls();
        if (!FP.loaded || !body || !render) return;
        if (FP.type === 'pdf' || isOffice(FP.type)) return; // PDF и офисные файлы рисуются один раз при открытии
        const mode = curMode();
        syncModeBtns();
        const sizeNote = FP.truncated
            ? `Показаны первые ${fmtSize(FP.maxBytes || PV_MAX_BYTES)} из ${fmtSize(FP.totalSize)}. Полный файл можно скачать.`
            : '';
        if (mode === 'raw' && PV_HAS_RENDER.has(FP.type)) {
            const cvOut = TPV()?.code(FP.text, { md: 'markdown', json: 'json', csv: '', html: 'xml' }[FP.type] || '', { size: FP.totalSize || undefined, label: FP.type.toUpperCase() });
            if (cvOut) {
                body.hidden = true; body.textContent = '';
                render.className = 'text-preview-body text-preview-render text-preview-render--cv';
                render.hidden = false;
                render.innerHTML = ''; render.appendChild(cvOut.node);
                cvOut.after();
                setNote(sizeNote);
                return;
            }
            render.hidden = true; render.innerHTML = '';
            body.hidden = false;
            body.classList.remove('is-code');
            body.textContent = FP.text;
            setNote(sizeNote);
            return;
        }
        const out = buildRendered(FP.type, FP.text, FP.name);
        body.hidden = true; body.textContent = '';
        render.className = `text-preview-body text-preview-render text-preview-render--${out.cls}`;
        render.hidden = false;
        if (out.node) { render.innerHTML = ''; render.appendChild(out.node); } else render.innerHTML = out.html;
        if (out.after) out.after(render);
        setNote([out.note, sizeNote].filter(Boolean).join(' '), !!out.err);
    }

    function sniffDelim(text, ext) {
        if (ext === 'tsv') return '\t';
        const first = text.split('\n', 1)[0] || '';
        let best = ',', bestN = 0;
        for (const d of [',', ';', '\t', '|']) {
            const n = first.split(d).length - 1;
            if (n > bestN) { best = d; bestN = n; }
        }
        return best;
    }
    function parseCsv(text, delim, maxRows) {
        const rows = [];
        let row = [], cell = '', q = false, i = 0;
        const n = text.length;
        while (i < n) {
            const c = text[i];
            if (q) {
                if (c === '"') {
                    if (text[i + 1] === '"') { cell += '"'; i += 2; continue; }
                    q = false; i++; continue;
                }
                cell += c; i++; continue;
            }
            if (c === '"' && cell === '') { q = true; i++; continue; }
            if (c === delim) { row.push(cell); cell = ''; i++; continue; }
            if (c === '\n') {
                row.push(cell); rows.push(row); row = []; cell = ''; i++;
                if (rows.length > maxRows) return { rows: rows.slice(0, maxRows), more: true };
                continue;
            }
            cell += c; i++;
        }
        if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
        const more = rows.length > maxRows;
        return { rows: more ? rows.slice(0, maxRows) : rows, more };
    }

    /* ───── Формулы LaTeX в .md ─────
       До marked формулы $$…$$, $…$, \[…\], \(…\) заменяются метками из символов
       Private Use Area, чтобы marked не превращал _ и * в курсив и не съедал \\.
       После DOMPurify метки в тексте становятся <span class="md-math">, в коде
       возвращается исходник. KaTeX (ESM, как pdf.js) грузится import() только
       если в файле нашлась хотя бы одна формула. */
    // KaTeX с jsDelivr: шрифты css тянет относительно себя, оттуда же. Версию менять в одном месте.
    const KATEX_CDN = 'https://cdn.jsdelivr.net/npm/katex@0.19.1/dist';
    const KATEX_URL = `${KATEX_CDN}/katex.mjs`;
    const KATEX_CSS = `${KATEX_CDN}/katex.min.css`;
    const MATH_MAX = 5000;            // формул на файл, остальные остаются текстом
    const MATH_INLINE_MAX = 1000;     // длина inline-формулы
    const MATH_BLOCK_MAX = 20000;     // длина блочной формулы
    const MT_A = '\uE000', MT_B = '\uE001';
    const MT_RE = /\uE000(\d+)\uE001/g;
    let katexP = null;
    function loadKatex() {
        if (!katexP) {
            if (!document.querySelector(`link[data-katex-css]`)) {
                const l = document.createElement('link');
                l.rel = 'stylesheet'; l.href = KATEX_CSS; l.dataset.katexCss = '1';
                document.head.appendChild(l);
            }
            katexP = import(KATEX_URL).then((m) => m.default || m).catch((err) => { katexP = null; throw err; });
        }
        return katexP;
    }

    const isWs = (c) => c === ' ' || c === '\t' || c === '\n' || c === '\r';
    const FENCE_RE = / {0,3}(`{3,}|~{3,})[^\n]*/y;

    function mathProtect(src) {
        const items = [];
        if (!/[$]|\\[([]/.test(src)) return { text: src, items };
        const n = src.length, out = [];
        let i = 0, last = 0;
        const put = (end, tex, display) => {
            out.push(src.slice(last, i), MT_A + items.length + MT_B);
            items.push({ tex, display, raw: src.slice(i, end) });
            i = last = end;
        };
        while (i < n && items.length < MATH_MAX) {
            const c = src[i];
            if (i === 0 || src[i - 1] === '\n') {
                FENCE_RE.lastIndex = i;
                const f = FENCE_RE.exec(src);
                if (f) {          // ```код``` — пропускаем до закрывающего забора
                    const close = new RegExp(`^ {0,3}${f[1][0] === '`' ? '`' : '~'}{${f[1].length},}[ \\t]*$`, 'm');
                    const rest = src.slice(i + f[0].length);
                    const m = close.exec(rest);
                    i = m ? i + f[0].length + m.index + m[0].length : n;
                    continue;
                }
            }
            if (c === '`') {      // `код` — пропускаем до такой же серии обратных кавычек
                let k = 1; while (src[i + k] === '`') k++;
                const ticks = '`'.repeat(k);
                let j = src.indexOf(ticks, i + k);
                while (j >= 0 && src[j + k] === '`') { let e = j; while (src[e] === '`') e++; j = src.indexOf(ticks, e); }
                i = j >= 0 ? j + k : i + k;
                continue;
            }
            if (c === '\\') {
                const d = src[i + 1];
                if (d === '(' || d === '[') {
                    const endTok = d === '(' ? '\\)' : '\\]';
                    const j = src.indexOf(endTok, i + 2);
                    const lim = d === '(' ? MATH_INLINE_MAX : MATH_BLOCK_MAX;
                    if (j > i + 2 && j - i <= lim && src.slice(i + 2, j).trim()) { put(j + 2, src.slice(i + 2, j), d === '['); continue; }
                }
                i += 2;           // \$, \`, \\ и прочие экранирования
                continue;
            }
            if (c === '$') {
                if (src[i + 1] === '$') {
                    const j = src.indexOf('$$', i + 2);
                    if (j > i + 2 && j - i <= MATH_BLOCK_MAX && src.slice(i + 2, j).trim()) { put(j + 2, src.slice(i + 2, j), true); continue; }
                    i += 2; continue;
                }
                // $…$ по правилам pandoc: после открывающего не пробел, перед закрывающим не пробел,
                // после закрывающего не цифра. Так «$5 и $10» остаются текстом.
                if (src[i + 1] && !isWs(src[i + 1])) {
                    let j = i + 1, ok = -1;
                    const lim = Math.min(n, i + MATH_INLINE_MAX);
                    while (j < lim) {
                        const ch = src[j];
                        if (ch === '\\') { j += 2; continue; }
                        if (ch === '`' || (ch === '\n' && src[j + 1] === '\n')) break;   // `код` важнее формулы
                        if (ch === '$') {
                            if (src[j + 1] === '$') break;
                            if (!isWs(src[j - 1]) && !/[0-9]/.test(src[j + 1] || '')) ok = j;
                            break;
                        }
                        j++;
                    }
                    if (ok > 0) { put(ok + 1, src.slice(i + 1, ok), false); continue; }
                }
                i++; continue;
            }
            i++;
        }
        if (!items.length) return { text: src, items };
        out.push(src.slice(last));
        return { text: out.join(''), items };
    }

    /* Широкая блочная формула скроллится по X; затухание у края показывает, что там продолжение. */
    function syncWideMath(el) {
        const max = el.scrollWidth - el.clientWidth;
        el.classList.toggle('is-wide', max > 1);
        el.classList.toggle('at-start', el.scrollLeft <= 1);
        el.classList.toggle('at-end', el.scrollLeft >= max - 1);
    }
    function markWideMath(root, jobs) {
        jobs.forEach(([sp, it]) => { if (it.display && sp.isConnected) syncWideMath(sp); });
        if (root.__mdMathScroll) return;
        root.__mdMathScroll = true;
        root.addEventListener('scroll', (e) => {
            const t = e.target;
            if (t && t.classList && t.classList.contains('md-math--block')) syncWideMath(t);
        }, { capture: true, passive: true });
    }

    function mathMount(root, items) {
        if (!items.length) return;
        const restore = (s) => s.replace(MT_RE, (m, k) => (items[+k] ? items[+k].raw : m));
        const tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        const hits = [];
        for (let t = tw.nextNode(); t; t = tw.nextNode()) if (t.nodeValue.indexOf(MT_A) >= 0) hits.push(t);
        const jobs = [];
        for (const t of hits) {
            if (t.parentElement && t.parentElement.closest('pre, code')) { t.nodeValue = restore(t.nodeValue); continue; }
            const s = t.nodeValue, frag = document.createDocumentFragment();
            let last = 0, m;
            MT_RE.lastIndex = 0;
            while ((m = MT_RE.exec(s))) {
                const it = items[+m[1]];
                if (!it) continue;
                if (m.index > last) frag.appendChild(document.createTextNode(s.slice(last, m.index)));
                const sp = document.createElement('span');
                sp.className = `md-math md-math--${it.display ? 'block' : 'inline'} is-pending`;
                sp.textContent = it.raw;
                frag.appendChild(sp);
                jobs.push([sp, it]);
                last = m.index + m[0].length;
            }
            if (last < s.length) frag.appendChild(document.createTextNode(s.slice(last)));
            t.parentNode.replaceChild(frag, t);
        }
        root.querySelectorAll('[alt], [title]').forEach((el) => {
            for (const a of ['alt', 'title']) {
                const v = el.getAttribute(a);
                if (v && v.indexOf(MT_A) >= 0) el.setAttribute(a, restore(v));
            }
        });
        if (!jobs.length) return;
        loadKatex().then((katex) => {
            let k = 0;
            const step = () => {       // порциями по ~12 мс, чтобы длинная книга не подвешивала панель
                if (!root.isConnected) return;
                const t0 = performance.now();
                while (k < jobs.length && performance.now() - t0 < 12) {
                    const [sp, it] = jobs[k++];
                    if (!sp.isConnected) continue;
                    try {
                        katex.render(it.tex, sp, {
                            displayMode: it.display, throwOnError: false, strict: 'ignore',
                            trust: false, maxExpand: 1000, maxSize: 50,
                        });
                        sp.classList.remove('is-pending');
                        if (sp.querySelector('.katex-error')) sp.classList.add('is-error');
                    } catch (_) {
                        sp.textContent = it.raw;
                        sp.classList.replace('is-pending', 'is-raw');
                    }
                }
                if (k < jobs.length) requestAnimationFrame(step);
                else markWideMath(root, jobs);
            };
            step();
        }).catch((err) => {
            console.warn('[file-tiles] KaTeX не загрузился, формулы показаны исходником', err);
            jobs.forEach(([sp]) => sp.classList.replace('is-pending', 'is-raw'));
        });
    }

    function buildRendered(type, text, name) {
        const ext = extOf(name);
        if (type === 'md') {
            let html;
            const math = mathProtect(text);
            try {
                html = window.marked ? window.marked.parse(math.text) : `<pre>${esc(text)}</pre>`;
                if (window.DOMPurify) html = window.DOMPurify.sanitize(html);
                else if (window.marked) html = `<pre>${esc(text)}</pre>`;
            } catch (_) { html = `<pre>${esc(text)}</pre>`; }
            return {
                cls: 'md', html,
                after: (root) => {
                    root.querySelectorAll('a[href]').forEach((a) => { a.target = '_blank'; a.rel = 'noopener noreferrer'; });
                    mathMount(root, math.items);
                    if (window.hljs && text.length <= PV_HL_MAX) {
                        root.querySelectorAll('pre code').forEach((c) => { try { window.hljs.highlightElement(c); } catch (_) {} });
                    }
                },
            };
        }
        if (type === 'json' && ext === 'ipynb' && window.NotebookRender) {
            return window.NotebookRender.render(text, name);
        }
        if (type === 'json') {
            try {
                let pretty;
                if (ext === 'jsonl' || ext === 'ndjson') {
                    pretty = text.split('\n').filter((l) => l.trim())
                        .map((l) => JSON.stringify(JSON.parse(l), null, 2)).join('\n\n');
                } else {
                    pretty = JSON.stringify(JSON.parse(text), null, 2);
                }
                // размер — исходного файла; строки — отформатированного вида (подписано в статус-баре)
                const cvJson = TPV()?.code(pretty, 'json', { size: FP.totalSize || new Blob([text]).size, formatted: pretty !== text });
                if (cvJson) return cvJson;
                return { cls: 'code', html: `<pre class="tp-code"><code class="hljs language-json">${hl(pretty, 'json')}</code></pre>` };
            } catch (err) {
                return {
                    cls: 'code', err: true,
                    html: `<pre class="tp-code"><code class="hljs">${esc(text)}</code></pre>`,
                    note: `JSON не разобран: ${err && err.message ? err.message : err}`,
                };
            }
        }
        if (type === 'csv') {
            const { rows, more } = parseCsv(text, sniffDelim(text, ext), PV_CSV_ROWS + 1);
            if (!rows.length) return { cls: 'md', html: '<p>Файл пуст.</p>' };
            const [head, ...data] = rows;
            const cols = rows.reduce((m, r) => Math.max(m, r.length), 0);
            const NUM = /^\s*[-+]?[\d\s]*[.,]?\d+\s*%?\s*$/;
            const isNum = Array.from({ length: cols }, (_, i) => {
                const vals = data.map((r) => r[i]).filter((v) => v != null && String(v).trim() !== '');
                return vals.length > 0 && vals.every((v) => NUM.test(v));
            });
            const nc = (i) => (isNum[i] ? ' class="tp-num"' : '');
            const th = Array.from({ length: cols }, (_, i) => `<th${nc(i)}>${esc(head[i] ?? '')}</th>`).join('');
            const tb = data.map((r) => `<tr>${Array.from({ length: cols }, (_, i) => `<td${nc(i)}>${esc(r[i] ?? '')}</td>`).join('')}</tr>`).join('');
            const note = more ? `Показаны первые ${PV_CSV_ROWS} строк.` : `Строк: ${data.length}, столбцов: ${cols}.`;
            return { cls: 'table', html: `<table class="tp-table"><thead><tr>${th}</tr></thead><tbody>${tb}</tbody></table>`, note };
        }
        if (type === 'html') {
            const fr = document.createElement('iframe');
            fr.className = 'tp-frame';
            // Скрипты включены, allow-same-origin нет: у документа непрозрачный origin,
            // cookie, localStorage и DOM чата ему недоступны. Сеть закрыта CSP, кроме Google Fonts.
            fr.setAttribute('sandbox', 'allow-scripts');
            fr.setAttribute('referrerpolicy', 'no-referrer');
            fr.title = name;
            fr.srcdoc = withCsp(text);
            const slide = document.createElement('div');
            slide.className = 'tp-slide';
            slide.appendChild(fr);
            const stage = document.createElement('div');
            stage.className = 'tp-fstage';
            stage.appendChild(slide);
            // Документ на весь экран (height: 100vh) в узкой панели масштабируем как страницу PDF:
            // окно 16:9 шириной в экран, уменьшенное под ширину панели.
            const canvas = fixedCanvas(text);
            const isSlide = !canvas && PV_SLIDE_RE.test(text);
            const SLIDE_PAD = 18;
            const fit = () => {
                const host = stage.parentElement;
                if (!host) return;
                const scaled = !!canvas || (isSlide && !(TPV()?.isWideSettled || TPV()?.isWide)?.() && !window.matchMedia('(max-width: 900px)').matches);
                host.classList.toggle('is-slide', scaled);
                if (!scaled) {
                    slide.style.width = slide.style.height = '';
                    fr.style.width = fr.style.height = fr.style.transform = '';
                    return;
                }
                const baseW = canvas ? canvas.w : Math.max(1024, window.innerWidth);
                const baseH = canvas ? canvas.h : Math.round(baseW * 9 / 16);
                const pad = window.matchMedia('(max-width: 600px)').matches ? 10 : SLIDE_PAD;
                const w = Math.min(baseW, Math.max(120, host.clientWidth - 2 * pad)), k = w / baseW;
                slide.style.width = `${Math.floor(w)}px`;
                slide.style.height = `${Math.floor(baseH * k)}px`;
                fr.style.width = `${baseW}px`;
                fr.style.height = `${baseH}px`;
                fr.style.transform = `scale(${k})`;
            };
            return {
                cls: 'frame', node: stage,
                after: (root) => {
                    fit();
                    // Разворот закончился: режим (страница или натуральный размер) мог смениться без смены ширины.
                    const onLayout = () => { if (stage.isConnected) fit(); else document.removeEventListener('tpview:layout', onLayout); };
                    document.addEventListener('tpview:layout', onLayout);
                    if (!window.ResizeObserver) return;
                    let w = 0;
                    const ro = new ResizeObserver((es) => {
                        if (!stage.isConnected) { ro.disconnect(); return; }
                        const nw = Math.round(es[0].contentRect.width);
                        if (nw !== w) { w = nw; fit(); }
                    });
                    ro.observe(root);
                },
            };
        }
        // code | text
        if (type === 'code') {
            let base = String(name || '').toLowerCase().split('/').pop();
            let e = extOf(base) || base;
            const lang = PV_CODE[e] || '';
            const cvCode = TPV()?.code(text, lang, { label: labelOf(name) });
            if (cvCode) return cvCode;
            return { cls: 'code', html: `<pre class="tp-code"><code class="hljs${lang ? ' language-' + lang : ''}">${hl(text, lang)}</code></pre>` };
        }
        return { cls: 'text', html: `<pre class="tp-plain">${esc(text)}</pre>` };
    }

    // Переключатель «Превью / Исходник» в шапке панели.
    document.addEventListener('click', (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('#text-preview-modes [data-body-mode]') : null;
        if (!btn) return;
        if (FP.type) {
            e.preventDefault();
            const next = btn.dataset.bodyMode === 'raw' ? 'raw' : 'preview';
            if (curMode() === next) return;
            FP.modePref[FP.type] = next;
            renderFilePreview();
            return;
        }
        if (FP.textChip) {
            e.preventDefault();
            const next = btn.dataset.bodyMode === 'raw' ? 'raw' : 'preview';
            if (FP.textMode === next) return;
            FP.textMode = next;
            renderTextChipPreview();
        }
    });

    // Плитка без рендера в поле ввода: вместо скачивания коротко показываем «Нет превью».
    function flashNoPreview(t, text = 'Нет превью') {
        const meta = t.querySelector('.fa-tile__meta');
        if (!meta || t.classList.contains('fa-tile--nopreview')) return;
        const prev = meta.textContent;
        t.classList.add('fa-tile--nopreview');
        meta.textContent = text;
        setTimeout(() => {
            t.classList.remove('fa-tile--nopreview');
            if (meta.isConnected) meta.textContent = t.dataset.meta || prev;
        }, 1400);
    }

    function activate(t, e) {
        if (t.classList.contains('fa-tile--broken')) return;
        // Файл есть только у агента (упакованный JSON разметки): не качаем и не открываем.
        if (t.dataset.nofile) return flashNoPreview(t, 'Передан агенту');
        const kind = t.dataset.kind;
        if (kind === 'image' || kind === 'video') return openLightbox(t);
        if (kind === 'audio') return toggleTileAudio(t);
        if (previewTypeOf(t.dataset.name, t.dataset.mime)) { openFilePreview(t); return; }
        // Только что приложенный файл повторно не скачиваем.
        if (t.closest('.fa-preview-bar')) {
            const url = t.dataset.dlUrl || t.dataset.url || '';
            if (extOf(t.dataset.name) === 'pdf' && url) { window.open(url, '_blank', 'noopener'); return; }
            return flashNoPreview(t);
        }
        return downloadDoc(t);
    }

    // Плитку убрали из DOM (крестик, отправка) — закрываем её превью.
    new MutationObserver(() => {
        if (FP.tile && !FP.tile.isConnected) {
            const app = window.__catchpmApp;
            if (app && typeof app.closeTextPreview === 'function') app.closeTextPreview();
            else exitFilePreview({ deferred: true });
        }
    }).observe(document.documentElement, { childList: true, subtree: true });

    const isFileTile = (t) => !!t && !t.classList.contains('fa-chip--text') && !t.classList.contains('input-chip');

    document.addEventListener('click', (e) => {
        const t = e.target && e.target.closest ? e.target.closest('.fa-tile') : null;
        if (!isFileTile(t)) return;
        if (e.target.closest('.fa-chip__remove, .fa-tiles__nav, .fa-audio-viz, .fa-audio-play')) return;
        e.preventDefault();
        activate(t, e);
    });
    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        const t = e.target;
        if (!(t instanceof HTMLElement) || !t.classList.contains('fa-tile') || !isFileTile(t)) return;
        e.preventDefault();
        activate(t, null);
    });
    document.addEventListener('animationend', (e) => {
        const t = e.target;
        if (t && t.classList && t.classList.contains('fa-tile--enter')) t.classList.remove('fa-tile--enter');
    });
    // Превью не загрузилось (файл удалён/не сохранён) — плитка становится «документом».
    document.addEventListener('error', (e) => {
        const el = e.target;
        if (!el || !el.classList || !(el.classList.contains('fa-tile__img') || el.classList.contains('fa-tile__video'))) return;
        const t = el.closest('.fa-tile');
        if (!t || t.classList.contains('fa-tile--broken')) return;
        const media = t.querySelector('.fa-tile__media');
        if (media) media.innerHTML = `<span class="fa-tile__label">${esc(labelOf(t.dataset.name))}</span>`;
        t.classList.remove('fa-tile--image', 'fa-tile--video');
        t.classList.add('fa-tile--doc', 'fa-tile--broken');
        t.dataset.kind = 'doc';
        t.title = `${t.dataset.name || ''} — файл недоступен`;
        t.dataset.meta = 'Файл недоступен';
        const meta = t.querySelector('.fa-tile__meta');
        if (meta) meta.textContent = 'Файл недоступен';
    }, true);

    /* ── Скачать вставленный текст из панели предпросмотра (#text-preview-dl) ── */
    let _textDlUrl = '';
    function textFileName(text) {
        const first = (String(text).split('\n').find((l) => l.trim()) || '').trim();
        let base = first.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 48).trim();
        if (!base) {
            const d = new Date();
            const p2 = (n) => String(n).padStart(2, '0');
            base = `text-${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}-${p2(d.getHours())}${p2(d.getMinutes())}`;
        }
        return base.replace(/[.\s]+$/, '') + '.txt';
    }
    document.addEventListener('click', (e) => {
        const a = e.target && e.target.closest ? e.target.closest('#text-preview-dl') : null;
        if (!a) return;
        e.stopPropagation();
        if (FP.tile) {
            const t = FP.tile;
            const file = t._faFile;
            let url = t.dataset.dlUrl || t.dataset.url || '';
            if (!url && file instanceof Blob) {
                if (_textDlUrl) { try { URL.revokeObjectURL(_textDlUrl); } catch (_) {} }
                url = _textDlUrl = URL.createObjectURL(file);
            }
            if (!url) { e.preventDefault(); return; }
            a.href = url;
            a.download = t.dataset.name || 'file';
            return;
        }
        const body = document.getElementById('text-preview-body');
        const text = body ? (body.innerText || body.textContent || '') : '';
        if (!text.trim()) { e.preventDefault(); return; }
        if (_textDlUrl) { try { URL.revokeObjectURL(_textDlUrl); } catch (_) {} }
        _textDlUrl = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
        a.href = _textDlUrl;
        a.download = textFileName(text);
    }, true);

    window.FileTiles = {
        pager,
        edgeFade,
        tileHtml, groupHtml, enhanceScroller, trackOf, stopAudioFor, bindAudioTiles,
        kindOf, labelOf, fmtSize,
        previewTypeOf, openFilePreview, exitFilePreview, enterTextChipPreview,
        currentFile, renderFilePreview, buildRendered,
    };
})();
