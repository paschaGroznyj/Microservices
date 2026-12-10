from unittest.mock import AsyncMock

import pytest

from app.core import generated_images as gi


class Pool:
    def __init__(self, row):
        self.row = row
        self.fetchrow = AsyncMock(return_value=row)


@pytest.mark.asyncio
async def test_legacy_blob():
    data, n = await gi.load_bytes(Pool({"obs_key": None, "n": 3, "image_data": b"OLD"}), "k")
    assert (data, n) == (b"OLD", 3)


@pytest.mark.asyncio
async def test_obs_then_agent(monkeypatch):
    monkeypatch.setattr(gi, "_from_obs", AsyncMock(return_value=b"OBS"))
    agent = AsyncMock(return_value=b"AG")
    monkeypatch.setattr(gi, "_from_agent", agent)
    row = {"obs_key": "catchpm/c/_img_keys__gi_k.png", "n": 3, "image_data": None}
    assert await gi.load_bytes(Pool(row), "k") == (b"OBS", 3)
    agent.assert_not_awaited()
    monkeypatch.setattr(gi, "_from_obs", AsyncMock(return_value=None))
    assert await gi.load_bytes(Pool(row), "k") == (b"AG", 2)


@pytest.mark.asyncio
async def test_too_big_skips_download(monkeypatch):
    obs = AsyncMock()
    monkeypatch.setattr(gi, "_from_obs", obs)
    row = {"obs_key": "x", "n": 100, "image_data": None}
    assert await gi.load_bytes(Pool(row), "k", max_bytes=10) == (None, 100)
    obs.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing():
    assert await gi.load_bytes(Pool(None), "k") == (None, None)
    assert await gi.load_bytes(Pool(None), "") == (None, None)
