"""
/status, /queue, /cancel, /cancelall, and job cancellation callback handlers.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database import db
from handlers.state import (
    CONFIGURING_SESSIONS,
    INSPECT_CANCEL_EVENTS,
    INSPECT_CANCEL_META,
    cleanup_cancelled_configuring_job,
    pop_configuring_session,
)
from keyboards.styles import STYLE_DANGER, STYLE_PRIMARY, styled_button
from services.cleanup import get_system_metrics
from services.ffmpeg import detect_hardware_encoders, is_ffmpeg_available
from services.queue import queue_manager
from utils.formatting import escape_html, format_bytes, format_duration, safe_edit_text
from utils.permissions import check_user_not_banned, is_bot_admin


async def _cancel_all_for_user(user_id: int) -> int:
    count = 0
    for jid, meta in list(INSPECT_CANCEL_META.items()):
        if meta.get("user_id") == user_id:
            ev = INSPECT_CANCEL_EVENTS.get(jid)
            if ev and not ev.is_set():
                ev.set()
                count += 1
    for jid in list(CONFIGURING_SESSIONS.keys()):
        job = await db.get_job(jid)
        if job and job.get("user_id") == user_id:
            pop_configuring_session(jid)
    count += await queue_manager.cancel_user_jobs(user_id, include_configuring=True)
    return count


async def _cancel_all_server(cancelled_by: int | None = None) -> int:
    count = 0
    for jid, ev in list(INSPECT_CANCEL_EVENTS.items()):
        if not ev.is_set():
            ev.set()
            count += 1
    for jid in list(CONFIGURING_SESSIONS.keys()):
        pop_configuring_session(jid)
    count += await queue_manager.cancel_all_jobs(
        statuses=("configuring", "queued", "downloading", "encoding", "uploading"),
        user_id=None,
    )
    return count


async def build_queue_view(viewer_id: int, viewer_is_admin: bool) -> tuple[str, InlineKeyboardMarkup]:
    active = await db.list_jobs(
        {"status": {"$in": ["downloading", "encoding", "uploading"]}}, limit=15
    )
    pending = await db.list_jobs({"status": "queued"}, limit=15)
    user_configuring = await db.list_jobs(
        {"user_id": viewer_id, "status": "configuring"}, limit=10
    )
    user_inspects = [
        (jid, meta)
        for jid, meta in list(INSPECT_CANCEL_META.items())
        if viewer_is_admin or meta.get("user_id") == viewer_id
    ]

    lines = ["📋 <b>ENCODING QUEUE</b>\n"]
    buttons: list[list[InlineKeyboardButton]] = []
    cancellable_mine = 0

    if not active and not pending and not user_configuring and not user_inspects:
        lines.append("Queue is currently empty.")
    else:
        if active:
            lines.append("<b>Active Jobs:</b>")
            for j in active:
                jid = j["job_id"]
                mine = j.get("user_id") == viewer_id
                if mine:
                    cancellable_mine += 1
                tag = " (You)" if mine else ""
                lines.append(
                    f"• <code>{jid}</code> | {j['status'].upper()}{tag} | "
                    f"<code>{escape_html(j.get('file_name', 'media'))}</code> "
                    f"({format_bytes(j.get('file_size'))})"
                )
                if (mine or viewer_is_admin) and len(buttons) < 6:
                    buttons.append(
                        [styled_button(f"❌ Cancel {jid}", callback_data=f"job:cancel:{jid}", style=STYLE_DANGER)]
                    )
        if pending:
            lines.append("\n<b>Pending Jobs:</b>")
            for idx, j in enumerate(pending, start=1):
                jid = j["job_id"]
                mine = j.get("user_id") == viewer_id
                if mine:
                    cancellable_mine += 1
                tag = " (You)" if mine else ""
                lines.append(
                    f"{idx}. <code>{jid}</code>{tag} | "
                    f"<code>{escape_html(j.get('file_name', 'media'))}</code>"
                )
                if (mine or viewer_is_admin) and len(buttons) < 6:
                    buttons.append(
                        [styled_button(f"❌ Cancel {jid}", callback_data=f"job:cancel:{jid}", style=STYLE_DANGER)]
                    )
        if user_inspects:
            lines.append("\n<b>Inspecting / Downloading:</b>")
            for jid, meta in user_inspects[:5]:
                if meta.get("user_id") == viewer_id:
                    cancellable_mine += 1
                lines.append(
                    f"• <code>{jid}</code> | INSPECTING | "
                    f"<code>{escape_html(meta.get('file_name', 'media'))}</code>"
                )
                if len(buttons) < 6:
                    buttons.append(
                        [styled_button(f"❌ Cancel {jid}", callback_data=f"queue:cancelinsp:{jid}", style=STYLE_DANGER)]
                    )
        if user_configuring:
            lines.append("\n<b>Open Menu Sessions:</b>")
            for j in user_configuring[:5]:
                jid = j["job_id"]
                cancellable_mine += 1
                lines.append(
                    f"• <code>{jid}</code> | CONFIGURING | "
                    f"<code>{escape_html(j.get('file_name', 'media'))}</code>"
                )
                if len(buttons) < 6:
                    buttons.append(
                        [styled_button(f"❌ Cancel {jid}", callback_data=f"job:cancel:{jid}", style=STYLE_DANGER)]
                    )

    if cancellable_mine > 0:
        buttons.append(
            [styled_button("🛑 Cancel All My Tasks", callback_data=f"queue:cancelmine:{viewer_id}", style=STYLE_DANGER)]
        )
    if viewer_is_admin and (active or pending or user_inspects or user_configuring):
        buttons.append(
            [styled_button("🛑 Cancel All Queue (Admin)", callback_data="queue:cancelall", style=STYLE_DANGER)]
        )
    buttons.append([styled_button("🔄 Refresh", callback_data="queue:refresh", style=STYLE_PRIMARY)])

    return "\n".join(lines), InlineKeyboardMarkup(buttons)


def register_status_handlers(app: Client) -> None:
    @app.on_message(filters.command("status"))
    async def cmd_status(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        m = get_system_metrics()
        hw = await detect_hardware_encoders()
        hw_str = ", ".join(hw.values()) if hw else "None (Software)"
        ff_ok = "Available" if is_ffmpeg_available() else "Missing"
        text = (
            f"📡 <b>SYSTEM &amp; WORKER STATUS</b>\n\n"
            f"🖥 <b>CPU Usage:</b> {m['cpu_percent']:.1f}%\n"
            f"🧠 <b>RAM:</b> {m['ram_used_mb']:.0f} / {m['ram_total_mb']:.0f} MB ({m['ram_percent']:.1f}%)\n"
            f"💾 <b>Disk:</b> {m['disk_used_gb']:.1f} / {m['disk_total_gb']:.1f} GB "
            f"(Free: {m['disk_free_mb']:.0f} MB)\n"
            f"⏱ <b>Bot Uptime:</b> {format_duration(queue_manager.uptime_seconds)}\n"
            f"🎬 <b>FFmpeg:</b> {ff_ok} | <b>HW Encoders:</b> {escape_html(hw_str)}\n\n"
            f"⚙️ <b>Active Jobs:</b> {queue_manager.active_count}\n"
            f"📥 <b>Pending Queue:</b> {queue_manager.pending_count}\n"
            f"👷 <b>Workers:</b> {queue_manager.worker_count}"
        )
        await message.reply_text(text)

    @app.on_message(filters.command("queue"))
    async def cmd_queue(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        uid = message.from_user.id if message.from_user else 0
        admin = await is_bot_admin(uid) if uid else False
        text, kb = await build_queue_view(uid, admin)
        await message.reply_text(text, reply_markup=kb)

    @app.on_message(filters.command("cancelall"))
    async def cmd_cancel_all(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        args = message.text.split(maxsplit=1) if message.text else []
        arg = args[1].strip().lower() if len(args) > 1 else ""

        if arg == "server":
            if not await is_bot_admin(user.id):
                await message.reply_text("⛔ Only bot administrators can cancel all server jobs.")
                return
            cnt = await _cancel_all_server(cancelled_by=user.id)
            await message.reply_text(f"🛑 Cancelled <b>{cnt}</b> active/queued/configuring server task(s).")
            return

        cnt = await _cancel_all_for_user(user.id)
        if cnt == 0:
            await message.reply_text("ℹ️ You have no active, queued, or configuring tasks to cancel.")
        else:
            await message.reply_text(f"🛑 Cancelled <b>{cnt}</b> of your task(s).")

    @app.on_message(filters.command("cancel"))
    async def cmd_cancel(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        user = message.from_user
        assert user is not None
        args = message.text.split(maxsplit=1) if message.text else []
        job_id = args[1].strip() if len(args) > 1 else ""

        if job_id.lower() in {"all", "*"}:
            cnt = await _cancel_all_for_user(user.id)
            if cnt == 0:
                await message.reply_text("ℹ️ You have no active, queued, or configuring tasks to cancel.")
            else:
                await message.reply_text(f"🛑 Cancelled <b>{cnt}</b> of your task(s).")
            return

        if not job_id:
            # 1. Cancel user's running or queued job first
            jobs = await db.list_jobs(
                {
                    "user_id": user.id,
                    "status": {"$in": ["downloading", "encoding", "uploading", "queued"]},
                },
                limit=1,
            )
            if jobs:
                job_id = jobs[0]["job_id"]
            else:
                # 2. Check active inspection downloads
                insp_jid = next(
                    (
                        jid
                        for jid, meta in list(INSPECT_CANCEL_META.items())
                        if meta.get("user_id") == user.id
                    ),
                    "",
                )
                if insp_jid:
                    ev = INSPECT_CANCEL_EVENTS.get(insp_jid)
                    if ev:
                        ev.set()
                    await message.reply_text(f"🛑 Cancelled inspection download for job <code>{insp_jid}</code>.")
                    return

                # 3. Check open configuring jobs
                cfg_jobs = await db.list_jobs({"user_id": user.id, "status": "configuring"}, limit=1)
                if cfg_jobs:
                    cfg_jid = cfg_jobs[0]["job_id"]
                    await cleanup_cancelled_configuring_job(cfg_jid)
                    await message.reply_text(f"🚫 Cancelled configuring session <code>{cfg_jid}</code>.")
                    return

                await message.reply_text(
                    "ℹ️ You have no active or queued jobs to cancel. "
                    "Pass <code>/cancel &lt;job_id&gt;</code> or <code>/cancel all</code>."
                )
                return

        if job_id in INSPECT_CANCEL_EVENTS and not await db.get_job(job_id):
            meta = INSPECT_CANCEL_META.get(job_id) or {}
            owner_id = meta.get("user_id")
            if owner_id and owner_id != user.id and not await is_bot_admin(user.id):
                await message.reply_text("⛔ You can only cancel your own jobs.")
                return
            INSPECT_CANCEL_EVENTS[job_id].set()
            await message.reply_text(f"🛑 Cancelled download for job <code>{escape_html(job_id)}</code>.")
            return

        job = await db.get_job(job_id)
        if not job:
            await message.reply_text(f"❌ Job <code>{escape_html(job_id)}</code> not found.")
            return
        if job["user_id"] != user.id and not await is_bot_admin(user.id):
            await message.reply_text("⛔ You can only cancel your own jobs.")
            return

        if job.get("status") == "configuring":
            await cleanup_cancelled_configuring_job(job_id)
            await message.reply_text(f"🚫 Cancelled configuring job <code>{escape_html(job_id)}</code>.")
            return

        _, msg = await queue_manager.cancel_job(job_id, cancelled_by=user.id)
        await message.reply_text(msg)

    @app.on_callback_query(filters.regex(r"^queue:(refresh|cancelall|cancelmine:\d+|cancelinsp:[a-zA-Z0-9_-]+)$"))
    async def cb_queue_action(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        uid = query.from_user.id
        admin = await is_bot_admin(uid)
        parts = query.data.split(":")
        action = parts[1]

        if action == "refresh":
            await query.answer("Queue refreshed.")
        elif action == "cancelmine":
            target_uid = int(parts[2])
            if target_uid != uid and not admin:
                await query.answer("⛔ You can only cancel your own tasks.", show_alert=True)
                return
            cnt = await _cancel_all_for_user(target_uid)
            await query.answer(f"Cancelled {cnt} task(s).", show_alert=True)
        elif action == "cancelall":
            if not admin:
                await query.answer("⛔ Admin permission required.", show_alert=True)
                return
            cnt = await _cancel_all_server(cancelled_by=uid)
            await query.answer(f"Cancelled {cnt} server task(s).", show_alert=True)
        elif action == "cancelinsp":
            jid = parts[2]
            meta = INSPECT_CANCEL_META.get(jid) or {}
            owner_id = meta.get("user_id")
            if owner_id and owner_id != uid and not admin:
                await query.answer("⛔ Only the job owner or an admin can cancel this job.", show_alert=True)
                return
            ev = INSPECT_CANCEL_EVENTS.get(jid)
            if ev:
                ev.set()
            await query.answer("Cancelling download...")

        text, kb = await build_queue_view(uid, admin)
        await safe_edit_text(query.message, text, reply_markup=kb)

    @app.on_callback_query(filters.regex(r"^job:cancel:([a-zA-Z0-9_-]+)$"))
    async def cb_cancel_job(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        job_id = query.data.split(":")[2]
        job = await db.get_job(job_id)
        if not job:
            if job_id in INSPECT_CANCEL_EVENTS:
                meta = INSPECT_CANCEL_META.get(job_id) or {}
                owner_id = meta.get("user_id")
                uid = query.from_user.id
                if owner_id and owner_id != uid and not await is_bot_admin(uid):
                    await query.answer("⛔ Only the job owner or an admin can cancel this job.", show_alert=True)
                    return
                INSPECT_CANCEL_EVENTS[job_id].set()
                await query.answer("Cancelling download...")
                return
            await query.answer("Job not found.", show_alert=True)
            return
        uid = query.from_user.id
        if job["user_id"] != uid and not await is_bot_admin(uid):
            await query.answer("⛔ Only the job owner or an admin can cancel this job.", show_alert=True)
            return
        if job.get("status") == "configuring":
            await cleanup_cancelled_configuring_job(job_id)
            await query.answer("Job cancelled.", show_alert=False)
            await safe_edit_text(query.message, f"🚫 Job <code>{escape_html(job_id)}</code> cancelled.")
            return
        _, msg = await queue_manager.cancel_job(job_id, cancelled_by=uid)
        await query.answer("Cancelling job...", show_alert=False)
        await safe_edit_text(query.message, msg)
