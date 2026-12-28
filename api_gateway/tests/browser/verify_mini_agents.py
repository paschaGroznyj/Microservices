"""Actual template/CSS/list methods + shared gateway + chats_service + disposable PostgreSQL.
Only service bootstrap, chat navigation and run flags are fixture-controlled.
CHATS_BROWSER_POSTGRES_DSN must point to a disposable database, never production.
MINI_AGENTS_TEST_SQL_FILE optionally overrides the canonical PostgreSQL migration
with an absolute path to an existing, nonempty SQL file.
"""
import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'
import asyncio,http.server,json,re,sys,threading
from pathlib import Path
from urllib.parse import urlparse,parse_qs
from uuid import uuid4
import asyncpg,httpx
from fastapi import FastAPI
from jinja2 import Environment,FileSystemLoader
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT.parent/os.environ.get('MINI_AGENTS_BROWSER_OUT','output/chat-mini-agents');OUT.mkdir(parents=True,exist_ok=True)
sys.path[:0]=[str(ROOT),str(ROOT/'chats_service')]
from app.db.chats_tables import DataBaseChats
SQL_FILE=os.getenv('MINI_AGENTS_TEST_SQL_FILE')
SQL_PATH=Path(SQL_FILE) if SQL_FILE is not None else ROOT/'postgres/sql/02_chats/09_chat_mini_agents.sql'
if not SQL_PATH.is_absolute():
 raise ValueError('MINI_AGENTS_TEST_SQL_FILE must be an absolute path')
if not SQL_PATH.is_file():raise ValueError(f'Mini-agent migration SQL file does not exist: {SQL_PATH}')
MANUAL_SQL=SQL_PATH.read_text(encoding='utf-8')
if not MANUAL_SQL.strip():raise ValueError(f'Mini-agent migration SQL file is empty: {SQL_PATH}')
import app.app as service
from gw_shared import mini_agents_gw as gateway
LOOP=asyncio.new_event_loop();threading.Thread(target=LOOP.run_forever,daemon=True).start()
def run(coro):return asyncio.run_coroutine_threadsafe(coro,LOOP).result(timeout=40)
SCHEMA='browser_mini_'+uuid4().hex;IDS=[]
async def prepare():
 global ADMIN,POOL,DB,UPSTREAM,PROXY
 dsn=os.environ['CHATS_BROWSER_POSTGRES_DSN'];ADMIN=await asyncpg.connect(dsn);await ADMIN.execute(f'CREATE SCHEMA "{SCHEMA}"')
 POOL=await asyncpg.create_pool(dsn,min_size=1,max_size=6,server_settings={'search_path':SCHEMA})
 for sql in ['02_chats/01_chats_core.sql','02_chats/04_agent_tasks.sql']:await POOL.execute((ROOT/'postgres/sql'/sql).read_text())
 await POOL.execute("CREATE TABLE users (id BIGINT PRIMARY KEY, username TEXT UNIQUE); INSERT INTO users VALUES (7,'owner'),(8,'other')")
 await POOL.execute((ROOT/'postgres/sql/03_agent/03_chats_forks.sql').read_text());await POOL.execute(MANUAL_SQL)
 DB=DataBaseChats();DB.pool=POOL;service.db=DB
 titles=['Рабочие заметки','План на неделю','Голосовой помощник','Разбор документа','Новый проект','Редактор интерфейса','Идеи для релиза','Личный помощник']
 for title,kind in zip(titles,['mint','purple','pink','blue','green','peach','yellow','teal']):
  identity=await DB.allocate_chat(str(uuid4()),7,'pm');cid=identity['chat_id'];IDS.append(cid)
  await DB.rename_chat(cid,7,title);await DB.update_chat_mini_agent(cid,7,kind,None)
 await DB.set_chat_favorite(IDS[0],7,True)
 UPSTREAM=httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app),base_url='http://chats')
 async def user(_):return {'user_id':7,'username':'owner'}
 gateway.bind(get_client=lambda:UPSTREAM,get_user=user,chats_url='http://chats')
 proxy=FastAPI();proxy.include_router(gateway.router);PROXY=httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy),base_url='http://gateway')
