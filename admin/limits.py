"""
Dynamic Free & Premium limits management: /limits and adm:lim:* callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.admin import admin_limits_keyboard
from keyboards.styles import STYLE_PRIMARY, STYLE_SUCCESS, choice_style, styled_button, toggle_style
from utils.formatting import safe_edit_text
from utils.permissions import has_admin_permission


def format_limits_text(s: dict) -> str:
    dur = int(s.get("free_max_duration_sec", 0) or 0)
    dur_str = f"{dur}s" if dur > 0 else "Unlimited"
    return (
        f"⚖️ <b>DYNAMIC FREE &amp; PREMIUM LIMITS</b>\n\n"
        f"<b>Free (Normal) User Tier:</b>\n"
        f"• Max File Size: <b>{s.get('free_file_size_limit', 1800)} MB</b>\n"
        f"• Daily Jobs: <b>{s.get('free_daily_limit', 5)}</b> | "
        f"Concurrent (Tasks at once): <b>{s.get('free_concurrent_limit', 1)}</b> | "
        f"Batch: <b>{s.get('free_batch_limit', 5)}</b> | "
        f"Merge: <b>{s.get('free_max_merge_files', 5)}</b>\n"
        f"• Max Video Duration: <b>{dur_str}</b>\n"
        f"• Codecs: <code>{', '.join(s.get('free_allowed_codecs', []))}</code> | "
        f"Formats: <code>{', '.join(s.get('free_allowed_formats', []))}</code>\n"
        f"• Functions: DDL {'🟢' if s.get('free_allow_ddl', True) else '🔴'} | "
        f"Batch {'🟢' if s.get('free_allow_batch', True) else '🔴'} | "
        f"Merge {'🟢' if s.get('free_allow_merge', True) else '🔴'} | "
        f"/af {'🟢' if s.get('free_allow_af', True) else '🔴'} | "
        f"Subs {'🟢' if s.get('free_allow_subtitles', True) else '🔴'}\n"
        f"  WM {'🟢' if s.get('free_allow_watermark', True) else '🔴'} | "
        f"Meta {'🟢' if s.get('free_allow_metadata', True) else '🔴'} | "
        f"Adv {'🟢' if s.get('free_allow_advanced', False) else '🔴'} | "
        f"10-bit {'🟢' if s.get('free_allow_10bit', False) else '🔴'} | "
        f"CustomRes {'🟢' if s.get('free_allow_custom_res', False) else '🔴'}\n\n"
        f"<b>Premium Tier:</b>\n"
        f"• Max File Size: <b>{s.get('premium_file_size_limit', 1800)} MB</b>\n"
        f"• Daily Jobs: <b>{s.get('premium_daily_limit', 0) or 'Unlimited'}</b> | "
        f"Concurrent: <b>{s.get('premium_concurrent_limit', 2)}</b> | "
        f"Batch: <b>{s.get('premium_batch_limit', 10)}</b> | "
        f"Merge: <b>{s.get('premium_max_merge_files', 10)}</b>"
    )


FREE_FUNCTION_FLAGS = [
    ("free_allow_ddl", "Direct URL (/ddl)"),
    ("free_allow_batch", "Batch (/batch)"),
    ("free_allow_merge", "Merge Files (/merge)"),
    ("free_allow_af", "Audio Tracks (/af)"),
    ("free_allow_subtitles", "Subtitles"),
    ("free_allow_watermark", "Watermark"),
    ("free_allow_metadata", "Metadata"),
    ("free_allow_advanced", "Advanced Settings"),
    ("free_allow_10bit", "10-bit Encoding"),
    ("free_allow_custom_res", "Custom Resolution"),
]


def _free_functions_keyboard(s: dict) -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(FREE_FUNCTION_FLAGS), 2):
        pair = FREE_FUNCTION_FLAGS[i : i + 2]
        row = []
        for key, label in pair:
            enabled = bool(s.get(key, key not in {"free_allow_advanced", "free_allow_10bit", "free_allow_custom_res"}))
            row.append(
                styled_button(
                    f"{'🟢' if enabled else '🔴'} {label}",
                    callback_data=f"adm:lim:tfn:{key}",
                    style=toggle_style(enabled, STYLE_SUCCESS, None),
                )
            )
        rows.append(row)
    rows.append([styled_button("⬅️ Back to Limits", callback_data="adm:lim", style=STYLE_PRIMARY)])
    return InlineKeyboardMarkup(rows)


def _free_options_keyboard(s: dict) -> InlineKeyboardMarkup:
    codecs = s.get("free_allowed_codecs", ["libx264", "libx265", "libsvtav1"])
    fmts = s.get("free_allowed_formats", ["mp4", "mkv", "avi"])
    res_list = s.get("free_allowed_resolutions", ["original", "1080p", "720p", "540p", "480p", "360p"])
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"{'✓ ' if 'libx264' in codecs else ''}H.264",
                    callback_data="adm:lim:tcdc:libx264",
                    style=choice_style("libx264" in codecs),
                ),
                styled_button(
                    f"{'✓ ' if 'libx265' in codecs else ''}H.265",
                    callback_data="adm:lim:tcdc:libx265",
                    style=choice_style("libx265" in codecs),
                ),
                styled_button(
                    f"{'✓ ' if 'libsvtav1' in codecs else ''}AV1",
                    callback_data="adm:lim:tcdc:libsvtav1",
                    style=choice_style("libsvtav1" in codecs),
                ),
            ],
            [
                styled_button(
                    f"{'✓ ' if 'mp4' in fmts else ''}MP4",
                    callback_data="adm:lim:tfmt:mp4",
                    style=choice_style("mp4" in fmts),
                ),
                styled_button(
                    f"{'✓ ' if 'mkv' in fmts else ''}MKV",
                    callback_data="adm:lim:tfmt:mkv",
                    style=choice_style("mkv" in fmts),
                ),
                styled_button(
                    f"{'✓ ' if 'avi' in fmts else ''}AVI",
                    callback_data="adm:lim:tfmt:avi",
                    style=choice_style("avi" in fmts),
                ),
            ],
            [
                styled_button(
                    f"{'✓ ' if r in res_list else ''}{r}",
                    callback_data=f"adm:lim:tres:{r}",
                    style=choice_style(r in res_list),
                )
                for r in ["original", "1080p", "720p"]
            ],
            [
                styled_button(
                    f"{'✓ ' if r in res_list else ''}{r}",
                    callback_data=f"adm:lim:tres:{r}",
                    style=choice_style(r in res_list),
                )
                for r in ["540p", "480p", "360p"]
            ],
            [styled_button("⬅️ Back to Limits", callback_data="adm:lim", style=STYLE_PRIMARY)],
        ]
    )


def register_admin_limits(app: Client) -> None:
    @app.on_message(filters.command("limits"))
    async def cmd_limits(client: Client, message: Message) -> None:
        if not message.from_user or not await has_admin_permission(message.from_user.id, "manage_limits"):
            await message.reply_text("⛔ Permission denied.")
            return
        s = await db.get_admin_settings()
        await message.reply_text(format_limits_text(s), reply_markup=admin_limits_keyboard(s))

    @app.on_callback_query(filters.regex(r"^adm:lim$"))
    async def cb_limits_home(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_limits"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        s = await db.get_admin_settings()
        await query.answer()
        await safe_edit_text(query.message, format_limits_text(s), reply_markup=admin_limits_keyboard(s))

    @app.on_callback_query(filters.regex(r"^adm:lim:"))
    async def cb_limits_action(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_limits"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        parts = query.data.split(":")
        action = parts[2]
        s = await db.get_admin_settings()

        if action == "ask":
            field = parts[3]
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_lim", "field": field, "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                f"✏️ Send new integer value for <code>{field}</code> (0 = unlimited where applicable, /cancel_input to abort):",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        if action == "freefuncs":
            await query.answer()
            await safe_edit_text(
                query.message,
                "🎛️ <b>FREE (NORMAL) USER FUNCTION LIMITS</b>\n\n"
                "Toggle which features normal (non-premium) users are permitted to use:",
                reply_markup=_free_functions_keyboard(s),
            )
            return

        if action == "tfn":
            key = parts[3]
            if key not in {k for k, _ in FREE_FUNCTION_FLAGS}:
                await query.answer("Invalid option.", show_alert=True)
                return
            default_val = key not in {"free_allow_advanced", "free_allow_10bit", "free_allow_custom_res"}
            new_val = not bool(s.get(key, default_val))
            s = await db.update_admin_settings({key: new_val})
            await query.answer("Updated ✓")
            await safe_edit_text(
                query.message,
                "🎛️ <b>FREE (NORMAL) USER FUNCTION LIMITS</b>\n\n"
                "Toggle which features normal (non-premium) users are permitted to use:",
                reply_markup=_free_functions_keyboard(s),
            )
            return

        if action == "freeopts":
            await query.answer()
            await safe_edit_text(
                query.message,
                "🎬 <b>FREE TIER ALLOWED OPTIONS</b>",
                reply_markup=_free_options_keyboard(s),
            )
            return

        if action == "tcdc":
            c = parts[3]
            cur = list(s.get("free_allowed_codecs", ["libx264", "libx265", "libsvtav1"]))
            if c in cur and len(cur) > 1:
                cur.remove(c)
            elif c not in cur:
                cur.append(c)
            s = await db.update_admin_settings({"free_allowed_codecs": cur})
        elif action == "tfmt":
            f = parts[3]
            cur = list(s.get("free_allowed_formats", ["mp4", "mkv", "avi"]))
            if f in cur and len(cur) > 1:
                cur.remove(f)
            elif f not in cur:
                cur.append(f)
            s = await db.update_admin_settings({"free_allowed_formats": cur})
        elif action == "tres":
            r = parts[3]
            cur = list(s.get("free_allowed_resolutions", ["original", "1080p", "720p", "540p", "480p", "360p"]))
            if r in cur and len(cur) > 1:
                cur.remove(r)
            elif r not in cur:
                cur.append(r)
            s = await db.update_admin_settings({"free_allowed_resolutions": cur})

        await query.answer("Updated ✓")
        await safe_edit_text(
            query.message,
            "🎬 <b>FREE TIER ALLOWED OPTIONS</b>",
            reply_markup=_free_options_keyboard(s),
        )
