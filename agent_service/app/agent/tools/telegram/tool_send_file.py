"""
tools/telegram/tool_send_file.py
────────────────────────────────────────
Явная отправка одного или нескольких уже существующих файлов пользователю.
Не создаёт файлы — только валидирует пути (или материализует image_key)
и передаёт их дальше по контракту saved_files за один вызов.
"""

import logging
import os
import re
import shutil
import tempfile
import uuid
from typing import List, Optional
import httpx
from app.agent.common.sandbox_auth import sandbox_headers

from langchain_core.tools import tool

from agent.media import attachments
from agent.core import generated_images as gen_store

log = logging.getLogger(__name__)

# Файлы для отправки лежат в /app/generated_files. /sandbox не разрешён:
# это общая служебная папка всех чатов (архив скриптов, библиотека кода).
ALLOWED_SEND_ROOTS = ["/app/generated_files"]

MAX_SEND_FILE_SIZE = 20 * 1024 * 1024
# Куда материализуются файлы из media_store перед отправкой.
MEDIA_DEST_ROOT = "/app/generated_files"
# Каждая отправка по paths получает свою папку sf_<uid>/: ключ OBS строится
# из папки и имени, и файл с тем же именем не перезаписывает прошлую отправку.
SENT_DIR_PREFIX = "sf_"
SENT_UID_LEN = 20
# Папки, где путь уже уникален на файл: копия не нужна.
_UNIQUE_DIR_PREFIXES = (SENT_DIR_PREFIX, "media_")
_UNIQUE_DIRS = ("_img_keys",)


def _valid_send_path(path: str) -> str | None:
    real = os.path.realpath(path)
    if not any(real.startswith(os.path.realpath(r) + os.sep) for r in ALLOWED_SEND_ROOTS):
        return None
    return real


# Находит пути вида: /tmp/exec/workspaces/<workspace_id>/<filepath>
WORKSPACE_PATH_REGEX = re.compile(
    r".*?/workspaces/(?P<ws_id>[a-f0-9\-]+)/(?P<rel_path>.+)"
)
SANDBOX_URL = os.environ.get("SANDBOX_SERVICE_URL", "http://agent_sandbox:8005")


def _extract_workspace_info(path: str):
    """Извлекает workspace_id и относительный путь из строки пути."""
    match = WORKSPACE_PATH_REGEX.match(path)
    if match:
        return match.group("ws_id"), match.group("rel_path")
    return None, None


async def _fetch_file_from_sandbox(
    workspace_id: str, filepath: str, local_dest: str
) -> bool:
    """Скачивает файл из эндпоинта песочницы и сохраняет его локально."""
    url = f"{SANDBOX_URL}/workspace/{workspace_id}/file/{filepath}"
    try:
        async with httpx.AsyncClient(headers=sandbox_headers(), timeout=30.0) as client:
            response = await client.get(url)
            if response.status_code == 200:
                os.makedirs(os.path.dirname(local_dest), exist_ok=True)
                with open(local_dest, "wb") as f:
                    f.write(response.content)
                return True
            return False
    except Exception as e:
        print(f"[send_file_to_user] Ошибка при скачивании из sandbox: {e}")
        return False


async def _materialize_image_key(agent, image_key: str) -> dict | None:
    """Достаёт сгенерированную картинку по image_key (OBS, у старых записей БД)
    и кладёт её во ВРЕМЕННЫЙ файл на диске, чтобы транспорт мог отдать её так же,
    как обычный saved_files. Источник истины — OBS, файл эфемерный.

    Возвращает {"path", "name", "size_bytes"} или None, если не нашли/ошибка.
    """
    db = getattr(agent, "db", None)
    pool = getattr(db, "pool", None) if db else None
    if pool is None:
        log.warning("send_file_to_user: нет пула БД для материализации image_key=%s", image_key)
        return None

    key = str(image_key).strip()
    if not key:
        return None

    try:
        img = await gen_store.load_by_key(pool, key)
    except Exception as e:
        log.error("send_file_to_user: ошибка запроса image_key=%s: %s", key, e)
        return None

    if not img:
        return None

    try:
        raw = img["data"]
        fname = img["file_name"] or f"{key}.jpg"
        ext = os.path.splitext(fname)[1].lower() or ".jpg"
        # Тот же путь, что у generate_image: при отправке в этот же чат ключ OBS
        # совпадает с generated_images.obs_key, второй копии в OBS не появляется.
        path = gen_store.cache_path(img["image_key"] or key, ext)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.isfile(path):
            fd, tmp = tempfile.mkstemp(prefix=".gi_", suffix=ext, dir=os.path.dirname(path))
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.replace(tmp, path)
        return {"path": path, "name": os.path.basename(fname), "size_bytes": len(raw)}
    except Exception as e:
        log.error("send_file_to_user: не смог материализовать image_key=%s: %s", key, e)
        return None


_MIME_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
    "audio/ogg": ".ogg", "audio/mpeg": ".mp3", "video/mp4": ".mp4", "application/pdf": ".pdf",
}


