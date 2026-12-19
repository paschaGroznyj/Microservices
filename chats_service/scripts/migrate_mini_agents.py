#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ручная миграция мини-агентов через пул chats_service (Python >= 3.10).

В контейнере с уже настроенными DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME
из рабочего каталога /app:
    python -m scripts.migrate_mini_agents
Или скопируйте этот единственный файл в /tmp и запустите:
    PYTHONPATH=/app python /tmp/migrate_mini_agents.py

Дополнительных пакетов и аргументов не требуется. Нужна резервная копия БД
и роль с правами на ALTER таблицы, создание функций/триггера и заполнение данных.
Не запускается при старте сервиса. Другие сервисы и Kafka не импортируются.
Отдельный процесс создаёт собственный пул через DataBaseChats.init_db_pool();
подключиться к Python-объекту пула уже работающего процесса через exec нельзя.
Полный SQL встроен: монтировать каталог postgres/ внутрь контейнера не нужно.
Повторный запуск сохраняет существующие корректные имена и формы веб-чатов.
"""

import argparse
import asyncio
import sys

# Та же миграция, что в postgres/sql/02_chats/09_chat_mini_agents.sql,
# но внешней транзакцией управляет asyncpg, чтобы проверка тоже была атомарной.
MIGRATION_SQL = r"""
-- Execute this DDL in one transaction; the standalone SQL script adds BEGIN/COMMIT.
SELECT pg_advisory_xact_lock(hashtext(current_schema()), hashtext('chat-mini-agents-v1'));

CREATE OR REPLACE FUNCTION chat_mini_agent_default_type()
RETURNS TEXT LANGUAGE sql VOLATILE AS $$
    SELECT (ARRAY['mint', 'purple', 'pink', 'blue', 'green', 'peach', 'yellow', 'teal'])
           [1 + floor(random() * 8)::int]
$$;

CREATE OR REPLACE FUNCTION chat_mini_agent_default_name()
RETURNS TEXT LANGUAGE sql VOLATILE AS $$
    SELECT (ARRAY['Aether', 'Exa', 'Zyra', 'Nova', 'Orion', 'Vega', 'Astra', 'Nyx'])
           [1 + floor(random() * 8)::int]
        || (ARRAY['Xii', 'Aeon', 'Nova', 'Lux', 'Vox', 'Ion', 'Zen', 'Nex'])
           [1 + floor(random() * 8)::int]
$$;

CREATE OR REPLACE FUNCTION chat_has_web_owner(p_chat TEXT, p_user BIGINT)
RETURNS BOOLEAN LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF p_user IS NULL OR p_user = -1 THEN
        RETURN FALSE;
    END IF;
    IF EXISTS (
        SELECT 1 FROM chats c WHERE c.chat_id = p_chat AND c.user_id = p_user
          AND lower(COALESCE(c.gateway_target, '')) NOT IN ('telegram', 'max', 'mobile')
    ) THEN
        RETURN TRUE;
    END IF;
    IF EXISTS (
        SELECT 1 FROM chats c WHERE c.chat_id = p_chat
          AND lower(COALESCE(c.gateway_target, '')) IN ('telegram', 'max', 'mobile')
    ) THEN
        RETURN FALSE;
    END IF;
    IF to_regclass('chats_forks') IS NOT NULL THEN
        IF EXISTS (
            SELECT 1 FROM chats_forks f JOIN chats c ON c.chat_id = f.parent_chat_id
            WHERE f.child_chat_id = p_chat
              AND lower(COALESCE(c.gateway_target, '')) IN ('telegram', 'max', 'mobile')
        ) THEN
            RETURN FALSE;
        END IF;
        IF EXISTS (
            SELECT 1 FROM chats_forks WHERE child_chat_id = p_chat AND user_id = p_user
        ) THEN
            RETURN TRUE;
        END IF;
    END IF;
    RETURN EXISTS (SELECT 1 FROM chat_types_agent WHERE chat_id = p_chat AND user_id = p_user);
