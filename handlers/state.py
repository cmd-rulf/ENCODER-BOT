"""
Shared UI state, awaiting-input prompt tracking, and interactive encoding menu renderer.
"""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Dict, Optional

from pyrogram.enums import ChatType
from pyrogram.types import ForceReply, Message

from database import db
from keyboards.encoding import (
    advanced_encoding_keyboard,
    audio_menu_keyboard,
    audio_rearrange_keyboard,
    encoding_main_keyboard,
    metadata_menu_keyboard,
    presets_keyboard,
    subtitle_menu_keyboard,
    thumbnail_menu_keyboard,
    watermark_menu_keyboard,
)
from services.cleanup import cleanup_job_workspace
from services.ffmpeg import (
    AV1_CODECS,
    DEFAULT_AV1_CRF,
    DEFAULT_AV1_PRESET,
    default_encoding_settings,
    estimate_output_size_bytes,
    normalize_aspect_ratio,
    normalize_reframe,
    normalize_video_codec,
    resolve_output_filename,
    resolve_svtav1_preset,
)
from services.ffprobe import MediaInfo
from services.queue import queue_manager
from utils.formatting import escape_html, format_bytes, format_duration
from utils.limits import EffectiveLimits, get_effective_limits


# In-memory store for active interactive media sessions (keyed by job_id)
# Stores {"media": MediaInfo, "local_path": str, "source_message": Message | None, "group_doc": dict | None}
CONFIGURING_SESSIONS: Dict[str, Dict[str, Any]] = {}
INSPECT_CANCEL_EVENTS: Dict[str, asyncio.Event] = {}
INSPECT_CANCEL_META: Dict[str, Dict[str, Any]] = {}
_MAX_CONFIGURING_SESSIONS = 200
_MAX_INSPECT_CANCEL_EVENTS = 200


def register_inspect_cancel(job_id: str, user_id: int, file_name: str, cancel_event: asyncio.Event) -> None:
    while len(INSPECT_CANCEL_EVENTS) >= _MAX_INSPECT_CANCEL_EVENTS:
        oldest_evt = next(iter(INSPECT_CANCEL_EVENTS))
        INSPECT_CANCEL_EVENTS.pop(oldest_evt, None)
        INSPECT_CANCEL_META.pop(oldest_evt, None)
    INSPECT_CANCEL_EVENTS[job_id] = cancel_event
    INSPECT_CANCEL_META[job_id] = {"user_id": user_id, "file_name": file_name}


def clear_inspect_cancel(job_id: str) -> None:
    INSPECT_CANCEL_EVENTS.pop(job_id, None)
    INSPECT_CANCEL_META.pop(job_id, None)


def get_configuring_session(job_id: str) -> Optional[Dict[str, Any]]:
    return CONFIGURING_SESSIONS.get(job_id)


def set_configuring_session(job_id: str, payload: Dict[str, Any]) -> None:
    if len(CONFIGURING_SESSIONS) >= _MAX_CONFIGURING_SESSIONS and job_id not in CONFIGURING_SESSIONS:
        evict_expired_configuring_sessions(max_age_seconds=1200)
        while len(CONFIGURING_SESSIONS) >= _MAX_CONFIGURING_SESSIONS:
            oldest_jid = next(iter(CONFIGURING_SESSIONS))
            CONFIGURING_SESSIONS.pop(oldest_jid, None)
            clear_inspect_cancel(oldest_jid)
            cleanup_job_workspace(oldest_jid)
    data = dict(payload)
    data.setdefault("created_at_mono", time.monotonic())
    CONFIGURING_SESSIONS[job_id] = data


def evict_expired_configuring_sessions(max_age_seconds: int = 1200) -> int:
    now = time.monotonic()
    expired = [
        jid
        for jid, data in list(CONFIGURING_SESSIONS.items())
        if (now - float(data.get("created_at_mono", now))) >= max_age_seconds
    ]
    for jid in expired:
        CONFIGURING_SESSIONS.pop(jid, None)
        clear_inspect_cancel(jid)
        cleanup_job_workspace(jid)
    while len(INSPECT_CANCEL_EVENTS) > _MAX_INSPECT_CANCEL_EVENTS:
        oldest_evt = next(iter(INSPECT_CANCEL_EVENTS))
        clear_inspect_cancel(oldest_evt)
    return len(expired)


