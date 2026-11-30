"""Резервный SSE-канал чата: реальные chat.html, app.js, chat-transport.js и realtime-роутер.

Сценарии:
  blocked — сервер отклоняет рукопожатие /ws/chat (как прокси в контуре):
            канал переключается на SSE, размышления и ответ приходят в реальном
            времени, после обрыва SSE клиент переподключается сразу по SSE;
  ws      — WebSocket доступен: канал остаётся на WS, события из того же ChatHub.
События отправляются через ChatHub.broadcast, как это делает гейтвей.
Остальные /api/* замоканы. Нужны playwright, fastapi, uvicorn, websockets, bs4, jinja2, httpx.
Запуск: python3 api_gateway/tests/browser/verify_chat_sse_fallback.py [noshot]
"""
import asyncio, json, sys, threading, time
from pathlib import Path

import httpx, uvicorn
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment
from playwright.async_api import async_playwright

R = Path(__file__).resolve().parents[3]; GW = R / 'api_gateway'
OUT = R.parent / 'output/chat_sse'; OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(GW))
from realtime import ChatHub, create_router  # noqa: E402

PORT = 18173; BASE = f'http://127.0.0.1:{PORT}'
SHOT = 'noshot' not in sys.argv
hub = ChatHub(); BLOCK = {'ws': True}

html = Environment().from_string((GW / 'templates/chat.html').read_text()).render(
    user={'username': 'pavel', 'display_name': 'Павел', 'user_id': 56, 'role': 'admin'}, is_sigma=False)
s = BeautifulSoup(html, 'html.parser')
for e in list(s.find_all('script')):
    if (e.get('src') or '').startswith('http'): e.decompose()
PAGE = 'rtsse_t.html'; (GW / PAGE).write_text(str(s))

async def _user(request): return {'username': 'pavel', 'user_id': 56}
app = FastAPI(); app.include_router(create_router(hub, _user))

@app.post('/__test/emit')
async def emit(body: dict):
    for m in body['messages']:
        await hub.broadcast(body['chat_id'], m); await asyncio.sleep(body.get('gap', 0.04))
    return hub.counts(body['chat_id'])

@app.post('/__test/drop')
async def drop(body: dict):
    for sub in list(hub.sse.get(body['chat_id'], ())): sub.close()
    return {'ok': True}

@app.get('/__test/counts/{chat_id}')
async def counts(chat_id: str): return hub.counts(chat_id)

app.mount('/static', StaticFiles(directory=str(GW / 'static'))); app.mount('/', StaticFiles(directory=str(GW)))

class BlockWS:
    """Отклоняет рукопожатие /ws/chat до accept — браузер получает failed, как в контуре."""
    def __init__(self, a): self.a = a
    async def __call__(self, scope, receive, send):
        if scope['type'] == 'websocket' and BLOCK['ws'] and scope['path'].startswith('/ws/chat/'):
            await receive(); await send({'type': 'websocket.close', 'code': 1008}); return
        await self.a(scope, receive, send)

srv = uvicorn.Server(uvicorn.Config(BlockWS(app), host='127.0.0.1', port=PORT, log_level='warning'))
threading.Thread(target=srv.run, daemon=True).start()
while not srv.started: time.sleep(.05)

def turn(n):
    rid = f'r{n}'
    think = [{'type': 'flow', 'ev': 'agent_start', 'request_id': rid},
             {'is_from_bot': True, 'chunk': f'Смотрю структуру проекта, шаг {n}.', 'kind': 'live', 'id': f'th{n}', 'active_requests': 1},
             {'is_from_bot': True, 'chunk': '', 'kind': 'reasoning_end', 'id': f'th{n}'},
             {'type': 'flow', 'ev': 'tool_start', 'call_id': f't{n}', 'request_id': rid, 'slot': 'sandbox', 'label': 'Читаю файлы проекта'}]
    done = [{'type': 'flow', 'ev': 'tool_end', 'call_id': f't{n}', 'request_id': rid, 'slot': 'sandbox', 'label': 'Читаю файлы проекта', 'ok': True, 'ms': 180},
            {'is_from_bot': True, 'kind': 'answer_start', 'id': f'b{n}', 'chunk': ''},
            {'is_from_bot': True, 'kind': 'answer_delta', 'id': f'b{n}', 'chunk': f'Ответ по SSE номер {n}.'},
            {'is_from_bot': True, 'kind': 'answer_end', 'id': f'b{n}', 'chunk': f'Ответ по SSE номер {n}.'},
            {'is_from_bot': True, 'kind': 'final_commit', 'id': f'b{n}', 'chunk': ''},
            {'is_from_bot': True, 'message': f'Ответ по SSE номер {n}.', 'message_id': f'b{n}', 'done': True}]
    return think, done

CH = "(()=>{const c=__catchpmApp._sockets.c1;return c?{rs:c.readyState,tr:c.transport||'native',fb:!!c.fellBack,blocked:window.ChatTransport.isWsBlocked()}:null})()"

