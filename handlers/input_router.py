"""
Centralized awaiting-input router for conversational prompts (custom CRF, custom resolution,
watermark text/image, external subtitles, user settings, group settings, batch items, and admin inputs).
"""

from __future__ import annotations

import copy
import os
import re
import uuid

from pyrogram import Client, filters
from pyrogram.types import Message

from admin.broadcast import execute_broadcast
from admin.channels import format_fsub_text
from admin.dashboard import build_roles_view
from admin.encoding_config import format_admin_encoding_text
from admin.limits import format_limits_text
from admin.users import format_user_detail_text
from database import db
from handlers.batch import BATCH_DRAFTS, _batch_keyboard, _format_batch_text, add_item_to_batch_draft
from handlers.group import format_group_settings_text
from handlers.merge import MERGE_DRAFTS, _format_merge_text, _merge_keyboard, add_item_to_merge_draft
from handlers.settings import _format_user_settings_text
from handlers.state import (
    CONFIGURING_SESSIONS,
    clear_awaiting_input,
    get_awaiting_input,
    get_configuring_session,
    render_encoding_view,
    set_awaiting_input,
)
from handlers.thumbnail import extract_image_file_id
from keyboards.admin import (
    admin_encoding_keyboard,
    admin_fsub_keyboard,
    admin_groups_keyboard,
    admin_limits_keyboard,
    admin_user_detail_keyboard,
)
from keyboards.groups import group_settings_keyboard
from keyboards.settings import user_settings_keyboard
from services.cleanup import get_job_workspace
from services.ffmpeg import AV1_CODECS, normalize_video_codec, resolve_output_filename
from utils.formatting import escape_html, safe_edit_text
from utils.validators import (
    is_supported_image_filename,
    is_supported_subtitle_filename,
    sanitize_filename,
    validate_custom_ffmpeg_params,
    validate_custom_resolution,
)


def _parse_crf_input(raw: str, max_crf: int) -> int | None:
    cleaned = re.sub(r"^(?:-?crf\s*[:=]?\s*)", "", (raw or "").strip(), flags=re.IGNORECASE)
    try:
        val = int(cleaned)
    except ValueError:
        return None
    return val if 0 <= val <= max_crf else None


