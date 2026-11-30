"""Резервный SSE-канал общего чата: реальные chat.html, app.js, groupChat.js,
chat-transport.js и group_chat_gw (WS /ws/group + SSE /api/group/{room}/events).

Сценарии:
  blocked — сервер отклоняет рукопожатие /ws/* (как прокси в контуре): общий чат
            переходит на SSE, новые сообщения, правка и удаление приходят в
            реальном времени без дублей, после обрыва SSE переподключается сразу по SSE;
  ws      — WebSocket доступен: общий чат остаётся на WS.
События идут через POST /internal/group_message, как их шлёт group-chat-consumer.
Остальные /api/* замоканы. Нужны playwright, fastapi, uvicorn, websockets, bs4, jinja2, httpx.
Запуск: python3 api_gateway/tests/browser/verify_group_sse_fallback.py [noshot]
"""
import asyncio, json, sys, threading, time
from datetime import datetime, timezone
from pathlib import Path

import httpx, uvicorn
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment
from playwright.async_api import async_playwright

R = Path(__file__).resolve().parents[3]; GW = R / 'api_gateway'
OUT = R.parent / 'output/group_sse'; OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(GW))
import group_chat_gw as gw  # noqa: E402
from realtime import ChatHub, create_router  # noqa: E402

PORT = 18174; BASE = f'http://127.0.0.1:{PORT}'
SHOT = 'noshot' not in sys.argv
BLOCK = {'ws': True}
USER = {'username': 'pavel', 'display_name': 'Павел', 'user_id': 56, 'role': 'admin'}

html = Environment().from_string((GW / 'templates/chat.html').read_text()).render(user=USER, is_sigma=False)
s = BeautifulSoup(html, 'html.parser')
for e in list(s.find_all('script')):
    if (e.get('src') or '').startswith('http'): e.decompose()
PAGE = 'gcsse_t.html'; (GW / PAGE).write_text(str(s))

async def _user(request): return {'username': 'pavel', 'user_id': 56}
gw.bind(None, 'http://chats', _user, set())
app = FastAPI(); app.include_router(gw.router); app.include_router(create_router(ChatHub(), _user))

@app.post('/__test/drop')
async def drop():
    for sub in list(gw.group_hub.sse.get('global', ())): sub.close()
    return {'ok': True}

@app.get('/__test/counts')
async def counts(): return gw.group_hub.counts('global')

app.mount('/static', StaticFiles(directory=str(GW / 'static'))); app.mount('/', StaticFiles(directory=str(GW)))

class BlockWS:
    """Отклоняет рукопожатие /ws/* до accept — браузер получает failed, как в контуре."""
    def __init__(self, a): self.a = a
    async def __call__(self, scope, receive, send):
        if scope['type'] == 'websocket' and BLOCK['ws'] and scope['path'].startswith('/ws/'):
            await receive(); await send({'type': 'websocket.close', 'code': 1008}); return
        await self.a(scope, receive, send)

srv = uvicorn.Server(uvicorn.Config(BlockWS(app), host='127.0.0.1', port=PORT, log_level='warning'))
threading.Thread(target=srv.run, daemon=True).start()
while not srv.started: time.sleep(.05)

def msg(i, text, uid=7, name='anna', dn='Анна'):
    return {'id': i, 'room_uid': 'global', 'user_id': uid, 'username': name, 'display_name': dn,
            'message_text': text, 'created_at': datetime.now(timezone.utc).isoformat(), 'files': []}

HISTORY = [msg(100, 'Сообщение из истории')]
CH = "(()=>{const c=window.GroupChat?.ws;return c?{rs:c.readyState,tr:c.transport||'native',fb:!!c.fellBack,blocked:window.ChatTransport.isWsBlocked()}:null})()"
ROWS = "(t)=>[...document.querySelectorAll('#gc-messages .gc-row')].filter(r=>r.textContent.includes(t)).length"

async def emit(hc, ev):
    r = await hc.post('/internal/group_message', json={'room_uid': 'global', **ev})
    assert r.status_code == 200, r.text

