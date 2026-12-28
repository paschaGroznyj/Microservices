"""User-mediated device relay; the gateway itself never executes commands.

Integration::

    router = create_router(get_current_user, async_redis_client)
    app.include_router(router)
    # During application shutdown, before closing the externally owned Redis:
    await router.device_bridge_service.close()

The factory returns an APIRouter, not a tuple. The injected get_current_user
is called with the HTTP Request; it must return a mapping with
``authenticated is True`` and a nonempty user_id. It is NEVER called for WS.
Use a shared, non-cluster Redis supporting EVAL (redis.asyncio.Redis with either
bytes or decoded responses). This module does not own/close that client.
Redis failures fail closed (HTTP 503 / WS 1011). No database is used.

HTTP (JSON bodies reject extra fields and coercions):
* POST /api/devices {name, platform} -> 201 {device_id, token, expires_in}.
  The random bearer token is returned once; only its SHA-256 digest is stored,
  with a 30-day TTL. Owner comes exclusively from get_current_user.
* GET /api/devices -> {devices: [{device_id,name,platform,status,created_at}]}.
  Status is online/offline/revoked; only the authenticated owner's records show.
* DELETE /api/devices/{id} -> {device_id, revoked:true}. Invalidates the token
  and lease atomically; the socket notices in <=1s (plus network scheduling).
* DELETE /api/devices/{id}?offline_only=true -> {device_id, revoked:true}.
  Permanently removes the offline record; an atomic lease check rejects online
  devices with 409, including connections racing the deletion.
* POST /api/devices/{id}/commands {operation, timeout, text?|command?,cwd?} waits for the result.
  ping/notify: timeout 1..30. exec: arbitrary shell text (<=16000 chars),
  timeout 1..300, optional cwd; relayed verbatim, the gateway never executes.
  exec is accepted only if the current session advertised the "exec"
  capability (desktop toggle ON), otherwise 409. Path policy lives on device.
  -> {job_id,status:"ok"|"error",output,exit_code?}; offline/disconnected 409,
  full queue 429, deadline 504. HTTP cancellation removes its outstanding job.
  pointer: {actions:[1..50 steps]}, timeout 1..60; accepted only if the session
  advertised "pointer" (together with "exec"). Steps are shape-checked here and
  fully validated, bounded and executed by the device (docs-protocol.md).

WS /api/devices/connect accepts ONLY Authorization: Bearer <device token>.
No query-string authentication, cookies, or SSO authentication is consulted.
Authentication and an atomic exclusive session claim precede accept; duplicate
connections are rejected, not allowed to replace the existing session.
Gateway -> {type:"hello",device_id,session_id,heartbeat_interval:5,accepts:["version"]}.
  Clients send optional hello fields only when listed in "accepts".
Gateway -> {type:"ping",nonce}; reply {type:"pong",nonce} within 15s.
Client -> {type:"hello",protocol:1,capabilities:["ping","notify"]} (optional for legacy ping).
  An optional "version":"0.2.1" (digits and dots, optional v) is stored for the
  session; GET /api/devices then reports version and update_available against
  the cached latest GitHub release (gw_shared.bridge_release).
Gateway -> {type:"command",job_id,session_id,deadline,operation,timeout,text?|command?,cwd?|actions?}; deadline is Unix seconds (Redis clock).
Client -> {type:"capabilities",capabilities:[...]} after hello: mid-session update
           (desktop exec toggle); exec requires the "exec" capability,
           pointer requires "exec" and "pointer".
Device -> {type:"result",job_id,session_id,status:"ok"|"error",output:str,
           exit_code?:int,stderr?:str,truncated?:bool,duration_ms?:int}. Unknown/late/duplicate results receive
{type:"error",error:"result_not_pending"}; malformed frames close 1008/1009.
Output is at most 64KiB UTF-8; frames at most 512KiB, including JSON escaping.
Configure the ASGI server's websocket frame limit too: application validation
cannot prevent the ASGI server from initially buffering a frame.

All authorization, session leases, bounded queues (100 outstanding jobs per
session), job issuance and result correlation live in shared Redis. Lua makes
revocation, lease renewal/cleanup, enqueue, dispatch and completion atomic.
Jobs are tied to the current session and deadline, dispatched once, never
replayed after reconnect. Abruptly killed workers lose their lease after 5s;
keys expire and HTTP waiters detect the lost session. No client-supplied ID can
create a result key. The only per-socket state is transport/heartbeat state.
No background tasks survive the websocket handler; close() signals shutdown.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import secrets
import time
import uuid
import unicodedata
from collections.abc import Mapping
from typing import Any, Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.routing import APIRoute
from urllib.parse import urlsplit
from pydantic import BaseModel, Field, StrictStr, SecretStr, conint, root_validator

from gw_shared.bridge_release import cached_latest_version, normalize_version, update_available

TOKEN_TTL = 30 * 86400
LEASE_TTL = 5
QUEUE_LIMIT = 100
MAX_OUTPUT = 64 * 1024
MAX_MESSAGE = 512 * 1024
PREFIX = "gw:device-bridge:"
MAX_OWNER_ID = 2**63 - 1
RESULT_FIELDS = frozenset({'type', 'job_id', 'session_id', 'status', 'output', 'exit_code',
                           'stderr', 'truncated', 'duration_ms'})


class _StrictModel(BaseModel):
    class Config:
        extra = "forbid"


class DeviceCreate(_StrictModel):
    name: StrictStr = Field(..., min_length=1, max_length=128)
    platform: StrictStr = Field(..., min_length=1, max_length=64)


MAX_EXEC_COMMAND = 16000
MAX_EXEC_TIMEOUT = 300
MAX_POINTER_TIMEOUT = 60
MAX_POINTER_ACTIONS = 50
# Mirrors the device schema (device_bridge/pointer.py); the device re-validates
# ranges and the total duration, the gateway only rejects malformed shapes.
POINTER_KEYS = {
    'move': {'x', 'y', 'duration_ms'},
    'click': {'x', 'y', 'button', 'count', 'mods'},
    'down': {'x', 'y', 'button'},
    'up': {'x', 'y', 'button'},
    'scroll': {'x', 'y', 'dy', 'dx', 'mods'},
    'wait': {'ms'},
    'position': set(),
    'drag': {'points', 'button', 'duration_ms', 'smooth', 'mods'},
    'focus': {'title'},
    'key': {'keys', 'count'},
    'type': {'text'},
}
POINTER_BUTTONS = ('left', 'right', 'middle')
MAX_POINTER_POINTS = 200
MAX_POINTER_TITLE = 128
MAX_POINTER_KEYS = 40
MAX_POINTER_TEXT = 500


def _check_pointer_actions(actions) -> None:
    if not isinstance(actions, list) or not 0 < len(actions) <= MAX_POINTER_ACTIONS:
        raise ValueError(f'pointer requires actions: a list of 1..{MAX_POINTER_ACTIONS} steps')
    for i, step in enumerate(actions):
        if not isinstance(step, dict) or step.get('op') not in POINTER_KEYS:
            raise ValueError(f'step {i}: op must be one of ' + ', '.join(POINTER_KEYS))
        extra = set(step) - POINTER_KEYS[step['op']] - {'op'}
        if extra:
            raise ValueError(f'step {i}: unexpected keys ' + ', '.join(sorted(extra)))
        for key, value in step.items():
            if key == 'op':
                continue
            if key == 'button':
                if value not in POINTER_BUTTONS:
                    raise ValueError(f'step {i}: button must be left, right or middle')
            elif key == 'points':
                if not isinstance(value, list) or not 2 <= len(value) <= MAX_POINTER_POINTS or any(
                        not isinstance(p, list) or len(p) != 2
                        or any(type(c) is not int or abs(c) > 100000 for c in p) for p in value):
                    raise ValueError(f'step {i}: points must be 2..{MAX_POINTER_POINTS} [x, y] integer pairs')
            elif key == 'smooth':
                if type(value) is not bool:
                    raise ValueError(f'step {i}: smooth must be a boolean')
            elif key == 'title':
                if not isinstance(value, str) or not value.strip() or len(value) > MAX_POINTER_TITLE:
                    raise ValueError(f'step {i}: title must be 1..{MAX_POINTER_TITLE} characters')
            elif key in ('keys', 'mods'):
                if not isinstance(value, str) or not value.strip() or len(value) > MAX_POINTER_KEYS:
                    raise ValueError(f'step {i}: {key} must be a shortcut like "ctrl+z" / "shift"')
            elif key == 'text':
                if not isinstance(value, str) or not 0 < len(value) <= MAX_POINTER_TEXT:
                    raise ValueError(f'step {i}: text must be 1..{MAX_POINTER_TEXT} characters')
            elif type(value) is not int or abs(value) > 100000:
                raise ValueError(f'step {i}: {key} must be an integer')


class CommandCreate(_StrictModel):
    operation: Literal["ping", "notify", "exec", "file_download", "file_upload", "screenshot", "pointer"]
    timeout: conint(strict=True, ge=1, le=MAX_EXEC_TIMEOUT) = 10
    text: Optional[StrictStr] = Field(None, max_length=2000)
    command: Optional[StrictStr] = Field(None, max_length=MAX_EXEC_COMMAND)
    cwd: Optional[StrictStr] = Field(None, max_length=1024)
    actions: Optional[list] = None

    transfer_id: Optional[StrictStr] = None
    transfer_token: Optional[SecretStr] = Field(None, repr=False)
    path: Optional[StrictStr] = Field(None, max_length=4096)
    expected_size: Optional[conint(strict=True, ge=0, le=10 * 1024 * 1024)] = None
    sha256: Optional[StrictStr] = None

    @root_validator(pre=True)
    def validate_text(cls, values):
        if not isinstance(values, dict):
            return values
        files = values.get('operation') in ('file_download', 'file_upload', 'screenshot')
        if files:
            tid, token = values.get('transfer_id'), values.get('transfer_token')
            try:
                if not isinstance(tid, str) or str(uuid.UUID(tid)) != tid:
                    raise ValueError
            except (ValueError, AttributeError):
                raise ValueError('transfer_id must be a canonical UUID')
            if not isinstance(token, str) or len(token) != 64 or any(c not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_' for c in token):
                raise ValueError('Invalid transfer token')
            path = values.get('path')
            if path is not None and (not isinstance(path, str) or not path.strip() or '\x00' in path):
                raise ValueError('path must be nonblank without NUL')
            if values.get('operation') == 'screenshot' and path is not None:
                raise ValueError('screenshot does not accept a path')
            if values.get('operation') == 'file_upload' and path is None:
                raise ValueError('file_upload requires path')
            sha = values.get('sha256')
            if sha is not None and (not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha)):
                raise ValueError('Invalid sha256')
        elif any(k in values for k in ('transfer_id', 'transfer_token', 'path', 'expected_size', 'sha256')):
            raise ValueError('Transfer fields require a file operation')
        if values.get('operation') == 'notify':
            text = values.get('text')
            # Plain display text; LF/CR/tab are allowed. Reject other controls,
            # bidi formatting and surrogates. Never trim the payload.
            if (not isinstance(text, str) or not text.strip() or len(text) > 2000
                    or any(unicodedata.category(c) in {'Cc', 'Cf', 'Cs'} and c not in '\n\r\t' for c in text)):
                raise ValueError('notify requires 1..2000 nonblank safe text characters')
        elif 'text' in values:
            raise ValueError('text is only allowed for notify')
        if values.get('operation') == 'pointer':
            _check_pointer_actions(values.get('actions'))
            if any(k in values for k in ('command', 'cwd')):
                raise ValueError('command/cwd are only allowed for exec')
            timeout = values.get('timeout', 10)
            if type(timeout) is int and timeout > MAX_POINTER_TIMEOUT:
                raise ValueError(f'pointer timeout must be 1..{MAX_POINTER_TIMEOUT}')
            return values
        if 'actions' in values:
            raise ValueError('actions are only allowed for pointer')
        if values.get('operation') == 'exec':
            command, cwd = values.get('command'), values.get('cwd')
            # Shell text is relayed verbatim. The desktop client owns the
            # execution policy: exec toggle, workspace root, blocked paths.
            if not isinstance(command, str) or not command.strip() or '\x00' in command:
                raise ValueError('exec requires a nonblank command without NUL')
            if cwd is not None and (not isinstance(cwd, str) or not cwd.strip() or '\x00' in cwd):
                raise ValueError('cwd must be nonblank text without NUL')
        else:
            if 'command' in values or ('cwd' in values and not files):
                raise ValueError('command/cwd are only allowed for exec')
            timeout = values.get('timeout', 10)
            if not files and type(timeout) is int and timeout > 30:
                raise ValueError('ping/notify timeout must be 1..30')
        return values


class InternalCommandCreate(CommandCreate):
    user_id: conint(strict=True, gt=0, le=MAX_OWNER_ID)


# Scripts deliberately have no non-atomic fallback. Redis TIME defines all job
# deadlines so separate gateway clocks cannot extend or prematurely expire jobs.
_NOW = "local t=redis.call('TIME'); local now=tonumber(t[1])+tonumber(t[2])/1000000; "
_LIVE = """
local live = redis.call('GET', KEYS[2]) == ARGV[1]
    and redis.call('HGET', KEYS[1], 'session_id') == ARGV[1]
    and redis.call('HGET', KEYS[1], 'revoked') == '0'
    and redis.call('HGET', KEYS[1], 'token_hash') == ARGV[2]
    and redis.call('GET', KEYS[3]) == ARGV[3]
