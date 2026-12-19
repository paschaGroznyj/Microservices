import re


def validate_mini_agent_name(name: object) -> str | None:
    if isinstance(name, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,31}", name):
        return name
    return None


def mini_agent_system_line(name: object) -> str:
    name = validate_mini_agent_name(name)
    return f"Имя твоего мини-агента в этом чате: {name}." if name else ""
