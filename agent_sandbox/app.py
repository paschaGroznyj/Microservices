"""
agent_sandbox/app.py  —  v3: Async Submit + Kafka + Persistent Workspace
════════════════════════════════════════════════════════════════════════
Изменения от v2:
  • POST /submit — асинхронный запуск (не блокирует, возвращает task_id)
  • GET /status/{task_id} — статус задачи
  • GET /workspace/{wid}/tasks — статусы всех задач в workspace
  • Kafka producer — шлёт события в topic "task-events" после завершения
  • Workspace persistence — файлы НЕ удаляются после /submit (только после /execute)
  • TTL-очистка воркспейсов по таймеру
  • сжатие теневых снимков .ws_meta/shadow (repack + prune, WS_SHADOW_COMPACT_INTERVAL)

Эндпоинты:
  POST /execute           — синхронный (как раньше), изолированный run_dir
  POST /submit, GET /status/{task_id}, GET /workspace/{wid}/tasks,
  POST /tasks/{task_id}/cancel — фоновые задачи, см. sandbox_tasks.py
  POST /workspace/create  — создать workspace
  GET  /workspace/{wid}/files — список файлов
  GET  /workspace/{wid}/usage — приблизительный расход квоты (файлы + DinD)
  GET  /workspace/{wid}/file/{path} — скачать файл
  DELETE /workspace/{wid} — удалить workspace
  POST /workspaces/live, POST /workspace/{wid}/touch — живые области чата, см. ws_live.py
  POST /workspace/{wid}/keep — закрепить workspace бессрочно (keep-маркер, иммунитет к TTL)
  GET/PUT /workspace/{wid}/secrets, DELETE /workspace/{wid}/secrets/{name} — секреты области
       (env процессов по имени, GET отдаёт только последние 4 символа)
  DELETE /workspace/{wid}/keep — снять keep-маркер
  POST /workspace/cleanup — принудительная очистка просроченных
  Теневые git-снимки (ws_diff.py) для карточки «Изменённые файлы»:
  POST /workspace/{wid}/diff/snap — снимок до/после тула (первый в request_id = base)
  GET  /workspace/{wid}/diff?request_id= — итог запроса (base → последний снимок)
  GET  /diff/chat/{chat_id} — все непустые diff чата (восстановление после F5)
  POST /diff/attach — привязать request_id к message_id ответа
  Срок жизни области определяет только .ws_hold; .git больше не держит область.
  Live-редактор: workspace не сканируется. После /execute и /submit (если передан
  changed_files), /edit, /upload, keep/unkeep, delete и TTL-очистки песочница
  пушит событие в gateway (POST /internal/editor/notify).
  GET  /health            — healthcheck
"""

import asyncio
import contextvars
import base64
import fcntl
import hashlib
import json
import logging
import os
import re
import resource
import shlex
import shutil
import stat
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Optional
import signal
import threading

import sandbox_tasks
import ws_live
import ws_diff
import ws_quota

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import FileResponse, JSONResponse
import hmac
from functools import partial
from pydantic import BaseModel, Field

import zipfile

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("sandbox")

app = FastAPI(title="Agent Code Sandbox v3")

# Общий секрет между песочницей и её клиентами (agent_service, gateway, gateway_sigma).
# Пустой — проверка выключена (обратная совместимость), в лог пишется предупреждение.
# Код пользователей его не получает: env подпроцессов собирается явным списком.
SANDBOX_API_TOKEN = os.environ.get("SANDBOX_API_TOKEN", "")
SANDBOX_OPEN_PATHS = {"/health"}

# Почта и git-токены попадают в env подпроцесса только для доверенных запусков
# (agent_service ставит trusted=true для админов). Фоновые задачи их не получают.
_SECRET_ENV_KEYS = ("MAIL_HOST", "MAIL_PORT", "MAIL_LOGIN", "MAIL_PASSWORD", "MAIL_SMTP_PORT",
                    "GITVERSE_TOKEN", "GITHUB_TOKEN")
_TRUSTED_RUN = contextvars.ContextVar("sandbox_trusted_run", default=False)


def _make_non_dumpable() -> bool:
    """PR_SET_DUMPABLE=0: /proc/<pid>/environ сервера становится root-owned,
    подпроцессы с тем же uid не прочитают из него токены. После execve дети
    снова dumpable, на их работу это не влияет."""
    try:
        import ctypes
        return ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) == 0  # PR_SET_DUMPABLE
    except Exception:
        return False


_NON_DUMPABLE = _make_non_dumpable()


def _secret_env() -> dict:
    if not _TRUSTED_RUN.get():
        return {}
    return {k: os.getenv(k, "") for k in _SECRET_ENV_KEYS}


@app.middleware("http")
async def _require_sandbox_token(request: Request, call_next):
    if SANDBOX_API_TOKEN and request.url.path not in SANDBOX_OPEN_PATHS:
        got = request.headers.get("x-sandbox-token", "")
        if not hmac.compare_digest(got.encode(), SANDBOX_API_TOKEN.encode()):
            return JSONResponse({"detail": "sandbox token required"}, status_code=401)
    return await call_next(request)

# ── Конфиг ─────────────────────────────────────────────────────────
MAX_CODE_SIZE = 500_000
# Аварийный потолок stdout/stderr, чтобы гигантский вывод не шёл по HTTP целиком.
# Аккуратная обрезка для модели делается в agent_service (common/tool_output.py).
MAX_OUTPUT_SIZE = 50_000
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 3600
WORKDIR = "/tmp/exec"
WORKSPACES_DIR = "/tmp/exec/workspaces"
MAX_MEMORY_MB = 8192
MAX_CPU_SECONDS = 3600

OUTPUT_DIR_NAME = "output"
MAX_FILE_SIZE_FOR_RETURN = 50 * 1024 * 1024
MAX_FILES_RETURNED = 50

# Срок жизни области без активности (часы); любое изменение файла продлевает его заново.
WORKSPACE_TTL_HOURS = max(1, int(os.getenv("WORKSPACE_TTL_HOURS", "24")))
WORKSPACE_TTL_SECONDS = WORKSPACE_TTL_HOURS * 3600
WORKSPACE_MAX_COUNT = 500
WORKSPACE_CLEANUP_INTERVAL = 3600

# Секретный маркер-закрепление: если в корне workspace лежит файл с этим именем,
# workspace НЕ удаляется НИКОГДА, пока файл физически лежит (полный иммунитет к TTL).
# Имя намеренно неочевидное и переопределяемо через env.
WORKSPACE_KEEP_MARKER = os.environ.get("WORKSPACE_KEEP_MARKER", ".ws_hold")
# Служебные метаданные изменений внутри самой области (кэш, не источник правды).
WS_META_DIR = ".ws_meta"
WS_META_EVENTS_MAX = 500           # кольцевой журнал событий
WS_META_HASH_MAX_BYTES = 2 * 1024 * 1024  # sha1 только для файлов до 2 МБ
# Служебные имена, которые не показываются в редакторе и не считаются изменениями
WS_HOME_DIR = ".home"   # HOME процессов пользователя при изоляции по UID
# Секреты области: JSON {ИМЯ: значение} в корне, root:root 0600. Код пользователя
# получает их только как переменные окружения, файл не виден в редакторе и API.
WS_SECRETS_FILE = ".ws_secrets"
WS_SERVICE_NAMES = {WS_META_DIR, ".ws_hold", ".last_active", ".created_at", ".tasks", WS_HOME_DIR,
                    WS_SECRETS_FILE}

_raw_chats_port = os.getenv("PORT_CHATS_SERVICE", "8001")
CHATS_SERVICE_URL = os.getenv(
    "CHATS_SERVICE_URL",
    _raw_chats_port if str(_raw_chats_port).startswith("http") else f"http://chats_service:{_raw_chats_port}",
).rstrip("/")

_synced_hold_state: dict[str, bool] = {}

KAFKA_BROKER = os.getenv("KAFKA_BROKER")

# Лимиты приёма (defense in depth)
MAX_UPLOAD_SIZE = 500 * 1024 * 1024      # 500 MB на один файл
MAX_UPLOAD_FILES = 50                     # не больше 50 файлов за раз

MAX_FILE_SIZE_FOR_EDIT = 2_000_000
# ── Модели ─────────────────────────────────────────────────────────

class OutputFile(BaseModel):
    filename: str
    size_bytes: int
    content_base64: str


class ExecuteRequest(BaseModel):
    code: str | None = Field(None, description="Python код для исполнения")
    commands: str | list[str] | None = Field(None, description="Команды. Строкой ('ls | grep py && echo ok') — выполняется через bash -lc: работают пайпы |, && || ;, редиректы, $(), glob. Список аргументов — прямой запуск без shell (back-compat).")
    is_shell: bool = Field(False, description="Флаг, указывающий, что нужно выполнить системные команды вместо Python-кода")
    timeout: int = Field(default=DEFAULT_TIMEOUT, ge=1, le=MAX_TIMEOUT)
    stdin: str = ""
    workspace_id: str | None = None
    persist_script: bool = Field(True, description="Сохранять ли исполнённый Python-скрипт в workspace (output/.scripts/<run_id>.py) для переиспользования. Работает только при заданном workspace_id")
    trusted: bool = Field(False, description="Доверенный (админский) запуск: в env подпроцесса добавляются почта и git-токены")
    changed_files: str | list[str] = Field("", description="Что поменялось в workspace для live-редактора: '' — ничего (без уведомления), '*' — неизвестно что (полный ресинк), иначе пути через запятую или списком. Уведомление уходит только после завершения запуска")


class ExecuteResponse(BaseModel):
    ok: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    truncated: bool = False
    duration_ms: int = 0
    error: str | None = None
    files: list[OutputFile] = Field(default_factory=list)
    run_id: str | None = None
    saved_script: str | None = None
    # квота области / место на диске фабрики заканчивается (запуск прошёл)
    warning: str | None = None


class DiffSnapRequest(BaseModel):
    request_id: str = Field(..., min_length=1, max_length=200)
    chat_id: str | None = Field(None, max_length=200)
    message_id: str | None = Field(None, max_length=200)
    call_id: str | None = Field(None, max_length=200)
    phase: str | None = Field(None, pattern="^(pre|post)$")


class DiffAttachRequest(BaseModel):
    request_id: str = Field(..., min_length=1, max_length=200)
    message_id: str = Field(..., min_length=1, max_length=200)


class WorkspaceEditRequest(BaseModel):
    path: str = Field(..., description="Относительный путь к файлу внутри workspace")
    old_str: str = Field(..., description="Точный фрагмент для замены (ровно 1 вхождение)")
    new_str: str = Field(..., description="Текст замены. Пустая строка удаляет old_str")




# ── Утилиты ────────────────────────────────────────────────────────

def _limit_resources(cpu_seconds=MAX_CPU_SECONDS):
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (100 * 1024 * 1024, 100 * 1024 * 1024))
    except Exception as e:
        os.write(2, f"[sandbox] resource limit warning: {e}\n".encode())



# ── Изоляция по UID ────────────────────────────────────────────────
# Сервер работает от root (caps CHOWN/DAC_OVERRIDE/FOWNER/SETUID/SETGID/KILL),
# пользовательский код — от UID владельца папки воркспейса. Источник правды —
# владелец каталога на диске: его выставляет /workspace/create (uid передаёт
# agent_service из sandbox_users) или scripts/migrate_ws_uid.py. Из запроса
# /execute UID не принимается.
# Сервер не root — старое поведение: всё от uid сервера, chown не делается.
UID_MIN, UID_MAX = 10001, 59999
SANDBOX_LEGACY_UID = int(os.getenv("SANDBOX_LEGACY_UID", "1500"))
SANDBOX_ANON_UID = int(os.getenv("SANDBOX_ANON_UID", "60000"))
# STRICT=1: код в воркспейсе без владельца не запускается, запуски без
# workspace_id идут от SANDBOX_ANON_UID. STRICT=0 (переходный режим):
# такие запуски идут от SANDBOX_LEGACY_UID, как до миграции.
SANDBOX_UID_STRICT = os.getenv("SANDBOX_UID_STRICT", "0") == "1"
_IS_ROOT = os.geteuid() == 0