async def api(method,path,body=None):
 p=urlparse(path);q=parse_qs(p.query)
 if p.path=='/api/chats/new':
  r=await UPSTREAM.post('/chat/new',json={'user_id':7,'gateway_target':'sigma' if (body or {}).get('_sigma') else 'main','type_agent':'pm'});return r.status_code,r.json()
 if p.path.endswith('/mini-agent'):
  r=await PROXY.request(method,p.path,json=body);return r.status_code,r.json()
 if p.path=='/api/chats/page':return 200,await DB.get_user_chats_page('owner',int(q.get('limit',['40'])[0]),q.get('cursor',[None])[0],q.get('include',[None])[0])
 if p.path=='/api/chats':return 200,await DB.get_user_chats_summary('owner')
 if p.path.endswith('/rename'):
  r=await UPSTREAM.post('/chat/rename',json={'chat_id':p.path.split('/')[3],'user_id':7,'new_title':body['new_title']});return r.status_code,r.json()
 return 200,{}
def html(sigma):
 t=Environment(loader=FileSystemLoader(ROOT/'api_gateway/templates')).get_template('chat.html').render(user={'user_id':7,'username':'Pavel','display_name':'Павел Солдаткин','avatar_tone':0,'initials':'ПС'},is_sigma=sigma,app_version='test')
 t=re.sub(r'<script\b[^>]*>.*?</script>','',t,flags=re.S|re.I)
 t=re.sub(r'<link[^>]+(?:fonts.googleapis|fonts.gstatic|cdn.jsdelivr|cdnjs)[^>]*>','',t)
 module='app_sigma.js' if sigma else 'app.js'
 return t.replace('</body>',f'''<script src="/static/js/sidebar-ui.js"></script><script src="/static/js/run-anim.js"></script><script src="/static/js/anchored-popup.js"></script><script src="/static/js/blob-bots.js"></script><script src="/static/js/blob-bots-sidebar.js"></script><script src="/static/js/chat-mini-agents.js"></script>
<script type="module">import app from '/static/js/{module}';window.app=app;app.currentUser={{user_id:7,username:'owner'}};
app._scheduleRunningPoll=()=>{{}};app._syncChatsPager=()=>{{}};
app.openChat=async id=>{{app.currentChat=id;document.querySelectorAll('.chat-item--c').forEach(e=>e.classList.toggle('active',e.dataset.chatId===id));}};
app.currentChat={json.dumps(IDS[0])};await app.loadChats();app.setupUI();document.querySelector('.sidebar').classList.add('open');window.__miniReady=true;
</script></body>''')
class Handler(http.server.SimpleHTTPRequestHandler):
 def __init__(self,*a,**kw):super().__init__(*a,directory=str(ROOT/'api_gateway'),**kw)
 def log_message(self,*a):pass
 def respond(self,status,data,mime='application/json'):
  b=json.dumps(data,ensure_ascii=False).encode() if mime=='application/json' else data.encode();self.send_response(status);self.send_header('Content-Type',mime+'; charset=utf-8');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def do_GET(self):
  p=urlparse(self.path)
  if p.path=='/':return self.respond(200,html(parse_qs(p.query).get('sigma',['0'])[0]=='1'),'text/html')
  if p.path in ['/static/js/app.js','/static/js/app_sigma.js']:
   t=(ROOT/'api_gateway'/p.path.lstrip('/')).read_text();t=t[:t.index('/* ── Точка входа')]+'''const app = new ChatApp(); export default app;''';return self.respond(200,t,'text/javascript')
  if p.path.startswith('/api/'):
   status,data=run(api('GET',self.path));return self.respond(status,data)
  return super().do_GET()
 def do_POST(self):
  try:
   body=json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))) or b'{}');status,data=run(api('POST',self.path,body));self.respond(status,data)
  except Exception as e:self.respond(500,{'detail':str(e)})
