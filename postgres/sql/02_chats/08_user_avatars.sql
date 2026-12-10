-- Аватары пользователей (chats_service/app/avatars.py). Сам файл лежит в OBS:
-- catchpm/avatars/{user_id}/{sha}.webp, sha — первые 10 hex sha256 от WebP 512×512.
-- Адрес /api/avatars/{user_id}/{sha}.webp меняется вместе с фото, кэш immutable.
CREATE TABLE IF NOT EXISTS user_avatars (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    obs_key    TEXT NOT NULL,
    sha        VARCHAR(10) NOT NULL,
    size_bytes INTEGER NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
