#!/usr/bin/env python3
"""
Уплотнение users.id после прожига users_id_seq.

ЗАЧЕМ:
    До фикса add_user каждый вход через Authentik делал INSERT ... ON CONFLICT
    DO NOTHING и сжигал значение users_id_seq. При ~315 пользователях id дошли
    до 1,4 млн. Скрипт возвращает id в плотный диапазон.

ЧТО ДЕЛАЕТ:
    Пользователи с id <= --keep-upto (по умолчанию 56: до этого id прожига не
    было, там же id админов) не меняются. Остальные получают id подряд с
    keep_upto+1 в порядке старых id, так что порядок id по-прежнему совпадает
    с порядком регистрации. В одной транзакции переписываются:
      - users.id и все целочисленные колонки из REMAP_COLUMNS (с FK и без);
      - значения ключей "user_id"/"*_user_id" на любой глубине в JSON-колонках из
        JSON_REMAP и ключи-id объектов в JSON_KEYMAP (реакции групповых чатов);
      - vault.user_secrets.secret_enc: в шифротексте зашит user_id, поэтому ключ
        расшифровывается старым id и шифруется новым;
      - users_id_seq перезапускается с max(id)+1 (ALTER SEQUENCE, откатывается с транзакцией).
    Карта old_id -> new_id остаётся в public.user_id_remap (по ней работает reverse).

ЗАЩИТА:
    - Целочисленная колонка, похожая на ссылку на пользователя (или с FK на
      users), которой нет ни в REMAP_COLUMNS, ни в EXCLUDE_COLUMNS, останавливает
      скрипт. То же для JSON-колонки, где есть "user_id" со старым id.
    - id из Telegram/MAX не должны совпадать со старыми id, а значения-«сироты»
      не должны совпадать с новыми id: иначе чужие строки привязались бы к
      пользователю. В обоих случаях скрипт останавливается.
    - Перед COMMIT сверяются гистограммы значений всех колонок до и после,
      строки users (кроме id), набор FK, сиквенс и расшифровка vault.
      Любое расхождение -> ROLLBACK.
    - apply/reverse отказываются работать, если к БД подключены другие клиенты.
    - Триггеры на время транзакции выключены (session_replication_role=replica),
      чтобы не трогать updated_at и аудит. FK снимаются и ставятся заново
      с проверкой всех строк.

ПОРЯДОК РАБОТ:
    1. Сначала выкатить фикс add_user (ветка fix/users-id-sequence-burn), иначе прожиг продолжится.
    2. Бэкап: postgres/backup.sh --verify (из корня репозитория, код выхода должен быть 0)
    3. Остановить всё, что пишет в БД и Kafka (шлюзы, боты, agent_service, chats_service,
       chats-consumer после того, как он дочитает очередь). postgres и redis оставить.
    4. plan -> apply --rehearse -> apply --map-csv ... (команды ниже).
    5. redis --execute: в Redis кеши со старыми id; устройства Device Bridge надо будет подключить заново.
    6. Новый SECRET_KEY: в cookie-токене лежит user_id, старый токен указывал бы на другого
       пользователя (старый id 140 становится чужим новым id). Пользователи с паролем войдут заново,
       вход через Authentik не затронут.
    7. Поправить id в .env, которые напечатает скрипт (ADMINS_INFO, WHATSNEW_PREVIEW_USERS).
    8. Запустить сервисы.

ЗАПУСК (сервисы остановлены, postgres и redis работают; нужен суперпользователь БД):
    docker compose run --rm --no-deps auth_service python scripts/compact_user_ids.py plan
    docker compose run --rm --no-deps auth_service python scripts/compact_user_ids.py apply --rehearse
    docker compose run --rm --no-deps auth_service python scripts/compact_user_ids.py apply --map-csv /app/user_id_remap.csv
    docker compose run --rm --no-deps auth_service python scripts/compact_user_ids.py redis            # что найдено
    docker compose run --rm --no-deps auth_service python scripts/compact_user_ids.py redis --execute  # удалить
    откат:  ... compact_user_ids.py reverse --batch <batch> [--rehearse]

    Подключение: --dsn или DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME из env.
    Для vault нужны USER_SECRETS_KEYS или FERNET_KEY (есть в env auth_service).

КОДЫ ВОЗВРАТА:
    0 — успех (plan, репетиция или применено)
    2 — проверки не пройдены, ничего не изменено
    3 — ошибка БД/подключения, ничего не изменено
"""

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import uuid
from collections import Counter

import asyncpg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Временные значения на время перестановки: -(TMP_BASE + new_id). Двухфазная
# запись нужна из-за уникальных индексов: новый id одного пользователя может
# совпасть со старым id другого (так с id 140).
TMP_BASE = 1_000_000_000
INT_LIMITS = {"smallint": 32767, "integer": 2147483647, "bigint": 9223372036854775807}

