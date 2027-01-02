"""
Interactive encoding menu callbacks (enc:* and adv:*).
"""

from __future__ import annotations

import copy
from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup

from database import db
from handlers.state import (
    INSPECT_CANCEL_EVENTS,
    cleanup_cancelled_configuring_job,
    get_configuring_session,
    pop_configuring_session,
    prompt_reply_markup,
    render_encoding_view,
    set_awaiting_input,
)
from keyboards.styles import STYLE_DANGER, styled_button
from services.ffmpeg import (
    AV1_CODECS,
    DEFAULT_AV1_CRF,
    DEFAULT_AV1_PRESET,
    REFRAME_ALERT_TEXT,
    REFRAME_OPTIONS,
    normalize_aspect_ratio,
    normalize_reframe,
    normalize_video_codec,
    resolve_standard_preset,
)
from services.queue import queue_manager
from utils.formatting import escape_html, safe_edit_text
from utils.limits import get_effective_limits
from utils.permissions import check_pm_access, check_user_not_banned, verify_callback_owner


TUNE_CYCLE = ["", "film", "animation", "grain", "stillimage", "fastdecode", "zerolatency"]
PROFILE_CYCLE = ["", "baseline", "main", "high", "main10"]
LEVEL_CYCLE = ["", "3.1", "4.0", "4.1", "4.2", "5.0", "5.1"]


async def _refresh_menu(query: CallbackQuery, job_id: str, view: str = "main") -> None:
    try:
        text, kb = await render_encoding_view(job_id, view=view)
        await query.message.edit_text(text, reply_markup=kb)
    except Exception:
        pass


