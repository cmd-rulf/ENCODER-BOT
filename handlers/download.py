"""
Telegram file download & encoding entrypoints (/dl, /encode, and PM media upload).
"""

from __future__ import annotations

import asyncio
import os
from typing import Optional

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import InlineKeyboardMarkup, Message

from database import db
from handlers.state import (
    cleanup_cancelled_configuring_job,
    clear_inspect_cancel,
    create_configuring_job,
    get_awaiting_input,
    pop_configuring_session,
    register_inspect_cancel,
    render_encoding_view,
)
from keyboards.styles import STYLE_DANGER, styled_button
from services.cleanup import check_system_resources, cleanup_job_workspace, get_job_workspace
from services.downloader import DownloadCancelledError, DownloadSizeExceededError, download_telegram_media
from services.ffprobe import probe_media
from services.group_auth import check_group_access
from services.progress import ProgressReporter
from services.queue import generate_job_id, queue_manager
from services.subscription import enforce_force_subscription
from utils.formatting import escape_html, format_bytes, safe_edit_text
from utils.limits import get_effective_limits
from utils.permissions import check_pm_access, check_user_not_banned
from utils.validators import is_supported_video_filename


def extract_media_descriptor(msg: Message) -> tuple[bool, str, int]:
    """Returns (is_valid_video, filename, file_size_bytes)."""
    if msg.video:
        fname = msg.video.file_name or f"video_{msg.id}.mp4"
        return True, fname, int(msg.video.file_size or 0)
    if msg.animation:
        fname = msg.animation.file_name or f"animation_{msg.id}.mp4"
        return True, fname, int(msg.animation.file_size or 0)
    if msg.document:
        fname = msg.document.file_name or f"document_{msg.id}"
        if is_supported_video_filename(fname, msg.document.mime_type):
            return True, fname, int(msg.document.file_size or 0)
    return False, "", 0


