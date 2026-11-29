"""Real chat.html, CSS/JS and browser WebSocket; backend replies are mocked.
Three consecutive tool-only turns, a history render during turn 2, both themes
and desktop/mobile. Requires playwright, fastapi, uvicorn, bs4 and jinja2.
Run: python3 api_gateway/tests/browser/verify_reasoning_same_chat_ws.py
"""
import asyncio,json,threading,time
from pathlib import Path
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from bs4 import BeautifulSoup
from jinja2 import Environment
from playwright.async_api import async_playwright
R=Path(__file__).resolve().parents[3]; GW=R/'api_gateway';OUT=R.parent/'output/reasoning_same_chat';OUT.mkdir(parents=True,exist_ok=True)
html=Environment().from_string((GW/'templates/chat.html').read_text()).render(user={'username':'pavel','display_name':'Павел','user_id':56,'role':'admin'},is_sigma=False)
s=BeautifulSoup(html,'html.parser')
for e in list(s.find_all('script')):
 if (e.get('src') or '').startswith('http'):e.decompose()
(GW/'rgsame_t.html').write_text(str(s))
gw=FastAPI();gw.mount('/static',StaticFiles(directory=str(GW/'static')));gw.mount('/',StaticFiles(directory=str(GW)))
srv=uvicorn.Server(uvicorn.Config(gw,host='127.0.0.1',port=18172,log_level='warning'));threading.Thread(target=srv.run,daemon=True).start()
while not srv.started:time.sleep(.05)
async def main():
 async with async_playwright() as p:
  b=await p.chromium.launch(headless=True)
  for w,h in [(1440,900),(390,760)]:
   for theme in ['light','dark']:
    c=await b.new_context(viewport={'width':w,'height':h},is_mobile=w<600,has_touch=w<600);pg=await c.new_page();errors=[];pg.on('pageerror',lambda e:errors.append(str(e)))
    state={'sends':0,'sockets':[],'records':[]}
    async def api(rt):
     url=rt.request.url;data={}
     if '/whatsnew/' in url:data={'demo':False,'updates':[],'releases':[]}
     elif '/chats/page' in url:data={'chats':[{'id':'c1','last_message':'Проверка стрима'},{'id':'c2','last_message':'Другой чат'}]}
     elif '/memory/stats' in url:data={'journal':{'active':0,'total_chars':0},'summary':{'text':''},'context':{'tokens':0,'max_tokens':64000}}
     elif '/messages' in url:data={'messages':[],'has_more':False}
     elif '/models' in url:data={'agent_available':True,'models':[{'id':'coder','name':'Coder','label':'Coder'}],'default_model':'coder'}
     elif '/send_message' in url:
      state['sends']+=1;data={'request_id':f"r{state['sends']}",'active_requests':1}
     elif '/run_status' in url:data={'running':False}
     await rt.fulfill(status=200,content_type='application/json',body=json.dumps(data))
    await c.route(lambda u:'/api/' in u,api)
    await c.route_web_socket('**/ws/chat/**',lambda ws:state['sockets'].append(ws))
    await c.route_web_socket('**/ws/group/**',lambda ws:None)
    await c.route_web_socket('**/ws/presence',lambda ws:None)
    await pg.add_init_script("localStorage.setItem('fm:off','1')")
    await pg.goto('http://127.0.0.1:18172/rgsame_t.html')
    try:await pg.wait_for_function('window.__catchpmApp?.isUIReady',timeout=15000)
    except:print('BOOT ERROR',errors);raise
    if theme=='dark': await pg.locator('#theme-toggle').click()
    await pg.wait_for_timeout(500)
    await pg.evaluate("window.__catchpmApp.openChat('c1',{isNewChat:true})")
    for n in range(1,4):
     await pg.evaluate('(n)=>window.__catchpmApp.sendMessage("Проверь проект, запрос "+n)',n)
     assert state['sends']==n,state
     ws=state['sockets'][-1];rid=f'r{n}'
     for msg in [{'type':'flow','ev':'agent_start','request_id':rid},{'type':'flow','ev':'tool_start','call_id':f't{n}','request_id':rid,'slot':'sandbox','label':'Читаю файлы проекта'}]:ws.send(json.dumps(msg))
     await pg.wait_for_timeout(120)
     probe=await pg.evaluate("""()=>{const a=__catchpmApp,st=a._getStream('c1');return {connected:st.reasoningWrapEl?.isConnected,tool:st.reasoningWrapEl?.textContent,blocks:st.pendingBotEl?.querySelectorAll('.reasoning-block').length}}""")
     assert probe['connected'] and probe['blocks']==1,probe
     ws.send(json.dumps({'type':'flow','ev':'tool_end','call_id':f't{n}','request_id':rid,'slot':'sandbox','label':'Читаю файлы проекта','ok':True,'ms':180}))
     await pg.wait_for_timeout(100)
     if n==2:
      await pg.evaluate("const a=__catchpmApp;a.renderMessages([])")
      ws.send(json.dumps({'type':'flow','ev':'tool_start','call_id':'second','request_id':rid,'slot':'sandbox','label':'Продолжаю проверку'}))
      await pg.wait_for_timeout(100)
      assert await pg.evaluate("__catchpmApp._getStream('c1').reasoningWrapEl.isConnected")
      await pg.evaluate("document.querySelectorAll('.reasoning-block').forEach(e=>e.classList.remove('reasoning-collapsed'))")
      await pg.evaluate("__catchpmApp._noToolsCleanup?.(true)")
      await pg.wait_for_timeout(600)
      styles=await pg.evaluate("(()=>{const e=__catchpmApp._getStream('c1').reasoningWrapEl;return {theme:document.documentElement.dataset.theme,color:getComputedStyle(e).color,bg:getComputedStyle(document.body).backgroundColor,opacity:getComputedStyle(e).opacity,parent:getComputedStyle(e.parentElement).opacity}})()")
      print('STYLES',w,theme,styles,flush=True)
      await pg.screenshot(path=str(OUT/f'full_{w}_{theme}.png'))
     for msg in [{'is_from_bot':True,'kind':'answer_start','id':f'b{n}','chunk':''},{'is_from_bot':True,'kind':'answer_delta','id':f'b{n}','chunk':'Проверка завершена.'},{'is_from_bot':True,'kind':'answer_end','id':f'b{n}','chunk':'Проверка завершена.'},{'is_from_bot':True,'kind':'final_commit','id':f'b{n}','chunk':''},{'is_from_bot':True,'message':'Проверка завершена.','message_id':f'b{n}','done':True}]:
      ws.send(json.dumps(msg));await pg.wait_for_timeout(60)
     await pg.wait_for_timeout(150)
     assert await pg.evaluate("__catchpmApp._runState==='idle'"),await pg.evaluate('__catchpmApp._runState')
     state['records'].append(probe)
    assert not errors,errors
    print(json.dumps({'viewport':f'{w}x{h}','theme':theme,'sent':state['sends'],'turns':state['records'],'errors':errors},ensure_ascii=False),flush=True)
    await c.close()
  await b.close()
try:asyncio.run(main())
finally:srv.should_exit=True;(GW/'rgsame_t.html').unlink(missing_ok=True)