async def case(b, hc, w, h, theme, mode):
    BLOCK['ws'] = mode == 'blocked'
    c = await b.new_context(viewport={'width': w, 'height': h}, is_mobile=w < 600, has_touch=w < 600)
    pg = await c.new_page(); errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))
    state = {'sends': 0}
    async def api(rt):
        url = rt.request.url; data = {}
        if '/whatsnew/' in url: data = {'demo': False, 'updates': [], 'releases': []}
        elif '/chats/page' in url: data = {'chats': [{'id': 'c1', 'last_message': 'Проверка SSE'}, {'id': 'c2', 'last_message': 'Другой чат'}]}
        elif '/memory/stats' in url: data = {'journal': {'active': 0, 'total_chars': 0}, 'summary': {'text': ''}, 'context': {'tokens': 0, 'max_tokens': 64000}}
        elif '/messages' in url: data = {'messages': [], 'has_more': False}
        elif '/models' in url: data = {'agent_available': True, 'models': [{'id': 'coder', 'name': 'Coder', 'label': 'Coder'}], 'default_model': 'coder'}
        elif '/send_message' in url:
            state['sends'] += 1; data = {'request_id': f"r{state['sends']}", 'active_requests': 1}
        elif '/run_status' in url: data = {'running': False}
        await rt.fulfill(status=200, content_type='application/json', body=json.dumps(data))
    await c.route(lambda u: '/api/' in u and not u.split('?')[0].endswith('/events'), api)
    await c.route_web_socket('**/ws/group/**', lambda ws: None)
    await c.route_web_socket('**/ws/presence', lambda ws: None)
    await pg.add_init_script("localStorage.setItem('fm:off','1');localStorage.removeItem('augent.rt.wsBlockedUntil')")
    await pg.goto(f'{BASE}/{PAGE}')
    await pg.wait_for_function('window.__catchpmApp?.isUIReady', timeout=15000)
    if theme == 'dark': await pg.locator('#theme-toggle').click()
    await pg.wait_for_timeout(400)
    t0 = time.time()
    await pg.evaluate("window.__catchpmApp.openChat('c1',{isNewChat:true})")
    await pg.wait_for_function("__catchpmApp._sockets.c1?.readyState===1", timeout=8000)
    rec = {'case': f'{w}_{theme}_{mode}', 'open_ms': int((time.time() - t0) * 1000), 'channel': await pg.evaluate(CH)}
    want = 'sse' if mode == 'blocked' else 'ws'
    assert rec['channel']['tr'] == want and rec['channel']['fb'] == (mode == 'blocked'), rec
    assert rec['channel']['blocked'] == (mode == 'blocked'), rec
    turns = []
    for n in (1, 2):
        await pg.evaluate('(n)=>window.__catchpmApp.sendMessage("Проверь проект, запрос "+n)', n)
        assert state['sends'] == n, state
        think, done = turn(n)
        await hc.post('/__test/emit', json={'chat_id': 'c1', 'messages': think})
        await pg.wait_for_timeout(150)
        p = await pg.evaluate("""(n)=>{const st=__catchpmApp._getStream('c1');const w=st.reasoningWrapEl;
            return {connected:!!w?.isConnected, blocks:st.pendingBotEl?.querySelectorAll('.reasoning-block').length||0,
                    thought:(st.pendingBotEl?.textContent||'').includes('Смотрю структуру проекта, шаг '+n),
                    tool:(w?.textContent||'').includes('Читаю файлы проекта'), run:__catchpmApp._runState}}""", n)
        assert p['connected'] and p['blocks'] == 1 and p['thought'] and p['tool'], p
        if n == 2 and SHOT:
            await pg.evaluate("document.querySelectorAll('.reasoning-block').forEach(e=>e.classList.remove('reasoning-collapsed'))")
            await pg.wait_for_timeout(250)
            await pg.screenshot(path=str(OUT / f'think_{w}_{theme}_{mode}.png'))
        await hc.post('/__test/emit', json={'chat_id': 'c1', 'messages': done})
        await pg.wait_for_timeout(250)
        f = await pg.evaluate("""(n)=>({idle:__catchpmApp._runState==='idle',
            answers:[...document.querySelectorAll('.chat-messages .agent-message')].filter(e=>e.textContent.includes('Ответ по SSE номер '+n)).length})""", n)
        assert f['idle'] and f['answers'] == 1, (n, f, await pg.evaluate('__catchpmApp._runState'))
        turns.append({**p, **f})
    rec['turns'] = turns
    if SHOT: await pg.screenshot(path=str(OUT / f'final_{w}_{theme}_{mode}.png'))
    if mode == 'blocked':
        # Обрыв SSE со стороны сервера → app.js переподключает, уже сразу по SSE.
        await hc.post('/__test/drop', json={'chat_id': 'c1'})
        t1 = time.time()
        await pg.wait_for_function("(()=>{const c=__catchpmApp._sockets.c1;return c&&c.readyState===1&&!c.fellBack})()", timeout=10000)
        rec['reconnect_ms'] = int((time.time() - t1) * 1000); rec['after_reconnect'] = await pg.evaluate(CH)
        assert rec['after_reconnect']['tr'] == 'sse', rec
        await pg.wait_for_timeout(200)
        rec['server_counts'] = (await hc.get('/__test/counts/c1')).json()
        assert rec['server_counts'] == {'ws': 0, 'sse': 1}, rec
        # Переключение чата: старый канал закрывается намеренно, без лишних переподключений.
        await pg.evaluate("window.__catchpmApp.openChat('c2')"); await pg.wait_for_timeout(600)
        rec['c2'] = await pg.evaluate("(()=>{const c=__catchpmApp._sockets.c2;return c?{rs:c.readyState,tr:c.transport}:null})()")
        rec['c2_server'] = (await hc.get('/__test/counts/c2')).json()
        # openChat не закрывает канал прошлого чата (как и с WS) — проверяем только новый.
        assert rec['c2'] == {'rs': 1, 'tr': 'sse'} and rec['c2_server'] == {'ws': 0, 'sse': 1}, rec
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
