"""Итоги года пользователя: агрегаты по чатам, файлам, моделям, скиллам.

  GET /year-review?user_id=56&year=2026

Только чтение, новых таблиц не требует. Источники:
  chats                      — запросы, диалоги, шаги агента, остановки, модели, токены;
  chat_files                 — собранные агентом (source='agent') и загруженные файлы;
  telegram_chats / max_chats — подключённые мессенджеры;
  agent_skill_selected + agent_skills — выбранные скиллы и их использование.
  users                      — с какого дня пользователь с нами;
  group_messages / group_message_files — активность в общем чате;
  generated_images           — сгенерированные картинки;
  user_preferences.palette   — цвет интерфейса пользователя.

user_id приходит от гейтвея из сессии, снаружи ручка не публикуется.

Срез: период — с 1 января 00:00 до 23 декабря 00:00 по Москве (исключающая
граница, YEAR_REVIEW_CUTOFF / YEAR_REVIEW_TZ, см. review_bounds). Дни
(активные дни, «с нами с …») тоже считаем по московскому календарю. Итоги
открываются до конца года, и цифры в них не должны меняться от захода к заходу.

Слайд попадает в сюжет, только если по нему есть данные: нулевые и пустые
показатели не показываем вовсе (Павел, 23.12).

Варианты сюжета (review.variant):
  late    — зарегистрировался после среза: статистики нет, одна карточка-приглашение
            в следующий год и финал;
  newbie  — с нами меньше NEWBIE_DAYS дней (по users.created_at на момент среза):
            сразу после завязки — «вы с нами не так давно — N дней»;
  empty   — данных нет, только завязка и финал;
  regular — всё остальное.
Финал у всех один: пожелание и контакт для обратной связи (YEAR_REVIEW_CONTACT_TG и/или _EMAIL),
без повтора цифр. На слайде запросов — точки всех пользователей по числу запросов
(peers, кэш PEERS_TTL секунд).

Особенности выборок:
  * только веб-чаты: у telegram/max в chats.user_id лежит id мессенджера, а не наш
    users.id, — фильтр по gateway_target, иначе статистика склеится с чужой
    (тот же приём, что в get_overlay_stats);
  * владение чатом определяем по репликам пользователя (CTE owned): ответы бота,
    «Остановлено пользователем…» и часть строк пишутся с user_id = -1, по user_id
    их не привязать;
  * служебные тики самоцикла ([AGENT SELF-LOOP ...]) запросами не считаем.
"""
import asyncio
import logging
import math
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

from fastapi import APIRouter, HTTPException, Query

router = APIRouter()
logger = logging.getLogger(__name__)
_pool = None

SELF_LOOP_PREFIX = "[AGENT SELF-LOOP"
STOP_PREFIX = "Остановлено пользователем"
_WEB = "c.user_id = $1 AND COALESCE(c.gateway_target, 'main') NOT IN ('telegram', 'max')"
_OWNED = "owned AS (SELECT DISTINCT c.chat_id FROM chats c WHERE " + _WEB + ")"

# Пояснения к плейсхолдерам в запросах ниже: $1 — user_id, $2/$3 — границы года,
# $4 — префикс-исключение (самоцикл) либо префикс остановки.


# Модель года: model_type пишется только у ответа агента (endpoint_consumer: у запроса
# пользователя он пустой) — реальное имя провайдера, например anthropic/claude-opus-4.8,
# у старых записей — тег пикера (coder/designer/...). Сводим к семейству, как в UI.
_MODEL_TAGS = {"coder": "gpt", "designer": "claude", "universal": "glm", "gemini": "gemini",
               "gigachat": "gigachat", "deepseek": "deepseek"}
_MODEL_FAMILIES = (
    ("claude", "claude"), ("anthropic", "claude"),
    ("gpt", "gpt"), ("openai", "gpt"), ("o1", "gpt"), ("o3", "gpt"), ("o4", "gpt"),
    ("gemini", "gemini"), ("google", "gemini"),
    ("deepseek", "deepseek"), ("qwen", "qwen"), ("glm", "glm"), ("zai", "glm"),
    ("grok", "grok"), ("xai", "grok"), ("llama", "llama"), ("mistral", "mistral"),
    ("kimi", "kimi"), ("moonshot", "kimi"), ("gigachat", "gigachat"), ("yandexgpt", "yandexgpt"),
)
_FAMILY_LABEL = {"claude": "Claude", "gpt": "GPT", "gemini": "Gemini", "deepseek": "DeepSeek",
                 "qwen": "Qwen", "glm": "GLM", "grok": "Grok", "llama": "Llama", "mistral": "Mistral",
                 "kimi": "Kimi", "gigachat": "GigaChat", "yandexgpt": "YandexGPT"}


def _model_family(model):
    m = str(model or "").strip().lower()
    if not m:
        return None
    if m in _MODEL_TAGS:
        return _MODEL_TAGS[m]
    tail = m.rsplit("/", 1)[-1]
    for key, fam in _MODEL_FAMILIES:
        if tail.startswith(key):
            return fam
    for key, fam in _MODEL_FAMILIES:
        if key in m:
            return fam
    return None


def _pack_models(rows) -> list:
    """[(model_type, n)] → [{"model": "Claude", "requests": n}] по убыванию; неизвестные отброшены.
    requests здесь — число ответов агента этой моделью (имя поля оставлено для фронта)."""
    agg: dict = {}
    for r in rows:
        fam = _model_family(r["model"])
        if fam:
            agg[fam] = agg.get(fam, 0) + int(r["n"] or 0)
    out = [{"model": _FAMILY_LABEL.get(f, f), "requests": n} for f, n in agg.items() if n > 0]
    out.sort(key=lambda x: (-x["requests"], x["model"]))
    return out


def bind(pool) -> None:
    global _pool
    _pool = pool


def _ready():
    if _pool is None:
        raise HTTPException(status_code=503, detail="db not ready")
    return _pool