def main():
 run(prepare());server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{server.server_port}';results=[]
 try:
  with sync_playwright() as pw:
   browser=pw.chromium.launch(args=['--no-sandbox'])
   for sigma in [False,True]:
    for theme in ['light','dark']:
     for width in [1280,390]:
      print('START',sigma,theme,width,flush=True)
      video_opts={'record_video_dir':str(OUT/'video'),'record_video_size':{'width':1280,'height':900}} if not sigma and theme=='dark' and width==1280 else {}
      p=browser.new_page(viewport={'width':width,'height':900},device_scale_factor=1,**video_opts);p.set_default_timeout(12000)
      errors=[];p.on('pageerror',lambda e:errors.append(str(e)));p.route('https://**/*',lambda r:r.abort())
      p.add_init_script(f"localStorage.setItem('theme','{theme}');document.addEventListener('DOMContentLoaded',()=>document.documentElement.dataset.theme='{theme}');")
      p.goto(f'{base}/?sigma={int(sigma)}');p.wait_for_function('window.__miniReady===true')
      row=lambda i:p.locator(f'.chat-item--c[data-chat-id="{IDS[i]}"]')
      def action(i,label):
       row(i).hover();row(i).locator('.chat-item-menu-btn').click();p.locator('.chat-item-dropdown-action').filter(has_text=label).click()
      p.wait_for_function("document.querySelectorAll('.chat-item--c .bb-svg').length===8")
      assert p.locator('.profile-av.bb-avatar').count()==0
      assert row(0).locator('.chat-av').get_attribute('data-bb-state')=='awake'
      assert row(1).locator('.chat-av').get_attribute('data-bb-state')=='sleeping'
      initial=run(DB.get_chat_mini_agent(IDS[1],7));assert row(1).locator('.mini-agent-name').inner_text()==initial['mini_agent_name']
      p.mouse.move(width-2,898)
      # The selected active row must also be keyboard-reachable without hover.
      for i in [0,1]:
       button=row(i).locator('.chat-item-menu-btn');button.focus()
       assert button.evaluate('e=>document.activeElement===e && getComputedStyle(e).display!=="none" && getComputedStyle(e).opacity==="1"')
       button.press('Enter');assert p.locator('.chat-item-dropdown').count()==1;p.keyboard.press('Escape')
       assert button.evaluate('e=>document.activeElement===e')
      row(1).locator('.chat-item-menu-btn').press('Enter')
      assert p.locator('.chat-item-dropdown-action').filter(has_text='Переименовать агента').count()==1
      p.locator('.chat-item-dropdown').evaluate('async e=>{await Promise.all(e.getAnimations().map(a=>a.finished))}')
      menu_style=p.locator('.chat-item-dropdown').evaluate('e=>{const s=getComputedStyle(e);return {background:s.backgroundColor,opacity:s.opacity}}')
      assert menu_style['opacity']=='1',menu_style
      assert menu_style['background'] not in ['transparent','rgba(0, 0, 0, 0)'],menu_style
      p.screenshot(path=str(OUT/f'{"sigma" if sigma else "main"}_{theme}_{width}_menu.png'));p.keyboard.press('Escape')
      action(1,'Переименовать чат');assert p.locator('.sidebar-rename-overlay').count()==0
      title='Архитектура мини-агентов'
      p.get_by_label('Название чата',exact=True).fill(title)
      input_style=p.get_by_label('Название чата',exact=True).evaluate('e=>{const s=getComputedStyle(e);return {background:s.backgroundColor,color:s.color,surface:getComputedStyle(document.documentElement).getPropertyValue("--surface").trim()}}')
      assert input_style['background']==('rgb(20, 20, 20)' if theme=='dark' else 'rgb(255, 255, 255)'),input_style
      p.screenshot(path=str(OUT/f'{"sigma" if sigma else "main"}_{theme}_{width}_rename.png'));p.get_by_label('Название чата',exact=True).press('Enter');p.wait_for_function('!app._miniEdit')
      assert row(1).locator('.chat-line--title').inner_text()==title
      # Opening the other field in the same row must not transplant an old draft.
      action(1,'Переименовать агента');p.get_by_label('Имя мини-агента',exact=True).fill('UnsavedDraft')
      action(1,'Переименовать чат');assert p.get_by_label('Название чата',exact=True).input_value()==title
      action(1,'Переименовать агента');assert p.get_by_label('Имя мини-агента',exact=True).input_value()==initial['mini_agent_name']
      p.get_by_label('Имя мини-агента',exact=True).press('Escape')
      action(1,'Переименовать агента');p.get_by_label('Имя мини-агента',exact=True).fill('Two Words');p.get_by_label('Имя мини-агента',exact=True).press('Enter')
      assert row(1).locator('.chat-inline-error').inner_text();assert run(DB.get_chat_mini_agent(IDS[1],7))==initial
      p.get_by_label('Имя мини-агента',exact=True).press('Escape')
      action(1,'Переименовать агента');newname='ExaXii'
      p.get_by_label('Имя мини-агента',exact=True).fill(newname);p.evaluate('app.renderChats(app.chats)');assert p.get_by_label('Имя мини-агента',exact=True).input_value()==newname
      p.get_by_label('Имя мини-агента',exact=True).press('Enter');p.wait_for_function('!app._miniEdit');assert run(DB.get_chat_mini_agent(IDS[1],7))['mini_agent_name']==newname
      action(1,'Переименовать агента');p.get_by_label('Имя мини-агента',exact=True).fill('RetryXii')
      p.route('**/api/chats/*/mini-agent',lambda r:r.fulfill(status=503,content_type='application/json',body='{}'))
      p.get_by_label('Имя мини-агента',exact=True).press('Enter');p.wait_for_function('app._miniEdit && !app._miniEdit.busy && !!app._miniEdit.error')
      assert p.get_by_label('Имя мини-агента',exact=True).evaluate('e=>document.activeElement===e')
      p.unroute('**/api/chats/*/mini-agent');p.get_by_label('Имя мини-агента',exact=True).press('Escape')
      action(1,'Изменить форму');strip=row(1).locator('.mini-agent-strip');assert strip.evaluate('e=>e.scrollWidth>e.clientWidth')
      assert strip.locator('[data-bb-sleep]').evaluate_all('es=>es.length===8 && es.every(e=>e.getAttribute("opacity")==="0")')
      strip.locator('[data-variant="teal"]').focus();p.keyboard.press('Home');p.keyboard.press('End');p.keyboard.press('Enter');p.wait_for_function('app._miniPicker && !app._miniPicker.busy')
      p.wait_for_function(f'BlobBots.get(document.querySelector(\'.chat-item--c[data-chat-id="{IDS[1]}"] .chat-av\')).variant==="teal"')
      assert run(DB.get_chat_mini_agent(IDS[1],7))['mini_agent_type']=='teal'
      assert strip.locator('[data-variant="teal"]').get_attribute('aria-selected')=='true'
      assert strip.locator('[data-variant="teal"]').evaluate('e=>document.activeElement===e')
      assert run(DB.get_chat_mini_agent(IDS[1],7))['mini_agent_name']==newname
      p.screenshot(path=str(OUT/f'{"sigma" if sigma else "main"}_{theme}_{width}_picker.png'))
      mb=row(1).locator('.chat-item-menu-btn').bounding_box();rb=row(1).bounding_box();assert mb['y']<rb['y']+50,(mb,rb)
      p.get_by_label('Закрыть выбор формы',exact=True).click()
      # A list rerender while a failed shape save is in flight must retain focus for retry.
      action(1,'Изменить форму')
      p.evaluate('''() => {
        window._shapeFetch=window.fetch;window._shapeResolve=null;
        window.fetch=(url,options)=>String(url).endsWith('/mini-agent')?new Promise(resolve=>window._shapeResolve=resolve):window._shapeFetch(url,options);
      }''')
      row(1).locator('.mini-agent-option[data-variant="pink"]').focus();p.keyboard.press('Enter')
      p.wait_for_function('window._shapeResolve!==null');p.evaluate('app.renderChats(app.chats)')
      p.evaluate('''()=>{window._shapeResolve(new Response('{}',{status:503}));window.fetch=window._shapeFetch;}''')
      p.wait_for_function('app._miniPicker && !app._miniPicker.busy && !!app._miniPicker.error')
      assert row(1).locator('.mini-agent-option[data-variant="pink"]').evaluate('e=>document.activeElement===e')
      p.get_by_label('Закрыть выбор формы',exact=True).click()
      p.evaluate(f"app._markChatRunning('{IDS[2]}',true)");p.wait_for_function(f"document.querySelector('.chat-item--c[data-chat-id=\"{IDS[2]}\"] .chat-av').dataset.bbState==='working'")
      contrast = row(2).locator('.mini-agent-working').evaluate("""el => {
        const rgba = text => (text.match(/[\d.]+/g)||[]).map(Number);
        let chain=[],n=el;
        while(n){chain.push(rgba(getComputedStyle(n).backgroundColor));n=n.parentElement;}
        let bg=[255,255,255];
        for(const c of chain.reverse()){const a=c.length===4?c[3]:1;if(c.length>=3)bg=bg.map((v,i)=>c[i]*a+v*(1-a));}
        const fg=rgba(getComputedStyle(el).color);
        const luminance=c=>c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:Math.pow((v+.055)/1.055,2.4)}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
        const a=luminance(fg),b=luminance(bg);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
      }""")
      assert contrast >= 4.5,contrast
      label=row(2).locator('.mini-agent-run-verb')
      assert label.evaluate('e=>e.scrollWidth<=e.clientWidth')
      saved_name=run(DB.get_chat_mini_agent(IDS[2],7))['mini_agent_name']
      assert row(2).locator('.mini-agent-run-name').inner_text()==saved_name
      assert row(2).locator('.mini-agent-run-verb').inner_text()=='работает'
      assert row(2).locator('.chat-line--preview .ra-dots i').count()==3
      assert row(2).locator('.chat-line--preview svg').count()==0
      # bbState is a TARGET: the spring may still be gray/asleep on that frame.
      # Accept rendered working pose only after actual native RAF has woken it up.
      def rendered_state(i,state):
       p.wait_for_function("""({id,state}) => {
        const e=document.querySelector(`.chat-item--c[data-chat-id="${id}"] .chat-av`),c=e&&BlobBots.get(e);
        if(!c||c.state!==state)return false;
        const m=c.snapshot(),sleep=+e.querySelector('[data-bb-sleep]').getAttribute('opacity'),open=+e.querySelector('[data-bb-open]').getAttribute('opacity');
        return state==='working'?m.awake>.995&&m.work>.995&&sleep<.005&&open>.995&&getComputedStyle(e).color!=='rgb(151, 151, 151)':
         state==='awake'?m.awake>.995&&m.work<.005&&sleep<.005:
         m.awake<.005&&m.work<.005&&open<.005&&getComputedStyle(e).color==='rgb(151, 151, 151)';
       }""",arg={'id':IDS[i],'state':state})
      def native_samples(i,n=18):
       return row(i).locator('.chat-av').evaluate("""async (e,n) => {
        const samples=[];
        for(let i=0;i<n;i++){
         await new Promise(resolve=>setTimeout(resolve,40));
         const m=BlobBots.get(e).snapshot();
         samples.push({time:m.time,awake:m.awake,work:m.work,color:getComputedStyle(e).color,
          body:e.querySelector('[data-bb-body]').getAttribute('transform'),
          eyes:[...e.querySelectorAll('[data-bb-eye]')].map(e=>e.getAttribute('transform')).join('|'),
          extras:[...e.querySelectorAll('[data-bb-extra]')].map(e=>e.getAttribute('transform')).join('|'),
          signals:e.querySelector('[data-bb-signals]').innerHTML});
        }return samples;
       }""",n)
      rendered_state(2,'working');motion=native_samples(2)
      assert motion[-1]['time']-motion[0]['time']>.4,motion
      for key in ['body','eyes','extras','signals']:
       assert len({v[key] for v in motion})>3,(key,motion)
      p.screenshot(path=str(OUT/f'{"sigma" if sigma else "main"}_{theme}_{width}_working.png'))
      # Full list replacement must preserve pose, not restore a gray sleeping visual.
      p.evaluate('app.renderChats(app.chats)');rendered_state(2,'working')
      again=native_samples(2,8);assert again[-1]['time']>again[0]['time']+.15
      # Accessibility preference is static but must remain colored and awake.
      p.emulate_media(reduced_motion='reduce');rendered_state(2,'working')
      assert not p.evaluate('BlobBots.stats().ticking')
      p.emulate_media(reduced_motion='no-preference');rendered_state(2,'working')

      # Rename while busy must immediately repaint the label; no stale cached name.
      action(2,'Переименовать агента');p.get_by_label('Имя мини-агента',exact=True).fill('WorkingNova');p.get_by_label('Имя мини-агента',exact=True).press('Enter');p.wait_for_function('!app._miniEdit')
      assert row(2).locator('.mini-agent-run-name').inner_text()=='WorkingNova'
      assert row(2).locator('.mini-agent-run-verb').inner_text()=='работает'
      assert row(2).locator('.chat-line--preview .ra-dots i').count()==3
      p.evaluate(f"app.openChat('{IDS[2]}')");p.evaluate(f"app.openChat('{IDS[1]}')");assert row(2).locator('.chat-av').get_attribute('data-bb-state')=='working'
      p.evaluate(f"app._markChatRunning('{IDS[2]}',false)");p.wait_for_function(f"document.querySelector('.chat-item--c[data-chat-id=\"{IDS[2]}\"] .chat-av').dataset.bbState==='sleeping'")
      if theme=='light' and width==1280:
       # A completed mutation must win over a list snapshot that started earlier.
       stale=run(DB.get_user_chats_page('owner'));newrace='RaceSigmaXii' if sigma else 'RaceMainXii'
       p.evaluate('''() => {
         window._originalFetch=window.fetch;
         window._staleWait=null;window._staleFetchStarted=false;
         window.fetch=(url,options)=>{
           if(String(url).startsWith('/api/chats/page')&&!window._staleFetchStarted){window._staleFetchStarted=true;return new Promise(resolve=>window._staleWait=resolve);}
           return window._originalFetch(url,options);
         };
         window._staleLoad=app.loadChats();
       }''')
       p.wait_for_function('window._staleWait!==null')
       action(1,'Переименовать агента');p.get_by_label('Имя мини-агента',exact=True).fill(newrace);p.get_by_label('Имя мини-агента',exact=True).press('Enter');p.wait_for_function('!app._miniEdit')
       p.evaluate('(data)=>window._staleWait(new Response(JSON.stringify(data),{status:200}))',stale)
       p.evaluate('async()=>{await window._staleLoad;window.fetch=window._originalFetch;}')
       assert row(1).locator('.mini-agent-name').inner_text()==newrace
       newname=newrace
       # No animation preference still renders a static state and usable selector.
       p.emulate_media(reduced_motion='reduce');p.wait_for_timeout(80)
       assert p.evaluate('BlobBots.stats().reducedMotion')
       assert not p.evaluate('BlobBots.stats().ticking')
       p.emulate_media(reduced_motion='no-preference')
      p.reload();p.wait_for_function('window.__miniReady===true');p.wait_for_function("document.querySelectorAll('.chat-item--c .bb-svg').length===8")
      assert row(1).locator('.mini-agent-name').inner_text()==newname;assert row(1).locator('.chat-av').get_attribute('data-mini-agent-type')=='teal';assert row(1).locator('.chat-line--title').inner_text()==title
      p.wait_for_timeout(250);p.screenshot(path=str(OUT/f'{"sigma" if sigma else "main"}_{theme}_{width}.png'))
      geom=p.evaluate('''()=>({pageWidth:innerWidth,scrollWidth:document.documentElement.scrollWidth,rows:[...document.querySelectorAll('.chat-item--c')].map(e=>{const r=e.getBoundingClientRect();return {width:r.width,scroll:e.scrollWidth,height:r.height}})})''')
      assert geom['scrollWidth']<=width+1,geom;assert all(r['scroll']<=r['width']+2 for r in geom['rows']),geom;assert not errors,errors
      created=p.evaluate('async()=>{const id=await app.createNewChat();return app.chats.find(c=>c.id===id);}')
      canonical=run(DB.get_chat_mini_agent(created['id'],7))
      assert created['mini_agent_type']==canonical['mini_agent_type'] and created['mini_agent_name']==canonical['mini_agent_name']
      assert p.locator(f'.chat-item--c[data-chat-id="{created["id"]}"] .mini-agent-name').inner_text()==canonical['mini_agent_name']
      p.reload();p.wait_for_function('window.__miniReady===true')
      assert p.locator(f'.chat-item--c[data-chat-id="{created["id"]}"] .mini-agent-name').inner_text()==canonical['mini_agent_name']
      run(DB.mark_chat_deleted(created['id'],7))
      # Earlier picker scenarios changed a form; restore one of each on the real DB.
      for i,kind in enumerate(['mint','purple','pink','blue','green','peach','yellow','teal']):
       run(DB.update_chat_mini_agent(IDS[i],7,kind,None))
      p.evaluate('app.loadChats()')
      p.wait_for_function("document.querySelectorAll('.chat-item--c .chat-av.bb-avatar').length===8")
      assert len(set(p.locator('.chat-item--c .chat-av.bb-avatar').evaluate_all('es=>es.map(e=>BlobBots.get(e).variant)')))==8
      # All eight forms visibly work even in background; no DOM-only pass.
      for i in range(8):p.evaluate('(id)=>app._markChatRunning(id,true)',IDS[i])
      for i in range(8):rendered_state(i,'working')
      all_motion=[]
      for i in range(8):
       samples=native_samples(i,5);assert samples[-1]['time']>samples[0]['time']+.07
       assert len({v['body'] for v in samples})>1
       all_motion.append({'chat':IDS[i],'samples':samples})
      p.mouse.move(width-2,898)
      p.screenshot(path=str(OUT/f'{"sigma" if sigma else "main"}_{theme}_{width}_all_working.png'))
      if video_opts:
       # Last 6s of the native browser recording show real, unpaused work.
       p.wait_for_timeout(6000)
      for i in range(8):p.evaluate('(id)=>app._markChatRunning(id,false)',IDS[i])
      for i in range(8):rendered_state(i,'awake' if p.evaluate('app.currentChat')==IDS[i] else 'sleeping')
      assert not errors,errors
      results.append({'motion':motion,'all_forms':all_motion,'sigma':sigma,'theme':theme,'width':width,'checks':['8SVG','profile intact','inline title','agent validation','draft rerender','failed save focus','keyboard picker','DB partial update','rendered color + eyes + no sleep','native RAF body/eyes/details/signals','rerender animation continuity','reduced motion awake','all 8 forms native work','background working','named dots-only status + busy rename','F5 persistence','geometry','active keyboard menu','no cross-field draft','picker in-flight rerender focus','canonical new chat + F5'],'page_errors':errors});print('PASS',sigma,theme,width,flush=True);p.close()
   browser.close()
  (OUT/'browser-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2));print(f'{len(results)} real-template browser groups PASS; gateway -> chats_service -> PostgreSQL persistence PASS')
 finally:
  server.shutdown()
  async def cleanup():
   await PROXY.aclose();await UPSTREAM.aclose();await POOL.close();await ADMIN.execute(f'DROP SCHEMA "{SCHEMA}" CASCADE');await ADMIN.close()
  run(cleanup())
if __name__=='__main__':main()
