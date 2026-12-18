import asyncio,json,re
from pathlib import Path
from playwright.async_api import async_playwright
ROOT=Path(__file__).resolve().parents[3]; R=ROOT/'api_gateway'; OUT=ROOT.parent/'output/paperclip'
OUT.mkdir(parents=True,exist_ok=True)
# Actual template styles and actual attachment/menu JS, mocked API payloads only.
tpl = (R/'templates/chat.html').read_text()
css = re.findall(r'href="(/static/css/[^"?]+)', tpl)
js = (R/'static/js/app.js').read_text()
inp = js[js.index('<div class="chat-input-area">'):]
inp = inp[:inp.index('</div>`;')+6]
H = 3600
BASE = [
  dict(workspace_id='w_hot', title='hermes-agent', remaining_seconds=40*60, file_count=3, total_size_bytes=12*1024),
  dict(workspace_id='w_warn', title='Video-shotcraft', remaining_seconds=3*H, file_count=41, total_size_bytes=38*1024*1024),
  dict(workspace_id='w_ok', title='parser fix', remaining_seconds=19*H, file_count=7, total_size_bytes=900*1024),
  dict(workspace_id='w_pin', title='Microservices', remaining_seconds=None, immortal=True, file_count=812, total_size_bytes=2*1024**3),
]
def norm(x):
    x = dict(x); x.setdefault('immortal', False); x['ttl_seconds'] = 86400
    x['editor_url'] = f"/editor?chat_id=c1&workspace_id={x['workspace_id']}"; return x

def page_html(theme, top=False):
    links = ''.join(f'<link rel="stylesheet" href="{c}">' for c in css)
    return f'''<!doctype html><html lang="ru" data-theme="{theme}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{links}</head><body>
<div class="chat-container"><main class="chat-main"><div class="chat-main-inner chat-active" style="height:100vh;display:flex;flex-direction:column;justify-content:flex-end">
<div class="chat-messages" style="flex:1;padding:24px"><div class="message assistant"><div class="message-content">Готово, область собрана.</div></div></div>
<div class="chat-input-container" id="ic" style="position:fixed;left:0;right:0;{{pos}}">{inp}</div></div></main></div>
<script src="/static/js/file-attach.js"></script><script src="/static/js/ws-live.js"></script>
<script>FileAttach.init(document.getElementById('attach-btn'), document.getElementById('ic'), 'a:c1'); WsLive.mount('c1');</script>
</body></html>'''.replace('{pos}', 'top:60px' if top else 'bottom:0')


