"""chats_service/app/avatars.py: нормализация картинки и ручки на фейковом пуле и OBS."""
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import avatars

PIL = pytest.importorskip("PIL.Image")


def img(w, h, fmt="JPEG", mode="RGB", exif_orient=None):
    b = io.BytesIO()
    im = PIL.new(mode, (w, h), (200, 30, 30, 120) if mode == "RGBA" else (200, 30, 30))
    # левая половина синяя: по ней проверяем поворот по EXIF
    im.paste((20, 40, 220) if mode == "RGB" else (20, 40, 220, 255), (0, 0, w // 2, h))
    kw = {}
    if exif_orient:
        ex = PIL.Exif(); ex[0x0112] = exif_orient; kw["exif"] = ex.tobytes()
    im.save(b, fmt, **kw)
    return b.getvalue()


def test_normalize_square_webp_512_without_exif():
    out = PIL.open(io.BytesIO(avatars.normalize(img(1600, 900, exif_orient=1))))
    assert out.format == "WEBP" and out.size == (512, 512)
    assert "exif" not in out.info


def test_normalize_small_kept_and_alpha():
    out = PIL.open(io.BytesIO(avatars.normalize(img(200, 300, "PNG", "RGBA"))))
    assert out.size == (200, 200) and out.mode == "RGBA"


def test_normalize_exif_rotation():
    # 6 = повернуть на 90° по часовой: синяя левая половина уходит наверх
    out = PIL.open(io.BytesIO(avatars.normalize(img(800, 400, exif_orient=6)))).convert("RGB")
    assert out.size == (400, 400)
    top, bottom = out.getpixel((200, 30)), out.getpixel((200, 370))
    assert top[2] > 150 and bottom[0] > 150


@pytest.mark.parametrize("raw,msg", [
    (b"not an image", "Не удалось открыть"),
    (None, "128"),
    ("bmp", "JPG, PNG"),
])
def test_normalize_rejects(raw, msg):
    if raw is None:
        raw = img(100, 400)
    elif raw == "bmp":
        raw = img(300, 300, "BMP")
    with pytest.raises(ValueError, match=msg):
        avatars.normalize(raw)


def test_parse_ids():
    assert avatars.parse_ids("3, 1,3,,0") == [3, 1]
    with pytest.raises(Exception):
        avatars.parse_ids("1,x")
    with pytest.raises(Exception):
        avatars.parse_ids(",".join(str(i) for i in range(1, 102)))


class Conn:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, sql, *a):
        if sql.lstrip().startswith("INSERT"):
            uid, key, sha, size = a
            self.rows[uid] = {"user_id": uid, "obs_key": key, "sha": sha}
        elif sql.lstrip().startswith("DELETE"):
            self.rows.pop(a[0], None)

    async def fetch(self, sql, ids):
        return [self.rows[i] for i in ids if i in self.rows]

    async def fetchval(self, sql, uid, sha):
        r = self.rows.get(uid)
        return r["obs_key"] if r and r["sha"] == sha else None


class Pool:
    def __init__(self):
        self.rows = {}

    def acquire(self):
        pool = self

        class Ctx:
            async def __aenter__(self):
                return Conn(pool.rows)

            async def __aexit__(self, *a):
                return False
        return Ctx()


@pytest.fixture
def client(monkeypatch):
    store = {}

    async def up(key, body, content_type=None, cache_control=None):
        store[key] = (body, content_type, cache_control)
        return key

    async def down(key):
        return store.get(key, (None,))[0]
    monkeypatch.setattr(avatars.obs_file_storage, "upload_bytes", up)
    monkeypatch.setattr(avatars.obs_file_storage, "download_bytes", down)
    pool = Pool()
    avatars.bind(pool)
    app = FastAPI(); app.include_router(avatars.router)
    yield TestClient(app), store, pool
    avatars.bind(None)


def test_upload_list_image_delete(client):
    c, store, pool = client
    r = c.post("/avatars/56", content=img(900, 700), headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    sha = url.rsplit("/", 1)[1][:-5]
    assert url == f"/api/avatars/56/{sha}.webp" and len(sha) == 10
    key = f"catchpm/avatars/56/{sha}.webp"
    assert store[key][1] == "image/webp" and "immutable" in store[key][2]
    assert pool.rows[56]["obs_key"] == key

    assert c.get("/avatars?ids=56,12").json() == {"avatars": {"56": {"url": url}}}
    im = c.get(f"/avatars/56/{sha}.webp")
    assert im.status_code == 200 and im.headers["content-type"] == "image/webp" and "immutable" in im.headers["cache-control"]
    assert c.get("/avatars/56/0000000000.webp").status_code == 404     # старый sha
    assert c.get("/avatars/56/..%2Fx.webp").status_code == 404

    # новое фото → новый адрес, старый больше не отдаётся
    url2 = c.post("/avatars/56", content=img(400, 400, "PNG"), headers={"Content-Type": "image/png"}).json()["url"]
    assert url2 != url and c.get(url.replace("/api", "")).status_code == 404

    assert c.delete("/avatars/56").json() == {"ok": True}
    assert c.get("/avatars?ids=56").json() == {"avatars": {}}


def test_upload_errors(client, monkeypatch):
    c, store, _ = client
    assert c.post("/avatars/56", content=b"").status_code == 400
    r = c.post("/avatars/56", content=img(64, 64))
    assert r.status_code == 400 and "128" in r.json()["detail"]
    monkeypatch.setattr(avatars, "MAX_BYTES", 1000)
    assert c.post("/avatars/56", content=img(900, 900)).status_code == 413
    monkeypatch.setattr(avatars, "MAX_BYTES", 10 << 20)

    async def fail(*a, **k):
        return None
    monkeypatch.setattr(avatars.obs_file_storage, "upload_bytes", fail)
    assert c.post("/avatars/56", content=img(300, 300)).status_code == 502
    assert c.post("/avatars/0", content=img(300, 300)).status_code == 400


def test_upload_and_delete_notify_others(client, monkeypatch):
    """Смена/удаление фото уходит событием avatar в комнату global (её слушают все вкладки)."""
    from app import group_chat
    sent = []
    monkeypatch.setattr(group_chat, "_broadcast_event", lambda room, ev, *a: sent.append((room, ev)))
    c, _, _ = client
    url = c.post("/avatars/56", content=img(300, 300), headers={"Content-Type": "image/jpeg"}).json()["url"]
    sha = url.rsplit("/", 1)[1][:-5]
    assert c.delete("/avatars/56").status_code == 200
    assert sent == [("global", {"event": "avatar", "user_id": 56, "sha": sha}),
                    ("global", {"event": "avatar", "user_id": 56, "sha": None})]


def test_notify_failure_does_not_break_upload(client, monkeypatch):
    from app import group_chat

    def boom(*a):
        raise RuntimeError("kafka down")
    monkeypatch.setattr(group_chat, "_broadcast_event", boom)
    c, _, pool = client
    r = c.post("/avatars/56", content=img(300, 300), headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 200 and 56 in pool.rows
