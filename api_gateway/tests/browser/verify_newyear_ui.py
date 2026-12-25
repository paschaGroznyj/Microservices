#!/usr/bin/env python3
"""Browser regression for real chat template/static assets (Playwright + Jinja2).
Run: python api_gateway/tests/browser/verify_newyear_ui.py
Optional: NY_UI_TEST_OUTPUT=/path/to/output for screenshots and results.json.
Only API responses are fixtures; no production backend is contacted.
"""
import functools,http.server,json,re,threading
from pathlib import Path
import jinja2
from playwright.sync_api import sync_playwright
import os
from datetime import datetime
from urllib.parse import urlparse
MS=Path(__file__).resolve().parents[2]
OUT=Path(os.environ.get('NY_UI_TEST_OUTPUT', '/tmp/ny-ui-border-tree'))
OUT.mkdir(parents=True,exist_ok=True)
PORT=0
AGENTS = [('mint', 'HelixOne'), ('purple', 'VortexII'), ('pink', 'AetherXii'), ('blue', 'NovaSix'),
          ('green', 'QuantumY'), ('teal', 'CipherZ'), ('peach', 'SolariX')]
TITLES = ['Воркспейсы и квота', 'Презентация AI Journey', 'Device bridge', 'Работа с дашбордом',
          'Презентация платформы', 'Референс денс', 'Референс авто']

def mk_chats():
    return [{'id': str(1001 + i), 'last_message': f'Последнее сообщение в чате «{t}»',
             'timestamp': f'2026-12-20T{10 + i:02d}:00:00', 'is_deleted': False, 'is_favorite': False,
             'renamed_title': t, 'auto_title': None, 'mini_agent_type': a,
             'mini_agent_name': n, 'running': False}
            for i, (t, (a, n)) in enumerate(zip(TITLES, AGENTS))]

IGN = ('WebSocket', 'ws://', 'EventSource', 'Failed to load resource', 'net::ERR', '/ws/', 'favicon', 'fonts.g')

def make_api():
    chats = mk_chats()
    def handler(route):
        p = urlparse(route.request.url).path
        body = {}
        if p == '/api/auth/me':
            body = {'username': 'pisoldatkin', 'display_name': 'Павел Солдаткин', 'initials': 'ПС',
                    'av_tone': 3, 'user_id': 56, 'is_admin': True}
        elif p == '/api/chats/page':
            body = {'chats': chats, 'total': len(chats), 'next_cursor': None}
        elif p == '/api/chats/running':
            body = {'running': []}
        elif p == '/api/chats/total':
            body = {'total': len(chats)}
        elif p.startswith('/api/presence'):
            body = {'online': []}
        route.fulfill(status=200, content_type='application/json', body=json.dumps(body))
    return handler

env=jinja2.Environment(loader=jinja2.FileSystemLoader(str(MS/'templates')))
html=env.get_template('chat.html').render(user={'username':'pisoldatkin','display_name':'Павел','initials':'ПС','av_tone':3,'user_id':56},is_sigma=False,app_version='1.0.9')
html=re.sub(r'<script[^>]*unpkg[^>]*></script>','',html)
html=html.replace('</head>',"<script>let t=new URLSearchParams(location.search).get('theme');localStorage.setItem('theme',t);document.documentElement.dataset.theme=t;</script></head>")
(MS/'ny_ui_app.html').write_text(html)
class H(http.server.SimpleHTTPRequestHandler):
 def log_message(self,*a):pass
srv=http.server.ThreadingHTTPServer(('127.0.0.1',PORT),functools.partial(H,directory=str(MS)));PORT=srv.server_port;threading.Thread(target=srv.serve_forever,daemon=True).start()
PROBE='''() => {
 let m=document.querySelector('.chat-messages:not(.gc-messages)'),t=document.querySelector('.ny-chat-tree'),sb=document.querySelector('.sidebar');
 let r=e=>{let b=e.getBoundingClientRect();return {x:b.x,y:b.y,w:b.width,h:b.height,right:b.right,bottom:b.bottom}};
 return {tree:t&&!t.hidden?r(t):null,messages:r(m),sb:r(sb),miniTree:!!document.querySelector('.ny-layer--edge .ny-tree'),
 snow:document.querySelectorAll('.ny-flake').length,layers:document.querySelectorAll('.ny-layer').length,trees:document.querySelectorAll('.ny-chat-tree').length,
 overflow:document.documentElement.scrollWidth-innerWidth,pointer:t&&getComputedStyle(t).pointerEvents,
 bulbs:[...document.querySelectorAll('.ny-layer--edge .ny-bulb')].map(e=>r(e))};}'''
