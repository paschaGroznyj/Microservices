"""Regression for a live tool group cutting the spine before newer thoughts.
Uses real ReasoningRounds JS/CSS; no server, synthetic tool events only.
Run: python api_gateway/tests/browser/verify_reasoning_line.py [--expect-bug]
Optional RR_OUT writes JSON and two theme screenshots.
"""
import json, os, sys
from pathlib import Path
from playwright.sync_api import sync_playwright
GW = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get('RR_OUT', '.'))
SAVE = 'RR_OUT' in os.environ
if SAVE: OUT.mkdir(parents=True, exist_ok=True)
THOUGHTS = [
    'Refining slide titles. I need to rewrite the intro and keep the other cards unchanged.',
    'Organizing testing procedures. I will check narrow screens and both themes.',
    'Resolving testing discrepancies. New reasoning must stay connected without another tool event.',
]
CASES = []; ERRORS = []; FAILS = []

def check(name, passed, detail=None):
    CASES.append({'name':name,'ok':bool(passed),'detail':detail})
    if not passed: FAILS.append(name); print('FAIL',name,detail)

GEOMETRY = r"""() => {
 const box=document.querySelector('.rg'),svg=box.querySelector('.rg-svg');
 const rs=[...box.querySelector('.rg-rows').children], nodes=[...svg.querySelectorAll('.rg-q')];
 const trunk=[...svg.children].find(n=>n.classList.contains('rg-t0') && !n.classList.contains('is-run'));
 const end=trunk ? trunk.getPointAtLength(trunk.getTotalLength()).y : null;
 const ys=nodes.map(n=>+n.getAttribute('cy'));
 return {end,ys,covered:ys.every(y=>end!==null&&y<=end+1),rows:rs.length,
  aligned:ys.every(y=>rs.some(r=>r.classList.contains('is-th')&&Math.abs(r.offsetTop+12-y)<1)),
  height:+svg.getAttribute('height'),finite:[...svg.querySelectorAll('path')].every(p=>!(/NaN|undefined/.test(p.getAttribute('d')))),
  widthOverflow:document.documentElement.scrollWidth>innerWidth,
  latest:rs.length?rs[rs.length-1].offsetTop+12:null};
}"""

