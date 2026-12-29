"""
tools/content/tool_video_veo.py
-------------------------------
generate_veo_video: видео Google Veo 3.1 через RouterAPI (платно, личный ключ).

Модели:
  fast -> google/veo-3.1-fast: 720p|1080p|4K, до 3 референсов.
  lite -> google/veo-3.1-lite: меньше половины цены fast за секунду,
          без 4K и без референсов (RouterAPI /models:
          supports_reference_images=false).
Обе: 16:9|9:16, 4|6|8 с, первый и последний кадр, звуковая дорожка.

Создание задачи, поллинг, OBS и check_video_status — в _video_common.py.
Тул пока выключен: в core/settings.py он закомментирован в media_gen.
"""

from langchain_core.tools import tool

from . import _video_common as vc

MODELS = {
    "fast": {
        "model": "google/veo-3.1-fast",
        "aspect": {"16:9", "9:16"},
        "resolution": {"720p", "1080p", "4K"},
        "duration": {4, 6, 8},
        "default_aspect": "16:9",
        "default_resolution": "720p",
        "default_duration": 8,
        "audio": True,  # veo generates an audio track by default
        "refs": True,
        "max_refs": 3,
    },
    "lite": {
        "model": "google/veo-3.1-lite",
        "aspect": {"16:9", "9:16"},
        "resolution": {"720p", "1080p"},
        "duration": {4, 6, 8},
        "default_aspect": "16:9",
        "default_resolution": "720p",
        "default_duration": 8,
        "audio": True,
        "refs": False,
        "max_refs": 0,
    },
}
DEFAULT_MODEL = "fast"
# Spellings the LLM tends to use for the same model.
MODEL_ALIASES = {
    "google": "fast",
    "veo": "fast",
    "veo-3.1-fast": "fast",
    "google/veo-3.1-fast": "fast",
    "google-lite": "lite",
    "google_lite": "lite",
    "veo-lite": "lite",
    "veo-3.1-lite": "lite",
    "google/veo-3.1-lite": "lite",
}

TOOL = "generate_veo_video"


