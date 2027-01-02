"""
/start, /id, /mystats, and main navigation menu handlers.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import CallbackQuery, Message

from config import config
from database import db
from keyboards.main import help_keyboard, start_keyboard
from keyboards.settings import user_settings_keyboard
from services.cleanup import get_system_metrics
from services.queue import queue_manager
from services.quota import get_remaining_daily_quota
from services.subscription import enforce_force_subscription
from utils.formatting import escape_html, format_datetime, format_duration, safe_edit_text
from utils.permissions import check_user_not_banned, is_bot_admin


def _start_text(first_name: str, is_group: bool = False) -> str:
    if is_group:
        return (
            f"👋 <b>Video Encoder Bot</b> is active in this group!\n\n"
            "Reply to any video or document with:\n"
            "• /encode or /dl — Configure & encode Telegram media\n"
            "• /ddl <code>&lt;url&gt;</code> — Download & encode direct URL\n"
            "• /batch — Batch process multiple files/URLs\n"
            "• /af — Rearrange or select audio tracks\n\n"
            "Use /help for all commands and /groupinfo to inspect group status."
        )
    return (
        f"👋 Welcome, <b>{escape_html(first_name)}</b>!\n\n"
        "🎬 <b>Advanced Video Encoder &amp; Media Processor</b>\n"
        "Send or forward any video/document here, reply with /encode or /dl, "
        "or send a direct link with /ddl.\n\n"
        "✨ <b>Capabilities:</b>\n"
        "• H.264 / H.265 (8-bit &amp; 10-bit), MP4 / MKV / AVI\n"
        "• Custom CRF, Bitrate (CBR/VBR), Presets &amp; Resolution\n"
        "• Audio Track Rearrangement (/af), Subtitles &amp; Force-Sub\n"
        "• Watermarks, Metadata Editing &amp; Batch Queue\n"
        "• Authorized Telegram Groups &amp; Inline Mode"
    )


async def build_mystats_text(user_id: int, group_doc=None) -> str:
    user_doc = await db.get_user(user_id)
    if not user_doc:
        user_doc = await db.ensure_user(user_id)
    usage = await db.get_daily_usage(user_id)
    remaining, accepted, daily_limit, limits = await get_remaining_daily_quota(
        user_id, group_doc=group_doc
    )

    prem_status = "💎 Premium" if user_doc.get("premium_status") else "🆓 Free"
    if limits.tier == "admin":
        prem_status = "🛡️ Admin"

    exp_dt = user_doc.get("premium_expiry")
    if user_doc.get("premium_status"):
        exp_str = "Permanent ♾️" if exp_dt is None else format_datetime(exp_dt)
    else:
        exp_str = "N/A"

    rem_str = "Unlimited ♾️" if remaining is None else f"{remaining}/{daily_limit}"
    stats = user_doc.get("stats") or {}

    return (
        f"📊 <b>YOUR USAGE &amp; MEMBERSHIP</b>\n\n"
        f"🆔 <b>User ID:</b> <code>{user_id}</code>\n"
        f"🏷️ <b>Membership:</b> {prem_status}\n"
        f"⏳ <b>Premium Expiry:</b> {exp_str}\n"
        f"📦 <b>Max File Size:</b> {limits.max_file_size_mb} MB\n"
        f"⚡ <b>Max Concurrent Jobs:</b> {limits.max_concurrent_jobs}\n\n"
        f"📅 <b>Today ({usage.get('date')}):</b>\n"
        f"• Accepted Jobs: <b>{accepted}</b>\n"
        f"• Completed Jobs: <b>{usage.get('completed_jobs', 0)}</b>\n"
        f"• Failed Jobs: <b>{usage.get('failed_jobs', 0)}</b>\n"
        f"• Cancelled Jobs: <b>{usage.get('cancelled_jobs', 0)}</b>\n"
        f"• Remaining Daily Quota: <b>{rem_str}</b>\n\n"
        f"🏆 <b>Lifetime Encoded:</b> {stats.get('encoded_count', 0)}"
    )


def register_start_handlers(app: Client) -> None:
    @app.on_message(filters.command("start"))
    async def cmd_start(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        is_grp = message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        group_id = message.chat.id if is_grp else None
        if not await enforce_force_subscription(client, message, group_id=group_id):
            return

        admin = await is_bot_admin(user.id)
        bot_uname = config.BOT_USERNAME
        if not bot_uname:
            me = await client.get_me()
            bot_uname = me.username or ""

        welcome_text = _start_text(user.first_name or "User", is_group=is_grp)
        if not is_grp and not admin:
            adm_settings = await db.get_admin_settings()
            if not adm_settings.get("pm_mode_enabled", config.PM_MODE_ENABLED):
                welcome_text += (
                    "\n\n🔒 <b>Notice:</b> Bot Private Message tasks are currently disabled by administrators. "
                    "Please use encoding commands inside an <b>authorized group</b>."
                )

        await message.reply_text(
            welcome_text,
            reply_markup=start_keyboard(is_admin=admin, bot_username=bot_uname),
        )

    @app.on_message(filters.command("id"))
    async def cmd_id(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        uid = message.from_user.id if message.from_user else 0
        cid = message.chat.id
        lines = [f"👤 <b>Your User ID:</b> <code>{uid}</code>", f"💬 <b>Chat ID:</b> <code>{cid}</code>"]
        if message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
            lines.append(f"🏢 <b>Group ID:</b> <code>{cid}</code>")
        if message.reply_to_message and message.reply_to_message.from_user:
            lines.append(
                f"↩️ <b>Replied User ID:</b> <code>{message.reply_to_message.from_user.id}</code>"
            )
        await message.reply_text("\n".join(lines))

    @app.on_message(filters.command("mystats"))
    async def cmd_mystats(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        group_doc = (
            await db.get_group(message.chat.id)
            if message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
            else None
        )
        if not await enforce_force_subscription(client, message, group_id=(message.chat.id if group_doc else None)):
            return
        text = await build_mystats_text(user.id, group_doc=group_doc)
        await message.reply_text(text)

    @app.on_callback_query(filters.regex(r"^menu:(start|mystats|status|settings|help|close)$"))
    async def cb_main_menu(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        action = query.data.split(":")[1]
        user = query.from_user
        if action == "close":
            replied_user = (
                query.message.reply_to_message.from_user
                if query.message and query.message.reply_to_message
                else None
            )
            if (
                replied_user
                and replied_user.id != user.id
                and not await is_bot_admin(user.id)
            ):
                await query.answer("Only the requester or an admin can close this panel.", show_alert=True)
                return
            await query.answer()
            try:
                await query.message.delete()
            except Exception:
                pass
            return
        await query.answer()

        if action == "start":
            admin = await is_bot_admin(user.id)
            bot_uname = config.BOT_USERNAME
            await safe_edit_text(
                query.message,
                _start_text(user.first_name or "User", is_group=query.message.chat.type != ChatType.PRIVATE),
                reply_markup=start_keyboard(is_admin=admin, bot_username=bot_uname),
            )
        elif action == "mystats":
            group_doc = (
                await db.get_group(query.message.chat.id)
                if query.message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
                else None
            )
            text = await build_mystats_text(user.id, group_doc=group_doc)
            await safe_edit_text(
                query.message,
                text,
                reply_markup=start_keyboard(is_admin=await is_bot_admin(user.id)),
            )
        elif action == "status":
            m = get_system_metrics()
            text = (
                f"📡 <b>SERVER STATUS</b>\n\n"
                f"🖥 <b>CPU:</b> {m['cpu_percent']:.1f}%\n"
                f"🧠 <b>RAM:</b> {m['ram_used_mb']:.0f} / {m['ram_total_mb']:.0f} MB ({m['ram_percent']:.1f}%)\n"
                f"💾 <b>Disk:</b> {m['disk_used_gb']:.1f} / {m['disk_total_gb']:.1f} GB ({m['disk_percent']:.1f}%)\n"
                f"⏱ <b>Uptime:</b> {format_duration(queue_manager.uptime_seconds)}\n"
                f"⚙️ <b>Active Jobs:</b> {queue_manager.active_count} | "
                f"<b>Queued:</b> {queue_manager.pending_count} | "
                f"<b>Workers:</b> {queue_manager.worker_count}"
            )
            await safe_edit_text(
                query.message,
                text,
                reply_markup=start_keyboard(is_admin=await is_bot_admin(user.id)),
            )
        elif action == "settings":
            user_doc = await db.ensure_user(user.id, user.username, user.first_name)
            us = user_doc.get("user_settings") or {}
            await safe_edit_text(
                query.message,
                "⚙️ <b>PERSONAL ENCODING SETTINGS</b>\n\n"
                "Changes saved here persist across restarts and apply to your new jobs.",
                reply_markup=user_settings_keyboard(us),
            )
        elif action == "help":
            from handlers.help import HELP_OVERVIEW_TEXT
            await safe_edit_text(query.message, HELP_OVERVIEW_TEXT, reply_markup=help_keyboard())
