"""Real ChatApp + ReasoningRounds: live tools and delayed history/run-status races.
Run: python3 api_gateway/tests/browser/verify_reasoning_same_chat.py [--expect-bugs]
No application server or external services required; delayed fetches are controlled.
"""
import asyncio, json, sys
from pathlib import Path
from playwright.async_api import async_playwright
GW = Path(__file__).resolve().parents[2]
APP = (GW/'static/js/app.js').read_text().split('/* ── Точка входа')[0] + '\nwindow.ChatApp = ChatApp;'
FIXTURE = r'''
window.__catchpmApp = window.a = new ChatApp();
a.currentChat='c1'; a.currentUser={user_id:56};
a._initMessagesFade=()=>{}; a._initHistoryScrollLoader=()=>{};
a._clearAllStatuses=()=>{}; a._removeBotPlaceholder=()=>{};
a._onRunFinished=()=>{a._runState='idle'};
a._setSendButtonMode=()=>{}; a._markChatRunning=()=>{};
a._syncBotPlaceholder=()=>{}; a._updateActiveRequestsUI=()=>{};
a._createBotPlaceholder=()=>{};
a._renderBotStructuredContent=(el,text)=>{el.textContent=text};
a._runState='running';
window.frame = f => a._onWsMessage('c1',{data:JSON.stringify({type:'flow',request_id:'r1',...f})});
window.begin = () => {
  a._hardResetStreamState('c1'); a._runState='running';
  frame({ev:'agent_start'});
  frame({ev:'tool_start',call_id:'t1',slot:'sandbox',label:'Проверяю проект'});
};
window.probe = () => {
 const st=a._ensureStream('c1'), box=a.getMessagesContainer();
 return {visible:!!box.querySelector('.reasoning-block'), connected:!!st.reasoningWrapEl?.isConnected,
 blocks:box.querySelectorAll('.reasoning-block').length,running:a._runState,
 text:box.textContent,tools:box.querySelectorAll('.rg-r.is-call').length};
};
window.deferFetch = () => {
 let release; window.fetch=()=>new Promise(resolve=>{release=resolve});
 return data=>release({ok:true,json:async()=>data});
};
'''

