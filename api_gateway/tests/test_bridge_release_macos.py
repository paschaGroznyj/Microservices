"""macOS-ассеты Device Bridge: preview-тег, platforms.{windows,macos}, свой кеш."""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gw_shared import bridge_release as br

REPO = br.BRIDGE_REPO
TAG = 'macos-preview-20261229'
ARM = 'DeviceBridge-macos-arm64.zip'
X64 = 'DeviceBridge-macos-x64.zip'
BASE = f'https://github.com/{REPO}/releases/download/{TAG}/'


class MemRedis:
    def __init__(self):
        self.data = {}
        self.fail = False

    async def get(self, key):
        if self.fail:
            raise ConnectionError('down')
        return self.data.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if self.fail:
            raise ConnectionError('down')
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def delete(self, key):
        if self.fail:
            raise ConnectionError('down')
        self.data.pop(key, None)


def asset(name, tag=TAG, size=14932987, digest='sha256:' + 'b' * 64):
    return {'name': name, 'state': 'uploaded', 'size': size, 'digest': digest,
            'browser_download_url': f'https://github.com/{REPO}/releases/download/{tag}/{name}'}


def preview(tag=TAG, assets=None, **over):
    rel = {'tag_name': tag, 'draft': False, 'prerelease': True,
           'published_at': '2026-12-29T15:00:00Z',
           'html_url': f'https://github.com/{REPO}/releases/tag/{tag}',
           'assets': assets if assets is not None else [asset(ARM), asset(X64, size=16072023)]}
    rel.update(over)
    return rel


def stable(tag='v0.3.0', assets=None):
    return {'tag_name': tag, 'draft': False, 'prerelease': False,
            'published_at': '2026-12-30T10:00:00Z',
            'html_url': f'https://github.com/{REPO}/releases/tag/{tag}',
            'assets': assets if assets is not None else [
                asset('DeviceBridge-win64.zip', tag=tag, size=19336416),
                asset(ARM, tag=tag), asset(X64, tag=tag, size=16072023)]}


class GitHub:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, request):
        self.calls.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


def ok(rel, etag='"p1"'):
    return httpx.Response(200, json=rel, headers={'etag': etag})


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    br._local.clear()
    monkeypatch.setenv('BRIDGE_MACOS_PREVIEW_TAG', TAG)
    monkeypatch.setenv('BRIDGE_MACOS_PREVIEW_VERSION', '0.2.1')
    yield
    br._local.clear()


def test_macos_from_preview_builds_both_arches():
    mac = br.macos_from_preview(preview())
    assert mac['arm64']['download_url'] == BASE + ARM
    assert mac['x64']['download_url'] == BASE + X64
    assert mac['arm64']['version'] == '0.2.1' and mac['arm64']['prerelease'] is True
    assert mac['x64']['size'] == 16072023 and mac['x64']['sha256'] == 'b' * 64


@pytest.mark.parametrize('rel,missing', [
    (preview(tag='macos-preview-20261228'), 'arm64'),   # чужой тег
    (preview(draft=True), 'arm64'),
    (preview(assets=[asset(ARM)]), 'x64'),              # нет Intel-ассета
    (preview(assets=[asset(ARM, tag='other-tag')]), 'arm64'),   # ссылка на другой тег
    (preview(assets=[{**asset(ARM), 'browser_download_url': 'https://evil.example/x.zip'}]), 'arm64'),
    (preview(assets=[{**asset(ARM), 'state': 'starter'}]), 'arm64'),
])
def test_macos_from_preview_rejects(rel, missing):
    mac = br.macos_from_preview(rel)
    assert mac[missing] is None


def test_preview_disabled_by_empty_tag(monkeypatch):
    monkeypatch.setenv('BRIDGE_MACOS_PREVIEW_TAG', '')
    gh = GitHub()
    mac = run(br.get_macos(MemRedis(), gh.client(), now=lambda: 1.0))
    assert mac == {'arm64': None, 'x64': None} and gh.calls == []


def test_bad_preview_version_env_gives_nothing(monkeypatch):
    monkeypatch.setenv('BRIDGE_MACOS_PREVIEW_VERSION', 'dev')
    gh = GitHub()
    mac = run(br.get_macos(MemRedis(), gh.client(), now=lambda: 1.0))
    assert mac == {'arm64': None, 'x64': None} and gh.calls == []


def test_preview_uses_pinned_tag_url_and_caches():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(ok(preview()), httpx.Response(304))
    http = gh.client()
    first = run(br.get_macos(redis, http, now=lambda: t[0]))
    assert first['arm64']['stale'] is False and first['arm64']['checked_at'] == 1000
    assert str(gh.calls[0].url) == (
        f'https://api.github.com/repos/{REPO}/releases/tags/{TAG}')
    t[0] += br.FRESH_TTL - 1
    run(br.get_macos(redis, http, now=lambda: t[0]))
    assert len(gh.calls) == 1
    t[0] += 2
    again = run(br.get_macos(redis, http, now=lambda: t[0]))
    assert len(gh.calls) == 2 and gh.calls[1].headers['if-none-match'] == '"p1"'
    assert again['arm64']['version'] == '0.2.1'