"""
_CREATE = """
redis.call('HSET',KEYS[1],'device_id',ARGV[1],'owner_id',ARGV[2],
    'name',ARGV[3],'platform',ARGV[4],'token_hash',ARGV[5],'revoked','0',
    'created_at',ARGV[6])
redis.call('EXPIRE',KEYS[1],ARGV[7])
redis.call('SET',KEYS[2],ARGV[1],'EX',ARGV[7])
redis.call('SADD',KEYS[3],ARGV[1]); redis.call('EXPIRE',KEYS[3],ARGV[7])
return 1
"""
_CLAIM = """
if redis.call('HGET',KEYS[1],'revoked') ~= '0'
    or redis.call('HGET',KEYS[1],'token_hash') ~= ARGV[2]
    or not redis.call('HGET',KEYS[1],'owner_id')
    or redis.call('GET',KEYS[3]) ~= ARGV[3] then return 0 end
if redis.call('EXISTS',KEYS[2]) == 1 then return 2 end
redis.call('SET',KEYS[2],ARGV[1],'EX',ARGV[4])
redis.call('HSET',KEYS[1],'session_id',ARGV[1])
redis.call('HDEL',KEYS[1],'notify_session','exec_session','files_session','pointer_session')
return 1
"""
_RENEW = _LIVE + """
if not live then return 0 end
redis.call('EXPIRE',KEYS[2],ARGV[4]); return 1
"""
_ADVERTISE = _LIVE + """
if not live then return 0 end
if ARGV[4] == '1' then redis.call('HSET',KEYS[1],'notify_session',ARGV[1])
else redis.call('HDEL',KEYS[1],'notify_session') end
if ARGV[5] == '1' then redis.call('HSET',KEYS[1],'exec_session',ARGV[1])
else redis.call('HDEL',KEYS[1],'exec_session') end
if ARGV[5] == '1' and ARGV[6] == '1' then redis.call('HSET',KEYS[1],'files_session',ARGV[1])
else redis.call('HDEL',KEYS[1],'files_session') end
if ARGV[5] == '1' and ARGV[7] == '1' then redis.call('HSET',KEYS[1],'pointer_session',ARGV[1])
else redis.call('HDEL',KEYS[1],'pointer_session') end
return 1
"""
# Client version from hello, bound to the session like capabilities: a later
# session of an older client (no version) must not inherit a stale value.
_CLIENT_VERSION = _LIVE + """
if not live then return 0 end
if ARGV[4] ~= '' then redis.call('HSET',KEYS[1],'client_version',ARGV[4],'version_session',ARGV[1])
else redis.call('HDEL',KEYS[1],'client_version','version_session') end
return 1
"""
_REVOKE = """
if redis.call('HGET',KEYS[1],'owner_id') ~= ARGV[1] then return 0 end
redis.call('HSET',KEYS[1],'revoked','1')
redis.call('DEL',KEYS[2],KEYS[3]); redis.call('HDEL',KEYS[1],'session_id')
return 1
"""
# Read credentials and session inside the same script as the lease check and
# deletion: an earlier HTTP/list snapshot must never authorize deleting a new
# live session. All dynamic keys come from server-owned Redis state.
_PURGE_OFFLINE = """
if redis.call('HGET',KEYS[1],'owner_id') ~= ARGV[1]
    or redis.call('HGET',KEYS[1],'device_id') ~= ARGV[2] then return 0 end
