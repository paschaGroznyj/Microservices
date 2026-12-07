"""
Каталог моделей агента для меню /start в мессенджерах.

Список и подписи берутся из agent_service GET /internal/models (models_config.yaml),
доступность — из GET /internal/providers_status. Меню строятся синхронно по
снимку `snapshot()`, поэтому перед показом раздела «Модель» вызывай
`await refresh()`. Если agent_service недоступен, остаётся прошлый снимок,
а до первого удачного ответа — DEFAULT_MODELS.

Файл одинаковый в telegram_service/app и max_service/app: у сервисов разные
контексты сборки, общий пакет им не подключить.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelItem:
    id: str                  # тег модели = agent_model в настройках чата
    label: str               # подпись в меню
    up: bool | None = None   # None — статус неизвестен (не успели проверить)


DEFAULT_MODEL = "coder"
DEFAULT_MODELS: tuple[ModelItem, ...] = (
    ModelItem("coder", "GPT"),
    ModelItem("designer", "Claude"),
    ModelItem("universal", "GLM"),
    ModelItem("gemini", "Gemini"),
)


def _parse_catalog(data: dict) -> tuple[list[ModelItem], str]:
    items: list[ModelItem] = []
    for m in data.get("models") or []:
        if not isinstance(m, dict):
            continue
        tag = str(m.get("id") or "").strip()
        if not tag:
            continue
        items.append(ModelItem(tag, str(m.get("label") or tag)))
    default = str(data.get("default_model") or "").strip()
    if items and default not in {i.id for i in items}:
        default = items[0].id
    return items, default or DEFAULT_MODEL


def _parse_status(data: dict) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for tag, item in (data.get("providers") or {}).items():
        if isinstance(item, dict) and "up" in item:
            out[str(tag)] = bool(item["up"])
    return out


class ModelsCatalog:
    def __init__(
        self,
        agent_url: str,
        *,
        catalog_ttl: float = 300.0,
        timeout: float = 3.0,
        status_timeout: float = 2.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._url = agent_url.rstrip("/")
        self._ttl = catalog_ttl
        self._timeout = timeout
        self._status_timeout = status_timeout
        self._transport = transport
        self._items: list[ModelItem] = list(DEFAULT_MODELS)
        self._default = DEFAULT_MODEL
        self._loaded_at = 0.0

    # ── синхронные чтения снимка (для билдеров меню и сводки) ──
    def snapshot(self) -> list[ModelItem]:
        return list(self._items)

    @property
    def default(self) -> str:
        return self._default

    def ids(self) -> list[str]:
        return [i.id for i in self._items]

    def label(self, tag: str | None) -> str:
        tag = tag or self._default
        for i in self._items:
            if i.id == tag:
                return i.label
        return tag

    # ── сеть ──
    async def _get(self, path: str, timeout: float) -> dict:
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as c:
            r = await c.get(f"{self._url}{path}")
            r.raise_for_status()
            return r.json()

    async def _load_catalog(self) -> None:
        if self._loaded_at and time.monotonic() - self._loaded_at < self._ttl:
            return
        try:
            items, default = _parse_catalog(await self._get("/internal/models", self._timeout))
        except Exception as e:  # агент лежит / таймаут / мусор: живём на прошлом снимке
            log.warning("models catalog: %s", e)
            return
        if items:
            up = {i.id: i.up for i in self._items}
            self._items = [replace(i, up=up.get(i.id)) for i in items]
            self._default = default
            self._loaded_at = time.monotonic()

    async def _load_status(self) -> None:
        # Без force: агент сам кэширует статус (_PROVIDERS_TTL). На холодном кэше
        # пинг длится до 20 с, поэтому не ждём и показываем меню без отметок.
        try:
            status = _parse_status(await self._get("/internal/providers_status", self._status_timeout))
        except Exception as e:
            log.info("providers status: %s", e)
            status = {}
        self._items = [replace(i, up=status.get(i.id)) for i in self._items]

    async def refresh(self, with_status: bool = True) -> list[ModelItem]:
        await self._load_catalog()
        if with_status:
            await self._load_status()
        return self.snapshot()

    async def is_known(self, tag: str) -> bool:
        await self._load_catalog()
        return tag in self.ids()


def item_label(item: ModelItem) -> str:
    """«GPT» или «GPT · недоступна» для упавшей."""
    tail = " \u00b7 недоступна" if item.up is False else ""
    return f"{item.label}{tail}"


def button_text(item: ModelItem, current: str | None) -> str:
    """«✓ GPT» для выбранной, «GPT · недоступна» для упавшей."""
    mark = "\u2713 " if item.id == current else ""
    return f"{mark}{item_label(item)}"