END $$;

ALTER TABLE chat_sidebar_meta ADD COLUMN IF NOT EXISTS mini_agent_type TEXT;
ALTER TABLE chat_sidebar_meta ADD COLUMN IF NOT EXISTS mini_agent_name TEXT;
ALTER TABLE chat_sidebar_meta ALTER COLUMN mini_agent_type SET DEFAULT chat_mini_agent_default_type();
ALTER TABLE chat_sidebar_meta ALTER COLUMN mini_agent_name SET DEFAULT chat_mini_agent_default_name();
ALTER TABLE chat_sidebar_meta DROP CONSTRAINT IF EXISTS chat_sidebar_meta_mini_agent_identity_check;

CREATE OR REPLACE FUNCTION chat_mini_agent_defaults()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT chat_has_web_owner(NEW.chat_id, NEW.user_id) THEN
        NEW.mini_agent_type := NULL;
        NEW.mini_agent_name := NULL;
    ELSIF TG_OP = 'INSERT' THEN
        NEW.mini_agent_type := COALESCE(NEW.mini_agent_type, chat_mini_agent_default_type());
        NEW.mini_agent_name := COALESCE(NEW.mini_agent_name, chat_mini_agent_default_name());
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS chat_mini_agent_defaults_trigger ON chat_sidebar_meta;
CREATE TRIGGER chat_mini_agent_defaults_trigger
BEFORE INSERT OR UPDATE ON chat_sidebar_meta
FOR EACH ROW EXECUTE FUNCTION chat_mini_agent_defaults();

UPDATE chat_sidebar_meta
SET mini_agent_type = COALESCE(mini_agent_type, chat_mini_agent_default_type()),
    mini_agent_name = COALESCE(mini_agent_name, chat_mini_agent_default_name())
WHERE chat_has_web_owner(chat_id, user_id) AND (mini_agent_type IS NULL OR mini_agent_name IS NULL);
UPDATE chat_sidebar_meta SET mini_agent_type = NULL, mini_agent_name = NULL
WHERE NOT chat_has_web_owner(chat_id, user_id)
  AND (mini_agent_type IS NOT NULL OR mini_agent_name IS NOT NULL);

INSERT INTO chat_sidebar_meta (chat_id, user_id, created_at, updated_at)
SELECT chat_id, user_id, MIN(created_at), MIN(created_at)
FROM chats
WHERE user_id <> -1
  AND lower(COALESCE(gateway_target, '')) NOT IN ('telegram', 'max', 'mobile')
GROUP BY chat_id, user_id
ON CONFLICT (chat_id, user_id) DO NOTHING;
INSERT INTO chat_sidebar_meta (chat_id, user_id)
SELECT chat_id, user_id FROM chat_types_agent WHERE chat_has_web_owner(chat_id, user_id)
ON CONFLICT (chat_id, user_id) DO NOTHING;

DO $$
BEGIN
    IF to_regclass('chats_forks') IS NOT NULL THEN
        INSERT INTO chat_sidebar_meta (chat_id, user_id, created_at, updated_at)
        SELECT child_chat_id, user_id, created_at, created_at FROM chats_forks
        WHERE chat_has_web_owner(child_chat_id, user_id)
        ON CONFLICT (chat_id, user_id) DO NOTHING;
    END IF;
END $$;