_MSK = timezone(timedelta(hours=3), "MSK")   # без перехода на летнее время с 2014
DEFAULT_TZ = "Europe/Moscow"
_TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$")


def _tzinfo(name: str):
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    # в slim-образе может не быть tzdata: Москва — фиксированные +03:00
    if name == DEFAULT_TZ:
        return _MSK
    if name.upper() == "UTC":
        return timezone.utc
    return None


def review_tz_name() -> str:
    """Имя пояса для SQL (AT TIME ZONE) и Python. Мусор в env → Europe/Moscow."""
    raw = (os.getenv("YEAR_REVIEW_TZ") or DEFAULT_TZ).strip()
    if not _TZ_RE.match(raw) or _tzinfo(raw) is None:
        logger.warning(f"[year_review] bad YEAR_REVIEW_TZ={raw!r}, using {DEFAULT_TZ}")
        return DEFAULT_TZ
    return raw


def review_tz():
    return _tzinfo(review_tz_name())


def year_bounds(year: int, tz=None) -> tuple[datetime, datetime]:
    tz = tz or review_tz()
    return (datetime(year, 1, 1, tzinfo=tz),
            datetime(year + 1, 1, 1, tzinfo=tz))


# День среза, ММ-ДД: период заканчивается в 00:00 этого дня по YEAR_REVIEW_TZ,
# сам день уже не входит. "off" — полный календарный год.
DEFAULT_CUTOFF = "12-23"


def review_cutoff(year: int) -> date | None:
    raw = (os.getenv("YEAR_REVIEW_CUTOFF") or DEFAULT_CUTOFF).strip().lower()
    if raw in ("off", "none", "full"):
        return None
    try:
        m, d = (int(x) for x in raw.split("-"))
        return date(year, m, d)
    except (TypeError, ValueError):
        logger.warning(f"[year_review] bad YEAR_REVIEW_CUTOFF={raw!r}, using {DEFAULT_CUTOFF}")
        m, d = (int(x) for x in DEFAULT_CUTOFF.split("-"))
        return date(year, m, d)


def review_bounds(year: int) -> tuple[datetime, datetime, datetime | None]:
    """[start, end) отчётного периода и момент среза (None — весь год)."""
    tz = review_tz()
    start, end = year_bounds(year, tz)
    cut = review_cutoff(year)
    cut_at = None
    if cut is not None:
        cut_at = datetime(cut.year, cut.month, cut.day, tzinfo=tz)
        if cut_at < end:
            end = cut_at
        else:
            cut_at = None
    return start, end, cut_at


_TG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_MAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")
CONTACT_LEAD = "Пожелания, вопросы, замечания и предложения — пишите"
CONTACT_LABEL = CONTACT_LEAD + " в Telegram"
CONTACT_LABEL_MAIL = CONTACT_LEAD + " на почту"
CONTACT_LABEL_OR_MAIL = "Или на почту"


def _contact_tg() -> str | None:
    raw = (os.getenv("YEAR_REVIEW_CONTACT_TG") or "").strip().lstrip("@")
    if raw and not _TG_RE.match(raw):
        logger.warning(f"[year_review] bad YEAR_REVIEW_CONTACT_TG={raw!r}, telegram hidden")
        return None
    return raw or None


def _contact_mail() -> str | None:
    raw = (os.getenv("YEAR_REVIEW_CONTACT_EMAIL") or "").strip()
    if raw and (len(raw) > 254 or not _MAIL_RE.match(raw)):
        logger.warning(f"[year_review] bad YEAR_REVIEW_CONTACT_EMAIL={raw!r}, email hidden")
        return None
    return raw or None


def review_contact() -> dict | None:
    """Контакт для обратной связи на финале: YEAR_REVIEW_CONTACT_TG (ник, можно с @)
    и/или YEAR_REVIEW_CONTACT_EMAIL. Нет ни одного валидного — блока нет.
    items — карточки по порядку: Telegram, потом почта."""
    tg, mail = _contact_tg(), _contact_mail()
    if not tg and not mail:
        return None
    items = []
    if tg:
        items.append({"kind": "telegram", "value": "@" + tg, "url": f"https://t.me/{tg}", "label": CONTACT_LABEL})
    if mail:
        items.append({"kind": "email", "value": mail, "url": f"mailto:{mail}",
                      "label": CONTACT_LABEL_OR_MAIL if tg else CONTACT_LABEL_MAIL})
    return {"telegram": tg, "email": mail, "url": items[0]["url"], "label": items[0]["label"], "items": items}


NEWBIE_DAYS = 14        # «с нами не так давно» — меньше двух недель к моменту среза
PEER_POINTS = 240       # сколько точек отдаём фронту (квантили, мин и макс всегда есть)
PEERS_TTL = 600         # после среза распределение не меняется, кэша хватает надолго
_peers_cache: dict = {}
_peers_lock = asyncio.Lock()


def _sample(counts: list, k: int = PEER_POINTS) -> list:
    """Отсортированные значения → не больше k точек по квантилям (крайние сохраняются)."""
    n = len(counts)
    if n <= k:
        return list(counts)
    return [counts[round(i * (n - 1) / (k - 1))] for i in range(k)]


async def _peer_counts(conn, start, end) -> list:
    """Запросы за период по каждому пользователю (≥ 1), по возрастанию.
    Те же фильтры, что у activity.requests: веб-чаты, без ответов бота и самоцикла."""
    key = (start.isoformat(), end.isoformat())
    hit = _peers_cache.get(key)
    if hit and time.monotonic() - hit[0] < PEERS_TTL:
        return hit[1]
    async with _peers_lock:
        hit = _peers_cache.get(key)
        if hit and time.monotonic() - hit[0] < PEERS_TTL:
            return hit[1]
        rows = await conn.fetch(
            """
            SELECT count(*)::int AS n
            FROM chats c
            JOIN users u ON u.id = c.user_id
            WHERE COALESCE(c.gateway_target, 'main') NOT IN ('telegram', 'max')
              AND NOT COALESCE(c.is_from_bot, FALSE)
              AND c.created_at >= $1 AND c.created_at < $2
              AND COALESCE(c.message_text, '') NOT LIKE $3
            GROUP BY c.user_id
            ORDER BY 1
            """,
            start, end, SELF_LOOP_PREFIX + "%",
        )
        counts = [int(r["n"]) for r in rows if r["n"]]
        _peers_cache.clear()
        _peers_cache[key] = (time.monotonic(), counts)
        return counts