# (схема, таблица, колонка, условие на строки) — значения колонки это users.id.
REMAP_COLUMNS = [
    ("public", "users", "id", None),
    ("public", "agent_journal", "user_id", None),
    ("public", "agent_loop_tasks", "user_id", None),
    ("public", "agent_skill_likes", "user_id", None),
    ("public", "agent_skill_selected", "user_id", None),
    ("public", "agent_skills", "published_by_user_id", None),
    ("public", "agent_tasks", "user_id", None),
    ("public", "article_reviews", "user_id", None),
    ("public", "article_translations", "user_id", None),
    ("public", "chat_files", "user_id", None),
    ("public", "chat_poll_answers", "user_id", None),
    ("public", "chat_reads", "user_id", None),
    ("public", "chat_sidebar_meta", "user_id", None),
    ("public", "chat_types", "username", None),  # integer, по смыслу id владельца
    ("public", "chat_types_agent", "user_id", None),
    ("public", "chats", "user_id", None),
    ("public", "chats_forks", "user_id", None),
    ("public", "chats_group", "user_id", None),
    ("public", "chats_group", "added_by", None),
    ("public", "editor_workspaces", "user_id", None),
    ("public", "events", "user_id", None),
    ("public", "favorites", "user_id", None),
    ("public", "feedbacks", "user_id", None),
    ("public", "generated_images", "user_id", None),
    ("public", "group_messages", "user_id", None),
    ("public", "group_room_members", "user_id", None),
    ("public", "group_rooms", "created_by", None),
    ("public", "max_chats", "added_by_user_id", None),
    ("public", "max_triggers", "added_by_user_id", "added_by_source IS DISTINCT FROM 'max'"),
    ("public", "privileged_users", "user_id", None),
    ("public", "push_subscriptions", "user_id", None),
    ("public", "sandbox_users", "user_id", None),
    ("public", "search_requests", "user_id", None),
    ("public", "telegram_chats", "added_by_user_id", None),
    ("public", "telegram_triggers", "added_by_user_id", "added_by_source IS DISTINCT FROM 'tg'"),
    ("public", "token_log", "user_id", None),
    ("public", "user_articles", "user_id", None),
    ("public", "user_avatars", "user_id", None),
    ("public", "user_onboarding", "user_id", None),
    ("public", "user_preferences", "user_id", None),
    ("public", "user_seen_updates", "user_id", None),
    ("public", "user_settings", "user_id", None),
    ("snow", "snowmen", "user_id", None),
    ("vault", "user_secrets", "user_id", None),
]

# Похожие на ссылку колонки, которые хранят НЕ users.id.
EXCLUDE_COLUMNS = {
    ("public", "sandbox_users", "uid"): "linux uid в песочнице",
    ("public", "telegram_chat_members", "user_id"): "id пользователя Telegram",
    ("public", "telegram_start_log", "user_id"): "id пользователя Telegram",
    ("public", "max_chat_members", "user_id"): "id пользователя MAX",
    ("public", "user_id_remap", "old_id"): "карта этого скрипта",
    ("public", "user_id_remap", "new_id"): "карта этого скрипта",
}

# Колонки с id мессенджеров: ни одно такое значение не должно совпасть со старым id.
FOREIGN_ID_COLUMNS = [
    ("public", "telegram_chat_members", "user_id", None),
    ("public", "telegram_start_log", "user_id", None),
    ("public", "max_chat_members", "user_id", None),
    ("public", "telegram_triggers", "added_by_user_id", "added_by_source = 'tg'"),
    ("public", "max_triggers", "added_by_user_id", "added_by_source = 'max'"),
]

# JSON-колонки, где "user_id" (на любой глубине) — это users.id.
JSON_REMAP = {
    ("public", "agent_tasks", "owner"),
    ("public", "agent_journal", "context"),
    ("public", "agent_journal_audit", "row_data"),
    ("public", "knowledge", "metadata_knowledge"),
    ("public", "chats", "reactions"),
}
# Ключ "user_id" или "*_user_id" (reporter_user_id и т.п.) на любой глубине.
JSON_KEY_RE = re.compile(r"(^|_)user_id$")
JSON_PATH = 'lax $.** ? (@.type() == "object").keyvalue() ? (@.key like_regex "(^|_)user_id$").value'
# JSON-колонки, где users.id — это ключи объекта верхнего уровня: {"56": "🤩", "12239": "🤩"}.
JSON_KEYMAP = {
    ("public", "group_messages", "reactions"),
}
TOP_KEYS_PATH = 'lax $ ? (@.type() == "object").keyvalue().key'
ANY_KEYS_PATH = 'lax $.** ? (@.type() == "object").keyvalue().key'

NAME_RE = re.compile(r"(^|_)(user|users|owner|uid|member|author|sender|creator|participant|recipient|account)(_|$)"
                     r"|(^|_)by(_|$)")

# Ключи Redis, в которых есть users.id. Все — кеш или краткоживущее состояние.
REDIS_PATTERNS = [
    ("viewing:*", "кто смотрит чат (push)"),
    ("sidebar:ids:*", "чаты сайдбара владельца"),
    ("user:settings:state:*", "кеш настроек"),
    ("user:settings:notify_debounce:*", "дебаунс уведомлений"),
    ("skills:likes:state:*", "кеш лайков скиллов"),
    ("skills:selected:state:*", "кеш выбранных скиллов"),
    ("prefs:*", "кеш предпочтений auth_service"),
    ("pwdchg:fail:*", "счётчик неудачных смен пароля"),
    ("gc:read:*", "очередь отметок прочтения групповых чатов"),
    ("gw:device-bridge:*", "устройства Device Bridge: владелец = user_id, после удаления устройства надо подключить заново"),
]

