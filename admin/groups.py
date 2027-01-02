"""
Admin group management menu callbacks (adm:grp*).
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup

from database import db
from handlers.group import format_group_settings_text
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.admin import admin_groups_keyboard
from keyboards.groups import group_settings_keyboard
from keyboards.styles import STYLE_DANGER, STYLE_PRIMARY, styled_button
from utils.formatting import escape_html, format_datetime, safe_edit_text
from utils.permissions import has_admin_permission


def register_admin_groups(app: Client) -> None:
    @app.on_callback_query(filters.regex(r"^adm:grp$"))
    async def cb_admin_groups_home(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_groups"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        total = await db.count_groups(authorized_only=True)
        in_grp = query.message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        await query.answer()
        await safe_edit_text(
            query.message,
            f"🏢 <b>GROUP MANAGEMENT</b>\n\nTotal Authorized Groups: <b>{total}</b>",
            reply_markup=admin_groups_keyboard(is_in_group=in_grp),
        )

    @app.on_callback_query(filters.regex(r"^adm:grp:"))
    async def cb_admin_groups_action(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_groups"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        parts = query.data.split(":")
        action = parts[2]

        if action == "authcur":
            if query.message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
                await query.answer("Run inside a group.", show_alert=True)
                return
            grp = await db.authorize_group(
                query.message.chat.id,
                query.message.chat.title or f"Group {query.message.chat.id}",
                query.from_user.id,
            )
            await query.answer("Current group authorized ✓", show_alert=True)
            await safe_edit_text(
                query.message,
                f"✅ Authorized <b>{escape_html(grp.get('group_title'))}</b> (<code>{grp['group_id']}</code>)",
                reply_markup=admin_groups_keyboard(is_in_group=True),
            )
            return

        if action == "list":
            page = int(parts[3])
            groups = await db.list_authorized_groups(skip=page * 10, limit=10)
            rows = [
                [
                    styled_button(
                        f"🏢 {g.get('group_title', 'Group')[:28]} ({g['group_id']})",
                        callback_data=f"adm:grp:view:{g['group_id']}",
                    )
                ]
                for g in groups
            ]
            nav = []
            if page > 0:
                nav.append(styled_button("⬅️ Prev", callback_data=f"adm:grp:list:{page-1}"))
            if len(groups) == 10:
                nav.append(styled_button("Next ➡️", callback_data=f"adm:grp:list:{page+1}"))
            if nav:
                rows.append(nav)
            rows.append([styled_button("⬅️ Back", callback_data="adm:grp", style=STYLE_PRIMARY)])
            await query.answer()
            await safe_edit_text(
                query.message,
                f"📋 <b>AUTHORIZED GROUPS (Page {page+1})</b>",
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return

        if action == "view":
            gid = int(parts[3])
            grp = await db.get_group(gid)
            if not grp:
                await query.answer("Group not found.", show_alert=True)
                return
            await query.answer()
            await safe_edit_text(
                query.message,
                format_group_settings_text(grp) + f"\n\n📅 Auth Date: {format_datetime(grp.get('authorized_at'))}",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            styled_button("⚙️ Edit Group Settings", callback_data=f"adm:grp:edit:{gid}", style=STYLE_PRIMARY),
                            styled_button("🗑️ Unauthorize", callback_data=f"adm:grp:unauth:{gid}", style=STYLE_DANGER),
                        ],
                        [styled_button("⬅️ Back", callback_data="adm:grp:list:0", style=STYLE_PRIMARY)],
                    ]
                ),
            )
            return

        if action == "edit":
            gid = int(parts[3])
            grp = await db.get_group(gid)
            if not grp:
                await query.answer("Group not found.", show_alert=True)
                return
            await query.answer()
            await safe_edit_text(
                query.message,
                format_group_settings_text(grp),
                reply_markup=group_settings_keyboard(gid, grp.get("group_settings", {})),
            )
            return

        if action == "unauth":
            gid = int(parts[3])
            await db.unauthorize_group(gid)
            await query.answer("Group removed from authorized list.", show_alert=True)
            await safe_edit_text(
                query.message,
                f"🔴 Group <code>{gid}</code> unauthorized.",
                reply_markup=admin_groups_keyboard(is_in_group=False),
            )
            return

        if action in {"search", "askrm"}:
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": f"adm_grp_{action}", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                "✏️ Send the Telegram Group ID (e.g. <code>-1001234567890</code>): (or /cancel_input)",
                reply_markup=prompt_reply_markup(query.message),
            )
            return

        if action == "stats":
            total_auth = await db.count_groups(authorized_only=True)
            total_all = await db.count_groups(authorized_only=False)
            assert db.db is not None
            grp_jobs = await db.db.jobs.count_documents({"group_id": {"$ne": None}})
            grp_done = await db.db.jobs.count_documents({"group_id": {"$ne": None}, "status": "completed"})
            await query.answer()
            await safe_edit_text(
                query.message,
                f"📊 <b>GROUP STATISTICS</b>\n\n"
                f"• Authorized Groups: <b>{total_auth}</b> (Total tracked: {total_all})\n"
                f"• Total Group Jobs: <b>{grp_jobs}</b>\n"
                f"• Completed Group Jobs: <b>{grp_done}</b>",
                reply_markup=InlineKeyboardMarkup([[styled_button("⬅️ Back", callback_data="adm:grp", style=STYLE_PRIMARY)]]),
            )
