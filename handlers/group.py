"""
Group authorization and administration handlers:
/authorize, /unauthorize, /groups, /groupsettings, /groupinfo, and gset:/gauth: callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.groups import group_settings_keyboard, unauthorize_confirm_keyboard
from keyboards.styles import STYLE_PRIMARY, STYLE_SUCCESS, styled_button, toggle_style
from utils.formatting import escape_html, format_datetime, safe_edit_reply_markup, safe_edit_text
from utils.permissions import (
    check_user_not_banned,
    has_admin_permission,
    is_bot_admin,
    is_group_admin,
)


ALL_GROUP_COMMANDS = ["encode", "dl", "ddl", "batch", "merge", "af"]


def format_group_settings_text(group_doc: dict) -> str:
    gs = group_doc.get("group_settings", {})
    return (
        f"🏢 <b>GROUP SETTINGS</b>\n\n"
        f"📌 <b>Group:</b> {escape_html(group_doc.get('group_title', ''))} "
        f"(<code>{group_doc['group_id']}</code>)\n"
        f"• Encoding: <code>{'Enabled' if gs.get('encoding_enabled', True) else 'Disabled'}</code>\n"
        f"• Delivery Mode: <code>{gs.get('delivery_mode', 'ask')}</code>\n"
        f"• Allowed Codecs: <code>{', '.join(gs.get('allowed_codecs', []))}</code>\n"
        f"• Allowed Formats: <code>{', '.join(gs.get('allowed_formats', []))}</code>\n"
        f"• Max File Size (MB): <code>{gs.get('max_file_size_mb') or 'Global'}</code>\n"
        f"• Daily Jobs / Member: <code>{gs.get('daily_jobs_per_member') or 'Global'}</code>\n"
        f"• Max Concurrent Group Jobs: <code>{gs.get('max_concurrent_jobs', 2)}</code>\n"
        f"• Max Batch Size: <code>{gs.get('max_batch_size') or 'Global'}</code>\n"
        f"• Group Force Sub: <code>{'ON' if gs.get('force_sub_enabled') else 'OFF'}</code>\n"
        f"• Allowed Commands: <code>{', '.join(gs.get('allowed_commands', ALL_GROUP_COMMANDS))}</code>"
    )


def register_group_handlers(app: Client) -> None:
    @app.on_message(filters.command("authorize"))
    async def cmd_authorize(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        if not await has_admin_permission(user.id, "manage_groups"):
            await message.reply_text("⛔ Only the bot owner or authorized bot administrators can authorize groups.")
            return
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply_text("ℹ️ Run /authorize inside the group you want to authorize (or manage groups via /admin).")
            return

        grp = await db.authorize_group(
            group_id=message.chat.id,
            group_title=message.chat.title or f"Group {message.chat.id}",
            authorized_by=user.id,
        )
        await message.reply_text(
            f"✅ <b>GROUP AUTHORIZATION SUCCESSFUL</b>\n\n"
            f"📌 <b>Group:</b> {escape_html(grp.get('group_title'))}\n"
            f"🆔 <b>Group ID:</b> <code>{grp['group_id']}</code>\n"
            f"🟢 <b>Status:</b> Authorized\n"
            f"👮 <b>Authorized by:</b> <code>{user.id}</code>\n"
            f"📅 <b>Authorization Date:</b> {format_datetime(grp.get('authorized_at'))}"
        )

    @app.on_message(filters.command("unauthorize"))
    async def cmd_unauthorize(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        if not await has_admin_permission(user.id, "manage_groups"):
            await message.reply_text("⛔ Only authorized bot administrators can remove group authorization.")
            return
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply_text("ℹ️ Run /unauthorize inside the group, or remove a group from /admin.")
            return

        grp = await db.get_group(message.chat.id)
        if not grp or not grp.get("authorized"):
            await message.reply_text("ℹ️ This group is not currently authorized.")
            return

        await message.reply_text(
            f"⚠️ Are you sure you want to remove authorization for <b>{escape_html(message.chat.title)}</b>?",
            reply_markup=unauthorize_confirm_keyboard(message.chat.id),
        )

    @app.on_callback_query(filters.regex(r"^gauth:(unauth|cancel):(-?\d+)$"))
    async def cb_group_unauth(client: Client, query: CallbackQuery) -> None:
        parts = query.data.split(":")
        action = parts[1]
        group_id = int(parts[2])
        if not await has_admin_permission(query.from_user.id, "manage_groups"):
            await query.answer("⛔ Only authorized bot administrators can do this.", show_alert=True)
            return
        if action == "cancel":
            await query.answer("Cancelled.")
            await safe_edit_text(query.message, "❎ Group unauthorization cancelled.")
            return
        await db.unauthorize_group(group_id)
        await query.answer("Group unauthorized.")
        await safe_edit_text(
            query.message,
            f"🔴 <b>Group Unauthorized</b>\n\nGroup <code>{group_id}</code> can no longer run protected encoding commands."
        )

    @app.on_message(filters.command("groups"))
    async def cmd_groups(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await is_bot_admin(message.from_user.id):
            await message.reply_text("⛔ Only authorized bot administrators can view all authorized groups.")
            return
        groups = await db.list_authorized_groups(limit=30)
        total = await db.count_groups(authorized_only=True)
        lines = [f"🏢 <b>AUTHORIZED GROUPS ({total})</b>\n"]
        if not groups:
            lines.append("No authorized groups registered yet.")
        else:
            for idx, g in enumerate(groups, start=1):
                lines.append(
                    f"{idx}. <b>{escape_html(g.get('group_title', 'Group'))}</b>\n"
                    f"   ID: <code>{g['group_id']}</code> | Date: {format_datetime(g.get('authorized_at'))} | "
                    f"Status: {'🟢 Authorized' if g.get('authorized') else '🔴 Disabled'}"
                )
        await message.reply_text("\n".join(lines))

    @app.on_message(filters.command("groupsettings"))
    async def cmd_groupsettings(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply_text("ℹ️ Run /groupsettings inside an authorized group.")
            return
        user = message.from_user
        assert user is not None
        if not await is_group_admin(client, message.chat.id, user.id):
            await message.reply_text("⛔ Only group administrators or bot admins can modify group settings.")
            return
        grp = await db.get_group(message.chat.id)
        if not grp or not grp.get("authorized"):
            await message.reply_text("🔒 This group must be authorized first with /authorize.")
            return
        await message.reply_text(
            format_group_settings_text(grp),
            reply_markup=group_settings_keyboard(message.chat.id, grp.get("group_settings", {})),
        )

    @app.on_message(filters.command("groupinfo"))
    async def cmd_groupinfo(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply_text("ℹ️ Run /groupinfo inside a Telegram group or supergroup.")
            return

        grp = await db.get_group(message.chat.id)
        auth_status = "🟢 Authorized" if (grp and grp.get("authorized")) else "🔴 Not Authorized"
        members_count = "Unknown"
        bot_perms = "Unknown"
        try:
            chat_obj = await client.get_chat(message.chat.id)
            if getattr(chat_obj, "members_count", None):
                members_count = str(chat_obj.members_count)
        except Exception:
            pass

        try:
            me = await client.get_me()
            bot_member = await client.get_chat_member(message.chat.id, me.id)
            privs = getattr(bot_member, "privileges", None)
            if privs:
                bot_perms = (
                    f"Admin (Del: {bool(privs.can_delete_messages)}, "
                    f"Pin: {bool(privs.can_pin_messages)}, Invite: {bool(privs.can_invite_users)})"
                )
            else:
                bot_perms = str(bot_member.status.name)
        except Exception:
            pass

        text = (
            f"🏢 <b>GROUP INFORMATION</b>\n\n"
            f"📌 <b>Title:</b> {escape_html(message.chat.title)}\n"
            f"🆔 <b>Group ID:</b> <code>{message.chat.id}</code>\n"
            f"👥 <b>Members:</b> {members_count}\n"
            f"🔐 <b>Authorization:</b> {auth_status}\n"
            f"🤖 <b>Bot Permissions:</b> <code>{escape_html(bot_perms)}</code>"
        )
        await message.reply_text(text)

    @app.on_callback_query(filters.regex(r"^gset:"))
    async def cb_group_settings(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        parts = query.data.split(":")
        action = parts[1]
        group_id = int(parts[2])

        if not await is_group_admin(client, group_id, query.from_user.id):
            await query.answer("⛔ Only group admins or bot admins can change group settings.", show_alert=True)
            return

        grp = await db.get_group(group_id)
        if not grp:
            await query.answer("Group record not found.", show_alert=True)
            return
        gs = dict(grp.get("group_settings") or {})

        if action == "close":
            await query.answer()
            await query.message.delete()
            return

        if action == "tog":
            key = parts[3]
            gs[key] = not bool(gs.get(key, False))
            grp = await db.update_group_settings(group_id, {key: gs[key]})
        elif action == "del":
            mode = parts[3]
            grp = await db.update_group_settings(group_id, {"delivery_mode": mode})
        elif action == "cdc":
            codec = parts[3]
            cur = list(gs.get("allowed_codecs", ["libx264", "libx265", "libsvtav1"]))
            if codec in cur and len(cur) > 1:
                cur.remove(codec)
            elif codec not in cur:
                cur.append(codec)
            grp = await db.update_group_settings(group_id, {"allowed_codecs": cur})
        elif action == "fmt":
            fmt = parts[3]
            cur = list(gs.get("allowed_formats", ["mp4", "mkv", "avi"]))
            if fmt in cur and len(cur) > 1:
                cur.remove(fmt)
            elif fmt not in cur:
                cur.append(fmt)
            grp = await db.update_group_settings(group_id, {"allowed_formats": cur})
        elif action == "cmds":
            allowed = list(gs.get("allowed_commands", ALL_GROUP_COMMANDS))
            rows = []
            for cmd_name in ALL_GROUP_COMMANDS:
                on = cmd_name in allowed
                rows.append(
                    [
                        styled_button(
                            f"{'🟢' if on else '🔴'} /{cmd_name}",
                            callback_data=f"gset:tcmd:{group_id}:{cmd_name}",
                            style=toggle_style(on, STYLE_SUCCESS, None),
                        )
                    ]
                )
            rows.append([styled_button("⬅️ Back", callback_data=f"gset:back:{group_id}", style=STYLE_PRIMARY)])
            await query.answer()
            await safe_edit_text(
                query.message,
                "🎛️ <b>ALLOWED GROUP COMMANDS</b>",
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return
        elif action == "tcmd":
            cmd_name = parts[3]
            allowed = list(gs.get("allowed_commands", ALL_GROUP_COMMANDS))
            if cmd_name in allowed:
                allowed.remove(cmd_name)
            else:
                allowed.append(cmd_name)
            grp = await db.update_group_settings(group_id, {"allowed_commands": allowed})
            rows = [
                [
                    styled_button(
                        f"{'🟢' if c in allowed else '🔴'} /{c}",
                        callback_data=f"gset:tcmd:{group_id}:{c}",
                        style=toggle_style(c in allowed, STYLE_SUCCESS, None),
                    )
                ]
                for c in ALL_GROUP_COMMANDS
            ]
            rows.append([styled_button("⬅️ Back", callback_data=f"gset:back:{group_id}", style=STYLE_PRIMARY)])
            await query.answer("Updated ✓")
            await safe_edit_reply_markup(query.message, InlineKeyboardMarkup(rows))
            return
        elif action == "ask":
            field = parts[3]
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "gset", "group_id": group_id, "field": field, "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                f"✏️ Send new integer value for <b>{field}</b> (0 = use global limit, /cancel_input to abort):",
                reply_markup=prompt_reply_markup(query.message),
            )
            return
        elif action == "back":
            pass

        await query.answer("Updated ✓")
        try:
            await query.message.edit_text(
                format_group_settings_text(grp),
                reply_markup=group_settings_keyboard(group_id, grp.get("group_settings", {})),
            )
        except Exception:
            pass