FAIL_AT = os.getenv("COMPACT_USER_IDS_FAIL_AT", "")  # только для тестов: имя шага, на котором упасть


class MigrationError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class Rehearsal(Exception):
    pass


def qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def qt(schema: str, table: str) -> str:
    return f"{qi(schema)}.{qi(table)}"


def fqn(s, t, c=None) -> str:
    return f"{s}.{t}" + (f".{c}" if c else "")


def _fail_hook(step: str):
    if FAIL_AT == step:
        raise RuntimeError(f"тестовый сбой на шаге {step}")


# --------------------------------------------------------------------------- каталог

async def load_columns(conn) -> dict:
    rows = await conn.fetch("""
        SELECT n.nspname s, c.relname t, a.attname col, format_type(a.atttypid, NULL) typ
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
          AND a.attnum > 0 AND NOT a.attisdropped
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg\\_%'
    """)
    return {(r["s"], r["t"], r["col"]): r["typ"] for r in rows}


async def load_fks(conn, targets: set) -> list:
    """FK, у которых ссылающаяся или целевая колонка входит в перенумеровку."""
    rows = await conn.fetch("""
        SELECT c.conname, n.nspname s, r.relname t, pg_get_constraintdef(c.oid) def,
               ARRAY(SELECT attname FROM pg_attribute WHERE attrelid = c.conrelid AND attnum = ANY(c.conkey)) cols,
               fn.nspname fs, fr.relname ft,
               ARRAY(SELECT attname FROM pg_attribute WHERE attrelid = c.confrelid AND attnum = ANY(c.confkey)) fcols
        FROM pg_constraint c
        JOIN pg_class r ON r.oid = c.conrelid JOIN pg_namespace n ON n.oid = r.relnamespace
        JOIN pg_class fr ON fr.oid = c.confrelid JOIN pg_namespace fn ON fn.oid = fr.relnamespace
        WHERE c.contype = 'f'
        ORDER BY n.nspname, r.relname, c.conname
    """)
    out = []
    for r in rows:
        src = {(r["s"], r["t"], c) for c in r["cols"]}
        dst = {(r["fs"], r["ft"], c) for c in r["fcols"]}
        if (src | dst) & targets:
            out.append(dict(r))
    return out


async def check_superuser(conn):
    if not await conn.fetchval("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"):
        raise MigrationError(2, "Нужен суперпользователь БД (DB_USER=postgres или --dsn): скрипт читает vault "
                                "и снимает FK во всех схемах.")


async def other_sessions(conn) -> list:
    return await conn.fetch("""
        SELECT pid, usename, application_name, client_addr::text, state
        FROM pg_stat_activity
        WHERE datname = current_database() AND pid <> pg_backend_pid() AND backend_type = 'client backend'
    """)


# --------------------------------------------------------------------------- план

async def build_map(conn, mode: str, keep_upto: int, batch: str | None) -> dict:
    if mode == "reverse":
        if not await conn.fetchval("SELECT to_regclass('public.user_id_remap') IS NOT NULL"):
            raise MigrationError(2, "Таблицы public.user_id_remap нет: откатывать нечего.")
        rows = await conn.fetch("SELECT new_id AS cur, old_id AS target FROM public.user_id_remap "
                                "WHERE batch = $1 AND reverted_at IS NULL", batch)
        if not rows:
            raise MigrationError(2, f"В user_id_remap нет неоткаченных строк batch={batch}.")
    else:
        rows = await conn.fetch("""
            SELECT id AS cur, $1::bigint + row_number() OVER (ORDER BY id) AS target
            FROM users WHERE id > $1 ORDER BY id
        """, keep_upto)
    return {int(r["cur"]): int(r["target"]) for r in rows if int(r["cur"]) != int(r["target"])}


async def int_hist(conn, s, t, c, cond=None) -> Counter:
    where = f" WHERE ({cond})" if cond else ""
    rows = await conn.fetch(f"SELECT {qi(c)} v, count(*) n FROM {qt(s, t)}{where} GROUP BY 1")
    return Counter({r["v"]: r["n"] for r in rows})


async def json_hist(conn, s, t, c, path=JSON_PATH) -> Counter:
    rows = await conn.fetch(
        f"SELECT v #>> '{{}}' v, count(*) n FROM {qt(s, t)} x, "
        f"jsonb_path_query(x.{qi(c)}::jsonb, $1::jsonpath) v GROUP BY 1", path)
    return Counter({r["v"]: r["n"] for r in rows})


def _json_int(v):
    if v is None:
        return None
    v = str(v)
    return int(v) if re.fullmatch(r"-?\d{1,19}", v) else None