def pop_configuring_session(job_id: str) -> Optional[Dict[str, Any]]:
    clear_inspect_cancel(job_id)
    return CONFIGURING_SESSIONS.pop(job_id, None)


def _prompt_session_key(user_id: int, chat_id: int) -> str:
    return f"prompt:{chat_id}:{user_id}"


async def set_awaiting_input(user_id: int, chat_id: int, payload: Dict[str, Any], ttl: int = 600) -> None:
    await db.set_session(_prompt_session_key(user_id, chat_id), payload, ttl_seconds=ttl)


async def get_awaiting_input(user_id: int, chat_id: int) -> Optional[Dict[str, Any]]:
    return await db.get_session(_prompt_session_key(user_id, chat_id))


async def clear_awaiting_input(user_id: int, chat_id: int) -> None:
    await db.delete_session(_prompt_session_key(user_id, chat_id))


def prompt_reply_markup(message_or_chat: Any) -> Optional[ForceReply]:
    """Uses ForceReply(selective=True) in groups so BotFather Group Privacy still delivers replies."""
    chat = getattr(message_or_chat, "chat", message_or_chat)
    if getattr(chat, "type", None) in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return ForceReply(selective=True)
    return None


def clamp_settings_to_limits(enc_settings: Dict[str, Any], limits: EffectiveLimits) -> Dict[str, Any]:
    """Ensures personal defaults cannot bypass updated admin tier or group limits."""
    enc_settings["video_codec"] = normalize_video_codec(enc_settings.get("video_codec"))
    if limits.allowed_codecs and enc_settings["video_codec"] not in limits.allowed_codecs:
        enc_settings["video_codec"] = limits.allowed_codecs[0]
    if limits.allowed_formats and enc_settings.get("output_format") not in limits.allowed_formats:
        enc_settings["output_format"] = limits.allowed_formats[0]
    if limits.allowed_resolutions and enc_settings.get("resolution") not in limits.allowed_resolutions:
        enc_settings["resolution"] = "original"
    if not limits.allow_subtitles and enc_settings.get("sub_mode") == "hardcode":
        enc_settings["sub_mode"] = "copy"
        enc_settings["force_subtitle"] = False
    if not limits.allow_watermark and isinstance(enc_settings.get("watermark"), dict):
        enc_settings["watermark"]["enabled"] = False
    if not limits.allow_metadata:
        enc_settings["remove_metadata"] = False
    if not limits.allow_10bit and int(enc_settings.get("bit_depth", 8)) == 10:
        enc_settings["bit_depth"] = 8
    return enc_settings


async def create_configuring_job(
    user_id: int,
    chat_id: int,
    group_id: Optional[int],
    source_type: str,
    local_path: str,
    media: MediaInfo,
    source_message: Optional[Message] = None,
    group_doc: Optional[Dict[str, Any]] = None,
    job_id: Optional[str] = None,
    source_url: str = "",
    custom_filename: str = "",
) -> Dict[str, Any]:
    from services.queue import generate_job_id

    jid = job_id or generate_job_id()
    user_doc = await db.get_user(user_id)
    enc_settings = default_encoding_settings((user_doc or {}).get("user_settings"))

    # Apply global admin defaults if user hasn't customized or as baseline fallback
    if not user_doc:
        adm_s = await db.get_admin_settings()
        enc_settings["video_codec"] = adm_s.get("default_codec", "libx264")
        enc_settings["output_format"] = adm_s.get("default_format", "mp4")
        enc_settings["crf"] = int(adm_s.get("default_crf", 23))
        enc_settings["preset"] = adm_s.get("default_preset", "medium")
        enc_settings["resolution"] = adm_s.get("default_resolution", "original")

    limits = await get_effective_limits(user_id, group_doc=group_doc)
    enc_settings = clamp_settings_to_limits(enc_settings, limits)
    if normalize_video_codec(enc_settings.get("video_codec")) in AV1_CODECS:
        if not user_doc and int(enc_settings.get("crf", 23)) == 23:
            enc_settings["crf"] = DEFAULT_AV1_CRF
        if not user_doc and str(enc_settings.get("preset", "medium")) == "medium":
            enc_settings["preset"] = DEFAULT_AV1_PRESET
    if custom_filename and str(custom_filename).strip():
        enc_settings["custom_filename"] = str(custom_filename).strip()[:120]

    if media.audio_streams:
        enc_settings["audio_track_order"] = [s.audio_order for s in media.audio_streams]
        default_idx = next((i for i, s in enumerate(media.audio_streams) if s.is_default), 0)
        enc_settings["default_audio_track"] = default_idx

    delivery_mode = "chat"
    if group_doc:
        delivery_mode = group_doc.get("group_settings", {}).get("delivery_mode", "ask")
        enc_settings["delivery_choice"] = "group" if delivery_mode != "private" else "private"

    job_doc = {
        "job_id": jid,
        "user_id": user_id,
        "group_id": group_id,
        "chat_id": chat_id,
        "batch_id": None,
        "source_type": source_type,
        "source_url": source_url,
        "file_name": media.file_name,
        "file_size": media.file_size,
        "status": "configuring",
        "encoding_settings": enc_settings,
        "delivery_mode": delivery_mode,
    }
    await db.create_job(job_doc)
    set_configuring_session(
        jid,
        {
            "media": media,
            "local_path": local_path,
            "source_message": source_message,
            "group_doc": group_doc,
        },
    )
    return job_doc


