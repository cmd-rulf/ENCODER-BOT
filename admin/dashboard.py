"""
/admin main dashboard, admin role management, and home navigation.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import set_awaiting_input
from keyboards.admin import admin_main_keyboard
from keyboards.styles import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS, styled_button, toggle_style
from services.cleanup import get_system_metrics
from services.queue import queue_manager
from utils.formatting import format_duration, safe_edit_reply_markup, safe_edit_text
from utils.permissions import check_user_not_banned, has_admin_permission, is_bot_admin, is_owner


async def build_admin_dashboard_text() -> str:
    total_users = await db.count_users({})
    prem_users = await db.count_users({"premium_status": True})
    banned_users = await db.count_users({"banned": True})
    # Active users = users active in general (or not banned)
    active_users = await db.count_users({"banned": False})
    total_groups = await db.count_groups(authorized_only=True)

    adm_settings = await db.get_admin_settings()
    gstats = adm_settings.get("global_stats") or {}
    m = get_system_metrics()

    maint_badge = "🔧 ON" if adm_settings.get("maintenance_mode") else "🟢 OFF"
    pm_badge = "🟢 Open" if adm_settings.get("pm_mode_enabled", True) else "🔴 Closed"
    inl_badge = "🟢 Open" if adm_settings.get("inline_mode_enabled", True) else "🔴 Closed"

    return (
        f"🛡️ <b>ADMIN DASHBOARD</b>\n\n"
        f"👥 <b>Users:</b> {total_users} total | {active_users} active | "
        f"💎 {prem_users} premium | 🚫 {banned_users} banned\n"
        f"🏢 <b>Authorized Groups:</b> {total_groups}\n\n"
        f"🎬 <b>Encoded Videos:</b> {gstats.get('total_encoded', 0)}\n"
        f"⬇️ <b>Total Downloads:</b> {gstats.get('total_downloads', 0)} | "
        f"⬆️ <b>Uploads:</b> {gstats.get('total_uploads', 0)}\n"
        f"⚙️ <b>Active Tasks:</b> {queue_manager.active_count} | "
        f"📥 <b>Pending Jobs:</b> {queue_manager.pending_count}\n\n"
        f"🔌 <b>PM Tasks:</b> {pm_badge} | 🔍 <b>Inline:</b> {inl_badge}\n"
        f"🖥 <b>CPU:</b> {m['cpu_percent']:.1f}% | "
        f"🧠 <b>RAM:</b> {m['ram_percent']:.1f}% | "
        f"💾 <b>Disk:</b> {m['disk_percent']:.1f}%\n"
        f"⏱ <b>Uptime:</b> {format_duration(queue_manager.uptime_seconds)} | "
        f"<b>Maintenance:</b> {maint_badge}"
    )


PERM_LABELS = {
    "manage_access": "PM & Inline Access",
    "manage_users": "Users",
    "manage_limits": "Limits",
    "manage_premium": "Premium",
    "manage_groups": "Groups",
    "manage_channels": "Force Sub",
    "manage_encoding": "Encoding Config",
    "manage_maintenance": "Maintenance",
    "broadcast": "Broadcast",
    "view_stats": "View Stats",
}


async def build_roles_view() -> tuple[str, InlineKeyboardMarkup]:
    admins = await db.list_admins()
    lines = ["🛡️ <b>ADMIN ROLES &amp; PERMISSIONS</b>\n\nTap a non-owner admin to customize permissions:"]
    rows = []
    for a in admins:
        role = a.get("role", "moderator")
        lines.append(f"• <code>{a['user_id']}</code> — <b>{role}</b>")
        if role != "owner":
            rows.append(
                [
                    styled_button(
                        f"⚙️ {a['user_id']} ({role})",
                        callback_data=f"adm:role:edit:{a['user_id']}",
                    )
                ]
            )
    rows.extend(
        [
            [
                styled_button("➕ Add Super Admin", callback_data="adm:role:add:super_admin", style=STYLE_SUCCESS),
                styled_button("➕ Add Moderator", callback_data="adm:role:add:moderator", style=STYLE_SUCCESS),
            ],
            [styled_button("➖ Remove Admin", callback_data="adm:role:rm", style=STYLE_DANGER)],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _admin_perm_keyboard(admin_doc: dict) -> InlineKeyboardMarkup:
    uid = admin_doc["user_id"]
    perms = admin_doc.get("permissions") or {}
    rows = []
    items = list(PERM_LABELS.items())
    for i in range(0, len(items), 2):
        pair = items[i : i + 2]
        rows.append(
            [
                styled_button(
                    f"{'🟢' if perms.get(k) else '🔴'} {label}",
                    callback_data=f"adm:rperm:{uid}:{k}",
                    style=toggle_style(bool(perms.get(k)), STYLE_SUCCESS, None),
                )
                for k, label in pair
            ]
        )
    rows.append([styled_button("⬅️ Back to Roles", callback_data="adm:roles", style=STYLE_PRIMARY)])
    return InlineKeyboardMarkup(rows)


def register_admin_dashboard(app: Client) -> None:
    @app.on_message(filters.command("admin"))
    async def cmd_admin(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await is_bot_admin(message.from_user.id):
            await message.reply_text("⛔ You are not authorized to access the admin dashboard.")
            return
        text = await build_admin_dashboard_text()
        await message.reply_text(text, reply_markup=admin_main_keyboard())

    @app.on_callback_query(filters.regex(r"^adm:home$"))
    async def cb_admin_home(client: Client, query: CallbackQuery) -> None:
        if not await is_bot_admin(query.from_user.id):
            await query.answer("⛔ Unauthorized.", show_alert=True)
            return
        await query.answer()
        text = await build_admin_dashboard_text()
        try:
            await query.message.edit_text(text, reply_markup=admin_main_keyboard())
        except Exception:
            pass

    @app.on_callback_query(filters.regex(r"^adm:roles$"))
    async def cb_admin_roles(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "manage_admins") and not is_owner(query.from_user.id):
            await query.answer("⛔ Only the Owner can manage admin roles.", show_alert=True)
            return
        await query.answer()
        text, kb = await build_roles_view()
        await safe_edit_text(query.message, text, reply_markup=kb)

    @app.on_callback_query(filters.regex(r"^adm:role:(add|rm|edit)(?::(\w+))?$"))
    async def cb_admin_role_action(client: Client, query: CallbackQuery) -> None:
        if not is_owner(query.from_user.id):
            await query.answer("⛔ Only the bot Owner can manage admin roles and permissions.", show_alert=True)
            return
        parts = query.data.split(":")
        action = parts[2]
        if action == "add":
            role = parts[3]
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_role", "action": "add", "role": role, "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text(
                f"✏️ Send the Telegram User ID to promote to <b>{role}</b>: (or /cancel_input)"
            )
        elif action == "rm":
            await set_awaiting_input(
                query.from_user.id,
                query.message.chat.id,
                {"kind": "adm_role", "action": "rm", "msg_id": query.message.id},
            )
            await query.answer()
            await query.message.reply_text("✏️ Send the Admin User ID to remove: (or /cancel_input)")
        elif action == "edit":
            uid = int(parts[3])
            adm = await db.get_admin(uid)
            if not adm:
                await query.answer("Admin not found.", show_alert=True)
                return
            await query.answer()
            await safe_edit_text(
                query.message,
                f"🛡️ <b>PERMISSIONS FOR</b> <code>{uid}</code> (<b>{adm.get('role')}</b>)",
                reply_markup=_admin_perm_keyboard(adm),
            )

    @app.on_callback_query(filters.regex(r"^adm:rperm:(\d+):(\w+)$"))
    async def cb_admin_toggle_perm(client: Client, query: CallbackQuery) -> None:
        if not is_owner(query.from_user.id):
            await query.answer("⛔ Only the bot Owner can modify admin permissions.", show_alert=True)
            return
        parts = query.data.split(":")
        uid = int(parts[2])
        perm_key = parts[3]
        if perm_key not in PERM_LABELS:
            await query.answer("Unknown permission.", show_alert=True)
            return
        adm = await db.get_admin(uid)
        if not adm:
            await query.answer("Admin not found.", show_alert=True)
            return
        perms = dict(adm.get("permissions") or {})
        perms[perm_key] = not bool(perms.get(perm_key, False))
        adm = await db.update_admin_permissions(uid, perms)
        await query.answer(f"{PERM_LABELS[perm_key]}: {'ON' if perms[perm_key] else 'OFF'}")
        if adm:
            await safe_edit_reply_markup(query.message, _admin_perm_keyboard(adm))