def pack_peers(counts: list, you: int) -> dict | None:
    """Точки для горизонтальной диаграммы на слайде запросов. Шкала логарифмическая:
    при разбросе от единиц до десятков тысяч на линейной все, кроме лидера, слипаются у нуля."""
    if len(counts) < 3 or counts[0] == counts[-1] or not you:
        return None
    return {"users": len(counts), "min": counts[0], "max": counts[-1],
            "points": _sample(counts), "you": int(you), "scale": "log"}


def _iso(dt) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _pack_files(rows) -> dict:
    """Строки (ext, src, n) → {'generated': {...}, 'uploaded': {...}}."""
    got: dict = {}
    up: dict = {}
    for r in rows:
        target = got if (r["src"] == "agent") else up
        target[r["ext"]] = target.get(r["ext"], 0) + int(r["n"] or 0)

    def pack(counts: dict) -> dict:
        by_ext = sorted(({"ext": k, "count": v} for k, v in counts.items()),
                        key=lambda x: (-x["count"], x["ext"]))
        return {
            "total": sum(counts.values()),
            "by_ext": by_ext,
            "top_ext": by_ext[0]["ext"] if by_ext else None,
            "top_count": by_ext[0]["count"] if by_ext else 0,
        }

    return {"generated": pack(got), "uploaded": pack(up)}


# Ноль в итогах выглядит как пустота — обыгрываем словами (Павел: «цифры 0 быть
# не должно»). Фронт для нулевого значения берёт фразу из notes, а не число.
ZERO_TEXT = {
    "requests": "Ни одного запроса за год — в новом году ждём активностей!",
    "agent_dialogs": "Диалогов с агентом ещё не было — самое время начать первый",
    "dialogs": "Диалогов ещё не было — самое время начать первый",
    "agent_steps": "Агент пока не сделал ни шага — всё впереди",
    "tool_calls": "Инструменты в этом году не пригодились — в новом году наверстаем",
    "stops": "Ни одной остановки — агент всё доводил до конца",
    "longest_request": "Ни одного сообщения за год — напишите что-нибудь в новом году",
    "top_model": "Модель ещё не выбирали — в новом году определимся",
    "generated_files": "Агент пока ничего не собрал — в новом году ждём презентаций и документов",
    "uploaded_files": "Файлов в этом году не загружали — в новом году присылайте смелее",
    "generated_images": "Картинок не генерировали — в новом году нарисуем",
    "group_messages": "В общем чате вы пока молчали — напишите пару слов в новом году",
    "group_files": "В общем чате ничего не прикрепляли — в новом году покажите, что у вас есть",
    "active_days": "Активных дней пока нет — начните с первого запроса",
    "telegram": "Telegram ещё не подключён — самое время связать",
    "max": "MAX ещё не подключён — самое время связать",
    "top_skill": "Скиллы ещё не выбирали — присмотритесь к библиотеке",
    "tokens": "Токены пока не расходовались — всё впереди",
}


def build_notes(review: dict) -> dict:
    """Ключ → фраза для тех показателей, где значение нулевое/пустое."""
    a = review["activity"]
    f = review["files"]
    img = review["generated_images"]
    g = review["group_chat"]
    m = review["messengers"]
    checks = {
        "requests": a["requests"] == 0,
        "dialogs": a["dialogs"] == 0,
        "agent_dialogs": a["agent_dialogs"] == 0,
        "agent_steps": a["agent_steps"] == 0,
        "tool_calls": a["tool_calls"] == 0,
        "stops": a["stops"] == 0,
        "tokens": (a["tokens"]["input"] + a["tokens"]["output"]) == 0,
        "longest_request": review["longest_request"] is None,
        "top_model": review["top_model"] is None,
        "generated_files": f["generated"]["total"] == 0,
        "uploaded_files": f["uploaded"]["total"] == 0,
        "generated_images": img["total"] == 0,
        "group_messages": g["messages"] == 0,
        "group_files": g["files"] == 0,
        "active_days": a["active_days"] == 0,
        "telegram": not m["telegram"]["connected"],
        "max": not m["max"]["connected"],
        "top_skill": review["top_skill"] is None,
    }
    return {k: ZERO_TEXT[k] for k, is_zero in checks.items() if is_zero}


