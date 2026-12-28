"""Render EU dates and the real Modify picker, with synthetic API responses.

Runs Chromium/WebKit, EN/RU, mounted/standalone, under a US browser region.
No backend, credentials or real media are used. --output saves screenshots.
"""
import argparse
import ast
import base64
import functools
import json
import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1EAAAAASUVORK5CYII=')
MEME = dict(id=1, filename='synthetic.png', original_filename='synthetic.png',
            uploaded_at='2026-10-25T14:05:00Z', file_created_at=None,
            uploader={'username': 'synthetic'}, description='', ocr_text='',
            is_favorite=False, is_hidden=False, can_edit=True, can_delete=True,
            media_type='image', width=64, height=64, profile_fields={})


def translations():
    tree = ast.parse((ROOT / 'backend/app/api/i18n.py').read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'DEFAULT_TRANSLATIONS'
                                               for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError('translation catalogue missing')


class Files(SimpleHTTPRequestHandler):
    def __init__(self, *args, base='', **kwargs):
        self.base = base
        super().__init__(*args, directory=str(ROOT / 'frontend/public'), **kwargs)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if self.base:
            if not path.startswith(self.base + '/'):
                self.send_error(404); return
            path = path[len(self.base):]
        target = Path(self.translate_path(path + ('index.html' if path.endswith('/') else '')))
        if not target.is_file():
            self.send_error(404); return
        body = target.read_bytes()
        if target.suffix in ('.html', '.js', '.json'):
            for key, value in {'__HMEDIA_BASE__': self.base, '__HMEDIA_APP__': 'hmedia',
                               '__APP_NAME__': 'HMedia', '__PRODUCT_NAME__': 'HMedia', '__APP_TAGLINE__': 'Synthetic archive',
                               '__VERSION__': (ROOT / 'VERSION').read_text().strip()}.items():
                body = body.replace(key.encode(), value.encode())
        self.send_response(200)
        self.send_header('Content-Type', self.guess_type(str(target)))
        self.send_header('Content-Length', str(len(body)))
        self.end_headers(); self.wfile.write(body)


def run_case(browser, base, lang, url, words, output, name):
    context = browser.new_context(locale='en-US', timezone_id='UTC',  # locale-check: ok -- hostile region fixture
                                  viewport={'width': 390, 'height': 844}, service_workers='block')
    context.add_init_script(f'localStorage.setItem("hmedia:locale", {json.dumps(lang)});')
    sent, errors = [], []
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))

    def api(route):
        path = urlsplit(route.request.url).path
        if path.startswith('/_hmc/'):
            route.fulfill(status=404, json={}); return
        path = path.split('/api/', 1)[1]
        if re.match(r'memes/1/(file|thumbnail)', path):
            route.fulfill(content_type='image/png', body=PNG); return
        if path == 'auth/me':
            body = dict(id=1, username='synthetic', role='user', is_active=True)
        elif path.startswith('i18n/'):
            body = words[lang]
        elif path == 'version':
            body = dict(version=(ROOT / 'VERSION').read_text().strip(), modules=['timeline', 'upload', 'bulk'],
                        fields=[], profile='photos', skin='album', runs_ocr=False)
        elif path in ('memes/1', 'memes/random'):
            body = MEME
        elif path.rstrip('/') == 'memes':
            body = dict(memes=[MEME], total=1, next_cursor=None)
        elif path == 'memes/histogram':
            body = dict(months=[], days=[], total=1)
        elif path == 'bulk/attrs':
            sent.append(route.request.post_data_json)
            body = dict(changed=1, updated=1, refused=0)
        elif path == 'settings/preferences':
            body = dict(interface_locale=lang)
        elif path == 'ai/status':
            body = dict(enabled=False)
        elif path == 'health':
            body = dict(status='ok')
        else:
            body = {}
        route.fulfill(json=body)

    context.route(re.compile('/api/'), api)
    page.goto(url + base + '/#meme/1')
    detail = page.locator('.meme-detail .cache-usage').filter(has_text='14:05')
    detail.wait_for()
    assert '25.10.2026, 14:05' in detail.inner_text(), detail.inner_text()
    assert not re.search(r'\b(?:AM|PM)\b', detail.inner_text())
    assert page.evaluate('document.documentElement.lang') == ('en-GB' if lang == 'en' else 'ru-RU')
    tag = f'{name}-{lang}-' + ('mounted' if base else 'standalone')
    page.screenshot(path=str(output / f'{tag}-detail.png'), full_page=True)
    midnight = page.evaluate('''async () => {
        const fmt = await import('./vendor/datetime.js');
        return fmt.formatDateTime('2026-10-25T00:05:00Z', api.locale);
    }''')
    assert midnight == '25.10.2026, 00:05', midnight

    page.click('#timeline-btn')
    page.locator('#timeline-grid .meme-card').wait_for()
    page.click('#tools-btn')
    page.click('#tools-menu [data-tool=select]')
    page.locator('#timeline-grid .meme-card').first.click()
    page.click('#modify-btn')
    field = page.locator('dialog.modify [data-date-display]')
    field.fill('31.02.2026')
    page.click('dialog.modify button[value=apply]')
    assert page.locator('dialog.modify').is_visible() and not sent
    assert not field.evaluate('(el) => el.validity.valid')
    field.fill('25.10.2026')
    page.click('[data-date-toggle]')
    headings = page.locator('.date-weekdays span').all_text_contents()
    assert headings[0].lower().rstrip('.') == ('mon' if lang == 'en' else 'пн'), headings
    assert len(headings) == 7
    page.screenshot(path=str(output / f'{tag}-picker.png'), full_page=True)
    sunday = page.locator('[data-day="2026-10-25"]')
    sunday.focus(); sunday.press('Home')
    assert page.evaluate('document.activeElement.dataset.day') == '2026-10-19'
    page.keyboard.press('ArrowRight'); page.keyboard.press('Enter')
    assert field.input_value() == '20.10.2026'
    assert page.locator('input[name=__when]').input_value() == '2026-10-20'
    page.click('dialog.modify button[value=apply]')
    page.locator('dialog.modify').wait_for(state='detached')
    assert sent == [{'ids': [1], 'when': '2026-10-20'}], sent
    assert not errors, errors
    print(json.dumps({'case': tag, 'detail': '25.10.2026, 14:05', 'midnight': midnight,
                      'week_start': headings[0], 'submitted': sent[0]['when'], 'errors': errors}), flush=True)
    context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('/tmp/hmedia-dates'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    words = translations()
    with sync_playwright() as playwright:
        for base in ('', '/hmfoto'):
            server = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Files, base=base))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for name in ('chromium', 'webkit'):
                    browser = getattr(playwright, name).launch()
                    try:
                        for lang in ('en', 'ru'):
                            run_case(browser, base, lang, f'http://127.0.0.1:{server.server_port}',
                                     words, args.output, name)
                    finally:
                        browser.close()
            finally:
                server.shutdown(); server.server_close(); thread.join()
    print('date-check: 8 cases passed')


if __name__ == '__main__':
    main()
