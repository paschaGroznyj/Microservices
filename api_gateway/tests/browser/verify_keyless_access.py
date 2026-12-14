import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment, FileSystemLoader
from playwright.async_api import async_playwright

GW = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get('KEYLESS_OUTPUT_DIR', str(GW.parents[1] / 'output/keyless')))
MODELS = [dict(id=tag, label=label, setting_key=key, aliases=[key], accent=color,
               svg=f'<svg viewBox="0 0 16 16" fill="currentColor"><circle cx="8" cy="8" r="6"/></svg>')
          for tag, label, key, color in [('coder', 'GPT', 'gpt', '#10a37f'),
                                        ('designer', 'Claude', 'claude', '#d97757'),
                                        ('universal', 'GLM', 'glm', '#8b5cf6'),
                                        ('gemini', 'Gemini', 'gemini', '#4285f4'),
                                        ('gigachat', 'GigaChat', 'gigachat', '#5379df')]]
ACCESS = dict(mode='keyless', keyless=True, model='gigachat', keyless_label='GigaChat',
              locked=['gpt', 'claude', 'glm', 'gemini'])


async def event(page):
    await page.evaluate("window.dispatchEvent(new Event('model-access:changed'))")


async def close_web(page):
    await page.evaluate('ModelPicker._close()')
    await page.locator('.mp-panel').wait_for(state='detached')


async def open_web(page):
    await close_web(page)
    await page.evaluate("""() => {
      ModelPicker._open(document.querySelector('#picker-fixture'));
      ModelPicker._panel.id = 'keyless-picker';
    }""")


async def web_ready(page, disabled):
    await page.wait_for_function("n => ModelPicker._panel?.querySelectorAll('.mp-option').length === 5 && ModelPicker._panel.querySelectorAll('.mp-option:disabled').length === n", arg=disabled)


async def chat_ready(page, disabled):
    await page.wait_for_function("n => document.querySelectorAll('.tgc-modal-overlay.active [data-model]:disabled').length === n", arg=disabled)


async def key_action(page, delete=False):
    if delete:
        await page.evaluate("document.querySelector('[data-act=del][data-p=cloudru]').click()")
    else:
        await page.evaluate('''() => {
          document.querySelector('[data-act=edit][data-p=cloudru]').click();
          const f = document.querySelector('.us-form[data-p=cloudru]');
          f.elements.namedItem('secret').value = 'synthetic-browser-test-key';
          f.requestSubmit();
        }''')
    await page.wait_for_function("deleted => deleted ? !!document.querySelector('[data-act=edit][data-p=cloudru]') : !!document.querySelector('[data-act=del][data-p=cloudru]')", arg=delete)


async def bottom_geometry(page, selector, last_selector, footer_selector=None):
    return await page.locator(selector).evaluate("""async (el, args) => {
      el.scrollTop = el.scrollHeight;
      el.dispatchEvent(new Event('scroll'));
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const last = el.querySelector(args.last);
      const r = el.getBoundingClientRect(), l = last.getBoundingClientRect();
      const footer = args.footer ? el.parentNode.querySelector(args.footer).getBoundingClientRect() : null;
      const g = {scrollTop: el.scrollTop, maxScroll: el.scrollHeight - el.clientHeight,
                 bodyTop: r.top, bodyBottom: r.bottom, lastTop: l.top, lastBottom: l.bottom,
                 footerTop: footer?.top, footerBottom: footer?.bottom, viewport: innerHeight};
      if (Math.abs(g.scrollTop - g.maxScroll) > 1 || l.top < r.top - 1 || l.bottom > r.bottom - (footer ? 14 : 1) ||
          (footer && (l.bottom > footer.top || footer.bottom > innerHeight + 1))) {
        throw new Error('Bottom scroll geometry: ' + JSON.stringify(g));
      }
      return g;
    }""", dict(last=last_selector, footer=footer_selector))


