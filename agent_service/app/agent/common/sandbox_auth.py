"""Заголовок авторизации для HTTP-вызовов agent_sandbox (X-Sandbox-Token)."""
import os


def sandbox_headers(extra: dict | None = None) -> dict:
    h = dict(extra or {})
    token = os.environ.get("SANDBOX_API_TOKEN", "")
    if token:
        h["X-Sandbox-Token"] = token
    return h