async def _materialize_media_id(chat_id, media_id: str) -> tuple[dict | None, str | None]:
    """Файл из media_store этого чата (Redis) → временный файл в generated_files.

    Возвращает (saved_file, err). Чужие чаты недоступны: ключ строится по chat_id.
    """
    mid = str(media_id).strip()
    if chat_id is None:
        return None, "Медиа-хранилище недоступно: chat_id неизвестен."
    # Redis → диск вложений → OBS (agent.media.attachments)
    att, err = await attachments.resolve_media_id(chat_id, mid)
    if err:
        return None, err
    return _materialize_attachment(att, mid)


def _materialize_attachment(att, tag: str) -> tuple[dict | None, str | None]:
    """Копия вложения в generated_files/media_<tag>/ — дальше как обычный файл отправки."""
    mid = str(tag or "x")
    raw = att.read()
    meta = {"name": att.name, "mime": att.mime}
    if len(raw) > MAX_SEND_FILE_SIZE:
        return None, f"media_id '{mid}': {len(raw)} байт, лимит {MAX_SEND_FILE_SIZE}."
    meta = meta or {}
    name = os.path.basename(str(meta.get("name") or "")) or f"media_{mid}"
    if not os.path.splitext(name)[1]:
        name += _MIME_EXT.get(str(meta.get("mime") or "").lower(), "")
    safe_mid = re.sub(r"[^A-Za-z0-9_-]", "", mid)[:32] or "x"
    dest_dir = os.path.join(MEDIA_DEST_ROOT, f"media_{safe_mid}")
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, name)
    with open(path, "wb") as f:
        f.write(raw)
    return {
        "filename": name,
        "name": name,
        "path": path,
        "size_bytes": len(raw),
        "kind": _detect_media_kind(path),
    }, None


def _normalize_str_list(*values) -> List[str]:
    result: List[str] = []
    seen = set()
    for val in values:
        if not val:
            continue
        items = val if isinstance(val, (list, tuple, set)) else [val]
        for item in items:
            s = str(item).strip()
            if s and s not in seen:
                seen.add(s)
                result.append(s)
    return result


def _detect_media_kind(target: str) -> str:
    _ext = os.path.splitext(target)[1].lower()
    if _ext in (".ogg", ".oga", ".opus"):
        return "voice"
    if _ext in (".mp4", ".mov", ".webm", ".mkv"):
        return "video"
    if _ext in (".mp3", ".m4a", ".aac", ".flac", ".wav"):
        return "audio"
    if _ext in (".png", ".jpg", ".jpeg", ".webp"):
        return "image"
    return "file"


def _new_sent_dir() -> tuple[str, str]:
    uid = uuid.uuid4().hex[:SENT_UID_LEN]
    return uid, os.path.join(MEDIA_DEST_ROOT, f"{SENT_DIR_PREFIX}{uid}")


def _unique_uid(path: str) -> str | None:
    """uid папки, если путь уже уникален на файл (sf_/media_/_img_keys), иначе None."""
    try:
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(MEDIA_DEST_ROOT))
    except ValueError:
        return None
    parts = rel.split(os.sep)
    if len(parts) < 2 or parts[0] in ("..", "."):
        return None
    top = parts[0]
    if top in _UNIQUE_DIRS:
        return os.path.splitext(parts[-1])[0][-SENT_UID_LEN:]
    for pref in _UNIQUE_DIR_PREFIXES:
        if top.startswith(pref) and len(top) > len(pref):
            return top[len(pref):][:SENT_UID_LEN]
    return None


def _snapshot(target: str) -> tuple[str, str]:
    """Копия файла в sf_<uid>/<имя>. Возвращает (путь, uid).

    Исходник может перезаписать следующий шаг (тот же output/report.pdf), а
    копия остаётся как была: и локальная ссылка, и ключ OBS у отправки свои.
    """
    uid = _unique_uid(target)
    if uid:
        return target, uid
    uid, dest_dir = _new_sent_dir()
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, os.path.basename(target))
    shutil.copyfile(target, dest)
    return dest, uid


async def _resolve_single_path(raw_path: str) -> tuple[dict | None, str | None]:
    target = _valid_send_path(raw_path)
    uid = None

    if target is None or not os.path.isfile(target):
        ws_id, rel_path = _extract_workspace_info(raw_path)
        print(f"ИЗВЛЕЧЕННЫЕ ПУТИ: id={ws_id}, path={rel_path}")
        if ws_id and rel_path:
            # Сразу в свою папку: прошлая отправка того же файла не перезаписывается.
            uid, download_dir = _new_sent_dir()
            filename = os.path.basename(rel_path)
            downloaded_target = os.path.join(download_dir, filename)

            success = await _fetch_file_from_sandbox(
                workspace_id=ws_id,
                filepath=rel_path,
                local_dest=downloaded_target,
            )

            if success:
                target = downloaded_target
            else:
                return None, f"Файл не найден локально и не удалось скачать из workspace '{ws_id}': {rel_path}"
        else:
            if target is None:
                return None, (
                    f"Путь '{raw_path}' недоступен для отправки. Отправлять можно файлы из "
                    f"/app/generated_files (path из saved_files) или из workspace: "
                    f"/tmp/exec/workspaces/<workspace_id>/output/<file>."
                )
            return None, (
                f"Файл '{raw_path}' не найден. Возьми path из saved_files последнего "
                f"execute_python_code или download_workspace_file; для файлов в workspace "
                f"проверь имя через list_workspace_files."
            )

    try:
        size = os.path.getsize(target)
    except OSError as e:
        return None, f"Не удалось получить размер файла '{raw_path}': {e}"

    if size > MAX_SEND_FILE_SIZE:
        return None, f"Файл '{os.path.basename(target)}' слишком большой для отправки ({size} байт, лимит {MAX_SEND_FILE_SIZE})."

    if uid is None:
        try:
            target, uid = _snapshot(target)
        except OSError as e:
            return None, f"Не удалось подготовить копию файла '{raw_path}' для отправки: {e}"

    return {
        "filename": os.path.basename(target),
        "name": os.path.basename(target),
        "path": target,
        "uid": uid,
        "size_bytes": size,
        "kind": _detect_media_kind(target),
    }, None