async def readable_contrast(locator):
    ratio = await locator.evaluate("""el => {
      const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1;
      const ctx = canvas.getContext('2d');
      const chain = []; for (let n = el; n; n = n.parentElement) chain.unshift(n);
      ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, 1, 1);
      for (const n of chain) {
        const s = getComputedStyle(n);
        if (Number(s.opacity) !== 1) throw new Error('Text has ancestor opacity: ' + s.opacity);
        ctx.fillStyle = s.backgroundColor; ctx.fillRect(0, 0, 1, 1);
      }
      const lum = p => { const c = [...p].slice(0, 3).map(v => {v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;}); return c[0] * .2126 + c[1] * .7152 + c[2] * .0722; };
      const bg = lum(ctx.getImageData(0, 0, 1, 1).data);
      ctx.fillStyle = getComputedStyle(el).color; ctx.fillRect(0, 0, 1, 1);
      const fg = lum(ctx.getImageData(0, 0, 1, 1).data);
      return (Math.max(bg, fg) + .05) / (Math.min(bg, fg) + .05);
    }""")
    assert ratio >= 4.5, ratio
    return round(ratio, 2)


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    env = Environment(loader=FileSystemLoader(GW / 'templates'))
    html = env.get_template('chat.html').render(user={'user_id': 42, 'username': 'keyless-test'}, app_version='test')
    html = re.sub(r'<script\b[^>]*>.*?</script>', '', html, flags=re.S)
    html = html.replace('</body>', '<button id="picker-fixture" class="mp-trigger-btn" style="position:fixed;right:24px;bottom:24px">Модель</button></body>')
    results = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        for width, height in [(1440, 1000), (390, 844)]:
            for theme in ['light', 'dark']:
                page = await browser.new_page(viewport={'width': width, 'height': height}, is_mobile=width < 600, has_touch=width < 600)
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.on('dialog', lambda d: d.accept())
                state = dict(personal=False, chat_personal=False, fail=False, invalid=False,
                             configured='gigachat', provider_up=True, catalog_requests=0,
                             provider_requests=0, access_queries=[], hold=False)
                held = asyncio.Event()
                release = asyncio.Event()

                async def route(r):
                    url = urlsplit(r.request.url)
                    path = url.path
                    if path == '/':
                        return await r.fulfill(body=html, content_type='text/html')
                    if path.startswith('/static/'):
                        file = GW / path.lstrip('/')
                        return await r.fulfill(path=file) if file.is_file() else await r.fulfill(status=404)
                    access = dict(ACCESS, model=state['configured'], keyless_label=next(m['label'] for m in MODELS if m['setting_key'] == state['configured']))
                    if path == '/api/models':
                        state['catalog_requests'] += 1
                        if state['fail']:
                            return await r.fulfill(status=502, json={})
                        web_access = {'mode': 'user', 'locked': []} if state['personal'] else access
                        models = [dict(m, locked=not state['personal'] and m['setting_key'] != state['configured']) for m in MODELS]
                        return await r.fulfill(json={'agent_available': True, 'models': models, 'access': {} if state['invalid'] else web_access})
                    if path == '/api/model-access':
                        query = parse_qs(url.query)
                        state['access_queries'].append(query)
                        if state['fail']:
                            return await r.fulfill(status=502, json={})
                        if state['hold']:
                            state['hold'] = False
                            held.set()
                            await release.wait()
                            return await r.fulfill(json={'mode': 'user', 'locked': []})
                        personal = state['chat_personal'] or query.get('chat_id') == ['222']
                        return await r.fulfill(json={} if state['invalid'] else {'mode': 'user', 'locked': []} if personal else access)
                    if path == '/api/profile/secrets':
                        if r.request.method == 'GET':
                            return await r.fulfill(json={'items': []})
                        state['personal'] = r.request.method == 'PUT'
                        return await r.fulfill(json={'last4': 'test', 'checked': True})
                    if path == '/api/providers/status/stream':
                        state['provider_requests'] += 1
                        body = ''.join('data: ' + json.dumps(dict(id=m['id'], up=state['provider_up'])) + '\n\n' for m in MODELS)
                        return await r.fulfill(body=body, content_type='text/event-stream')
                    if path in ['/api/tg/chats', '/api/max/chats']:
                        return await r.fulfill(json={'chats': [dict(chat_id=cid, settings=dict(agent_model='coder', chat_title='Keyless chat')) for cid in ['111', '222']]})
                    return await r.fulfill(json={})

                await page.route('http://keyless.test/**', route)
                await page.route(re.compile(r'^https://'), lambda r: r.abort())
                await page.goto('http://keyless.test/')
                await page.evaluate("theme => { document.documentElement.dataset.theme = theme; localStorage.setItem('mp_selected_model', 'coder'); }", theme)
                for script in ['tools-panel.js', 'messenger-ui.js', 'user-secrets.js']:
                    await page.add_script_tag(url='/static/js/' + script, type='module' if script == 'tools-panel.js' else None)
                await page.wait_for_function('window.ModelPicker && window.MessengerUI')
                await page.evaluate('ModelPicker.loadModels()')
                await open_web(page)
                await web_ready(page, 4)
                assert await page.evaluate('ModelPicker.getModel()') == 'coder'
                await page.evaluate("ModelPicker._select('coder')")
                assert await page.evaluate('ModelPicker.getModel()') == 'coder'
                await page.wait_for_function("ModelPicker._panel?.querySelector('.mp-option[data-model=gigachat] .mp-option-status').dataset.state === 'up'")
                assert await page.locator('#keyless-picker .mp-option:disabled .mp-option-status:visible').count() == 0
                await page.wait_for_timeout(350)
                assert await page.evaluate("getComputedStyle(ModelPicker._panel).opacity") == '1'
                assert 'Сохранённый выбор недоступен' in await page.locator('#keyless-picker .mp-option[data-model=coder] .mp-option-hint').inner_text()
                assert await page.evaluate("localStorage.getItem('mp_selected_model')") == 'coder'
                contrasts = {'locked_hint': await readable_contrast(page.locator('#keyless-picker .mp-option--locked .mp-option-hint').first),
                             'available_status': await readable_contrast(page.locator('#keyless-picker .mp-option[data-model=gigachat] .mp-status-label'))}
                web_bottom = await bottom_geometry(page, '#keyless-picker', '.mp-option:last-child')
                await page.screenshot(path=OUT / f'web-{width}-{theme}.png')
                await page.locator('#keyless-picker .mp-option[data-model=gigachat]').click()
                assert await page.evaluate('ModelPicker.getModel()') == 'gigachat'
                await open_web(page)
                await key_action(page)
                await web_catalog_idle(page)
                await open_web(page)
                await web_ready(page, 0)
                await key_action(page, delete=True)
                await web_catalog_idle(page)
                await open_web(page)
                await web_ready(page, 4)
                state['provider_up'] = False
                await page.evaluate('ModelPicker._fetchProviders(true)')
                await page.wait_for_function("ModelPicker._panel?.querySelector('.mp-option[data-model=gigachat] .mp-option-status').dataset.state === 'down'")
                assert await page.locator('#keyless-picker .mp-option:disabled .mp-option-status:visible').count() == 0
                state['provider_up'] = True
                await page.evaluate('ModelPicker._fetchProviders(true)')
                await page.evaluate("async () => { ModelPicker._selected = 'retired'; await ModelPicker.loadModels(true); }")
                assert await page.evaluate('ModelPicker.getModel()') == 'retired'
                state['configured'] = 'glm'
                await event(page)
                await page.wait_for_function("ModelPicker._panel?.querySelector('.mp-option[data-model=universal]').disabled === false")
                assert await page.locator('#keyless-picker .mp-option[data-model=gigachat]').is_disabled()
                assert 'GLM' in await page.locator('#keyless-picker .mp-option[data-model=coder] .mp-option-hint').inner_text()
                for failure in ['fail', 'invalid']:
                    state[failure] = True
                    await event(page)
                    await page.locator('#keyless-picker .mp-panel-empty[data-state=offline]').wait_for()
                    assert not await page.evaluate('ModelPicker.isAgentAvailable()')
                    await page.evaluate("ModelPicker._select('gigachat')")
                    assert await page.evaluate('ModelPicker.getModel()') == 'retired'
                    state[failure] = False
                    await event(page)
                    await web_ready(page, 4)
                state['configured'] = 'gigachat'
                await event(page)
                await page.wait_for_function("ModelPicker._panel?.querySelector('.mp-option[data-model=gigachat]').disabled === false")
                await close_web(page)
                for script in ['tgChats.js', 'maxChats.js']:
                    await page.add_script_tag(url='/static/js/' + script)
                geometries = {}
                for platform in ['tg', 'max']:
                    mount = 'tg-chats-mount' if platform == 'tg' else 'max-chats-mount'
                    await page.locator(f'#{mount} [data-open="111"]').wait_for(state='attached')
                    await page.evaluate("mount => document.querySelector('#' + mount + ' [data-open=\"111\"]').click()", mount)
                    await chat_ready(page, 4)
                    group = page.locator('.tgc-modal-overlay.active [data-model-access]')
                    assert await group.get_attribute('data-messenger') == platform
                    assert await group.locator('[data-model=coder]').get_attribute('aria-checked') == 'true'
                    assert await group.locator('[data-model=gigachat]').is_enabled()
                    assert await group.locator('[data-model=gigachat]').is_visible()
                    box = await page.locator('.tgc-modal-overlay.active .tgx-box').bounding_box()
                    assert box and box['x'] >= -1 and box['y'] >= -1 and box['x'] + box['width'] <= width + 1 and box['y'] + box['height'] <= height + 1, box
                    await page.wait_for_timeout(350)
                    assert 'Сохранённый выбор недоступен' in await page.locator('.tgc-modal-overlay.active [data-access-note]').evaluate("el => getComputedStyle(el, '::after').content")
                    contrasts[platform + '_note'] = await readable_contrast(page.locator('.tgc-modal-overlay.active [data-access-note]'))
                    await group.evaluate('(el) => { el.scrollLeft = el.scrollWidth; }')
                    pill_geometry = await group.locator('[data-model=gigachat]').evaluate('''b => {
                      const label = b.querySelector('span'), row = b.parentNode;
                      const r = row.getBoundingClientRect(), p = b.getBoundingClientRect();
                      return {text: label.textContent, labelWidth: label.clientWidth, textWidth: label.scrollWidth,
                              left: p.left, right: p.right, rowLeft: r.left, rowRight: r.right,
                              scrollWidth: row.scrollWidth, clientWidth: row.clientWidth};
                    }''')
                    assert pill_geometry['text'] == 'GigaChat' and pill_geometry['textWidth'] <= pill_geometry['labelWidth'], pill_geometry
                    assert pill_geometry['left'] >= pill_geometry['rowLeft'] and pill_geometry['right'] <= pill_geometry['rowRight'] + 1, pill_geometry
                    if width < 600:
                        assert pill_geometry['scrollWidth'] > pill_geometry['clientWidth'], pill_geometry
                    await page.screenshot(path=OUT / f'{platform}-{width}-{theme}.png')
                    bottom = await bottom_geometry(page, '.tgc-modal-overlay.active .tgx-box > .tgx-bd', ':scope > :last-child', ':scope > .tgx-ft')
                    await page.screenshot(path=OUT / f'{platform}-bottom-{width}-{theme}.png')
                    geometries[platform] = dict(bottom=bottom, available_pill=pill_geometry)
                    await group.locator('[data-model=gigachat]').click()
                    await chat_ready(page, 4)
                    assert await group.locator('[data-model=gigachat]').get_attribute('aria-checked') == 'true'
                    await group.locator('[data-model=coder]').evaluate('(b) => b.click()')
                    assert await group.locator('[data-model=gigachat]').get_attribute('aria-checked') == 'true'
                    await key_action(page)
                    await web_catalog_idle(page)
                    await chat_ready(page, 4)
                    await key_action(page, delete=True)
                    await web_catalog_idle(page)
                    state['chat_personal'] = True
                    await event(page)
                    await chat_ready(page, 0)
                    state['chat_personal'] = False
                    await event(page)
                    await chat_ready(page, 4)
                    state['configured'] = 'glm'
                    await event(page)
                    await page.wait_for_function("document.querySelector('.tgc-modal-overlay.active [data-model=universal]').disabled === false")
                    assert await group.locator('[data-model=gigachat]').is_disabled()
                    assert 'GLM' in await page.locator('.tgc-modal-overlay.active [data-access-note]').inner_text()
                    state['configured'] = 'gigachat'
                    await event(page)
                    await page.wait_for_function("document.querySelector('.tgc-modal-overlay.active [data-model=gigachat]').disabled === false")
                    state['hold'] = True
                    await event(page)
                    await asyncio.wait_for(held.wait(), timeout=10)
                    await event(page)
                    await chat_ready(page, 4)
                    release.set()
                    await web_catalog_idle(page)
                    await page.wait_for_timeout(100)
                    await chat_ready(page, 4)
                    held.clear()
                    release.clear()
                    for failure in ['fail', 'invalid']:
                        state[failure] = True
                        await event(page)
                        await page.wait_for_function("document.querySelector('.tgc-modal-overlay.active [data-access-note]').textContent.includes('Не удалось')")
                        await chat_ready(page, 5)
                        state[failure] = False
                        await event(page)
                        await chat_ready(page, 4)
                    await page.locator('.tgc-modal-overlay.active #tgc-modal-close').click()
                    await page.evaluate("mount => document.querySelector('#' + mount + ' [data-open=\"222\"]').click()", mount)
                    await chat_ready(page, 0)
                    await page.locator('.tgc-modal-overlay.active #tgc-modal-close').click()
                    await page.locator(f'#{mount} #tgc-open-create').evaluate('(b) => b.click()')
                    await chat_ready(page, 5)
                    assert 'Сначала сохраните' in await page.locator('.tgc-modal-overlay.active [data-access-note]').inner_text()
                    await page.locator('.tgc-modal-overlay.active #tgc-modal-close').click()
                assert all(q.get('messenger') in [['tg'], ['max']] and q.get('chat_id') in [['111'], ['222']] and 'user_id' not in q for q in state['access_queries'])
                assert state['provider_requests'] >= 3
                assert not errors, errors
                print(f'PASS: {width}x{height} {theme}: web, TG, MAX', flush=True)
                results.append(dict(viewport=[width, height], theme=theme, web='PASS', tg='PASS', max='PASS',
                                    contrast_ratios=contrasts, web_bottom=web_bottom, messenger_geometry=geometries,
                                    real_templates=True, real_messenger_modules=True, key_save_delete=True,
                                    configured_model_alias=True, provider_status_refresh=True, fail_closed=True,
                                    stale_response_ignored=True, js_errors=errors))
                await page.close()
        await browser.close()
    (OUT / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f'PASS: {len(results)} viewport/theme cases; real web + TG/MAX templates/modules; 20 screenshots in {OUT}')


async def web_catalog_idle(page):
    await page.wait_for_function('!ModelPicker._modelsReq')


if __name__ == '__main__':
    asyncio.run(main())
