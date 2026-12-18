"""Browser regression for the editor file-panel resize and storage layout.

Run from the repository root with jinja2, playwright and Chromium installed:
    python api_gateway/tests/browser/verify_editor_sidebar_resize.py
Uses explicitly synthetic API fixtures with production template/CSS/JS.
"""
import asyncio, json, threading, functools, http.server, urllib.parse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from playwright.async_api import async_playwright
R=Path(__file__).resolve().parents[3]; W=R.parent; ROOT=R/'api_gateway'; OUT=R/'output/editor-sidebar'
OUT.mkdir(parents=True, exist_ok=True)
env=Environment(loader=FileSystemLoader(ROOT/'templates'))
STATE={'used':635*1024**2,'unknown':False,'error':False,'delay':False}
# Explicit synthetic endpoint fixtures for testing production template/JS/CSS.
class H(http.server.SimpleHTTPRequestHandler):
 def log_message(self,*a):pass
 def translate_path(self,path):
  p=urllib.parse.urlparse(path).path
  if p.startswith('/static/js/vendor/monaco/'):
   candidate=ROOT/p.lstrip('/')
   return str(candidate if candidate.exists() else W/'Microservices/api_gateway'/p.lstrip('/'))
  return str(ROOT/p.lstrip('/'))
 def send_json(self,d,status=200):
  b=json.dumps(d).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(b)
 def do_GET(self):
  p=urllib.parse.urlparse(self.path);q=urllib.parse.parse_qs(p.query)
  if p.path=='/editor':
   b=env.get_template('editor.html').render(chat_id='',workspace_id='',readonly=False,chat_transport='ws').encode();self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(b)
  elif p.path=='/api/editor/workspaces':self.send_json({'workspaces':[{'workspace_id':'ws1','title':'Рабочая область'},{'workspace_id':'ws2','title':'Вторая область'}]})
  elif p.path=='/api/editor/tree':self.send_json({'tree':[{'name':'src','path':'src','type':'dir','children':[{'name':'app.py','path':'src/app.py','type':'file','size':635*1024**2}]},{'name':'README.md','path':'README.md','type':'file','size':0}]+[{'name':f'file_{i}.py','path':f'file_{i}.py','type':'file','size':0} for i in range(100)]})
  elif p.path=='/api/editor/usage':
   ws=q.get('workspace_id',['ws1'])[0]
   if STATE['delay'] and ws=='ws1':
    import time;time.sleep(.4)
   if STATE['error']:return self.send_json({},502)
   self.send_json({'used_bytes': None if STATE['unknown'] else (STATE['used'] if ws=='ws1' else 100*1024**2),'limit_bytes':1024**3,'files_bytes':600*1024**2,'docker_bytes':35*1024**2,'warning_ratio':.8,'approximate':True})
  elif p.path=='/api/editor/ttl':self.send_json({'remaining_seconds':30000,'ttl_seconds':86400})
  elif p.path=='/api/editor/watch':
   self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers();self.wfile.write(b': test\n\n')
  elif p.path=='/api/editor/secrets':self.send_json({'secrets':[]})
  elif p.path.startswith('/api/'):self.send_json({})
  else:super().do_GET()