def register_input_router(app: Client) -> None:
    @app.on_message(filters.command("cancel_input"), group=0)
    async def cmd_cancel_input(client: Client, message: Message) -> None:
        if not message.from_user:
            return
        await clear_awaiting_input(message.from_user.id, message.chat.id)
        await message.reply_text("❎ Input prompt cancelled.")

    @app.on_message(filters.command("crf"), group=0)
    async def cmd_crf(client: Client, message: Message) -> None:
        if not message.from_user or message.from_user.is_bot:
            return
        args = message.text.split(maxsplit=1) if message.text else []
        raw_val = args[1].strip() if len(args) > 1 else ""
        if not raw_val:
            await message.reply_text("🎚️ Usage: <code>/crf 45</code> (0–63 for AV1, 0–51 for H.264/H.265)")
            return

        uid = message.from_user.id
        chat_id = message.chat.id
        state = await get_awaiting_input(uid, chat_id)
        if state and state.get("kind") == "enc" and state.get("field") == "crf":
            job_id = state["job_id"]
            job = await db.get_job(job_id)
            if not job or not get_configuring_session(job_id):
                await clear_awaiting_input(uid, chat_id)
                await message.reply_text("⚠️ Encoding session expired.")
                return
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            max_crf = 63 if normalize_video_codec(settings.get("video_codec")) in AV1_CODECS else 51
            val = _parse_crf_input(raw_val, max_crf)
            if val is None:
                await message.reply_text(f"❌ CRF must be an integer between 0 and {max_crf}.")
                return
            settings["rate_mode"] = "crf"
            settings["crf"] = val
            await db.update_job(job_id, {"encoding_settings": settings})
            await clear_awaiting_input(uid, chat_id)
            await message.reply_text(f"✅ CRF updated to <b>{val}</b>!")
            await _refresh_job_menu(client, chat_id, state.get("msg_id"), job_id, state.get("view", "main"))
            return

        # Match active configuring session owned by user in this chat if any
        for jid in reversed(list(CONFIGURING_SESSIONS.keys())):
            job = await db.get_job(jid)
            if job and job.get("user_id") == uid and job.get("chat_id") == chat_id and job.get("status") == "configuring":
                settings = copy.deepcopy(job.get("encoding_settings") or {})
                max_crf = 63 if normalize_video_codec(settings.get("video_codec")) in AV1_CODECS else 51
                val = _parse_crf_input(raw_val, max_crf)
                if val is None:
                    await message.reply_text(f"❌ CRF must be an integer between 0 and {max_crf}.")
                    return
                settings["rate_mode"] = "crf"
                settings["crf"] = val
                await db.update_job(jid, {"encoding_settings": settings})
                await message.reply_text(f"✅ Job <code>{jid}</code> CRF set to <b>{val}</b>!")
                return

        # Fallback: update personal default CRF
        doc = await db.ensure_user(uid, message.from_user.username, message.from_user.first_name)
        us = doc.get("user_settings") or {}
        max_crf = 63 if normalize_video_codec(us.get("default_codec")) in AV1_CODECS else 51
        val = _parse_crf_input(raw_val, max_crf)
        if val is None:
            await message.reply_text(f"❌ Default CRF must be an integer between 0 and {max_crf}.")
            return
        await db.update_user_settings(uid, {"default_crf": val})
        if state and state.get("kind") == "uset" and state.get("field") == "crf":
            await clear_awaiting_input(uid, chat_id)
        await message.reply_text(f"✅ Default CRF saved as <b>{val}</b>!")

    @app.on_message(filters.command("rename"), group=0)
    async def cmd_rename(client: Client, message: Message) -> None:
        if not message.from_user or message.from_user.is_bot:
            return
        args = message.text.split(maxsplit=1) if message.text else []
        raw_name = args[1].strip() if len(args) > 1 else ""
        if not raw_name:
            await message.reply_text(
                "📝 Usage:\n"
                "• Reply to a video with <code>/rename New Movie Title</code>\n"
                "• Or run <code>/rename New Movie Title</code> while configuring an encode job."
            )
            return

        uid = message.from_user.id
        chat_id = message.chat.id
        state = await get_awaiting_input(uid, chat_id)
        is_clear = raw_name.lower() in {"clear", "reset", "auto", "default"}
        clean_val = "" if is_clear else raw_name[:120]

        if state and state.get("kind") == "enc" and state.get("field") == "custom_filename":
            job_id = state["job_id"]
            job = await db.get_job(job_id)
            if not job or not get_configuring_session(job_id):
                await clear_awaiting_input(uid, chat_id)
                await message.reply_text("⚠️ Encoding session expired.")
                return
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            settings["custom_filename"] = clean_val
            await db.update_job(job_id, {"encoding_settings": settings})
            await clear_awaiting_input(uid, chat_id)
            out_fmt = str(settings.get("output_format", "mp4")).lower()
            out_name = resolve_output_filename(clean_val, job.get("file_name", "video"), out_fmt)
            await message.reply_text(f"✅ Output filename set to <code>{escape_html(out_name)}</code>!")
            await _refresh_job_menu(client, chat_id, state.get("msg_id"), job_id, state.get("view", "main"))
            return

        for jid in reversed(list(CONFIGURING_SESSIONS.keys())):
            job = await db.get_job(jid)
            if job and job.get("user_id") == uid and job.get("chat_id") == chat_id and job.get("status") == "configuring":
                settings = copy.deepcopy(job.get("encoding_settings") or {})
                settings["custom_filename"] = clean_val
                await db.update_job(jid, {"encoding_settings": settings})
                out_fmt = str(settings.get("output_format", "mp4")).lower()
                out_name = resolve_output_filename(clean_val, job.get("file_name", "video"), out_fmt)
                await message.reply_text(
                    f"✅ Job <code>{jid}</code> output filename set to <code>{escape_html(out_name)}</code>!"
                )
                return

        if message.reply_to_message:
            from handlers.download import initiate_telegram_media_flow

            await initiate_telegram_media_flow(
                client,
                message,
                message.reply_to_message,
                command_name="encode",
                initial_view="main",
                initial_custom_filename=clean_val,
            )
            return

        await message.reply_text(
            "↩️ Reply to a video/document with <code>/rename New Filename</code>, "
            "or tap <b>📝 Rename</b> inside the encoding menu."
        )

    @app.on_message(~filters.regex(r"^/"), group=1)
    async def route_awaited_input(client: Client, message: Message) -> None:
        if not message.from_user or message.from_user.is_bot:
            return
        state = await get_awaiting_input(message.from_user.id, message.chat.id)
        if not state:
            return

        kind = state.get("kind")

        # Batch collection stays active until user clicks Start/Cancel
        if kind == "batch":
            batch_id = state["batch_id"]
            ok, note = await add_item_to_batch_draft(client, batch_id, message)
            draft = BATCH_DRAFTS.get(batch_id)
            if draft and draft.get("panel_msg_id"):
                try:
                    await client.edit_message_text(
                        chat_id=draft["chat_id"],
                        message_id=draft["panel_msg_id"],
                        text=_format_batch_text(batch_id, draft),
                        reply_markup=_batch_keyboard(batch_id, draft["items"]),
                    )
                except Exception:
                    pass
            await message.reply_text(("✅ " if ok else "⚠️ ") + note, quote=True)
            message.stop_propagation()
            return

        if kind == "merge":
            merge_id = state["merge_id"]
            ok, note = await add_item_to_merge_draft(merge_id, message)
            draft = MERGE_DRAFTS.get(merge_id)
            if draft and draft.get("panel_msg_id"):
                try:
                    await client.edit_message_text(
                        chat_id=draft["chat_id"],
                        message_id=draft["panel_msg_id"],
                        text=_format_merge_text(merge_id, draft),
                        reply_markup=_merge_keyboard(merge_id, draft),
                    )
                except Exception:
                    pass
            await message.reply_text(("✅ " if ok else "⚠️ ") + note, quote=True)
            message.stop_propagation()
            return

        # All other prompt types are one-shot
        message.stop_propagation()
        text = (message.text or "").strip()

        if kind == "ext_sub":
            doc = message.document
            if not doc or not is_supported_subtitle_filename(doc.file_name):
                await message.reply_text("❌ Please send a valid subtitle file (.srt, .ass, .ssa, .vtt) or /cancel_input.")
                return
            job_id = state["job_id"]
            if not get_configuring_session(job_id):
                await clear_awaiting_input(message.from_user.id, message.chat.id)
                return
            sub_path = os.path.join(get_job_workspace(job_id), sanitize_filename(doc.file_name, "ext.srt"))
            await client.download_media(message, file_name=sub_path)
            job = await db.get_job(job_id)
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            settings["external_sub_path"] = sub_path
            if settings.get("sub_mode") == "none":
                settings["sub_mode"] = "copy"
            await db.update_job(job_id, {"encoding_settings": settings})
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            await message.reply_text("✅ External subtitle attached!")
            await _refresh_job_menu(client, message.chat.id, state.get("msg_id"), job_id, state.get("view", "subtitles"))
            return

        if kind == "wm_img":
            is_img = bool(message.photo) or (
                message.document and is_supported_image_filename(message.document.file_name, message.document.mime_type)
            )
            if not is_img:
                await message.reply_text("❌ Please send a PNG/JPG image or /cancel_input.")
                return
            job_id = state["job_id"]
            if not get_configuring_session(job_id):
                await clear_awaiting_input(message.from_user.id, message.chat.id)
                return
            img_path = os.path.join(get_job_workspace(job_id), "watermark_logo.png")
            await client.download_media(message, file_name=img_path)
            job = await db.get_job(job_id)
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            wm = dict(settings.get("watermark") or {})
            wm["image_path"] = img_path
            wm["type"] = "image"
            wm["enabled"] = True
            settings["watermark"] = wm
            await db.update_job(job_id, {"encoding_settings": settings})
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            await message.reply_text("✅ Watermark image saved!")
            await _refresh_job_menu(client, message.chat.id, state.get("msg_id"), job_id, "watermark")
            return

        if kind == "uset_thumb":
            fid = extract_image_file_id(message)
            if not fid:
                await message.reply_text("❌ Please send a PNG/JPG photo or image document, or /cancel_input.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            doc = await db.update_user_settings(message.from_user.id, {"custom_thumb_file_id": fid})
            await message.reply_text("🖼️ <b>Custom default thumbnail saved!</b>")
            if state.get("msg_id"):
                try:
                    await client.edit_message_text(
                        message.chat.id,
                        state["msg_id"],
                        _format_user_settings_text(doc["user_settings"]),
                        reply_markup=user_settings_keyboard(doc["user_settings"]),
                    )
                except Exception:
                    pass
            return

        if kind == "job_thumb":
            if not extract_image_file_id(message):
                await message.reply_text("❌ Please send a PNG/JPG photo or image document, or /cancel_input.")
                return
            job_id = state["job_id"]
            if not get_configuring_session(job_id):
                await clear_awaiting_input(message.from_user.id, message.chat.id)
                await message.reply_text("⚠️ Encoding session expired.")
                return
            thumb_path = os.path.join(get_job_workspace(job_id), "custom_thumb.jpg")
            await client.download_media(message, file_name=thumb_path)
            job = await db.get_job(job_id)
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            settings["custom_thumb_path"] = thumb_path
            settings["thumb_mode"] = "custom"
            await db.update_job(job_id, {"encoding_settings": settings})
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            await message.reply_text("🖼️ Custom thumbnail attached to this job!")
            await _refresh_job_menu(client, message.chat.id, state.get("msg_id"), job_id, state.get("view", "thumb"))
            return

        if kind == "adm_bc":
            target = state["target"]
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            status_msg = await message.reply_text("📣 Preparing broadcast...")
            bc_id = uuid.uuid4().hex[:8]
            await execute_broadcast(client, status_msg, message, target, bc_id)
            return

        if not text:
            return

        if kind == "enc":
            job_id = state["job_id"]
            field = state["field"]
            job = await db.get_job(job_id)
            if not job or not get_configuring_session(job_id):
                await clear_awaiting_input(message.from_user.id, message.chat.id)
                await message.reply_text("⚠️ Encoding session expired.")
                return
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            if field == "crf":
                max_crf = 63 if normalize_video_codec(settings.get("video_codec")) in AV1_CODECS else 51
                val = _parse_crf_input(text, max_crf)
                if val is None:
                    await message.reply_text(
                        f"❌ CRF must be an integer between 0 and {max_crf} (try again or /cancel_input)."
                    )
                    return
                settings["rate_mode"] = "crf"
                settings["crf"] = val
            elif field == "custom_resolution":
                parsed = validate_custom_resolution(text)
                if not parsed:
                    await message.reply_text("❌ Invalid resolution. Use format like <code>1280x720</code>.")
                    return
                settings["resolution"] = "custom"
                settings["custom_resolution"] = f"{parsed[0]}x{parsed[1]}"
            elif field == "video_bitrate":
                settings["video_bitrate"] = text
                if settings.get("rate_mode") == "crf":
                    settings["rate_mode"] = "vbr"
            elif field == "pix_fmt":
                settings["pix_fmt"] = text
            elif field == "custom_params":
                ok, tokens, err = validate_custom_ffmpeg_params(text)
                if not ok:
                    await message.reply_text(f"⛔ {err}")
                    return
                settings["custom_params"] = " ".join(tokens)
            elif field == "audio_volume":
                try:
                    v = float(text)
                    if not (0.1 <= v <= 5.0):
                        raise ValueError()
                    settings["audio_volume"] = v
                except ValueError:
                    await message.reply_text("❌ Volume must be between 0.1 and 5.0.")
                    return
            elif field == "audio_sync_ms":
                try:
                    settings["audio_sync_ms"] = int(text)
                except ValueError:
                    await message.reply_text("❌ Sync offset must be an integer (ms).")
                    return
            elif field == "preferred_sub_lang":
                settings["preferred_sub_lang"] = text.lower()[:12]
            elif field == "sub_font_size":
                try:
                    fs = int(text)
                    settings["sub_font_size"] = max(10, min(80, fs))
                except ValueError:
                    await message.reply_text("❌ Font size must be a number.")
                    return
            elif field == "custom_filename":
                settings["custom_filename"] = (
                    "" if text.lower() in {"clear", "reset", "auto", "default"} else text[:120]
                )

            await clear_awaiting_input(message.from_user.id, message.chat.id)
            await db.update_job(job_id, {"encoding_settings": settings})
            if field == "crf":
                confirm = f"✅ CRF updated to <b>{settings['crf']}</b>!"
            elif field == "custom_filename":
                out_fmt = str(settings.get("output_format", "mp4")).lower()
                out_name = resolve_output_filename(
                    settings.get("custom_filename"), job.get("file_name", "video"), out_fmt
                )
                confirm = f"✅ Output filename updated to <code>{escape_html(out_name)}</code>!"
            else:
                confirm = "✅ Updated!"
            await message.reply_text(confirm)
            await _refresh_job_menu(client, message.chat.id, state.get("msg_id"), job_id, state.get("view", "main"))

        elif kind == "mrg_rename":
            merge_id = state["merge_id"]
            draft = MERGE_DRAFTS.get(merge_id)
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            if not draft:
                await message.reply_text("⚠️ Merge session expired.")
                return
            is_clear = text.lower() in {"clear", "reset", "auto", "default"}
            draft["custom_filename"] = "" if is_clear else text[:120]
            # Restore merge clip collection mode so user can keep sending videos
            from handlers.state import set_awaiting_input

            await set_awaiting_input(
                draft["user_id"],
                draft["chat_id"],
                {"kind": "merge", "merge_id": merge_id, "msg_id": draft.get("panel_msg_id")},
                ttl=1800,
            )
            fmt = draft.get("output_format", "mp4")
            out_disp = resolve_output_filename(
                draft["custom_filename"], f"merged_{merge_id}", fmt, append_encoded_default=False
            )
            await message.reply_text(f"✅ Merge output name set to <code>{escape_html(out_disp)}</code>! Send more clips or tap Merge.")
            if draft.get("panel_msg_id"):
                try:
                    await client.edit_message_text(
                        chat_id=draft["chat_id"],
                        message_id=draft["panel_msg_id"],
                        text=_format_merge_text(merge_id, draft),
                        reply_markup=_merge_keyboard(merge_id, draft),
                    )
                except Exception:
                    pass

        elif kind == "wm":
            job_id = state["job_id"]
            field = state["field"]
            job = await db.get_job(job_id)
            if not job or not get_configuring_session(job_id):
                await clear_awaiting_input(message.from_user.id, message.chat.id)
                return
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            wm = dict(settings.get("watermark") or {})
            if field == "text":
                wm["text"] = text[:120]
                wm["type"] = "text"
                wm["enabled"] = True
            elif field == "opacity":
                try:
                    op = float(text)
                    wm["opacity"] = max(0.05, min(1.0, op))
                except ValueError:
                    await message.reply_text("❌ Opacity must be 0.1 – 1.0.")
                    return
            elif field == "font_size":
                try:
                    wm["font_size"] = max(10, min(120, int(text)))
                except ValueError:
                    await message.reply_text("❌ Invalid font size.")
                    return
            elif field == "margin":
                try:
                    wm["margin"] = max(0, min(500, int(text)))
                except ValueError:
                    await message.reply_text("❌ Invalid margin.")
                    return
            elif field == "duration":
                try:
                    s_part, e_part = text.split("-", 1)
                    wm["start_sec"] = max(0.0, float(s_part))
                    wm["end_sec"] = max(0.0, float(e_part))
                except Exception:
                    await message.reply_text("❌ Use format <code>start-end</code> (e.g. <code>5-30</code>).")
                    return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            settings["watermark"] = wm
            await db.update_job(job_id, {"encoding_settings": settings})
            await message.reply_text("✅ Watermark updated!")
            await _refresh_job_menu(client, message.chat.id, state.get("msg_id"), job_id, "watermark")

        elif kind == "meta":
            job_id = state["job_id"]
            field = state["field"]
            job = await db.get_job(job_id)
            if not job or not get_configuring_session(job_id):
                await clear_awaiting_input(message.from_user.id, message.chat.id)
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            settings = copy.deepcopy(job.get("encoding_settings") or {})
            meta = dict(settings.get("metadata") or {})
            meta[field] = "" if text.lower() == "clear" else text[:200]
            settings["metadata"] = meta
            await db.update_job(job_id, {"encoding_settings": settings})
            await message.reply_text(f"✅ Metadata <b>{field}</b> updated!")
            await _refresh_job_menu(client, message.chat.id, state.get("msg_id"), job_id, "metadata")

        elif kind == "uset":
            field = state["field"]
            uid = message.from_user.id
            if field == "crf":
                user_doc = await db.get_user(uid)
                us_cur = (user_doc or {}).get("user_settings") or {}
                max_crf = 63 if normalize_video_codec(us_cur.get("default_codec")) in AV1_CODECS else 51
                val = _parse_crf_input(text, max_crf)
                if val is None:
                    await message.reply_text(
                        f"❌ CRF must be 0–{max_crf} (try again or /cancel_input)."
                    )
                    return
                await clear_awaiting_input(uid, message.chat.id)
                doc = await db.update_user_settings(uid, {"default_crf": val})
            elif field == "abr":
                await clear_awaiting_input(uid, message.chat.id)
                doc = await db.update_user_settings(uid, {"audio_bitrate": text[:10]})
            elif field == "sublang":
                await clear_awaiting_input(uid, message.chat.id)
                doc = await db.update_user_settings(uid, {"preferred_sub_lang": text.lower()[:12]})
            else:
                await clear_awaiting_input(uid, message.chat.id)
                return
            await message.reply_text("✅ Setting saved!")
            try:
                await client.edit_message_text(
                    message.chat.id,
                    state["msg_id"],
                    _format_user_settings_text(doc["user_settings"]),
                    reply_markup=user_settings_keyboard(doc["user_settings"]),
                )
            except Exception:
                pass

        elif kind == "gset":
            gid = state["group_id"]
            field = state["field"]
            try:
                val = max(0, int(text))
            except ValueError:
                await message.reply_text("❌ Value must be a non-negative integer.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            grp = await db.update_group_settings(gid, {field: val})
            await message.reply_text("✅ Group setting updated!")
            if grp:
                try:
                    await client.edit_message_text(
                        message.chat.id,
                        state["msg_id"],
                        format_group_settings_text(grp),
                        reply_markup=group_settings_keyboard(gid, grp["group_settings"]),
                    )
                except Exception:
                    pass

        elif kind == "adm_lim":
            field = state["field"]
            try:
                val = max(0, int(text))
            except ValueError:
                await message.reply_text("❌ Limit must be a non-negative integer.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            s = await db.update_admin_settings({field: val})
            await message.reply_text(f"✅ Updated <code>{field}</code> to <b>{val}</b>.")
            try:
                await client.edit_message_text(
                    message.chat.id,
                    state["msg_id"],
                    format_limits_text(s),
                    reply_markup=admin_limits_keyboard(s),
                )
            except Exception:
                pass

        elif kind == "adm_usr_search":
            try:
                uid = int(text)
            except ValueError:
                await message.reply_text("❌ Invalid User ID.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            doc = await db.get_user(uid)
            if not doc:
                await message.reply_text(f"❌ User <code>{uid}</code> not found in database.")
                return
            usage = await db.get_daily_usage(uid)
            await message.reply_text(
                format_user_detail_text(doc, usage),
                reply_markup=admin_user_detail_keyboard(doc),
            )

        elif kind == "adm_prem_days":
            uid = state["user_id"]
            try:
                days = int(text)
            except ValueError:
                await message.reply_text("❌ Days must be an integer (0 = permanent).")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            doc = await db.set_user_premium(uid, enabled=True, days=(None if days <= 0 else days))
            if doc:
                usage = await db.get_daily_usage(uid)
                await message.reply_text(
                    format_user_detail_text(doc, usage),
                    reply_markup=admin_user_detail_keyboard(doc),
                )

        elif kind == "adm_prem_grant":
            parts = text.split()
            try:
                uid = int(parts[0])
                days = int(parts[1]) if len(parts) > 1 else 30
            except ValueError:
                await message.reply_text("❌ Format: <code>user_id days</code>")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            await db.ensure_user(uid)
            doc = await db.set_user_premium(uid, enabled=True, days=(None if days <= 0 else days))
            await message.reply_text(f"💎 Premium granted to <code>{uid}</code> ({'Permanent' if days <= 0 else f'{days} days'}).")

        elif kind == "adm_prem_revoke":
            try:
                uid = int(text)
            except ValueError:
                await message.reply_text("❌ Invalid User ID.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            await db.set_user_premium(uid, enabled=False)
            await message.reply_text(f"✅ Premium removed for <code>{uid}</code>.")

        elif kind in {"adm_grp_search", "adm_grp_askrm"}:
            try:
                gid = int(text)
            except ValueError:
                await message.reply_text("❌ Invalid Group ID.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            if kind == "adm_grp_askrm":
                await db.unauthorize_group(gid)
                await message.reply_text(f"🔴 Group <code>{gid}</code> unauthorized.")
            else:
                grp = await db.get_group(gid)
                if not grp:
                    await message.reply_text(f"❌ Group <code>{gid}</code> not found.")
                    return
                await message.reply_text(
                    format_group_settings_text(grp),
                    reply_markup=admin_groups_keyboard(is_in_group=False),
                )

        elif kind == "adm_fsub_add":
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            segs = [x.strip() for x in text.split("|")]
            raw_cid = segs[0]
            try:
                cid: int | str = int(raw_cid)
            except ValueError:
                cid = raw_cid if raw_cid.startswith("@") else f"@{raw_cid}"
            invite_url = segs[1] if len(segs) > 1 else ""
            label = segs[2] if len(segs) > 2 else ""
            title = raw_cid
            try:
                chat_obj = await client.get_chat(cid)
                title = chat_obj.title or raw_cid
                if not invite_url and getattr(chat_obj, "username", None):
                    invite_url = f"https://t.me/{chat_obj.username}"
                elif not invite_url and getattr(chat_obj, "invite_link", None):
                    invite_url = chat_obj.invite_link
            except Exception:
                pass
            await db.add_force_sub_channel(cid, title, invite_url, message.from_user.id, button_label=label)
            s = await db.get_admin_settings()
            channels = await db.list_force_sub_channels(group_id=None)
            await message.reply_text(
                f"✅ Channel added!\n\n" + format_fsub_text(s, channels),
                reply_markup=admin_fsub_keyboard(bool((s.get("force_subscription_settings") or {}).get("enabled"))),
            )

        elif kind == "adm_fsub_rm":
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            try:
                cid_rm: int | str = int(text)
            except ValueError:
                cid_rm = text if text.startswith("@") else f"@{text}"
            ok = await db.remove_force_sub_channel(cid_rm)
            await message.reply_text("✅ Channel removed." if ok else "❌ Channel not found.")

        elif kind == "adm_fsub_msg":
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            s = await db.get_admin_settings()
            fcfg = dict(s.get("force_subscription_settings") or {})
            fcfg["message"] = text
            await db.update_admin_settings({"force_subscription_settings": fcfg})
            await message.reply_text("✅ Force subscription message updated.")

        elif kind == "adm_enc":
            field = state["field"]
            val: object = text
            if field in {"default_crf", "max_ffmpeg_processes", "concurrent_job_limit", "max_encoding_duration"}:
                try:
                    val = int(text)
                except ValueError:
                    await message.reply_text("❌ Expected an integer.")
                    return
            elif field == "default_codec":
                val = normalize_video_codec(text)
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            s = await db.update_admin_settings({field: val})
            await message.reply_text("✅ Global encoding config updated.")
            try:
                await client.edit_message_text(
                    message.chat.id,
                    state["msg_id"],
                    format_admin_encoding_text(s),
                    reply_markup=admin_encoding_keyboard(s),
                )
            except Exception:
                pass

        elif kind == "adm_role":
            act = state["action"]
            try:
                uid = int(text)
            except ValueError:
                await message.reply_text("❌ Invalid User ID.")
                return
            await clear_awaiting_input(message.from_user.id, message.chat.id)
            if act == "add":
                await db.upsert_admin(uid, state["role"], message.from_user.id)
                await message.reply_text(f"✅ Added <code>{uid}</code> as <b>{state['role']}</b>.")
            else:
                ok = await db.remove_admin(uid)
                await message.reply_text("✅ Admin removed." if ok else "❌ Could not remove admin (cannot remove owner).")
            txt, kb = await build_roles_view()
            try:
                await client.edit_message_text(message.chat.id, state["msg_id"], txt, reply_markup=kb)
            except Exception:
                pass


async def _refresh_job_menu(client: Client, chat_id: int, msg_id: int | None, job_id: str, view: str) -> None:
    if not msg_id:
        return
    try:
        text, kb = await render_encoding_view(job_id, view=view)
        await client.edit_message_text(chat_id, msg_id, text, reply_markup=kb)
    except Exception:
        pass