with sync_playwright() as p:
    browser=p.chromium.launch()
    for width,theme in [(1280,'dark'),(1280,'light'),(390,'dark'),(390,'light')]:
        ctx=browser.new_context(viewport={'width':width,'height':844},color_scheme=theme)
        page=ctx.new_page();page.on('pageerror',lambda e:ERRORS.append(str(e)))
        dark=theme=='dark'; bg='#171717' if dark else '#ffffff'; ink='#eeeeee' if dark else '#222222'
        page.set_content(f'<html data-theme="{theme}"><head></head><body><main style="max-width:650px;margin:32px 24px"><div class="reasoning-block" data-rr-chat="1"><div class="reasoning-header">Размышления</div><div class="reasoning-body"></div></div></main></body></html>')
        page.add_style_tag(content=f':root{{--bg:{bg};--text-primary:{ink};--text-secondary:#999;--text-tertiary:#888;--border:#555;--accent:#b88957;--danger:#c66}} body{{margin:0;background:var(--bg);color:var(--text-primary);font:14px/1.5 Arial}} .reasoning-body{{display:block}}')
        page.add_style_tag(path=str(GW/'static/css/reasoning-rounds.css'))
        page.add_script_tag(path=str(GW/'static/js/reasoning-rounds.js'))
        prefix=f'{width}-{theme}'
        def flow(ev,cid,**kw):
            page.evaluate('(f)=>window.ReasoningRounds.flow(1,f,()=>document.querySelector(".reasoning-body"))',{'ev':ev,'call_id':cid,'slot':'db','label':'Листаю журнал',**kw})
            page.wait_for_timeout(55)
        def thoughts():
            page.evaluate('(ss)=>{for(const s of ss){const d=document.createElement("div");d.className="reasoning-step";d.textContent=s;document.querySelector(".reasoning-body").append(d)}}',THOUGHTS)
            page.wait_for_timeout(80)
        def geom(): return page.evaluate(GEOMETRY)
        def reset():
            page.evaluate('()=>{const old=document.querySelector(".reasoning-block");old.outerHTML="<div class=reasoning-block data-rr-chat=1><div class=reasoning-header>Размышления</div><div class=reasoning-body></div></div>"}')
        # Exact screenshot scenario: unfinished parallel group, then newer thoughts.
        flow('tool_start','a');flow('tool_start','b',slot='send',label='Отправляю файл');thoughts()
        g=geom();check(prefix+' thoughts connect while tools run',g['covered'],g)
        check(prefix+' nodes align',g['aligned'],g);check(prefix+' finite paths',g['finite'],g)
        check(prefix+' no horizontal overflow',not g['widthOverflow'],g)
        if SAVE and width==390:page.screenshot(path=str(OUT/f'after-mobile-{theme}.png'))
        flow('tool_end','b',slot='send',label='Отправляю файл',ok=True,ms=400)
        check(prefix+' connect after one tool ends',geom()['covered'],geom())
        # Text expansion changes row heights. It must work without tool_end.
        page.locator('.rr-th.has-more').first.click();page.wait_for_timeout(100)
        g=geom();check(prefix+' connect after expansion',g['covered'] and g['aligned'],g)
        page.set_viewport_size({'width':320,'height':844});page.wait_for_timeout(100)
        g=geom();check(prefix+' connect after narrow resize',g['covered'] and g['aligned'],g)
        check(prefix+' narrow no overflow',not g['widthOverflow'],g)
        page.set_viewport_size({'width':width,'height':844})
        page.evaluate('()=>document.querySelector(".reasoning-body").style.display="none"');page.wait_for_timeout(40)
        page.evaluate('()=>document.querySelector(".reasoning-body").style.display="block"');page.wait_for_timeout(100)
        check(prefix+' connect after reveal',geom()['covered'],geom())
        flow('tool_end','a',ok=True,ms=1600)
        check(prefix+' connect after all tools end',geom()['covered'],geom())
        # No newer rows: keep the original open-group representation (no fake merge).
        reset();flow('tool_start','only-a');flow('tool_start','only-b')
        g=geom();check(prefix+' tail group remains open',g['end'] is None or g['end']<g['latest'],g)
        # A single live tool followed by thoughts must not cut the main trunk either.
        reset();flow('tool_start','single');thoughts()
        check(prefix+' single live tool with thoughts',geom()['covered'],geom())
        # Explicit stop after a running group closes the spine up to stop node.
        page.evaluate('()=>window.ReasoningRounds.stop(1,()=>document.querySelector(".reasoning-body"))');page.wait_for_timeout(80)
        g=geom();check(prefix+' stop connects',g['end'] is not None and g['end']>=g['latest']-1,g)
        # History restore retains a live group + thoughts; no next event is needed.
        reset()
        page.evaluate('(ss)=>window.ReasoningRounds.replay(document.querySelector(".reasoning-body"),{reasoning:{request_id:"r1",steps:ss},events:[{ev:"tool_start",call_id:"hist-a",slot:"db",label:"Листаю журнал",rid:"r1",ts:10},{ev:"tool_start",call_id:"hist-b",slot:"send",label:"Отправляю файл",rid:"r1",ts:11},{ev:"think_end",rid:"r1",ts:20},{ev:"think_end",rid:"r1",ts:21},{ev:"think_end",rid:"r1",ts:22}]})',THOUGHTS)
        page.wait_for_timeout(80);check(prefix+' replay connects',geom()['covered'],geom())
        # Open group further down: earlier thoughts stay connected; tail stays open.
        flow('tool_start','later');g=geom();check(prefix+' multiple groups keep older thoughts connected',g['covered'],g)
        ctx.close()
    browser.close()
result={'checks':len(CASES),'fails':len(FAILS),'errors':ERRORS,'cases':CASES}
if SAVE:(OUT/'regression.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
print(json.dumps({'checks':len(CASES),'fails':len(FAILS),'errors':ERRORS},ensure_ascii=False))
if '--expect-bug' in sys.argv:sys.exit(0 if FAILS and not ERRORS else 1)
sys.exit(1 if FAILS or ERRORS else 0)
