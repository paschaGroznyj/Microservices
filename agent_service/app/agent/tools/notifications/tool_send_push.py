"""Админский тул: Web Push одному пользователю по user_id или всем.

Мост в chats_service POST /internal/push/send: там проверка подписки, отправка,
удаление мёртвых подписок и защита от дублей. Права проверяем здесь по
request-контексту (не по аргументам), поверх фильтра категории admin в event_loop.
"""
import logging

import httpx
from langchain_core.tools import tool

log = logging.getLogger(__name__)

TIMEOUT = 40.0


def _ctx_admin(agent) -> tuple[bool, int | None]:
    from app.agent.common.workspace_access import ctx_is_admin
    from app.agent.core.config import ADMINS_BY_USER_ID
    try:
        ctx = agent._request_ctx.get() or {}
    except Exception:
        return False, None
    try:
        actor = int(ctx.get("user_id")) or None
    except (TypeError, ValueError):
        actor = None
    return ctx_is_admin(ctx, ADMINS_BY_USER_ID), actor


def make_send_push_tool(agent, chats_url=None, client_factory=None):

    def _url() -> str:
        if chats_url:
            return chats_url
        from app.agent.model_incidents import _chats_url
        return _chats_url()

    @tool
    async def send_push_notification(text: str, user_id: int | None = None, all_users: bool = False,
                                     title: str = "", url: str = "/", confirm: bool = False) -> dict:
        """
        Отправляет браузерное push-уведомление (только для администраторов).

        Кому: ровно одно из двух.
            user_id: id пользователя (возьми из БД через execute_sql_query);
            all_users=true: всем, у кого включены уведомления.
        Рассылка всем в два шага: первый вызов (confirm=false) ничего не шлёт и
        возвращает число получателей. Покажи его админу и повтори с confirm=true
        только после его явного согласия.

        Аргументы:
            text: текст уведомления, до 300 символов, без разметки
            title: заголовок до 80 символов (по умолчанию «AuGent»)
            url: относительный путь, который откроется по клику (по умолчанию /)
            confirm: подтверждение рассылки всем

        Статусы ответа: sent / failed / queued / dry_run, а также заглушки без отправки:
        user_not_found, notify_disabled, no_subscriptions, vapid_missing, duplicate.
        """
        is_admin, actor = _ctx_admin(agent)
        if not is_admin:
            return {"ok": False, "status": "forbidden", "error": "send_push_notification доступен только администраторам"}
        body = {"text": text, "title": title, "url": url, "all_users": bool(all_users),
                "user_id": user_id, "confirm": bool(confirm), "actor_user_id": actor}
        try:
            make = client_factory or (lambda: httpx.AsyncClient(timeout=TIMEOUT))
            async with make() as client:
                resp = await client.post(f"{_url()}/internal/push/send", json=body)
        except Exception as e:
            log.error("send_push_notification: chats_service недоступен: %s", e)
            return {"ok": False, "status": "error", "error": f"chats_service недоступен: {e}"}
        if resp.status_code == 400:
            try:
                detail = resp.json().get("detail")
            except Exception:
                detail = resp.text[:300]
            return {"ok": False, "status": "bad_request", "error": detail}
        if resp.status_code != 200:
            return {"ok": False, "status": "error", "error": f"chats_service {resp.status_code}: {resp.text[:300]}"}
        return resp.json()

    return send_push_notification
