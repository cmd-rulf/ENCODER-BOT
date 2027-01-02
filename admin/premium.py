"""
Admin premium membership management (adm:prem*).
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.styles import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS, styled_button
from utils.formatting import escape_html, format_datetime, safe_edit_text
from utils.permissions import has_admin_permission


def register_admin_premium(app: Client) -> None:
    @app.on_callback_query(filters.regex(r"^adm:prem$"))
    async def cb_premium_home(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_premium"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        prem_users = await db.list_users({"premium_status": True}, limit=20)
        total_prem = await db.count_users({"premium_status": True})
        lines = [f"💎 <b>PREMIUM MANAGEMENT ({total_prem})</b>\n"]
        if not prem_users:
            lines.append("No active premium users.")
        else:
            for u in prem_users[:15]:
                exp = "Permanent ♾️" if not u.get("premium_expiry") else format_datetime(u.get("premium_expiry"))
                lines.append(
                    f"• <code>{u['user_id']}</code> ({escape_html(u.get('first_name', 'User'))}) — {exp}"
                )
        kb = InlineKeyboardMarkup(
            [
                [
                    styled_button("➕ Grant / Extend Premium", callback_data="adm:prem:add", style=STYLE_SUCCESS),
                    styled_button("➖ Remove Premium", callback_data="adm:prem:rm", style=STYLE_DANGER),
                ],
                [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
            ]
        )
        await query.answer()
        await safe_edit_text(query.message, "\n".join(lines), reply_markup=kb)

    @app.on_callback_query(filters.regex(r"^adm:prem:(add|rm)$"))
    async def cb_premium_action(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_premium"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        act = query.data.split(":")[2]
        if act == "add":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_prem_grant", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "💎 Send <code>user_id days</code> (e.g. <code>123456789 30</code>, or <code>123456789 0</code> for permanent): (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
        else:
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_prem_revoke", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "✏️ Send the User ID to remove premium from: (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