local session=redis.call('HGET',KEYS[1],'session_id')
local lease=redis.call('GET',KEYS[2])
if lease and lease == session then return 2 end
local digest=redis.call('HGET',KEYS[1],'token_hash')
if digest then redis.call('DEL',ARGV[3] .. 'token:' .. digest) end
if session then
    local pending=ARGV[3] .. 'pending:' .. session
    local ids=redis.call('SMEMBERS',pending)
    for _,id in ipairs(ids) do redis.call('DEL',ARGV[3] .. 'job:' .. id) end
    redis.call('DEL',ARGV[3] .. 'queue:' .. session,pending)
end
redis.call('DEL',KEYS[1],KEYS[2])
redis.call('SREM',KEYS[3],ARGV[2])
return 1
"""
_ENQUEUE = _NOW + _LIVE + """
if not live or redis.call('HGET',KEYS[1],'owner_id') ~= ARGV[4] then return {0} end
if ARGV[11] == 'notify' and redis.call('HGET',KEYS[1],'notify_session') ~= ARGV[1] then return {3} end
if ARGV[11] == 'exec' and redis.call('HGET',KEYS[1],'exec_session') ~= ARGV[1] then return {4} end
if ARGV[11] == 'file_download' or ARGV[11] == 'file_upload' or ARGV[11] == 'screenshot' then
    if redis.call('HGET',KEYS[1],'exec_session') ~= ARGV[1]
        or redis.call('HGET',KEYS[1],'files_session') ~= ARGV[1] then return {5} end