async def case(b, hc, w, h, theme, mode):
    BLOCK['ws'] = mode == 'blocked'
    c = await b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 600, has_touch=w < 600)
    pg = await c.new_page(); errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))
    async def api(rt):
        url = rt.request.url; data = {}
        if '/auth/me' in url: data = USER
        elif '/whatsnew/' in url: data = {'demo': False, 'updates': [], 'releases': []}
        elif '/chats/page' in url: data = {'chats': [{'id': 'c1', 'last_message': 'Чат'}]}
        elif '/memory/stats' in url: data = {'journal': {'active': 0, 'total_chars': 0}, 'summary': {'text': ''}, 'context': {'tokens': 0, 'max_tokens': 64000}}
        elif '/api/group/global/messages' in url: data = {'messages': HISTORY, 'has_more': False}
        elif '/api/group/global/pinned' in url: data = {'messages': []}
        elif '/api/group/global/unread' in url: data = {'unread': 0}
        elif '/messages' in url: data = {'messages': [], 'has_more': False}
        elif '/models' in url: data = {'agent_available': True, 'models': [{'id': 'coder', 'name': 'Coder', 'label': 'Coder'}], 'default_model': 'coder'}
        elif '/run_status' in url: data = {'running': False}
        elif '/presence/count' in url: data = {'online': 1}
        await rt.fulfill(status=200, content_type='application/json', body=json.dumps(data))
    await c.route(lambda u: '/api/' in u and not u.split('?')[0].endswith('/events'), api)
    await pg.add_init_script("localStorage.setItem('fm:off','1');localStorage.removeItem('augent.rt.wsBlockedUntil')")
    await pg.goto(f'{BASE}/{PAGE}')
    await pg.wait_for_function('window.__catchpmApp?.isUIReady', timeout=15000)
    if theme == 'dark': await pg.locator('#theme-toggle').click()
    t0 = time.time()
    await pg.wait_for_function("window.GroupChat?.ws?.readyState===1", timeout=10000)
    rec = {'case': f'{w}_{theme}_{mode}', 'open_ms': int((time.time() - t0) * 1000), 'channel': await pg.evaluate(CH)}
    want = 'sse' if mode == 'blocked' else 'ws'
    assert rec['channel']['tr'] == want and rec['channel']['fb'] == (mode == 'blocked'), rec
    await pg.evaluate("document.querySelector('.nav-item[data-tab=\"group\"]').click()")
    await pg.wait_for_function(f"({ROWS})('Сообщение из истории')===1", timeout=8000)
    for i, t, u in [(201, 'Первое по каналу', (7, 'anna', 'Анна')), (202, 'Второе по каналу', (56, 'pavel', 'Павел'))]:
        await emit(hc, {'event': 'new_message', 'message': msg(i, t, *u)})
        await pg.wait_for_function(f"({ROWS})({json.dumps(t)})===1", timeout=5000)
    # Повтор того же события (ретрай консюмера) не плодит дубль.
    await emit(hc, {'event': 'new_message', 'message': msg(202, 'Второе по каналу', 56, 'pavel', 'Павел')})
    await pg.wait_for_timeout(300)
    assert await pg.evaluate(ROWS, 'Второе по каналу') == 1
    # Правка тоже идёт по резервному каналу.
    await emit(hc, {'event': 'edit_message', 'message': {**msg(201, 'Первое, исправлено'), 'edited_at': datetime.now(timezone.utc).isoformat()}})
    await pg.wait_for_function(f"({ROWS})('Первое, исправлено')===1", timeout=5000)
    rec['server_counts'] = (await hc.get('/__test/counts')).json()
    rec['mine'] = await pg.evaluate("[...document.querySelectorAll('#gc-messages .gc-row--mine')].map(r=>r.dataset.id)")
    assert rec['mine'] == ['202'], rec  # своё сообщение пришло через канал и встало справа
    assert rec['server_counts'] == ({'ws': 0, 'sse': 1} if mode == 'blocked' else {'ws': 1, 'sse': 0}), rec
    if SHOT:
        await pg.mouse.move(w // 2, h // 2); await pg.wait_for_timeout(200)
        await pg.screenshot(path=str(OUT / f'final_{w}_{theme}_{mode}.png'))
    if mode == 'blocked':
        # Сервер снял подписку → groupChat.js переподключается с backoff, уже сразу по SSE.
        await hc.post('/__test/drop')
        t1 = time.time()
        await pg.wait_for_function("(()=>{const c=window.GroupChat?.ws;return c&&c.readyState===1&&c.transport==='sse'&&!c.fellBack})()", timeout=15000)
        rec['reconnect_ms'] = int((time.time() - t1) * 1000)
        await pg.wait_for_timeout(200)
        rec['after_reconnect'] = (await hc.get('/__test/counts')).json()
        assert rec['after_reconnect'] == {'ws': 0, 'sse': 1}, rec
        await emit(hc, {'event': 'delete_message', 'message_id': 202})
        await pg.wait_for_function(f"({ROWS})('Второе по каналу')===0", timeout=5000)
        await emit(hc, {'event': 'new_message', 'message': msg(203, 'После переподключения')})
        await pg.wait_for_function(f"({ROWS})('После переподключения')===1", timeout=5000)
    rec['errors'] = errors
    assert not errors, errors
    await c.close()
    return rec

async def main():
    async with async_playwright() as p, httpx.AsyncClient(base_url=BASE, timeout=10) as hc:
        b = await p.chromium.launch(headless=True)
        cases = [(w, h, t, 'blocked') for w, h in [(1440, 900), (390, 760)] for t in ['light', 'dark']]
        cases += [(1440, 900, 'light', 'ws'), (390, 760, 'dark', 'ws')]
        for w, h, t, m in cases:
            print(json.dumps(await case(b, hc, w, h, t, m), ensure_ascii=False), flush=True)
        await b.close()

try: asyncio.run(main())
finally:
    srv.should_exit = True; (GW / PAGE).unlink(missing_ok=True)