base=BASE
async def main():
 results=[]
 async with async_playwright() as pw:
  browser=await pw.chromium.launch()
  for theme in ['light','dark']:
   for width in [390,1280]:
    p=await browser.new_page(viewport={'width':width,'height':844},device_scale_factor=1)
    errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
    items=[norm(x) for x in base]
    for i,x in enumerate(items):
     x['usage']={'used_bytes':[635*1024**2,900*1024**2,1250*1024**2,None][i],'limit_bytes':1024**3,'warning_ratio':.8}
    async def route(rt):
     u=rt.request.url
     if '/static/' in u:
      f=R/('static/'+u.split('/static/')[1].split('?')[0]);return await rt.fulfill(path=str(f)) if f.exists() else await rt.fulfill(status=404,body='')
     if '/attachments?' in u:return await rt.fulfill(json={'items':[], 'counts':{'media':0,'files':0,'links':0}})
     if u.endswith('/workspaces/live'):return await rt.fulfill(json={'items':items})
     if 'stand.local' in u:return await rt.fulfill(body=page_html(theme),content_type='text/html')
     await rt.fulfill(status=204,body='')
    await p.route('**/*',route);await p.goto('http://stand.local/');await p.wait_for_timeout(300)
    await p.locator('#attach-btn').click();await p.wait_for_timeout(350)
    menu=p.locator('.wsm');assert await menu.is_visible()
    assert await p.locator('.wsl-storage').count()==4
    assert await p.locator('.wsl-storage.warn').count()==1
    assert await p.locator('.wsl-storage.full').count()==1
    assert await p.locator('.wsl-storage.unknown').count()==1
    assert await p.locator('.wsl-storage.full [role=progressbar]').get_attribute('aria-valuenow')=='100'
    assert await p.locator('.wsl-storage.full [role=progressbar]').get_attribute('aria-valuetext')=='122%'
    geom=await menu.evaluate('e=>{let s=getComputedStyle(e),r=e.getBoundingClientRect();return {left:r.left,right:r.right,width:r.width,borderL:s.borderLeftWidth,borderR:s.borderRightWidth,bg:s.backgroundColor,overflow:e.scrollWidth>e.clientWidth}}')
    assert not geom['overflow'],geom
    if width==390:
     assert geom['left']==0 and geom['right']==390 and geom['borderL']==geom['borderR']=='0px',geom
     # compare handle with actual media stylesheet rather than a hardcoded approximation
     await p.evaluate("let e=document.createElement('div'); e.className='att-grip'; e.id='reference-grip'; document.body.append(e)")
     assert await p.locator('.wsm .grab').evaluate('e=>getComputedStyle(e).backgroundColor')==await p.locator('#reference-grip').evaluate('e=>getComputedStyle(e).backgroundColor')
     await p.locator('#reference-grip').evaluate('e=>e.remove()')
    # all entries reachable by scrolling, status remains inside the list
    await p.locator('.sec.list').evaluate('e=>e.scrollTop=e.scrollHeight')
    assert await p.locator('.wsl-storage.unknown').is_visible()
    await p.locator('.sec.list').evaluate('e=>e.scrollTop=0')
    await p.screenshot(path=str(OUT/f'{theme}_{width}.png'))
    await p.locator('.sec.list').evaluate('e=>e.scrollTop=e.scrollHeight')
    await p.screenshot(path=str(OUT/f'{theme}_{width}_bottom.png'))
    assert await p.locator('.wsm-close, .wsm [data-a=close]').count()==0
    await p.locator('.wsm-back').click(position={'x':5,'y':5});await p.wait_for_timeout(230)
    assert not await menu.evaluate("e=>e.classList.contains('on')")
    await p.locator('#attach-btn').click();await p.keyboard.press('Escape');assert not await menu.evaluate("e=>e.classList.contains('on')")
    # Actual media JS: no close cross, toggle/Escape/backdrop still close it.
    await p.evaluate("""() => {
      const view=document.createElement('section');view.id='view-agent';view.className='view';
      view.style.cssText='position:fixed;inset:0';document.body.append(view);
      const header=document.createElement('div');header.className='header-actions';header.style.cssText='position:fixed;top:10px;left:10px;z-index:100';document.body.append(header);
      window.app={currentChatId:'c1'};
    }""")
    await p.add_script_tag(url='http://fixture/static/js/attachments-panel.js')
    await p.evaluate("AttachmentsPanel.mount('c1');AttachmentsPanel.open()")
    panel=p.locator('.att-panel');await panel.wait_for(state='visible');await p.wait_for_timeout(300)
    close_button=panel.locator('.att-x')
    assert await close_button.count()==1
    if width==390:
     assert not await close_button.is_visible()
    else:
     assert await close_button.is_visible()
     assert await close_button.get_attribute('aria-label')=='Закрыть'
     await close_button.click();await p.wait_for_timeout(300)
     assert await p.locator('.att-panel').count()==0
     await p.evaluate('AttachmentsPanel.open()');await p.wait_for_timeout(300)
     panel=p.locator('.att-panel')
     assert await panel.locator('.att-x').is_visible()
    await p.screenshot(path=str(OUT/f'media_{theme}_{width}.png'))
    await p.keyboard.press('Escape');await p.wait_for_timeout(300)
    assert await p.locator('.att-panel').count()==0
    await p.evaluate('AttachmentsPanel.open()');await p.wait_for_timeout(300)
    if width==390:
     await p.locator('.att-scrim').click(position={'x':5,'y':5})
    else:
     await p.locator('#att-open-btn').click()
    await p.wait_for_timeout(300)
    assert await p.locator('.att-panel').count()==0
    if width==390:
     await p.evaluate('AttachmentsPanel.open()');await p.wait_for_timeout(300)
     await p.locator('.att-scrim').click(position={'x':5,'y':5});await p.wait_for_timeout(300)
     assert await p.locator('.att-panel').count()==0
    assert not errors,errors
    results.append({'theme':theme,'width':width,'geometry':geom,'page_errors':errors,'checks':'quota normal/warn/full/unknown, paperclip no close; media desktop close works/mobile hidden, backdrop/toggle/Escape, scrolling, media grip parity'})
    await p.close()
  await browser.close()
 (OUT/'browser_results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2));print(json.dumps(results,ensure_ascii=False))
asyncio.run(main())