async def build_plan(conn, mode: str, keep_upto: int, batch: str | None, vault_allow_broken: bool) -> dict:
    cols = await load_columns(conn)
    problems, notes = [], []

    targets = []
    for s, t, c, cond in REMAP_COLUMNS:
        typ = cols.get((s, t, c))
        if typ is None:
            notes.append(f"нет в БД, пропуск: {fqn(s, t, c)}")
            continue
        if typ not in INT_LIMITS:
            problems.append(f"{fqn(s, t, c)}: тип {typ}, ожидался целочисленный")
            continue
        if cond:
            for colname in re.findall(r"\b([a-z_]+)\s+(?:IS|=)", cond):
                if (s, t, colname) not in cols:
                    problems.append(f"{fqn(s, t, c)}: в условии колонка {colname}, её нет в таблице")
        targets.append((s, t, c, cond, typ))
    target_keys = {(s, t, c) for s, t, c, _, _ in targets}

    fks = await load_fks(conn, target_keys | {("public", "users", "id")})
    fk_cols = set()
    for fk in fks:
        if len(fk["cols"]) != 1:
            problems.append(f"составной FK {fk['conname']} на {fqn(fk['s'], fk['t'])}: {fk['def']}")
        for c in fk["cols"]:
            fk_cols.add((fk["s"], fk["t"], c))
        for c in fk["fcols"]:
            fk_cols.add((fk["fs"], fk["ft"], c))

    suspicious = {k for k, typ in cols.items() if typ in INT_LIMITS and NAME_RE.search(k[2])} | fk_cols
    unclassified = sorted(k for k in suspicious if k not in target_keys and k not in EXCLUDE_COLUMNS
                          and k != ("public", "users", "id"))
    for k in unclassified:
        problems.append(f"неклассифицированная колонка {fqn(*k)} ({cols.get(k)}): добавьте в REMAP_COLUMNS "
                        f"или EXCLUDE_COLUMNS")

    m = await build_map(conn, mode, keep_upto, batch)
    plan = {"targets": targets, "fks": fks, "map": m, "problems": problems, "notes": notes, "cols": cols,
            "json_targets": [], "json_other": [], "json_keymap": [], "vault": [], "changes": {}}
    if not m:
        return plan

    # Карта: новые id уникальны, не заняты, влезают в тип и во временный диапазон.
    users_ids = {r["id"] for r in await conn.fetch("SELECT id FROM users")}
    missing = [o for o in m if o not in users_ids]
    if missing:
        problems.append(f"в карте есть id, которых нет в users: {missing[:10]}")
    if len(set(m.values())) != len(m):
        problems.append("новые id в карте повторяются")
    occupied = sorted((set(m.values()) & users_ids) - set(m))
    if occupied:
        problems.append(f"новые id уже заняты пользователями вне карты: {occupied[:10]}")
    max_new = max(m.values())
    for s, t, c, cond, typ in targets:
        if max_new > INT_LIMITS[typ] or TMP_BASE + max_new > INT_LIMITS[typ]:
            problems.append(f"{fqn(s, t, c)} ({typ}): не помещаются новые или временные значения")
        n = await conn.fetchval(f"SELECT count(*) FROM {qt(s, t)} WHERE {qi(c)} <= $1", -TMP_BASE)
        if n:
            problems.append(f"{fqn(s, t, c)}: {n} строк со значением <= -{TMP_BASE}, временный диапазон занят")

    old_ids, new_ids = set(m), set(m.values())

    # id мессенджеров не должны совпадать со старыми id.
    for s, t, c, cond in FOREIGN_ID_COLUMNS:
        if (s, t, c) not in cols:
            continue
        h = await int_hist(conn, s, t, c, cond)
        hit = sorted(set(h) & old_ids)
        if hit:
            problems.append(f"{fqn(s, t, c)}{' [' + cond + ']' if cond else ''}: id мессенджера совпадают со "
                            f"старыми users.id {hit[:10]}, строки нельзя отличить")

    # Сироты (значения не из users) не должны совпасть с новыми id.
    for s, t, c, cond, typ in targets:
        if (s, t, c) == ("public", "users", "id"):
            continue
        h = await int_hist(conn, s, t, c, cond)
        orphans_hit = sorted((set(h) - users_ids - {None}) & new_ids)
        if orphans_hit:
            problems.append(f"{fqn(s, t, c)}: значения {orphans_hit[:10]} не из users совпадают с новыми id")
        plan["changes"][(s, t, c)] = sum(n for v, n in h.items() if v in m)

    # JSON-колонки
    def ints(h):
        out = Counter()
        for v, n in h.items():
            iv = _json_int(v)
            if iv is not None:
                out[iv] += n
        return out

    for (s, t, c), typ in sorted(cols.items()):
        if typ not in ("json", "jsonb"):
            continue
        keys = ints(await json_hist(conn, s, t, c, ANY_KEYS_PATH))
        if (s, t, c) in JSON_KEYMAP:
            plan["json_keymap"].append((s, t, c, typ))
            top = ints(await json_hist(conn, s, t, c, TOP_KEYS_PATH))
            plan["changes"][(s, t, c, "keys")] = sum(n for v, n in top.items() if v in m)
            hit = sorted((set(top) - users_ids) & new_ids)
            if hit:
                problems.append(f"{fqn(s, t, c)}: ключи {hit[:10]} не из users совпадают с новыми id")
            if set(keys) - set(top) & old_ids:
                problems.append(f"{fqn(s, t, c)}: старые id встречаются ключами не только на верхнем уровне")
        elif set(keys) & old_ids:
            problems.append(f"неклассифицированная JSON-колонка {fqn(s, t, c)}: ключи объектов совпадают со "
                            f"старыми id {sorted(set(keys) & old_ids)[:10]} — добавьте в JSON_KEYMAP или разберитесь")
        vals = ints(await json_hist(conn, s, t, c))
        if (s, t, c) in JSON_REMAP:
            plan["json_targets"].append((s, t, c, typ))
            plan["changes"][(s, t, c)] = sum(n for v, n in vals.items() if v in m)
            hit = sorted((set(vals) - users_ids) & new_ids)
            if hit:
                problems.append(f"{fqn(s, t, c)}: user_id {hit[:10]} не из users совпадают с новыми id")
        else:
            plan["json_other"].append((s, t, c, typ))
            hit = sorted(set(vals) & old_ids)
            if hit:
                problems.append(f"неклассифицированная JSON-колонка {fqn(s, t, c)}: user_id {hit[:10]} — "
                                f"добавьте в JSON_REMAP или разберитесь")

    # vault: ключи расшифровываются текущим id до перенумеровки.
    if ("vault", "user_secrets", "user_id") in target_keys:
        rows = await conn.fetch("SELECT id, user_id, provider, name, secret_enc FROM vault.user_secrets "
                                "WHERE user_id = ANY($1::bigint[]) ORDER BY id", list(m))
        if rows:
            try:
                import user_secrets as us
                us._f()
            except Exception as e:
                raise MigrationError(2, f"В vault {len(rows)} ключей у перенумеруемых пользователей, но модуль "
                                        f"user_secrets или ключи шифрования недоступны: {e}")
            broken = []
            for r in rows:
                plain = us.decrypt(r["user_id"], r["provider"], r["name"], r["secret_enc"])
                if plain is None:
                    broken.append(r["id"])
                plan["vault"].append({"id": r["id"], "cur": r["user_id"], "target": m[r["user_id"]],
                                      "provider": r["provider"], "name": r["name"], "plain": plain})
            if broken and not vault_allow_broken:
                problems.append(f"vault: {len(broken)} ключей не расшифровываются уже сейчас (id {broken[:10]}). "
                                f"Они перенесутся как есть, только с --vault-allow-broken")
    return plan


