"""Authenticated main/Sigma proxy for a web chat's persistent mini-agent."""
from typing import Callable, Literal
import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

router = APIRouter()
_get_client: Callable | None = None
_get_user: Callable | None = None
_chats_url = ''


def bind(*, get_client: Callable, get_user: Callable, chats_url: str):
    global _get_client, _get_user, _chats_url
    _get_client, _get_user, _chats_url = get_client, get_user, chats_url.rstrip('/')


class MiniAgentPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mini_agent_type: Literal['mint', 'purple', 'pink', 'blue', 'green', 'peach', 'yellow', 'teal'] | None = None
    mini_agent_name: str | None = Field(default=None, strict=True, min_length=1, max_length=32, pattern=r'^[A-Za-z][A-Za-z0-9]{0,31}$')

    @model_validator(mode='after')
    def not_empty(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError('Provide a name and/or a form; null is not allowed')
        # Python/JS anchors can accept a trailing newline; use fullmatch at this trust boundary.
        if self.mini_agent_name is not None:
            import re
            if re.fullmatch(r'[A-Za-z][A-Za-z0-9]{0,31}', self.mini_agent_name) is None:
                raise ValueError('One ASCII Latin word, up to 32 characters')
        return self


@router.post('/api/chats/{chat_id}/mini-agent')
async def update_mini_agent(chat_id: str, request: Request):
    user = await _get_user(request)
    if not user or user.get('user_id') is None:
        raise HTTPException(status_code=401, detail='Not authenticated')
    try:
        body = MiniAgentPatch.model_validate(await request.json())
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail='Invalid mini-agent name or form')
    try:
        upstream = await _get_client().post(
            f'{_chats_url}/chat/mini-agent',
            json={'chat_id':chat_id, 'user_id':int(user['user_id']), **body.model_dump(exclude_unset=True)},
            timeout=20.0,
        )
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail='Chats service unavailable')
    return Response(content=upstream.content, status_code=upstream.status_code,
                    media_type='application/json', headers={'Cache-Control':'no-store'})
