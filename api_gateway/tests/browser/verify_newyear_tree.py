#!/usr/bin/env python3
"""Grounded New Year room regression on the real chat template/static files.

Only API responses are explicit synthetic fixtures; no backend is contacted.
Run from anywhere: NY_TREE_OUTPUT=/path python verify_newyear_tree.py
"""
import functools
import http.server
import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlparse

import jinja2
from playwright.sync_api import sync_playwright

MS=Path(__file__).resolve().parents[2]
OUT=Path(os.environ.get('NY_TREE_OUTPUT','/tmp/ny-botanical-regression'))
OUT.mkdir(parents=True,exist_ok=True)
user={'username':'pisoldatkin','display_name':'Павел Солдаткин','initials':'ПС','av_tone':3,'user_id':56,'is_admin':True}
chat={'id':'1001','last_message':'','timestamp':'2026-12-20T10:00:00','is_deleted':False,'is_favorite':False,
      'renamed_title':'Новогоднее оформление','auto_title':None,'mini_agent_type':'mint','mini_agent_name':'HelixOne','running':False}
html=jinja2.Environment(loader=jinja2.FileSystemLoader(str(MS/'templates'))).get_template('chat.html').render(user=user,is_sigma=False,app_version='1.0.9')
html=re.sub(r'<script[^>]*unpkg[^>]*></script>','',html)
html=html.replace('</head>',"<script>let t=new URLSearchParams(location.search).get('theme');localStorage.setItem('theme',t);document.documentElement.dataset.theme=t;</script></head>")

class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        if self.path.startswith('/__tree_test.html'):
            data=html.encode()
            self.send_response(200);self.send_header('Content-type','text/html; charset=utf-8');self.send_header('Content-length',str(len(data)));self.end_headers();self.wfile.write(data)
        else:super().do_GET()

def api(route):
    p=urlparse(route.request.url).path
    if route.request.headers.get('accept') == 'text/event-stream':
        route.fulfill(status=200,content_type='text/event-stream',body=': fixture stream\n\n')
        return
    data={}
    if p=='/api/auth/me':data=user
    elif p=='/api/chats/page':data={'chats':[chat],'total':1,'next_cursor':None}
    elif p=='/api/chats/total':data={'total':1}
    elif p=='/api/chats/running':data={'running':[]}
    elif p.endswith('/messages'):data={'messages':[],'has_more':False,'total':0}
    elif p.endswith('/memory/stats'):
        data={'journal':{'active':0,'total_chars':0},'summary':{'text':'','covered':0,'total_messages':0},'context':{'tokens':None,'max_tokens':150000}}
    elif p.endswith('/run_status'):data={'running':False,'loop_active':False}
    elif p.endswith('/workspaces/live'):data={'workspaces':[]}
    elif p.endswith('/events'):data={'events':[]}
    elif p.endswith('/flow'):data={'nodes':[],'edges':[]}
    elif p.startswith('/api/presence'):data={'online':[],'count':0}
    elif p=='/api/models':data={'models':[]}
    route.fulfill(status=200,content_type='application/json',body=json.dumps(data,ensure_ascii=False))

