"""Проверка владельца воркспейса перед вызовом тула.

Воркспейс принадлежит тому user_id, под которым он был создан
(editor_workspaces, register_editor_workspace в create_workspace).
user_id берётся только из request-контекста агента, не из аргументов тула.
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


async def denied_workspaces(db, ctx: dict, ws_ids: list[str], admins_by_user_id) -> list[str]:
    """Список воркспейсов из ws_ids, к которым у пользователя запроса нет доступа."""
    if not ws_ids or ctx_is_admin(ctx, admins_by_user_id):
        return []
    user_id = (ctx or {}).get("user_id")
    if user_id is None or db is None or getattr(db, "pool", None) is None:
        return list(ws_ids)
    try:
        uid = int(user_id)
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
