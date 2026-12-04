-- Таблица UID-изоляции воркспейсов в agent_sandbox.
-- Один пользователь -> один числовой UID -> все его воркспейсы.
-- Строки не удаляются (NO CYCLE): освободившийся UID никому не переназначается,
-- чтобы новый пользователь не получил доступ к файлам предыдущего.

CREATE SEQUENCE IF NOT EXISTS sandbox_uid_seq
    START 10001
    INCREMENT 1
    MAXVALUE 59999
    NO CYCLE;

CREATE TABLE IF NOT EXISTS sandbox_users (
    user_id    BIGINT      PRIMARY KEY,
    uid        INTEGER     NOT NULL UNIQUE CHECK (uid BETWEEN 10001 AND 59999),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Начальное заполнение: все текущие пользователи из реестра воркспейсов.
-- Павел (user_id=56) получает uid=10001 принудительно.
INSERT INTO sandbox_users (user_id, uid)
VALUES (56, 10001)
ON CONFLICT DO NOTHING;

INSERT INTO sandbox_users (user_id, uid)
SELECT user_id, nextval('sandbox_uid_seq')
FROM (
    SELECT DISTINCT user_id
    FROM editor_workspaces
    WHERE user_id != 56
    ORDER BY user_id
) u
ON CONFLICT DO NOTHING;

-- Владелец воркспейса всегда известен и уникален.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_editor_ws_wsid'
    ) THEN
        ALTER TABLE editor_workspaces
            ADD CONSTRAINT uq_editor_ws_wsid UNIQUE (workspace_id);
    END IF;
END $$;
