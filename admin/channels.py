"""
Force subscription channel management: /forcesub and adm:fsub* callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.admin import admin_fsub_keyboard
from keyboards.styles import STYLE_PRIMARY, styled_button
from utils.formatting import escape_html, safe_edit_text
from utils.permissions import has_admin_permission


def format_fsub_text(admin_settings: dict, channels: list[dict]) -> str:
    fcfg = admin_settings.get("force_subscription_settings") or {}
    enabled = bool(fcfg.get("enabled", False))
    lines = [
        f"📢 <b>FORCE SUBSCRIPTION MANAGEMENT</b>\n",
        f"• Status: <b>{'🟢 Enabled' if enabled else '🔴 Disabled'}</b>",
        f"• Required Channels: <b>{len(channels)}</b>\n",
    ]
    for idx, ch in enumerate(channels, start=1):
        lines.append(
            f"{idx}. <b>{escape_html(ch.get('channel_title', 'Channel'))}</b> "
            f"(<code>{ch['channel_id']}</code>) | Label: <code>{escape_html(ch.get('button_label', ''))}</code>"
        )
    return "\n".join(lines)


def register_admin_channels(app: Client) -> None:
    @app.on_message(filters.command("forcesub"))
    async def cmd_forcesub(client: Client, message: Message) -> None:
        if not message.from_user or not await has_admin_permission(message.from_user.id, "manage_channels"):
            await message.reply_text("⛔ Permission denied.")
            return
        s = await db.get_admin_settings()
        channels = await db.list_force_sub_channels(group_id=None)
        enabled = bool((s.get("force_subscription_settings") or {}).get("enabled", False))
        await message.reply_text(
            format_fsub_text(s, channels),
            reply_markup=admin_fsub_keyboard(enabled),
        )

    @app.on_callback_query(filters.regex(r"^adm:fsub$"))
    async def cb_fsub_home(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_channels"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        s = await db.get_admin_settings()
        channels = await db.list_force_sub_channels(group_id=None)
        enabled = bool((s.get("force_subscription_settings") or {}).get("enabled", False))
        await query.answer()
        await safe_edit_text(
            query.message,
            format_fsub_text(s, channels),
            reply_markup=admin_fsub_keyboard(enabled),
        )

    @app.on_callback_query(filters.regex(r"^adm:fsub:"))
    async def cb_fsub_action(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_channels"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        action = query.data.split(":")[2]
        s = await db.get_admin_settings()
        fcfg = dict(s.get("force_subscription_settings") or {})

        if action == "tog":
            fcfg["enabled"] = not bool(fcfg.get("enabled", False))
            s = await db.update_admin_settings({"force_subscription_settings": fcfg})
            channels = await db.list_force_sub_channels(group_id=None)
            await query.answer(f"Force Sub {'enabled' if fcfg['enabled'] else 'disabled'}.")
            await safe_edit_text(
                query.message,
                format_fsub_text(s, channels),
                reply_markup=admin_fsub_keyboard(fcfg["enabled"]),
            )
            return

        if action == "list":
            channels = await db.list_force_sub_channels(group_id=None)
            lines = ["📋 <b>REQUIRED CHANNELS</b>\n"]
            if not channels:
                lines.append("No channels added.")
            for ch in channels:
                lines.append(
                    f"• <b>{escape_html(ch.get('channel_title'))}</b> | "
                    f"ID: <code>{ch['channel_id']}</code>\n"
                    f"  Link: {escape_html(ch.get('invite_url', ''))}"
                )
            await query.answer()
            await safe_edit_text(
                query.message,
                "\n".join(lines),
                reply_markup=InlineKeyboardMarkup([[styled_button("⬅️ Back", callback_data="adm:fsub", style=STYLE_PRIMARY)]]),
                disable_web_page_preview=True,
            )
            return

        if action == "add":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_fsub_add", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "➕ Send channel info in one line:\n"
                "<code>channel_id | invite_url | button_label</code>\n"
                "Example: <code>-1001234567890 | https://t.me/+AbCdEf | Join Updates</code>\n"
                "(Make sure the bot is an admin in the channel! /cancel_input to abort)",
                reply_markup=prompt_reply_markup(query.message),
            )
        elif action == "rm":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_fsub_rm", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "➖ Send the Channel ID (or @username) to remove: (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
        elif action == "msg":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_fsub_msg", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "✏️ Send the new custom force-subscription prompt message (HTML allowed): (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