s=http.server.ThreadingHTTPServer(('127.0.0.1',18133),H);threading.Thread(target=s.serve_forever,daemon=True).start()
async def main():
 results=[]
 async with async_playwright() as p:
  browser=await p.chromium.launch(headless=True,args=['--no-sandbox'])
  for theme in ['light','dark']:
   page=await browser.new_page(viewport={'width':1280,'height':760});errors=[]
   page.on('pageerror',lambda e:errors.append(str(e)))
   await page.add_init_script(f'localStorage.setItem("theme","{theme}");localStorage.setItem("catchpm:ed-sidebar-collapsed","0");localStorage.setItem("catchpm:ed-ai-collapsed","1");')
   await page.route('https://fonts.googleapis.com/**',lambda r:r.abort())
   await page.route('https://fonts.gstatic.com/**',lambda r:r.abort())
   await page.goto('http://127.0.0.1:18133/editor')
   await page.locator('#ed-storage-percent').get_by_text('62%',exact=True).wait_for(timeout=30000)
   bar=page.locator('#ed-sidebar');handle=page.locator('#ed-sidebar-resizer')
   async def width(expected):
    await page.wait_for_timeout(300)
    actual=(await bar.bounding_box())['width'];assert abs(actual-expected)<2,(actual,expected)
   async def drag(delta):
    b=await handle.bounding_box();x=b['x']+b['width']/2
    await page.mouse.move(x,300);await page.mouse.down();await page.mouse.move(x+delta,300,steps=12);await page.mouse.up()
   await width(250)
   assert await page.locator('#sec-list > #ed-storage').count()==1
   await drag(150);await width(400)
   assert await page.evaluate('localStorage.getItem("catchpm:ed-sidebar-width")')=='400'
   assert not await page.locator('body').evaluate('(e)=>e.classList.contains("is-resizing")')
   await page.reload();await page.locator('#ed-storage-percent').get_by_text('62%',exact=True).wait_for();await width(400)
   await handle.focus();await page.keyboard.press('ArrowRight');await width(410)
   await page.keyboard.press('Shift+ArrowLeft');await width(360)
   await page.keyboard.press('End');await width(500)
   await drag(300);await width(500)
   await drag(-700);await width(250)
   await handle.focus();await page.keyboard.press('End');await width(500)
   await handle.dblclick();await width(250)
   await drag(140);await width(390)
   await page.locator('#sidebar-collapse-btn').click();await width(0)
   await page.locator('#sidebar-expand-btn').click();await width(390)
   # Restore user width after viewport clamp without corrupting preference.
   await page.set_viewport_size({'width':800,'height':760});await width(360)
   await page.set_viewport_size({'width':1280,'height':760});await width(390)
   # Dense tree scrolls without pushing status or resize handle away.
   await page.locator('#ed-tree').evaluate('(e)=>{e.scrollTop=e.scrollHeight}')
   assert await page.locator('#ed-tree').evaluate('(e)=>e.scrollHeight>e.clientHeight')
   geom=await page.locator('#ed-storage').evaluate('(e)=>({w:e.clientWidth,scroll:e.scrollWidth,right:e.getBoundingClientRect().right})')
   assert geom['scroll']<=geom['w'] and geom['right']<400,geom
   await page.mouse.move(1100,750);await page.wait_for_timeout(1200);await page.screenshot(path=str(OUT/f'sidebar_{theme}_1280.png'))
   # Mobile drawer has fixed width, no resize affordance; return to desktop preserves width.
   await page.set_viewport_size({'width':390,'height':760});await page.wait_for_timeout(400)
   assert not await handle.is_visible()
   await page.locator('#sidebar-expand-btn').click();await width(280)
   assert await page.locator('#ed-storage').is_visible()
   await page.mouse.move(389,750);await page.wait_for_timeout(1200);await page.screenshot(path=str(OUT/f'sidebar_{theme}_390.png'))
   await page.set_viewport_size({'width':1280,'height':760});await width(390)
   # Cancelled pointer drag releases UI state.
   b=await handle.bounding_box();await page.mouse.move(b['x']+3,300);await page.mouse.down()
   await handle.dispatch_event('pointercancel',{'pointerId':1})
   await page.mouse.up()
   assert not await page.locator('body').evaluate('(e)=>e.classList.contains("is-resizing")')
   assert not errors,errors
   results.append({'theme':theme,'drag_keyboard_reload_collapse_clamp_mobile_scroll_cancel':'pass','geometry':geom,'page_errors':errors})
   await page.close()
  await browser.close()
 (OUT/'results.json').write_text(json.dumps(results,indent=2));print(json.dumps(results))
try:asyncio.run(main())
finally:s.shutdown()
