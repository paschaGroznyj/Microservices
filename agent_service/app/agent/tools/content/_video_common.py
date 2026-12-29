"""
tools/content/_video_common.py
------------------------------
Общая часть видео-тулов RouterAPI (routerai.ru): tool_video_heygen.py и
tool_video_veo.py.

RouterAPI отдаёт все видео-бэкенды через один асинхронный эндпоинт:
POST /v1/videos создаёт задачу (id + polling_url), GET /v1/videos/{id}
поллится до готовности, mp4 забирается через GET /v1/videos/{id}/content.

Здесь живёт всё, что от бэкенда не зависит: ключ RouterAPI, разбор
источников кадров и референсов, нормализация параметров по матрице
провайдера, дедуп и создание задачи, поллинг/скачивание в OBS, отчёт для
модели и тул check_video_status (он один на оба модуля: задачи лежат в
media_jobs и не знают, каким тулом созданы).

Источники картинок те же, что у generate_image: URL/data URI, локальный путь,
image_key из generated_images, индекс вложения текущего запроса, media_id из
медиа-хранилища чата. Всё приводится к data URI до отправки в RouterAPI.
"""

import os
import time
import asyncio
import logging

import httpx
from langchain_core.tools import tool

from ...core.agent_provider import get_router_api_config
from ...core.user_secrets import resolve_router_api_key
from ...core import media_jobs, obs_file_storage
from ._image_sources import (
    resolve_path_to_data_uri,
    resolve_image_key_to_data_uri,
    resolve_user_image_to_data_uri,
    resolve_media_id_to_data_uri,
)

log = logging.getLogger(__name__)

GENERATED_ROOT = "/app/generated_files"

# Hard cap on clip duration. API supports up to 15s, but by product decision we
# cap at 10s to keep cost under control (admin's personal funds).
MAX_DURATION_SEC = 10

# Polling parameters for the async video task.
POLL_INTERVAL_SEC = 6
POLL_TIMEOUT_SEC = 1200  # фон досматривает задачу до 20 мин от создания
# Сколько сам тул ждёт готовности. Дальше — task_id и check_video_status.
VIDEO_WAIT_SEC = int(os.getenv("VIDEO_TOOL_WAIT_SEC", "150"))
CHECK_WAIT_MAX_SEC = 90

def _coerce_url_list(val):
    """Normalize image URL list arg (LLM may send JSON string / CSV / single)."""
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val).strip()
    if not s:
        return []
    try:
        import json as _json
        parsed = _json.loads(s)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
        return [str(parsed).strip()]
    except Exception:
        return [p.strip() for p in s.strip("[]").split(",") if p.strip()]


def _coerce_int_list(val):
    """Normalize int-list arg (indexes). Accepts list / JSON / CSV / single."""
    if val is None:
        return []
    if isinstance(val, int):
        return [val]
    if isinstance(val, list):
        out = []
        for x in val:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out
    s = str(val).strip()
    if not s:
        return []
    try:
        import json as _json
        parsed = _json.loads(s)
        return _coerce_int_list(parsed)
    except Exception:
        out = []
        for p in s.strip("[]").split(","):
            p = p.strip()
            if not p:
                continue
            try:
                out.append(int(p))
            except ValueError:
                continue
        return out


async def _resolve_frame(agent, images, chat_id, url=None, path=None,
                         image_key=None, user_image_index=None,
                         media_id=None) -> str | None:
    """One frame image from the first source that is set (priority order:
    url, path, image_key, user_image_index, media_id) -> URL/data URI or None."""
    if url and str(url).strip():
        return str(url).strip()
    if path and str(path).strip():
        return resolve_path_to_data_uri(str(path).strip())
    if image_key and str(image_key).strip():
        return await resolve_image_key_to_data_uri(agent, str(image_key).strip())
    if user_image_index is not None and str(user_image_index).strip() != "":
        try:
            return resolve_user_image_to_data_uri(images, int(user_image_index))
        except (TypeError, ValueError):
            return None
    if media_id and str(media_id).strip():
        return await resolve_media_id_to_data_uri(agent, chat_id, str(media_id).strip())
    return None


