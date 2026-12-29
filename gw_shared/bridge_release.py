"""Свежий Windows-клиент Device Bridge из GitHub Releases.

GET /api/plugins/bridge/latest[?current=0.2.0]   (нужна авторизация)
  -> {"available": true, "version": "0.2.1", "tag": "v0.2.1",
      "published_at": "...", "size": 19336416, "sha256": "..." | null,
      "download_url": "https://github.com/<repo>/releases/download/v0.2.1/DeviceBridge-win64.zip",
      "release_url": "https://github.com/<repo>/releases/tag/v0.2.1",
      "checked_at": 1798..., "stale": false,
      "current": "0.2.0", "update_available": true}      # два последних только с ?current
  -> {"available": false, "reason": "no_release" | "asset_missing" | "bad_tag"
                                    | "bad_response" | "github_unavailable", ...}

download_url указывает на файл КОНКРЕТНОГО тега, а не на releases/latest/download:
версия на кнопке и скачанный архив всегда совпадают, даже если новый релиз
вышел между запросом метаданных и кликом.

Кеш общий для всех реплик в Redis (KEY). Свежим считается BRIDGE_RELEASE_TTL
секунд (по умолчанию 600), промах (нет релиза/файла/GitHub) BRIDGE_RELEASE_MISS_TTL
(120). Обновление под локом SET NX, повторная проверка с If-None-Match: ответ 304
не тратит лимит GitHub API (60 запросов в час на IP без токена, с
BRIDGE_GITHUB_TOKEN 5000). Если GitHub недоступен, отдаём последний известный
релиз со stale=true. Redis недоступен: кеш в памяти процесса.
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import re
import time
from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

logger = logging.getLogger(__name__)

BRIDGE_REPO = os.getenv('BRIDGE_REPO', 'paschaGroznyj/augent-device-bridge')
BRIDGE_ASSET = os.getenv('BRIDGE_ASSET', 'DeviceBridge-win64.zip')
FRESH_TTL = int(os.getenv('BRIDGE_RELEASE_TTL', '600'))
MISS_TTL = int(os.getenv('BRIDGE_RELEASE_MISS_TTL', '120'))
STORE_TTL = 7 * 86400
LOCK_TTL = 20
HTTP_TIMEOUT = 10.0

KEY = 'plugins:bridge:release'
LOCK_KEY = KEY + ':lock'

_VER_RE = re.compile(r'^\d{1,6}(?:\.\d{1,6}){0,3}$')
_SHA_RE = re.compile(r'^sha256:([0-9a-f]{64})$')

# Последняя запись на случай, если Redis лежит.
_local: dict[str, Any] = {'entry': None}


def parse_version(value: Any) -> Optional[tuple[int, ...]]:
    """'v0.2.1' / '0.2' / '1.0.0.3' -> кортеж из 4 чисел; всё прочее -> None."""
    if not isinstance(value, str) or len(value) > 32:
        return None
    v = value.strip()
    if v[:1] in ('v', 'V'):
        v = v[1:]
    if not _VER_RE.match(v):
        return None
    parts = tuple(int(x) for x in v.split('.'))
    return parts + (0,) * (4 - len(parts))


def normalize_version(value: Any) -> Optional[str]:
    """Версия без префикса v, если она парсится, иначе None."""
    if parse_version(value) is None:
        return None
    v = value.strip()
    return v[1:] if v[:1] in ('v', 'V') else v


def update_available(current: Any, latest: Any) -> Optional[bool]:
    """True: есть версия новее, False: актуальна, None: сравнить нельзя."""
    c, l = parse_version(current), parse_version(latest)
    if c is None or l is None:
        return None
    return l > c


def _api_url() -> str:
    return f'https://api.github.com/repos/{BRIDGE_REPO}/releases/latest'


def info_from_release(rel: Any) -> dict[str, Any]:
    """Ответ GitHub /releases/latest -> наш формат. Ссылки не на наш репо не пропускаем."""
    if not isinstance(rel, dict):
        return {'available': False, 'reason': 'bad_response'}
    tag = rel.get('tag_name')
    version = normalize_version(tag)
    if version is None:
        return {'available': False, 'reason': 'bad_tag',
                'tag': tag if isinstance(tag, str) else None}
    if rel.get('draft') or rel.get('prerelease'):
        return {'available': False, 'reason': 'no_release', 'tag': tag}
    base = f'https://github.com/{BRIDGE_REPO}/releases/'
    asset = None
    for a in rel.get('assets') or []:
        if (isinstance(a, dict) and a.get('name') == BRIDGE_ASSET
                and a.get('state', 'uploaded') == 'uploaded'):
            asset = a
            break
    url = asset.get('browser_download_url') if asset else None
    if not isinstance(url, str) or not url.startswith(base + 'download/'):
        return {'available': False, 'reason': 'asset_missing', 'version': version, 'tag': tag}
    release_url = rel.get('html_url')
    if not isinstance(release_url, str) or not release_url.startswith(base):
        release_url = base + 'tag/' + tag
    size = asset.get('size')
    digest = asset.get('digest')
    m = _SHA_RE.match(digest) if isinstance(digest, str) else None
    published = rel.get('published_at')
    return {
        'available': True,
        'version': version,
        'tag': tag,
        'published_at': published if isinstance(published, str) else None,
        'size': size if type(size) is int and size >= 0 else None,
        'sha256': m.group(1) if m else None,
        'download_url': url,
        'release_url': release_url,
    }


async def _read(redis_client: Any) -> Optional[dict[str, Any]]:
    try:
        raw = await redis_client.get(KEY)
    except Exception as exc:
        logger.warning('[bridge-release] redis get: %s', type(exc).__name__)
        return _local['entry']
    if raw is None:
        return None
    try:
        entry = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get('info'), dict):
        return None
    return entry


async def _write(redis_client: Any, entry: dict[str, Any]) -> None:
    _local['entry'] = entry
    try:
        await redis_client.set(KEY, json.dumps(entry, ensure_ascii=False), ex=STORE_TTL)
    except Exception as exc:
        logger.warning('[bridge-release] redis set: %s', type(exc).__name__)


async def _lock(redis_client: Any) -> bool:
    try:
        return bool(await redis_client.set(LOCK_KEY, '1', nx=True, ex=LOCK_TTL))
    except Exception:
        return True  # без Redis общего кеша нет, гоняться не с кем


async def _unlock(redis_client: Any) -> None:
    try:
        await redis_client.delete(LOCK_KEY)
    except Exception:
        pass


def _fresh(entry: dict[str, Any], now: float) -> bool:
    ttl = FRESH_TTL if entry['info'].get('available') else MISS_TTL
    return now - float(entry.get('checked_at') or 0) < ttl


def _out(entry: dict[str, Any], stale: bool) -> dict[str, Any]:
    return {**entry['info'], 'checked_at': int(entry['checked_at']), 'stale': stale}


async def get_latest(redis_client: Any, http: httpx.AsyncClient,
                     now: Callable[[], float] = time.time) -> dict[str, Any]:
    """Метаданные последнего релиза. В сеть идём, только когда кеш устарел."""
    entry = await _read(redis_client)
    t = now()
    if entry and _fresh(entry, t):
        return _out(entry, False)
    if not await _lock(redis_client):
        # Другая реплика уже идёт в GitHub: отдаём то, что есть.
        if entry:
            return _out(entry, False)
        return {'available': False, 'reason': 'github_unavailable',
                'checked_at': int(t), 'stale': True}
    try:
        headers = {'Accept': 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'AuGent-gateway'}
        token = os.getenv('BRIDGE_GITHUB_TOKEN', '').strip()
        if token:
            headers['Authorization'] = f'Bearer {token}'
        if entry and entry.get('etag') and entry['info'].get('reason') != 'github_unavailable':
            headers['If-None-Match'] = entry['etag']
        try:
            r = await http.get(_api_url(), headers=headers, timeout=HTTP_TIMEOUT,
                               follow_redirects=True)
        except httpx.HTTPError as exc:
            logger.warning('[bridge-release] github request failed: %s', type(exc).__name__)
            r = None
        if r is not None and r.status_code == 304 and entry:
            entry = {**entry, 'checked_at': t}
            await _write(redis_client, entry)
            return _out(entry, False)
        if r is not None and r.status_code == 200:
            try:
                info = info_from_release(r.json())
            except ValueError:
                info = {'available': False, 'reason': 'bad_response'}
            if info.get('reason') != 'bad_response':
                new = {'info': info, 'etag': r.headers.get('etag'), 'checked_at': t}
                await _write(redis_client, new)
                return _out(new, False)
        elif r is not None and r.status_code == 404:
            new = {'info': {'available': False, 'reason': 'no_release'}, 'etag': None, 'checked_at': t}
            await _write(redis_client, new)
            return _out(new, False)
        if r is not None:
            logger.warning('[bridge-release] github status %s, ratelimit-remaining=%s',
                           r.status_code, r.headers.get('x-ratelimit-remaining'))
        if entry and entry['info'].get('available'):
            return _out(entry, True)
        # Нечего показать: запоминаем промах на MISS_TTL, чтобы не долбить GitHub при лимите.
        new = {'info': {'available': False, 'reason': 'github_unavailable'}, 'etag': None, 'checked_at': t}
        await _write(redis_client, new)
        return _out(new, True)
    finally:
        await _unlock(redis_client)


async def cached_latest_version(redis_client: Any) -> Optional[str]:
    """Версия последнего релиза из кеша, без похода в сеть (для списка устройств)."""
    entry = await _read(redis_client)
    if not entry or not entry['info'].get('available'):
        return None
    return normalize_version(entry['info'].get('version'))


def create_router(get_current_user: Callable, redis_client: Any,
                  get_http: Optional[Callable[[], Optional[httpx.AsyncClient]]] = None) -> APIRouter:
    router = APIRouter()
    own: dict[str, Optional[httpx.AsyncClient]] = {'client': None}

    def http() -> httpx.AsyncClient:
        client = get_http() if get_http else None
        if client is not None and not client.is_closed:
            return client
        if own['client'] is None or own['client'].is_closed:
            own['client'] = httpx.AsyncClient()
        return own['client']

    @router.get('/api/plugins/bridge/latest')
    async def bridge_latest(request: Request,
                            current: Optional[str] = Query(None, max_length=32)):
        user = get_current_user(request)
        if inspect.isawaitable(user):
            user = await user
        if not user:
            raise HTTPException(401, 'Not authenticated')
        data = await get_latest(redis_client, http())
        if current is not None:
            data['current'] = normalize_version(current)
            data['update_available'] = (update_available(current, data.get('version'))
                                        if data.get('available') else None)
        return data

    return router