async def collect(conn, user_id: int, year: int) -> dict:
    """Собрать сводку пользователя за год. conn — asyncpg-подключение."""
    start, end, cutoff = review_bounds(year)
    tz = review_tz()
    tzn = review_tz_name()   # проверено регуляркой, в SQL подставляем литералом
    uid = int(user_id)
    loop = SELF_LOOP_PREFIX + "%"

    years_rows = await conn.fetch(
        f"""
        SELECT DISTINCT EXTRACT(YEAR FROM c.created_at AT TIME ZONE '{tzn}')::int AS y
        FROM chats c
        WHERE c.user_id = $1
          AND COALESCE(c.gateway_target, 'main') NOT IN ('telegram', 'max')
          AND NOT COALESCE(c.is_from_bot, FALSE)
          AND COALESCE(c.message_text, '') NOT LIKE $2
        ORDER BY y DESC
        """,
        uid, loop,
    )
    years = [int(r["y"]) for r in years_rows if r["y"] is not None]
    if year not in years:
        years.append(year)
        years.sort(reverse=True)

    act = await conn.fetchrow(
        f"""
        SELECT
            count(*) FILTER (WHERE NOT COALESCE(c.is_from_bot, FALSE))::int AS requests,
            count(*) FILTER (WHERE NOT COALESCE(c.is_from_bot, FALSE)
                               AND COALESCE(c.type_query, 'agent') <> 'model')::int AS agent_requests,
            count(*) FILTER (WHERE NOT COALESCE(c.is_from_bot, FALSE)
                               AND COALESCE(c.type_query, 'agent') = 'model')::int AS model_requests,
            count(DISTINCT c.chat_id)
                FILTER (WHERE NOT COALESCE(c.is_from_bot, FALSE))::int AS dialogs,
            count(DISTINCT c.chat_id)
                FILTER (WHERE NOT COALESCE(c.is_from_bot, FALSE)
                          AND COALESCE(c.type_query, 'agent') <> 'model')::int AS agent_dialogs,
            count(DISTINCT date_trunc('day', c.created_at AT TIME ZONE '{tzn}'))
                FILTER (WHERE NOT COALESCE(c.is_from_bot, FALSE))::int AS chat_days
        FROM chats c
        WHERE c.user_id = $1
          AND COALESCE(c.gateway_target, 'main') NOT IN ('telegram', 'max')
          AND c.created_at >= $2 AND c.created_at < $3
          AND COALESCE(c.message_text, '') NOT LIKE $4
        """,
        uid, start, end, loop,
    )

    bots = await conn.fetchrow(
        f"""
        WITH {_OWNED}
        SELECT
            COALESCE(SUM(c.agent_steps), 0)::bigint AS agent_steps,
            COALESCE(SUM(CASE WHEN jsonb_typeof(c.tool_calls) = 'array'
                              THEN jsonb_array_length(c.tool_calls) ELSE 0 END), 0)::bigint AS tool_calls,
            COALESCE(SUM(CASE WHEN COALESCE(c.tokens_usage->>'input_tokens', '') ~ '^[0-9]+$'
                              THEN (c.tokens_usage->>'input_tokens')::bigint ELSE 0 END), 0)::bigint AS tokens_in,
            COALESCE(SUM(CASE WHEN COALESCE(c.tokens_usage->>'output_tokens', '') ~ '^[0-9]+$'
                              THEN (c.tokens_usage->>'output_tokens')::bigint ELSE 0 END), 0)::bigint AS tokens_out,
            count(*) FILTER (WHERE COALESCE(c.message_text, '') LIKE $4)::int AS stops
        FROM chats c
        WHERE c.chat_id IN (SELECT chat_id FROM owned)
          AND c.created_at >= $2 AND c.created_at < $3
          AND COALESCE(c.is_from_bot, FALSE)
        """,
        uid, start, end, STOP_PREFIX + "%",
    )

    longest = await conn.fetchrow(
        """
        SELECT c.chat_id, c.message_id,
               char_length(c.message_text)::int AS chars,
               c.created_at,
               LEFT(btrim(c.message_text), 240) AS preview,
               COALESCE(m.renamed_title, m.auto_title) AS chat_title
        FROM chats c
        LEFT JOIN chat_sidebar_meta m
               ON m.chat_id = c.chat_id AND m.user_id = c.user_id
        WHERE c.user_id = $1
          AND COALESCE(c.gateway_target, 'main') NOT IN ('telegram', 'max')
          AND c.created_at >= $2 AND c.created_at < $3
          AND NOT COALESCE(c.is_from_bot, FALSE)
          AND COALESCE(btrim(c.message_text), '') <> ''
          AND COALESCE(c.message_text, '') NOT LIKE $4
        ORDER BY char_length(c.message_text) DESC
        LIMIT 1
        """,
        uid, start, end, loop,
    )

    model_rows = await conn.fetch(
        f"""
        WITH {_OWNED}
        SELECT btrim(c.model_type) AS model, count(*)::int AS n
        FROM chats c
        WHERE c.chat_id IN (SELECT chat_id FROM owned)
          AND c.created_at >= $2 AND c.created_at < $3
          AND c.is_from_bot = TRUE
          AND NULLIF(btrim(c.model_type), '') IS NOT NULL
        GROUP BY 1
        ORDER BY n DESC, model
        """,
        uid, start, end,
    )

    file_rows = await conn.fetch(
        f"""
        WITH {_OWNED}
        SELECT COALESCE(NULLIF(lower(btrim(f.file_ext)), ''), 'other') AS ext,
               CASE WHEN lower(COALESCE(f.source, 'user')) = 'agent'
                    THEN 'agent' ELSE 'user' END AS src,
               count(*)::int AS n
        FROM chat_files f
        WHERE f.user_id = $1
          AND f.created_at >= $2 AND f.created_at < $3
          AND f.chat_id IN (SELECT chat_id FROM owned)
        GROUP BY 1, 2
        """,
        uid, start, end,
    )

    tg = await conn.fetchval(
        "SELECT count(*)::int FROM telegram_chats WHERE added_by_user_id = $1 AND is_active",
        uid,
    )
    mx = await conn.fetchval(
        "SELECT count(*)::int FROM max_chats WHERE added_by_user_id = $1 AND is_active",
        uid,
    )

    skill_rows = await conn.fetch(
        """
        SELECT s.id, s.theme, COALESCE(s.uses_count, 0)::int AS uses
        FROM agent_skill_selected ss
        JOIN agent_skills s ON s.id = ss.skill_id
        WHERE ss.user_id = $1 AND NOT s.is_deleted
        ORDER BY COALESCE(s.uses_count, 0) DESC, ss.created_at ASC
        """,
        uid,
    )

    profile = await conn.fetchrow(
        "SELECT username, created_at FROM users WHERE id = $1", uid,
    )

    days_row = await conn.fetchrow(
        f"""
        WITH days AS (
            SELECT date_trunc('day', c.created_at AT TIME ZONE '{tzn}') AS d
            FROM chats c
            WHERE c.user_id = $1
              AND COALESCE(c.gateway_target, 'main') NOT IN ('telegram', 'max')
              AND c.created_at >= $2 AND c.created_at < $3
              AND NOT COALESCE(c.is_from_bot, FALSE)
              AND COALESCE(c.message_text, '') NOT LIKE $4
            UNION
            SELECT date_trunc('day', g.created_at AT TIME ZONE '{tzn}')
            FROM group_messages g
            WHERE g.user_id = $1
              AND NOT g.is_deleted
              AND g.created_at >= $2 AND g.created_at < $3
        )
        SELECT count(*)::int AS active_days,
               count(*) FILTER (WHERE d NOT IN (
                   SELECT date_trunc('day', c2.created_at AT TIME ZONE '{tzn}') FROM chats c2
                   WHERE c2.user_id = $1 AND c2.created_at >= $2 AND c2.created_at < $3
                     AND NOT COALESCE(c2.is_from_bot, FALSE)
                     AND COALESCE(c2.gateway_target, 'main') NOT IN ('telegram', 'max')
               ))::int AS group_only_days
        FROM days
        """,
        uid, start, end, loop,
    )

    grp = await conn.fetchrow(
        f"""
        SELECT count(*)::int AS messages,
               count(DISTINCT date_trunc('day', g.created_at AT TIME ZONE '{tzn}'))::int AS active_days,
               count(DISTINCT g.room_id)::int AS rooms,
               count(DISTINCT g.room_id) FILTER (WHERE r.room_type = 'global')::int AS in_global,
               COALESCE(SUM(char_length(COALESCE(g.message_text, ''))), 0)::bigint AS chars
        FROM group_messages g
        JOIN group_rooms r ON r.id = g.room_id
        WHERE g.user_id = $1 AND NOT g.is_deleted AND NOT r.is_deleted
          AND g.created_at >= $2 AND g.created_at < $3
        """,
        uid, start, end,
    )

    grp_files = await conn.fetchval(
        """
        SELECT count(*)::int
        FROM group_message_files gf
        JOIN group_messages g ON g.id = gf.message_id
        WHERE g.user_id = $1 AND NOT g.is_deleted
          AND gf.created_at >= $2 AND gf.created_at < $3
        """,
        uid, start, end,
    )

    grp_room_total = await conn.fetchval(
        """
        SELECT count(*)::int
        FROM group_messages g
        JOIN group_rooms r ON r.id = g.room_id
        WHERE NOT g.is_deleted AND NOT r.is_deleted
          AND g.created_at >= $1 AND g.created_at < $2
        """,
        start, end,
    )

    grp_top_room = await conn.fetchrow(
        """
        SELECT COALESCE(NULLIF(btrim(r.title), ''), 'Общий чат') AS title,
               count(*)::int AS messages
        FROM group_messages g
        JOIN group_rooms r ON r.id = g.room_id
        WHERE g.user_id = $1 AND NOT g.is_deleted AND NOT r.is_deleted
          AND g.created_at >= $2 AND g.created_at < $3
        GROUP BY 1
        ORDER BY 2 DESC, 1
        LIMIT 1
        """,
        uid, start, end,
    )

    img_total = await conn.fetchval(
        """
        SELECT count(*)::int FROM generated_images
        WHERE user_id = $1 AND created_at >= $2 AND created_at < $3
        """,
        uid, start, end,
    )

    # цвет интерфейса: в palette лежит {"--accent": "#rrggbb"}; читаем прямо в SQL,
    # чтобы не зависеть от того, отдаёт ли пул jsonb словарём или строкой
    accent = await conn.fetchval(
        """
        SELECT CASE WHEN btrim(COALESCE(palette->>'--accent', '')) ~ '^#[0-9a-fA-F]{6}$'
                    THEN btrim(palette->>'--accent') END
        FROM user_preferences WHERE user_id = $1
        """,
        uid,
    )

    models = _pack_models(model_rows)
    skills = [{"id": int(r["id"]), "theme": r["theme"], "uses": int(r["uses"])}
              for r in skill_rows]

    now = datetime.now(timezone.utc)
    since = profile["created_at"] if profile else None
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)   # users.created_at — naive UTC
    since_local = since.astimezone(tz) if since is not None else None

    # последний день периода (исключительно): срез или завтра, если период ещё идёт
    last_excl = min(end.astimezone(tz).date(), (now.astimezone(tz) + timedelta(days=1)).date())
    # знаменатель доли — весь календарный год (365/366), у всех одинаковый
    days_total = (date(year + 1, 1, 1) - date(year, 1, 1)).days
    joined_this_year = since is not None and since >= start
    # пришёл после среза: в отчётный период он не попал, статистики по нему нет
    joined_after_cutoff = since is not None and since >= end
    # «с нами N дней» — календарные дни по поясу отчёта, день прихода считается,
    # до среза (или до сегодня): пришёл 20.12, срез 23.12 00:00 → 3 дня
    days_with_us = (max(0, (last_excl - since_local.date()).days)
                    if since_local is not None and not joined_after_cutoff else None)
    newbie = days_with_us is not None and 0 < days_with_us < NEWBIE_DAYS

    req_total = int(act["requests"] or 0)
    peers = pack_peers(await _peer_counts(conn, start, end), req_total) if req_total else None

    grp_rooms_total = int(grp_room_total or 0)
    grp_messages = int(grp["messages"] or 0)

    review = {
        "year": int(year),
        # from/to — [начало, конец) в UTC; cutoff — момент среза в поясе отчёта;
        # last_day — последний учтённый день по этому поясу
        "period": {"from": _iso(start), "to": _iso(end),
                   "cutoff": cutoff.isoformat() if cutoff else None,
                   "last_day": (end.astimezone(tz) - timedelta(days=1)).date().isoformat(),
                   "tz": tzn,
                   # Новый год уже наступил — финал поздравляет «С Новым», а не «С наступающим»
                   "new_year": now >= year_bounds(year, tz)[1]},
        "years": years,
        "user": {
            "username": profile["username"] if profile else None,
            "since": _iso(since),
            "since_label": _day_label(since_local, year) if since_local is not None else None,
            "joined_this_year": joined_this_year,
            "joined_after_cutoff": joined_after_cutoff,
            "days_with_us": days_with_us,
            "newbie": newbie,
        },
        "activity": {
            "requests": int(act["requests"] or 0),
            "agent_requests": int(act["agent_requests"] or 0),
            "model_requests": int(act["model_requests"] or 0),
            "dialogs": int(act["dialogs"] or 0),
            "agent_dialogs": int(act["agent_dialogs"] or 0),
            "agent_steps": int(bots["agent_steps"] or 0),
            "tool_calls": int(bots["tool_calls"] or 0),
            "stops": int(bots["stops"] or 0),
            "chat_days": int(act["chat_days"] or 0),
            "active_days": int(days_row["active_days"] or 0),
            # знаменатель доли активных дней: дни календарного года
            "days_total": days_total,
            "days_share_pct": _round1(min(100.0, int(days_row["active_days"] or 0) * 100.0 / days_total)),
            "tokens": {
                "input": int(bots["tokens_in"] or 0),
                "output": int(bots["tokens_out"] or 0),
            },
        },
        "longest_request": (
            {
                "chars": int(longest["chars"] or 0),
                "created_at": _iso(longest["created_at"]),
                "chat_id": longest["chat_id"],
                "message_id": longest["message_id"],
                "chat_title": longest["chat_title"],
                "preview": longest["preview"],
            }
            if longest else None
        ),
        "models": models,
        "top_model": next((x["model"] for x in models if x["model"] != "unknown"), None),
        "files": _pack_files(file_rows),
        "messengers": {
            "telegram": {"connected": int(tg or 0) > 0, "chats": int(tg or 0)},
            "max": {"connected": int(mx or 0) > 0, "chats": int(mx or 0)},
        },
        "skills": skills,
        "top_skill": next((x for x in skills if x["uses"] > 0), None),
        "group_chat": {
            "messages": grp_messages,
            "active_days": int(grp["active_days"] or 0),
            "rooms": int(grp["rooms"] or 0),
            "in_global": int(grp["in_global"] or 0) > 0,
            "files": int(grp_files or 0),
            "chars": int(grp["chars"] or 0),
            "room_messages_total": grp_rooms_total,
            "share_pct": _round1(grp_messages * 100.0 / grp_rooms_total) if grp_rooms_total else 0.0,
            "top_room": ({"title": grp_top_room["title"], "messages": int(grp_top_room["messages"])}
                         if grp_top_room else None),
        },
        "generated_images": {"total": int(img_total or 0)},
        "ui": {"accent": accent},
        "peers": peers,
        "contact": review_contact(),
    }
    review["notes"] = build_notes(review)
    review["variant"] = story_variant(review)
    review["story"] = build_story(review)
    review["shareable"] = has_stats(review["story"])
    return review


