"""Real Chromium navigation and InputDrafts; reuse the disposable database fixture."""
import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import http.server
import json
import threading
import traceback
from urllib.parse import urlparse

import verify_mini_agents as fixture
from playwright.sync_api import sync_playwright


OUT = fixture.OUT
ORIGINAL_HTML = fixture.html


def html(sigma):
    text = ORIGINAL_HTML(sigma)
    marker = 'app.openChat=async id=>'
    assert text.count(marker) == 1
    text = text.replace(marker, 'window.realOpenChat=app.openChat.bind(app);'
                        'window.realSendMessage=app.sendMessage.bind(app);' + marker, 1)
    marker = '<script type="module">'
    assert text.count(marker) == 1
    return text.replace(marker, '<script src="/static/js/input-drafts.js"></script>' + marker, 1)


SETUP = r"""({ids, editable}) => {
    const check = (ok, message) => {if (!ok) throw new Error(message);};
    check(!!window.InputDrafts, 'actual InputDrafts not loaded');
    check(!Object.hasOwn(app, 'sendMessage'), 'sendMessage was replaced');
    check(typeof Object.getPrototypeOf(app).openChat === 'function', 'missing prototype openChat');
    app.openChat = window.realOpenChat;
    window.loads = [];
    window.navigations = {};
    window.restored = [];
    window.connected = [];
    app.renderMessageInput = async () => {
        const box = app.getInputContainer();
        check(box && document.contains(box), 'missing real template input container');
        box.replaceChildren();
        const field = document.createElement(editable ? 'div' : 'textarea');
        field.id = 'message-input';
        if (editable) field.contentEditable = 'true';
        field.setAttribute('aria-label', 'Navigation draft');
        box.append(field);
    };
    app.loadMessages = id => new Promise(resolve => loads.push({id, resolve}));
    app.connectWebSocket = id => {connected.push(id);};
    app._restoreRunningUI = async id => {restored.push(id);};
    window.begin = (name, id) => {
        const before = loads.length;
        navigations[name] = app.openChat(id);
        check(loads.length === before + 1, 'openChat did not reach deferred loadMessages');
        loads[before].name = name;
    };
    window.finish = async name => {
        const pending = loads.find(x => x.name === name);
        check(pending && !pending.done, 'invalid deferred completion ' + name);
        pending.done = true;
        pending.resolve();
        await navigations[name];
    };
    window.snapshot = () => {
        const field = app.getInputContainer().querySelector('#message-input');
        return {
            current: app.currentChat,
            active: [...document.querySelectorAll('.chat-item--c.active')].map(e => e.dataset.chatId),
            value: field.tagName === 'TEXTAREA' ? field.value : field.innerHTML,
            fieldCount: document.querySelectorAll('#message-input').length,
            connected: [...connected], restored: [...restored],
            sameField: !window.expectedField || field === window.expectedField,
            navigationVersion: app._miniNavigationVersion,
        };
    };
    window.testIds = ids;
}"""


