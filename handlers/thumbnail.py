"""
Thumbnail management commands (/setthumb, /viewthumb, /delthumb) and per-job thumbnail callbacks (thb:*).
"""

from __future__ import annotations

import copy
from typing import Optional

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import (
    get_configuring_session,
    prompt_reply_markup,
    render_encoding_view,
    set_awaiting_input,
)
from keyboards.styles import STYLE_DANGER, styled_button
from utils.formatting import safe_edit_text
from utils.permissions import check_pm_access, check_user_not_banned, verify_callback_owner
from utils.validators import is_supported_image_filename


def extract_image_file_id(message: Optional[Message]) -> Optional[str]:
    """Returns a Telegram image file_id from a photo or image document message."""
    if not message:
        return None
    if message.photo:
        return message.photo.file_id
    if message.document and is_supported_image_filename(message.document.file_name, message.document.mime_type):
        return message.document.file_id
    return None


def register_thumbnail_handlers(app: Client) -> None:
    @app.on_message(filters.command("setthumb"))
    async def cmd_setthumb(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await check_pm_access(message):
            return
        user = message.from_user
        if not user:
            return
        await db.ensure_user(user.id, user.username, user.first_name)

        fid = extract_image_file_id(message) or extract_image_file_id(message.reply_to_message)
        if fid:
            await db.update_user_settings(user.id, {"custom_thumb_file_id": fid})
            await message.reply_text(
                "🖼️ <b>Custom thumbnail saved!</b>\n"
                "It will be applied automatically to your upcoming uploads (use /viewthumb or /delthumb anytime)."
            )
            return

        await set_awaiting_input(
            user.id,
            message.chat.id,
            {"kind": "uset_thumb"},
        )
        await message.reply_text(
            "🖼️ Send the photo or image document (PNG/JPG) you want to save as your default thumbnail: (or /cancel_input)",
            reply_markup=prompt_reply_markup(message),
        )

    @app.on_message(filters.command("viewthumb"))
    async def cmd_viewthumb(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        if not user:
            return
        doc = await db.ensure_user(user.id, user.username, user.first_name)
        fid = str((doc.get("user_settings") or {}).get("custom_thumb_file_id") or "").strip()
        if not fid:
            await message.reply_text(
                "🖼️ You have no saved custom thumbnail yet.\n"
                "Reply to any photo with /setthumb to save one!"
            )
            return
        kb = InlineKeyboardMarkup([[styled_button("🗑️ Delete Thumbnail", callback_data="thbusr:del", style=STYLE_DANGER)]])
        try:
            await message.reply_photo(
                fid,
                caption="🖼️ <b>Your Saved Default Thumbnail</b>",
                reply_markup=kb,
            )
        except Exception:
            await message.reply_document(
                fid,
                caption="🖼️ <b>Your Saved Default Thumbnail</b>",
                reply_markup=kb,
            )

    @app.on_message(filters.command(["delthumb", "rmthumb"]))
    async def cmd_delthumb(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        if not user:
            return
        await db.ensure_user(user.id, user.username, user.first_name)
        await db.update_user_settings(user.id, {"custom_thumb_file_id": ""})
        await message.reply_text("🗑️ Saved custom thumbnail removed. Uploads will use an automatic video frame.")

    @app.on_callback_query(filters.regex(r"^thbusr:del$"))
    async def cb_del_user_thumb(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        await db.update_user_settings(query.from_user.id, {"custom_thumb_file_id": ""})
        await query.answer("Thumbnail deleted ✓")
        try:
            await query.message.edit_caption("🗑️ <b>Saved thumbnail deleted.</b>")
        except Exception:
            await safe_edit_text(query.message, "🗑️ <b>Saved thumbnail deleted.</b>")

    @app.on_callback_query(filters.regex(r"^thb:"))
    async def cb_job_thumb(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        parts = query.data.split(":")
        action = parts[1]
        job_id = parts[2]
        job = await db.get_job(job_id)
        sess = get_configuring_session(job_id)
        if not job or not sess:
            await query.answer("Session expired.", show_alert=True)
            return
        if not await verify_callback_owner(query, job["user_id"]):
            return

        settings = copy.deepcopy(job.get("encoding_settings") or {})

        if action == "ask":
            await set_awaiting_input(
                job["user_id"],
                query.message.chat.id,
                {"kind": "job_thumb", "job_id": job_id, "msg_id": query.message.id, "view": "thumb"},
            )
            await query.answer()
            await query.message.reply_text(
                "🖼️ Send a photo or PNG/JPG image for this job's thumbnail: (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        if action == "mode":
            mode = parts[3] if len(parts) > 3 else "auto"
            settings["thumb_mode"] = "auto" if mode == "auto" else "custom"
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer(f"Thumbnail mode: {settings['thumb_mode']}")
        elif action == "clear":
            settings["custom_thumb_path"] = ""
            settings["custom_thumb_file_id"] = ""
            settings["thumb_mode"] = "auto"
            await db.update_job(job_id, {"encoding_settings": settings})
            await query.answer("Cleared job thumbnail ✓")

        text, kb = await render_encoding_view(job_id, view="thumb")
        await safe_edit_text(query.message, text, reply_markup=kb)