# ─────────────────────────── сюжет (слайды) ───────────────────────────
# Каждый слайд — одна мысль: подводка (lead), герой (value + unit) и
# пояснение (note). Слайда без данных нет вовсе: нулевой или пустой показатель
# просто выпадает из сюжета. Всегда есть только завязка и финал.


def _plural(n, one, few, many):
    """Форма слова после числа. Дробное число — всегда родительный падеж
    единственного числа, он совпадает с формой «few»: 0,7 запроса, 1,5 дня."""
    x = abs(float(n))
    if not x.is_integer():
        return few
    n = int(x)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _num(n):
    return f"{int(n):,}".replace(",", " ")


def _round1(x):
    """Округление до десятых «половина вверх», как во фронте:
    56.25 → 56.3 (round() и format дают банковское 56.2)."""
    return math.floor(float(x) * 10 + 0.5 + 1e-9) / 10


def _dec(x, digits=1):
    """Десятичная дробь по-русски: 75.0 → 75, 0.7 → 0,7, 56.25 → 56,3."""
    v = _round1(x) if digits == 1 else round(float(x), digits)
    t = f"{v:.{digits}f}".rstrip("0").rstrip(".")
    return (t or "0").replace(".", ",")


def _slide(sid, tone, kicker, lead, value, unit, headline, note, art=None):
    return {
        "id": sid,
        "tone": tone,
        "kicker": kicker,
        "lead": lead,
        "value": value,
        "unit": unit,
        "headline": headline,
        "note": note,
        "art": art,
    }


