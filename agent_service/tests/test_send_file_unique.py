"""send_file_to_user: у каждой отправки по paths свой uid и свой ключ OBS."""
import asyncio
import os

import pytest

from agent.core import obs_file_storage as obs
from agent.tools.telegram import tool_send_file as sf


@pytest.fixture
def gen(monkeypatch, tmp_path):
    root = tmp_path / "gen"
    (root / "run1").mkdir(parents=True)
    monkeypatch.setattr(sf, "MEDIA_DEST_ROOT", str(root))
    monkeypatch.setattr(sf, "ALLOWED_SEND_ROOTS", [str(root)])
    monkeypatch.setattr(obs, "GENERATED_FILES_ROOT", str(root), raising=False)
    return root


def send(**kw):
    tool = sf.make_send_file_tool(agent=None, chat_id="c1")
    return asyncio.run(tool.ainvoke(kw))


def test_same_name_twice_gets_two_snapshots(gen):
    src = gen / "run1" / "report.pdf"
    src.write_bytes(b"v1")
    a = send(paths=[str(src)])["saved_files"][0]
    src.write_bytes(b"v2-new")
    b = send(paths=[str(src)])["saved_files"][0]

    assert len(a["uid"]) == sf.SENT_UID_LEN and len(b["uid"]) == sf.SENT_UID_LEN
    assert a["uid"] != b["uid"]
    assert a["name"] == b["name"] == "report.pdf"
    assert a["path"] == str(gen / f"sf_{a['uid']}" / "report.pdf")
    # Первая отправка не перезаписана второй: ни на диске, ни по ключу OBS.
    assert open(a["path"], "rb").read() == b"v1"
    assert open(b["path"], "rb").read() == b"v2-new"
    assert obs.build_obs_key(a["path"], "c1") != obs.build_obs_key(b["path"], "c1")
    assert obs.build_obs_key(a["path"], "c1") == f"catchpm/c1/sf_{a['uid']}__report.pdf"
    assert obs.has_unique_obs_key(a["path"])


def test_workspace_download_goes_to_unique_dir(gen, monkeypatch):
    calls = []

    async def fake_fetch(workspace_id, filepath, local_dest):
        calls.append(local_dest)
        os.makedirs(os.path.dirname(local_dest), exist_ok=True)
        with open(local_dest, "wb") as f:
            f.write(f"ws-{len(calls)}".encode())
        return True

    monkeypatch.setattr(sf, "_fetch_file_from_sandbox", fake_fetch)
    p = "/tmp/exec/workspaces/abc123/output/deck.pptx"
    a = send(paths=[p])["saved_files"][0]
    b = send(paths=[p])["saved_files"][0]
    assert a["uid"] != b["uid"]
    assert calls == [a["path"], b["path"]]
    assert a["path"] == str(gen / f"sf_{a['uid']}" / "deck.pptx")
    assert open(a["path"], "rb").read() == b"ws-1"
    assert open(b["path"], "rb").read() == b"ws-2"


def test_already_unique_dirs_not_copied(gen):
    for rel in ("media_" + "f" * 32, "sf_" + "a" * 20):
        d = gen / rel
        d.mkdir()
        f = d / "clip.mp4"
        f.write_bytes(b"x")
        res = send(paths=[str(f)])["saved_files"][0]
        assert res["path"] == str(f)
        assert res["uid"] == rel.split("_", 1)[1][:20]
    assert sorted(p.name for p in gen.iterdir() if p.name.startswith("sf_")) == ["sf_" + "a" * 20]


def test_error_entries_untouched(gen):
    res = send(paths=[str(gen / "run1" / "nope.pdf")])
    assert res["ok"] is False
    assert not [p for p in gen.iterdir() if p.name.startswith("sf_")]


def test_sweep_removes_empty_sent_dirs(tmp_path):
    d = tmp_path / "sf_0123456789abcdef0123"
    d.mkdir()
    f = d / "a.txt"
    f.write_text("x")
    os.utime(f, (1, 1))
    assert obs._sweep_dir(str(tmp_path), 30 * 60) == 1
    assert not d.exists()