def format_media_summary(media: MediaInfo, settings: Dict[str, Any]) -> str:
    est_bytes = estimate_output_size_bytes(media, settings)
    est_str = format_bytes(est_bytes) if est_bytes > 0 else "N/A"
    res_disp = settings.get("resolution", "original")
    if res_disp == "custom":
        res_disp = settings.get("custom_resolution") or "custom"

    rate_mode = settings.get("rate_mode", "crf")
    qual_str = (
        f"CRF {settings.get('crf', 23)}"
        if rate_mode == "crf"
        else f"{rate_mode.upper()} {settings.get('video_bitrate', '1500k')}"
    )
    aspect_disp = "16:9" if normalize_aspect_ratio(settings.get("aspect_ratio")) == "16:9" else "Source"
    rf_val = normalize_reframe(settings.get("reframe"))
    reframe_disp = "Pass (Default)" if rf_val == "pass" else rf_val
    out_fmt = str(settings.get("output_format", "mp4")).lower()
    out_name = resolve_output_filename(
        custom_filename=settings.get("custom_filename"),
        fallback_name=media.file_name,
        out_fmt=out_fmt,
        append_encoded_default=True,
    )
    if settings.get("thumb_mode", "custom") == "auto":
        thumb_disp = "Auto Frame"
    elif settings.get("custom_thumb_path"):
        thumb_disp = "Custom (Job)"
    elif settings.get("custom_thumb_file_id"):
        thumb_disp = "Custom (Saved)"
    else:
        thumb_disp = "Auto Frame"

    return (
        f"🎬 <b>VIDEO ENCODER</b>\n\n"
        f"📄 <b>File:</b> <code>{escape_html(media.file_name)}</code>\n"
        f"📝 <b>Output Name:</b> <code>{escape_html(out_name)}</code>\n"
        f"📦 <b>Size:</b> {format_bytes(media.file_size)} | "
        f"⏱ <b>Duration:</b> {format_duration(media.duration)}\n"
        f"📐 <b>Resolution:</b> <code>{media.resolution_str}</code> | "
        f"🎞 <b>FPS:</b> <code>{media.fps or 'N/A'}</code>\n"
        f"🎥 <b>Video:</b> <code>{escape_html(media.video_codec)}</code> ({media.bit_depth}-bit) | "
        f"🔊 <b>Audio:</b> <code>{escape_html(media.primary_audio_codec)}</code>\n"
        f"🎧 <b>Audio Streams:</b> {len(media.audio_streams)} | "
        f"💬 <b>Subtitles:</b> {len(media.subtitle_streams)}\n\n"
        f"⚙️ <b>Selected Configuration:</b>\n"
        f"• Codec: <code>{settings.get('video_codec')}</code> ({settings.get('bit_depth', 8)}-bit) | "
        f"Format: <code>{out_fmt.upper()}</code>\n"
        f"• Quality: <code>{qual_str}</code> | Preset: <code>{settings.get('preset')}</code>\n"
        f"• Resolution: <code>{res_disp}</code> | Aspect: <code>{aspect_disp}</code> | "
        f"Reframe: <code>{reframe_disp}</code>\n"
        f"• Audio: <code>{settings.get('audio_codec')}</code> | "
        f"Subtitles: <code>{settings.get('sub_mode')}</code> | "
        f"Watermark: <code>{'ON' if (settings.get('watermark') or {}).get('enabled') else 'OFF'}</code> | "
        f"Thumb: <code>{thumb_disp}</code>\n"
        f"📉 <b>Estimated Output:</b> ~{est_str}"
    )


