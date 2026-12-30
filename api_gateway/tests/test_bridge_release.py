"""GitHub Releases -> /api/plugins/bridge/latest: разбор, кеш, ETag, отказ GitHub."""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gw_shared import bridge_release as br

REPO = br.BRIDGE_REPO
DL = f'https://github.com/{REPO}/releases/download/v0.2.1/DeviceBridge-win64.zip'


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


def release(tag='v0.2.1', **asset_over):
    asset = {'name': 'DeviceBridge-win64.zip', 'state': 'uploaded', 'size': 19336416,
             'digest': 'sha256:' + 'a' * 64,
             'browser_download_url': f'https://github.com/{REPO}/releases/download/{tag}/DeviceBridge-win64.zip'}
    asset.update(asset_over)
    return {'tag_name': tag, 'draft': False, 'prerelease': False,
            'published_at': '2026-12-28T10:00:00Z',
            'html_url': f'https://github.com/{REPO}/releases/tag/{tag}',
            'assets': [{'name': 'other.txt', 'browser_download_url': 'x'}, asset]}


class GitHub:
    """httpx.MockTransport: очередь ответов, лог запросов."""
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


def ok(rel, etag='"e1"'):
    return httpx.Response(200, json=rel, headers={'etag': etag})


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def _reset():
    br._local.clear()
    yield
    br._local.clear()


@pytest.fixture(autouse=True)
def _no_preview(monkeypatch):
    """Старые тесты считают запросы к GitHub: preview-тег по умолчанию выключен."""
    monkeypatch.setenv('BRIDGE_MACOS_PREVIEW_TAG', '')
    monkeypatch.delenv('BRIDGE_MACOS_PREVIEW_VERSION', raising=False)


@pytest.mark.parametrize('cur,new,exp', [
    ('0.2.0', 'v0.2.1', True), ('0.2.1', 'v0.2.1', False), ('v0.10.0', '0.9.9', False),
    ('0.2', '0.2.0', False), ('1.0.0.1', '1.0.0.2', True), ('dev', '0.2.1', None),
    ('0.2.0', None, None), ('0.2.0-beta', '0.2.1', None),
])
def test_update_available(cur, new, exp):
    assert br.update_available(cur, new) is exp


def test_info_from_release_ok():
    info = br.info_from_release(release())
    assert info == {'available': True, 'version': '0.2.1', 'tag': 'v0.2.1',
                    'published_at': '2026-12-28T10:00:00Z', 'size': 19336416, 'sha256': 'a' * 64,
                    'download_url': DL, 'release_url': f'https://github.com/{REPO}/releases/tag/v0.2.1'}


@pytest.mark.parametrize('rel,reason', [
    (release(name='DeviceBridge.zip'), 'asset_missing'),
    (release(browser_download_url='https://evil.example/DeviceBridge-win64.zip'), 'asset_missing'),
    (release(state='starter'), 'asset_missing'),
    (release(tag='nightly'), 'bad_tag'),
    ({**release(), 'prerelease': True}, 'no_release'),
    ([], 'bad_response'),
])
def test_info_from_release_rejects(rel, reason):
    info = br.info_from_release(rel)
    assert info['available'] is False and info['reason'] == reason


def test_cache_hit_skips_github_then_revalidates_with_etag():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(ok(release()), httpx.Response(304))
    http = gh.client()
    first = run(br.get_latest(redis, http, now=lambda: t[0]))
    assert first['available'] and first['download_url'] == DL and first['stale'] is False
    t[0] += br.FRESH_TTL - 1
    run(br.get_latest(redis, http, now=lambda: t[0]))
    assert len(gh.calls) == 1
    t[0] += 2
    again = run(br.get_latest(redis, http, now=lambda: t[0]))
    assert len(gh.calls) == 2 and gh.calls[1].headers['if-none-match'] == '"e1"'
    assert again['version'] == '0.2.1' and again['checked_at'] == int(t[0])
    assert br.LOCK_KEY not in redis.data
    assert run(br.cached_latest_version(redis)) == '0.2.1'


def test_new_release_replaces_cached():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(ok(release()), ok(release('v0.3.0'), etag='"e2"'))
    http = gh.client()
    run(br.get_latest(redis, http, now=lambda: t[0]))
    t[0] += br.FRESH_TTL + 1
    info = run(br.get_latest(redis, http, now=lambda: t[0]))
    assert info['version'] == '0.3.0' and info['download_url'].endswith('/v0.3.0/DeviceBridge-win64.zip')


