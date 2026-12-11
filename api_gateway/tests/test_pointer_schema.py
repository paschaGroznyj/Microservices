"""Shape checks for pointer scripts relayed to Device Bridge (drag/focus/key/type)."""
import pytest

from gw_shared.device_bridge import _check_pointer_actions


@pytest.mark.parametrize('actions', [
    [{'op': 'drag', 'points': [[0, 0], [10, 10]]}],
    [{'op': 'drag', 'points': [[0, 0], [5, 5], [10, 0]], 'smooth': True, 'button': 'right', 'duration_ms': 800}],
    [{'op': 'focus', 'title': 'Paint'}, {'op': 'click', 'x': 1, 'y': 2}],
    [{'op': 'key', 'keys': 'ctrl+z'}, {'op': 'key', 'keys': 'delete', 'count': 3}],
    [{'op': 'type', 'text': 'Привет\nмир'}],
    [{'op': 'click', 'x': 1, 'y': 2, 'mods': 'shift'}, {'op': 'scroll', 'dy': -1, 'mods': 'ctrl'},
     {'op': 'drag', 'points': [[0, 0], [9, 9]], 'mods': 'ctrl+shift'}],
])
def test_accepts(actions):
    _check_pointer_actions(actions)


@pytest.mark.parametrize('actions', [
    [{'op': 'drag', 'points': [[0, 0]]}],
    [{'op': 'drag', 'points': [[0, 0], [1, 1]] * 101}],
    [{'op': 'drag', 'points': [[0, 0], [1, 1.5]]}],
    [{'op': 'drag', 'points': [[0, 0], [1, True]]}],
    [{'op': 'drag', 'points': [[0, 0], (1, 1)]}],
    [{'op': 'drag', 'points': [[0, 0], [1, 1]], 'smooth': 'yes'}],
    [{'op': 'drag', 'points': [[0, 0], [1, 1]], 'x': 1}],
    [{'op': 'focus', 'title': ''}],
    [{'op': 'focus', 'title': 'x' * 129}],
    [{'op': 'focus', 'title': 5}],
    [{'op': 'type', 'text': ''}],
    [{'op': 'type', 'text': 'x' * 501}],
    [{'op': 'type', 'text': 5}],
    [{'op': 'key', 'keys': ''}],
    [{'op': 'key', 'keys': 'x' * 41}],
    [{'op': 'key', 'keys': 'ctrl+z', 'count': 1.5}],
    [{'op': 'key', 'keys': 'ctrl+z', 'text': 'a'}],
    [{'op': 'press', 'keys': 'ctrl+z'}],
    [{'op': 'click', 'mods': ''}],
    [{'op': 'click', 'mods': 5}],
    [{'op': 'move', 'x': 1, 'y': 1, 'mods': 'shift'}],
    [{'op': 'down', 'mods': 'shift'}],
    [{'op': 'key', 'keys': 'z', 'mods': 'ctrl'}],
])
def test_rejects(actions):
    with pytest.raises(ValueError):
        _check_pointer_actions(actions)