end
if ARGV[11] == 'pointer' and (redis.call('HGET',KEYS[1],'exec_session') ~= ARGV[1]
    or redis.call('HGET',KEYS[1],'pointer_session') ~= ARGV[1]) then return {6} end
if redis.call('SCARD',KEYS[5]) >= tonumber(ARGV[10])
    or redis.call('LLEN',KEYS[4]) >= tonumber(ARGV[10]) then return {2} end
local deadline = now + tonumber(ARGV[6])
redis.call('HSET',KEYS[6],'job_id',ARGV[5],'owner_id',ARGV[4],
    'device_id',ARGV[3],'session_id',ARGV[1],'state','queued',
    'deadline',tostring(deadline),'payload',ARGV[7],'operation',ARGV[11])
redis.call('EXPIRE',KEYS[6],ARGV[8])
redis.call('SADD',KEYS[5],ARGV[5]); redis.call('EXPIRE',KEYS[5],ARGV[9])
redis.call('RPUSH',KEYS[4],ARGV[5]); redis.call('EXPIRE',KEYS[4],ARGV[9])
return {1,tostring(deadline)}
"""
# Pop and validate/mark dispatched in one operation. Keys under the constant
# prefix can only originate in the server-generated queue, never from a frame.
_DISPATCH = _NOW + _LIVE + """
if not live then return {0} end
local id=redis.call('LPOP',KEYS[4]); if not id then return {1} end
local job=ARGV[4] .. id
if redis.call('SISMEMBER',KEYS[5],id) == 0 then return {1} end
local state=redis.call('HGET',job,'state')
local deadline=tonumber(redis.call('HGET',job,'deadline') or '0')
if state ~= 'queued' or deadline <= now
    or redis.call('HGET',job,'session_id') ~= ARGV[1]
    or redis.call('HGET',job,'device_id') ~= ARGV[3] then return {1} end
redis.call('HSET',job,'state','sent')
return {2,id,tostring(deadline),redis.call('HGET',job,'payload')}
"""
_COMPLETE = _NOW + _LIVE + """
if not live or redis.call('SISMEMBER',KEYS[4],ARGV[4]) == 0 then return 0 end
if redis.call('HGET',KEYS[5],'state') ~= 'sent'
    or redis.call('HGET',KEYS[5],'session_id') ~= ARGV[1]
    or redis.call('HGET',KEYS[5],'device_id') ~= ARGV[3]
    or redis.call('HGET',KEYS[5],'owner_id') ~= redis.call('HGET',KEYS[1],'owner_id')
    or tonumber(redis.call('HGET',KEYS[5],'deadline') or '0') <= now then return 0 end
redis.call('HSET',KEYS[5],'state','done','result',ARGV[5]); return 1
"""
_READ = _NOW + _LIVE + """
if redis.call('HGET',KEYS[4],'owner_id') ~= ARGV[4]
    or redis.call('HGET',KEYS[4],'session_id') ~= ARGV[1]
    or redis.call('HGET',KEYS[4],'device_id') ~= ARGV[3] then return {0} end
-- A result committed while live and before its deadline remains deliverable
-- even if the device disconnected immediately afterwards.
if redis.call('HGET',KEYS[4],'state') == 'done' then
    return {1,redis.call('HGET',KEYS[4],'result')} end
if not live then return {0} end
if tonumber(redis.call('HGET',KEYS[4],'deadline') or '0') <= now then return {2} end
return {3}
"""
_CLEAN_JOB = """
redis.call('DEL',KEYS[1]); redis.call('SREM',KEYS[2],ARGV[1])
redis.call('LREM',KEYS[3],0,ARGV[1]); return 1
"""
_DISCONNECT = """
-- Never erase a replacement connection's lease or session field.
if redis.call('GET',KEYS[2]) == ARGV[1] then redis.call('DEL',KEYS[2]) end
if redis.call('HGET',KEYS[1],'session_id') == ARGV[1] then
    redis.call('HDEL',KEYS[1],'session_id','notify_session','exec_session','files_session','pointer_session') end
local ids=redis.call('SMEMBERS',KEYS[3])
for _,id in ipairs(ids) do
    local job=ARGV[2] .. id
    local state=redis.call('HGET',job,'state')
    if state == 'queued' or state == 'sent' then
        redis.call('HSET',job,'state','cancelled') end
