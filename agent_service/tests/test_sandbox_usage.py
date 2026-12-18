import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import ast
import asyncio
from unittest.mock import AsyncMock

import pytest

from agent.tools.sandbox import tool_execute_sandbox as sb


@pytest.mark.parametrize("usage", [None, {"workspace_id": "ws1", "used_bytes": None,
                                        "files_bytes": None, "docker_bytes": 0,
                                        "limit_bytes": 1073741824, "warning_ratio": 0.8,
                                        "approximate": True}])
def test_list_workspace_files_preserves_usage(monkeypatch, usage):
    endpoint = AsyncMock(return_value={
        "files": [{"filename": "a.txt", "size_bytes": 10}],
        "total_size_bytes": 10, "usage": usage, "secret_names": ["API_KEY"],
    })
    monkeypatch.setattr(sb, "_call_sandbox_endpoint", endpoint)
    tools = sb.make_sandbox_execute_tool(None)
    tool = next(t for t in tools if t.name == "list_workspace_files")
    result = ast.literal_eval(asyncio.run(tool.ainvoke({"workspace_id": "ws1"})))
    assert result["usage"] == usage
    assert result["files"] == [{"filename": "a.txt", "size_bytes": 10}]
    assert result["secret_names"] == ["API_KEY"]
    endpoint.assert_awaited_once_with("GET", "/workspace/ws1/files")
