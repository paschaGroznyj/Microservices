"""Типы и проверка параметров мини-агента; схема БД изменяется вручную."""
import re
from typing import Literal

MiniAgentType = Literal["mint", "purple", "pink", "blue", "green", "peach", "yellow", "teal"]
MINI_AGENT_TYPES = frozenset(("mint", "purple", "pink", "blue", "green", "peach", "yellow", "teal"))
MINI_AGENT_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,31}")


def validate_mini_agent(mini_agent_type=None, mini_agent_name=None):
    if mini_agent_type is not None and (
        not isinstance(mini_agent_type, str) or mini_agent_type not in MINI_AGENT_TYPES
    ):
        raise ValueError("Invalid mini_agent_type")
    if mini_agent_name is not None and (
        not isinstance(mini_agent_name, str) or not MINI_AGENT_NAME_RE.fullmatch(mini_agent_name)
    ):
        raise ValueError("Invalid mini_agent_name")