def print_plan(plan: dict, mode: str):
    m = plan["map"]
    print(f"== режим: {mode}")
    for n in plan["notes"]:
        print(f"   {n}")
    if not m:
        print("== перенумеровывать нечего")
        return
    pairs = sorted(m.items())
    print(f"== пользователей к перенумерации: {len(m)}; {pairs[0][0]}->{pairs[0][1]} ... {pairs[-1][0]}->{pairs[-1][1]}")
    print("== строк к изменению:")
    for k, n in sorted(plan["changes"].items(), key=lambda kv: tuple(map(str, kv[0]))):
        if n:
            print(f"   {fqn(*k[:3]) + (' (json-ключи)' if len(k) > 3 else ''):55s} {n}")
    print(f"== FK, которые будут сняты и поставлены заново: {len(plan['fks'])}")
    print(f"== ключей vault к перешифровке: {len(plan['vault'])}")
    env_ids(m)
    if plan["problems"]:
        print("== ПРОБЛЕМЫ (ничего не изменено):")
        for p in plan["problems"]:
            print(f"   - {p}")


def env_ids(m: dict):
    """id из env, которые надо поправить вручную после миграции."""
    found = []
    raw = os.getenv("ADMINS_INFO")
    if raw:
        try:
            data = json.loads(raw)
            for item in data if isinstance(data, list) else []:
                uid = item.get("user_id") if isinstance(item, dict) else None
                if uid is not None and int(uid) in m:
                    found.append(f"ADMINS_INFO user_id {uid} -> {m[int(uid)]}")
        except (ValueError, TypeError):
            found.append("ADMINS_INFO не разобран, проверьте вручную")
    for var in ("WHATSNEW_PREVIEW_USERS",):
        for part in re.split(r"[,\s]+", os.getenv(var, "")):
            if part.isdigit() and int(part) in m:
                found.append(f"{var} {part} -> {m[int(part)]}")
    if found:
        print("== поправьте в .env:")
        for f in found:
            print(f"   {f}")


# --------------------------------------------------------------------------- снимок и сверка

async def snapshot(conn, plan: dict) -> dict:
    snap = {"int": {}, "json": {}}
    seen = set()
    for s, t, c, cond, _ in plan["targets"]:
        snap["int"][(s, t, c, "in")] = await int_hist(conn, s, t, c, cond)
        if cond:
            snap["int"][(s, t, c, "out")] = await int_hist(conn, s, t, c, f"NOT COALESCE(({cond}), false)")
        seen.add((s, t, c))
    for k, typ in plan["cols"].items():
        if k[:2] == ("public", "user_id_remap"):
            continue
        if typ in INT_LIMITS and k not in seen and (NAME_RE.search(k[2]) or k in EXCLUDE_COLUMNS):
            snap["int"][(*k, "same")] = await int_hist(conn, *k)
    # JSON: "vals" — значения *user_id (меняются в JSON_REMAP), "keys" — ключи объектов
    # (меняются только в JSON_KEYMAP, и только на верхнем уровне).
    json_remap = {(s, t, c) for s, t, c, _ in plan["json_targets"]}
    keymap = {(s, t, c) for s, t, c, _ in plan["json_keymap"]}
    for s, t, c, _ in plan["json_targets"] + plan["json_other"]:
        k = (s, t, c)
        snap["json"][(*k, "vals", "remap" if k in json_remap else "same")] = await json_hist(conn, s, t, c)
        path = TOP_KEYS_PATH if k in keymap else ANY_KEYS_PATH
        snap["json"][(*k, "keys", "remap" if k in keymap else "same")] = await json_hist(conn, s, t, c, path)
    rows = await conn.fetch("SELECT id, username, md5((to_jsonb(u) - 'id')::text) h FROM users u")
    snap["users"] = {r["username"]: (r["id"], r["h"]) for r in rows}
    snap["fks"] = sorted((f["conname"], f["s"], f["t"], f["def"]) for f in await load_fks(
        conn, {(s, t, c) for s, t, c, _, _ in plan["targets"]}))
    snap["rows"] = {}
    for s, t in sorted({(s, t) for s, t, _ in plan["cols"]} - {("public", "user_id_remap")}):
        snap["rows"][(s, t)] = await conn.fetchval(f"SELECT count(*) FROM {qt(s, t)}")
    return snap


