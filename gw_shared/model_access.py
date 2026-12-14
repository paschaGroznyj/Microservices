"""Trusted access context for web and messenger model catalog requests."""
import httpx
from fastapi import HTTPException


async def access_params(request, user, client, chats_url):
    messenger = request.query_params.get("messenger")
    chat_id = request.query_params.get("chat_id")
    if messenger is None and chat_id is None:
        return {"user_id": str(user["user_id"])}
    if messenger not in {"tg", "max"} or not chat_id or not chat_id.strip():
        raise HTTPException(status_code=400, detail="messenger and chat_id are required together")
    chat_id = chat_id.strip()
    try:
        result = await client.get(
            f"{chats_url}/{messenger}/chats",
            params={"added_by_user_id": user["user_id"]}, timeout=10.0,
        )
        result.raise_for_status()
        chats = result.json()["chats"]
        if not isinstance(chats, list):
            raise ValueError("Invalid chat list")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(status_code=502, detail="Chat ownership unavailable")
    if not any(isinstance(c, dict) and str(c.get("chat_id")) == chat_id for c in chats):
        raise HTTPException(status_code=403, detail="Чат не принадлежит вам")
    return {"messenger": messenger, "chat_id": chat_id}


async def fetch_access(request, user, client, chats_url, agent_url):
    params = await access_params(request, user, client, chats_url)
    try:
        result = await client.get(f"{agent_url}/internal/model-access", params=params, timeout=5.0)
        result.raise_for_status()
        data = result.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid access response")
        return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Model access unavailable")