PROBE='''() => {
 const t=document.querySelector('.ny-chat-tree'),img=t?.querySelector('.ny-tree-art'),lit=t?.querySelector('.ny-tree-lights');
 const fire=document.querySelector('.ny-chat-window'),fi=fire?.querySelector('img');
 const rug=document.querySelector('.ny-chat-room:not([hidden]) .ny-room-rug');
 const rect=e=>e?e.getBoundingClientRect().toJSON():null;
 const visible=!!t&&!t.hidden&&t.getBoundingClientRect().width>0;
 const fv=!!fire&&!fire.hidden&&fire.getBoundingClientRect().width>0;
 return {room:(()=>{const s=document.querySelector('.ny-chat-room:not([hidden]) svg');if(!s)return null;
   const band=k=>{const p=s.querySelector('.ny-plinth[data-wall='+k+']');return p?p.getAttribute('points').trim().split(' ').map(q=>q.split(',').map(Number)):null;};
   const sc=s.querySelector('.ny-room-sconce'),bg=s.parentElement;
   return {left:band('left'),back:band('back'),sconce:sc?rect(sc):null,
    chair:rect(s.querySelector('.ny-room-chair')),shelf:rect(s.querySelector('.ny-room-shelf')),
    lampScale:Number(sc?.dataset.scale),chairAnchor:s.querySelector('.ny-room-chair')?.dataset.anchor?.split(',').map(Number),
    shelfSlope:s.querySelector('.ny-room-shelf')?.transform.baseVal.consolidate()?.matrix.b,
    pointer:getComputedStyle(bg).pointerEvents,z:getComputedStyle(bg).zIndex,hidden:bg.getAttribute('aria-hidden')};})(),
  rug:rug?rect(rug):null,rugVisible:!!rug,oldRug:document.querySelectorAll('.ny-chat-rug,.ny-rug-art').length,
  rugMatrix:rug?(()=>{const m=rug.transform.baseVal.consolidate().matrix;return [m.a,m.b,m.c,m.d,m.e,m.f];})():null,
  roomOn:!!document.querySelector('#view-agent .chat-main-inner.chat-active.ny-room-on'),
  roomOnCount:document.querySelectorAll('.ny-room-on').length,
  cloud:(()=>{const m=[...document.querySelectorAll('#view-agent .agent-message')].find(e=>e.textContent.trim());
    if(!m)return null;const c=getComputedStyle(m);return {radius:c.borderRadius,bg:c.backgroundColor,width:m.getBoundingClientRect().width};})(),
  windowImage:fi?rect(fi):null,window:fv?rect(fire):null,windowVisible:fv,windowLoaded:!!fi&&fi.complete&&fi.naturalWidth===340,
  windowParent:fire?.parentElement.className,windowSrc:fi?.src,
  windowPointer:fire?getComputedStyle(fire).pointerEvents:null,windowZ:fire?getComputedStyle(fire).zIndex:null,
  windowImageNodes:fire?.childElementCount||0,windowSky:!!fire?.querySelector(':scope>svg.ny-window-sky')&&!!fire.querySelector('.ny-window-sky .nyws-sun')&&!!fire.querySelector('.ny-window-sky .nyws-moon-lit'),windowSlot:fire?.querySelector('.ny-window-sky')?.dataset.slot||null,windowHidden:fire?.getAttribute('aria-hidden'),windowAlt:fi?.alt,
  inputSnow:document.querySelectorAll('.ny-cap[data-cap="input"]').length,
  visible,tree:visible?rect(t):null,image:img?.src,loaded:img?.complete&&img?.naturalWidth===300,lights:lit?.src,litLoaded:lit?.complete&&lit?.naturalWidth===300,litBox:lit?rect(lit):null,
  imageNodes:t?.childElementCount||0,pointer:t?getComputedStyle(t).pointerEvents:null,
  position:t?getComputedStyle(t).position:null,z:t?getComputedStyle(t).zIndex:null,
  host:rect(document.querySelector('#view-agent .chat-main-inner.chat-active')),
  parent:t?.parentElement.className,
  clip:t?getComputedStyle(t).clipPath:null,
  snow:[...document.querySelectorAll('.ny-cap:not([hidden])')].map(e=>{
    const p=e.querySelector('path'),b=p.getBBox(),m=p.getScreenCTM();
    const a=new DOMPoint(b.x,b.y).matrixTransform(m),z=new DOMPoint(b.x+b.width,b.y+b.height).matrixTransform(m);
    const d=p.getAttribute('d'),ends=[];for(const patch of d.matchAll(/M([\d.-]+) ([\d.-]+)([^Z]+)Z/g)){
      const numbers=patch[3].match(/-?[\d.]+/g).map(Number);
      ends.push({x:Number(patch[1])+m.e,y:Number(patch[2])+m.f});
      const half=numbers.length/2;
      ends.push({x:numbers[half-2]+m.e,y:numbers[half-1]+m.f});
    }
    return {paths:e.querySelectorAll('path').length,gradients:e.querySelectorAll('linearGradient').length,
      strokes:[...e.querySelectorAll('path')].map(p=>getComputedStyle(p).stroke),
      fill:getComputedStyle(p).fill,paint:{left:a.x,top:a.y,right:z.x,bottom:z.y},
      patches:(d.match(/M/g)||[]).length,ends,rect:rect(e),key:e.dataset.cap};}),
  input:rect(document.querySelector('#view-agent .chat-input-box')),
  chat:rect(document.querySelector('#view-agent .chat-messages:not(.gc-messages)')),
  overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth,
  // a closed phone drawer keeps its caps layer (visibility:hidden, shifted out with it)
  caps:[...document.querySelectorAll('.ny-cap:not([hidden])')].filter(e=>getComputedStyle(e).visibility!=='hidden'&&e.getBoundingClientRect().right>0).length,
  banner:document.querySelectorAll('.ny-header-banner').length,
  cursor:document.querySelectorAll('.christmas-cursor').length};
}'''
server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(H,directory=str(MS)))
threading.Thread(target=server.serve_forever,daemon=True).start()
base=f'http://127.0.0.1:{server.server_port}'
results={};checks=0

