-- Снеговики из новогоднего снега над профилем (api_gateway/static/js/start-snow.js).
-- Одна строка — один собранный снеговик. Когда снеговик «собран», решает клиент
-- по логике claude.ai (balls.countNewSnowman): голова простояла на стеке дольше
-- 0,5 с, и ни один шар этого стека ещё не был учтён. Третий шар на готового
-- снеговика и повторная сборка из тех же шаров новой строки не дают.
-- Число снеговиков — число строк:
--   SELECT count(*) FROM snow.snowmen;
--   SELECT user_id, count(*) FROM snow.snowmen GROUP BY user_id ORDER BY 2 DESC;
-- Отдельная схема snow: праздничные данные не смешиваются с public.
-- Таблицу создаёт и chats_service на старте (snowmen.ensure_schema) — для базы,
-- где postgres не пересоздаётся.
CREATE SCHEMA IF NOT EXISTS snow;

CREATE TABLE IF NOT EXISTS snow.snowmen (
    id         BIGSERIAL    PRIMARY KEY,
    user_id    INTEGER      NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP   -- когда собран
);

CREATE INDEX IF NOT EXISTS ix_snowmen_user_created ON snow.snowmen (user_id, created_at);
