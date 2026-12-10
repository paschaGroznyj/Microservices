"""Клинер generated_files: файлы по TTL и опустевшие папки любой вложенности."""
import os
import time

from agent.core import obs_file_storage as obs

OLD = time.time() - 24 * 3600


def _old(p):
    os.utime(p, (OLD, OLD))


def test_nested_dirs_removed_in_one_pass(tmp_path):
    f = tmp_path / "ws123" / "output" / "deck.pptx"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"x")
    _old(f)
    assert obs._sweep_dir(str(tmp_path), 30 * 60) == 1
    assert not (tmp_path / "ws123").exists()
    assert tmp_path.is_dir()


def test_old_empty_dirs_removed_any_name(tmp_path):
    for rel in ("run_abc", "chat-1/sub", "_img_keys"):
        d = tmp_path / rel
        d.mkdir(parents=True)
        _old(d)
    _old(tmp_path / "chat-1")
    obs._sweep_dir(str(tmp_path), 30 * 60)
    assert list(tmp_path.iterdir()) == []


def test_fresh_empty_dir_kept(tmp_path):
    d = tmp_path / "just_made"
    d.mkdir()
    obs._sweep_dir(str(tmp_path), 30 * 60)
    assert d.is_dir()


def test_dir_with_live_file_kept(tmp_path):
    d = tmp_path / "run1"
    d.mkdir()
    (d / "new.txt").write_text("x")
    old = d / "old.txt"
    old.write_text("x")
    _old(old)
    _old(d)
    assert obs._sweep_dir(str(tmp_path), 30 * 60) == 1
    assert sorted(p.name for p in d.iterdir()) == ["new.txt"]
