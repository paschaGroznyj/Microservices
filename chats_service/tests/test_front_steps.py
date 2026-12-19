"""Regression coverage for tool-call steps exposed in chat history."""
from copy import deepcopy
import json

import pytest

from app.db.chats_tables import _front_steps


@pytest.mark.parametrize("as_json", [False, True])
def test_stopped_propagates_with_step_and_files_metadata(as_json):
    calls = [{
        "name": "generate_file",
        "ok": False,
        "stopped": True,
        "id": "call-1",
        "slot": "files",
        "label": "Создание файла",
        "step": "2",
        "i": "3",
        "par": "1",
        "t0": "100",
        "ms": "450",
        "task": "task-1",
        "files": {"n": 1, "kinds": {"image": 1}},
        "hint": "private arguments",
        "err": "private error",
        "arguments": {"path": "/private/file"},
    }]
    original = deepcopy(calls)
    raw = json.dumps(calls, ensure_ascii=False) if as_json else calls

    assert _front_steps(raw) == [{
        "ok": False,
        "stopped": True,
        "id": "call-1",
        "slot": "files",
        "label": "Создание файла",
        "step": 2,
        "i": 3,
        "par": 1,
        "t0": 100,
        "ms": 450,
        "task": "task-1",
        "files": {"n": 1, "kinds": {"image": 1}},
    }]
    assert calls == original


@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.parametrize("stopped", [None, False, True])
def test_stopped_is_independent_of_success(ok, stopped):
    call = {"name": "tool", "ok": ok}
    expected = {"ok": ok}
    if stopped is not None:
        call["stopped"] = stopped
    if stopped:
        expected["stopped"] = True

    assert _front_steps([call]) == [expected]


@pytest.mark.parametrize("as_json", [False, True])
def test_normal_success_and_failure_keep_files_without_leaking_private_fields(as_json):
    calls = [
        {"name": "success", "ok": True, "label": "Done", "files": {"n": 2},
         "hint": "secret", "err": "hidden", "extra": "internal"},
        {"name": "failure", "ok": False, "label": "Failed", "files": {"n": 1},
         "hint": "secret", "err": "hidden", "extra": "internal"},
        {"name": "legacy"},
    ]
    raw = json.dumps(calls) if as_json else calls

    assert _front_steps(raw) == [
        {"ok": True, "label": "Done", "files": {"n": 2}},
        {"ok": False, "label": "Failed", "files": {"n": 1}},
        {"ok": True},
    ]


@pytest.mark.parametrize("files", [None, {}, {"n": 0}, {"n": None}, [], "files", 1])
def test_empty_or_invalid_files_metadata_is_omitted(files):
    assert _front_steps([{"name": "tool", "files": files}]) == [{"ok": True}]


def test_step_metadata_is_coerced_and_invalid_values_are_omitted():
    call = {
        "name": "tool", "id": 12, "slot": 34, "label": 56, "task": 78,
        "step": "2", "i": "invalid", "par": {}, "t0": None, "ms": [],
    }
    assert _front_steps([call]) == [{
        "ok": True, "id": "12", "slot": "34", "label": "56", "task": "78", "step": 2,
    }]


@pytest.mark.parametrize("raw", [None, {}, 1, True, "", "not json", "[", "null", "{}", '"text"'])
def test_invalid_input_returns_no_steps(raw):
    assert _front_steps(raw) == []


@pytest.mark.parametrize("as_json", [False, True])
def test_invalid_entries_are_skipped_without_losing_valid_steps(as_json):
    calls = [None, [], "tool", 1, {}, {"name": "", "stopped": True},
             {"stopped": True}, {"name": "first", "id": "1", "stopped": True},
             {"name": "second", "id": "2", "ok": False}]
    raw = json.dumps(calls) if as_json else calls

    assert _front_steps(raw) == [
        {"ok": True, "id": "1", "stopped": True},
        {"ok": False, "id": "2"},
    ]
