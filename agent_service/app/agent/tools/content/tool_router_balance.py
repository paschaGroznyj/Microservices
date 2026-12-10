"""Read-only RouterAI account balance using the current user's media key."""
import json
import math

import httpx
from langchain_core.tools import tool

from ...core.agent_provider import get_router_api_config
from ...core.user_secrets import resolve_router_api_key


def make_check_router_balance_tool(agent):
    @tool
    async def check_router_balance() -> str:
        """Read the RouterAI account balance with the current user's configured API key.

        Free read-only GET /credits; does not generate media or spend credits.
        Uses the same personal key as media tools (profile for web, chat-specific
        key for Telegram/MAX); only admins may fall back to the server key.
        No key argument: never ask the user to paste a secret into this chat.
        Returns the account balance in credits, NOT the API key's spending limit
        or remaining quota. The API does not specify a currency; do not assume
        rubles or dollars. Missing/invalid keys and network failures return errors.
        """
        try:
            api_key, key_error = await resolve_router_api_key(agent)
        except Exception:
            return 'check_router_balance error: unable to load the configured key.'
        if key_error:
            return f'check_router_balance error: {key_error}'
        if not api_key:
            return 'check_router_balance error: RouterAI key is not configured. Add it in profile settings.'
        api_key = api_key.strip()
        if not api_key or not api_key.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in api_key):
            return 'check_router_balance error: configured RouterAI key has an invalid format.'
        base_url = (get_router_api_config().get('base_url') or 'https://routerai.ru/api/v1').rstrip('/')
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
                response = await client.get(
                    f'{base_url}/credits',
                    headers={'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'},
                )
            if response.status_code in (401, 403):
                return 'check_router_balance error: RouterAI rejected the key or access (HTTP %s). Check the key in profile settings.' % response.status_code
            if response.status_code == 429:
                return 'check_router_balance error: RouterAI rate limit (HTTP 429). Try again later.'
            if response.status_code != 200:
                return f'check_router_balance error: RouterAI returned HTTP {response.status_code}.'
            payload = response.json()
            credits = payload['data']['credits']
            if isinstance(credits, bool) or not isinstance(credits, (int, float)) or not math.isfinite(credits):
                raise ValueError('invalid credits')
        except httpx.TimeoutException:
            return 'check_router_balance error: RouterAI request timed out. Try again later.'
        except httpx.RequestError:
            return 'check_router_balance error: unable to reach RouterAI. Try again later.'
        except (ValueError, KeyError, TypeError, OverflowError):
            return 'check_router_balance error: unexpected RouterAI balance response.'
        # Never return raw provider bodies, headers, or exception text: they may
        # contain credentials. Only the documented numeric balance is exposed.
        return json.dumps({'credits': credits, 'scope': 'account_balance', 'currency': None}, ensure_ascii=False)

    return check_router_balance
