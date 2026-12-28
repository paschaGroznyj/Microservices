// Sidebar activity: dots only; resolve the current saved name on every repaint.
(function () {
    'use strict';
    const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    function html(chatId, name) {
        const label = /^[A-Za-z][A-Za-z0-9]{0,31}$/.test(name || '') ? name : 'AetherXii';
        return `<span class="ra-box"><span class="ra ra-dots" aria-hidden="true"><i></i><i></i><i></i></span></span><span class="mini-agent-run-label"><span class="mini-agent-run-name">${escape(label)}</span> <span class="mini-agent-run-verb">работает</span></span>`;
    }
    window.RunAnim = {html, forget() {}, variants: ['dots'], labels: []};
})();