def register_encoding_handlers(app: Client) -> None:
    @app.on_callback_query(filters.regex(r"^enc:"))
    async def cb_encoding_main(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        parts = query.data.split(":")
        action = parts[1]
        job_id = parts[2]

        if action == "cancel" and job_id in INSPECT_CANCEL_EVENTS:
            ev = INSPECT_CANCEL_EVENTS.get(job_id)
            if ev:
                ev.set()
            await query.answer("Cancelling download...")
            return

        job = await db.get_job(job_id)
        sess = get_configuring_session(job_id)
        if not job or not sess:
            await query.answer("This encoding menu has expired.", show_alert=True)
            return
        if not await verify_callback_owner(query, job["user_id"]):
            return

        settings = copy.deepcopy(job.get("encoding_settings") or {})
        limits = await get_effective_limits(job["user_id"], group_doc=sess.get("group_doc"))

        if action == "vc":
            val = parts[3]
            if val not in limits.allowed_codecs:
                await query.answer("This codec is restricted for your tier/group.", show_alert=True)
                return
            prev_norm = normalize_video_codec(settings.get("video_codec"))
            new_norm = normalize_video_codec(val)
            settings["video_codec"] = val
            if new_norm in AV1_CODECS and prev_norm not in AV1_CODECS:
                if int(settings.get("crf", 23)) <= 30:
                    settings["crf"] = DEFAULT_AV1_CRF
                if new_norm == "libsvtav1" and str(settings.get("preset", "medium")) == "medium":
                    settings["preset"] = DEFAULT_AV1_PRESET
            elif new_norm not in AV1_CODECS and prev_norm in AV1_CODECS:
                if int(settings.get("crf", 45)) >= 35:
                    settings["crf"] = 23
                settings["preset"] = resolve_standard_preset(settings.get("preset"))
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Codec: {val}")
            await _refresh_menu(query, job_id, "main")

        elif action == "fmt":
            val = parts[3]
            if val not in limits.allowed_formats:
                await query.answer("This format is restricted for your tier/group.", show_alert=True)
                return
            settings["output_format"] = val
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Format: {val.upper()}")
            await _refresh_menu(query, job_id, "main")

        elif action == "crf":
            settings["rate_mode"] = "crf"
            settings["crf"] = int(parts[3])
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"CRF: {settings['crf']}")
            await _refresh_menu(query, job_id, "main")

        elif action == "pre":
            settings["preset"] = parts[3]
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Preset: {settings['preset']}")
            await _refresh_menu(query, job_id, "main")

        elif action == "res":
            val = parts[3]
            if val not in limits.allowed_resolutions and val != "original":
                await query.answer("This resolution is restricted.", show_alert=True)
                return
            settings["resolution"] = val
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Resolution: {val}")
            await _refresh_menu(query, job_id, "main")

        elif action == "ar":
            cur = normalize_aspect_ratio(settings.get("aspect_ratio"))
            nxt = "16:9" if cur == "source" else "source"
            settings["aspect_ratio"] = nxt
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Aspect Ratio: {'16:9' if nxt == '16:9' else 'Source'}")
            await _refresh_menu(query, job_id, "main")

        elif action == "rf":
            cur = normalize_reframe(settings.get("reframe"))
            idx = REFRAME_OPTIONS.index(cur) if cur in REFRAME_OPTIONS else 0
            nxt = REFRAME_OPTIONS[(idx + 1) % len(REFRAME_OPTIONS)]
            settings["reframe"] = nxt
            await db.update_job(job_id, {"encoding_settings": settings})
            note = "Pass (preset default - recommended)" if nxt == "pass" else f"{nxt} (slower; preset default is Pass)"
            await query.answer(f"Reframe: {note}")
            await _refresh_menu(query, job_id, "main")

        elif action == "rfinfo":
            await query.answer(REFRAME_ALERT_TEXT, show_alert=True)

        elif action == "ac":
            settings["audio_codec"] = parts[3]
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Audio: {parts[3]}")
            await _refresh_menu(query, job_id, "main")

        elif action == "deliv":
            choice = parts[3]
            settings["delivery_choice"] = choice
            await db.update_job(job_id, {"encoding_settings": settings, "delivery_mode": choice})
            await query.answer(f"Delivery: {choice}")
            await _refresh_menu(query, job_id, "main")

        elif action == "premenu":
            await query.answer()
            await _refresh_menu(query, job_id, "presets")
        elif action == "adv":
            if not limits.can_use_advanced:
                await query.answer("🔒 Advanced encoding settings are restricted for your tier.", show_alert=True)
                return
            await query.answer()
            await _refresh_menu(query, job_id, "advanced")
        elif action == "af":
            await query.answer()
            await _refresh_menu(query, job_id, "audio")
        elif action == "sub":
            if not limits.allow_subtitles:
                await query.answer("🔒 Subtitle customization is restricted for your tier.", show_alert=True)
                return
            await query.answer()
            await _refresh_menu(query, job_id, "subtitles")
        elif action == "wm":
            if not limits.allow_watermark:
                await query.answer("🔒 Watermark customization is restricted for your tier.", show_alert=True)
                return
            await query.answer()
            await _refresh_menu(query, job_id, "watermark")
        elif action == "meta":
            if not limits.allow_metadata:
                await query.answer("🔒 Metadata editing is restricted for your tier.", show_alert=True)
                return
            await query.answer()
            await _refresh_menu(query, job_id, "metadata")
        elif action == "thumb":
            await query.answer()
            await _refresh_menu(query, job_id, "thumb")
        elif action == "rename":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "enc", "job_id": job_id, "field": "custom_filename", "msg_id": query.message.id, "view": "main"},
            )
            await query.answer()
            await query.message.reply_text(
                "📝 Send the new output filename (e.g. <code>Movie 2026 1080p</code> — extension matches your selected format automatically).\n"
                "Send <code>clear</code> to reset or /cancel_input to abort:",
                reply_markup=prompt_reply_markup(query.message),
            )
        elif action == "back":
            await query.answer()
            await _refresh_menu(query, job_id, "main")

        elif action in {"askcrf", "askres"}:
            if action == "askres" and not limits.allow_custom_res:
                await query.answer("🔒 Custom resolution is restricted for your tier.", show_alert=True)
                return
            v_codec = normalize_video_codec(settings.get("video_codec"))
            max_crf = 63 if v_codec in AV1_CODECS else 51
            sample_crf = DEFAULT_AV1_CRF if v_codec in AV1_CODECS else 21
            field = "crf" if action == "askcrf" else "custom_resolution"
            prompt = (
                f"Send a custom CRF integer between 0 and {max_crf} (e.g. <code>{sample_crf}</code>), "
                f"or use <code>/crf {sample_crf}</code>:"
                if field == "crf"
                else "Send custom resolution as <code>WIDTHxHEIGHT</code> (e.g. <code>1280x720</code>):"
            )
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "enc", "job_id": job_id, "field": field, "msg_id": query.message.id, "view": "main"},
            )
            await query.answer()
            await query.message.reply_text(
                f"✏️ {prompt} (Send /cancel_input to abort)",
                reply_markup=prompt_reply_markup(query.message),
            )

        elif action == "cancel":
            await cleanup_cancelled_configuring_job(job_id)
            await query.answer("Cancelled.")
            try:
                await query.message.edit_text(f"🚫 Encoding cancelled (<code>{job_id}</code>).")
            except Exception:
                pass

        elif action == "start":
            if not await check_pm_access(query):
                return
            # Prevent double-click race by checking status
            if job.get("status") != "configuring":
                await query.answer("Job has already been submitted.", show_alert=True)
                return

            delivery_mode = job.get("delivery_mode", "chat")
            if job.get("group_id") is not None and delivery_mode == "ask":
                delivery_mode = settings.get("delivery_choice", "group")
                await db.update_job(job_id, {"delivery_mode": delivery_mode})

            source_msg = sess.get("source_message")
            src_ident = (
                job.get("source_url")
                if job.get("source_type") == "url"
                else f"{query.message.chat.id}:{source_msg.id if source_msg else job_id}"
            )
            source_key = queue_manager.build_source_key(job["user_id"], job.get("source_type", "telegram"), src_ident)

            ok, res_msg, pos = await queue_manager.enqueue_job(
                job_doc=await db.get_job(job_id),
                source_message=source_msg,
                status_message=query.message,
                local_input_path=sess.get("local_path"),
                media_info=sess.get("media"),
                group_doc=sess.get("group_doc"),
                source_key=source_key,
            )
            if not ok:
                await query.answer("Could not queue job.", show_alert=True)
                await safe_edit_text(query.message, f"❌ {res_msg}")
                await cleanup_cancelled_configuring_job(job_id)
                return

            pop_configuring_session(job_id)
            await query.answer(f"Queued (#{pos})!")
            await safe_edit_text(
                query.message,
                f"📥 <b>JOB QUEUED</b>\n\n"
                f"🆔 <b>Job ID:</b> <code>{job_id}</code>\n"
                f"📍 <b>Position:</b> #{pos}\n"
                f"📄 <b>File:</b> <code>{escape_html(job.get('file_name'))}</code>",
                reply_markup=InlineKeyboardMarkup(
                    [[styled_button("❌ Cancel Job", callback_data=f"job:cancel:{job_id}", style=STYLE_DANGER)]]
                ),
            )

    @app.on_callback_query(filters.regex(r"^adv:"))
    async def cb_advanced(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        parts = query.data.split(":")
        action = parts[1]
        job_id = parts[2]

        if action == "cancel" and job_id in INSPECT_CANCEL_EVENTS:
            ev = INSPECT_CANCEL_EVENTS.get(job_id)
            if ev:
                ev.set()
            await query.answer("Cancelling download...")
            return

        job = await db.get_job(job_id)
        sess = get_configuring_session(job_id)
        if not job or not sess:
            await query.answer("Session expired.", show_alert=True)
            return
        if not await verify_callback_owner(query, job["user_id"]):
            return

        settings = copy.deepcopy(job.get("encoding_settings") or {})
        limits = await get_effective_limits(job["user_id"], group_doc=sess.get("group_doc"))
        if not limits.can_use_advanced:
            await query.answer("🔒 Advanced encoding settings are restricted for your tier.", show_alert=True)
            return

        if action == "bit":
            depth = int(parts[3])
            if depth == 10 and not limits.allow_10bit:
                await query.answer("🔒 10-bit encoding is restricted for your tier.", show_alert=True)
                return
            settings["bit_depth"] = depth
            settings["pix_fmt"] = ""
        elif action == "rm":
            settings["rate_mode"] = parts[3]
        elif action == "fs":
            settings["faststart"] = not bool(settings.get("faststart", True))
        elif action == "hw":
            settings["use_hw_accel"] = not bool(settings.get("use_hw_accel", False))
        elif action == "tune":
            cur = settings.get("tune", "")
            settings["tune"] = TUNE_CYCLE[(TUNE_CYCLE.index(cur) + 1) % len(TUNE_CYCLE)] if cur in TUNE_CYCLE else "film"
        elif action == "prof":
            cur = settings.get("profile", "")
            settings["profile"] = PROFILE_CYCLE[(PROFILE_CYCLE.index(cur) + 1) % len(PROFILE_CYCLE)] if cur in PROFILE_CYCLE else "high"
        elif action == "lvl":
            cur = settings.get("level", "")
            settings["level"] = LEVEL_CYCLE[(LEVEL_CYCLE.index(cur) + 1) % len(LEVEL_CYCLE)] if cur in LEVEL_CYCLE else "4.1"
        elif action in {"askvb", "askpix", "askprm"}:
            field_map = {
                "askvb": ("video_bitrate", "Send target video bitrate (e.g. <code>1500k</code> or <code>2M</code>):"),
                "askpix": ("pix_fmt", "Send pixel format (e.g. <code>yuv420p</code> or <code>yuv420p10le</code>):"),
                "askprm": ("custom_params", "Send safe extra FFmpeg params (e.g. <code>-g 240 -bf 3</code>):"),
            }
            field, prompt = field_map[action]
            await set_awaiting_input(
                job["user_id"],
                query.message.chat.id,
                {"kind": "enc", "job_id": job_id, "field": field, "msg_id": query.message.id, "view": "advanced"},
            )
            await query.answer()
            await query.message.reply_text(
                f"✏️ {prompt} (Send /cancel_input to abort)",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        await db.update_job(job_id, {"encoding_settings": settings})
        await query.answer("Updated ✓")
        await _refresh_menu(query, job_id, "advanced")