def make_generate_veo_video_tool(agent, images: list[dict] | None = None):
    """Factory: builds the generate_veo_video langchain tool.

    images: the user-attached images of the current request (same list passed to
    analyze_image / generate_image): [{filename, mime_type, b64}].
    """

    @tool
    async def generate_veo_video(
        prompt: str,
        model: str = "fast",
        aspect_ratio: str | None = None,
        duration: int | None = None,
        resolution: str | None = None,
        first_frame_image_url: str | None = None,
        first_frame_path: str | None = None,
        first_frame_image_key: str | None = None,
        first_frame_user_image_index: int | None = None,
        first_frame_media_id: str | None = None,
        last_frame_image_url: str | None = None,
        last_frame_path: str | None = None,
        last_frame_image_key: str | None = None,
        last_frame_user_image_index: int | None = None,
        last_frame_media_id: str | None = None,
        reference_image_urls: list[str] | None = None,
        reference_image_keys: list[str] | None = None,
        reference_user_image_indexes: list[int] | None = None,
        reference_media_ids: list[str] | None = None,
        generate_audio: bool | None = None,
        seed: int | None = None,
    ) -> str:
        """Generate a short Google Veo 3.1 video from a text prompt via RouterAPI (paid, billed to the user's own RouterAPI key).

        Asynchronous: creates a generation task, waits a few minutes and saves the
        resulting mp4 for delivery to the user. Use short, cinematic prompts.
        If the result says "still processing", the task is already PAID: never
        call generate_veo_video again for it, call check_video_status(task_id).
        Repeating the exact same request in the same chat returns the existing
        task instead of creating a new one.

        Args:
            prompt: Text description of the scene to animate (required).
            model: One of:
                "fast" (default) -> google/veo-3.1-fast; resolution
                    720p|1080p|4K, up to 3 reference images.
                "lite" -> google/veo-3.1-lite; less than half the price,
                    resolution 720p|1080p only (no 4K), NO reference images.
                    Prefer it for drafts and cheap iterations.
                Both: aspect 16:9|9:16, duration 4|6|8, first AND last frame,
                audio track on by default.
            aspect_ratio: 16:9 or 9:16. Other values snap to 16:9.
            duration: 4, 6 or 8 seconds (default 8). Other values snap to the
                nearest allowed one.
            resolution: fast 720p|1080p|4K, lite 720p|1080p (default 720p).

            First frame (image-to-video). Provide AT MOST ONE of these; they are
            tried in this priority order:
              first_frame_image_url: a public image URL or a data URI.
              first_frame_path: a local path OR file name inside the allowed
                root (/app/generated_files).
              first_frame_image_key: an image_key of a previously GENERATED
                image (generated_images table).
              first_frame_user_image_index: index of an image the USER attached
                in the current request (0 = first).
              first_frame_media_id: a media_id from the per-chat MEDIA STORAGE
                (cache of recent images in this chat).

            Last frame: the clip ends on this image, the model interpolates
            between first and last frame. Same five sources and the same
            priority as first_frame_*:
              last_frame_image_url, last_frame_path, last_frame_image_key,
              last_frame_user_image_index, last_frame_media_id.
            Give a first frame too and use duration=8 for interpolation.

            References (character / style / object). Each list is resolved and
            all resolved images are sent together (fast: max 3, extra ones are
            dropped; lite: not supported, dropped with a note):
              reference_image_urls: list of image URLs or data URIs.
              reference_image_keys: list of generated_images image_keys.
              reference_user_image_indexes: indexes of user-attached images.
              reference_media_ids: list of media_ids from MEDIA STORAGE.

            generate_audio: Whether to also generate an audio track (default on).
            seed: Optional integer for deterministic generation.

        Returns a human-readable status with the local mp4 path on success, or a
        clear error message on failure.
        """
        api_key, base_url, err = await vc.router_auth(agent)
        if err:
            return f"{TOOL} error: {err}"
        key, prov = vc.pick_provider(model, MODELS, MODEL_ALIASES, DEFAULT_MODEL)
        if prov is None:
            return (f"{TOOL} error: unknown model {model!r}. "
                    f"Choose one of: {', '.join(MODELS)}.")
        if not (prompt or "").strip():
            return f"{TOOL} error: prompt is empty."

        chat_id = agent._ctx_get("chat_id", getattr(agent, "current_chat_id", None))
        model_id = prov["model"]
        ar, res, dur = vc.clamp_params(prov, aspect_ratio, resolution, duration)
        notes: list[str] = []

        first_frame_uri = await vc._resolve_frame(
            agent, images, chat_id, first_frame_image_url, first_frame_path,
            first_frame_image_key, first_frame_user_image_index,
            first_frame_media_id)
        last_frame_uri = None
        if vc._any_source(last_frame_image_url, last_frame_path,
                          last_frame_image_key, last_frame_user_image_index,
                          last_frame_media_id):
            last_frame_uri = await vc._resolve_frame(
                agent, images, chat_id, last_frame_image_url, last_frame_path,
                last_frame_image_key, last_frame_user_image_index,
                last_frame_media_id)
            if not last_frame_uri:
                notes.append("last frame source could not be resolved, "
                             "sent without it")

        reference_uris = await vc.resolve_references(
            agent, images, chat_id, reference_image_urls, reference_image_keys,
            reference_user_image_indexes, reference_media_ids)
        reference_uris = vc.limit_references(prov, reference_uris, notes)

        data = {
            "model": model_id,
            "prompt": prompt.strip(),
            "aspect_ratio": ar,
            "resolution": res,
            "duration": dur,
            "generate_audio": prov["audio"] if generate_audio is None else bool(generate_audio),
        }
        if seed is not None:
            try:
                data["seed"] = int(seed)
            except (TypeError, ValueError):
                pass
        frames = vc.frame_images(first_frame_uri, last_frame_uri)
        if frames:
            data["frame_images"] = frames
        if reference_uris:
            data["input_references"] = vc.image_refs(reference_uris)

        label = f"veo-{key}"
        summary = vc.summarize(label, model_id, dur, ar, res, first_frame_uri, last_frame_uri)
        return await vc.submit_video(
            agent, chat_id, TOOL, data, label=label, summary=summary, notes=notes,
            prompt=prompt, api_key=api_key, base_url=base_url)

    return generate_veo_video
