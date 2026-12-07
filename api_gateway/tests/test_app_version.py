import cache_bust


def _reset():
    cache_bust._APP_VERSION_CACHE.update(ts=0.0, v="")


def test_latest_by_numbers(tmp_path, monkeypatch):
    for n in ("v1.0.8.yml", "v1.0.9.yml", "v1.0.10.yml", "v0.9.99.yml", "draft.yml", "v1.1.yml"):
        (tmp_path / n).write_text("x")
    (tmp_path / "media").mkdir()
    monkeypatch.setenv("RELEASES_DIR", str(tmp_path))
    monkeypatch.delenv("APP_VERSION", raising=False)
    _reset()
    assert cache_bust.get_app_version() == "v1.0.10"


def test_env_overrides_and_missing_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RELEASES_DIR", str(tmp_path / "nope"))
    monkeypatch.delenv("APP_VERSION", raising=False)
    _reset()
    assert cache_bust.get_app_version() == ""
    monkeypatch.setenv("APP_VERSION", "v2.0.0")
    assert cache_bust.get_app_version() == "v2.0.0"