def test_preview_404_is_cached_as_miss():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(httpx.Response(404), ok(preview()))
    http = gh.client()
    miss = run(br.get_macos(redis, http, now=lambda: t[0]))
    assert miss == {'arm64': None, 'x64': None}
    t[0] += br.MISS_TTL - 1
    run(br.get_macos(redis, http, now=lambda: t[0]))
    assert len(gh.calls) == 1
    t[0] += 2
    assert run(br.get_macos(redis, http, now=lambda: t[0]))['x64'] is not None


def test_preview_github_down_serves_stale_cache():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(ok(preview()), httpx.ConnectError('boom'))
    http = gh.client()
    run(br.get_macos(redis, http, now=lambda: t[0]))
    t[0] += br.FRESH_TTL + 1
    stale = run(br.get_macos(redis, http, now=lambda: t[0]))
    assert stale['arm64']['stale'] is True and stale['arm64']['version'] == '0.2.1'


def test_stable_mac_assets_skip_preview_request():
    redis = MemRedis()
    gh = GitHub(ok(stable()))
    data = run(br.get_downloads(redis, gh.client(), now=lambda: 1000.0))
    assert len(gh.calls) == 1
    mac = data['platforms']['macos']
    assert mac['arm64']['prerelease'] is False and mac['x64']['version'] == '0.3.0'
    assert mac['arm64']['download_url'].endswith('/v0.3.0/' + ARM)
    assert data['platforms']['windows']['download_url'].endswith('/v0.3.0/DeviceBridge-win64.zip')


def test_stable_without_mac_falls_back_to_preview():
    redis = MemRedis()
    gh = GitHub(ok({**stable(), 'assets': [asset('DeviceBridge-win64.zip', tag='v0.3.0')]}),
                ok(preview()))
    data = run(br.get_downloads(redis, gh.client(), now=lambda: 1000.0))
    assert len(gh.calls) == 2
    win = data['platforms']['windows']
    mac = data['platforms']['macos']
    assert win['version'] == '0.3.0' and win['prerelease'] is False
    assert mac['arm64']['version'] == '0.2.1' and mac['arm64']['prerelease'] is True
    assert data['version'] == '0.3.0'          # legacy-поле осталось от стабильного релиза


def _client(user, gh, redis=None):
    app = FastAPI()
    http = gh.client()
    app.include_router(br.create_router(lambda _r: user, redis or MemRedis(), lambda: http))
    return TestClient(app)


def test_endpoint_requires_auth():
    assert _client(None, GitHub()).get('/api/plugins/bridge/latest').status_code == 401


def test_endpoint_returns_platforms_and_legacy_fields():
    gh = GitHub(ok({**stable(), 'assets': [asset('DeviceBridge-win64.zip', tag='v0.3.0')]}),
                ok(preview()))
    body = _client({'user_id': 56}, gh).get(
        '/api/plugins/bridge/latest', params={'current': '0.2.1'}).json()
    assert body['version'] == '0.3.0' and body['update_available'] is True
    assert body['download_url'].endswith('/v0.3.0/DeviceBridge-win64.zip')
    pl = body['platforms']
    assert pl['windows']['version'] == '0.3.0'
    assert pl['macos']['arm64']['download_url'] == BASE + ARM
    assert pl['macos']['x64']['download_url'] == BASE + X64
    assert pl['macos']['arm64']['stale'] is False
    assert len(gh.calls) == 2


def test_endpoint_second_call_is_served_from_cache():
    redis = MemRedis()
    gh = GitHub(ok({**stable(), 'assets': [asset('DeviceBridge-win64.zip', tag='v0.3.0')]}),
                ok(preview()))
    http = gh.client()
    app = FastAPI()
    app.include_router(br.create_router(lambda _r: {'user_id': 56}, redis, lambda: http))
    c = TestClient(app)
    first = c.get('/api/plugins/bridge/latest').json()
    second = c.get('/api/plugins/bridge/latest').json()
    assert len(gh.calls) == 2
    assert first['platforms']['macos']['arm64']['download_url'] == second['platforms']['macos']['arm64']['download_url']


def test_endpoint_preview_down_still_serves_windows():
    gh = GitHub(ok({**stable(), 'assets': [asset('DeviceBridge-win64.zip', tag='v0.3.0')]}),
                httpx.Response(403))
    body = _client({'user_id': 56}, gh).get('/api/plugins/bridge/latest').json()
    assert body['available'] is True and body['version'] == '0.3.0'
    assert body['platforms']['windows']['version'] == '0.3.0'
    assert body['platforms']['macos'] == {'arm64': None, 'x64': None}


def test_endpoint_no_stable_release_keeps_mac_preview():
    gh = GitHub(httpx.Response(404), ok(preview()))
    body = _client({'user_id': 56}, gh).get('/api/plugins/bridge/latest').json()
    assert body['available'] is False and body['reason'] == 'no_release'
    assert body['platforms']['windows'] is None
    assert body['platforms']['macos']['arm64']['version'] == '0.2.1'