def make_send_file_tool(agent, chat_id=None):

    @tool
    async def send_file_to_user(
        paths: Optional[List[str]] = None,
        image_keys: Optional[List[str]] = None,
        path: str = "",
        image_key: str = "",
        media_ids: Optional[List[str]] = None,
    ) -> dict:
        """
        Sends one or multiple existing files from the sandbox or generated_files
        folder to the user in a single call. Always pass all ready files together
        via `paths` (or `image_keys`) instead of calling the tool multiple times.

        For images created by generate_image: pass `image_keys` (list of UUIDs from
        the generate_image report) or `image_key` instead of file paths — generated
        pictures are stored by image_key and have no disk path.

        WORKING WITH FILES/PRESENTATIONS/MEDIA: if you need to give the user
        artifacts assembled at the factory (presentation, video, archive, doc):
        create a workspace (create_workspace), assemble the files there, place them in output/,
        and call this tool once with `paths=["/tmp/exec/workspaces/{workspace_id}/output/<file1>", ...]`
        — all listed files will be auto-downloaded from the factory and sent.
        Do NOT call download_workspace_file before this tool: workspace paths are passed directly.

        To resend a file the user sent earlier in this chat (voice, photo, document),
        pass its media_id from the "CHAT MEDIA STORAGE" registry in `media_ids`.
        If a file does not exist, inform the user instead of retrying.
        Every file sent by path gets its own `uid` and a snapshot `path` in
        saved_files, so resending a file with the same name never overwrites
        an earlier one. Refer to the sent file by that returned `path`.

        Arguments:
            paths: list of full paths to the files to send in one batch, for example
                ["/app/generated_files/{run_id}/chart.png", "/tmp/exec/workspaces/{workspace_id}/output/report.pdf"].
            image_keys: list of UUIDs of pictures created by generate_image to send in one batch.
            path: (optional, backward-compatible) single file path. Prefer `paths` when sending multiple files.
            image_key: (optional, backward-compatible) single UUID of a generated image. Prefer `image_keys` for multiple images.
            media_ids: list of media_id from this chat's media storage (files the user sent, TTL 24h).
        """
        all_paths = _normalize_str_list(paths, path)
        all_image_keys = _normalize_str_list(image_keys, image_key)
        all_media_ids = _normalize_str_list(media_ids)

        if not all_paths and not all_image_keys and not all_media_ids:
            return {
                "ok": False,
                "error": "Не переданы ни paths/path, ни image_keys/image_key, ни media_ids. "
                         "Укажи пути в paths, ключи картинок в image_keys или media_id в media_ids.",
            }

        saved_files: List[dict] = []
        errors: List[str] = []

        for key in all_image_keys:
            mat = await _materialize_image_key(agent, key)
            if mat is None:
                errors.append(
                    f"Картинка с image_key '{key}' не найдена в хранилище. "
                    f"Проверь ключ в отчёте generate_image."
                )
            else:
                saved_files.append(
                    {
                        "filename": mat["name"],
                        "name": mat["name"],
                        "path": mat["path"],
                        "size_bytes": mat["size_bytes"],
                        "kind": "image",
                    }
                )

        for mid in all_media_ids:
            file_entry, err = await _materialize_media_id(chat_id, mid)
            if err:
                errors.append(err)
            else:
                saved_files.append(file_entry)

        for raw_p in all_paths:
            if attachments.is_attachment_path(raw_p):
                # Вложение пользователя: только своего чата.
                att, err = await attachments.resolve(chat_id, raw_p)
                file_entry = None
                if att is not None:
                    file_entry, err = _materialize_attachment(
                        att, os.path.basename(os.path.dirname(att.path or "")) or "att")
            else:
                file_entry, err = await _resolve_single_path(raw_p)
            if err:
                errors.append(err)
            elif file_entry:
                saved_files.append(file_entry)

        if not saved_files:
            return {
                "ok": False,
                "error": "; ".join(errors) if errors else "Не удалось подготовить файлы к отправке.",
            }

        res = {
            "ok": True,
            "saved_files": saved_files,
        }
        if errors:
            res["errors"] = errors
        return res

    return send_file_to_user