async def initiate_telegram_media_flow(
    client: Client,
    command_msg: Message,
    media_msg: Message,
    command_name: str = "encode",
    initial_view: str = "main",
    initial_custom_filename: str = "",
) -> None:
    if not await check_user_not_banned(command_msg):
        return
    if not await check_pm_access(command_msg):
        return
    user = command_msg.from_user
    if not user:
        return

    is_grp = command_msg.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
    group_id = command_msg.chat.id if is_grp else None

    allowed_grp, group_doc, grp_err = await check_group_access(command_msg, command_name)
    if not allowed_grp:
        await command_msg.reply_text(grp_err)
        return

    if not await enforce_force_subscription(client, command_msg, group_id=group_id):
        return

    admin_settings = await db.get_admin_settings()
    if admin_settings.get("maintenance_mode") or admin_settings.get("stop_new_jobs"):
        await command_msg.reply_text("🔧 Bot is currently in maintenance mode and not accepting new jobs.")
        return

    valid, fname, fsize = extract_media_descriptor(media_msg)
    if not valid:
        await command_msg.reply_text("❌ Unsupported or missing video file. Please reply to a valid video or video document.")
        return

    limits = await get_effective_limits(user.id, group_doc=group_doc)
    max_bytes = limits.max_file_size_mb * 1024 * 1024
    if fsize > 0 and max_bytes > 0 and fsize > max_bytes:
        await command_msg.reply_text(
            f"❌ File size ({format_bytes(fsize)}) exceeds your {limits.tier} tier limit "
            f"({limits.max_file_size_mb} MB)."
        )
        return

    # Check active/queued concurrency limit upfront before downloading media
    user_active = await db.count_active_jobs_for_user(user.id, include_queued=True)
    if user_active >= limits.max_concurrent_jobs:
        await command_msg.reply_text(
            f"⏳ You can only run <b>{limits.max_concurrent_jobs}</b> task(s) at a time "
            f"({user_active}/{limits.max_concurrent_jobs} active/queued). "
            "Wait for completion or cancel with /cancel."
        )
        return

    # Check daily quota upfront before downloading to inspect (avoid wasting bandwidth if exhausted)
    usage = await db.get_daily_usage(user.id)
    if limits.daily_limit > 0 and int(usage.get("accepted_jobs", 0)) >= limits.daily_limit:
        await command_msg.reply_text(
            f"📊 Daily quota exhausted ({usage.get('accepted_jobs')}/{limits.daily_limit} jobs used today)."
        )
        return

    ok_res, res_err = check_system_resources(required_mb=(fsize / (1024 * 1024)) * 1.2)
    if not ok_res:
        await command_msg.reply_text(res_err)
        return

    source_key = queue_manager.build_source_key(user.id, "tg", f"{media_msg.chat.id}:{media_msg.id}")
    dup_id = queue_manager.is_duplicate_source(source_key)
    if dup_id:
        await command_msg.reply_text(f"⚠️ This file is already queued/processing as job <code>{dup_id}</code>.")
        return

    job_id = generate_job_id()
    work_dir = get_job_workspace(job_id)
    cancel_ev = asyncio.Event()
    register_inspect_cancel(job_id, user.id, fname, cancel_ev)
    status_msg = await command_msg.reply_text(
        f"⏳ Inspecting media for job <code>{job_id}</code>...",
        reply_markup=InlineKeyboardMarkup(
            [[styled_button("❌ Cancel", callback_data=f"enc:cancel:{job_id}", style=STYLE_DANGER)]]
        ),
    )
    reporter = ProgressReporter(status_msg, min_interval=4.5)

    try:
        local_path = await download_telegram_media(
            client=client,
            message=media_msg,
            dest_dir=work_dir,
            job_id=job_id,
            max_bytes=max_bytes,
            reporter=reporter,
            cancel_event=cancel_ev,
            file_name_hint=fname,
        )
        media_info = await probe_media(local_path)
        if limits.max_duration_sec > 0 and media_info.duration > limits.max_duration_sec:
            cleanup_job_workspace(job_id)
            await safe_edit_text(
                status_msg,
                f"❌ Video duration ({int(media_info.duration)}s) exceeds your tier limit "
                f"({limits.max_duration_sec}s)."
            )
            return
        job_doc = await create_configuring_job(
            user_id=user.id,
            chat_id=command_msg.chat.id,
            group_id=group_id,
            source_type="telegram",
            local_path=local_path,
            media=media_info,
            source_message=media_msg,
            group_doc=group_doc,
            job_id=job_id,
            custom_filename=initial_custom_filename,
        )

        user_doc = await db.get_user(user.id)
        if user_doc and (user_doc.get("user_settings") or {}).get("auto_encode"):
            ok, msg_txt, _ = await queue_manager.enqueue_job(
                job_doc=job_doc,
                source_message=media_msg,
                status_message=status_msg,
                local_input_path=local_path,
                media_info=media_info,
                group_doc=group_doc,
                source_key=source_key,
            )
            if ok:
                pop_configuring_session(job_id)
                await safe_edit_text(status_msg, f"🚀 Auto-encode queued (<code>{job_id}</code>): {msg_txt}")
            else:
                await cleanup_cancelled_configuring_job(job_id)
                await safe_edit_text(status_msg, msg_txt)
            return

        text, kb = await render_encoding_view(job_id, view=initial_view)
        await safe_edit_text(status_msg, text, reply_markup=kb)

    except (DownloadCancelledError, DownloadSizeExceededError) as exc:
        cleanup_job_workspace(job_id)
        await safe_edit_text(status_msg, f"❌ {escape_html(str(exc))}")
    except Exception as exc:
        cleanup_job_workspace(job_id)
        await safe_edit_text(status_msg, f"❌ Failed to process media: <code>{escape_html(str(exc)[:300])}</code>")
    finally:
        clear_inspect_cancel(job_id)


def register_download_handlers(app: Client) -> None:
    @app.on_message(filters.command(["dl", "encode"]))
    async def cmd_dl_encode(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await check_pm_access(message):
            return
        cmd = message.command[0].lower() if message.command else "encode"
        target = message.reply_to_message
        if not target:
            await message.reply_text(f"↩️ Please reply to a video or video document with /{cmd}.")
            return
        await initiate_telegram_media_flow(client, message, target, command_name=cmd, initial_view="main")

    @app.on_message(filters.private & (filters.video | filters.document | filters.animation), group=2)
    async def on_private_media(client: Client, message: Message) -> None:
        if not message.from_user or message.from_user.is_bot:
            return
        # If user is currently expected to upload a watermark image, external subtitle, or batch item, skip here
        awaiting = await get_awaiting_input(message.from_user.id, message.chat.id)
        if awaiting:
            return
        valid, _, _ = extract_media_descriptor(message)
        if not valid:
            return
        await initiate_telegram_media_flow(client, message, message, command_name="encode", initial_view="main")
