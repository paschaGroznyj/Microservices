"""Shape checks for pointer scripts relayed to Device Bridge (drag/focus)."""
import pytest

from gw_shared.device_bridge import _check_pointer_actions


@pytest.mark.parametrize('actions', [
    [{'op': 'drag', 'points': [[0, 0], [10, 10]]}],
    [{'op': 'drag', 'points': [[0, 0], [5, 5], [10, 0]], 'smooth': True, 'button': 'right', 'duration_ms': 800}],
    [{'op': 'focus', 'title': 'Paint'}, {'op': 'click', 'x': 1, 'y': 2}],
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
    [{'op': 'type', 'text': 'rm -rf'}],
])
def test_rejects(actions):
    with pytest.raises(ValueError):
        _check_pointer_actions(actions)
