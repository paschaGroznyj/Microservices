// Анимации строки «Агент работает» в сайдбаре.
// На каждый запуск агента в чате выбирается случайная иконка и подпись-синоним;
// выбор держится до конца прогона (forget), чтобы перерисовка списка не мигала.
(function () {
    const V = [
        {id:'dots', html:'<span class="ra ra-dots" aria-hidden="true"><i></i><i></i><i></i></span>'},
        {id:'hammer', svg:'<path class="f an" d="M4.6 10.4h10.6v2H13l-.6.6v.8H8.2V13l-.6-.6H7.1c-1.3 0-2.2-.8-2.5-2z"/>'+
             '<g class="hm"><rect class="f" x="1.2" y="5.8" width="7.4" height="1.9" rx=".95"/><rect class="f" x="7.6" y="3.7" width="4.4" height="6.1" rx=".9"/></g>'+
             '<g class="sp s" stroke-width="1.1"><path d="M13 8.8l1.6-1.4"/><path d="M12.4 7.6l.3-1.9"/><path d="M13.6 9.9l1.9-.3"/></g>'},
        {id:'nodes', svg:'<g class="s" stroke-width="1"><path class="e" d="M4.2 5.6L6.3 3.9M4.2 8.4L6.3 10.1M9.7 3.9L11.8 5.6M9.7 10.1L11.8 8.4"/></g>'+
             '<circle class="f n" cx="2.5" cy="7" r="1.95"/><circle class="f n" cx="8" cy="2.5" r="1.95"/><circle class="f n" cx="13.5" cy="7" r="1.95"/><circle class="f n" cx="8" cy="11.5" r="1.95"/>'},
        {id:'gear', svg:'<g class="g1"><path class="f" fill-rule="evenodd" d="M9.52 7.04L11.07 7.28L11.07 8.32L9.52 8.56L9.02 9.75L9.96 11.02L9.22 11.76L7.95 10.82L6.76 11.32L6.52 12.87L5.48 12.87L5.24 11.32L4.05 10.82L2.78 11.76L2.04 11.02L2.98 9.75L2.48 8.56L0.93 8.32L0.93 7.28L2.48 7.04L2.98 5.85L2.04 4.58L2.78 3.84L4.05 4.78L5.24 4.28L5.48 2.73L6.52 2.73L6.76 4.28L7.95 4.78L9.22 3.84L9.96 4.58L9.02 5.85ZM7.60 7.8a1.6 1.6 0 1 0 -3.20 0a1.6 1.6 0 1 0 3.20 0Z"/></g><g class="g2"><path class="f" fill-rule="evenodd" d="M14.90 3.34L15.79 4.00L15.39 4.68L14.38 4.24L13.62 4.68L13.49 5.77L12.71 5.77L12.58 4.68L11.82 4.24L10.81 4.68L10.41 4.00L11.30 3.34L11.30 2.46L10.41 1.80L10.81 1.12L11.82 1.56L12.58 1.12L12.71 0.03L13.49 0.03L13.62 1.12L14.38 1.56L15.39 1.12L15.79 1.80L14.90 2.46ZM14.10 2.9a1.0 1.0 0 1 0 -2.00 0a1.0 1.0 0 1 0 2.00 0Z"/></g>'},
        {id:'bars', svg:'<rect class="f" x="1.5" y="1" width="2.2" height="12" rx="1.1"/><rect class="f" x="5.3" y="1" width="2.2" height="12" rx="1.1"/><rect class="f" x="9.1" y="1" width="2.2" height="12" rx="1.1"/><rect class="f" x="12.9" y="1" width="2.2" height="12" rx="1.1"/>'},
        {id:'lens', svg:'<g class="f d"><circle cx="2.5" cy="12" r=".85"/><circle cx="6.2" cy="12" r=".85"/><circle cx="9.8" cy="12" r=".85"/><circle cx="13.5" cy="12" r=".85"/></g>'+
             '<g class="lg"><circle class="s" cx="4.5" cy="4.8" r="3.2" stroke-width="1.6"/><path class="s" d="M6.9 7.2l2 2" stroke-width="1.9"/></g>'},
        {id:'orbit', svg:'<circle class="s ring" cx="8" cy="7" r="5.6" stroke-width=".9"/><circle class="f core" cx="8" cy="7" r="2"/>'+
             '<g class="o1"><circle class="f" cx="8" cy="1.4" r="1.6"/></g>'},
        {id:'flask', svg:'<path class="f liq" d="M4.3 9.2h7.4l1.6 2.7a.9.9 0 0 1-.8 1.4H3.5a.9.9 0 0 1-.8-1.4z"/>'+
             '<path class="s" d="M6.2 1.2h3.6M6.7 1.2v4L2.4 12.1a.9.9 0 0 0 .8 1.4h9.6a.9.9 0 0 0 .8-1.4L9.3 5.2v-4" stroke-width="1.3"/>'+
             '<circle class="f b" cx="7" cy="10.6" r=".9"/><circle class="f b" cx="9.2" cy="11" r=".7"/><circle class="f b" cx="8" cy="9.8" r=".6"/>'},
        {id:'blocks', svg:'<rect class="f" x="2.2" y="1.2" width="5" height="5" rx="1.3"/><rect class="f" x="8.8" y="1.2" width="5" height="5" rx="1.3"/><rect class="f" x="8.8" y="7.8" width="5" height="5" rx="1.3"/><rect class="f" x="2.2" y="7.8" width="5" height="5" rx="1.3"/>'},
    ];
    const LABELS = ['Агент работает', 'Агент трудится', 'Агент думает'];
    const picks = new Map();
    let lastV = -1, lastL = -1;

    const rnd = (n, prev) => {
        let i;
        do { i = Math.random() * n | 0; } while (n > 1 && i === prev);
        return i;
    };
    const icon = v => v.html || `<svg class="ra ra-${v.id}" viewBox="0 0 16 14" aria-hidden="true">${v.svg}</svg>`;

    function html(chatId) {
        const id = String(chatId ?? '');
        let p = picks.get(id);
        if (!p) {
            lastV = rnd(V.length, lastV);
            lastL = rnd(LABELS.length, lastL);
            p = `<span class="ra-box">${icon(V[lastV])}</span>${LABELS[lastL]}`;
            picks.set(id, p);
        }
        return p;
    }

    function forget(chatId) { picks.delete(String(chatId ?? '')); }

    window.RunAnim = { html, forget, variants: V.map(v => v.id), labels: LABELS.slice() };
})();
