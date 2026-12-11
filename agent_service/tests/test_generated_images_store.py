"""generated_images: бинарник в OBS, в БД метаданные + obs_key."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.core import generated_images as gs
from agent.core import obs_file_storage as obs
from agent.tools.content import tool_generate_image as tgi


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "CACHE_DIR", str(tmp_path))
    return tmp_path


def _pool(row=None):
    conn = SimpleNamespace(fetchrow=AsyncMock(return_value=row))
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    return pool, conn


@pytest.mark.asyncio
async def test_store_writes_img_keys_and_uploads(cache, monkeypatch):
    up = AsyncMock(return_value="catchpm/c1/_img_keys__gi_k1.png")
    monkeypatch.setattr(obs, "upload_user_file", up)
    key = await gs.store(b"PNG", "k1", ".png", "c1")
    assert key == "catchpm/c1/_img_keys__gi_k1.png"
    assert (cache / "gi_k1.png").read_bytes() == b"PNG"
    assert up.await_args.args == (str(cache / "gi_k1.png"), "c1")


@pytest.mark.asyncio
async def test_row_bytes_order(cache, monkeypatch):
    get = AsyncMock(return_value=(b"FROM_OBS", None))
    monkeypatch.setattr(obs, "get_object_bytes", get)
    # старая запись: image_data
    assert await gs.row_bytes({"image_data": b"OLD", "obs_key": None}) == b"OLD"
    # локальная копия в _img_keys
    (cache / "gi_k2.png").write_bytes(b"LOCAL")
    assert await gs.row_bytes({"image_data": None, "obs_key": "catchpm/c/_img_keys__gi_k2.png"}) == b"LOCAL"
    get.assert_not_awaited()
    # иначе OBS
    assert await gs.row_bytes({"image_data": None, "obs_key": "catchpm/c/_img_keys__gi_k3.png"}) == b"FROM_OBS"
    # нет ни того, ни другого
    assert await gs.row_bytes({"image_data": None, "obs_key": None}) is None


@pytest.mark.asyncio
async def test_row_bytes_obs_error(cache, monkeypatch):
    monkeypatch.setattr(obs, "get_object_bytes", AsyncMock(return_value=(None, "404")))
    assert await gs.row_bytes({"image_data": None, "obs_key": "catchpm/c/x"}) is None


def _agent(pool):
    ctx = {"chat_id": "c1", "user_id": 56, "message_id": "m1"}
    return SimpleNamespace(db=SimpleNamespace(pool=pool), _ctx_get=lambda k, d=None: ctx.get(k, d))


async def _persist(agent):
    return await tgi._persist_generated_image(
        agent, raw=b"IMG", ext=".png", fname="generated_0.png", prompt="p",
        model="m", aspect_ratio="1:1", temperature=0.4)


@pytest.mark.asyncio
async def test_persist_no_blob_in_db(cache, monkeypatch):
    monkeypatch.setattr(obs, "upload_user_file", AsyncMock(return_value="catchpm/c1/_img_keys__gi_x.png"))
    pool, conn = _pool({"id": 7, "image_key": "x"})
    new_id, _ = await _persist(_agent(pool))
    args = conn.fetchrow.await_args.args
    assert new_id == 7
    assert args[11] == "catchpm/c1/_img_keys__gi_x.png"  # obs_key
    assert args[12] is None                               # image_data
    assert args[13] == 3                                  # byte_size


@pytest.mark.asyncio
async def test_persist_falls_back_to_blob_when_obs_down(cache, monkeypatch):
    monkeypatch.setattr(obs, "upload_user_file", AsyncMock(side_effect=RuntimeError("down")))
    pool, conn = _pool({"id": 8, "image_key": "y"})
    await _persist(_agent(pool))
    args = conn.fetchrow.await_args.args
    assert args[11] is None and args[12] == b"IMG"


def test_find_generated_image_removed():
    from agent.core import settings
    assert not hasattr(tgi, "make_find_generated_image_tool")
    flat = set().union(*settings.TOOLS_SETTINGS.values()) | settings.UNIVERSAL_TOOLS
    assert "find_generated_image" not in flat