def _remap_int(h: Counter, m: dict) -> Counter:
    out = Counter()
    for v, n in h.items():
        out[m.get(v, v)] += n
    return out


def _remap_json(h: Counter, m: dict) -> Counter:
    out = Counter()
    for v, n in h.items():
        iv = _json_int(v)
        out[str(m[iv]) if iv in m else v] += n
    return out


def verify(before: dict, after: dict, m: dict) -> list:
    errs = []
    for k, h in before["int"].items():
        exp = _remap_int(h, m) if k[3] == "in" else h
        if after["int"].get(k) != exp:
            diff = (exp - after["int"].get(k, Counter())) + (after["int"].get(k, Counter()) - exp)
            errs.append(f"{fqn(*k[:3])} [{k[3]}]: гистограмма не сошлась, расхождение {dict(list(diff.items())[:5])}")
    for k, h in before["json"].items():
        exp = _remap_json(h, m) if k[4] == "remap" else h
        if after["json"].get(k) != exp:
            errs.append(f"{fqn(*k[:3])} JSON [{k[3]}/{k[4]}]: гистограмма не сошлась")
    if set(before["users"]) != set(after["users"]):
        errs.append("набор username в users изменился")
    for name, (old, h) in before["users"].items():
        new, h2 = after["users"].get(name, (None, None))
        if new != m.get(old, old) or h != h2:
            errs.append(f"users {name}: ожидался id {m.get(old, old)} и прежние поля, получено id {new}")
            break
    if before["fks"] != after["fks"]:
        errs.append(f"набор FK изменился: было {len(before['fks'])}, стало {len(after['fks'])}")
    if before["rows"] != after["rows"]:
        errs.append("число строк в таблицах изменилось")
    return errs


# --------------------------------------------------------------------------- применение

def _walk(obj, m: dict):
    changed = False
    if isinstance(obj, dict):
        for k, v in obj.items():
            if JSON_KEY_RE.search(k) and not isinstance(v, bool):
                iv = _json_int(v) if isinstance(v, (int, str)) else None
                if iv in m:
                    obj[k] = m[iv] if isinstance(v, int) else str(m[iv])
                    changed = True
                    continue
            if isinstance(v, (dict, list)):
                changed |= _walk(v, m)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                changed |= _walk(v, m)
    return changed


