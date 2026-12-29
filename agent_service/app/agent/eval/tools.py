"""Инструменты eval-прогона. Все исполняются в среде задачи через BridgeClient."""
from __future__ import annotations

from langchain_core.tools import StructuredTool

from .bridge_client import BridgeClient

MAX_TOOL_CHARS = 30_000
DEFAULT_TIMEOUT = 180
MAX_TIMEOUT = 1800


def clip(text: str, limit: int = MAX_TOOL_CHARS) -> str:
    """Голова и хвост: в хвосте обычно ошибка или итог тестов."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n... [{len(text) - limit} chars truncated] ...\n{text[-tail:]}"


def build_eval_tools(bridge: BridgeClient) -> list[StructuredTool]:
    async def bash(command: str, cwd: str | None = None, timeout_sec: int = DEFAULT_TIMEOUT) -> str:
        """Run a shell command (bash -c) in the task environment and return exit code, stdout and stderr.
        Commands must be non-interactive. timeout_sec: default 180, max 1800."""
        t = max(1, min(int(timeout_sec or DEFAULT_TIMEOUT), MAX_TIMEOUT))
        r = await bridge.exec(command, cwd=cwd, timeout_sec=t)
        out = f"exit_code: {r.get('return_code')}\n"
        if r.get("stdout"):
            out += f"stdout:\n{r['stdout']}\n"
        if r.get("stderr"):
            out += f"stderr:\n{r['stderr']}\n"
        return out

    async def read_file(path: str, offset: int = 0, limit: int = 0) -> str:
        """Read a text file from the task environment. offset/limit select lines (0-based offset, limit 0 = all).
        Lines are returned with numbers."""
        lines = (await bridge.read(path)).splitlines()
        total = len(lines)
        start = max(0, int(offset or 0))
        end = total if not limit else min(total, start + int(limit))
        body = "\n".join(f"{i + 1:>6}\t{lines[i]}" for i in range(start, end))
        return f"[{path}: lines {start + 1}-{end} of {total}]\n{body}"

    async def write_file(path: str, content: str) -> str:
        """Create or overwrite a file in the task environment with the given content (parent dirs are created)."""
        await bridge.write(path, content)
        return f"wrote {len(content)} chars to {path}"

    async def edit_file(path: str, old_str: str, new_str: str) -> str:
        """Replace an exact fragment old_str with new_str in a file. old_str must occur exactly once."""
        text = await bridge.read(path)
        n = text.count(old_str) if old_str else 0
        if n != 1:
            return f"Error: old_str occurs {n} times in {path}; it must occur exactly once. Add more context."
        await bridge.write(path, text.replace(old_str, new_str, 1))
        return f"edited {path}"

    return [StructuredTool.from_function(coroutine=f, name=f.__name__, description=f.__doc__)
            for f in (bash, read_file, write_file, edit_file)]