def _any_source(*vals) -> bool:
    return any(v is not None and str(v).strip() != "" for v in vals)


_DONE = ("completed", "succeeded", "success", "ready", "done")
_FAILED = ("failed", "error", "canceled", "cancelled")
_bg_tasks: set = set()


async def _poll_once(job: dict, api_key: str) -> tuple[str, dict | str]:
    """('done'|'failed'|'processing'|'error', provider json | error text)."""
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            pr = await client.get(job["poll_url"], headers=headers)
    except httpx.HTTPError as e:
        return "error", f"network failure: {e}"
    if pr.status_code >= 400:
        return "error", f"poll HTTP {pr.status_code}: {pr.text[:300]}"
    last = pr.json()
    st = (last.get("status") or "").lower()
    if st in _DONE:
        return "done", last
    if st in _FAILED:
        return "failed", last
    return "processing", last


async def _download(chat_id, job: dict, last: dict, api_key: str) -> dict:
    """mp4 -> generated_files/media_<uuid>/ (TTL 3 ч) -> сразу OBS. Обновляет job."""
    if not await media_jobs.acquire_lock(chat_id, job["task_id"]):
        return job  # качает кто-то другой (фон / параллельный check)
    try:
        fresh = await media_jobs.get_job(chat_id, job["task_id"]) or job
        if fresh.get("status") == "done" and fresh.get("obs_key"):
            return fresh
        out = last.get("output") if isinstance(last, dict) else None
        direct_url = ((last or {}).get("url") or (last or {}).get("video_url")
                      or (out.get("url") if isinstance(out, dict) else None))
        resp = None
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
            if direct_url:
                try:
                    resp = await client.get(direct_url)
                except httpx.HTTPError:
                    resp = None
            if resp is None or resp.status_code >= 400:
                resp = await client.get(job["content_url"],
                                        headers={"Authorization": f"Bearer {api_key}"})
        if resp.status_code >= 400:
            job.update(status="error",
                       error=f"content download HTTP {resp.status_code}: {resp.text[:200]}")
            await media_jobs.save_job(chat_id, job)
            return job
        fpath = obs_file_storage.paid_media_path(f"video_{job['task_id'][:12]}.mp4")
        with open(fpath, "wb") as f:
            f.write(resp.content)
        obs_key = await obs_file_storage.upload_user_file(fpath, chat_id)
        job.update(status="done", file=fpath, obs_key=obs_key,
                   size_kb=len(resp.content) // 1024, error=None)
        await media_jobs.save_job(chat_id, job)
        return job
    except httpx.HTTPError as e:
        job.update(status="error", error=f"content download failed: {e}")
        await media_jobs.save_job(chat_id, job)
        return job
    finally:
        await media_jobs.release_lock(chat_id, job["task_id"])


async def _step(chat_id, job: dict, api_key: str) -> dict:
    """Один опрос провайдера + скачивание, если готово."""
    st, last = await _poll_once(job, api_key)
    if st == "done":
        return await _download(chat_id, job, last, api_key)
    if st == "failed":
        job.update(status="failed", error=str(last)[:300])
        await media_jobs.save_job(chat_id, job)
        await media_jobs.drop_fingerprint(chat_id, job.get("fp"))
    elif st == "error":
        job["error"] = str(last)[:300]  # сетевой сбой опроса: задача жива, статус не трогаем
    return job


async def _wait_job(chat_id, job: dict, api_key: str, timeout: float) -> dict:
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        job = await _step(chat_id, job, api_key)
        if job.get("status") != "processing" or time.monotonic() >= deadline:
            return job
        await asyncio.sleep(POLL_INTERVAL_SEC)


def _spawn_background(chat_id, job: dict, api_key: str) -> None:
    """Досматривает задачу после выхода из тула, чтобы ролик лёг в OBS сам."""
    async def run():
        try:
            left = POLL_TIMEOUT_SEC - (time.time() - float(job.get("created_at") or time.time()))
            await _wait_job(chat_id, job, api_key, max(left, POLL_INTERVAL_SEC))
        except Exception:
            log.exception("video background poll failed task=%s", job.get("task_id"))
    t = asyncio.create_task(run())
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


async def _job_report(agent, chat_id, job: dict, api_key: str | None) -> str:
    """Текст для модели по состоянию задачи. Готовый файл кладёт в автодоставку."""
    tid = job.get("task_id")
    st = job.get("status")
    if st == "done":
        path = job.get("file")
        if not (path and os.path.isfile(path)) and job.get("obs_key"):
            data, err = await obs_file_storage.get_object_bytes(job["obs_key"], 200 * 1024 * 1024)
            if data:
                path = obs_file_storage.paid_media_path(os.path.basename(path or "video.mp4"))
                with open(path, "wb") as f:
                    f.write(data)
                await media_jobs.update_job(chat_id, tid, file=path)
        if not (path and os.path.isfile(path)):
            return (f"Status: done, but the local file is gone and OBS copy is unavailable "
                    f"(obs_key={job.get('obs_key')}). Try fetch_from_obs later.")
        try:
            pend = getattr(agent, "_pending_generated_files", None)
            if isinstance(pend, list) and path not in pend:
                pend.append(path)
        except Exception:
            pass
        return (f"Status: done. Saved to {path} ({os.path.getsize(path) // 1024} KB), "
                f"obs_key={job.get('obs_key')}. Send it with send_file_to_user; "
                f"if the local file expires later, use fetch_from_obs with this obs_key.")
    if st == "failed":
        return f"Status: failed at provider: {job.get('error')}. Nothing to download."
    if st == "error":
        return (f"Status: ready at provider but download failed: {job.get('error')}. "
                f"Call check_video_status(task_id='{tid}') to retry the download "
                f"(no new charge).")
    hint = f" Last poll error: {job['error']}." if job.get("error") else ""
    return (f"Status: still processing.{hint} The task keeps running and is paid for. "
            f"Do NOT call {job.get('tool') or 'the video tool'} again. Call check_video_status(task_id='{tid}') "
            f"in a minute or two to get the file.")




# ── Шаги генерации, общие для heygen и veo ─────────────────────────────────

async def router_auth(agent) -> tuple[str | None, str, str | None]:
    """(api_key, base_url, error). Ключ личный (user_secrets), у админа — env."""
    cfg = get_router_api_config()
    api_key, key_err = await resolve_router_api_key(agent)
    if key_err:
        return None, "", key_err
    if not api_key:
        return None, "", ("RouterAPI key is not configured (ROUTER_API_KEY). "
                          "Ask the admin to set it in env.")
    return api_key, (cfg.get("base_url") or "").rstrip("/"), None


def pick_provider(name, providers: dict, aliases: dict, default: str):
    """Имя от модели -> (key, entry) по матрице модуля; (key, None) если не найдено."""
    key = (name or default).strip().lower()
    key = aliases.get(key, key)
    return key, providers.get(key)


def clamp_params(prov: dict, aspect_ratio, resolution, duration):
    """aspect/resolution/duration -> допустимые для бэкенда значения.

    Неподдерживаемое значение -> дефолт бэкенда; длительность режется до
    MAX_DURATION_SEC и прижимается к ближайшей разрешённой. Если у бэкенда нет
    ручки длительности (avatar), dur = None.
    """
    ar = aspect_ratio if aspect_ratio in prov["aspect"] else prov["default_aspect"]
    res = resolution if resolution in prov["resolution"] else prov["default_resolution"]
    dur = None
    if prov["duration"]:
        if duration is None:
            dur = prov["default_duration"]
        else:
            try:
                dur = int(duration)
            except (TypeError, ValueError):
                dur = prov["default_duration"]
            if dur > MAX_DURATION_SEC:
                dur = MAX_DURATION_SEC
            if dur not in prov["duration"]:
                dur = min(prov["duration"], key=lambda d: (abs(d - dur), d))
    return ar, res, dur


async def resolve_references(agent, images, chat_id, urls=None, keys=None,
                             indexes=None, media_ids=None) -> list[str]:
    """Все источники референсов склеиваются в один список URL/data URI."""
    out: list[str] = list(_coerce_url_list(urls))
    for k in _coerce_url_list(keys):
        uri = await resolve_image_key_to_data_uri(agent, k)
        if uri:
            out.append(uri)
    for idx in _coerce_int_list(indexes):
        uri = resolve_user_image_to_data_uri(images, idx)
        if uri:
            out.append(uri)
    for mid in _coerce_url_list(media_ids):
        uri = await resolve_media_id_to_data_uri(agent, chat_id, mid)
        if uri:
            out.append(uri)
    return out


def limit_references(prov: dict, uris: list[str], notes: list[str]) -> list[str]:
    """Срез референсов по возможностям модели, с пометкой в notes."""
    if not uris:
        return uris
    if not prov["refs"]:
        notes.append(f"{len(uris)} reference image(s) dropped: "
                     f"{prov['model']} does not accept references")
        return []
    if prov["max_refs"] and len(uris) > prov["max_refs"]:
        notes.append(f"references cut from {len(uris)} to "
                     f"{prov['max_refs']} (model limit)")
        return uris[:prov["max_refs"]]
    return uris


def frame_images(first_uri: str | None, last_uri: str | None) -> list[dict]:
    frames = []
    for ftype, uri in (("first_frame", first_uri), ("last_frame", last_uri)):
        if uri:
            frames.append({"type": "image_url", "image_url": {"url": uri},
                           "frame_type": ftype})
    return frames


def image_refs(uris: list[str]) -> list[dict]:
    return [{"type": "image_url", "image_url": {"url": u}} for u in uris]


async def resolve_av_references(agent, images, chat_id, urls=None, keys=None,
                                indexes=None, media_ids=None, paths=None
                                ) -> tuple[list[str], list[str]]:
    """Референсы картинка/видео/аудио -> (URL/data URI, предупреждения).

    Резолверы те же, что у generate_omni_video (media_id из хранилища чата,
    файлы workspace, /app/generated_files, вложения), только с аудио.
    URL передаются как есть, тип определяется по расширению.
    """
    from . import tool_generate_omni as og
    kinds = og.REF_KINDS_AV
    out: list[str] = list(_coerce_url_list(urls))
    warns: list[str] = []
    for k in _coerce_url_list(keys):
        uri = await resolve_image_key_to_data_uri(agent, k)
        if uri:
            out.append(uri)
        else:
            warns.append(f"image_key {k} not resolved")
    for idx in _coerce_int_list(indexes):
        uri = resolve_user_image_to_data_uri(images, idx)
        if uri:
            out.append(uri)
        else:
            warns.append(f"user_image[{idx}] not resolved")
    for mid in _coerce_url_list(media_ids):
        uri, w = await og._resolve_media_ref(chat_id, mid, kinds)
        out.append(uri) if uri else warns.append(w)
    for ref in _coerce_url_list(paths):
        uri, w = await og._resolve_path_ref(chat_id, ref, kinds)
        out.append(uri) if uri else warns.append(w)
    return out, warns


def av_refs(uris: list[str]) -> list[dict]:
    """input_references с типом по содержимому: image_url / video_url / audio_url."""
    from .tool_generate_omni import _media_kind
    items = []
    for u in uris:
        kind = _media_kind(u)
        items.append({"type": f"{kind}_url", f"{kind}_url": {"url": u}})
    return items


def summarize(label: str, model: str, dur, ar: str, res: str,
              first_uri=None, last_uri=None) -> str:
    frames_info = ""
    if first_uri or last_uri:
        parts = [n for n, u in (("first", first_uri), ("last", last_uri)) if u]
        frames_info = f" Frames: {'+'.join(parts)}."
    return f"{label} ({model}): {dur}s, {ar}, {res}.{frames_info}"


async def submit_video(agent, chat_id, tool_name: str, data: dict, *,
                       label: str, summary: str, notes: list[str], prompt: str,
                       api_key: str, base_url: str) -> str:
    """Дедуп -> POST /videos -> запись в media_jobs -> короткое ожидание -> отчёт."""
    notes_info = f" Notes: {'; '.join(notes)}." if notes else ""

    # -- dedup: те же параметры в этом чате -> та же (уже оплаченная) задача
    fp = media_jobs.fingerprint(data)
    prev = await media_jobs.find_by_fingerprint(chat_id, fp)
    if prev:
        log.info("%s: dedup hit chat=%s task=%s", tool_name, chat_id, prev.get("task_id"))
        return ("Same video request already exists in this chat, NOT charged again. "
                + await _job_report(agent, chat_id, prev, api_key))

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
            r = await client.post(f"{base_url}/videos", headers=headers, json=data)
    except httpx.HTTPError as e:
        return f"{tool_name} error: network failure: {e}"
    if r.status_code >= 400:
        return (f"{tool_name} error: create task failed "
                f"HTTP {r.status_code}: {r.text[:300]}")
    task = r.json()
    task_id = task.get("id")
    if not task_id:
        return f"{tool_name} error: no task id in response: {str(task)[:300]}"

    job = {
        "task_id": str(task_id),
        "poll_url": task.get("polling_url") or f"{base_url}/videos/{task_id}",
        "content_url": f"{base_url}/videos/{task_id}/content",
        "status": "processing",
        "provider": label, "model": data.get("model"), "summary": summary,
        "tool": tool_name,
        "prompt": prompt.strip()[:200],
        "fp": fp,
        "created_at": time.time(),
    }
    await media_jobs.save_job(chat_id, job, fp=fp)

    # -- ждём недолго; дальше задача досматривается фоном, а агент берёт
    #    результат через check_video_status (без нового списания)
    job = await _wait_job(chat_id, job, api_key, VIDEO_WAIT_SEC)
    if job.get("status") == "processing":
        _spawn_background(chat_id, job, api_key)
    return f"Video task {task_id} ({summary}).{notes_info} " + await _job_report(
        agent, chat_id, job, api_key)


def make_check_video_status_tool(agent):
    """Factory: check_video_status — статус/результат уже созданной видео-задачи (heygen или veo)."""

    @tool
    async def check_video_status(task_id: str, wait_sec: int = 30) -> str:
        """Get the status or the finished mp4 of a video task created earlier by generate_heygen_video or generate_veo_video.

        FREE: it only polls the provider and downloads the result, it never
        starts a new (paid) generation. Use it whenever a video tool returned
        "still processing" or the download failed.

        Args:
            task_id: the task id from the video tool report.
            wait_sec: how long to wait for completion in this call, 0..90 s
                (default 30). If still not ready, call again later.

        Returns the local mp4 path + obs_key when done, otherwise the status.
        """
        chat_id = agent._ctx_get("chat_id", getattr(agent, "current_chat_id", None))
        tid = (task_id or "").strip()
        if not tid:
            return "check_video_status error: task_id is empty."
        job = await media_jobs.get_job(chat_id, tid)
        if job is None:
            return (f"check_video_status error: task {tid} not found in this chat "
                    f"(unknown id or older than 24 h). If the video was delivered, "
                    f"try fetch_from_obs.")
        if job.get("status") in ("done", "failed"):
            return await _job_report(agent, chat_id, job, None)
        api_key, key_err = await resolve_router_api_key(agent)
        if key_err:
            return f"check_video_status error: {key_err}"
        if job.get("status") == "error":
            job["status"] = "processing"  # провайдер уже готов — повторяем только скачивание
        try:
            w = max(0, min(int(wait_sec), CHECK_WAIT_MAX_SEC))
        except (TypeError, ValueError):
            w = 30
        job = await _wait_job(chat_id, job, api_key, w)
        return f"Video task {tid} ({job.get('summary', '')}). " + await _job_report(
            agent, chat_id, job, api_key)

    return check_video_status
