"""Per-chat model access; ownership and key lookup belong to the agent backend."""
from __future__ import annotations

import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelAccess:
    mode: str = "unavailable"
    model: str | None = None
    locked: frozenset[str] = frozenset()
    keyless_label: str | None = None

    def allows(self, model: str) -> bool:
        return (self.mode != "unavailable" and model not in self.locked
                and (self.mode != "keyless" or model == self.model))

    def explanation(self) -> str:
        if self.mode == "unavailable":
            return "Не удалось проверить доступ к моделям. Попробуйте позже; настройка не изменена."
        label = (self.keyless_label or self.model or "доступная модель")[:40]
        return (f"Без ключа Cloud.ru доступна только {label}. "
                "Переключите модель: /start → Модель, или добавьте ключ: "
                "/start → Ключи API (в личке). Настройка не изменена.")


def _parse_access(data: dict) -> ModelAccess:
    mode = data["mode"]
    if mode not in {"off", "user", "admin", "keyless"}:
        raise ValueError("Invalid access mode")
    if data["keyless"] is not (mode == "keyless"):
        raise ValueError("Inconsistent keyless mode")
    locked = data["locked"]
    if not isinstance(locked, list) or not all(isinstance(t, str) and t for t in locked):
        raise ValueError("Invalid locked models")
    model = data.get("model")
    label = data.get("keyless_label")
    if model is not None and not isinstance(model, str):
        raise ValueError("Invalid model")
    if label is not None and not isinstance(label, str):
        raise ValueError("Invalid label")
    if mode == "keyless" and (not model or model in locked):
        raise ValueError("Missing available keyless model")
    return ModelAccess(mode, model, frozenset(locked), label)


async def fetch_access(agent_url: str, messenger: str, chat_id: str | int, *,
                       transport: httpx.AsyncBaseTransport | None = None) -> ModelAccess:
    # Never pass the messenger actor ID as a web user_id, even for private chats.
    try:
        async with httpx.AsyncClient(timeout=3.0, transport=transport) as client:
            response = await client.get(
                f"{agent_url.rstrip('/')}/internal/model-access",
                params={"messenger": messenger, "chat_id": str(chat_id)},
            )
            response.raise_for_status()
            return _parse_access(response.json())
    except Exception as exc:
        log.warning("model access (%s): %s", messenger, type(exc).__name__)
        return ModelAccess()