class WorkspaceUidError(Exception):
    """Воркспейс без валидного владельца в строгом режиме."""


def _is_user_uid(uid) -> bool:
    return isinstance(uid, int) and not isinstance(uid, bool) and UID_MIN <= uid <= UID_MAX


def _run_uid(ws_path: str | None) -> int | None:
    """UID процесса пользовательского кода. None — не менять (сервер не root)."""
    if not _IS_ROOT:
        return None
    if not ws_path:
        return SANDBOX_ANON_UID if SANDBOX_UID_STRICT else SANDBOX_LEGACY_UID
    owner = os.stat(ws_path).st_uid
    if _is_user_uid(owner):
        return owner
    if SANDBOX_UID_STRICT:
        raise WorkspaceUidError(
            f"У воркспейса нет владельца (uid {owner}): запуск кода запрещён, "
            "назначьте владельца через scripts/migrate_ws_uid.py")
    return SANDBOX_LEGACY_UID


def _ws_owner_uid(ws_path: str | None) -> int | None:
    """UID, которому отдаются файлы, созданные API внутри воркспейса."""
    try:
        return _run_uid(ws_path)
    except (WorkspaceUidError, OSError):
        return None


def _own(uid: int | None, *paths) -> None:
    """chown без перехода по симлинкам: пользователь не подсунет чужой файл."""
    if uid is None:
        return
    for p in paths:
        try:
            os.chown(p, uid, uid, follow_symlinks=False)
        except FileNotFoundError:
            pass


