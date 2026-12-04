"""Вложения для Telegram: крупные файлы (и картинки) не идут в Kafka как base64."""
import base64
import json
import pathlib

from agent.common.tg_files import (
    TG_MAX_FILE, file_url_for, strip_inline_files, tg_file_payload,
)

MAIN = pathlib.Path(__file__).resolve().parents[1] / "app" / "main.py"


def _file(tmp_path, name, size):
    p = tmp_path / name
    p.write_bytes(b"\x89PNG" + b"0" * (size - 4))
    return str(p), size


def test_small_image_inline(tmp_path):
    path, size = _file(tmp_path, "a.png", 10_000)
    out = tg_file_payload(path, size, -100, limit=700 * 1024)
    assert base64.b64decode(out["file_b64"]) == pathlib.Path(path).read_bytes()
    assert "file_url" not in out


def test_large_image_goes_by_url(tmp_path):
    # кейс 04.12: PNG 4910435 байт, base64 ~6.5 МБ → MessageSizeTooLargeError
    path, size = _file(tmp_path, "pm_weekly.png", 4_910_435)
    out = tg_file_payload(path, size, "-1004313379449", limit=700 * 1024)
    assert "file_b64" not in out
    assert out["file_url"] == file_url_for(path, "-1004313379449")
    assert "chat_id=-1004313379449" in out["file_url"]
    assert len(json.dumps(out)) < 1024 * 1024


def test_over_tg_limit_skipped(tmp_path):
    path, _ = _file(tmp_path, "big.png", 10)
    assert tg_file_payload(path, TG_MAX_FILE + 1, 1) == {}


def test_strip_inline_files():
    files = [
        {"name": "d.png", "path": "/tmp/d.png", "kind": "image", "file_b64": "AAAA"},
        {"name": "g.png", "kind": "image", "image_key": "k1", "file_b64": "AAAA"},
        {"name": "x.bin", "kind": "file", "file_b64": "AAAA"},
        {"name": "u.pdf", "path": "/tmp/u.pdf", "file_url": "/web/file?path=x"},
    ]
    out, lost = strip_inline_files(files, 7)
    assert all("file_b64" not in f for f in out)
    assert out[0]["file_url"] == file_url_for("/tmp/d.png", 7)
    assert out[1]["image_key"] == "k1"
    assert out[3]["file_url"] == "/web/file?path=x"
    assert lost == 1
    assert files[0]["file_b64"] == "AAAA"  # исходный список не меняется


def test_main_has_no_image_only_b64_branch():
    src = MAIN.read_text(encoding="utf-8")
    assert 'elif entry.get("kind") == "image" and _size <= 20 * 1024 * 1024' not in src
    assert "tg_file_payload(_fpath, _size, chat_id)" in src
    assert "except MessageSizeTooLargeError" in src