async def run():
    out=[]
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        for width,height in [(1440,900),(390,760)]:
            for theme in ['light','dark']:
                page=await browser.new_page(viewport={'width':width,'height':height})
                errors=[]; page.on('pageerror',lambda e:errors.append(str(e)))
                await page.route('http://test.local/**', lambda r: r.fulfill(status=200,content_type='text/html',body='<html></html>'))
                await page.goto('http://test.local/')
                await page.set_content('<div id="view-agent"><div class="chat-messages"><div class="user-message-wrapper">Проверь проект</div></div></div>')
                await page.evaluate('(theme)=>document.documentElement.dataset.theme=theme',theme)
                await page.add_style_tag(content=(GW/'static/css/theme.css').read_text())
                for name in ['chat.css','reasoning-rounds.css']:
                    await page.add_style_tag(content=(GW/'static/css'/name).read_text())
                await page.add_script_tag(content=APP)
                await page.add_script_tag(content=(GW/'static/js/reasoning-rounds.js').read_text())
                await page.add_script_tag(content=FIXTURE)
                # renderMessages called while a tool-only turn is already streaming.
                await page.evaluate('begin()'); await page.wait_for_timeout(80)
                initial=await page.evaluate('probe()')
                await page.evaluate("a.renderMessages([]);frame({ev:'tool_end',call_id:'t1',ok:true,ms:100});frame({ev:'tool_start',call_id:'t2',slot:'sandbox',label:'Читаю файлы'})")
                await page.wait_for_timeout(80); detached=await page.evaluate('probe()')
                # A status snapshot started BEFORE a new send resolves after it.
                await page.evaluate("window.release=deferFetch();window.oldStatus=a._restoreRunningUI('c1');begin();a._sendingInFlightChat=null;release({running:false});")
                await page.wait_for_timeout(100)
                stale=await page.evaluate('probe()')
                # History response started before a new send must not erase its user/turn.
                await page.evaluate("window.release=deferFetch();window.oldHistory=a.loadMessages('c1');begin();a.getMessagesContainer().insertAdjacentHTML('beforeend','<div id=optimistic>Новый запрос</div>');release([])")
                await page.wait_for_timeout(100); history=await page.evaluate("({...probe(),optimistic:!!document.querySelector('#optimistic')})")
                # Newest history request wins even when two requests target the same chat.
                await page.evaluate("window.r1=deferFetch();window.h1=a.loadMessages('c1');window.r2=deferFetch();window.h2=a.loadMessages('c1');r2([])")
                await page.wait_for_timeout(50)
                await page.evaluate("a.getMessagesContainer().insertAdjacentHTML('beforeend','<div id=newest>Свежая история</div>');r1([])")
                await page.wait_for_timeout(50)
                latest=await page.evaluate("!!document.querySelector('#newest')")
                # around-id requests have the same stale-turn protection.
                await page.evaluate("window.release=deferFetch();window.around=a.loadMessagesAround('c1',10);begin();a.getMessagesContainer().insertAdjacentHTML('beforeend','<div id=around>Запрос</div>');release({messages:[]})")
                await page.wait_for_timeout(80)
                around=await page.evaluate("!!document.querySelector('#around')")
                # Loading flag remains set until the response BODY has been consumed.
                await page.evaluate("window.fetch=async()=>({ok:true,json:()=>new Promise(r=>window.bodyReady=r)});window.bodyLoad=a.loadMessages('c1');void 0")
                await page.wait_for_timeout(20)
                loading=await page.evaluate("a._loadingMessagesChat==='c1'")
                await page.evaluate("bodyReady([])"); await page.wait_for_timeout(50)
                # Background flow remains detached until reentering its chat.
                await page.evaluate("a._hardResetStreamState('c1');a.currentChat='c2';frame({ev:'agent_start'});frame({ev:'tool_start',call_id:'bg',label:'В фоне',slot:'sandbox'})")
                background=await page.evaluate("!a._getStream('c1').pendingBotEl.isConnected")
                await page.evaluate("a.currentChat='c1';a.renderMessages([])"); await page.wait_for_timeout(50)
                reentered=await page.evaluate('probe()')
                # Out-of-order status responses in the SAME turn: newest request wins.
                await page.evaluate("window.sr1=deferFetch();window.s1=a._restoreRunningUI('c1');window.sr2=deferFetch();window.s2=a._restoreRunningUI('c1');sr2({running:false})")
                await page.wait_for_timeout(60)
                await page.evaluate("a._runState='status-sentinel';sr1({running:false})")
                await page.wait_for_timeout(60)
                latest_status=await page.evaluate("a._runState==='status-sentinel'")
                # Repeated turns without thoughts must each create exactly one current block.
                await page.evaluate("a.getMessagesContainer().innerHTML='<div class=user-message-wrapper>Второй запрос</div>';begin();frame({ev:'tool_end',call_id:'t1',ok:true,ms:100})")
                await page.wait_for_timeout(100); repeat=await page.evaluate('probe()')
                result={'viewport':f'{width}x{height}','theme':theme,'initial':initial,'after_render':detached,'stale_status':stale,'stale_history':history,'repeat':repeat,'latest_status':latest_status,'latest_history':latest,'around':around,'loading_body':loading,'background_detached':background,'reentered':reentered,'errors':errors}
                out.append(result)
                if '--expect-bugs' not in sys.argv:
                    assert initial['visible'] and initial['tools']==1,result
                    assert detached['visible'] and detached['connected'] and detached['tools']==2,result
                    assert stale['running']=='running' and stale['connected'],result
                    assert history['optimistic'] and history['connected'],result
                    assert repeat['blocks']==1 and repeat['tools']==1,result
                    assert latest_status and latest and around and loading and background and reentered['connected'],result
                    assert not errors,result
                if '--screenshots' in sys.argv:
                    output=GW.parents[1]/'output/reasoning_same_chat';output.mkdir(parents=True,exist_ok=True)
                    await page.evaluate("document.querySelectorAll('.reasoning-block').forEach(e=>e.classList.remove('reasoning-collapsed'))")
                    await page.screenshot(path=str(output/f'{width}_{theme}.png'))
                await page.close()
        await browser.close()
    print(json.dumps(out,ensure_ascii=False,indent=2))
    print('PASS' if '--expect-bugs' not in sys.argv else 'BASELINE')

if __name__=='__main__':asyncio.run(run())