def _own_tree(uid: int | None, root) -> None:
    if uid is None:
        return
    _own(uid, root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            _own(uid, os.path.join(dirpath, name))


def _own_up(uid: int | None, ws_path: str, target: str) -> None:
    """Отдать target и созданные над ним root-папки (до корня ws) владельцу."""
    if uid is None:
        return
    base = os.path.realpath(ws_path)
    p = str(target)
    first = True
    while True:
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            break
        if first or st.st_uid == 0:
            _own(uid, p)
        first = False
        parent = os.path.dirname(p)
        if parent == p or os.path.realpath(parent) == base or not os.path.realpath(parent).startswith(base + os.sep):
            break
        p = parent


def _drop_kwargs(uid: int | None) -> dict:
    """Аргументы subprocess для смены UID. setgroups/setgid/setuid CPython делает
    в дочернем процессе до preexec_fn (_limit_resources), без гонок потоков."""
    if uid is None:
        return {}
    return {"user": uid, "group": uid, "extra_groups": []}


def _user_env_paths(uid: int | None, ws_path: str | None, run_dir: str) -> dict:
    """HOME и кэши: при изоляции свои у каждого UID, иначе общий /tmp как раньше."""
    if uid is None or uid == SANDBOX_LEGACY_UID:
        return {"HOME": "/tmp", "MPLCONFIGDIR": "/tmp"}
    home = os.path.join(ws_path, WS_HOME_DIR) if ws_path else run_dir
    os.makedirs(home, exist_ok=True)
    _own(uid, home)
    if ws_path:
        os.chmod(home, 0o700)
    return {
        "HOME": home,
        "MPLCONFIGDIR": os.path.join(home, ".config", "matplotlib"),
        "XDG_CACHE_HOME": os.path.join(home, ".cache"),
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
    }


def _snapshot_output(output_dir: str) -> dict[str, tuple[int, int]]:
    """Снимок файлов в корне output/: имя -> (mtime_ns, size). Подпапки не учитываются."""
    snap = {}
    try:
        with os.scandir(output_dir) as it:
            for e in it:
                if e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    snap[e.name] = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return snap


def _collect_output_files(output_dir: str, before: dict | None = None) -> tuple[list[OutputFile], list[str]]:
    """Файлы из корня output/ в base64.

    before=None (запуск без workspace): весь output/, по имени.
    before=снимок до запуска (workspace): только созданные или изменённые
    за этот вызов, самые новые первыми. Старые файлы workspace не трогаем,
    их можно взять через download_workspace_file.
    """
    files = []
    warnings = []

    if not os.path.isdir(output_dir):
        return files, warnings

    if before is None:
        entries = sorted(os.listdir(output_dir))
    else:
        after = _snapshot_output(output_dir)
        changed = [n for n, sig in after.items() if before.get(n) != sig]
        entries = sorted(changed, key=lambda n: after[n][0], reverse=True)
    if len(entries) > MAX_FILES_RETURNED:
        warnings.append(f"В output/ найдено {len(entries)} файлов, возвращаю первые {MAX_FILES_RETURNED}")
        entries = entries[:MAX_FILES_RETURNED]

    for name in entries:
        fpath = os.path.join(output_dir, name)
        if not os.path.isfile(fpath):
            continue
        try:
            size = os.path.getsize(fpath)
            if size > MAX_FILE_SIZE_FOR_RETURN:
                warnings.append(f"Файл {name} ({size} байт) превышает лимит, пропущен")
                continue
            with open(fpath, "rb") as f:
                content = f.read()
            files.append(OutputFile(
                filename=name,
                size_bytes=size,
                content_base64=base64.b64encode(content).decode("ascii"),
            ))
        except OSError as e:
            warnings.append(f"Не удалось прочитать {name}: {e}")

    return files, warnings


def _list_workspace_files(workspace_id: str) -> list[dict]:
    """Возвращает список файлов в workspace (для GET endpoints)."""
    ws_path = os.path.join(WORKSPACES_DIR, workspace_id)
    result = []

    if not os.path.isdir(ws_path):
        return result

    for root, dirs, files in os.walk(ws_path):
        dirs[:] = [d for d in dirs if d != WS_META_DIR]
        for fname in files:
            if root == ws_path and _is_secrets_name(fname):
                continue
            fpath = os.path.join(root, fname)
            rel_path = os.path.relpath(fpath, ws_path)
            try:
                size = os.path.getsize(fpath)
            except OSError:
                size = 0
            result.append({
                "filename": rel_path,
                "size_bytes": size,
            })

    return result


def _safe_join(base: str, *paths: str) -> str:
    """Джойн с защитой от path traversal. Бросает ValueError при выходе за base."""
    target = os.path.realpath(os.path.join(base, *paths))
    base_real = os.path.realpath(base)
    if not (target == base_real or target.startswith(base_real + os.sep)):
        raise ValueError(f"Path traversal detected: {paths}")
    if _is_secrets_target(target):
        raise ValueError("Файл секретов области недоступен через API")
    return target


def _is_secrets_name(name: str) -> bool:
    return name == WS_SECRETS_FILE or name.startswith(WS_SECRETS_FILE + ".")


def _is_secrets_target(real_path: str) -> bool:
    """Абсолютный (realpath) путь указывает на файл секретов какой-либо области."""
    parent = os.path.dirname(real_path)
    return (_is_secrets_name(os.path.basename(real_path))
            and os.path.dirname(parent) == os.path.realpath(WORKSPACES_DIR))


def _is_service_path(rel: str) -> bool:
    """Путь внутри служебной папки/файла области (.ws_meta, .last_active, ...)."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p and p != "."]
    return bool(parts) and (parts[0] in WS_SERVICE_NAMES or _is_secrets_name(parts[0]))


def _get_workspace_path(workspace_id: str) -> str | None:
    ws_path = os.path.join(WORKSPACES_DIR, workspace_id)
    if os.path.isdir(ws_path):
        return ws_path
    return None


# ── Секреты области ────────────────────────────────────────────────
# Хранятся только на диске области (<ws>/.ws_secrets, root:root 0600), в БД не пишутся
# и удаляются вместе с областью. В /execute и /submit подставляются в env процесса
# по имени переменной, в stdout/stderr значения заменяются на [secret ИМЯ].
# GET отдаёт только последние 4 символа значения длиннее 4 символов.
SECRET_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
SECRETS_MAX = 50
SECRET_VALUE_MAX = 16_384
SECRETS_FILE_MAX = 1_048_576
SECRET_TAIL = 4
SECRET_REDACT_MIN = 4  # короче не маскируем в выводе: слишком много ложных совпадений
# Имена, которые сломают окружение песочницы или подменят служебные переменные.
_SECRET_RESERVED = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "OLDPWD", "TERM", "TMPDIR", "IFS",
    "ENV", "BASH_ENV", "PS4", "PROMPT_COMMAND", "MPLCONFIGDIR", "PLAYWRIGHT_BROWSERS_PATH",
    "PYTHONUNBUFFERED", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "DOCKER_HOST",
    "KAFKA_BROKER_DIND", "GATEWAY_IP", "CAPTION_API_PORT", ws_quota.TOKEN_ENV,
}
_SECRET_RESERVED_PREFIX = ("LD_", "PYTHON", "XDG_", "SANDBOX_", "BASH_FUNC_")
_WS_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_secrets_lock = threading.Lock()


def _secret_name_error(name: str) -> str | None:
    if not isinstance(name, str) or not SECRET_NAME_RE.match(name):
        return "Имя переменной: латиница, цифры и _, не с цифры, до 64 символов"
    up = name.upper()
    if up in _SECRET_RESERVED or up.startswith(_SECRET_RESERVED_PREFIX):
        return f"Имя {name} зарезервировано песочницей"
    return None


def _secret_tail(value: str) -> str:
    return value[-SECRET_TAIL:] if len(value) > SECRET_TAIL else ""


def _secrets_path(ws_path: str) -> str:
    return os.path.join(ws_path, WS_SECRETS_FILE)


def _load_secrets(ws_path: str | None) -> dict[str, str]:
    """Читает секреты области. Файл должен быть обычным, без симлинка и хардлинков,
    а при работе от root — принадлежать root: подложенный пользователем файл игнорируется."""
    if not ws_path:
        return {}
    path = _secrets_path(ws_path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.warning("[secrets] %s: не открыть: %s", ws_path, e)
        return {}
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > SECRETS_FILE_MAX
                or (_IS_ROOT and st.st_uid != 0)):
            log.warning("[secrets] %s: файл секретов не прошёл проверку, игнорирую", ws_path)
            return {}
        raw = b""
        while len(raw) <= SECRETS_FILE_MAX:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        log.warning("[secrets] %s: битый JSON, игнорирую", ws_path)
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items()
            if isinstance(v, str) and _secret_name_error(k) is None and "\x00" not in v}


def _save_secrets(ws_path: str, data: dict[str, str]) -> None:
    """Атомарная запись: временный файл с O_EXCL|O_NOFOLLOW и случайным именем, затем rename."""
    path = _secrets_path(ws_path)
    if not data:
        try:
            if stat.S_ISDIR(os.lstat(path).st_mode):
                raise IsADirectoryError(path)
            os.unlink(path)
        except FileNotFoundError:
            pass
        return
    tmp = os.path.join(ws_path, f"{WS_SECRETS_FILE}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _secrets_public(data: dict[str, str]) -> list[dict]:
    return [{"name": k, "last4": _secret_tail(v)} for k, v in sorted(data.items())]


def _redact_secrets(text: str, secrets: dict[str, str]) -> str:
    """Заменяет значения секретов в выводе процесса на [secret ИМЯ]."""
    if not text or not secrets:
        return text
    for name, value in sorted(secrets.items(), key=lambda kv: -len(kv[1])):
        if len(value) >= SECRET_REDACT_MIN and value in text:
            text = text.replace(value, f"[secret {name}]")
    return text


def _truncate(text: str, limit: int | None = None) -> tuple[str, bool]:
    """Обрезка по символам: начало 30% + конец 70% (в конце traceback и итоги)."""
    limit = MAX_OUTPUT_SIZE if limit is None else limit
    if not text or len(text) <= limit:
        return text, False
    head = int(limit * 0.3)
    tail = limit - head
    skipped = len(text) - head - tail
    return (text[:head] + f"\n… [песочница: пропущено {skipped} симв] …\n" + text[-tail:]), True


def _exec_process(args, *, stdin: str, timeout: int, cwd: str, env: dict,
                  on_line=None, on_start=None, uid: int | None = None) -> subprocess.CompletedProcess:
    """Запуск процесса в своей группе (start_new_session) с лимитами ресурсов.

    Без on_line — обычный subprocess.run (как /execute). С on_line — Popen:
    stdout читается построчно в отдельном потоке и каждая строка уходит в
    on_line (протокол ##STAGE/##PROGRESS фоновых задач). on_start(proc)
    получает процесс сразу после старта (для отмены). Таймаут убивает всю группу.
    """
    if on_line is None and on_start is None:
        return subprocess.run(
            args, input=stdin, capture_output=True, text=True, timeout=timeout,
            cwd=cwd, preexec_fn=_limit_resources, env=env, **_drop_kwargs(uid),
        )
    proc = subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1, cwd=cwd, env=env,
        preexec_fn=partial(_limit_resources, cpu_seconds=sandbox_tasks.MAX_TIMEOUT),
        start_new_session=True, **_drop_kwargs(uid),
    )
    if on_start is not None:
        on_start(proc)
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def _pump_out():
        for line in proc.stdout:
            out_chunks.append(line)
            if on_line is not None:
                try:
                    on_line(line)
                except Exception:
                    pass

    def _pump_err():
        for line in proc.stderr:
            err_chunks.append(line)

    readers = [threading.Thread(target=_pump_out, daemon=True),
               threading.Thread(target=_pump_err, daemon=True)]
    for t in readers:
        t.start()
    try:
        if stdin:
            proc.stdin.write(stdin)
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        proc.wait()
        for t in readers:
            t.join(timeout=2)
        raise
    for t in readers:
        t.join(timeout=5)
    return subprocess.CompletedProcess(args, proc.returncode, "".join(out_chunks), "".join(err_chunks))


# Доп. окружение запуска (метка сторожа диска AUGENT_RUN_TOKEN); ставит _guarded_run.
_RUN_ENV: contextvars.ContextVar[dict] = contextvars.ContextVar("sandbox_run_env", default={})


def _guarded_run(fn, ws_path: str | None, commands, docker_text) -> dict:
    """Квота области и защита диска (ws_quota) вокруг одного запуска.

    commands — для предпроверки (None = Python-код, уборкой не считается),
    docker_text — текст запуска, по нему решаем, учитывать ли DinD-объекты области."""
    root = ws_path or WORKDIR
    verdict = ws_quota.precheck(ws_path, commands, root=root)
    if verdict.block:
        log.warning("[ws_quota] отклонён запуск ws=%s: %s", ws_path, verdict.block)
        return {"ok": False, "error": verdict.block, "exit_code": None, "duration_ms": 0}
    with ws_quota.watch(ws_path, root, docker_text) as w:
        token = _RUN_ENV.set(w.env)
        try:
            result = fn()
        finally:
            _RUN_ENV.reset(token)
    note = w.note()
    if note:
        result["ok"] = False
        result["error"] = f"{note} {result.get('error') or ''}".strip()
    if verdict.warning:
        result["warning"] = verdict.warning
    return result


def _run_code_sync(code: str, timeout: int, run_dir: str, stdin: str = "", task_id: str = None,
    ws_path: str = None, persist_script: bool = False, run_id: str = None,
    on_line=None, on_start=None) -> dict:
    return _guarded_run(
        lambda: _run_code_raw(code, timeout, run_dir, stdin, task_id, ws_path, persist_script,
                              run_id, on_line, on_start),
        ws_path, None, code,
    )


def _run_code_raw(code: str, timeout: int, run_dir: str, stdin: str = "", task_id: str = None,
    ws_path: str = None, persist_script: bool = False, run_id: str = None,
    on_line=None, on_start=None) -> dict:
    """
    Синхронный запуск кода в subprocess.
    Используется и в /execute, и в /submit (через run_in_executor).
    """
    base_run_dir = Path(run_dir)
    try:
        uid = _run_uid(ws_path)
    except WorkspaceUidError as e:
        return {"ok": False, "error": str(e)}

    # 1. Если task_id нет, генерируем временный ID для изолированного выполнения
    exec_task_id = task_id or f"exec_{uuid.uuid4().hex[:8]}"

    # 2. Определяем целевую папку исполнения (всегда используем изолированный .tasks/)
    task_dir = base_run_dir / ".tasks" / exec_task_id
    task_dir.mkdir(parents=True, exist_ok=True)

    # 3. Настраиваем общую папку output для воркспейса
    if ws_path:
        workspace_output = Path(ws_path) / OUTPUT_DIR_NAME
    else:
        workspace_output = base_run_dir / OUTPUT_DIR_NAME

    workspace_output.mkdir(parents=True, exist_ok=True)

    # 4. Безопасно монтируем симлинк output/ внутрь таски
    task_output_link = task_dir / OUTPUT_DIR_NAME
    if not task_output_link.exists() and not task_output_link.is_symlink():
        try:
            task_output_link.symlink_to(workspace_output)
        except OSError:
            # Если симлинк не создался (например на Windows без прав), делаем фоллбэк
            pass

    # 4b. Монтируем остальное содержимое корня воркспейса симлинками внутрь таски,
    # чтобы Python-код видел не только output/, но и src/, assets/ и прочие папки
    # (убирает класс ошибок "файл есть в воркспейсе, но из кода не виден").
    # output/ уже смонтирован выше; служебные каталоги пропускаем.
    _WS_MOUNT_SKIP = {".tasks", OUTPUT_DIR_NAME, ".git", ".ws_hold", "__pycache__", WS_META_DIR, WS_HOME_DIR,
                      WS_SECRETS_FILE}
    ws_root = Path(ws_path) if ws_path else base_run_dir
    try:
        for entry in ws_root.iterdir():
            if entry.name in _WS_MOUNT_SKIP or _is_secrets_name(entry.name):
                continue
            link = task_dir / entry.name
            if link.exists() or link.is_symlink():
                continue
            try:
                link.symlink_to(entry)
            except OSError:
                pass
    except OSError:
        pass

    script_path = task_dir / "script.py"
    cwd = task_dir

    try:
        script_path.write_text(code, encoding="utf-8")
    except OSError as e:
        return {"ok": False, "error": f"Не удалось подготовить исполнение: {e}"}

    # Сохраняем копию скрипта ВНУТРИ workspace (переживёт удаление run_dir),
    # чтобы агент мог его подсмотреть / переиспользовать в рамках сессии.
    saved_script_rel = None
    if ws_path and persist_script:
        try:
            scripts_dir = Path(ws_path) / OUTPUT_DIR_NAME / ".scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            fname = f"{run_id or exec_task_id}.py"
            (scripts_dir / fname).write_text(code, encoding="utf-8")
            # удобный алиас на последний скрипт
            (scripts_dir / "last_script.py").write_text(code, encoding="utf-8")
            saved_script_rel = f"{OUTPUT_DIR_NAME}/.scripts/{fname}"
        except OSError as e:
            log.warning("[persist_script] не удалось сохранить скрипт в workspace: %s", e)

    # Всё, что сервер (root) создал для запуска, отдаём UID запуска
    if ws_path:
        _own_up(uid, ws_path, str(task_dir))
        _own_tree(uid, task_dir)
        _own_up(uid, ws_path, str(workspace_output))
        if saved_script_rel:
            sd = Path(ws_path) / OUTPUT_DIR_NAME / ".scripts"
            _own_up(uid, ws_path, str(sd / Path(saved_script_rel).name))
            _own(uid, sd / "last_script.py")
    else:
        _own_tree(uid, base_run_dir)
    env_paths = _user_env_paths(uid, ws_path, str(base_run_dir))
    ws_secrets = _load_secrets(ws_path)
    if on_line is not None and ws_secrets:
        _raw_on_line = on_line
        on_line = lambda line: _raw_on_line(_redact_secrets(line, ws_secrets))  # noqa: E731

    out_before = _snapshot_output(str(workspace_output)) if ws_path else None
    start = time.monotonic()
    try:
        proc = _exec_process(
            ["python3", "script.py"],
            stdin=stdin,
            timeout=timeout,
            cwd=str(cwd),
            on_line=on_line,
            on_start=on_start,
            uid=uid,
            env={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "PLAYWRIGHT_BROWSERS_PATH": "/opt/playwright-browsers",
                "PYTHONUNBUFFERED": "1",
                "OPENBLAS_NUM_THREADS": os.getenv("OPENBLAS_NUM_THREADS"),
                "OMP_NUM_THREADS": os.getenv("OMP_NUM_THREADS"),
                **env_paths,
                **_secret_env(),
                **ws_secrets,
                "DOCKER_HOST": os.getenv("DOCKER_HOST", "tcp://sandbox_dind:2375"),
                **_RUN_ENV.get(),
                "GATEWAY_IP": os.getenv("GATEWAY_IP", ""),
                "CAPTION_API_PORT": os.getenv("CAPTION_API_PORT", ""),
            },
        )
        duration_ms = int((time.monotonic() - start) * 1000)

        # Здесь только аварийный потолок MAX_OUTPUT_SIZE (начало + конец);
        # обрезка для модели делается в agent_service (common/tool_output.py).
        stdout, t_out = _truncate(_redact_secrets(proc.stdout or "", ws_secrets))
        stderr, t_err = _truncate(_redact_secrets(proc.stderr or "", ws_secrets))
        truncated = t_out or t_err

        missing_module_hint = None
        if proc.returncode != 0 and "ModuleNotFoundError" in stderr:
            missing_module_hint = (
                "Похоже, код использует библиотеку, которой нет в sandbox-окружении. "
                "Доступные зависимости фиксированы администратором в requirements-sandbox.txt."
            )

        files, warnings = _collect_output_files(str(workspace_output), out_before)
        if warnings:
            stderr = (stderr + "\n[sandbox warnings] " + "; ".join(warnings)).strip()

        return {
            "ok": proc.returncode == 0,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": proc.returncode,
            "truncated": truncated,
            "duration_ms": duration_ms,
            "files": files,
            "error": missing_module_hint,
            "run_id": run_id or exec_task_id,
            "saved_script": saved_script_rel,
        }

    except subprocess.TimeoutExpired:
        duration_ms = int((time.monotonic() - start) * 1000)
        return {
            "ok": False,
            "error": f"Превышен таймаут исполнения ({timeout}с). Код прерван.",
            "duration_ms": duration_ms,
        }

    except MemoryError:
        return {"ok": False, "error": "Превышен лимит памяти при подготовке процесса"}

    except OSError as e:
        return {"ok": False, "error": f"Системная ошибка при исполнении: {e}"}

    except Exception as e:
        return {"ok": False, "error": f"Внутренняя ошибка сервиса: {type(e).__name__}: {e}"}


def _run_commands_sync(commands: str | list[str], timeout: int, run_dir: str, stdin: str = "", task_id: str = None, ws_path: str = None) -> dict:
    return _guarded_run(
        lambda: _run_commands_raw(commands, timeout, run_dir, stdin, task_id, ws_path),
        ws_path, commands, commands,
    )


def _run_commands_raw(commands: str | list[str], timeout: int, run_dir: str, stdin: str = "", task_id: str = None, ws_path: str = None) -> dict:
    """
    Синхронный запуск системных команд в subprocess.
    Строка ('ls | grep py && echo ok') выполняется через bash -lc (shell=True):
    работают пайпы |, цепочки && || ;, редиректы > >>, подстановки $() и glob *.
    Список ['git','commit',...] выполняется напрямую (shell=False, back-compat).
    Песочница изолированная, поэтому shell-режим допустим.
    """
    use_shell = isinstance(commands, str)
    if use_shell:
        if not commands.strip():
            return {"ok": False, "error": "Пустая команда."}
        exec_arg = ["/bin/bash", "-lc", commands]
    else:
        if not commands:
            return {"ok": False, "error": "Пустой список команд."}
        exec_arg = commands

    base_run_dir = Path(ws_path) if ws_path else Path(run_dir)
    try:
        uid = _run_uid(ws_path)
    except WorkspaceUidError as e:
        return {"ok": False, "error": str(e)}

    # 1. Если передана конкретная асинхронная таска — изолируем в .tasks/<task_id>
    if task_id:
        cwd = base_run_dir / ".tasks" / task_id
        cwd.mkdir(parents=True, exist_ok=True)
    else:
        # Для обычных команд (git clone, bash и т.д.) выполняем прямо в корне воркспейса
        cwd = base_run_dir
        cwd.mkdir(parents=True, exist_ok=True)

    # 2. Настраиваем общую папку output для результатов
    workspace_output = base_run_dir / OUTPUT_DIR_NAME
    workspace_output.mkdir(parents=True, exist_ok=True)

    # 3. Если работаем внутри .tasks/<task_id>, гарантируем наличие симлинка на output/
    if task_id:
        task_output_link = cwd / OUTPUT_DIR_NAME
        if not task_output_link.exists() and not task_output_link.is_symlink():
            try:
                task_output_link.symlink_to(workspace_output)
            except OSError:
                pass

    if ws_path:
        _own_up(uid, ws_path, str(cwd))
        if task_id:
            _own_tree(uid, cwd)
        _own_up(uid, ws_path, str(workspace_output))
    else:
        _own_tree(uid, base_run_dir)
    env_paths = _user_env_paths(uid, ws_path, str(base_run_dir))
    ws_secrets = _load_secrets(ws_path)

    out_before = _snapshot_output(str(workspace_output)) if ws_path else None
    start = time.monotonic()
    try:
        proc = subprocess.run(
            exec_arg,           # строка -> [bash,-lc,cmd] (shell); список -> напрямую
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd),
            preexec_fn=_limit_resources,
            **_drop_kwargs(uid),
            shell=False,    
            env={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "PLAYWRIGHT_BROWSERS_PATH": "/opt/playwright-browsers",
                "OPENBLAS_NUM_THREADS": os.getenv("OPENBLAS_NUM_THREADS"),
                "OMP_NUM_THREADS": os.getenv("OMP_NUM_THREADS"),
                **env_paths,
                **_secret_env(),
                **ws_secrets,
                "DOCKER_HOST": os.getenv("DOCKER_HOST", "tcp://sandbox_dind:2375"),
                **_RUN_ENV.get(),
                "KAFKA_BROKER_DIND": os.getenv("KAFKA_BROKER_DIND", ""),
                "GATEWAY_IP": os.getenv("GATEWAY_IP", ""),
                "CAPTION_API_PORT": os.getenv("CAPTION_API_PORT", ""),
            },
        )
        duration_ms = int((time.monotonic() - start) * 1000)

        # Здесь только аварийный потолок MAX_OUTPUT_SIZE (начало + конец);
        # обрезка для модели делается в agent_service (common/tool_output.py).
        stdout, t_out = _truncate(_redact_secrets(proc.stdout or "", ws_secrets))
        stderr, t_err = _truncate(_redact_secrets(proc.stderr or "", ws_secrets))
        truncated = t_out or t_err

        files, warnings = _collect_output_files(str(workspace_output), out_before)
        if warnings:
            stderr = (stderr + "\n[sandbox warnings] " + "; ".join(warnings)).strip()

        return {
            "ok": proc.returncode == 0,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": proc.returncode,
            "truncated": truncated,
            "duration_ms": duration_ms,
            "files": files,
            "error": None,
        }

    except FileNotFoundError:
        # При shell=False, если исполняемый файл (например, "docker") не найден,
        # subprocess выбрасывает FileNotFoundError, а не возвращает код ошибки.
        duration_ms = int((time.monotonic() - start) * 1000)
        return {
            "ok": False, 
            "error": f"Команда или бинарный файл не найдены: {exec_arg if isinstance(exec_arg, str) else exec_arg[0]}", 
            "duration_ms": duration_ms
        }

    except subprocess.TimeoutExpired:
        duration_ms = int((time.monotonic() - start) * 1000)
        return {
            "ok": False,
            "error": f"Превышен таймаут исполнения ({timeout}с). Процесс прерван.",
            "duration_ms": duration_ms,
        }

    except MemoryError:
        return {"ok": False, "error": "Превышен лимит памяти при подготовке процесса"}

    except OSError as e:
        return {"ok": False, "error": f"Системная ошибка при исполнении: {e}"}

    except Exception as e:
        return {"ok": False, "error": f"Внутренняя ошибка сервиса: {type(e).__name__}: {e}"}

# ── Workspace management ───────────────────────────────────────────

def _create_workspace_dir() -> str:
    workspace_id = uuid.uuid4().hex[:12]
    ws_path = os.path.join(WORKSPACES_DIR, workspace_id)
    os.makedirs(ws_path, exist_ok=True)
    os.makedirs(os.path.join(ws_path, OUTPUT_DIR_NAME), exist_ok=True)
    # Записываем время создания для TTL
    with open(os.path.join(ws_path, ".created_at"), "w") as f:
        f.write(str(time.time()))
    log.info("[workspace] Создан %s → %s", workspace_id, ws_path)
    return workspace_id


def _touch_workspace(workspace_id: str):
    """Обновляет время последней активности workspace."""
    ws_path = os.path.join(WORKSPACES_DIR, workspace_id)
    if os.path.isdir(ws_path):
        with open(os.path.join(ws_path, ".last_active"), "w") as f:
            f.write(str(time.time()))

def _has_keep_hold(ws_path: str) -> bool:
    """Секретный маркер-файл держит workspace живым бессрочно, пока файл физически лежит.
    Наличие маркера = полный иммунитет к TTL-удалению (без проверки возраста)."""
    return os.path.exists(os.path.join(ws_path, WORKSPACE_KEEP_MARKER))


def _notify_chats_workspace_ttl_sync(
    workspace_id: str,
    is_permanent: Optional[bool] = None,
    ttl_hours: Optional[int] = WORKSPACE_TTL_HOURS,
    is_active: Optional[bool] = None,
) -> bool:
    if not workspace_id or not CHATS_SERVICE_URL:
        return False
    payload = {
        "workspace_id": str(workspace_id),
        "is_permanent": is_permanent,
        "ttl_hours": ttl_hours,
        "is_active": is_active,
    }
    try:
        req = urllib.request.Request(
            f"{CHATS_SERVICE_URL}/editor/workspaces/ttl",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            if 200 <= resp.status < 300:
                body = json.loads(resp.read().decode("utf-8") or "{}")
                updated = int(body.get("updated") or 0)
                if updated > 0:
                    log.info(
                        "[workspace] Синхронизирован TTL в chats_service: wid=%s permanent=%s active=%s (updated=%d)",
                        workspace_id, is_permanent, is_active, updated,
                    )
                    return True
                return is_active is False
    except Exception as e:
        log.warning("[workspace] Не удалось уведомить chats_service по wid=%s: %s", workspace_id, e)
    return False


def _sync_workspaces_hold_sync(target_workspace_id: Optional[str] = None) -> None:
    if not os.path.isdir(WORKSPACES_DIR):
        return
    default_ttl_h = max(1, int(WORKSPACE_TTL_SECONDS // 3600))
    candidates = set()
    if target_workspace_id:
        candidates.add(str(target_workspace_id))
    try:
        for entry in os.listdir(WORKSPACES_DIR):
            candidates.add(entry)
    except OSError:
        pass

    for wid in candidates:
        ws_path = os.path.join(WORKSPACES_DIR, wid)
        if not os.path.isdir(ws_path):
            continue
        has_hold = _has_keep_hold(ws_path)
        prev = _synced_hold_state.get(wid)
        if has_hold and prev is not True:
            if _notify_chats_workspace_ttl_sync(wid, is_permanent=True, ttl_hours=None):
                _synced_hold_state[wid] = True
        elif not has_hold and prev is True:
            if _notify_chats_workspace_ttl_sync(wid, is_permanent=False, ttl_hours=default_ttl_h):
                _synced_hold_state[wid] = False

def _cleanup_expired_workspaces():
    """Удаляет workspace с истёкшим TTL."""
    if not os.path.isdir(WORKSPACES_DIR):
        return 0

    now = time.time()
    removed = 0

    for entry in os.listdir(WORKSPACES_DIR):
        ws_path = os.path.join(WORKSPACES_DIR, entry)
        if not os.path.isdir(ws_path):
            continue

        if _has_keep_hold(ws_path):
            log.debug("[workspace] Пропущен %s (keep-маркер %s)", entry, WORKSPACE_KEEP_MARKER)
            continue

        # Долгая задача может ничего не писать; TTL не должен удалить её workspace.
        if any(t.get("workspace_id") == entry and t.get("status") in ("pending", "running")
               for t in list(sandbox_tasks._tasks.values())):
            continue

        last_active_file = os.path.join(ws_path, ".last_active")
        created_file = os.path.join(ws_path, ".created_at")

        try:
            if os.path.exists(last_active_file):
                ts = float(open(last_active_file).read().strip())
            elif os.path.exists(created_file):
                ts = float(open(created_file).read().strip())
            else:
                ts = now

            if now - ts > WORKSPACE_TTL_SECONDS:
                shutil.rmtree(ws_path, ignore_errors=True)
                _synced_hold_state.pop(entry, None)
                _notify_chats_workspace_ttl_sync(entry, is_active=False)
                removed += 1
                log.info("[workspace] TTL-удаление %s", entry)
                _editor_notify_sync(entry, "gone", {})
        except (ValueError, OSError):
            pass

    return removed


async def _workspace_cleanup_loop():
    """Фоновый таск: периодически чистит просроченные workspace."""
    while True:
        await asyncio.sleep(WORKSPACE_CLEANUP_INTERVAL)
        try:
            removed = await asyncio.to_thread(_cleanup_expired_workspaces)
            if removed:
                log.info("[workspace] Очищено %d просроченных workspace", removed)
        except Exception as e:
            log.error("[workspace] Ошибка очистки: %s", e)


WS_SHADOW_COMPACT_INTERVAL = max(60, int(os.getenv("WS_SHADOW_COMPACT_INTERVAL", "1800")))


def _compact_shadows() -> int:
    """Сжимает теневые git-dir всех областей, где накопились loose-объекты."""
    if not os.path.isdir(WORKSPACES_DIR):
        return 0
    done = 0
    for entry in sorted(os.listdir(WORKSPACES_DIR)):
        ws_path = os.path.join(WORKSPACES_DIR, entry)
        if not os.path.isdir(os.path.join(ws_path, ws_diff.SHADOW_REL)):
            continue
        try:
            if ws_diff.compact(ws_path):
                done += 1
        except Exception as e:  # noqa: BLE001
            log.warning("[ws_diff] compact %s: %s", entry, e)
    return done


async def _shadow_compact_loop():
    """Фоновый таск: repack + prune теневых снимков (иначе .ws_meta растёт без предела)."""
    await asyncio.sleep(120)
    while True:
        try:
            n = await asyncio.to_thread(_compact_shadows)
            if n:
                log.info("[ws_diff] сжато теневых git: %d областей", n)
        except Exception as e:  # noqa: BLE001
            log.error("[ws_diff] ошибка сжатия: %s", e)
        await asyncio.sleep(WS_SHADOW_COMPACT_INTERVAL)


async def _workspace_hold_sync_loop():
    """Фоновый таск: отслеживает появление/удаление .ws_hold и синхронизирует с chats_service."""
    while True:
        await asyncio.sleep(10)
        try:
            await asyncio.to_thread(_sync_workspaces_hold_sync, None)
        except Exception as e:
            log.debug("[workspace] Ошибка синхронизации .ws_hold: %s", e)


# ── /execute (синхронный, изолированный — как раньше) ──────────────

@app.post("/execute", response_model=ExecuteResponse)
async def execute(req: ExecuteRequest):
    if req.is_shell and not req.commands:
        raise HTTPException(status_code=400, detail="Для is_shell=True необходимо передать 'commands' (строкой или списком)")
    if not req.is_shell and not req.code:
        raise HTTPException(status_code=400, detail="Для выполнения Python необходимо передать 'code'")

    if not req.is_shell and req.code and len(req.code.encode("utf-8")) > MAX_CODE_SIZE:
        raise HTTPException(status_code=413, detail=f"Code exceeds {MAX_CODE_SIZE} bytes")

    run_id = uuid.uuid4().hex
    run_dir = os.path.join(WORKDIR, run_id)
    ws_path = None
    if req.workspace_id:
        ws_path = _get_workspace_path(req.workspace_id)
        if ws_path is None:
            raise HTTPException(status_code=404, detail=f"Workspace {req.workspace_id} не найден")

    _TRUSTED_RUN.set(bool(req.trusted))  # to_thread копирует контекст
    if req.is_shell:
        result = await asyncio.to_thread(
            _run_commands_sync, req.commands, req.timeout, run_dir, req.stdin, None, ws_path
        )
    else:
        result = await asyncio.to_thread(
            _run_code_sync, req.code, req.timeout, run_dir, req.stdin, None, ws_path,
            req.persist_script, run_id,
        )

    # Удаляем временный run_dir (изоляция — как раньше)
    try:
        shutil.rmtree(run_dir, ignore_errors=True)
    except OSError as e:
        log.warning(f"Не удалось удалить {run_dir}: {e}")

    if req.workspace_id:
        _touch_workspace(req.workspace_id)
    await asyncio.to_thread(_sync_workspaces_hold_sync, req.workspace_id)

    if req.workspace_id and req.changed_files:
        await _editor_notify_changed(req.workspace_id, req.changed_files, "shell" if req.is_shell else "python")

    return ExecuteResponse(
        ok=result.get("ok", False),
        stdout=result.get("stdout", ""),
        stderr=result.get("stderr", ""),
        exit_code=result.get("exit_code"),
        truncated=result.get("truncated", False),
        duration_ms=result.get("duration_ms", 0),
        files=result.get("files", []),
        error=result.get("error"),
        run_id=result.get("run_id"),
        saved_script=result.get("saved_script"),
        warning=result.get("warning"),
    )


@app.post("/workspace/{workspace_id}/upload")
async def upload_to_workspace_endpoint(
    workspace_id: str,
    files: list[UploadFile] = File(...),
    dest: str = Form(""),           # относительная подпапка внутри workspace, напр. "static/js"
    unpack: bool = Form(False),     # если True и файл .zip — распаковать
):
    """
    Заливает один/несколько файлов в workspace.
    - dest: подпапка назначения внутри workspace (создаётся при необходимости)
    - unpack: если True, каждый .zip распаковывается в dest (заливка папок)
    """
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    _quota = ws_quota.precheck(ws_path, None, root=ws_path)
    if _quota.block:
        raise HTTPException(status_code=507, detail=_quota.block)

    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(
            status_code=413,
            detail=f"Слишком много файлов: {len(files)} (лимит {MAX_UPLOAD_FILES})",
        )

    # Директория назначения (с защитой от traversal)
    try:
        dest_dir = _safe_join(ws_path, dest) if dest else os.path.realpath(ws_path)
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e))
    os.makedirs(dest_dir, exist_ok=True)
    owner_uid = _ws_owner_uid(ws_path)
    _own_up(owner_uid, ws_path, dest_dir)

    written = []
    for uf in files:
        raw = await uf.read()
        if len(raw) > MAX_UPLOAD_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"Файл {uf.filename} превышает лимит {MAX_UPLOAD_SIZE} байт",
            )

        safe_name = os.path.basename(uf.filename or "unnamed")

        # Распаковка zip
        if unpack and safe_name.lower().endswith(".zip"):
            tmp_zip = _safe_join(dest_dir, safe_name)
            with open(tmp_zip, "wb") as f:
                f.write(raw)
            try:
                with zipfile.ZipFile(tmp_zip) as zf:
                    # Проверяем каждую запись на traversal перед извлечением
                    for member in zf.namelist():
                        _safe_join(dest_dir, member)  # бросит ValueError при выходе за пределы
                    zf.extractall(dest_dir)
                    extracted = zf.namelist()
                os.remove(tmp_zip)
                for member in extracted:
                    _own_up(owner_uid, ws_path, _safe_join(dest_dir, member))
                written.append({
                    "filename": safe_name,
                    "unpacked": True,
                    "members": len(extracted),
                    "dest": os.path.relpath(dest_dir, ws_path),
                })
            except zipfile.BadZipFile:
                raise HTTPException(status_code=400, detail=f"{safe_name} — не валидный zip")
            except ValueError as e:
                os.remove(tmp_zip)
                raise HTTPException(status_code=403, detail=f"zip traversal: {e}")
            continue

        # Обычный файл
        try:
            target = _safe_join(dest_dir, safe_name)
        except ValueError as e:
            raise HTTPException(status_code=403, detail=str(e))
        with open(target, "wb") as f:
            f.write(raw)
        _own_up(owner_uid, ws_path, target)
        written.append({
            "filename": safe_name,
            "unpacked": False,
            "size_bytes": len(raw),
            "path": os.path.relpath(target, ws_path),
        })

    # Обновляем активность, чтобы TTL не убил workspace
    _touch_workspace(workspace_id)
    _upl = ["*"] if any(w.get("unpacked") for w in written) else [w["path"] for w in written if w.get("path")]
    await _editor_notify_changed(workspace_id, _upl, "upload")

    return {
        "ok": True,
        "workspace_id": workspace_id,
        "written": written,
        "count": len(written),
    }



# ── GET /workspace/{wid}/read — чтение файла с окном offset/limit ────

@app.get("/workspace/{workspace_id}/read")
async def read_workspace_file_endpoint(
    workspace_id: str,
    path: str,
    offset: int = 0,
    limit: int = 0,
):
    """
    Читает текстовый файл ВНУТРИ workspace.
    Возвращает JSON с содержимым и метаданными (по аналогии с локальным read_file).
    Поддерживает окно offset/limit для больших файлов.
    """
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail=f"Workspace {workspace_id} не найден")

    try:
        target = _safe_join(ws_path, path)
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e))

    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail=f"Файл '{path}' не найден в workspace")

    size = os.path.getsize(target)
    if size > MAX_FILE_SIZE_FOR_RETURN:
        raise HTTPException(
            status_code=413,
            detail=f"Файл слишком большой для чтения ({size} байт)",
        )

    try:
        with open(target, encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Не удалось прочитать файл: {e}")

    total_lines = len(all_lines)

    # Явное окно от агента — приоритетнее автотрюка head/tail
    if offset or limit:
        start = max(offset, 0)
        end = start + limit if limit > 0 else total_lines
        window = all_lines[start:end]
        content = "".join(window)
        _touch_workspace(workspace_id)
        return {
            "ok": True,
            "workspace_id": workspace_id,
            "path": path,
            "size": size,
            "total_lines": total_lines,
            "shown_lines": f"{start + 1}-{min(end, total_lines)}",
            "truncated": end < total_lines,
            "content": content,
        }

    # Без окна — весь файл целиком (лимит по размеру уже проверен выше)
    content = "".join(all_lines)
    _touch_workspace(workspace_id)
    return {
        "ok": True,
        "workspace_id": workspace_id,
        "path": path,
        "size": size,
        "total_lines": total_lines,
        "truncated": False,
        "content": content,
    }


# ── POST /workspace/{wid}/edit — точечная замена НА СТОРОНЕ ФАБРИКИ ──

@app.post("/workspace/{workspace_id}/edit")
async def edit_workspace_file_endpoint(workspace_id: str, req: WorkspaceEditRequest):
    """
    Точечное редактирование файла ВНУТРИ workspace (find & replace).
    Вся логика read -> count -> replace -> write выполняется на фабрике
    атомарно, агент шлёт только {path, old_str, new_str}.

    Коды ответов:
      404 — workspace или файл не найден
      403 — path traversal
      409 — old_str встречается != 1 раза (0 или >1) — замена неоднозначна
      413 — файл слишком большой
    """
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail=f"Workspace {workspace_id} не найден")

    try:
        target = _safe_join(ws_path, req.path)
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e))

    if not os.path.isfile(target):
        raise HTTPException(
            status_code=404,
            detail=f"Файл '{req.path}' не найден в workspace. Создай его через upload_to_workspace.",
        )

    size = os.path.getsize(target)
    if size > MAX_FILE_SIZE_FOR_EDIT:
        raise HTTPException(
            status_code=413,
            detail=f"Файл слишком большой для редактирования ({size} байт)",
        )

    try:
        with open(target, encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Не удалось прочитать файл: {e}")

    count = content.count(req.old_str)
    if count == 0:
        raise HTTPException(
            status_code=409,
            detail="old_str не найден в файле. Проверь точное совпадение "
                   "(пробелы, отступы, переносы строк).",
        )
    if count > 1:
        raise HTTPException(
            status_code=409,
            detail=f"old_str встречается {count} раз(а) — замена неоднозначна. "
                   f"Добавь больше контекста в old_str, чтобы совпадение было уникальным.",
        )

    new_content = content.replace(req.old_str, req.new_str, 1)

    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(new_content)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Не удалось записать файл: {e}")

    _touch_workspace(workspace_id)
    await _editor_notify_changed(workspace_id, [req.path], "edit", tree_hint=False)

    return {
        "ok": True,
        "workspace_id": workspace_id,
        "path": req.path,
        "old_len": len(req.old_str),
        "new_len": len(req.new_str),
        "occurrences_replaced": 1,
        "size_after": len(new_content.encode("utf-8")),
    }



# ── Workspace CRUD endpoints ───────────────────────────────────────

class WorkspaceCreateRequest(BaseModel):
    uid: int | None = Field(None, description="Unix UID владельца (sandbox_users.uid). Передаёт agent_service")


@app.post("/workspace/create")
async def create_workspace(req: WorkspaceCreateRequest | None = None):
    uid = req.uid if req else None
    if uid is not None and not _is_user_uid(uid):
        raise HTTPException(status_code=400, detail=f"uid вне диапазона {UID_MIN}..{UID_MAX}")
    if _IS_ROOT and SANDBOX_UID_STRICT and uid is None:
        raise HTTPException(status_code=400, detail="uid владельца обязателен (SANDBOX_UID_STRICT=1)")
    # Проверяем лимит
    existing = 0
    if os.path.isdir(WORKSPACES_DIR):
        existing = len([d for d in os.listdir(WORKSPACES_DIR) if os.path.isdir(os.path.join(WORKSPACES_DIR, d))])
    if existing >= WORKSPACE_MAX_COUNT:
        # Пытаемся очистить просроченные
        removed = _cleanup_expired_workspaces()
        if existing - removed >= WORKSPACE_MAX_COUNT:
            raise HTTPException(status_code=429, detail=f"Достигнут лимит workspace ({WORKSPACE_MAX_COUNT})")

    workspace_id = _create_workspace_dir()
    ws_path = os.path.join(WORKSPACES_DIR, workspace_id)
    if _IS_ROOT:
        # Владелец каталога = UID, от которого потом пойдёт код этого воркспейса.
        # .ws_meta создаётся ниже от root и остаётся служебным.
        _own_tree(uid if uid is not None else SANDBOX_LEGACY_UID, ws_path)
        if uid is not None:
            os.chmod(ws_path, 0o700)
    # Теневой git для карточки «Изменённые файлы»: .ws_meta/shadow/root.git.
    # Ошибка снимков не должна мешать созданию области.
    try:
        await asyncio.to_thread(ws_diff.init_workspace, ws_path)
    except Exception as e:
        log.warning("[ws_diff] init %s: %s", workspace_id, e)
    return {
        "workspace_id": workspace_id,
        "created_at": time.time(),
        "path": os.path.join(WORKSPACES_DIR, workspace_id),
    }


# ── Изменённые файлы (теневые git-снимки, ws_diff.py) ──────────────

DIFF_CHAT_LIMIT = 30


def _iter_workspaces():
    if not os.path.isdir(WORKSPACES_DIR):
        return
    for wid in os.listdir(WORKSPACES_DIR):
        ws_path = os.path.join(WORKSPACES_DIR, wid)
        if os.path.isdir(ws_path) and os.path.isfile(ws_diff._state_path(ws_path)):
            yield wid, ws_path


@app.post("/workspace/{workspace_id}/diff/snap")
async def diff_snap_endpoint(workspace_id: str, req: DiffSnapRequest):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    try:
        data = await asyncio.to_thread(ws_diff.snap, ws_path, req.request_id, req.chat_id, req.message_id,
                                       req.call_id, req.phase)
    except Exception as e:
        log.warning("[ws_diff] snap %s: %s", workspace_id, e)
        raise HTTPException(status_code=500, detail=f"snapshot failed: {e}")
    data["workspace_id"] = workspace_id
    return data


@app.get("/workspace/{workspace_id}/diff/step")
async def diff_step_endpoint(workspace_id: str, request_id: str, call_id: str, chat_id: str | None = None):
    """Diff одного вызова тула (клик по шагу в «Размышлениях»). chat_id — запрос должен быть из этого чата."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", workspace_id or ""):
        raise HTTPException(status_code=404, detail="Workspace не найден")
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None or not os.path.isdir(ws_path):
        raise HTTPException(status_code=404, detail="Workspace не найден")
    data = await asyncio.to_thread(ws_diff.get_step_diff, ws_path, request_id, call_id, chat_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Шаг не найден")
    data["workspace_id"] = workspace_id
    return data


@app.get("/workspace/{workspace_id}/diff")
async def diff_get_endpoint(workspace_id: str, request_id: str):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    data = await asyncio.to_thread(ws_diff.get_request_diff, ws_path, request_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Снимков для request_id нет")
    data["workspace_id"] = workspace_id
    return data


def _diff_for_chat_sync(chat_id: str, limit: int) -> list[dict]:
    found = []
    for wid, ws_path in _iter_workspaces():
        for rid, meta in ws_diff.requests_for_chat(ws_path, chat_id):
            found.append((meta.get("updated") or 0, wid, ws_path, rid))
    found.sort(reverse=True)
    items = []
    for _, wid, ws_path, rid in found[:limit]:
        try:
            d = ws_diff.get_request_diff(ws_path, rid)
        except Exception as e:
            log.debug("[ws_diff] diff %s/%s: %s", wid, rid, e)
            continue
        if d and d.get("files_count"):
            d["workspace_id"] = wid
            items.append(d)
    items.sort(key=lambda d: d.get("updated") or 0)
    return items


@app.get("/diff/chat/{chat_id}")
async def diff_chat_endpoint(chat_id: str, limit: int = DIFF_CHAT_LIMIT):
    """Все непустые diff чата: один запрос агента может трогать несколько областей —
    тогда приходит несколько записей с одним request_id (фронт склеивает)."""
    limit = max(1, min(int(limit or DIFF_CHAT_LIMIT), 100))
    items = await asyncio.to_thread(_diff_for_chat_sync, str(chat_id), limit)
    return {"chat_id": chat_id, "items": items}


def _diff_attach_sync(request_id: str, message_id: str) -> list[str]:
    hit = []
    for wid, ws_path in _iter_workspaces():
        if ws_diff.has_request(ws_path, request_id) and ws_diff.attach_message(ws_path, request_id, message_id):
            hit.append(wid)
    return hit


@app.post("/diff/attach")
async def diff_attach_endpoint(req: DiffAttachRequest):
    hit = await asyncio.to_thread(_diff_attach_sync, req.request_id, req.message_id)
    return {"ok": True, "workspaces": hit}


@app.get("/workspace/{workspace_id}/usage")
async def workspace_usage_endpoint(workspace_id: str):
    if not _WS_ID_RE.fullmatch(workspace_id):
        raise HTTPException(status_code=400, detail="Некорректный workspace_id")
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    usage = await asyncio.to_thread(ws_quota.ws_usage, ws_path, wait=True)
    return JSONResponse(ws_quota.public_usage(workspace_id, usage),
                        headers={"Cache-Control": "no-store"})


@app.get("/workspace/{workspace_id}/files")
async def list_workspace_files_endpoint(workspace_id: str):
    if not _WS_ID_RE.fullmatch(workspace_id):
        raise HTTPException(status_code=400, detail="Некорректный workspace_id")
    files = _list_workspace_files(workspace_id)
    total = sum(f["size_bytes"] for f in files)
    ws_path = _get_workspace_path(workspace_id)
    return {
        "workspace_id": workspace_id,
        "files": files,
        "total_size_bytes": total,
        "file_count": len(files),
        "usage": ws_quota.public_usage(workspace_id, ws_quota.ws_usage(ws_path, wait=False))
        if ws_path else None,
        # только имена: агент обращается к секретам через os.environ / $ИМЯ
        "secret_names": sorted(_load_secrets(ws_path)) if ws_path else [],
    }


@app.get("/workspace/{workspace_id}/file/{filepath:path}")
async def download_workspace_file_endpoint(workspace_id: str, filepath: str):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None or not os.path.exists(ws_path):
        raise HTTPException(status_code=404, detail="Workspace не найден")

    real_ws_path = os.path.realpath(ws_path)

    # 1. Прямая проверка пути (как передали: "output/file.txt" или "sub/dir/file.txt")
    target = os.path.abspath(os.path.join(ws_path, filepath))

    # 2. Фоллбэк #1: Пробуем заглянуть в папку output/ если передали только имя файла
    if not os.path.isfile(target):
        output_target = os.path.abspath(os.path.join(ws_path, "output", filepath))
        if os.path.isfile(output_target):
            target = output_target

    # 3. Фоллбэк #2: Рекурсивный поиск по имени файла внутри всей папки workspace
    if not os.path.isfile(target):
        filename = os.path.basename(filepath)
        found_files = list(Path(real_ws_path).rglob(filename))
        
        # Берем первый найденный файл
        for file in found_files:
            if file.is_file():
                target = str(file.resolve())
                break

    # Защита от Path Traversal (обязательно после всех резолвов!)
    if (not os.path.realpath(target).startswith(real_ws_path) or not os.path.isfile(target)
            or _is_secrets_target(os.path.realpath(target))):
        raise HTTPException(
            status_code=404, 
            detail=f"Файл '{filepath}' не найден в workspace '{workspace_id}'"
        )

    return FileResponse(
        path=target,
        filename=os.path.basename(target),
        media_type="application/octet-stream",
    )


# Сырой файл для превью/скачивания из графа размышлений (картинки, pdf, видео, html).
# Без фоллбэков по имени (в отличие от /file/...): только точный путь, служебные папки закрыты.
# FileResponse сам отдаёт Range → 206, видео и pdf грузятся потоково.
_RAW_TYPES = {".webp": "image/webp", ".avif": "image/avif", ".mkv": "video/x-matroska",
              ".m4v": "video/mp4", ".mov": "video/quicktime", ".md": "text/plain"}


@app.get("/workspace/{workspace_id}/raw")
async def workspace_raw_endpoint(request: Request, workspace_id: str, path: str, download: int = 0,
                                 request_id: str | None = None, call_id: str | None = None):
    """request_id + call_id: версия файла после этого шага из теневого снимка (ws_diff),
    а не живой файл. Если версии в снимке нет (крупное медиа), отдаём живой файл
    с заголовком X-Ws-Version: live."""
    import mimetypes
    from fastapi.responses import Response
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    try:
        target = _safe_join(ws_path, path.lstrip("/"))
    except ValueError:
        raise HTTPException(status_code=403, detail="Путь вне workspace")
    rel = os.path.relpath(target, os.path.realpath(ws_path))
    if _is_service_path(rel):
        raise HTTPException(status_code=404, detail="Файл не найден")
    if not download and ws_diff._is_secret(rel):
        raise HTTPException(status_code=403, detail="Секретный файл: только скачивание")
    ext = os.path.splitext(target)[1].lower()
    mt = _RAW_TYPES.get(ext) or mimetypes.guess_type(target)[0] or "application/octet-stream"
    if mt.startswith("text/") or mt in ("application/json", "image/svg+xml", "application/javascript"):
        mt += "; charset=utf-8"
    if request_id and call_id:
        ver = await asyncio.to_thread(ws_diff.step_blob, ws_path, request_id, call_id,
                                      rel.replace(os.sep, "/"))
        if ver:
            sha, data = ver
            etag = f'"{sha}"'
            headers = {"ETag": etag, "X-Ws-Version": sha}
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers=headers)
            disp = "attachment" if download else "inline"
            headers["Content-Disposition"] = (
                f"{disp}; filename*=utf-8''{urllib.parse.quote(os.path.basename(target))}")
            return Response(content=data, media_type=mt, headers=headers)
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="Файл не найден")
    resp = FileResponse(
        path=target, media_type=mt, filename=os.path.basename(target),
        content_disposition_type="attachment" if download else "inline",
    )
    if request_id and call_id:
        resp.headers["X-Ws-Version"] = "live"
    return resp


class SecretSetRequest(BaseModel):
    name: str = Field(..., max_length=64)
    value: str = Field(..., max_length=SECRET_VALUE_MAX)


def _secrets_ws(workspace_id: str) -> str:
    if not _WS_ID_RE.match(workspace_id or ""):
        raise HTTPException(status_code=400, detail="Некорректный workspace_id")
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    return ws_path


@app.get("/workspace/{workspace_id}/secrets")
async def list_secrets_endpoint(workspace_id: str):
    """Имена секретов и последние 4 символа значения (для значений длиннее 4 символов)."""
    ws_path = _secrets_ws(workspace_id)
    data = await asyncio.to_thread(_load_secrets, ws_path)
    return {"workspace_id": workspace_id, "secrets": _secrets_public(data),
            "max": SECRETS_MAX}


@app.put("/workspace/{workspace_id}/secrets")
async def set_secret_endpoint(workspace_id: str, body: SecretSetRequest):
    """Создаёт или заменяет секрет. Значение в ответе не возвращается."""
    ws_path = _secrets_ws(workspace_id)
    err = _secret_name_error(body.name)
    if err:
        raise HTTPException(status_code=400, detail=err)
    if not body.value or "\x00" in body.value:
        raise HTTPException(status_code=400, detail="Пустое значение или NUL-символ")

    def _do():
        with _secrets_lock:
            data = _load_secrets(ws_path)
            if body.name not in data and len(data) >= SECRETS_MAX:
                return None
            data[body.name] = body.value
            _save_secrets(ws_path, data)
            return data
    try:
        data = await asyncio.to_thread(_do)
    except OSError as e:
        log.warning("[secrets] %s: запись не удалась: %s", workspace_id, type(e).__name__)
        raise HTTPException(status_code=409, detail="Не удалось сохранить секрет")
    if data is None:
        raise HTTPException(status_code=409, detail=f"Не больше {SECRETS_MAX} секретов на область")
    return {"ok": True, "workspace_id": workspace_id, "name": body.name,
            "last4": _secret_tail(body.value), "secrets": _secrets_public(data)}


@app.delete("/workspace/{workspace_id}/secrets/{name}")
async def delete_secret_endpoint(workspace_id: str, name: str):
    ws_path = _secrets_ws(workspace_id)
    if not SECRET_NAME_RE.match(name or ""):
        raise HTTPException(status_code=400, detail="Некорректное имя")

    def _do():
        with _secrets_lock:
            data = _load_secrets(ws_path)
            existed = data.pop(name, None) is not None
            if existed:
                _save_secrets(ws_path, data)
            return existed, data
    try:
        existed, data = await asyncio.to_thread(_do)
    except OSError as e:
        log.warning("[secrets] %s: удаление не удалось: %s", workspace_id, type(e).__name__)
        raise HTTPException(status_code=409, detail="Не удалось удалить секрет")
    return {"ok": True, "workspace_id": workspace_id, "deleted": existed,
            "secrets": _secrets_public(data)}


@app.delete("/workspace/{workspace_id}")
async def delete_workspace_endpoint(workspace_id: str):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")

    shutil.rmtree(ws_path, ignore_errors=True)
    _synced_hold_state.pop(workspace_id, None)
    await asyncio.to_thread(_notify_chats_workspace_ttl_sync, workspace_id, None, None, False)

    sandbox_tasks.forget_workspace(workspace_id)

    _editor_notify(workspace_id, "gone", {})
    return {"status": "deleted", "workspace_id": workspace_id}


@app.post("/workspace/{workspace_id}/keep")
async def keep_workspace_endpoint(workspace_id: str):
    """Ставит секретный keep-маркер: workspace не будет удалён, пока маркер лежит."""
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    marker = os.path.join(ws_path, WORKSPACE_KEEP_MARKER)
    with open(marker, "w") as f:
        f.write(str(time.time()))
    _own(_ws_owner_uid(ws_path), marker)
    if await asyncio.to_thread(_notify_chats_workspace_ttl_sync, workspace_id, True, None, True):
        _synced_hold_state[workspace_id] = True
    _editor_notify(workspace_id, "ttl", {"permanent": True})
    return {
        "status": "kept",
        "workspace_id": workspace_id,
        "permanent": True,
        "marker": WORKSPACE_KEEP_MARKER,
    }

@app.delete("/workspace/{workspace_id}/keep")
async def unkeep_workspace_endpoint(workspace_id: str):
    """Снимает keep-маркер: workspace возвращается под обычный TTL."""
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    marker = os.path.join(ws_path, WORKSPACE_KEEP_MARKER)
    existed = os.path.exists(marker)
    if existed:
        os.remove(marker)
        default_ttl_h = max(1, int(WORKSPACE_TTL_SECONDS // 3600))
        if await asyncio.to_thread(_notify_chats_workspace_ttl_sync, workspace_id, False, default_ttl_h, True):
            _synced_hold_state[workspace_id] = False
    if existed:
        _editor_notify(workspace_id, "ttl", {"permanent": False})
    return {"status": "released" if existed else "no_marker", "workspace_id": workspace_id}


@app.post("/workspace/cleanup")
async def cleanup_workspaces_endpoint():
    removed = _cleanup_expired_workspaces()
    remaining = 0
    if os.path.isdir(WORKSPACES_DIR):
        remaining = len([d for d in os.listdir(WORKSPACES_DIR) if os.path.isdir(os.path.join(WORKSPACES_DIR, d))])
    return {"removed": removed, "remaining": remaining}


# ── Health ─────────────────────────────────────────────────────────

# ── Editor (read-only) ───────────────────────────────────────
# Дерево и чтение файлов воркспейса для веб-редактора (Monaco). Без записи, без исполнения.

EDITOR_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"} | WS_SERVICE_NAMES
EDITOR_MAX_READ_BYTES = 5 * 1024 * 1024


def _editor_build_tree(base: str) -> list:
    base_real = os.path.realpath(base)

    def walk(dir_path: str) -> list:
        items = []
        try:
            entries = sorted(os.scandir(dir_path), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError:
            return items
        for e in entries:
            if e.name in EDITOR_SKIP_DIRS or ".tmp_editor_" in e.name:
                continue
            rel = os.path.relpath(e.path, base_real)
            if e.is_dir(follow_symlinks=False):
                items.append({"name": e.name, "path": rel, "type": "dir", "children": walk(e.path)})
            else:
                try:
                    size = e.stat().st_size
                except OSError:
                    size = 0
                items.append({"name": e.name, "path": rel, "type": "file", "size": size})
        return items

    return walk(base_real)


@app.get("/workspace/{workspace_id}/editor/tree")
async def editor_tree_endpoint(workspace_id: str):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    return {"workspace_id": workspace_id, "tree": _editor_build_tree(ws_path)}


@app.get("/workspace/{workspace_id}/editor/read")
async def editor_read_endpoint(workspace_id: str, path: str):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    try:
        target = _safe_join(ws_path, path)
    except ValueError:
        raise HTTPException(status_code=403, detail="Путь вне workspace")
    if _is_service_path(os.path.relpath(target, os.path.realpath(ws_path))) or not os.path.isfile(target):
        raise HTTPException(status_code=404, detail=f"Файл '{path}' не найден")
    size = os.path.getsize(target)
    if size > EDITOR_MAX_READ_BYTES:
        raise HTTPException(status_code=413, detail=f"Файл слишком большой ({size} байт)")
    try:
        with open(target, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8")
        is_binary = False
    except UnicodeDecodeError:
        text = ""
        is_binary = True
    return {
        "workspace_id": workspace_id,
        "path": path,
        "size": size,
        "is_binary": is_binary,
        "content": text,
    }


class EditorWriteRequest(BaseModel):
    path: str
    content: str


EDITOR_MAX_WRITE_BYTES = 5 * 1024 * 1024


@app.put("/workspace/{workspace_id}/editor/write")
async def editor_write_endpoint(workspace_id: str, body: EditorWriteRequest):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    try:
        target = _safe_join(ws_path, body.path)
    except ValueError:
        raise HTTPException(status_code=403, detail="Путь вне workspace")
    if _is_service_path(os.path.relpath(target, os.path.realpath(ws_path))):
        raise HTTPException(status_code=403, detail="Служебный путь")
    if os.path.isdir(target):
        raise HTTPException(status_code=400, detail="Путь указывает на директорию")
    data = body.content.encode("utf-8")
    if len(data) > EDITOR_MAX_WRITE_BYTES:
        raise HTTPException(status_code=413, detail=f"Файл слишком большой ({len(data)} байт)")
    parent = os.path.dirname(target)
    if not os.path.isdir(parent):
        raise HTTPException(status_code=404, detail="Родительская папка не найдена")
    tmp = target + ".tmp_editor_" + uuid.uuid4().hex[:8]
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        _own(_ws_owner_uid(ws_path), tmp)
        os.replace(tmp, target)
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Ошибка записи: {e}")
    rel = os.path.relpath(target, os.path.realpath(ws_path))
    change = await asyncio.to_thread(_workspace_files_changed, workspace_id, [rel], "editor", False)
    # gateway сам раздаст change подписчикам (не дублируем push из песочницы)
    return {"workspace_id": workspace_id, "path": body.path, "size": len(data), "ok": True,
            "change": change}


@app.get("/workspace/{workspace_id}/editor/ttl")
async def editor_ttl_endpoint(workspace_id: str):
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")

    now = time.time()
    immortal = _has_keep_hold(ws_path)

    last_active_file = os.path.join(ws_path, ".last_active")
    created_file = os.path.join(ws_path, ".created_at")
    try:
        if os.path.exists(last_active_file):
            ts = float(open(last_active_file).read().strip())
        elif os.path.exists(created_file):
            ts = float(open(created_file).read().strip())
        else:
            ts = now
    except (ValueError, OSError):
        ts = now

    age = max(0.0, now - ts)
    remaining = None if immortal else max(0, int(WORKSPACE_TTL_SECONDS - age))

    return {
        "workspace_id": workspace_id,
        "ttl_seconds": WORKSPACE_TTL_SECONDS,
        "last_active": ts,
        "remaining_seconds": remaining,
        "immortal": immortal,
    }


# ── Editor: live-обновление через push в gateway ─────────────────
# Песочница НЕ сканирует workspace. Событие уходит в gateway только после того, как
# отработал инструмент: /execute и /submit — если агент передал changed_files,
# /edit и /upload — по известным путям, keep/unkeep — смена TTL, delete/TTL-очистка — gone.
# Gateway (editor_gw) раздаёт событие открытым SSE-подпискам редактора.

# Через запятую — несколько gateway (main + Sigma): у каждого свой in-memory хаб SSE.
EDITOR_NOTIFY_URL = os.environ.get(
    "EDITOR_NOTIFY_URL",
    "http://api_gateway:7000/internal/editor/notify,http://api_gateway_sigma:7010/internal/editor/notify",
)
EDITOR_NOTIFY_URLS = [u.strip() for u in EDITOR_NOTIFY_URL.split(",") if u.strip()]
EDITOR_NOTIFY_TOKEN = os.environ.get("EDITOR_NOTIFY_TOKEN", "")
EDITOR_NOTIFY_TIMEOUT = 1.5
EDITOR_NOTIFY_MAX_PATHS = 200
_editor_notify_tasks: set = set()
# Внутренний вызов в сеть compose — мимо HTTP(S)_PROXY из окружения
_editor_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _editor_parse_changed(ws_path: str, changed) -> tuple[list[str], bool] | None:
    """'' / [] -> None (без уведомления); '*' -> ([], True) полный ресинк;
    пути (относительные или абсолютные внутри workspace) -> (rel_paths, full)."""
    if changed is None:
        return None
    if isinstance(changed, str):
        raw = changed.strip()
        if not raw:
            return None
        items = raw.replace("\n", ",").split(",")
    else:
        items = [str(x) for x in changed]
    items = [x.strip() for x in items if x and x.strip()]
    if not items:
        return None
    if "*" in items:
        return [], True
    base_real = os.path.realpath(ws_path)
    rels: list[str] = []
    full = False
    for item in items:
        try:
            target = _safe_join(base_real, item)
        except ValueError:
            continue  # путь вне workspace — игнорируем
        rel = os.path.relpath(target, base_real)
        if rel == ".":
            full = True
            continue
        if _is_service_path(rel) or ".tmp_editor_" in rel:
            continue
        if rel not in rels:
            rels.append(rel)
    if not rels and not full:
        return None
    return rels, full


# ── .ws_meta: метаданные изменений внутри области ────────────────
# index.json   — путь → {size, mtime, sha1?, seq}; обновляется ТОЛЬКО по путям,
#                которые сообщил инструмент (без обхода папок).
# events.jsonl — кольцевой журнал последних WS_META_EVENTS_MAX событий.
# Код агента живёт в той же папке и может испортить .ws_meta, поэтому это кэш:
# битый/пропавший индекс -> событие с truncated=True (полный ресинк редактора).

def _ws_meta_paths(ws_path: str) -> tuple[str, str, str, str]:
    d = os.path.join(ws_path, WS_META_DIR)
    return d, os.path.join(d, "index.json"), os.path.join(d, "events.jsonl"), os.path.join(d, ".lock")


def _ws_meta_git_exclude(ws_path: str) -> None:
    """Если репозиторий склонирован в корень области — прячем .ws_meta от git."""
    info = os.path.join(ws_path, ".git", "info")
    if not os.path.isdir(os.path.join(ws_path, ".git")):
        return
    try:
        os.makedirs(info, exist_ok=True)
        ex = os.path.join(info, "exclude")
        line = f"/{WS_META_DIR}/"
        cur = open(ex, encoding="utf-8").read() if os.path.exists(ex) else ""
        if line not in cur.splitlines():
            with open(ex, "a", encoding="utf-8") as f:
                f.write(("" if not cur or cur.endswith("\n") else "\n") + line + "\n")
    except OSError:
        pass


def _ws_meta_atomic_write(path: str, text: str) -> None:
    tmp = f"{path}.tmp{uuid.uuid4().hex[:6]}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _ws_meta_load_index(index_path: str) -> tuple[dict, bool]:
    """-> (index, ok). Нет файла — пустой индекс, ok=True (новая область)."""
    if not os.path.exists(index_path):
        return {"seq": 0, "files": {}}, True
    try:
        data = json.load(open(index_path, encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            raise ValueError("bad index")
        data["seq"] = int(data.get("seq", 0))
        return data, True
    except (OSError, ValueError, TypeError):
        return {"seq": 0, "files": {}}, False


def _ws_meta_append_event(events_path: str, event: dict) -> None:
    with open(events_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    try:
        with open(events_path, encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > WS_META_EVENTS_MAX * 2:  # подрезаем редко, не на каждой записи
            _ws_meta_atomic_write(events_path, "".join(lines[-WS_META_EVENTS_MAX:]))
    except OSError:
        pass


def _ws_meta_stat(target: str) -> dict | None:
    try:
        st = os.stat(target)
    except OSError:
        return None
    rec = {"size": st.st_size, "mtime": round(st.st_mtime, 6)}
    if st.st_size <= WS_META_HASH_MAX_BYTES:
        try:
            h = hashlib.sha1()
            with open(target, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 16), b""):
                    h.update(chunk)
            rec["sha1"] = h.hexdigest()
        except OSError:
            pass
    return rec


def _ws_meta_apply(ws_path: str, rels: list[str], full: bool, source: str) -> dict:
    """Сравнивает пути с прошлым состоянием из index.json, обновляет индекс и журнал.
    Возвращает payload события редактора: created/modified/deleted + seq."""
    meta_dir, index_path, events_path, lock_path = _ws_meta_paths(ws_path)
    fresh_dir = not os.path.isdir(meta_dir)
    os.makedirs(meta_dir, exist_ok=True)
    if fresh_dir:
        _ws_meta_git_exclude(ws_path)

    created, modified, deleted = [], [], []
    tree_dirty = full
    truncated = full or len(rels) > EDITOR_NOTIFY_MAX_PATHS

    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # /submit в фоне + параллельный /execute
        index, ok = _ws_meta_load_index(index_path)
        if not ok:
            truncated = True
        files = index["files"]
        seq = index["seq"] + 1

        for rel in rels[:EDITOR_NOTIFY_MAX_PATHS]:
            target = os.path.join(ws_path, rel)
            prev = files.get(rel)
            if os.path.isdir(target):
                tree_dirty = truncated = True  # папка — точный список неизвестен
                continue
            cur = _ws_meta_stat(target) if os.path.exists(target) else None
            if cur is None:
                if prev is not None:
                    files.pop(rel, None)
                deleted.append(rel)  # даже без prev — редактор мог держать файл открытым
                continue
            cur["seq"] = seq
            if prev is None:
                created.append(rel)
            elif prev.get("sha1") and cur.get("sha1"):
                if prev["sha1"] != cur["sha1"]:
                    modified.append(rel)
                else:
                    cur["seq"] = prev.get("seq", seq)  # касание без правки
            elif (prev.get("size"), prev.get("mtime")) != (cur["size"], cur["mtime"]):
                modified.append(rel)
            else:
                cur["seq"] = prev.get("seq", seq)
            files[rel] = cur

        changed = bool(created or modified or deleted or truncated)
        if changed:
            index["seq"] = seq
            index["updated_at"] = time.time()
            try:
                _ws_meta_atomic_write(index_path, json.dumps(index, ensure_ascii=False))
                _ws_meta_append_event(events_path, {
                    "seq": seq, "ts": index["updated_at"], "source": source,
                    "created": created, "modified": modified, "deleted": deleted,
                    "truncated": truncated,
                })
            except OSError as e:
                log.warning("[ws_meta] %s: запись не удалась: %s", ws_path, e)
                truncated = True
        else:
            seq = index["seq"]

    return {
        "created": created,
        "modified": modified,
        "deleted": deleted,
        "tree_changed": bool(tree_dirty or created or deleted),
        "truncated": truncated,
        "seq": seq,
        "changed": changed,
    }

def _editor_notify_sync(workspace_id: str, event: str, data: dict) -> bool:
    """Шлёт событие всем gateway из EDITOR_NOTIFY_URLS. True — доставлено хотя бы в один."""
    if not EDITOR_NOTIFY_TOKEN or not EDITOR_NOTIFY_URLS:
        return False
    body = json.dumps({"workspace_id": workspace_id, "event": event, "data": data},
                      ensure_ascii=False).encode("utf-8")
    ok = False
    for url in EDITOR_NOTIFY_URLS:
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/json", "X-Editor-Token": EDITOR_NOTIFY_TOKEN},
        )
        try:
            with _editor_opener.open(req, timeout=EDITOR_NOTIFY_TIMEOUT) as r:
                ok = ok or (200 <= r.status < 300)
        except Exception as e:
            log.debug("[editor-notify] %s %s -> %s не доставлено: %s", event, workspace_id, url, e)
    return ok


def _editor_notify(workspace_id: str, event: str, data: dict) -> None:
    """Fire-and-forget из async-кода: ответ инструмента не ждёт gateway."""
    if not EDITOR_NOTIFY_TOKEN or not workspace_id:
        return
    t = asyncio.create_task(asyncio.to_thread(_editor_notify_sync, workspace_id, event, data))
    _editor_notify_tasks.add(t)
    t.add_done_callback(_editor_notify_tasks.discard)


def _workspace_files_changed(workspace_id: str | None, changed, source: str,
                             tree_hint: bool = True) -> dict | None:
    """Точка входа после работы инструмента над файлами области:
    1) продлевает TTL (любое изменение файла = снова WORKSPACE_TTL_HOURS);
    2) сравнивает пути с .ws_meta/index.json и пишет журнал.
    Возвращает payload события для редактора или None, если менять нечего."""
    if not workspace_id:
        return None
    ws_path = _get_workspace_path(workspace_id)
    if ws_path is None:
        return None
    parsed = _editor_parse_changed(ws_path, changed)
    if parsed is None:
        return None
    _touch_workspace(workspace_id)
    rels, full = parsed
    try:
        data = _ws_meta_apply(ws_path, rels, full, source)
    except Exception as e:  # кэш не должен ронять инструмент
        log.warning("[ws_meta] %s: %s — полный ресинк", workspace_id, e)
        data = {"created": [], "modified": [], "deleted": [], "tree_changed": True,
                "truncated": True, "seq": None, "changed": True}
    if not data.pop("changed"):
        return None
    if tree_hint and source != "editor":
        data["tree_changed"] = data["tree_changed"] or bool(data["truncated"])
    data["source"] = source
    data["ttl_reset"] = True
    return data


async def _editor_notify_changed(workspace_id: str | None, changed, source: str,
                                 tree_hint: bool = True) -> None:
    """Метаданные пишутся всегда; push в gateway — только если задан EDITOR_NOTIFY_TOKEN."""
    data = await asyncio.to_thread(_workspace_files_changed, workspace_id, changed, source, tree_hint)
    if data:
        _editor_notify(workspace_id, "change", data)

# ── Фоновые задачи (sandbox_tasks.py) ─────────────────────────────

async def _task_after_run(workspace_id: str, changed_files) -> None:
    _touch_workspace(workspace_id)
    await asyncio.to_thread(_sync_workspaces_hold_sync, workspace_id)
    if changed_files:
        await _editor_notify_changed(workspace_id, changed_files, "task")


sandbox_tasks.bind(
    get_workspace_path=_get_workspace_path,
    touch_workspace=_touch_workspace,
    run_code=_run_code_sync,
    after_run=_task_after_run,
)
app.include_router(sandbox_tasks.router)

ws_live.bind(
    workspaces_dir=lambda: WORKSPACES_DIR,
    ttl_seconds=WORKSPACE_TTL_SECONDS,
    keep_marker=WORKSPACE_KEEP_MARKER,
    service_names=WS_SERVICE_NAMES,
    meta_dir=WS_META_DIR,
    touch_workspace=lambda wid: _touch_workspace(wid),
    notify_ttl=lambda *a: _notify_chats_workspace_ttl_sync(*a),
    editor_notify=lambda wid, ev, data: _editor_notify(wid, ev, data),
)
app.include_router(ws_live.router)


@app.get("/health")
async def health():
    return {"status": "ok", "version": "v3"}


# ── Lifespan: Kafka producer + cleanup loop ────────────────────────

@app.on_event("startup")
async def startup():
    os.makedirs(WORKDIR, exist_ok=True)
    os.makedirs(WORKSPACES_DIR, exist_ok=True)
    if _IS_ROOT:
        # 711: в свою папку войти можно, список чужих не прочитать
        for d in (WORKDIR, WORKSPACES_DIR):
            try:
                os.chown(d, 0, 0)
                os.chmod(d, 0o711)
            except OSError as e:
                log.warning("[uid] не удалось выставить права %s: %s", d, e)
    log.info("[uid] root=%s strict=%s legacy_uid=%s", _IS_ROOT, SANDBOX_UID_STRICT, SANDBOX_LEGACY_UID)
    # Kafka producer (ленивый — запустится при первом /submit)
    asyncio.create_task(sandbox_tasks.start_producer())
    # Фоновая очистка workspace и синхронизация .ws_hold
    asyncio.create_task(_workspace_cleanup_loop())
    asyncio.create_task(_workspace_hold_sync_loop())
    asyncio.create_task(_shadow_compact_loop())
    log.info("Sandbox v3 запущен. WORKDIR=%s KAFKA=%s", WORKDIR, KAFKA_BROKER)
    if not SANDBOX_API_TOKEN:
        log.warning("SANDBOX_API_TOKEN не задан: API песочницы открыто без авторизации")
    if not EDITOR_NOTIFY_TOKEN:
        log.warning("EDITOR_NOTIFY_TOKEN не задан: live-обновление веб-редактора выключено")


@app.on_event("shutdown")
async def shutdown():
    await sandbox_tasks.shutdown()
    log.info("Sandbox v3 остановлен")
