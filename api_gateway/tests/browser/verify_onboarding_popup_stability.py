"""Regression: mobile tour must not alternate compact/full height beside a popup.
Run: python3 api_gateway/tests/browser/verify_onboarding_popup_stability.py
Uses production tour JS/CSS, Playwright Chromium; no backend/network required.
"""
import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright

GW = Path(__file__).resolve().parents[2]
JS = (GW / 'onboarding/tour.js').read_text()
# Test-only access to the real layout loop; production has no debug export.
JS = JS.replace('  window.OnboardingTour =', '''
  window.__tourFixture = () => {
    const ui = build();
    S = {ui, root:ui.root, i:STEPS.findIndex(s=>s.id==='sline'),
         el:null, key:'', lastTick:0};
    ui.root.classList.add('is-on','is-ready');
    drawTrack(S.i); paintCard(); frame();
  };
  window.OnboardingTour =''')

async def sample(page):
    return await page.evaluate('''async()=>{
      const rows=[], start=performance.now();
      await new Promise(done=>{function tick(){
        const p=document.querySelector('.obt-pop'),r=p.getBoundingClientRect();
        rows.push({t:performance.now()-start, compact:p.closest('.obt-root').classList.contains('pop-over'),
          h:Math.round(r.height), top:Math.round(r.top), inView:r.top>=0&&r.bottom<=innerHeight});
        performance.now()-start>1000?done():requestAnimationFrame(tick);
      }requestAnimationFrame(tick)});
      const steady=rows.filter(r=>r.t>400);
      return {changes:steady.filter((r,i)=>i&&r.compact!==steady[i-1].compact).length,
        heights:[...new Set(steady.map(r=>r.h))], compact:steady.at(-1).compact,
        inView:steady.every(r=>r.inView)};
    }''')

async def main():
    results=[]
    async with async_playwright() as p:
        browser=await p.chromium.launch()
        for width,height in [(360,640),(390,760),(412,700),(600,640),(1440,900)]:
            for theme in ['light','dark']:
                page=await browser.new_page(viewport={'width':width,'height':height})
                errors=[]
                page.on('pageerror',lambda e:errors.append(str(e)))
                await page.set_content(f'''<html data-theme="{theme}"><body>
                  <div class="mm-sline" style="position:fixed;left:16px;right:16px;bottom:8px;height:24px"></div>
                  </body></html>''')
                for path in ['static/css/theme.css','onboarding/tour.css']:
                    await page.add_style_tag(content=(GW/path).read_text())
                await page.add_script_tag(content=JS)
                await page.evaluate('__tourFixture()')
                closed=await sample(page)
                assert not closed['compact'] and closed['changes']==0,closed
                for popup_height in [300,340]:
                    await page.evaluate('''h=>{
                      document.querySelector('.mm-card5')?.remove();
                      const c=document.createElement('div');c.className='mm-card5';
                      c.style.cssText=`position:fixed;left:16px;right:16px;bottom:156px;height:${h}px;background:var(--surface)`;
                      document.body.append(c);
                    }''',popup_height)
                    opened=await sample(page)
                    assert opened['changes']==0 and len(opened['heights'])==1 and opened['inView'],opened
                    assert opened['compact']==(width<=600),opened
                # Resize across mobile/desktop breakpoint while popup remains open.
                await page.set_viewport_size({'width':800 if width<=600 else 390,'height':height})
                resized=await sample(page)
                assert resized['compact']==(width>600) and resized['changes']==0,resized
                await page.evaluate("document.querySelector('.mm-card5').remove()")
                restored=await sample(page)
                assert not restored['compact'] and restored['changes']==0,restored
                assert not errors,errors
                results.append({'viewport':f'{width}x{height}','theme':theme,'open':opened,'resize':resized,'restored':restored})
                await page.close()
        await browser.close()
    print(json.dumps(results,ensure_ascii=False))
    print(f'PASS: {len(results)} viewport/theme cases; open, resize, close; no oscillation or JS errors')

if __name__=='__main__':
    asyncio.run(main())