ALTER TABLE chat_sidebar_meta ADD CONSTRAINT chat_sidebar_meta_mini_agent_identity_check
CHECK (
    (mini_agent_type IS NULL AND mini_agent_name IS NULL)
    OR
    (user_id <> -1 AND mini_agent_type IS NOT NULL AND mini_agent_name IS NOT NULL
     AND mini_agent_type IN ('mint', 'purple', 'pink', 'blue', 'green', 'peach', 'yellow', 'teal')
     AND length(mini_agent_name) <= 32
     AND mini_agent_name COLLATE "C" ~ '^[A-Za-z][A-Za-z0-9]{0,31}$')
);
"""


async def apply_migration(pool):
    """Использует переданный asyncpg.Pool; DDL и проверка — одна транзакция."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Не ждать блокировки рабочей таблицы бесконечно. При таймауте откат.
            await conn.execute("SET LOCAL lock_timeout = '15s'")
            await conn.execute("SET LOCAL statement_timeout = '5min'")
            context = dict(await conn.fetchrow(
                "SELECT current_database() AS database, current_user AS role, "
                "current_schema() AS schema"
            ))
            if not context['schema']:
                raise RuntimeError('В search_path нет доступной схемы БД.')
            missing = []
            for table in ('chats', 'chat_sidebar_meta', 'chat_types_agent'):
                if not await conn.fetchval('SELECT to_regclass($1)::text', table):
                    missing.append(table)
            if missing:
                raise RuntimeError('Не найдены исходные таблицы: ' + ', '.join(missing))

            # SQL сам берёт тот же advisory-lock, что и PostgreSQL-миграция.
            await conn.execute(MIGRATION_SQL, timeout=310)
            result = dict(await conn.fetchrow("""
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE mini_agent_type IS NOT NULL
                                         AND mini_agent_name IS NOT NULL) AS assigned,
                       count(*) FILTER (WHERE chat_has_web_owner(chat_id, user_id)
                                         AND (mini_agent_type IS NULL
                                              OR mini_agent_name IS NULL)) AS missing,
                       count(*) FILTER (WHERE NOT chat_has_web_owner(chat_id, user_id)
                                         AND (mini_agent_type IS NOT NULL
                                              OR mini_agent_name IS NOT NULL)) AS non_web
                FROM chat_sidebar_meta
            """))
            if result['missing'] or result['non_web']:
                raise RuntimeError('Проверка идентичности не пройдена; транзакция отменена.')
            return {**context, **result}


async def run():
    # Не импортируем app.app: запуск миграции не должен поднимать HTTP/Kafka.
    try:
        from app.db.chats_tables import DataBaseChats
    except ModuleNotFoundError as exc:
        if exc.name == 'app' or (exc.name and exc.name.startswith('app.')):
            raise RuntimeError(
                'Запустите файл внутри chats_service с PYTHONPATH=/app.'
            ) from None
        raise

    db = DataBaseChats()
    try:
        # Используем штатные DB_* и штатный путь создания пула сервиса.
        # Инициализатор может выполнить прежние миграции других функций сервиса;
        # миграция мини-агентов в него НЕ добавляется.
        await db.init_db_pool()
        return await apply_migration(db.pool)
    finally:
        pool = getattr(db, 'pool', None)
        if pool is not None:
            try:
                await asyncio.wait_for(pool.close(), timeout=10)
            except asyncio.TimeoutError:
                pool.terminate()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    try:
        result = asyncio.run(run())
    except KeyboardInterrupt:
        print('Прервано. Незавершённая транзакция миграции откатывается.', file=sys.stderr)
        return 130
    except Exception as exc:
        # Не печатаем DSN, переменные окружения и пароль.
        code = getattr(exc, 'sqlstate', None)
        prefix = f'Ошибка PostgreSQL ({code})' if code else 'Ошибка'
        message = getattr(exc, 'message', None) or str(exc)
        print(f'{prefix}: {message}', file=sys.stderr)
        if code == '42501':
            print('Роли DB_USER не хватает прав на миграцию. Нужен владелец таблиц '
                  'или администратор БД.', file=sys.stderr)
        print('Неуспешная транзакция мини-агентов не фиксируется. '
              'Пароль в файл добавлять не нужно.', file=sys.stderr)
        return 1
    print('Миграция мини-агентов успешно применена.')
    print(f"БД: {result['database']}; схема: {result['schema']}; роль: {result['role']}")
    print(f"Строк метаданных: {result['total']}; с именем и формой: {result['assigned']}; "
          f"неполных веб-идентичностей: {result['missing']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
