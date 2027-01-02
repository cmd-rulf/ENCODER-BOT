"""
Admin user management: /users and adm:usr:* callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.admin import admin_user_detail_keyboard, admin_users_keyboard
from keyboards.styles import STYLE_PRIMARY, styled_button
from utils.formatting import escape_html, format_bytes, format_datetime, safe_edit_text
from utils.permissions import has_admin_permission


def format_user_detail_text(user_doc: dict, usage: dict) -> str:
    stats = user_doc.get("stats") or {}
    prem = "💎 Premium" if user_doc.get("premium_status") else "🆓 Free"
    exp = (
        "Permanent ♾️"
        if (user_doc.get("premium_status") and not user_doc.get("premium_expiry"))
        else format_datetime(user_doc.get("premium_expiry"))
    )
    return (
        f"👤 <b>USER DETAILS</b>\n\n"
        f"🆔 <b>ID:</b> <code>{user_doc['user_id']}</code>\n"
        f"📛 <b>Name:</b> {escape_html(user_doc.get('first_name'))} "
        f"(@{escape_html(user_doc.get('username') or 'none')})\n"
        f"🏷️ <b>Tier:</b> {prem} (Exp: {exp})\n"
        f"🚫 <b>Banned:</b> {'YES' if user_doc.get('banned') else 'NO'}\n"
        f"📅 <b>Registered:</b> {format_datetime(user_doc.get('registered_at'))}\n"
        f"🕒 <b>Last Active:</b> {format_datetime(user_doc.get('last_active'))}\n\n"
        f"📊 <b>Today's Usage:</b> {usage.get('accepted_jobs', 0)} accepted | "
        f"{usage.get('completed_jobs', 0)} done | {usage.get('failed_jobs', 0)} failed\n"
        f"🎬 <b>Total Encoded:</b> {stats.get('encoded_count', 0)} | "
        f"💾 <b>Saved:</b> {format_bytes(stats.get('bytes_saved', 0))}"
    )


def register_admin_users(app: Client) -> None:
    @app.on_message(filters.command("users"))
    async def cmd_users(client: Client, message: Message) -> None:
        if not message.from_user or not await has_admin_permission(message.from_user.id, "manage_users"):
            await message.reply_text("⛔ Permission denied.")
            return
        total = await db.count_users({})
        banned = await db.count_users({"banned": True})
        await message.reply_text(
            f"👥 <b>USER MANAGEMENT</b>\n\nTotal Registered: <b>{total}</b> | Banned: <b>{banned}</b>",
            reply_markup=admin_users_keyboard(),
        )

    @app.on_callback_query(filters.regex(r"^adm:users$"))
    async def cb_admin_users_home(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_users"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        total = await db.count_users({})
        banned = await db.count_users({"banned": True})
        await query.answer()
        await safe_edit_text(
            query.message,
            f"👥 <b>USER MANAGEMENT</b>\n\nTotal Registered: <b>{total}</b> | Banned: <b>{banned}</b>",
            reply_markup=admin_users_keyboard(),
        )

    @app.on_callback_query(filters.regex(r"^adm:usr:"))
    async def cb_admin_user_action(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_users"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        parts = query.data.split(":")
        action = parts[2]

        if action == "search":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_usr_search", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "🔍 Send the Telegram User ID to inspect: (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        if action in {"list", "banned"}:
            page = int(parts[3])
            filt = {"banned": True} if action == "banned" else {}
            users = await db.list_users(filt, skip=page * 10, limit=10)
            rows = [
                [
                    styled_button(
                        f"{'🚫' if u.get('banned') else '💎' if u.get('premium_status') else '👤'} "
                        f"{u.get('first_name', 'User')} ({u['user_id']})",
                        callback_data=f"adm:usr:view:{u['user_id']}",
                    )
                ]
                for u in users
            ]
            nav = []
            if page > 0:
                nav.append(styled_button("⬅️ Prev", callback_data=f"adm:usr:{action}:{page-1}"))
            if len(users) == 10:
                nav.append(styled_button("Next ➡️", callback_data=f"adm:usr:{action}:{page+1}"))
            if nav:
                rows.append(nav)
            rows.append([styled_button("⬅️ Back", callback_data="adm:users", style=STYLE_PRIMARY)])
            await query.answer()
            await safe_edit_text(
                query.message,
                f"📋 <b>{'BANNED' if action == 'banned' else 'RECENT'} USERS (Page {page+1})</b>",
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return

        uid = int(parts[3])
        if action == "view":
            doc = await db.get_user(uid)
            if not doc:
                await query.answer("User not found.", show_alert=True)
                return
            usage = await db.get_daily_usage(uid)
            await query.answer()
            await safe_edit_text(
                query.message,
                format_user_detail_text(doc, usage),
                reply_markup=admin_user_detail_keyboard(doc),
            )
            return

        if action in {"ban", "unban"}:
            doc = await db.set_user_ban(uid, banned=(action == "ban"))
            if not doc:
                await query.answer("User not found.", show_alert=True)
                return
            usage = await db.get_daily_usage(uid)
            await query.answer(f"User {'banned' if action == 'ban' else 'unbanned'}.")
            await safe_edit_text(
                query.message,
                format_user_detail_text(doc, usage),
                reply_markup=admin_user_detail_keyboard(doc),
            )
            return

        if action in {"addprem30", "rmprem", "premperm", "premext30"}:
            if not await has_admin_permission(query.from_user.id, "manage_premium"):
                await query.answer("⛔ Missing manage_premium permission.", show_alert=True)
                return
            if action == "addprem30":
                doc = await db.set_user_premium(uid, enabled=True, days=30)
            elif action == "rmprem":
                doc = await db.set_user_premium(uid, enabled=False)
            elif action == "premperm":
                doc = await db.set_user_premium(uid, enabled=True, days=None)
            else:
                doc = await db.set_user_premium(uid, enabled=True, days=30, extend=True)
            if not doc:
                await query.answer("User not found.", show_alert=True)
                return
            usage = await db.get_daily_usage(uid)
            await query.answer("Membership updated ✓")
            await safe_edit_text(
                query.message,
                format_user_detail_text(doc, usage),
                reply_markup=admin_user_detail_keyboard(doc),
            )
            return

        if action == "premcustom":
            if not await has_admin_permission(query.from_user.id, "manage_premium"):
                await query.answer("⛔ Missing manage_premium permission.", show_alert=True)
                return
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_prem_days", "user_id": uid, "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                f"⏳ Send number of premium days for <code>{uid}</code> (0 = permanent, /cancel_input to abort):",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        if action == "rstquota":
            await db.reset_user_daily_usage(uid)
            doc = await db.get_user(uid)
            usage = await db.get_daily_usage(uid)
            await query.answer("Daily quota reset ✓", show_alert=True)
            if doc:
                await safe_edit_text(
                    query.message,
                    format_user_detail_text(doc, usage),
                    reply_markup=admin_user_detail_keyboard(doc),
                )
            return

        if action == "act":
            jobs = await db.list_jobs({"user_id": uid}, sort_dir=-1, limit=10)
            lines = [f"📜 <b>RECENT ACTIVITY FOR</b> <code>{uid}</code>\n"]
            if not jobs:
                lines.append("No job history recorded.")
            for j in jobs:
                lines.append(
                    f"• <code>{j['job_id']}</code> | {j['status'].upper()} | "
                    f"<code>{escape_html(j.get('file_name', 'media'))}</code>"
                )
            await query.answer()
            await safe_edit_text(
                query.message,
                "\n".join(lines),
                reply_markup=InlineKeyboardMarkup(
                    [[styled_button("⬅️ Back to User", callback_data=f"adm:usr:view:{uid}", style=STYLE_PRIMARY)]]
                ),
            )
