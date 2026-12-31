"""
/settings command and personal persistent user settings callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.settings import user_settings_keyboard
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
from utils.formatting import escape_html, safe_edit_text
from utils.permissions import check_user_not_banned


def _format_user_settings_text(us: dict) -> str:
    wm = us.get("watermark_pref") or {}
    aspect_disp = "16:9" if normalize_aspect_ratio(us.get("aspect_ratio")) == "16:9" else "Source"
    rf_val = normalize_reframe(us.get("reframe"))
    reframe_disp = "Pass (Preset Default)" if rf_val == "pass" else rf_val
    thumb_disp = "Custom Saved ✓" if str(us.get("custom_thumb_file_id") or "").strip() else "Auto (Video Frame)"
    return (
        "⚙️ <b>PERSONAL ENCODING SETTINGS</b>\n\n"
        f"• Default Codec: <code>{escape_html(str(us.get('default_codec', 'libx264')))}</code> | "
        f"Format: <code>{escape_html(str(us.get('default_format', 'mp4')).upper())}</code>\n"
        f"• Default CRF: <code>{us.get('default_crf', 23)}</code> | "
        f"Preset: <code>{escape_html(str(us.get('default_preset', 'medium')))}</code>\n"
        f"• Default Resolution: <code>{escape_html(str(us.get('default_resolution', 'original')))}</code> | "
        f"Aspect: <code>{aspect_disp}</code> | Reframe: <code>{reframe_disp}</code>\n"
        f"• Audio: <code>{escape_html(str(us.get('default_audio_codec', 'aac')))}</code> | "
        f"<code>{escape_html(str(us.get('audio_bitrate', '128k')))}</code> | "
        f"<code>{escape_html(str(us.get('audio_channels', 'stereo')))}</code> | "
        f"<code>{us.get('sample_rate', 48000)}Hz</code>\n"
        f"• Force Subtitle: <code>{'ON' if us.get('force_subtitle') else 'OFF'}</code> "
        f"(Lang: <code>{escape_html(str(us.get('preferred_sub_lang', 'eng')))}</code>)\n"
        f"• Remove Metadata: <code>{'ON' if us.get('remove_metadata') else 'OFF'}</code> | "
        f"Auto Watermark: <code>{'ON' if wm.get('enabled') else 'OFF'}</code>\n"
        f"• Thumbnail: <code>{thumb_disp}</code> | "
        f"Auto Encode: <code>{'ON' if us.get('auto_encode') else 'OFF'}</code> | "
        f"Notifications: <code>{'ON' if us.get('notify_pref', True) else 'OFF'}</code>\n\n"
        "<i>Reframe = reference frames (Pass uses preset default and is best for compatibility; 4/8/16 compress slightly better but are slower).</i>"
    )


def register_settings_handlers(app: Client) -> None:
    @app.on_message(filters.command("settings"))
    async def cmd_settings(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        doc = await db.ensure_user(user.id, user.username, user.first_name)
        us = doc.get("user_settings") or {}
        await message.reply_text(
            _format_user_settings_text(us),
            reply_markup=user_settings_keyboard(us),
        )

    @app.on_callback_query(filters.regex(r"^uset:"))
    async def cb_user_settings(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        user = query.from_user
        doc = await db.ensure_user(user.id, user.username, user.first_name)
        us = dict(doc.get("user_settings") or {})
        parts = query.data.split(":")
        action = parts[1]

        if action == "vc":
            prev_norm = normalize_video_codec(us.get("default_codec", "libx264"))
            new_norm = normalize_video_codec(parts[2])
            updates = {"default_codec": parts[2]}
            if new_norm in AV1_CODECS and prev_norm not in AV1_CODECS:
                if int(us.get("default_crf", 23)) <= 30:
                    updates["default_crf"] = DEFAULT_AV1_CRF
                if new_norm == "libsvtav1" and str(us.get("default_preset", "medium")) == "medium":
                    updates["default_preset"] = DEFAULT_AV1_PRESET
            elif new_norm not in AV1_CODECS and prev_norm in AV1_CODECS:
                if int(us.get("default_crf", 45)) >= 35:
                    updates["default_crf"] = 23
                updates["default_preset"] = resolve_standard_preset(us.get("default_preset"))
            us = (await db.update_user_settings(user.id, updates))["user_settings"]
        elif action == "fmt":
            us = (await db.update_user_settings(user.id, {"default_format": parts[2]}))["user_settings"]
        elif action == "crf":
            us = (await db.update_user_settings(user.id, {"default_crf": int(parts[2])}))["user_settings"]
        elif action == "pre":
            us = (await db.update_user_settings(user.id, {"default_preset": parts[2]}))["user_settings"]
        elif action == "res":
            us = (await db.update_user_settings(user.id, {"default_resolution": parts[2]}))["user_settings"]
        elif action == "arcycle":
            cur = normalize_aspect_ratio(us.get("aspect_ratio"))
            nxt = "16:9" if cur == "source" else "source"
            us = (await db.update_user_settings(user.id, {"aspect_ratio": nxt}))["user_settings"]
        elif action == "rfcycle":
            cur = normalize_reframe(us.get("reframe"))
            idx = REFRAME_OPTIONS.index(cur) if cur in REFRAME_OPTIONS else 0
            nxt = REFRAME_OPTIONS[(idx + 1) % len(REFRAME_OPTIONS)]
            us = (await db.update_user_settings(user.id, {"reframe": nxt}))["user_settings"]
        elif action == "rfinfo":
            await query.answer(REFRAME_ALERT_TEXT, show_alert=True)
            return
        elif action == "ac":
            us = (await db.update_user_settings(user.id, {"default_audio_codec": parts[2]}))["user_settings"]
        elif action == "chcycle":
            cycle = ["mono", "stereo", "5.1"]
            cur = us.get("audio_channels", "stereo")
            nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "stereo"
            us = (await db.update_user_settings(user.id, {"audio_channels": nxt}))["user_settings"]
        elif action == "srcycle":
            cycle = [44100, 48000, 96000]
            cur = int(us.get("sample_rate", 48000))
            nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else 48000
            us = (await db.update_user_settings(user.id, {"sample_rate": nxt}))["user_settings"]
        elif action == "tog":
            key = parts[2]
            if key in {"force_subtitle", "remove_metadata", "auto_encode", "notify_pref"}:
                us = (await db.update_user_settings(user.id, {key: not bool(us.get(key))}))["user_settings"]
        elif action == "togwm":
            wm = dict(us.get("watermark_pref") or {})
            wm["enabled"] = not bool(wm.get("enabled", False))
            us = (await db.update_user_settings(user.id, {"watermark_pref": wm}))["user_settings"]
        elif action == "delthumb":
            us = (await db.update_user_settings(user.id, {"custom_thumb_file_id": ""}))["user_settings"]
            await query.answer("Custom thumbnail cleared ✓")
        elif action == "viewthumb":
            fid = str(us.get("custom_thumb_file_id") or "").strip()
            if not fid:
                await query.answer("No saved custom thumbnail.", show_alert=True)
                return
            await query.answer()
            try:
                await query.message.reply_photo(fid, caption="🖼️ <b>Your Saved Default Thumbnail</b>")
            except Exception:
                await query.message.reply_document(fid, caption="🖼️ <b>Your Saved Default Thumbnail</b>")
            return
        elif action == "reset":
            us = (await db.reset_user_settings(user.id))["user_settings"]
            await query.answer("🔄 Settings reset to defaults.", show_alert=True)
            await safe_edit_text(
                query.message,
                _format_user_settings_text(us),
                reply_markup=user_settings_keyboard(us),
            )
            return
        elif action == "ask":
            field = parts[2]
            if field == "thumb":
                await set_awaiting_input(
                    user.id,
                    query.message.chat.id,
                    {"kind": "uset_thumb", "msg_id": query.message.id},
                )
                await query.answer()
                await query.message.reply_text(
                    "🖼️ Send the photo or image document (PNG/JPG) to save as your default thumbnail: (or /cancel_input)",
                    reply_markup=prompt_reply_markup(query.message),
                )
                return
            v_codec = normalize_video_codec(us.get("default_codec", "libx264"))
            max_crf = 63 if v_codec in AV1_CODECS else 51
            sample_crf = DEFAULT_AV1_CRF if v_codec in AV1_CODECS else 21
            prompts = {
                "crf": (
                    f"Send a default CRF value between 0 and {max_crf} (e.g. <code>{sample_crf}</code>), "
                    f"or use <code>/crf {sample_crf}</code>:"
                ),
                "abr": "Send default audio bitrate (e.g. <code>128k</code>, <code>192k</code>, <code>320k</code>):",
                "sublang": "Send preferred subtitle language code (e.g. <code>eng</code>, <code>spa</code>, <code>jpn</code>):",
            }
            await set_awaiting_input(
                user.id,
                query.message.chat.id,
                {"kind": "uset", "field": field, "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                f"✏️ {prompts.get(field, 'Send new value:')} (Send /cancel_input to abort)",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        await query.answer("Saved ✓")
        try:
            await query.message.edit_text(
                _format_user_settings_text(us),
                reply_markup=user_settings_keyboard(us),
            )
        except Exception:
            pass