def group(browser, base, sigma):
    name = 'sigma' if sigma else 'main'
    page = browser.new_page(viewport={'width': 1280, 'height': 900})
    page.set_default_timeout(12000)
    errors, blocked, cases = [], [], []
    page.on('pageerror', lambda error: errors.append(str(error)))

    def route(request):
        parsed = urlparse(request.request.url)
        if f'{parsed.scheme}://{parsed.netloc}' == base:
            request.continue_()
        else:
            blocked.append(request.request.url)
            request.abort()

    page.route('**/*', route)
    try:
        for editable in (False, True):
            kind = 'contenteditable' if editable else 'textarea'
            page.goto(f'{base}/?sigma={int(sigma)}')
            page.wait_for_function('window.__miniReady === true')
            page.evaluate(SETUP, {'ids': fixture.IDS[:3], 'editable': editable})
            c, a, b = fixture.IDS[:3]
            field = page.locator('#view-agent .message-input-container #message-input')

            def begin(label, chat):
                page.evaluate('([label, id]) => begin(label, id)', [label, chat])

            def finish(label):
                page.evaluate('label => finish(label)', label)

            def state(chat, value):
                actual = page.evaluate('snapshot()')
                assert actual['current'] == chat, actual
                assert actual['active'] == [chat], actual
                assert actual['value'] == value, actual
                assert actual['fieldCount'] == 1 and actual['sameField'], actual
                return actual

            begin('seedA', a)
            finish('seedA')
            field.fill('draft A')
            begin('seedB', b)
            finish('seedB')
            field.fill('draft B')
            begin('seedC', c)
            finish('seedC')
            field.fill('draft C')

            begin('delayedA', a)
            state(a, 'draft A')
            begin('fastB', b)
            state(b, 'draft B')
            finish('fastB')
            field.fill('B edited while A pending')
            page.evaluate('window.expectedField = app.getInputContainer().querySelector("#message-input")')
            before = state(b, 'B edited while A pending')
            finish('delayedA')
            after = state(b, 'B edited while A pending')
            assert after['restored'] == before['restored'], after
            assert after['connected'] == before['connected'], after
            cases.append({'field': kind, 'race': 'A→B; finish B then A', 'before': before, 'after': after})

            page.evaluate('window.expectedField = null')
            begin('oldA', a)
            state(a, 'draft A')
            begin('middleB', b)
            state(b, 'B edited while A pending')
            begin('newA', a)
            state(a, 'draft A')
            finish('newA')
            field.fill('newest A edit')
            page.evaluate('window.expectedField = app.getInputContainer().querySelector("#message-input")')
            before = state(a, 'newest A edit')
            finish('middleB')
            finish('oldA')
            after = state(a, 'newest A edit')
            assert after['restored'] == before['restored'], after
            assert after['connected'] == before['connected'], after
            cases.append({'field': kind, 'race': 'A→B→A; finish newest A, B, oldest A', 'before': before, 'after': after})
            page.screenshot(path=str(OUT / f'navigation-{name}-{kind}.png'))

            page.evaluate('window.expectedField = null')
            begin('roundtripB', b)
            finish('roundtripB')
            state(b, 'B edited while A pending')
            begin('roundtripA', a)
            finish('roundtripA')
            state(a, 'newest A edit')
        assert not errors, errors
        return {'app': name, 'status': 'PASS', 'cases': cases,
                'roundtrip_draft_persistence': True, 'page_errors': errors,
                'blocked_external_requests': blocked}
    except Exception:
        page.screenshot(path=str(OUT / f'navigation-{name}-failure.png'))
        raise
    finally:
        page.close()


def main():
    os.environ.setdefault('CHATS_BROWSER_POSTGRES_DSN',
                          'postgresql://postgres:disposable@sandbox_dind:18567/miniagents')
    fixture.html = html
    results = {'status': 'RUNNING', 'groups': [], 'limitations': [
        'Fixture disables automatic app bootstrap and exports a new actual ChatApp instance.',
        'renderMessageInput creates real textarea/contenteditable in the template container; full input renderer is not tested.',
        'History is deferred without rendering; WebSocket and running-UI restoration are no-op recording boundaries.',
        'sendMessage remains the actual prototype method but is not invoked; no send/streaming or live service coverage.',
        'Desktop Chromium only; sidebar selection is exercised by real openChat, not row clicks.',
    ]}
    server = None
    prepared = False
    try:
        fixture.run(fixture.prepare())
        prepared = True
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), fixture.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=['--no-sandbox'])
            try:
                for sigma in (False, True):
                    result = group(browser, base, sigma)
                    results['groups'].append(result)
                    print(f"PASS {result['app']}: textarea/contenteditable A→B and A→B→A + draft roundtrips", flush=True)
            finally:
                browser.close()
        results['status'] = 'PASS'
    except Exception:
        results['status'] = 'FAIL'
        results['error'] = traceback.format_exc()
        raise
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if prepared:
            async def cleanup():
                await fixture.PROXY.aclose()
                await fixture.UPSTREAM.aclose()
                await fixture.POOL.close()
                await fixture.ADMIN.execute(f'DROP SCHEMA "{fixture.SCHEMA}" CASCADE')
                await fixture.ADMIN.close()
            fixture.run(cleanup())
        (OUT / 'navigation-browser-results.json').write_text(
            json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
