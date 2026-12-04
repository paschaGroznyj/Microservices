"""Проверка владельца воркспейса перед вызовом тула.

Воркспейс принадлежит тому user_id, под которым он был создан
(editor_workspaces, register_editor_workspace в create_workspace).
user_id берётся только из request-контекста агента, не из аргументов тула.
В автотриггере user_id запроса = 0 (общий для всех триггеров), поэтому владелец —
автор триггера: ctx["ws_owner_id"] (event_loop.trigger_workspace_owner).
Админы проходят без проверки.
"""
import logging

log = logging.getLogger(__name__)


def ctx_is_admin(ctx: dict, admins_by_user_id) -> bool:
    owner = (ctx or {}).get("media_key_owner")
    if isinstance(owner, dict) and "is_admin" in owner:
        return bool(owner["is_admin"])
    try:
        return int((ctx or {}).get("user_id")) in admins_by_user_id
    except (TypeError, ValueError):
        return False


def _positive_id(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def workspace_owner_id(ctx: dict) -> int | None:
    """user_id, за которым закрепляется воркспейс и по которому проверяется доступ.
    Автотриггер — только автор триггера (ws_owner_id), без отката на user_id запроса.
    None — владельца нет (0, отрицательный, мусор): воркспейс не создаём, доступа нет."""
    ctx = ctx or {}
    if ctx.get("initiated"):
        return _positive_id(ctx.get("ws_owner_id"))
    return _positive_id(ctx.get("user_id"))


async def denied_workspaces(db, ctx: dict, ws_ids: list[str], admins_by_user_id) -> list[str]:
    """Список воркспейсов из ws_ids, к которым у пользователя запроса нет доступа."""
    if not ws_ids or ctx_is_admin(ctx, admins_by_user_id):
        return []
    uid = workspace_owner_id(ctx)
    if uid is None or db is None or getattr(db, "pool", None) is None:
        return list(ws_ids)
    try:
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT workspace_id FROM editor_workspaces "
                "WHERE user_id = $1 AND is_active = TRUE AND workspace_id = ANY($2::text[])",
                uid, list(ws_ids))
    except Exception as e:
        log.warning("[workspace_access] проверка владельца не удалась: %s", e)
        return list(ws_ids)
    own = {r["workspace_id"] for r in rows}
    return [w for w in ws_ids if w not in own]


def denied_message(ws: list[str]) -> str:
    return ("Доступ запрещён: workspace " + ", ".join(ws) +
            " не принадлежит текущему пользователю. Создай свой через create_workspace.")
