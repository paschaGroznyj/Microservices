"""Сеть до api.telegram.org: тёплый пул соединений и замеры времени.

Новое TLS-соединение до Telegram с нашего сервера стоит ~1,4 с, запрос в уже
открытом соединении ~0,3 с. Поэтому:
- keepalive_expiry у пула httpx поднят с 5 с (дефолт) до TG_KEEPALIVE_SEC;
- keep_warm раз в TG_KEEPWARM_SEC шлёт getMe, чтобы простаивающее соединение
  не закрыли ни httpx, ни сетевое оборудование по пути;
- StepTimer пишет в лог, сколько занял каждый шаг обработчика.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time

import httpx
from telegram.request import HTTPXRequest

log = logging.getLogger("tg_net")

TG_KEEPALIVE_SEC = float(os.getenv("TG_KEEPALIVE_SEC", "300"))
TG_KEEPWARM_SEC = float(os.getenv("TG_KEEPWARM_SEC", "25"))  # 0 = выключено
POOL_SIZE = 256  # как дефолт PTB


def build_request(**timeouts) -> HTTPXRequest:
    """HTTPXRequest с долгим keep-alive. timeouts: connect/read/write/pool_timeout."""
    limits = httpx.Limits(
        max_connections=POOL_SIZE,
        max_keepalive_connections=32,
        keepalive_expiry=TG_KEEPALIVE_SEC,
    )
    return HTTPXRequest(connection_pool_size=POOL_SIZE,
                        httpx_kwargs={"limits": limits}, **timeouts)


async def ping(bot) -> float:
    """Один getMe, возвращает время в мс (для прогрева и диагностики)."""
    t0 = time.perf_counter()
    await bot.get_me()
    return (time.perf_counter() - t0) * 1000


async def keep_warm(bot, interval: float = TG_KEEPWARM_SEC, slow_ms: float = 900) -> None:
    """Фоновый цикл: держит соединение пула ответов открытым.

    Ping дольше slow_ms почти всегда значит, что соединение открывалось заново:
    это пишем в INFO, остальное в DEBUG.
    """
    if interval <= 0:
        return
    while True:
        await asyncio.sleep(interval)
        try:
            ms = await ping(bot)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # сеть моргнула: попробуем на следующем круге
            log.warning("tg keep-warm fail: %s", e)
            continue
        (log.info if ms > slow_ms else log.debug)("tg keep-warm getMe %.0f ms", ms)


class StepTimer:
    """t = StepTimer(); ...; t.mark("settings"); ...; t.summary() → 'settings=12 total=15'."""

    def __init__(self):
        self._t0 = self._last = time.perf_counter()
        self.steps: list[tuple[str, float]] = []

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self.steps.append((name, (now - self._last) * 1000))
        self._last = now

    def total_ms(self) -> float:
        return (self._last - self._t0) * 1000

    def summary(self) -> str:
        parts = [f"{n}={ms:.0f}" for n, ms in self.steps]
        parts.append(f"total={self.total_ms():.0f}")
        return " ".join(parts) + " ms"


class CallbackAnswer:
    """answerCallbackQuery без ожидания: запрос уходит в фоне, параллельно с editMessageText.

    Раньше обработчик кнопки ждал answer (~0,55 с) и только потом менял меню
    (ещё ~0,55 с). Порядок для Telegram не важен: часики снимаются, когда
    answer дошёл. Вызывающий обязан в конце дождаться wait().
    """

    def __init__(self, query):
        self._query = query
        self._task: asyncio.Task | None = None
        self.ms: float | None = None

    @property
    def called(self) -> bool:
        return self._task is not None

    async def __call__(self, *args, **kwargs) -> None:
        if self._task is not None:  # Telegram принимает ответ на callback один раз
            return
        self._task = asyncio.create_task(self._send(args, kwargs))

    async def _send(self, args, kwargs) -> None:
        t0 = time.perf_counter()
        try:
            await self._query.answer(*args, **kwargs)
        except Exception as e:  # протухший query и т.п. не должен ронять обработчик
            log.debug("answerCallbackQuery failed: %s", e)
        finally:
            self.ms = (time.perf_counter() - t0) * 1000

    async def wait(self) -> None:
        if self._task is not None:
            await self._task