LONGEST_MIN_CHARS = 40
# слайды без статистики: если в сюжете только они, делиться нечем
_NO_STATS = ("intro", "late", "together", "finale")


def story_variant(review: dict) -> str:
    u = review.get("user") or {}
    if u.get("joined_after_cutoff"):
        return "late"
    if u.get("newbie"):
        return "newbie"
    return "regular"


def _finale(review: dict) -> dict:
    """Финал у всех один: поздравление и пожелание, без повтора цифр —
    они уже были на карточках. Контакт для обратной связи — review.contact."""
    y = review["year"]
    nxt = y + 1
    greet = (f"С Новым {nxt} годом!" if (review.get("period") or {}).get("new_year")
             else f"С наступающим {nxt} годом!")
    return _slide(
        "finale", "gold", "ФИНАЛ",
        "Спасибо, что вы с нами",
        None, None,
        greet,
        "Пусть новый год будет щедрым на смелые идеи, а рутину заберёт агент",
        art="tree",
    )


def _late_story(review: dict) -> list:
    """Пришёл после среза: собирать нечего, зовём в следующий год."""
    y = review["year"]
    return [
        _slide(
            "late", "blue", f"ИТОГИ {y}",
            "Вы с нами совсем недавно",
            None, None,
            f"Ваши итоги соберём в {y + 1} году",
            (f"В этом году мы не успели собрать по вам статистику. Ждём вас в {y + 1}-м: "
             "платформа и агент станут ещё насыщеннее и функциональнее"),
            art="spark",
        ),
        _finale(review),
    ]


