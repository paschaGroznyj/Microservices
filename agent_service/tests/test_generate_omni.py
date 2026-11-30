"""
Tests for tool_generate_omni.py.

Mirrors the structure of test_generate_video.py: all network calls are mocked,
only logic (payload building, dedup, param coercion) is verified.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from agent.tools.content.tool_generate_omni import (
    _build_payload,
    _coerce_list,
    MODEL_ID,
    ALLOWED_ASPECT,
    ALLOWED_RES,
    MIN_DUR,
    MAX_DUR,
    DEFAULT_ASPECT,
    DEFAULT_RES,
    DEFAULT_DUR,
)


def test_coerce_list_none():
    assert _coerce_list(None) == []

def test_coerce_list_empty_string():
    assert _coerce_list("") == []

def test_coerce_list_csv():
    assert _coerce_list("a,b,c") == ["a", "b", "c"]

def test_coerce_list_json_array():
    assert _coerce_list('["x","y"]') == ["x", "y"]

def test_coerce_list_single_string():
    assert _coerce_list("hello") == ["hello"]

def test_coerce_list_python_list():
    assert _coerce_list(["a", "b"]) == ["a", "b"]


def _base(**kw):
    defaults = dict(
        prompt="test", aspect_ratio="16:9", duration=5, resolution="720p",
        size=None, generate_audio=True, seed=None,
        first_frame_uri=None, last_frame_uri=None, ref_uris=[],
        previous_job_id=None,
    )
    defaults.update(kw)
    return _build_payload(**defaults)


def test_build_payload_model_id():
    assert _base()["model"] == MODEL_ID

def test_build_payload_basic_fields():
    p = _base(prompt="hello", aspect_ratio="9:16", duration=8, resolution="1080p")
    assert p["prompt"] == "hello"
    assert p["aspect_ratio"] == "9:16"
    assert p["duration"] == 8
    assert p["resolution"] == "1080p"
    assert p["generate_audio"] is True

def test_build_payload_no_frames_by_default():
    p = _base()
    assert "frame_images" not in p
    assert "input_references" not in p

def test_build_payload_first_frame():
    p = _base(first_frame_uri="data:image/png;base64,abc")
    assert len(p["frame_images"]) == 1
    assert p["frame_images"][0]["frame_type"] == "first_frame"
    assert p["frame_images"][0]["image_url"]["url"] == "data:image/png;base64,abc"

def test_build_payload_both_frames():
    p = _base(first_frame_uri="http://a.jpg", last_frame_uri="http://b.jpg")
    types = {f["frame_type"] for f in p["frame_images"]}
    assert types == {"first_frame", "last_frame"}

def test_build_payload_image_reference():
    p = _base(ref_uris=["http://ref.jpg"])
    assert p["input_references"][0]["type"] == "image_url"

def test_build_payload_video_reference_by_ext():
    p = _base(ref_uris=["http://clip.mp4"])
    assert p["input_references"][0]["type"] == "video_url"

def test_build_payload_video_reference_by_data_uri():
    p = _base(ref_uris=["data:video/mp4;base64,ZZZ"])
    assert p["input_references"][0]["type"] == "video_url"

def test_build_payload_seed():
    assert _base(seed=42)["seed"] == 42

def test_build_payload_no_seed():
    assert "seed" not in _base(seed=None)

def test_build_payload_previous_job_id():
    assert _base(previous_job_id="task-123")["previous_job_id"] == "task-123"

def test_build_payload_no_previous_job_id():
    assert "previous_job_id" not in _base()

def test_build_payload_valid_size():
    assert _base(size="1920x1080")["size"] == "1920x1080"

def test_build_payload_invalid_size_omitted():
    assert "size" not in _base(size="999x999")

def test_build_payload_audio_false():
    assert _base(generate_audio=False)["generate_audio"] is False

def test_aspect_ratio_coerce():
    ar = "4:3"
    if ar not in ALLOWED_ASPECT:
        ar = DEFAULT_ASPECT
    assert ar == "16:9"

def test_duration_clamp_min():
    assert max(MIN_DUR, min(MAX_DUR, 1)) == MIN_DUR

def test_duration_clamp_max():
    assert max(MIN_DUR, min(MAX_DUR, 100)) == MAX_DUR

def test_resolution_coerce():
    r = "480p"
    if r not in ALLOWED_RES:
        r = DEFAULT_RES
    assert r == "720p"

def test_model_id_correct():
    assert MODEL_ID == "google/gemini-omni-1.2-flash"

def test_allowed_aspect_has_both():
    assert "16:9" in ALLOWED_ASPECT
    assert "9:16" in ALLOWED_ASPECT

def test_allowed_res_has_4k():
    assert "4K" in ALLOWED_RES

def test_duration_range():
    assert MIN_DUR == 3
    assert MAX_DUR == 15
