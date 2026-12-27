"""run_on_device: UTF-16LE вывод Windows-команд приходит с U+0000 через символ."""
import pytest

from agent.tools.plugins import tool_device_bridge as bridge


def _as_device_sees(text: str) -> str:
    # устройство читает байты UTF-16LE как однобайтовый текст
    return text.encode("utf-16-le").decode("latin-1")


WSL = "  NAME              STATE           VERSION\r\n* docker-desktop    Running         2\r\n"


@pytest.mark.parametrize("raw,expected", [
    (_as_device_sees(WSL), WSL),
    ("\ufffd\ufffd" + _as_device_sees(WSL), WSL),                 # BOM после utf-8 replace
    (_as_device_sees("Имя: Пётр\r\n"), "Имя: Пётр\r\n"),           # кириллица восстанавливается
    (_as_device_sees(WSL) + "\n", WSL + "\n"),                     # нечётная длина
    ("\x00\n\x00\n\x00", "\n\n"),                                  # сдвиг на символ
    ("→ mixed\x00text", "→ mixedtext"),                            # не UTF-16: просто без NUL
    ("plain", "plain"),
])
def test_fix_nul_text(raw, expected):
    out = bridge._fix_nul_text(raw)
    assert out == expected
    assert "\x00" not in out


def test_format_result_cleans_stdout_and_stderr():
    text = bridge._format_result("exec", {
        "status": "ok", "exit_code": 0,
        "output": _as_device_sees(WSL), "stderr": "warn\x00",
    })
    assert "\x00" not in text
    assert "* docker-desktop    Running" in text
    assert "stderr:\nwarn" in text
