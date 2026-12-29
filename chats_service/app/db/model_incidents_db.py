"""model_incidents: инциденты недоступности LLM-моделей (любой провайдер).

Строка = один инцидент. model IS NULL — недоступны все модели провайдера.
Открытый инцидент (resolved_at IS NULL) на пару (provider, model) только один:
частичный уникальный индекс, поэтому одновременные сбои не плодят дубли и push.
comment — текст уведомления о сбое, он же лежит в Redis (app/model_incidents.py).

DDL — postgres/sql/02_chats/01_chats_core.sql, для уже созданных баз дублируется здесь
(выполняет DataBaseChats.__init_db, идемпотентно).
"""

DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS model_incidents (
        id           BIGSERIAL PRIMARY KEY,
        provider     TEXT NOT NULL,
        model        TEXT,
        started_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        resolved_at  TIMESTAMPTZ,
        resolution   TEXT,
        comment      TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_model_incidents_open "
    "ON model_incidents (provider, (COALESCE(model, ''))) WHERE resolved_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_model_incidents_started ON model_incidents (started_at DESC)",
)


class ModelIncidentsDB:
    def __init__(self, pool):
        self.pool = pool

    async def open(self, provider: str, model: str | None, comment: str) -> tuple[dict, bool]:
        """(строка, создана_сейчас). Если инцидент уже открыт — возвращает его."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO model_incidents (provider, model, comment) VALUES ($1, $2, $3)
                ON CONFLICT (provider, (COALESCE(model, ''))) WHERE resolved_at IS NULL DO NOTHING
                RETURNING id, provider, model, started_at, comment
                """,
                provider, model, comment,
            )
            if row is not None:
                return dict(row), True
            row = await conn.fetchrow(
                """
                SELECT id, provider, model, started_at, comment FROM model_incidents
                WHERE provider = $1 AND COALESCE(model, '') = COALESCE($2::text, '') AND resolved_at IS NULL
                """,
                provider, model,
            )
        return (dict(row) if row else {}), False

    async def close(self, provider: str, model: str | None, resolution: str) -> dict | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE model_incidents SET resolved_at = CURRENT_TIMESTAMP, resolution = $3
                WHERE provider = $1 AND COALESCE(model, '') = COALESCE($2::text, '') AND resolved_at IS NULL
                RETURNING id, provider, model, started_at, resolved_at, comment
                """,
                provider, model, resolution,
            )
        return dict(row) if row else None

    async def close_models(self, provider: str, resolution: str) -> list[dict]:
        """Закрыть инциденты отдельных моделей провайдера (их поглотил инцидент провайдера)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                UPDATE model_incidents SET resolved_at = CURRENT_TIMESTAMP, resolution = $2
                WHERE provider = $1 AND model IS NOT NULL AND resolved_at IS NULL
                RETURNING id, model
                """,
                provider, resolution,
            )
        return [dict(r) for r in rows]

    async def audience(self, everyone: bool, setting_key: str | None, user_ids: list[int]) -> list[dict]:
        """Подписки для push об инциденте: все с включёнными уведомлениями или только
        выбравшие эту модель (user_settings.selected_model) и столкнувшиеся со сбоем."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT s.user_id, s.endpoint, s.p256dh, s.auth
                FROM push_subscriptions s JOIN user_settings u ON u.user_id = s.user_id
                WHERE u.notify_enabled
                  AND ($1::bool OR u.selected_model = $2::text OR s.user_id = ANY($3::bigint[]))
                """,
                bool(everyone), setting_key, [int(x) for x in user_ids],
            )
        return [dict(r) for r in rows]