async def apply_changes(conn, plan: dict, mode: str, batch: str) -> dict:
    m = plan["map"]
    stats = {}
    await conn.execute("CREATE TEMP TABLE _cuid_map (cur bigint PRIMARY KEY, target bigint NOT NULL UNIQUE) "
                       "ON COMMIT DROP")
    await conn.copy_records_to_table("_cuid_map", records=list(m.items()), columns=["cur", "target"])

    for fk in plan["fks"]:
        await conn.execute(f"ALTER TABLE {qt(fk['s'], fk['t'])} DROP CONSTRAINT {qi(fk['conname'])}")
    _fail_hook("after_drop_fk")

    for s, t, c, cond, _ in plan["targets"]:
        extra = f" AND ({cond})" if cond else ""
        r1 = await conn.execute(
            f"UPDATE {qt(s, t)} x SET {qi(c)} = -({TMP_BASE} + mp.target) FROM _cuid_map mp "
            f"WHERE x.{qi(c)} = mp.cur{extra}")
        r2 = await conn.execute(f"UPDATE {qt(s, t)} SET {qi(c)} = -{qi(c)} - {TMP_BASE} WHERE {qi(c)} <= -{TMP_BASE}")
        n1, n2 = int(r1.split()[-1]), int(r2.split()[-1])
        if n1 != n2:
            raise MigrationError(2, f"{fqn(s, t, c)}: фаза 1 изменила {n1} строк, фаза 2 {n2}")
        stats[fqn(s, t, c)] = n1
    _fail_hook("after_int")

    for s, t, c, typ in plan["json_targets"]:
        rows = await conn.fetch(f"SELECT ctid::text tid, {qi(c)}::text v FROM {qt(s, t)} "
                                f"WHERE jsonb_path_exists({qi(c)}::jsonb, $1::jsonpath)", JSON_PATH)
        n = 0
        for r in rows:
            obj = json.loads(r["v"])
            if _walk(obj, m):
                await conn.execute(f"UPDATE {qt(s, t)} SET {qi(c)} = $1::text::{typ} WHERE ctid = $2::text::tid",
                                   json.dumps(obj, ensure_ascii=False), r["tid"])
                n += 1
        stats[fqn(s, t, c) + " (json)"] = n

    for s, t, c, typ in plan["json_keymap"]:
        rows = await conn.fetch(f"SELECT ctid::text tid, {qi(c)}::text v FROM {qt(s, t)} "
                                f"WHERE jsonb_typeof({qi(c)}::jsonb) = 'object'")
        n = 0
        for r in rows:
            obj = json.loads(r["v"])
            out, changed = {}, False
            for k, v in obj.items():
                ik = _json_int(k)
                nk = str(m[ik]) if ik in m else k
                if nk in out:
                    raise MigrationError(2, f"{fqn(s, t, c)}: после замены ключей совпали два ключа {nk}")
                out[nk] = v
                changed |= nk != k
            if changed:
                await conn.execute(f"UPDATE {qt(s, t)} SET {qi(c)} = $1::text::{typ} WHERE ctid = $2::text::tid",
                                   json.dumps(out, ensure_ascii=False), r["tid"])
                n += 1
        stats[fqn(s, t, c) + " (json-ключи)"] = n

    if plan["vault"]:
        import user_secrets as us
        for v in plan["vault"]:
            if v["plain"] is None:
                continue  # уже не читался до миграции (--vault-allow-broken)
            enc = us.encrypt(v["target"], v["provider"], v["name"], v["plain"])
            await conn.execute("UPDATE vault.user_secrets SET secret_enc = $1 WHERE id = $2 AND user_id = $3",
                               enc, v["id"], v["target"])
        stats["vault.user_secrets (перешифровано)"] = sum(1 for v in plan["vault"] if v["plain"] is not None)
    _fail_hook("after_vault")

    for fk in plan["fks"]:
        await conn.execute(f"ALTER TABLE {qt(fk['s'], fk['t'])} ADD CONSTRAINT {qi(fk['conname'])} {fk['def']}")

    seq = await conn.fetchval("SELECT pg_get_serial_sequence('public.users', 'id')")
    if not seq:
        raise MigrationError(2, "Не найден сиквенс users.id")
    # ALTER SEQUENCE RESTART откатывается вместе с транзакцией, setval() — нет.
    seq_q = await conn.fetchval("SELECT $1::regclass::text", seq)
    mx = await conn.fetchval("SELECT max(id) FROM users")
    await conn.execute(f"ALTER SEQUENCE {seq_q} RESTART WITH {int(mx) + 1}")
    stats["users_id_seq: следующий id"] = int(mx) + 1

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS public.user_id_remap (
            id          bigserial PRIMARY KEY,
            old_id      bigint NOT NULL,
            new_id      bigint NOT NULL,
            username    text,
            batch       text NOT NULL,
            migrated_at timestamptz NOT NULL DEFAULT now(),
            reverted_at timestamptz
        )""")
    await conn.execute("CREATE INDEX IF NOT EXISTS user_id_remap_batch_idx ON public.user_id_remap (batch)")
    if mode == "reverse":
        await conn.execute("UPDATE public.user_id_remap SET reverted_at = now() WHERE batch = $1 AND reverted_at IS NULL",
                           batch)
    else:
        prev = await conn.fetchval("SELECT count(*) FROM public.user_id_remap WHERE reverted_at IS NULL "
                                   "AND (old_id = ANY($1::bigint[]) OR new_id = ANY($1::bigint[]))", list(m))
        if prev:
            raise MigrationError(2, f"{prev} старых id уже есть в user_id_remap: сначала разберитесь с прошлым запуском")
        await conn.execute("""
            INSERT INTO public.user_id_remap (old_id, new_id, username, batch)
            SELECT mp.cur, mp.target, u.username, $1 FROM _cuid_map mp JOIN users u ON u.id = mp.target
        """, batch)
    _fail_hook("before_verify")
    return stats


async def verify_vault(conn, plan: dict) -> list:
    if not plan["vault"]:
        return []
    import user_secrets as us
    errs = []
    for v in plan["vault"]:
        if v["plain"] is None:
            continue
        r = await conn.fetchrow("SELECT user_id, secret_enc FROM vault.user_secrets WHERE id = $1", v["id"])
        if not r or r["user_id"] != v["target"] or us.decrypt(v["target"], v["provider"], v["name"], r["secret_enc"]) != v["plain"]:
            errs.append(f"vault id={v['id']}: после перешифровки ключ не читается новым id")
    return errs


async def run_db(args) -> int:
    conn = await connect(args)
    try:
        await check_superuser(conn)
        if args.cmd == "plan":
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                plan = await build_plan(conn, "forward", args.keep_upto, None, args.vault_allow_broken)
            print_plan(plan, "plan (только чтение)")
            sess = await other_sessions(conn)
            if sess:
                print(f"== другие подключения к БД: {len(sess)} (для apply их быть не должно)")
                for r in sess[:20]:
                    print(f"   pid={r['pid']} {r['usename']} {r['application_name'] or ''} {r['client_addr'] or ''} {r['state']}")
            return 2 if plan["problems"] else 0

        mode = "reverse" if args.cmd == "reverse" else "forward"
        sess = await other_sessions(conn)
        if sess and not args.allow_active_sessions:
            for r in sess[:20]:
                print(f"   pid={r['pid']} {r['usename']} {r['application_name'] or ''} {r['client_addr'] or ''} {r['state']}")
            raise MigrationError(2, f"К БД подключены другие клиенты ({len(sess)}). Остановите сервисы "
                                    f"или запустите с --allow-active-sessions.")
        batch = args.batch if mode == "reverse" else (args.batch or uuid.uuid4().hex[:12])
        tr = conn.transaction()
        await tr.start()
        try:
            await conn.execute("SET LOCAL lock_timeout = '10s'")
            await conn.execute("SET LOCAL session_replication_role = replica")
            pre = await build_plan(conn, mode, args.keep_upto, batch, args.vault_allow_broken)
            tables = sorted({(s, t) for s, t, *_ in pre["targets"]} | {(s, t) for s, t, *_ in pre["json_targets"]}
                            | {(s, t) for s, t, *_ in pre["json_keymap"]}
                            | {(f["s"], f["t"]) for f in pre["fks"]})
            await conn.execute("LOCK TABLE public.users IN ACCESS EXCLUSIVE MODE")
            for s, t in tables:
                await conn.execute(f"LOCK TABLE {qt(s, t)} IN ACCESS EXCLUSIVE MODE")
            # План заново, уже под блокировками: данные между чтением и записью не меняются.
            plan = await build_plan(conn, mode, args.keep_upto, batch, args.vault_allow_broken)
            print_plan(plan, mode + (" --rehearse" if args.rehearse else ""))
            if plan["problems"]:
                raise MigrationError(2, "Проверки не пройдены, транзакция откатывается.")
            if not plan["map"]:
                await tr.rollback()
                return 0
            before = await snapshot(conn, plan)
            stats = await apply_changes(conn, plan, mode, batch)
            after = await snapshot(conn, plan)
            errs = verify(before, after, plan["map"]) + await verify_vault(conn, plan)
            if errs:
                for e in errs:
                    print(f"   - {e}")
                raise MigrationError(2, "Сверка до/после не сошлась, транзакция откатывается.")
            print("== изменено:")
            for k, n in stats.items():
                print(f"   {k:55s} {n}")
            print("== сверка до/после: ок")
            if args.map_csv:
                with open(args.map_csv, "w", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["old_id", "new_id"])
                    w.writerows(sorted(plan["map"].items()))
                print(f"== карта записана в {args.map_csv}")
            if args.rehearse:
                raise Rehearsal()
            await tr.commit()
        except Rehearsal:
            await tr.rollback()
            print("== репетиция: всё откатано, в БД ничего не изменилось")
            return 0
        except BaseException:
            await tr.rollback()
            raise
        print(f"== COMMIT, batch={batch}. Дальше: redis --execute, новый SECRET_KEY, правки .env, запуск сервисов.")
        return 0
    finally:
        await conn.close()


async def connect(args):
    if args.dsn:
        return await asyncpg.connect(args.dsn)
    need = ["DB_HOST", "DB_PORT", "DB_USER", "DB_NAME"]
    if not all(os.getenv(k) for k in need):
        raise MigrationError(3, "Не заданы --dsn или DB_HOST/DB_PORT/DB_USER/DB_NAME")
    return await asyncpg.connect(host=os.getenv("DB_HOST"), port=int(os.getenv("DB_PORT")), user=os.getenv("DB_USER"),
                                 password=os.getenv("DB_PASSWORD"), database=os.getenv("DB_NAME"))


async def run_redis(args) -> int:
    import redis.asyncio as aioredis
    url = args.redis_url or os.getenv("REDIS_URL", "redis://redis:6379/0")
    r = aioredis.from_url(url, decode_responses=True)
    total = 0
    try:
        for pattern, what in REDIS_PATTERNS:
            keys = [k async for k in r.scan_iter(match=pattern, count=1000)]
            total += len(keys)
            if keys and args.execute:
                for i in range(0, len(keys), 500):
                    await r.unlink(*keys[i:i + 500])
            print(f"   {pattern:35s} {len(keys):6d}  {what}")
    finally:
        await r.aclose()
    print(f"== {'удалено' if args.execute else 'найдено (ничего не удалено, нужен --execute)'}: {total}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Уплотнение users.id (см. docstring)")
    p.add_argument("--dsn")
    sub = p.add_subparsers(dest="cmd")
    for name in ("plan", "apply", "reverse"):
        sp = sub.add_parser(name)
        sp.add_argument("--keep-upto", type=int, default=56, help="id <= этого значения не меняются")
        sp.add_argument("--vault-allow-broken", action="store_true")
        if name != "plan":
            sp.add_argument("--rehearse", action="store_true", help="прогнать и откатить")
            sp.add_argument("--allow-active-sessions", action="store_true")
            sp.add_argument("--map-csv")
            sp.add_argument("--batch", required=(name == "reverse"))
    rp = sub.add_parser("redis")
    rp.add_argument("--redis-url")
    rp.add_argument("--execute", action="store_true")
    args = p.parse_args()
    if args.cmd is None:
        args = p.parse_args(["plan"] + sys.argv[1:])
    try:
        if args.cmd == "redis":
            return asyncio.run(run_redis(args))
        if args.keep_upto < 1:
            raise MigrationError(2, "--keep-upto должен быть >= 1")
        return asyncio.run(run_db(args))
    except MigrationError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        return e.code
    except (asyncpg.PostgresError, OSError) as e:
        print(f"[ERROR] БД: {type(e).__name__}: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