def require(condition,detail):
    global checks
    checks+=1
    assert condition,detail

def sample(page):return page.evaluate(PROBE)
def settle(page,ms=120):page.wait_for_timeout(ms)
def assert_placement(g,label):
    require(g['visible'],(label,'tree missing',g))
    # Two images: the static illustration and the small animated lights overlay.
    require(g['loaded'] and g['litLoaded'] and g['imageNodes']==2,(label,'image unloaded or heavy DOM',g))
    require(g['image'].split('#')[-1]==g['lights'].split('#')[-1],(label,'lights theme differs from tree',g))
    lb,tb=g['litBox'],g['tree']
    require(all(abs(lb[k]-tb[k])<.6 for k in ('left','top','width','height')),(label,'lights overlay misaligned',lb,tb))
    require(g['pointer']=='none' and g['position']=='absolute' and g['z']=='-1',(label,g))
    require(g['overflow']==0,(label,'overflow',g))
    r=g['tree']
    require(r['left']>=-0.1 and abs(r['right']-g['host']['right'])<.1,(label,'right crop',g))
    require(abs(r['bottom']-g['host']['bottom'])<.1,(label,'tree not grounded',g))
    require(r['top']>=110 and r['height']>=300,(label,'tree size/top',g))
    require('ny-tree-host' in g['parent'],(label,'wrong tree host',g))
    for cap in g['snow']:
        require(cap['paths']==1 and cap['gradients']==0 and cap['strokes']==['none'],(label,'snow bands',cap))
        rgb=[int(v) for v in re.findall(r'\d+',cap['fill'])][:3]
        require(min(rgb)>=240 and max(rgb)-min(rgb)<=4,(label,'blue snow',cap))
    require(g['caps']==(0 if int(label.split('_')[0])<=768 else 2) and g['banner']==1 and g['cursor']==0,(label,'other décor regression',g))
    require(g['inputSnow']==0,(label,'snow remains on indoor composer',g))
    expected_window=int(label.split('_')[0])>=1280
    require(g['windowVisible']==expected_window,(label,'window responsive visibility',g))
    require(g['rugVisible']==expected_window and g['oldRug']==0,(label,'rug responsive visibility / old rug layer',g))
    require(g['roomOn']==expected_window and g['roomOnCount']==(1 if expected_window else 0),(label,'message-cloud marker',g))
    if g['cloud']:
        # Agent replies get the cloud only while the room is painted behind them.
        if expected_window:
            require(g['cloud']['radius']=='20px 20px 20px 4px' and g['cloud']['bg']!='rgba(0, 0, 0, 0)',(label,'agent cloud missing',g['cloud']))
        else:
            require(g['cloud']['radius'] in ('0px',) and g['cloud']['bg']=='rgba(0, 0, 0, 0)',(label,'agent cloud without room',g['cloud']))
    if expected_window:
        m=g['rugMatrix'];mat=g['rug']
        # One floor plane: u along the far wall, v along the left-wall floor line.
        require(abs(m[0]-1)<1e-6 and .05<=m[1]<=.06 and abs(m[2]+1)<1e-6 and abs(m[3]-.245)<1e-6,(label,'rug not in floor plane',m))
        require(mat['left']<=g['host']['left'] and mat['right']>=g['host']['right'] and mat['bottom']>=g['host']['bottom'],(label,'rug does not cover the floor',mat))
        w=g['window']
        # street view (inline svg) under the frame image
        require(g['windowLoaded'] and g['windowImageNodes']==2 and g['windowSky'] and g['windowSlot'],(label,'window image or street view not loaded',g))
        require(g['windowPointer']=='none' and g['windowZ']=='-1' and g['windowHidden']=='true' and g['windowAlt']=='',(label,'window not decorative',g))
        require('ny-tree-host' in g['windowParent'],(label,'window outside room',g))
        require(abs(w['left']-g['host']['left']-14)<.1,(label,'window not beside sidebar',g))
        require(w['top']>=g['host']['top']+90 and w['bottom']<g['input']['top']-12,(label,'window overlaps header/composer',g))
        require(250<=w['width']<=320 and abs(w['height']-w['width']*460/340)<.1,(label,'window aspect/size',g))
        require(abs(g['windowImage']['bottom']-w['bottom'])<.1 and abs(g['windowImage']['top']-w['top'])<.1,(label,'window stretched/clipped',g))
        require('/newyear-window.svg?' in g['windowSrc'],(label,'old hearth image',g))
        room=g['room']
        require(room and room['pointer']=='none' and room['z']=='-3' and room['hidden']=='true',(label,'room backdrop missing or interactive',room))
        L,B=room['left'],room['back']
        require(L and B and len(L)==4 and len(B)==4,(label,'baseboard geometry missing',room))
        # Keep the accepted left-wall/window projection; the far wall now falls
        # gently to the right, sharpening the visible angle at the corner.
        rise=(L[3][1]-L[2][1])/(L[2][0]-L[3][0])
        require(L[3][1]>L[2][1] and abs(rise-.245)<.002,(label,'left baseboard not parallel to the sill',L,rise))
        require(abs((L[0][1]-L[1][1])-(L[3][1]-L[2][1]))<.15,(label,'left baseboard band uneven',L))
        back_slope=(B[2][1]-B[3][1])/(B[2][0]-B[3][0])
        require(.05<=back_slope<=.06,(label,'far baseboard tilt',B,back_slope))
        require(abs((B[1][1]-B[0][1])/(B[1][0]-B[0][0])-back_slope)<.001,(label,'far baseboard band uneven',B))
        require(abs(L[2][0]-B[3][0])<.01 and abs(L[2][1]-B[3][1])<.01 and abs(L[1][1]-B[0][1])<.01,(label,'baseboards do not meet in the corner',L,B))
        require(0<L[3][1]-L[0][1]<=6 and 0<B[3][1]-B[0][1]<=6,(label,'baseboard too wide',L,B))
        # Leave real wall space after the window, with the same floor line
        # extended into depth, rather than shifting the window/floor down.
        gap=L[2][0]-(w['right']-g['host']['left'])
        require(110<=gap<=161,(label,'corner too close to window',gap,L,w))
        anchor_x=round(14+w['width']+6)
        anchor_y=round(w['top']-g['host']['top']+w['height']-2)
        require(abs(L[3][1]-(anchor_y+anchor_x*.245))<.2,(label,'moving corner displaced floor under window',L))
        require(abs(L[2][0]-B[0][0])<.01,(label,'corner and back wall not aligned',L,B))
        sc=room['sconce'];ch=room['chair'];ax,ay=room['chairAnchor']
        far=lambda x:B[3][1]+(x-B[3][0])*back_slope
        # Back-left foot exactly on the far floor line: back pressed to the wall.
        require(abs(ay-far(ax))<.2 and ax>L[2][0]+40,(label,'chair not against far wall',ax,ay,far(ax)))
        cs=ch['width']/369
        require(abs(ch['height']-340*cs)<.2 and abs(ch['left']-g['host']['left']-(ax-117*cs))<.2 and abs(ch['top']-g['host']['top']-(ay-288*cs))<.2,(label,'chair anchor/aspect',ch,ax,ay))
        # The chair now stands beside the composer near the fir; check its visible ink
        # (x 39.5..353, y 17.5..322.5 of the 369x340 asset) against the composer box.
        ink=(ch['left']+39.5*cs,ch['left']+353*cs,ch['top']+17.5*cs,ch['top']+322.5*cs); ib=g['input']
        require(not(ink[1]>ib['left']-8 and ink[0]<ib['right']+8 and ink[3]>ib['top']-8),(label,'chair under composer',ink,ib))
        require(m[5]>far(m[4])+4 and m[4]>L[2][0],(label,'rug origin not on the floor',m))
        back_top=ay-268*cs
        require(sc and sc['left']>=ch['right']-2 and sc['right']<g['host']['right']-60,(label,'reading sconce overlaps chair or fir edge',sc,ch))
        require(abs((sc['top']+sc['bottom'])/2-g['host']['top']-back_top)<50*cs,(label,'sconce not at seated head height',sc,back_top))
        require(1.25<=room['lampScale']<=1.7,(label,'sconce scale',room['lampScale']))
        sh=room['shelf']
        require(sh and sh['top']>=g['host']['top']+121.5 and sh['bottom']<g['host']['top']+back_top-30*cs,(label,'shelf height/clearance',sh,back_top))
        require(room['shelfSlope'] is not None and .04<room['shelfSlope']<.07,(label,'shelf projection',room))