results={}
with sync_playwright() as pw:
 browser=pw.chromium.launch()
 for width,theme in [(1280,'light'),(1280,'dark'),(390,'light'),(390,'dark')]:
  pg=browser.new_page(viewport={'width':width,'height':844 if width==390 else 800},device_scale_factor=1,has_touch=width==390,is_mobile=width==390)
  errors=[];pg.on('pageerror',lambda e: errors.append(str(e)))
  base=make_api()
  def api(route):
   if '/memory/stats' in route.request.url:
    route.fulfill(status=200,content_type='application/json',body=json.dumps({'journal':{'active':0,'total_chars':0},'summary':{'text':''},'context':{}}))
   else: base(route)
  pg.route('**/api/**',api);pg.goto(f'http://127.0.0.1:{PORT}/ny_ui_app.html?theme={theme}');pg.wait_for_timeout(1200)
  assert pg.locator('.ny-chat-tree:visible').count()==0,'tree visible on start'
  # Exercise real navigation through sidebar row. Messages API is empty in this stand.
  pg.evaluate("document.querySelector('.sidebar').classList.add('open')")
  row=pg.locator('.chat-item[data-chat-id]').first
  if not row.count():
   print('rows',pg.locator('.chat-item').count());raise AssertionError('no chat rows')
  pg.wait_for_timeout(450);row.click(force=True);pg.wait_for_timeout(700)
  # Some stand rows open by pointer delegation; assert actual chat view is open.
  pg.wait_for_function("!document.querySelector('.chat-messages:not(.gc-messages)').classList.contains('hidden')")
  pg.evaluate("document.querySelector('.sidebar').classList.remove('open');document.querySelector('.sidebar-overlay')?.classList.remove('active')")
  pg.wait_for_timeout(350)
  res=pg.evaluate(PROBE);assert res['tree'],res
  assert res['pointer']=='none' and res['overflow']==0 and not res['miniTree']
  sb=res['sb']
  for b in res['bulbs']:
   assert b['x']>=sb['x']-.1 and b['right']<=sb['right']+.1
   assert b['y']>=sb['y']-.1 and b['bottom']<=sb['bottom']+.1
   cx=b['x']+b['w']/2;cy=b['y']+b['h']/2
   assert min(cx-sb['x'],sb['right']-cx,cy-sb['y'],sb['bottom']-cy)<=8
  assert res['tree']['right']<=res['messages']['right'] and res['tree']['bottom']<=res['messages']['bottom']
  # Move the Christmas cursor off the sidebar before screenshots.
  pg.mouse.move(width-2,2);pg.wait_for_timeout(120)
  pg.screenshot(path=str(OUT/f'chat_{width}_{theme}.png'))
  # Resizing the actual sidebar re-anchors the tree and preserves border bulbs.
  if width==1280:
   pg.evaluate("document.querySelector('.sidebar').style.width='300px';document.querySelector('.sidebar').style.minWidth='300px'")
   pg.wait_for_timeout(200)
   moved=pg.evaluate(PROBE)
   assert moved['tree']['right']==res['tree']['right']
   pg.evaluate("document.querySelector('.sidebar').style.width='';document.querySelector('.sidebar').style.minWidth=''")
   pg.wait_for_timeout(200)
  # The tree is hit-transparent, including its SVG children.
  assert pg.locator('.ny-chat-tree').evaluate("e=>{let r=e.getBoundingClientRect();return !document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('.ny-chat-tree')}")
  # Tree remains anchored while the message lane scrolls, including fade-top.
  pg.evaluate("""() => {let m=document.querySelector('.chat-messages:not(.gc-messages)');m.classList.add('fade-top');let p=document.createElement('div');p.style.cssText='height:2400px;flex-shrink:0';m.appendChild(p);m.scrollTop=500;}""")
  pg.wait_for_timeout(100);assert pg.evaluate(PROBE)['tree']==res['tree']
  pg.evaluate('NewYearUI.disable()');assert pg.locator('.ny-layer,.ny-chat-tree').count()==0
  pg.evaluate('NewYearUI.enable();NewYearUI.refresh();NewYearUI.refresh()');pg.wait_for_timeout(150)
  assert pg.locator('.ny-chat-tree').count()==1 and pg.locator('.ny-layer--edge').count()==1
  pg.emulate_media(reduced_motion='reduce');pg.wait_for_timeout(100)
  assert pg.locator('.ny-layer--snow').evaluate("e=>getComputedStyle(e).display")=='none'
  assert pg.locator('.ny-tree-lights').evaluate("e=>getComputedStyle(e).animationName")=='none'
  pg.emulate_media(reduced_motion='no-preference')
  # Hidden chat view must not leave the fixed tree floating over other views.
  pg.evaluate("document.querySelector('.chat-messages:not(.gc-messages)').classList.add('hidden')");pg.wait_for_timeout(100)
  assert pg.locator('.ny-chat-tree:visible').count()==0
  # Ancestor tab hidden (not just messages.hidden) also hides the fixed decoration.
  pg.evaluate("document.querySelector('.chat-messages:not(.gc-messages)').classList.remove('hidden')");pg.wait_for_timeout(80)
  pg.evaluate("document.querySelector('#view-agent').classList.add('hidden')");pg.wait_for_timeout(100)
  assert pg.locator('.ny-chat-tree:visible').count()==0
  pg.evaluate("document.querySelector('#view-agent').classList.remove('hidden')");pg.wait_for_timeout(100)
  assert pg.locator('.ny-chat-tree:visible').count()==1
  # Open sidebar to inspect full perimeter, retaining existing snow.
  pg.evaluate("document.querySelector('.sidebar').classList.add('open');NewYearUI.refresh()")
  pg.wait_for_timeout(350);pg.screenshot(path=str(OUT/f'sidebar_{width}_{theme}.png'))
  res['errors']=errors;assert not errors,errors
  results[f'{width}_{theme}']=res;pg.close()
 # Exact boundary, automatic live timer, initial load after cutoff, lifecycle,
 # local timezone and actual header-control geometry. Clock is browser-owned.
 for width,theme in [(1280,'light'),(1280,'dark'),(390,'light'),(390,'dark'),(320,'light'),(768,'dark')]:
  ctx=browser.new_context(viewport={'width':width,'height':844},timezone_id='Europe/Samara',has_touch=width<=390,is_mobile=width<=390)
  pg=ctx.new_page();errors=[];pg.on('pageerror',lambda e: errors.append(str(e)))
  pg.clock.install(time=datetime.fromisoformat('2026-12-30T23:59:58+04:00'))
  pg.clock.pause_at(datetime.fromisoformat('2026-12-30T23:59:59+04:00'))
  pg.route('**/api/**',make_api())
  pg.goto(f'http://127.0.0.1:{PORT}/ny_ui_app.html?theme={theme}')
  banner=pg.locator('.ny-header-banner');banner.wait_for()
  assert banner.get_attribute('aria-label')=='С наступающим Новым годом!'
  geometry=pg.evaluate("""() => {
   const b=document.querySelector('.ny-header-banner'),h=b.parentElement;
   const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height}};
   const r=rect(b), controls=[...h.querySelectorAll('button')].filter(e=>e.getClientRects().length);
   return {banner:r,header:rect(h),overflow:document.documentElement.scrollWidth-innerWidth,
     overlap:controls.some(e=>{let c=rect(e);return Math.min(c.right,r.right)>Math.max(c.x,r.x)&&Math.min(c.bottom,r.bottom)>Math.max(c.y,r.y)}),
     pointer:getComputedStyle(b).pointerEvents,
     transparent:!document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('.ny-header-banner')};
  }""")
  assert not geometry['overlap'] and not geometry['overflow'],geometry
  assert geometry['pointer']=='none' and geometry['transparent'],geometry
  assert geometry['header']['height']==54,geometry
  assert geometry['banner']['x']>=0 and geometry['banner']['right']<=width,geometry
  pg.mouse.move(width-2,200)
  pg.screenshot(path=str(OUT/f'header_before_{width}_{theme}.png'))
  pg.clock.run_for(999)
  assert banner.get_attribute('data-greeting')=='upcoming'
  pg.clock.run_for(1)
  assert banner.get_attribute('aria-label')=='С Новым 2027 годом!'
  assert banner.get_attribute('data-greeting')=='new-year'
  pg.screenshot(path=str(OUT/f'header_after_{width}_{theme}.png'))
  # Focus after clock jump / sleeping tab resynchronizes the text.
  pg.clock.set_system_time(datetime.fromisoformat('2026-12-30T12:00:00+04:00'))
  pg.evaluate("window.dispatchEvent(new Event('focus'))")
  assert banner.get_attribute('data-greeting')=='upcoming'
  pg.clock.set_system_time(datetime.fromisoformat('2027-01-01T00:00:00+04:00'))
  pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
  assert banner.get_attribute('data-greeting')=='new-year'
  pg.evaluate('NewYearUI.disable()');assert banner.count()==0
  pg.clock.run_for(5000);assert banner.count()==0
  pg.evaluate('NewYearUI.enable();NewYearUI.refresh();NewYearUI.refresh()')
  assert banner.count()==1 and banner.get_attribute('data-greeting')=='new-year'
  pg.reload();banner.wait_for()
  assert banner.get_attribute('data-greeting')=='new-year'
  # Real header button remains interactive with the decoration mounted.
  pg.locator('#theme-toggle').click()
  assert pg.evaluate('document.documentElement.dataset.theme')!=theme
  assert not errors,errors
  results[f'header_{width}_{theme}']={'geometry':geometry,'boundary':'2026-12-31T00:00:00+04:00','auto_switch':True,'errors':errors}
  ctx.close()
 browser.close()
(OUT/'results.json').write_text(json.dumps(results,indent=2));srv.shutdown()
(MS/'ny_ui_app.html').unlink(missing_ok=True)
print(json.dumps(results,indent=2))