end
redis.call('DEL',KEYS[3],KEYS[4]); return 1
"""


class InternalDeviceRoute(APIRoute):
    """No cookie/CSRF checks; bearer-only routes must not be cached either."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            response = await handler(request)
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Pragma'] = 'no-cache'
            return response
        return guarded


class DeviceRoute(APIRoute):
    """CSRF protection for cookie/SSO HTTP callers; never applies to device WS."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            if request.method in {"POST", "DELETE"} and request.headers.get("x-device-bridge") != "1":
                raise HTTPException(403, "X-Device-Bridge: 1 required")
            if request.headers.get("sec-fetch-site") == "cross-site":
                raise HTTPException(403, "Cross-site request rejected")
            origin = request.headers.get("origin")
            if origin:
                parsed = urlsplit(origin)
                expected = urlsplit(str(request.base_url))
                if (parsed.scheme, parsed.netloc) != (expected.scheme, expected.netloc) or parsed.path or parsed.query or parsed.fragment:
                    raise HTTPException(403, "Origin rejected")
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
            return response
        return guarded


class DeviceBridgeService:
    """Factory-local lifecycle only; the injected Redis client stays external."""

    def __init__(self, get_current_user: Callable[..., Any], redis_client: Any):
        self.get_current_user = get_current_user
        self.redis = redis_client
        from .device_transfers import DeviceTransfers
        self.transfers = DeviceTransfers(self)
        self._closing = asyncio.Event()
        # Dedicated trust boundary: no JWT/editor/device token or cookie fallback.
        token = os.getenv('DEVICE_BRIDGE_SERVICE_TOKEN', '')
        self._service_digest = (hashlib.sha256(token.encode()).digest()
                                if 32 <= len(token) <= 512 and token.isascii()
                                and all(33 <= ord(c) <= 126 for c in token) else None)

    async def service_auth(self, request: Request) -> None:
        if self._service_digest is None:
            raise HTTPException(503, 'Device service authentication is not configured')
        headers = request.headers.getlist('authorization')
        parts = headers[0].split(' ') if len(headers) == 1 else []
        if (len(parts) != 2 or parts[0].lower() != 'bearer'
                or not 32 <= len(parts[1]) <= 512
                or not secrets.compare_digest(hashlib.sha256(parts[1].encode()).digest(), self._service_digest)):
            raise HTTPException(401, 'Invalid service credential', headers={'WWW-Authenticate': 'Bearer'})

    async def internal_list(self, user_id: str = Query(..., min_length=1, max_length=19,
                                                     regex=r'^[1-9][0-9]*$')) -> dict[str, Any]:
        if int(user_id) > MAX_OWNER_ID:
            raise HTTPException(422, 'user_id must be a positive signed 64-bit integer')
        return await self._list_devices(user_id)

    async def internal_command(self, device_id: str, body: InternalCommandCreate,
                               request: Request) -> dict[str, Any]:
        return await self._command(device_id, body, request, str(body.user_id))

    async def close(self) -> None:
        """Signal active handlers to stop on their next <=1s lease check."""
        self._closing.set()

    @staticmethod
    def _text(value: Any) -> str:
        return value.decode('utf-8') if isinstance(value, bytes) else str(value)

    @classmethod
    def _mapping(cls, value: Any) -> dict[str, str]:
        return {cls._text(k): cls._text(v) for k, v in value.items()}

    @staticmethod
    def _key(kind: str, identifier: str) -> str:
        return PREFIX + kind + ':' + identifier

    @staticmethod
    def _valid_id(value: Any) -> bool:
        if not isinstance(value, str) or len(value) != 36:
            return False
        try:
            return str(uuid.UUID(value)) == value
        except ValueError:
            return False

    async def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.wait_for(getattr(self.redis, method)(*args, **kwargs), 2)
        except Exception:
            # Do not interpolate exceptions: client exceptions can contain
            # connection credentials, Lua arguments, commands or bearer tokens.
            raise HTTPException(503, 'Device store unavailable') from None

    async def _eval(self, script: str, keys: list[str], *args: Any) -> Any:
        return await self._call('eval', script, len(keys), *keys, *args)

    def _live_keys(self, device_id: str, digest: str) -> list[str]:
        return [self._key('device', device_id), self._key('lease', device_id),
                self._key('token', digest)]

    def _session_keys(self, session: str) -> list[str]:
        return [self._key('queue', session), self._key('pending', session)]

    async def _user(self, request: Request) -> str:
        user = self.get_current_user(request)
        if inspect.isawaitable(user):
            user = await user
        if not isinstance(user, Mapping) or user.get('authenticated') is not True:
            raise HTTPException(401, 'Not authenticated')
        uid = user.get('user_id')
        if isinstance(uid, bool) or not isinstance(uid, (str, int)) or not str(uid).strip() or len(str(uid)) > 256:
            raise HTTPException(401, 'Not authenticated')
        return str(uid)

    def _owner_key(self, owner: str) -> str:
        return self._key('owner', hashlib.sha256(owner.encode()).hexdigest())

    async def _owned(self, device_id: str, owner: str) -> dict[str, str]:
        if not self._valid_id(device_id):
            raise HTTPException(404, 'Device not found')
        device = self._mapping(await self._call('hgetall', self._key('device', device_id)))
        if device.get('owner_id') != owner or device.get('device_id') != device_id:
            raise HTTPException(404, 'Device not found')
        return device

    async def create_device(self, body: DeviceCreate, request: Request) -> dict[str, Any]:
        owner = await self._user(request)
        if not body.name.strip() or not body.platform.strip() or '\x00' in body.name + body.platform:
            raise HTTPException(422, 'name and platform must be nonblank text without NUL')
        device_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(48)
        digest = hashlib.sha256(token.encode()).hexdigest()
        await self._eval(_CREATE, [self._key('device', device_id), self._key('token', digest),
                                  self._owner_key(owner)], device_id, owner, body.name.strip(),
                         body.platform.strip(), digest, str(int(time.time())), TOKEN_TTL)
        return {'device_id': device_id, 'token': token, 'expires_in': TOKEN_TTL}

    async def list_devices(self, request: Request) -> dict[str, Any]:
        return await self._list_devices(await self._user(request))

    async def _list_devices(self, owner: str) -> dict[str, Any]:
        owner_key = self._owner_key(owner)
        devices = []
        latest = await cached_latest_version(self.redis)
        # SSCAN avoids a single unbounded Redis SMEMBERS response. Expired
        # records are pruned without extending the index's lifetime.
        cursor = 0
        seen: set[str] = set()
        while True:
            cursor, ids = await self._call('sscan', owner_key, cursor=cursor, count=100)
            for raw_id in ids:
                device_id = self._text(raw_id)
                if device_id in seen:
                    continue
                seen.add(device_id)
                d = self._mapping(await self._call('hgetall', self._key('device', device_id)))
                if d.get('owner_id') != owner:
                    await self._call('srem', owner_key, device_id)
                    continue
                lease = await self._call('get', self._key('lease', device_id))
                online = bool(lease and self._text(lease) == d.get('session_id'))
                status = 'revoked' if d.get('revoked') == '1' else ('online' if online else 'offline')
                item = {'device_id': device_id, 'name': d['name'], 'platform': d['platform'],
                        'status': status, 'created_at': int(d['created_at'])}
                if online:
                    # Per-session capabilities, advertised by the client hello.
                    caps = ['ping']
                    if d.get('notify_session') == d.get('session_id'):
                        caps.append('notify')
                    if d.get('exec_session') == d.get('session_id'):
                        caps.append('exec')
                    if d.get('files_session') == d.get('session_id') and 'exec' in caps:
                        caps.append('files')
                    if d.get('pointer_session') == d.get('session_id') and 'exec' in caps:
                        caps.append('pointer')
                    item['capabilities'] = caps
                    if d.get('version_session') == d.get('session_id') and d.get('client_version'):
                        item['version'] = d['client_version']
                        if latest is not None:
                            item['update_available'] = bool(update_available(d['client_version'], latest))
                devices.append(item)
            if int(cursor) == 0:
                break
        return {'devices': devices}

    async def revoke_device(self, device_id: str, request: Request,
                            offline_only: bool = False) -> dict[str, Any]:
        owner = await self._user(request)
        if offline_only:
            if not self._valid_id(device_id):
                raise HTTPException(404, 'Device not found')
            code = int(await self._eval(
                _PURGE_OFFLINE,
                [self._key('device', device_id), self._key('lease', device_id),
                 self._owner_key(owner)], owner, device_id, PREFIX))
            if code == 0:
                raise HTTPException(404, 'Device not found')
            if code == 2:
                raise HTTPException(409, 'Device came online')
            return {'device_id': device_id, 'revoked': True}
        d = await self._owned(device_id, owner)
        if not await self._eval(_REVOKE, self._live_keys(device_id, d['token_hash']), owner):
            raise HTTPException(404, 'Device not found')
        return {'device_id': device_id, 'revoked': True}

    async def command(self, device_id: str, body: CommandCreate, request: Request) -> dict[str, Any]:
        return await self._command(device_id, body, request, await self._user(request))

    async def _command(self, device_id: str, body: CommandCreate, request: Request,
                       owner: str) -> dict[str, Any]:
        d = await self._owned(device_id, owner)
        session = d.get('session_id', '')
        if not session or d.get('revoked') != '0' or self._closing.is_set():
            raise HTTPException(409, 'Device is offline')
        live_keys = self._live_keys(device_id, d['token_hash'])
        queue_key, pending_key = self._session_keys(session)
        job_id = str(uuid.uuid4())
        job_key = self._key('job', job_id)
        payload = {'operation': body.operation, 'timeout': body.timeout}
        if body.operation == 'notify':
            payload['text'] = body.text
        elif body.operation == 'exec':
            payload['command'] = body.command
            if body.cwd is not None:
                payload['cwd'] = body.cwd
        elif body.operation == 'pointer':
            payload['actions'] = body.actions
        elif body.operation in ('file_download', 'file_upload', 'screenshot'):
            token = body.transfer_token.get_secret_value()
            await self.transfers.validate_command(body.transfer_id, token, device_id, owner,
                                                  'to_device' if body.operation == 'file_download' else 'from_device')
            payload.update(transfer_id=body.transfer_id, transfer_token=token)
            for field in ('path', 'cwd', 'expected_size', 'sha256'):
                value = getattr(body, field)
                if value is not None:
                    payload[field] = value
        # Cleanup is attempted even if an enqueue response is lost after Redis
        # has applied it. The fallback safety net is bounded key TTLs.
        try:
            result = await self._eval(_ENQUEUE, live_keys + [queue_key, pending_key, job_key],
                                      session, d['token_hash'], device_id, owner, job_id,
                                      body.timeout, json.dumps(payload), body.timeout + 30,
                                      max(150, body.timeout + 60), QUEUE_LIMIT, body.operation)
            code = int(result[0])
            if code == 0:
                raise HTTPException(409, 'Device is offline')
            if code == 3:
                raise HTTPException(409, 'Device does not support notify in this session')
            if code == 5:
                raise HTTPException(409, 'Files or exec are disabled or not supported by this client')
            if code == 4:
                raise HTTPException(409, 'Exec is disabled on this device or not supported by this client')
            if code == 6:
                raise HTTPException(409, 'Pointer control is disabled on this device or not supported by this client')
            if code == 2:
                raise HTTPException(429, 'Device command queue is full')
            local_deadline = time.monotonic() + body.timeout
            while True:
                result = await self._eval(_READ, live_keys + [job_key], session,
                                          d['token_hash'], device_id, owner)
                code = int(result[0])
                if code == 1:
                    return {'job_id': job_id, **json.loads(self._text(result[1]))}
                if code == 0 or self._closing.is_set():
                    raise HTTPException(409, 'Device disconnected or command cancelled')
                if code == 2 or time.monotonic() >= local_deadline:
                    raise HTTPException(504, 'Device command timed out')
                if await request.is_disconnected():
                    raise HTTPException(499, 'Request disconnected')
                await asyncio.sleep(0.1)
        finally:
            # Cancellation must not orphan the job. Shield a finite operation;
            # the helper owns no perpetual cleanup tasks.
            cleanup = asyncio.create_task(self._eval(_CLEAN_JOB, [job_key, pending_key, queue_key], job_id))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await asyncio.gather(cleanup, return_exceptions=True)
                raise
            except HTTPException:
                pass

    async def _authenticate(self, ws: WebSocket) -> tuple[str, str]:
        headers = ws.headers.getlist('authorization')
        # A query is not an authentication fallback, nor is get_current_user.
        if len(headers) != 1:
            raise ValueError('invalid credential')
        parts = headers[0].split(' ')
        if len(parts) != 2 or parts[0].lower() != 'bearer' or len(parts[1]) != 64:
            raise ValueError('invalid credential')
        if any(c not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_' for c in parts[1]):
            raise ValueError('invalid credential')
        digest = hashlib.sha256(parts[1].encode()).hexdigest()
        raw_id = await self._call('get', self._key('token', digest))
        device_id = self._text(raw_id) if raw_id else ''
        if not self._valid_id(device_id):
            raise ValueError('invalid credential')
        return device_id, digest

    async def websocket(self, ws: WebSocket) -> None:
        session = str(uuid.uuid4())
        tasks: list[asyncio.Task] = []
        close_code = 1000
        live_keys: list[str] = []
        queue_key, pending_key = self._session_keys(session)
        try:
            if self._closing.is_set():
                await ws.close(code=1011)
                return
            device_id, digest = await self._authenticate(ws)
            live_keys = self._live_keys(device_id, digest)
            code = int(await self._eval(_CLAIM, live_keys, session, digest, device_id, LEASE_TTL))
            if code != 1:
                raise ValueError('invalid credential or duplicate session')
            # Revalidate after claiming and immediately before accept.
            if not await self._eval(_RENEW, live_keys, session, digest, device_id, LEASE_TTL):
                raise ValueError('revoked')
            await ws.accept()
            send_lock = asyncio.Lock()
            last_pong = time.monotonic()
            nonce: Optional[str] = None

            async def send(value: dict[str, Any]) -> None:
                async with send_lock:
                    await asyncio.wait_for(ws.send_json(value), 0.5)

            # "accepts" tells the client which optional hello fields this gateway
            # understands; older gateways omit it and close 1008 on unknown keys.
            await send({'type': 'hello', 'device_id': device_id, 'session_id': session,
                        'heartbeat_interval': 5, 'accepts': ['version']})

            async def receive() -> int:
                nonlocal last_pong, nonce
                hello_seen = False
                while True:
                    packet = await ws.receive()
                    if packet['type'] == 'websocket.disconnect':
                        return 1000
                    text = packet.get('text')
                    if text is None:
                        return 1008
                    if len(text.encode('utf-8')) > MAX_MESSAGE:
                        return 1009
                    try:
                        msg = json.loads(text)
                    except (ValueError, RecursionError):
                        return 1008
                    if not isinstance(msg, dict):
                        return 1008
                    if msg.get('type') == 'hello':
                        capabilities = msg.get('capabilities')
                        if set(msg) in ({'type', 'protocol', 'capabilities'},
                                        {'type', 'protocol', 'capabilities', 'version'}):
                            client_version = ''
                            if 'version' in msg:
                                client_version = normalize_version(msg['version']) or ''
                                if not client_version:
                                    return 1008
                            if (hello_seen or type(msg.get('protocol')) is not int or msg['protocol'] != 1
                                    or not isinstance(capabilities, list) or len(capabilities) > 16
                                    or any(not isinstance(c, str) or not 1 <= len(c) <= 64 for c in capabilities)):
                                return 1008
                            hello_seen = True
                            if not await self._eval(_ADVERTISE, live_keys, session, digest, device_id,
                                                    int('notify' in capabilities),
                                                    int('exec' in capabilities), int('files' in capabilities),
                                                int('pointer' in capabilities)):
                                return 1008
                            if not await self._eval(_CLIENT_VERSION, live_keys, session, digest,
                                                    device_id, client_version):
                                return 1008
                            continue
                        return 1008
                    if msg.get('type') == 'capabilities':
                        # Mid-session update (desktop exec toggle). Requires hello first.
                        capabilities = msg.get('capabilities')
                        if (not hello_seen or set(msg) != {'type', 'capabilities'}
                                or not isinstance(capabilities, list) or len(capabilities) > 16
                                or any(not isinstance(c, str) or not 1 <= len(c) <= 64 for c in capabilities)):
                            return 1008
                        if not await self._eval(_ADVERTISE, live_keys, session, digest, device_id,
                                                int('notify' in capabilities),
                                                int('exec' in capabilities), int('files' in capabilities),
                                                int('pointer' in capabilities)):
                            return 1008
                        continue
                    if msg.get('type') == 'pong':
                        if set(msg) != {'type', 'nonce'} or nonce is None or msg['nonce'] != nonce:
                            return 1008
                        nonce = None
                        last_pong = time.monotonic()
                        continue
                    if msg.get('type') != 'result' or set(msg) - RESULT_FIELDS:
                        return 1008
                    if msg.get('session_id') != session:
                        return 1008
                    job_id = msg.get('job_id')
                    if (not self._valid_id(job_id)
                            or msg.get('session_id') != session
                            or msg.get('status') not in ('ok', 'error')
                            or not isinstance(msg.get('output'), str)):
                        return 1008
                    if len(msg['output'].encode('utf-8')) > MAX_OUTPUT:
                        return 1009
                    if 'exit_code' in msg and (type(msg['exit_code']) is not int
                                               or not -(2**31) <= msg['exit_code'] < 2**31):
                        return 1008
                    if 'stderr' in msg:
                        if not isinstance(msg['stderr'], str):
                            return 1008
                        if len(msg['stderr'].encode('utf-8')) > MAX_OUTPUT:
                            return 1009
                    if 'truncated' in msg and type(msg['truncated']) is not bool:
                        return 1008
                    if 'duration_ms' in msg and (type(msg['duration_ms']) is not int
                                                 or not 0 <= msg['duration_ms'] < 2**31):
                        return 1008
                    result = {k: msg[k] for k in RESULT_FIELDS - {'type', 'job_id', 'session_id'} if k in msg}
                    accepted = await self._eval(_COMPLETE,
                                                live_keys + [pending_key, self._key('job', job_id)],
                                                session, digest, device_id, job_id, json.dumps(result))
                    if not accepted:
                        await send({'type': 'error', 'error': 'result_not_pending'})

            async def relay() -> int:
                nonlocal nonce
                next_renew = 0.0
                next_ping = 0.0
                while True:
                    now = time.monotonic()
                    if self._closing.is_set():
                        return 1001
                    if now - last_pong >= 15:
                        return 1008
                    if now >= next_renew:
                        if not await self._eval(_RENEW, live_keys, session, digest, device_id, LEASE_TTL):
                            return 1008
                        next_renew = now + 0.5
                    if now >= next_ping and nonce is None:
                        nonce = secrets.token_urlsafe(16)
                        await send({'type': 'ping', 'nonce': nonce})
                        next_ping = now + 5
                    item = await self._eval(_DISPATCH, live_keys + [queue_key, pending_key],
                                            session, digest, device_id, self._key('job', ''))
                    code = int(item[0])
                    if code == 0:
                        return 1008
                    if code == 2:
                        payload = json.loads(self._text(item[3]))
                        await send({'type': 'command', 'job_id': self._text(item[1]),
                                    'session_id': session, 'deadline': float(self._text(item[2])),
                                    **payload})
                    await asyncio.sleep(0.1)

            tasks = [asyncio.create_task(receive()), asyncio.create_task(relay())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                close_code = max(close_code, task.result())
        except ValueError:
            close_code = 1008
        except WebSocketDisconnect:
            close_code = 1000
        except Exception:
            close_code = 1011
        finally:
            for task in tasks:
                task.cancel()
            # Close transport before Redis cleanup: a failed store must never
            # keep a revoked/malformed connection visibly open.
            try:
                await asyncio.wait_for(ws.close(code=close_code), 1)
            except Exception:
                pass
            await asyncio.gather(*tasks, return_exceptions=True)
            # Even a lost claim response might have applied. Cleaning with our
            # random session ID cannot damage the incumbent/newer connection.
            if live_keys:
                try:
                    await self._eval(_DISCONNECT, live_keys[:2] + [pending_key, queue_key],
                                     session, self._key('job', ''))
                except HTTPException:
                    pass


def create_router(get_current_user: Callable[..., Any], redis_client: Any) -> APIRouter:
    """Bind one independent service; never mutates global authentication state."""
    service = DeviceBridgeService(get_current_user, redis_client)
    router = APIRouter(route_class=DeviceRoute)
    router.device_bridge_service = service  # type: ignore[attr-defined]
    # Mount separately, never through DeviceRoute's cookie/CSRF guard. A router
    # dependency authenticates before handlers and never calls get_current_user.
    internal = APIRouter(route_class=InternalDeviceRoute, dependencies=[Depends(service.service_auth)])
    internal.add_api_route('/internal/devices', service.internal_list, methods=['GET'])
    internal.add_api_route('/internal/devices/{device_id}/commands', service.internal_command, methods=['POST'])
    internal.add_api_route('/internal/devices/{device_id}/transfers', service.transfers.create, methods=['POST'])
    internal.add_api_route('/internal/device-transfers/{transfer_id}', service.transfers.internal_put, methods=['PUT'])
    internal.add_api_route('/internal/device-transfers/{transfer_id}', service.transfers.internal_get, methods=['GET'])
    internal.add_api_route('/internal/device-transfers/{transfer_id}', service.transfers.internal_delete, methods=['DELETE'])
    public = APIRouter(route_class=InternalDeviceRoute)
    public.add_api_route('/api/device-transfers/{transfer_id}', service.transfers.public_get, methods=['GET'])
    public.add_api_route('/api/device-transfers/{transfer_id}', service.transfers.public_put, methods=['PUT'])
    router.include_router(public)
    router.internal_router = internal  # type: ignore[attr-defined]
    router.add_api_route('/api/devices', service.create_device, methods=['POST'], status_code=201)
    router.add_api_route('/api/devices', service.list_devices, methods=['GET'])
    router.add_api_route('/api/devices/{device_id}', service.revoke_device, methods=['DELETE'])
    router.add_api_route('/api/devices/{device_id}/commands', service.command, methods=['POST'])
    router.add_api_websocket_route('/api/devices/connect', service.websocket)
    return router