try:
    with sync_playwright() as pw:
        br=pw.chromium.launch(args=['--no-sandbox'])
        for width in (320,390,768,1280,1920):
            for theme in ('light','dark'):
                label=f'{width}_{theme}'
                ctx=br.new_context(viewport={'width':width,'height':844},color_scheme=theme,device_scale_factor=1)
                # Local fixture socket: no backend and no real failed handshake.
                ctx.route_web_socket('**/ws/**',lambda ws:None)
                page=ctx.new_page();page.set_default_timeout(6000)
                errors=[];console=[]
                page.on('pageerror',lambda e:errors.append(str(e)))
                page.on('console',lambda e:console.append(e.text) if e.type=='error' and '404' not in e.text else None)
                page.route('**/api/**',api)
                page.goto(base+f'/__tree_test.html?theme={theme}',wait_until='domcontentloaded')
                page.wait_for_function("document.querySelector('.chat-item[data-chat-id]')")
                if width<=768:
                    page.locator('#mobile-menu-toggle').click();settle(page,350)
                page.locator('.chat-item[data-chat-id]').first.click()
                if width<=768:
                    page.evaluate("document.querySelector('.sidebar').classList.remove('open');document.querySelector('.sidebar-overlay')?.classList.remove('visible')")
                page.wait_for_function("[...document.querySelectorAll('.ny-tree-art,.ny-tree-lights')].filter(i=>i.complete&&i.naturalWidth===300).length===2")
                settle(page,220)
                if width>=1280:page.wait_for_function("document.querySelector('.ny-window-art')?.complete && document.querySelector('.ny-window-art')?.naturalWidth===340")
                g=sample(page);assert_placement(g,label)
                require(page.locator('.ny-chat-fireplace,.ny-fireplace-art').count()==0,(label,'old fireplace remains'))
                # Pause only animations for deterministic screenshots; reduced-motion is separately exercised.
                page.evaluate("document.getAnimations().forEach(a=>a.pause())")
                page.screenshot(path=str(OUT/f'chat_{label}.png'))
                g['errors']=errors;g['console_errors']=console;results[label]=g
                require(not errors and not console,(label,errors,console))
                # Input remains above background even where the illustration overlaps it.
                field=page.locator('#view-agent .chat-input-box').bounding_box()
                require(page.evaluate('''([x,y])=>!!document.elementFromPoint(x,y)?.closest('.chat-input-box')''',
                    [field['x']+field['width']-12,field['y']+12]),(label,'tree intercepts input'))
                # Snow follows the top edge of its actual target.
                for cap in g['snow']:
                    selector={'input':'#view-agent .chat-input-box','newchat':'#new-chat-btn','profile':'.profile-section'}[cap['key']]
                    target=page.locator(selector).bounding_box()
                    require(abs(cap['rect']['bottom']-target['y']-5)<.1,(label,'snow anchoring',cap,target))
                    limit={'input':9,'newchat':5,'profile':6}[cap['key']]
                    require(1<target['y']-cap['paint']['top']<=limit,(label,'snow too high',cap,target))
                    require(cap['paint']['left']>target['x'] and cap['paint']['right']<target['x']+target['width'],(label,'snow overhang',cap,target))
                    require(cap['patches']==(3 if cap['key']=='input' else 2),(label,'uniform snow ribbon',cap))
                    # No raised needles: every lobe ends on the actual curved
                    # support, lower than the flat top when inside a corner.
                    radii=page.locator(selector).evaluate("e=>[getComputedStyle(e).borderTopLeftRadius,getComputedStyle(e).borderTopRightRadius]")
                    for end in cap['ends']:
                        drop=0
                        for distance,css in [(end['x']-target['x'],radii[0]),(target['x']+target['width']-end['x'],radii[1])]:
                            radius=float(css.removesuffix('px'))
                            if radius>0 and distance<radius:
                                drop=max(drop,radius-(max(0,radius**2-(radius-distance)**2))**.5)
                        require(abs(end['y']-target['y']-drop-.35)<.04,(label,'snow end floats over corner',end,target,radii))
                # Gentle vertical S-curves: 6px amplitude, 12px peak-to-peak.
                if width>768:
                    wave=page.evaluate('''() => {let p=document.querySelector('.ny-edge-fixed .ny-wire');let xs=[];
                      for(let d=0;d<p.getTotalLength();d+=3){let q=p.getPointAtLength(d);if(q.y>150)xs.push(q.x)}
                      return Math.max(...xs)-Math.min(...xs);}''')
                    require(11.9<wave<12.1,(label,'garland too broad or straight',wave))
                    results[label]['garland_peak_to_peak']=wave
                else:
                    require(page.evaluate('''()=>{let e=document.querySelector('.ny-edge-fixed');return !e||e.hidden||getComputedStyle(e).visibility==='hidden'||e.getBoundingClientRect().right<=0;}'''),(label,'garland from closed drawer'))
                # Scroll does not drag the overlay and does not recreate its image.
                page.evaluate("window.__treeImg=document.querySelector('.ny-tree-art');window.__fireImg=document.querySelector('.ny-window-art');window.__roomSvg=document.querySelector('.ny-chat-room svg')")
                page.evaluate("document.querySelector('.chat-messages:not(.gc-messages)').dispatchEvent(new Event('scroll'))")
                settle(page)
                require(page.evaluate("window.__treeImg===document.querySelector('.ny-tree-art')"),(label,'image rebuilt on scroll'))
                require(abs(sample(page)['tree']['y']-g['tree']['y'])<.1,(label,'scroll anchoring'))
                require(page.evaluate("window.__fireImg===document.querySelector('.ny-window-art')"),(label,'window rebuilt on scroll'))
                if width>=1280:require(abs(sample(page)['window']['y']-g['window']['y'])<.1,(label,'window follows message scroll'))
                require(page.evaluate("window.__roomSvg===document.querySelector('.ny-chat-room svg')"),(label,'room rebuilt on scroll'))
                # Runtime theme switches work without refresh and re-use the image.
                opposite='light' if theme=='dark' else 'dark'
                page.evaluate('(theme)=>document.documentElement.dataset.theme=theme',opposite)
                page.wait_for_function("theme=>document.querySelector('.ny-tree-art').src.endsWith('#'+theme)&&document.querySelector('.ny-tree-lights').src.endsWith('#'+theme)",arg=opposite)
                if width>=1280:
                    page.wait_for_function("theme=>document.querySelector('.ny-window-art').src.endsWith('#'+theme)",arg=opposite)
                    require(page.evaluate("window.__fireImg===document.querySelector('.ny-window-art')"),(label,'window replaced on theme'))
                    page.wait_for_function("theme=>document.querySelector('.ny-room-chair')?.getAttribute('href').endsWith('#'+theme)",arg=opposite)
                    require(page.locator('.ny-chat-room').count()==1 and page.locator('.ny-room-rug').count()==1,(label,'room duplicated on theme'))
                require(page.evaluate("window.__treeImg===document.querySelector('.ny-tree-art')"),(label,'image replaced on theme'))
                page.evaluate('(theme)=>document.documentElement.dataset.theme=theme',theme);settle(page)
                # Input auto-resize must NOT lift the tree off the bottom edge.
                page.evaluate("document.querySelector('#view-agent .chat-input-box').style.minHeight='176px'")
                settle(page)
                expanded=sample(page)
                assert_placement(expanded,label+' expanded input')
                require(abs(expanded['tree']['y']-g['tree']['y'])<.1,(label,'tree lifted by input'))
                require(page.evaluate("window.__treeImg===document.querySelector('.ny-tree-art')"),(label,'image rebuilt by input'))
                page.evaluate("document.querySelector('#view-agent .chat-input-box').style.minHeight=''")
                settle(page)
                # Hidden parent, not just a hidden box.
                page.evaluate("document.querySelector('#view-agent').hidden=true")
                settle(page)
                require(not sample(page)['visible'] and not sample(page)['windowVisible'] and not sample(page)['rugVisible'],(label,'hidden view leaked room'))
                page.evaluate("document.querySelector('#view-agent').hidden=false")
                settle(page)
                require(sample(page)['visible'],(label,'view did not restore'))
                # Reduced motion and basic lifecycle.
                page.emulate_media(reduced_motion='reduce')
                settle(page)
                assert_placement(sample(page),label+' reduced motion')
                for i in range(3):
                    page.evaluate('NewYearUI.disable()');settle(page,35)
                    require(page.locator('.ny-chat-tree,.ny-chat-window,.ny-chat-rug,.ny-chat-room,.ny-room-on').count()==0,(label,'disable'))
                    page.evaluate('NewYearUI.enable()');settle(page,50)
                    require(page.locator('.ny-chat-tree').count()==1 and page.locator('.ny-chat-window').count()==(1 if width>=1280 else 0) and page.locator('.ny-room-rug').count()==(1 if width>=1280 else 0) and page.locator('.ny-room-on').count()==(1 if width>=1280 else 0),(label,'duplicate room decorations'))
                page.wait_for_function("document.querySelector('.ny-tree-art')?.complete")
                if width>=1280:page.wait_for_function("document.querySelector('.ny-window-art')?.complete && document.querySelector('.ny-window-art')?.naturalWidth===340")
                # Real project message renderer with explicit test content, not fake server output.
                page.evaluate("window.__catchpmApp.addMessage({id:9001,message:'Проверка оформления: хвоя может быть видна за ответом агента и нижним статусом. '.repeat(24),is_from_bot:true,created_at:'2026-12-22T11:00:00'},true,false)")
                page.evaluate("document.querySelector('#view-agent .chat-messages').scrollTop=1e6")
                settle(page,450)
                populated=sample(page);results[label]['populated']=populated
                assert_placement(populated,label+' populated')
                require(abs(populated['tree']['height']-g['tree']['height'])<.1,(label,'tree shrank with messages'))
                require(populated['clip']=='none',(label,'agent/footer still masked',populated['clip']))
                # Hit-test an opaque clone with the same clip to prove that
                # neither agent replies nor mm-sline subtract from the image.
                cutouts=page.evaluate('''() => {
                  const tree=document.querySelector('.ny-chat-tree'),r=tree.getBoundingClientRect();
                  const clone=tree.cloneNode(false);clone.removeAttribute('aria-hidden');
                  clone.style.cssText=tree.style.cssText+';position:fixed;left:'+r.left+'px;top:'+r.top+'px;right:auto;bottom:auto;z-index:2000;pointer-events:auto;background:red';
                  document.body.appendChild(clone);const checked={agent:0,footer:0},bad=[];
                  const viewport=document.querySelector('#view-agent .chat-messages').getBoundingClientRect();
                  document.querySelectorAll('#view-agent .agent-message,#view-agent .mm-sline').forEach(el=>{
                    const a=el.getBoundingClientRect(),kind=el.classList.contains('mm-sline')?'footer':'agent';
                    const x0=Math.max(r.left,a.left),x1=Math.min(r.right,a.right);
                    const y0=Math.max(r.top,a.top),y1=Math.min(r.bottom,a.bottom,kind==='footer'?r.bottom:viewport.bottom);
                    if(x1>x0&&y1>y0){checked[kind]++;if(document.elementFromPoint((x0+x1)/2,(y0+y1)/2)!==clone)bad.push(kind);}
                  });clone.remove();return {checked,bad};
                }''')
                require(not cutouts['bad'],(label,'agent/footer cutout remains',cutouts))
                # At 1920px the centered message/footer column naturally ends
                # left of the tree, so there is no intersection to hit-test.
                if width<=1280:
                    require(cutouts['checked']['agent']>0,(label,'agent/tree intersection not exercised',cutouts))
                    require(cutouts['checked']['footer']>0,(label,'footer/tree intersection not exercised',cutouts))
                results[label]['unmasked_background']=cutouts
                page.screenshot(path=str(OUT/f'populated_{label}.png'))
                # No overlay steals hit-testing at its painted coordinates.
                if populated['visible']:
                    tr=populated['tree']
                    require(page.evaluate('''([x,y])=>!document.elementFromPoint(x,y)?.closest('.ny-chat-tree')''',[tr['x']+tr['width']*.75,tr['y']+tr['height']*.75]),(label,'hit transparent'))
                # Keep the existing user-bubble mask, but never a generic
                # wrapper that could also hide branches under an agent reply.
                page.evaluate("window.__catchpmApp.addMessage({id:9002,message:'Проверка пользовательского сообщения',is_from_bot:false,created_at:'2026-12-22T11:00:00'},true,false)")
                page.evaluate("document.querySelector('#view-agent .chat-messages').scrollTop=1e6")
                settle(page,450)
                user_cutout=page.evaluate('''() => {
                  const t=document.querySelector('.ny-chat-tree'),r=t.getBoundingClientRect();
                  const u=document.querySelector('.user-message').getBoundingClientRect();
                  const v=document.querySelector('#view-agent .chat-messages').getBoundingClientRect();
                  const x0=Math.max(r.left,u.left),x1=Math.min(r.right,u.right);
                  const y0=Math.max(r.top,u.top),y1=Math.min(r.bottom,u.bottom,v.bottom);
                  if(x1<=x0||y1<=y0)return {overlap:false};
                  const p=t.cloneNode(false);p.style.cssText=t.style.cssText+';position:fixed;left:'+r.left+'px;top:'+r.top+'px;right:auto;bottom:auto;z-index:2000;pointer-events:auto;background:red';
                  document.body.appendChild(p);const masked=document.elementFromPoint((x0+x1)/2,(y0+y1)/2)!==p;
                  p.remove();return {overlap:true,masked,clip:getComputedStyle(t).clipPath,user:u.toJSON(),tree:r.toJSON(),point:[(x0+x1)/2,(y0+y1)/2]};
                }''')
                require(not user_cutout['overlap'] or user_cutout['masked'],(label,'user bubble lost mask',user_cutout))
                if width<=768:
                    page.locator('#mobile-menu-toggle').click();settle(page,350)
                    require(page.locator('.ny-cap[data-cap="input"]').count()==0,(label,'input snow leaks over drawer'))
                    require(page.locator('.ny-cap:not([hidden])').count()==2,(label,'drawer snow missing'))
                    page.screenshot(path=str(OUT/f'drawer_{label}.png'))
                    page.locator('.sidebar-overlay').click(position={'x':width-8,'y':400});settle(page,350)
                    require(page.locator('.ny-cap[data-cap="input"]').count()==0,(label,'indoor snow restored unexpectedly'))
                    page.locator('#mobile-menu-toggle').click();settle(page,350)
                page.locator('#new-chat-btn').click();settle(page,200)
                require(not sample(page)['visible'] and not sample(page)['windowVisible'] and not sample(page)['rugVisible'],(label,'room decoration on start screen'))
                require(not errors and not console,(label,'late errors',errors,console))
                ctx.close()
        br.close()
finally:
    server.shutdown()
    (OUT/'results.json').write_text(json.dumps({'checks':checks,'cases':results},ensure_ascii=False,indent=2))
print(json.dumps({'checks':checks,'cases':len(results),'errors':sum(len(v['errors']) for v in results.values()),'output':str(OUT)},ensure_ascii=False))