def test_github_down_serves_stale_last_known():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(ok(release()), httpx.ConnectError('boom'), httpx.Response(403, headers={'x-ratelimit-remaining': '0'}))
    http = gh.client()
    run(br.get_latest(redis, http, now=lambda: t[0]))
    for _ in range(2):
        t[0] += br.FRESH_TTL + 1
        info = run(br.get_latest(redis, http, now=lambda: t[0]))
        assert info['available'] and info['version'] == '0.2.1' and info['stale'] is True


def test_no_release_404_is_cached_for_miss_ttl():
    redis, t = MemRedis(), [1000.0]
    gh = GitHub(httpx.Response(404, json={'message': 'Not Found'}), ok(release()))
    http = gh.client()
    info = run(br.get_latest(redis, http, now=lambda: t[0]))
    assert info == {'available': False, 'reason': 'no_release', 'checked_at': 1000, 'stale': False}
    t[0] += br.MISS_TTL - 1
    run(br.get_latest(redis, http, now=lambda: t[0]))
    assert len(gh.calls) == 1
    t[0] += 2
    assert run(br.get_latest(redis, http, now=lambda: t[0]))['available'] is True


def test_rate_limited_without_cache_remembers_miss():
    redis = MemRedis()
    gh = GitHub(httpx.Response(403))
    info = run(br.get_latest(redis, gh.client(), now=lambda: 1000.0))
    assert info['reason'] == 'github_unavailable' and info['stale'] is True
    run(br.get_latest(redis, gh.client(), now=lambda: 1001.0))
    assert len(gh.calls) == 1


def test_locked_by_other_replica_returns_cached_without_request():
    redis = MemRedis()
    redis.data[br.KEY] = json.dumps({'info': br.info_from_release(release()), 'etag': '"e1"', 'checked_at': 0})
    redis.data[br.LOCK_KEY] = '1'
    gh = GitHub()
    info = run(br.get_latest(redis, gh.client(), now=lambda: 10_000.0))
    assert info['version'] == '0.2.1' and gh.calls == []


def test_redis_down_falls_back_to_memory():
    redis = MemRedis()
    gh = GitHub(ok(release()))
    run(br.get_latest(redis, gh.client(), now=lambda: 1000.0))
    redis.fail = True
    info = run(br.get_latest(redis, gh.client(), now=lambda: 1001.0))
    assert info['version'] == '0.2.1' and len(gh.calls) == 1


def test_token_header_sent(monkeypatch):
    monkeypatch.setenv('BRIDGE_GITHUB_TOKEN', 'tok')
    gh = GitHub(ok(release()))
    run(br.get_latest(MemRedis(), gh.client(), now=lambda: 1.0))
    assert gh.calls[0].headers['authorization'] == 'Bearer tok'
    assert str(gh.calls[0].url) == f'https://api.github.com/repos/{REPO}/releases/latest'


def _client(user, gh, redis=None):
    app = FastAPI()
    http = gh.client()
    app.include_router(br.create_router(lambda _r: user, redis or MemRedis(), lambda: http))
    return TestClient(app)


def test_endpoint_requires_auth():
    assert _client(None, GitHub()).get('/api/plugins/bridge/latest').status_code == 401


def test_endpoint_compares_current_version():
    gh = GitHub(ok(release()))
    c = _client({'user_id': 56}, gh)
    body = c.get('/api/plugins/bridge/latest', params={'current': 'v0.2.0'}).json()
    assert body['version'] == '0.2.1' and body['current'] == '0.2.0' and body['update_available'] is True
    body = c.get('/api/plugins/bridge/latest', params={'current': '0.2.1'}).json()
    assert body['update_available'] is False
    body = c.get('/api/plugins/bridge/latest', params={'current': 'garbage'}).json()
    assert body['current'] is None and body['update_available'] is None
    plain = c.get('/api/plugins/bridge/latest').json()
    assert 'current' not in plain and 'update_available' not in plain
    assert len(gh.calls) == 1
    assert c.get('/api/plugins/bridge/latest', params={'current': 'x' * 33}).status_code == 422
