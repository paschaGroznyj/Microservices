"""
tools/content/tool_video_heygen.py
----------------------------------
generate_heygen_video: видео HeyGen через RouterAPI (платно, личный ключ).

Два режима:
  video  -> heygen/heygen-video-1: текст (+ первый кадр, референсы) в ролик
            со звуком (диалог, фон, эффекты генерируются вместе с видео).
            Референсы: картинки (персонаж/стиль/объект), видео (исходный
            ролик) и аудио (звуковая дорожка), как у generate_omni_video.
            Самый дешёвый вариант; с референсами секунда дороже.
  avatar -> heygen/avatar-iv: говорящая голова по одному фото лица; речь из
            TTS (avatar_voice_id) или lip-sync к готовому аудио.

Создание задачи, поллинг, OBS и check_video_status — в _video_common.py.
"""

import os

from langchain_core.tools import tool

from . import _video_common as vc

# Each entry: model id + allowed aspect ratios / resolutions / durations +
# the fallback value used when the caller passes something unsupported.
PROVIDERS = {
    "video": {
        "model": "heygen/heygen-video-1",
        "aspect": {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"},
        # API: 480p|768p|1080p|2K, 5..30 s. Режем по цене (личный ключ).
        "resolution": {"480p", "768p"},
        "duration": {5, 6, 7, 8, 9, 10},  # 11..30 excluded (cost cap 10s)
        "default_aspect": "16:9",
        "default_resolution": "480p",
        "default_duration": 5,
        "refs": True,
        "max_refs": None,
    },
    # Talking-head avatar: animates ONE face image to speak. Either synthesizes
    # speech from `prompt` using a catalog voice_id, OR lip-syncs to a provided
    # audio track (audio_url / local audio path). Duration is driven by the
    # speech length, not a `duration` knob — so we don't send duration here.
    "avatar": {
        "model": "heygen/avatar-iv",
        "aspect": {"16:9", "9:16", "1:1", "4:3", "3:4"},
        "resolution": {"720p", "1080p"},
        "duration": set(),  # not applicable — length follows the speech
        "default_aspect": "16:9",
        "default_resolution": "720p",
        "default_duration": None,
        "refs": True,
        "max_refs": 1,
    },
}
DEFAULT_MODE = "video"
# Spellings the LLM tends to use for the same mode.
MODE_ALIASES = {
    "heygen": "video",
    "heygen-video-1": "video",
    "heygen/heygen-video-1": "video",
    "avatar-iv": "avatar",
    "heygen/avatar-iv": "avatar",
    "talking-head": "avatar",
}
# Multilingual HeyGen catalog voice used when the caller doesn't pick one
# (works for Russian). Override per call via avatar_voice_id.
DEFAULT_AVATAR_VOICE_ID = "80441555167a467e967ab9487d844a30"

TOOL = "generate_heygen_video"


# Local audio file (produced by generate_audio / generate_music) -> data URI.
# Whitelisted roots only; used to feed an avatar lip-sync track without a public
# URL. Mirrors the image path resolver but for audio mime types.
_AUDIO_ROOTS = ("/app/generated_files",)
_AUDIO_MIME = {
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/ogg", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".flac": "audio/flac",
}


def _in_audio_roots(path: str) -> bool:
    real = os.path.realpath(path)
    return any(real.startswith(os.path.realpath(r) + os.sep) for r in _AUDIO_ROOTS)


def _resolve_audio_to_data_uri(path_or_name: str) -> str | None:
    """Local audio path / file name (whitelisted roots) -> data URI, or None."""
    import base64 as _b64
    p = (path_or_name or "").strip()
    if not p:
        return None
    candidate = None
    if os.path.isabs(p):
        if _in_audio_roots(p) and os.path.isfile(p):
            candidate = p
    else:
        for root in _AUDIO_ROOTS:
            for dirpath, _dirs, files in os.walk(root):
                if os.path.basename(p) in files:
                    candidate = os.path.join(dirpath, os.path.basename(p))
                    break
            if candidate:
                break
    if not candidate or not os.path.isfile(candidate) or not _in_audio_roots(candidate):
        return None
    ext = os.path.splitext(candidate)[1].lower()
    mime = _AUDIO_MIME.get(ext, "audio/mpeg")
    try:
        with open(candidate, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    if not raw:
        return None
    return f"data:{mime};base64,{_b64.b64encode(raw).decode('ascii')}"


def make_generate_heygen_video_tool(agent, images: list[dict] | None = None):
    """Factory: builds the generate_heygen_video langchain tool.

    images: the user-attached images of the current request (same list passed to
    analyze_image / generate_image): [{filename, mime_type, b64}]. Used so the
    tool can reference an image the user just uploaded by its index.
    """

    @tool
    async def generate_heygen_video(
        prompt: str,
        mode: str = "video",
        aspect_ratio: str | None = None,
        duration: int | None = None,
        resolution: str | None = None,
        first_frame_image_url: str | None = None,
        first_frame_path: str | None = None,
        first_frame_image_key: str | None = None,
        first_frame_user_image_index: int | None = None,
        first_frame_media_id: str | None = None,
        reference_image_urls: list[str] | None = None,
        reference_image_keys: list[str] | None = None,
        reference_user_image_indexes: list[int] | None = None,
        reference_media_ids: list[str] | None = None,
        reference_paths: list[str] | None = None,
        seed: int | None = None,
        avatar_voice_id: str | None = None,
        avatar_audio_url: str | None = None,
        avatar_audio_path: str | None = None,
    ) -> str:
        """Generate a short HeyGen video from a text prompt via RouterAPI (paid, billed to the user's own RouterAPI key).

        Asynchronous: creates a generation task, waits a few minutes and saves the
        resulting mp4 for delivery to the user. Use short, cinematic prompts.
        If the result says "still processing", the task is already PAID: never
        call generate_heygen_video again for it, call check_video_status(task_id).
        Repeating the exact same request in the same chat returns the existing
        task instead of creating a new one.

        Args:
            prompt: Text description of the scene to animate (required). In
                avatar mode with TTS it is the text the avatar speaks.
            mode: One of:
                "video" (default, cheapest) -> heygen/heygen-video-1;
                    aspect 21:9|16:9|4:3|1:1|3:4|9:16, resolution 480p|768p,
                    duration 5..10. Sound (dialogue, ambience, SFX) is generated
                    together with the video. Supports a first frame and
                    references: images (character/style/object), video clips
                    (source footage) and audio tracks (soundtrack); the prompt
                    may refer to them directly. Reference-based generation is
                    billed higher per second.
                "avatar" -> heygen/avatar-iv; a TALKING-HEAD avatar that animates
                    ONE face photo to speak. aspect 16:9|9:16|1:1|4:3|3:4,
                    resolution 720p|1080p. Length follows the speech (no duration
                    knob). REQUIRES a face image as the first frame (use any
                    first_frame_* source — a clear JPEG with one visible face).
                    Speech comes from EITHER avatar_voice_id (TTS reads `prompt`)
                    OR an audio track (avatar_audio_url / avatar_audio_path) that
                    the avatar lip-syncs to. For lip-sync, `prompt` becomes a
                    stage direction (e.g. "friendly, smiling, gestures").
            aspect_ratio: Aspect ratio, see `mode`. Unsupported values snap to the
                mode default. If omitted, the default (16:9) is used.
            duration: Clip length in seconds, video mode only (5..10). Values above
                10 are capped. If omitted, 5 s.
            resolution: Output resolution, see `mode`. If omitted, the mode
                default is used (video 480p, avatar 720p).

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

            References. All lists are resolved and sent together. Video mode
            accepts images, video and audio; avatar mode takes images only and
            uses the first one as the face if no first frame is given:
              reference_image_urls: list of URLs or data URIs. Type is taken
                from the data URI MIME or the URL extension (.mp4/.webm/.mov ->
                video, .mp3/.wav/.ogg/.m4a -> audio, otherwise image).
              reference_image_keys: list of generated_images image_keys.
              reference_user_image_indexes: indexes of user-attached images.
              reference_media_ids: list of media_ids from MEDIA STORAGE (video
                mode: image, video or audio files the user sent in this chat).
              reference_paths (video mode): image/video/audio files. A factory
                workspace path /tmp/exec/workspaces/<id>/<file> (read directly,
                no download needed), a path or bare name in /app/generated_files
                (e.g. a clip from generate_heygen_video or a track from
                generate_audio / generate_music), or this chat's attachment.
              Up to 20 MB per file.

            seed: Optional integer for deterministic generation (video mode).

            Avatar-only (mode="avatar"):
              avatar_voice_id: catalog voice id for TTS. The avatar reads
                `prompt` aloud in this voice. For Russian use a multilingual
                voice. Mutually exclusive with the audio lip-sync args.
              avatar_audio_url: public URL of an audio track to lip-sync to.
              avatar_audio_path: local path/name of an audio file (e.g. one
                produced by generate_audio or generate_music, in
                /app/generated_files) to lip-sync to. Resolved to a
                data URI automatically. Use this to chain voice/music -> avatar.
              Provide EITHER avatar_voice_id OR one of the audio args.

        Returns a human-readable status with the local mp4 path on success, or a
        clear error message on failure.
        """
        api_key, base_url, err = await vc.router_auth(agent)
        if err:
            return f"{TOOL} error: {err}"
        key, prov = vc.pick_provider(mode, PROVIDERS, MODE_ALIASES, DEFAULT_MODE)
        if prov is None:
            return (f"{TOOL} error: unknown mode {mode!r}. "
                    f"Choose one of: {', '.join(PROVIDERS)}.")
        if not (prompt or "").strip():
            return f"{TOOL} error: prompt is empty."

        chat_id = agent._ctx_get("chat_id", getattr(agent, "current_chat_id", None))
        model = prov["model"]
        ar, res, dur = vc.clamp_params(prov, aspect_ratio, resolution, duration)
        notes: list[str] = []

        first_frame_uri = await vc._resolve_frame(
            agent, images, chat_id, first_frame_image_url, first_frame_path,
            first_frame_image_key, first_frame_user_image_index,
            first_frame_media_id)
        if key == "avatar":
            reference_uris = await vc.resolve_references(
                agent, images, chat_id, reference_image_urls, reference_image_keys,
                reference_user_image_indexes, reference_media_ids)
            if reference_paths:
                notes.append("reference_paths ignored: avatar mode takes a face image only")
        else:
            reference_uris, warns = await vc.resolve_av_references(
                agent, images, chat_id, reference_image_urls, reference_image_keys,
                reference_user_image_indexes, reference_media_ids, reference_paths)
            notes.extend(warns)

        data = {
            "model": model,
            "prompt": prompt.strip(),
            "aspect_ratio": ar,
            "resolution": res,
        }
        if dur is not None:
            data["duration"] = dur

        if key == "avatar":
            # Talking-head: the face image MUST go into input_references (not
            # frame_images). Prefer an explicit first_frame_* source; fall back
            # to the first reference image if that's where the caller put it.
            face_uri = first_frame_uri or (reference_uris[0] if reference_uris else None)
            if not face_uri:
                return (f"{TOOL} error: avatar needs a face image. Pass a "
                        "clear JPEG with one visible face via any first_frame_* "
                        "source (path / image_key / user_image_index / media_id).")
            refs = [{"type": "image_url", "image_url": {"url": face_uri}}]

            # Speech source: EITHER a lip-sync audio track OR a catalog voice_id.
            audio_uri = None
            if avatar_audio_url and str(avatar_audio_url).strip():
                audio_uri = str(avatar_audio_url).strip()
            elif avatar_audio_path and str(avatar_audio_path).strip():
                audio_uri = _resolve_audio_to_data_uri(str(avatar_audio_path).strip())
            if audio_uri:
                refs.append({"type": "audio_url", "audio_url": {"url": audio_uri}})
            data["input_references"] = refs

            if not audio_uri:
                # No audio -> TTS reads `prompt` with a catalog voice. Default to
                # a multilingual voice when the caller didn't pick one.
                vid = (avatar_voice_id or "").strip() or DEFAULT_AVATAR_VOICE_ID
                data["provider"] = {"options": {"heygen": {"voice_id": vid}}}
        else:
            if seed is not None:
                try:
                    data["seed"] = int(seed)
                except (TypeError, ValueError):
                    pass
            frames = vc.frame_images(first_frame_uri, None)
            if frames:
                data["frame_images"] = frames
            reference_uris = vc.limit_references(prov, reference_uris, notes)
            if reference_uris:
                data["input_references"] = vc.av_refs(reference_uris)

        label = f"heygen-{key}"
        summary = vc.summarize(label, model, dur, ar, res, first_frame_uri)
        return await vc.submit_video(
            agent, chat_id, TOOL, data, label=label, summary=summary, notes=notes,
            prompt=prompt, api_key=api_key, base_url=base_url)

    return generate_heygen_video
