BEGIN;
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
COMMIT;