def build_story(review: dict) -> list:
    """Слайды «Итогов года» в духе распаковки: один слайд — один факт."""
    variant = story_variant(review)
    if variant == "late":
        return _late_story(review)
    y = review["year"]
    a = review["activity"]
    f = review["files"]
    img = review["generated_images"]
    g = review["group_chat"]
    ms = review["messengers"]
    u = review["user"]
    slides = []
    newbie = variant == "newbie"

    req = a["requests"]
    days = a["active_days"]

    # 1. завязка
    if newbie:
        head = ("Вы с нами совсем недавно — а уже есть что вспомнить" if req
                else "Вы с нами совсем недавно — знакомство только начинается")
    elif req == 0:
        head = "Год был тихим. Но подарок мы всё равно приготовили"
    elif req < 50:
        head = "Год получился неспешным — и всё же есть что вспомнить"
    elif req < 1000:
        head = "Ух, каким насыщенным был ваш год!"
    else:
        head = "Вы устроили себе очень плотный год"
    intro_note = ("Листайте — вот что вы успели за первые дни" if newbie
                  else "Листайте — внутри всё, что случилось у вас за год")
    slides.append(_slide(
        "intro", "gold", "РАСПАКОВКА",
        f"Итоги {y} года",
        None, None,
        head,
        intro_note,
        art="spark",
    ))

    # 1а. новичок: меньше двух недель с нами — говорим об этом сразу
    if newbie:
        dw = u["days_with_us"]
        slides.append(_slide(
            "together", "red", "ЗНАКОМСТВО",
            "Вы с нами не так давно —",
            _num(dw), _plural(dw, "день", "дня", "дней"),
            "Дней вместе — " + _num(dw),
            ("Зато успели познакомиться с агентом. Дальше — больше" if req
             else "Самое интересное впереди: агент ждёт первую задачу"),
            art="handshake",
        ))

    # 2. запросы
    if req:
        ag, mo = a.get("agent_requests") or 0, a.get("model_requests") or 0
        # про дни здесь не пишем: это спойлер следующего слайда
        if ag and mo:
            note = f"Из них {_num(ag)} — агенту и {_num(mo)} — в режиме «Модель»"
        elif mo:
            note = "Все — в режиме «Модель»"
        else:
            note = "Каждый — новая задача для агента"
        slides.append(_slide(
            "requests", "blue", "ЗАПРОСЫ",
            "За это время вы отправили" if newbie else "За год вы отправили",
            _num(req), _plural(req, "запрос", "запроса", "запросов"),
            "Запросов — " + _num(req),
            note,
            art="chat",
        ))

    # 3. активные дни
    if days:
        share = a.get("days_share_pct")
        if share is None:
            share = _round1(min(100.0, days * 100.0 / 365))
        since_label = u.get("since_label")
        if since_label and u.get("joined_this_year"):
            note = f"Вы с нами с {since_label} — это {_dec(share)}% дней года"
        elif since_label:
            note = f"Это {_dec(share)}% дней года. Вы с нами с {since_label}"
        else:
            note = f"Это {_dec(share)}% дней года"
        slides.append(_slide(
            "days", "green", "ДНИ",
            "Вы заходили",
            _num(days), _plural(days, "день", "дня", "дней"),
            "Активных дней — " + _num(days),
            note,
            art="calendar",
        ))

    # 4. самый длинный запрос
    lr = review["longest_request"]
    # «рекорд» в пару слов выглядит насмешкой — такой слайд не показываем
    if lr and (lr["chars"] or 0) >= LONGEST_MIN_CHARS and (lr.get("preview") or "").strip():
        slides.append(_slide(
            "longest", "red", "САМЫЙ ДЛИННЫЙ ЗАПРОС",
            "Ваш рекорд —",
            _num(lr["chars"]), _plural(lr["chars"], "знак", "знака", "знаков"),
            (lr["preview"] or "").strip(),
            (f"Чат «{lr['chat_title']}»" if lr.get("chat_title") else "Один очень обстоятельный запрос"),
            art="quote",
        ))

    # 5. диалоги с агентом — без чатов в режиме «Модель»
    ad = a.get("agent_dialogs") or 0
    if ad:
        steps, tools = a.get("agent_steps") or 0, a.get("tool_calls") or 0
        if steps and tools:
            note = (f"Агент прошёл {_num(steps)} {_plural(steps, 'шаг', 'шага', 'шагов')} "
                    f"и {_num(tools)} {_plural(tools, 'раз', 'раза', 'раз')} взялся за инструменты")
        elif steps:
            note = f"Агент прошёл {_num(steps)} {_plural(steps, 'шаг', 'шага', 'шагов')}"
        else:
            note = "Агент отвечал без долгих рассуждений"
        slides.append(_slide(
            "agent", "gold", "ДИАЛОГИ С АГЕНТОМ",
            "Вы провели с агентом",
            _num(ad), _plural(ad, "диалог", "диалога", "диалогов"),
            "Диалогов с агентом — " + _num(ad),
            note,
            art="robot",
        ))

    # 6. модель года
    top_model = review["top_model"] if review.get("top_model") != "unknown" else None
    top_n = next((x["requests"] for x in review["models"] if x["model"] == top_model), 0)
    answers = sum(int(x["requests"] or 0) for x in review["models"] if x["model"] != "unknown")
    if top_model and top_n and answers:
        share_pct = _round1(top_n * 100.0 / answers)
        note = ("Единственный ответ агента — от этой модели" if answers == 1 else
                f"Все {_num(answers)} {_plural(answers, 'ответ', 'ответа', 'ответов')} агента — от этой модели"
                if top_n == answers else
                f"На эту модель пришлось {_num(top_n)} из {_num(answers)} {_plural(answers, 'ответа', 'ответов', 'ответов')} агента, {_dec(share_pct)}%")
        slides.append(_slide(
            "model", "blue", "МОДЕЛЬ ГОДА",
            "Чаще всего вы выбирали",
            None, None,
            top_model,
            note,
            art="model",
        ))

    # 7. собранные файлы
    gen = f["generated"]
    if gen["total"]:
        top = f"{str(gen['top_ext']).upper()} — {_num(gen['top_count'])} из {_num(gen['total'])} {_plural(gen['total'], 'файла', 'файлов', 'файлов')}"
        slides.append(_slide(
            "files", "green", "ФАЙЛЫ",
            "Агент собрал для вас",
            _num(gen["total"]), _plural(gen["total"], "файл", "файла", "файлов"),
            "Самый популярный формат — " + str(gen["top_ext"]).upper(),
            "Формат года: " + top,
            art="files",
        ))

    # 8. загруженные файлы
    up = f["uploaded"]
    if up["total"]:
        slides.append(_slide(
            "uploads", "green", "ЗАГРУЗКИ",
            "Вы принесли с собой",
            _num(up["total"]), _plural(up["total"], "файл", "файла", "файлов"),
            "Чаще всего — " + str(up["top_ext"]).upper(),
            f"Формат-лидер: {str(up['top_ext']).upper()} — {_num(up['top_count'])} из {_num(up['total'])} {_plural(up['total'], 'файла', 'файлов', 'файлов')}",
            art="upload",
        ))

    # 9. картинки
    if img["total"]:
        slides.append(_slide(
            "images", "red", "КАРТИНКИ",
            "Вы нарисовали",
            _num(img["total"]), _plural(img["total"], "картинку", "картинки", "картинок"),
            "Сгенерированных картинок — " + _num(img["total"]),
            "Все — в вашей галерее",
            art="image",
        ))

    # 10. общий чат — слайд есть, только если пользователь написал туда
    # хотя бы одно сообщение; иначе слайда нет вовсе
    if g["messages"]:
        share = g.get("share_pct") or 0
        note = (f"Это {_dec(share)}% всех сообщений общего чата" if share
                else "Спасибо, что были на связи с командой")
        if (g.get("rooms") or 0) > 1 and g.get("top_room"):
            note += f". Чаще всего — в чате «{g['top_room']['title']}»"
        slides.append(_slide(
            "group", "gold", "ОБЩИЙ ЧАТ",
            "В общем чате вы написали",
            _num(g["messages"]), _plural(g["messages"], "сообщение", "сообщения", "сообщений"),
            "В общем чате — " + _num(g["messages"]),
            note,
            art="group",
        ))

    # 11. скилл года
    sk = review["top_skill"]
    if sk and sk.get("uses"):
        slides.append(_slide(
            "skill", "blue", "СКИЛЛ ГОДА",
            "Ваш выбор —",
            None, None,
            sk["theme"],
            f"Использован {_num(sk['uses'])} {_plural(sk['uses'], 'раз', 'раза', 'раз')}",
            art="skill",
        ))

    # 12. мессенджеры
    tg, mx = ms["telegram"], ms["max"]
    if tg["connected"] or mx["connected"]:
        names = []
        if tg["connected"]:
            names.append(f"Telegram ({_num(tg['chats'])} {_plural(tg['chats'], 'чат', 'чата', 'чатов')})")
        if mx["connected"]:
            names.append(f"MAX ({_num(mx['chats'])} {_plural(mx['chats'], 'чат', 'чата', 'чатов')})")
        slides.append(_slide(
            "messengers", "green", "МЕССЕНДЖЕРЫ",
            "Вы были на связи в",
            None, None,
            " и ".join(names),
            "Агент отвечал вам и там тоже",
            art="messenger",
        ))

    # 13. цвет интерфейса
    accent = (review.get("ui") or {}).get("accent")
    if accent:
        slides.append(_slide(
            "accent", "gold", "ЦВЕТ ГОДА",
            "Ваш интерфейс был",
            None, None,
            accent.upper(),
            "Таким вы видели AuGent в этом году",
            art="palette",
        ))

    # 14. с нами (новичкам уже сказали это вторым слайдом)
    if u.get("days_with_us") and not newbie:
        note = "Спасибо, что вы с нами — и это только начало"
        slides.append(_slide(
            "together", "red", "ВМЕСТЕ",
            "Вы с AuGent уже",
            _num(u["days_with_us"]), _plural(u["days_with_us"], "день", "дня", "дней"),
            "Дней вместе — " + _num(u["days_with_us"]),
            note,
            art="handshake",
        ))

    # пустой год: кроме завязки показывать нечего — не обещаем карточек
    if not any(x["id"] not in _NO_STATS for x in slides):
        slides[0]["note"] = ("Карточки появятся, когда вы дадите агенту первую задачу" if newbie
                             else "Карточки появятся, когда вы начнёте работать с агентом")

    # 15. финал
    slides.append(_finale(review))
    return slides