async def render_encoding_view(job_id: str, view: str = "main") -> tuple[str, Any]:
    job = await db.get_job(job_id)
    sess = get_configuring_session(job_id)
    if not job or not sess:
        raise ValueError("This encoding session has expired or was cancelled.")

    media: MediaInfo = sess["media"]
    settings: Dict[str, Any] = copy.deepcopy(job.get("encoding_settings") or {})
    group_doc = sess.get("group_doc")
    limits = await get_effective_limits(job["user_id"], group_doc=group_doc)
    is_group = job.get("group_id") is not None
    delivery_mode = job.get("delivery_mode", "chat")

    if view == "presets":
        v_codec = normalize_video_codec(settings.get("video_codec"))
        cur_pre = (
            resolve_svtav1_preset(settings.get("preset", DEFAULT_AV1_PRESET))
            if v_codec == "libsvtav1"
            else settings.get("preset", "medium")
        )
        text = (
            f"⚡ <b>SELECT ENCODING PRESET</b>\n\n"
            f"📄 <code>{escape_html(media.file_name)}</code>\n"
            f"Current preset: <code>{cur_pre}</code>\n"
            "Slower presets achieve better compression at the same quality."
        )
        return text, presets_keyboard(job_id, cur_pre, v_codec)

    if view == "advanced":
        text = (
            f"🛠️ <b>ADVANCED ENCODING SETTINGS</b>\n\n"
            f"• Bit Depth: <code>{settings.get('bit_depth', 8)}-bit</code>\n"
            f"• Rate Mode: <code>{str(settings.get('rate_mode', 'crf')).upper()}</code>\n"
            f"• Bitrate: <code>{settings.get('video_bitrate', '1500k')}</code>\n"
            f"• Pixel Format: <code>{settings.get('pix_fmt') or 'Auto'}</code>\n"
            f"• Custom Params: <code>{escape_html(settings.get('custom_params') or 'None')}</code>"
        )
        return text, advanced_encoding_keyboard(job_id, settings)

    if view == "audio":
        text = (
            f"🎧 <b>AUDIO ENCODING SETTINGS</b>\n\n"
            f"• Streams detected: <b>{len(media.audio_streams)}</b>\n"
            f"• Codec: <code>{settings.get('audio_codec')}</code> | "
            f"Bitrate: <code>{settings.get('audio_bitrate')}</code>\n"
            f"• Channels: <code>{settings.get('audio_channels')}</code> | "
            f"Sample Rate: <code>{settings.get('sample_rate')} Hz</code>\n"
            f"• Volume: <code>{int(float(settings.get('audio_volume', 1.0)) * 100)}%</code> | "
            f"Sync Offset: <code>{settings.get('audio_sync_ms', 0)} ms</code>"
        )
        return text, audio_menu_keyboard(job_id, settings, media)

    if view == "af":
        lines = [f"🎛️ <b>AUDIO TRACK REARRANGEMENT (/af)</b>\n"]
        if not media.audio_streams:
            lines.append("No audio streams detected in this file.")
        else:
            order = list(settings.get("audio_track_order") or [s.audio_order for s in media.audio_streams])
            def_pos = int(settings.get("default_audio_track", 0))
            smap = {s.audio_order: s for s in media.audio_streams}
            for pos, idx in enumerate(order):
                st = smap.get(idx)
                if st:
                    badge = "⭐ [DEFAULT] " if pos == def_pos else ""
                    lines.append(
                        f"{pos+1}. {badge}Stream #{idx+1} | <code>{st.language}</code> | "
                        f"<code>{st.codec}</code> | {st.channels}ch"
                    )
            lines.append("\nTap a track to make it default, or use ⬆️ / ⬇️ / 🗑️.")
        return "\n".join(lines), audio_rearrange_keyboard(job_id, settings, media)

    if view == "subtitles":
        ext_sub = settings.get("external_sub_path")
        ext_sub_name = (
            str(ext_sub).replace("\\", "/").rstrip("/").split("/")[-1]
            if ext_sub
            else "None"
        )
        text = (
            f"💬 <b>SUBTITLE &amp; FORCE-SUB SETTINGS</b>\n\n"
            f"• Embedded Tracks: <b>{len(media.subtitle_streams)}</b>\n"
            f"• Mode: <code>{settings.get('sub_mode')}</code> | "
            f"Force Sub: <code>{'ON' if settings.get('force_subtitle') else 'OFF'}</code>\n"
            f"• Preferred Lang: <code>{settings.get('preferred_sub_lang', 'eng')}</code>\n"
            f"• External Sub: <code>{escape_html(ext_sub_name)}</code>"
        )
        return text, subtitle_menu_keyboard(job_id, settings, media)

    if view == "watermark":
        wm = settings.get("watermark") or {}
        text = (
            f"💧 <b>WATERMARK CONFIGURATION</b>\n\n"
            f"• Enabled: <code>{'YES' if wm.get('enabled') else 'NO'}</code>\n"
            f"• Type: <code>{wm.get('type', 'text')}</code>\n"
            f"• Text: <code>{escape_html(wm.get('text') or 'Not set')}</code>\n"
            f"• Position: <code>{wm.get('position', 'bottom_right')}</code> | "
            f"Moving: <code>{'YES' if wm.get('moving') else 'NO'}</code>\n"
            f"• Opacity: <code>{wm.get('opacity', 0.7)}</code> | "
            f"Font Size: <code>{wm.get('font_size', 24)}</code> | "
            f"Margin: <code>{wm.get('margin', 20)}px</code>\n"
            f"• Duration Window: <code>{wm.get('start_sec', 0)}s - {wm.get('end_sec', 0) or 'End'}</code>"
        )
        return text, watermark_menu_keyboard(job_id, settings)

    if view == "metadata":
        meta = settings.get("metadata") or {}
        lines = [
            f"🏷️ <b>METADATA EDITOR</b>\n",
            f"• Remove Existing Metadata: <code>{'YES' if settings.get('remove_metadata') else 'NO'}</code>",
        ]
        for k in ("title", "artist", "album", "comment", "description", "copyright", "encoder", "creation_time"):
            if meta.get(k):
                lines.append(f"• {k.title()}: <code>{escape_html(str(meta[k]))}</code>")
        lines.append("\nTap any field below to edit its value.")
        return "\n".join(lines), metadata_menu_keyboard(job_id, settings)

    if view == "thumb":
        mode = settings.get("thumb_mode", "custom")
        if settings.get("custom_thumb_path"):
            src_desc = "Custom Image (Uploaded for this job)"
        elif settings.get("custom_thumb_file_id"):
            src_desc = "Saved Default Thumbnail (/setthumb)"
        else:
            src_desc = "None (Auto Video Frame)"
        text = (
            "🖼️ <b>THUMBNAIL CONFIGURATION</b>\n\n"
            f"• Mode: <code>{'Custom' if mode != 'auto' else 'Auto Frame'}</code>\n"
            f"• Source: <code>{src_desc}</code>\n\n"
            "Upload an image for this specific encode or save a permanent default with <code>/setthumb</code>."
        )
        return text, thumbnail_menu_keyboard(job_id, settings)

    return format_media_summary(media, settings), encoding_main_keyboard(
        job_id, settings, limits, is_group=is_group, delivery_mode=delivery_mode
    )


async def cleanup_cancelled_configuring_job(job_id: str) -> None:
    pop_configuring_session(job_id)
    await db.update_job(job_id, {"status": "cancelled"})
    cleanup_job_workspace(job_id)
    # Remove any runtime if created
    if queue_manager.get_runtime(job_id):
        await queue_manager.cancel_job(job_id)
