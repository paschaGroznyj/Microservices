"""Вложения пользователя: одно место хранения и один резолвер для всех тулов.

Где лежат:
  ATTACHMENTS_ROOT/{chat_id}/{message_id}/{имя}   (по умолчанию /app/attachments)
  ATTACHMENTS_ROOT/{chat_id}/.index.json          media_id -> относительный путь

Раньше вложения писались в /app/generated_files/{message_id}/ вперемешку с
результатами тулов, жили 30 минут и искались glob-ом по всем чатам. Теперь у них
своя папка с TTL ATTACHMENTS_TTL_SECONDS (сутки, как у media_store), путь
содержит chat_id, а резолвер ищет только в папке текущего чата.

Ключ OBS не меняется: catchpm/{chat_id}/{message_id}__{имя}
(obs_file_storage._run_id_and_name знает этот корень), поэтому старые объекты
в бакете находятся по новому пути.

Порядок поиска в resolve():
  1. media_id: Redis (media_store) -> диск по .index.json -> OBS;
  2. полный путь внутри папки чата: диск -> OBS;
  3. голое имя: только среди вложений этого чата; несколько совпадений —
     ошибка со списком кандидатов, а не первое попавшееся.
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)

ATTACHMENTS_ROOT = os.path.realpath(os.getenv("ATTACHMENTS_ROOT", "/app/attachments"))
ATTACHMENTS_TTL_SECONDS = int(os.getenv("ATTACHMENTS_TTL_SECONDS", str(24 * 3600)))
CLEANER_INTERVAL_SECONDS = 15 * 60
INDEX_NAME = ".index.json"

_SAFE_RE = re.compile(r"[^\w.\-]+", re.UNICODE)


def _safe_part(value, fallback: str) -> str:
    """Один сегмент пути без разделителей и обхода каталогов."""
    s = os.path.basename(str(value or "").strip()) or fallback
    s = _SAFE_RE.sub("_", s).strip("._") or fallback
    return s[:200]


def _safe_name(name) -> str:
    base = os.path.basename(str(name or "").strip()) or "file"
    base = base.replace("\x00", "")
    return base if base not in (".", "..") else "file"


def chat_dir(chat_id) -> str:
    return os.path.join(ATTACHMENTS_ROOT, _safe_part(chat_id, "nochat"))


def is_attachment_path(path) -> bool:
    real = os.path.realpath(str(path or ""))
    return real.startswith(ATTACHMENTS_ROOT + os.sep)


def owner_chat(path) -> str | None:
    """chat_id из пути вложения или None, если путь не в ATTACHMENTS_ROOT."""
    if not is_attachment_path(path):
        return None
    rel = os.path.relpath(os.path.realpath(path), ATTACHMENTS_ROOT)
    return rel.split(os.sep, 1)[0]


def _in_chat(path: str, chat_id) -> bool:
    root = chat_dir(chat_id)
    return os.path.realpath(path).startswith(root + os.sep)


# ── индекс media_id -> путь ────────────────────────────────────────────────

def _index_path(chat_id) -> str:
    return os.path.join(chat_dir(chat_id), INDEX_NAME)


def _load_index(chat_id) -> dict:
    try:
        with open(_index_path(chat_id), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(chat_id, media_id: str, path: str) -> None:
    idx = _load_index(chat_id)
    idx[str(media_id)] = os.path.relpath(path, chat_dir(chat_id))
    tmp = _index_path(chat_id) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False)
    os.replace(tmp, _index_path(chat_id))


# ── запись ────────────────────────────────────────────────────────────────

def save(chat_id, message_id, name, raw: bytes, media_id: str | None = None) -> str:
    """Кладёт вложение на диск и возвращает абсолютный путь."""
    d = os.path.join(chat_dir(chat_id), _safe_part(message_id, "msg"))
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, _safe_name(name))
    with open(path, "wb") as f:
        f.write(raw)
    if media_id:
        try:
            _remember(chat_id, media_id, path)
        except OSError as e:
            log.warning("[attachments] индекс %s не записан: %s", chat_id, e)
    return path


def link_media_id(chat_id, media_id: str, path: str) -> None:
    """Связать media_id с уже сохранённым файлом (если media_id появился позже)."""
    if media_id and path and _in_chat(path, chat_id):
        try:
            _remember(chat_id, media_id, path)
        except OSError as e:
            log.warning("[attachments] индекс %s не записан: %s", chat_id, e)


def list_chat(chat_id, limit: int = 20) -> list[str]:
    """Пути вложений чата, новые первыми."""
    root = chat_dir(chat_id)
    if not os.path.isdir(root):
        return []
    found = []
    for dp, _dn, fn in os.walk(root):
        for n in fn:
            if n.startswith(INDEX_NAME):
                continue
            p = os.path.join(dp, n)
            try:
                found.append((os.path.getmtime(p), p))
            except OSError:
                continue
    found.sort(reverse=True)
    return [p for _, p in found[:limit]]


# ── чтение ────────────────────────────────────────────────────────────────

@dataclass
class Attachment:
    name: str
    mime: str
    path: str | None = None        # файл на диске, если есть
    raw: bytes | None = None       # байты, если уже прочитаны
    media_id: str | None = None

    def read(self) -> bytes:
        if self.raw is None and self.path:
            with open(self.path, "rb") as f:
                self.raw = f.read()
        return self.raw or b""


def _guess_mime(name: str, fallback: str = "application/octet-stream") -> str:
    return mimetypes.guess_type(name)[0] or fallback


def _looks_like_path(ref: str) -> bool:
    return "/" in ref or os.sep in ref


def _hint(chat_id) -> str:
    items = list_chat(chat_id, limit=8)
    if not items:
        return " Вложений в этом чате на диске нет."
    return " Вложения этого чата: " + "; ".join(items) + "."


async def _from_obs(chat_id, path: str) -> bool:
    """Докачать файл из OBS по ключу пути. True, если файл теперь на диске."""
    try:
        from agent.core import obs_file_storage as obs
    except Exception:
        return False
    key = obs.build_obs_key(path, owner_chat(path) or chat_id)
    try:
        got = await obs.download_to_local(key, path)
    except Exception as e:
        log.info("[attachments] OBS %s: %s", key, e)
        return False
    return bool(got) and os.path.isfile(path)


async def _by_media_id(chat_id, mid: str) -> tuple[Attachment | None, str | None]:
    raw, meta = None, None
    try:
        from agent.media import media_store
        raw, meta = await media_store.get_media(chat_id, mid)
    except Exception as e:
        log.info("[attachments] media_store %s: %s", mid, e)
    rel = _load_index(chat_id).get(mid)
    path = os.path.join(chat_dir(chat_id), rel) if rel else None
    if path and not _in_chat(path, chat_id):
        path = None
    if raw:
        name = _safe_name((meta or {}).get("name") or (os.path.basename(path) if path else f"{mid}.bin"))
        mime = (meta or {}).get("mime") or _guess_mime(name)
        disk = path if path and os.path.isfile(path) else None
        return Attachment(name=name, mime=mime, path=disk, raw=raw, media_id=mid), None
    if path and (os.path.isfile(path) or await _from_obs(chat_id, path)):
        name = os.path.basename(path)
        return Attachment(name=name, mime=_guess_mime(name), path=path, media_id=mid), None
    return None, f"media_id={mid}: не найден ни в медиа-хранилище, ни на диске."


async def _by_path(chat_id, ref: str) -> tuple[Attachment | None, str | None]:
    real = os.path.realpath(ref)
    if not _in_chat(real, chat_id):
        return None, f"«{ref}» не вложение этого чата."
    if os.path.isfile(real) or await _from_obs(chat_id, real):
        name = os.path.basename(real)
        return Attachment(name=name, mime=_guess_mime(name), path=real), None
    return None, f"«{ref}» не найден (истёк срок хранения и в OBS копии нет)."


def _by_name(chat_id, ref: str) -> tuple[Attachment | None, str | None]:
    name = os.path.basename(ref)
    hits = [p for p in list_chat(chat_id, limit=10_000) if os.path.basename(p) == name]
    if len(hits) == 1:
        return Attachment(name=name, mime=_guess_mime(name), path=hits[0]), None
    if len(hits) > 1:
        return None, (f"Имя «{name}» есть у {len(hits)} вложений этого чата, укажи полный путь: "
                      + "; ".join(hits[:8]) + ".")
    return None, f"Вложение «{name}» в этом чате не найдено."


async def resolve(chat_id, ref) -> tuple[Attachment | None, str | None]:
    """ref — media_id, путь из маркера вложения или имя файла.

    Возвращает (Attachment, None) или (None, текст ошибки для модели с подсказкой).
    """
    ref = str(ref or "").strip()
    if not ref:
        return None, "Пустая ссылка на вложение."
    if chat_id is None:
        return None, "chat_id неизвестен, вложения недоступны."
    if _looks_like_path(ref):
        att, err = await _by_path(chat_id, ref)
    else:
        att, err = None, None
        if re.fullmatch(r"[0-9a-fA-F]{8,32}", ref):
            att, err = await _by_media_id(chat_id, ref)
        if att is None:
            att, err2 = _by_name(chat_id, ref)
            err = err2 if err is None else err
    return (att, None) if att else (None, err + _hint(chat_id))


async def resolve_media_id(chat_id, mid) -> tuple[Attachment | None, str | None]:
    """Явный media_id (параметры media_ids / source_media_ids)."""
    mid = str(mid or "").strip()
    if chat_id is None:
        return None, "chat_id неизвестен, media_id недоступен."
    att, err = await _by_media_id(chat_id, mid)
    return (att, None) if att else (None, err + _hint(chat_id))


async def materialize(chat_id, att: Attachment) -> str:
    """Путь на диске для тулов, которым нужен файл (ffmpeg, вложение письма)."""
    if att.path and os.path.isfile(att.path):
        return att.path
    d = os.path.join(chat_dir(chat_id), "_media")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{_safe_part(att.media_id, 'x')}_{_safe_name(att.name)}")
    with open(path, "wb") as f:
        f.write(att.read())
    if att.media_id:
        link_media_id(chat_id, att.media_id, path)
    att.path = path
    return path


def is_ref_for_chat(chat_id, ref) -> bool:
    """True, если ref похож на вложение (путь в ATTACHMENTS_ROOT или голое имя без пути)."""
    ref = str(ref or "").strip()
    return bool(ref) and (is_attachment_path(ref) or not _looks_like_path(ref))


# ── уборка ────────────────────────────────────────────────────────────────

def sweep(root: str = ATTACHMENTS_ROOT, ttl: int = ATTACHMENTS_TTL_SECONDS) -> int:
    removed, now = 0, time.time()
    if not os.path.isdir(root):
        return 0
    for dp, _dn, fn in os.walk(root, topdown=False):
        for n in fn:
            if n == INDEX_NAME:
                continue
            p = os.path.join(dp, n)
            try:
                if now - os.path.getmtime(p) > ttl:
                    os.unlink(p)
                    removed += 1
            except OSError:
                continue
        if dp != root:
            try:
                left = [x for x in os.listdir(dp) if x != INDEX_NAME]
                if not left:
                    idx = os.path.join(dp, INDEX_NAME)
                    if os.path.exists(idx):
                        os.unlink(idx)
                    os.rmdir(dp)
            except OSError:
                continue
    return removed


async def start_cleaner(interval: int = CLEANER_INTERVAL_SECONDS):
    log.info("[attachments] cleaner: root=%s ttl=%ss", ATTACHMENTS_ROOT, ATTACHMENTS_TTL_SECONDS)
    while True:
        try:
            n = await asyncio.to_thread(sweep)
            if n:
                log.info("[attachments] удалено %d вложений старше %ss", n, ATTACHMENTS_TTL_SECONDS)
        except Exception as e:
            log.error("[attachments] cleaner: %s", e)
        await asyncio.sleep(interval)
