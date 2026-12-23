-- События пользовательских ивентов и праздников: «Итоги года», дальше — другие акции.
-- Одна строка на пару (тип события, пользователь): первая и последняя дата открытия,
-- дошёл ли до финальной карточки и когда, выгружал ли PDF и когда. Повторные
-- открытия только двигают last_opened_at и счётчики, таблица не растёт от кликов.
-- Тип события — строка вида year_review_2026; допустимые типы проверяет
-- chats_service/app/events.py. Особенности конкретного ивента — в meta.
-- Таблицу создаёт и chats_service на старте (events.ensure_schema) — для базы,
-- где postgres не пересоздаётся.
CREATE TABLE IF NOT EXISTS events (
    id             BIGSERIAL    PRIMARY KEY,
    event_type     VARCHAR(64)  NOT NULL,             -- 'year_review_2026' | ...
    user_id        INTEGER      NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    opened_at      TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,   -- первое открытие
    last_opened_at TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    opens          INTEGER      NOT NULL DEFAULT 0,
    reached_final  BOOLEAN      NOT NULL DEFAULT FALSE,
    final_at       TIMESTAMPTZ,                       -- первый раз дошёл до финала
    pdf_exported   BOOLEAN      NOT NULL DEFAULT FALSE,
    pdf_at         TIMESTAMPTZ,                       -- первая выгрузка PDF
    pdf_exports    INTEGER      NOT NULL DEFAULT 0,
    meta           JSONB        NOT NULL DEFAULT '{}'::jsonb,
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_events_type_user UNIQUE (event_type, user_id)
);

CREATE INDEX IF NOT EXISTS ix_events_type_opened ON events (event_type, opened_at);
