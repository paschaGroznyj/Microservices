#!/usr/bin/env python3
"""
Скрипт миграции: назначает каждой папке воркспейса UID её владельца
и устанавливает права 700.

Запуск:
  python3 migrate_ws_uid.py           # dry-run (никаких изменений)
  python3 migrate_ws_uid.py --apply   # применить
  python3 migrate_ws_uid.py --apply --strict-after  # включить SANDBOX_UID_STRICT в .env

Таблица sandbox_users должна быть создана и заполнена до запуска (07_sandbox_users.sql).
Скрипт должен выполняться от root внутри agent_sandbox или на хосте
с доступом к /tmp/exec/workspaces и к postgres.
"""

import argparse
import json
import os
import sys
import asyncio
import asyncpg
from pathlib import Path
from datetime import datetime, timezone

WORKSPACES_ROOT = Path("/tmp/exec/workspaces")
LEGACY_UID = 1500        # sandboxrunner — текущий владелец всех папок
UNOWNED_UID = 60000      # для папок без записи в БД (только --apply)
LOG_PATH = Path("/tmp/migrate_ws_uid.jsonl")

DB_DSN = os.environ.get(
    "DB_URL",
    f"postgresql://{os.environ.get('DB_USER','postgres')}:{os.environ.get('DB_PASSWORD','')}"
    f"@{os.environ.get('DB_HOST','postgres')}:{os.environ.get('DB_PORT','5432')}"
    f"/{os.environ.get('DB_NAME','postgres')}"
)


async def load_mapping(conn) -> dict[str, int]:
    """workspace_id -> uid"""
    rows = await conn.fetch("""
        SELECT ew.workspace_id, su.uid
        FROM editor_workspaces ew
        JOIN sandbox_users su ON su.user_id = ew.user_id
    """)
    return {r["workspace_id"]: r["uid"] for r in rows}


def chown_tree(path: Path, uid: int):
    """Рекурсивный chown без следования по симлинкам."""
    os.lchown(path, uid, uid)
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            # .ws_meta не трогаем; секреты области (.ws_secrets) остаются root:root 0600
            if child.name == ".ws_meta" or (path.parent.name == "workspaces" and child.name.startswith(".ws_secrets")):
                continue
            chown_tree(child, uid)


def process_workspace(ws_id: str, uid: int | None, apply: bool) -> dict:
    path = WORKSPACES_ROOT / ws_id
    if not path.is_dir():
        return {"ws": ws_id, "status": "missing"}

    cur_stat = path.stat()
    cur_uid = cur_stat.st_uid
    cur_mode = oct(cur_stat.st_mode)[-4:]
    want_uid = uid if uid is not None else UNOWNED_UID
    want_mode = "0700"

    already_ok = (cur_uid == want_uid and cur_mode == want_mode)
    action = "skip" if already_ok else ("apply" if apply else "dry-run")

    if apply and not already_ok:
        chown_tree(path, want_uid)
        os.chmod(path, 0o700)

    return {
        "ws": ws_id,
        "uid_was": cur_uid,
        "uid_now": want_uid,
        "mode_was": cur_mode,
        "mode_now": want_mode,
        "status": action,
        "owner": "known" if uid is not None else "unowned",
    }


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--strict-after", action="store_true",
                        help="После apply прописать SANDBOX_UID_STRICT=1 в .env")
    args = parser.parse_args()

    if not WORKSPACES_ROOT.exists():
        print(f"ERROR: {WORKSPACES_ROOT} не существует", file=sys.stderr)
        sys.exit(1)

    conn = await asyncpg.connect(DB_DSN)
    mapping = await load_mapping(conn)
    await conn.close()

    dirs = sorted(
        d.name for d in WORKSPACES_ROOT.iterdir()
        if d.is_dir() and not d.name.startswith(".")
    )

    results = []
    for ws_id in dirs:
        uid = mapping.get(ws_id)
        r = process_workspace(ws_id, uid, args.apply)
        results.append(r)
        flag = "⚠" if r["owner"] == "unowned" else "✓"
        marker = "[DRY]" if r["status"] == "dry-run" else f"[{r['status'].upper()}]"
        print(f"{flag} {marker} {ws_id} uid {r['uid_was']}→{r['uid_now']} mode {r['mode_was']}→{r['mode_now']}")

    # Лог
    LOG_PATH.write_text("\n".join(json.dumps(r) for r in results))
    total = len(results)
    known = sum(1 for r in results if r["owner"] == "known")
    unowned = total - known
    changed = sum(1 for r in results if r["status"] in ("apply", "dry-run"))
    print(f"\nИтого: {total} папок, {known} с владельцем, {unowned} без владельца, {changed} требуют изменений")
    print(f"Лог: {LOG_PATH}")

    if args.apply and args.strict_after and unowned == 0:
        env_path = Path(".env")
        if env_path.exists():
            txt = env_path.read_text()
            if "SANDBOX_UID_STRICT=" in txt:
                txt = txt.replace("SANDBOX_UID_STRICT=0", "SANDBOX_UID_STRICT=1")
                env_path.write_text(txt)
                print("SANDBOX_UID_STRICT=1 прописан в .env")
            else:
                print("SANDBOX_UID_STRICT не найден в .env, добавь вручную")
        else:
            print(".env не найден рядом со скриптом")


if __name__ == "__main__":
    asyncio.run(main())