def has_stats(story: list) -> bool:
    """Есть ли в сюжете карточки со статистикой — тогда на финале есть «Поделиться»."""
    return any((x or {}).get("id") not in _NO_STATS for x in story)


_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
           "июля", "августа", "сентября", "октября", "ноября", "декабря"]


def _day_label(dt, year: int) -> str:
    """12 марта — если пришёл в отчётном году, иначе 12 марта 2024."""
    s = f"{dt.day} {_MONTHS[dt.month - 1]}"
    return s if dt.year == int(year) else f"{s} {dt.year}"


def _fmt_date(iso: str) -> str:
    """2024-03-12 → 12 марта 2024 г."""
    try:
        y, m, d = (int(x) for x in iso.split("-"))
        return f"{d} {_MONTHS[m - 1]} {y} г."
    except Exception:
        return iso


@router.get("/year-review")
async def year_review(
    user_id: int = Query(..., ge=1),
    year: int | None = Query(None, ge=2020, le=2100),
):
    """Итоги года. year не задан — текущий год по поясу отчёта (МСК)."""
    pool = _ready()
    y = int(year) if year is not None else datetime.now(review_tz()).year
    try:
        async with pool.acquire() as conn:
            return await collect(conn, user_id, y)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[year_review] uid={user_id} year={y}: {e!r}")
        raise HTTPException(status_code=500, detail="Не удалось собрать итоги года")
