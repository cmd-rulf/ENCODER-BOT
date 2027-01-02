"""
/ddl command handler for direct HTTP/HTTPS URL downloading and encoding with SSRF protection.
"""

from __future__ import annotations

import asyncio

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import InlineKeyboardMarkup, Message

from database import db
from handlers.state import (
    cleanup_cancelled_configuring_job,
    clear_inspect_cancel,
    create_configuring_job,
    pop_configuring_session,
    register_inspect_cancel,
    render_encoding_view,
)
from keyboards.styles import STYLE_DANGER, styled_button
from services.cleanup import check_system_resources, cleanup_job_workspace, get_job_workspace
from services.downloader import DownloadCancelledError, DownloadSizeExceededError, download_direct_url
from services.ffprobe import probe_media
from services.group_auth import check_group_access
from services.progress import ProgressReporter
from services.queue import generate_job_id, queue_manager
from services.subscription import enforce_force_subscription
from utils.formatting import escape_html, safe_edit_text
from utils.limits import get_effective_limits
from utils.permissions import check_pm_access, check_user_not_banned
from utils.validators import validate_url_ssrf


def register_direct_download_handlers(app: Client) -> None:
    @app.on_message(filters.command("ddl"))
    async def cmd_ddl(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await check_pm_access(message):
            return
        user = message.from_user
        if not user:
            return

        is_grp = message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        group_id = message.chat.id if is_grp else None

        allowed_grp, group_doc, grp_err = await check_group_access(message, "ddl")
        if not allowed_grp:
            await message.reply_text(grp_err)
            return

        if not await enforce_force_subscription(client, message, group_id=group_id):
            return

        admin_settings = await db.get_admin_settings()
        if admin_settings.get("maintenance_mode") or admin_settings.get("stop_new_jobs"):
            await message.reply_text("🔧 Bot is currently in maintenance mode and not accepting new jobs.")
            return

        args = message.text.split(maxsplit=1) if message.text else []
        if len(args) < 2 or not args[1].strip():
            await message.reply_text(
                "🌐 <b>Direct Download &amp; Encode</b>\n\n"
                "Usage:\n"
                "• <code>/ddl https://example.com/video.mp4</code>\n"
                "• <code>/ddl https://example.com/video.mp4 | Custom Output Name</code>"
            )
            return

        raw_arg = args[1].strip()
        custom_filename = ""
        if "|" in raw_arg:
            url_part, name_part = raw_arg.split("|", 1)
            url = url_part.strip()
            custom_filename = name_part.strip()[:120]
        else:
            url = raw_arg

        ok_ssrf, ssrf_err, _ = await validate_url_ssrf(url)
        if not ok_ssrf:
            await message.reply_text(f"⛔ <b>Invalid or Unsafe URL:</b> {escape_html(ssrf_err)}")
            return

        limits = await get_effective_limits(user.id, group_doc=group_doc)
        if not limits.allow_ddl:
            await message.reply_text("🔒 Direct URL downloads (/ddl) are restricted for your tier by an administrator.")
            return
        user_active = await db.count_active_jobs_for_user(user.id, include_queued=True)
        if user_active >= limits.max_concurrent_jobs:
            await message.reply_text(
                f"⏳ You can only run <b>{limits.max_concurrent_jobs}</b> task(s) at a time "
                f"({user_active}/{limits.max_concurrent_jobs} active/queued). "
                "Wait for completion or cancel with /cancel."
            )
            return
        usage = await db.get_daily_usage(user.id)
        if limits.daily_limit > 0 and int(usage.get("accepted_jobs", 0)) >= limits.daily_limit:
            await message.reply_text(
                f"📊 Daily quota exhausted ({usage.get('accepted_jobs')}/{limits.daily_limit} jobs used today)."
            )
            return

        ok_res, res_err = check_system_resources()
        if not ok_res:
            await message.reply_text(res_err)
            return

        source_key = queue_manager.build_source_key(user.id, "url", url)
        dup_id = queue_manager.is_duplicate_source(source_key)
        if dup_id:
            await message.reply_text(f"⚠️ This URL is already queued/processing as job <code>{dup_id}</code>.")
            return

        job_id = generate_job_id()
        work_dir = get_job_workspace(job_id)
        cancel_ev = asyncio.Event()
        register_inspect_cancel(job_id, user.id, url[:60], cancel_ev)
        status_msg = await message.reply_text(
            f"🌐 Validating &amp; downloading URL for job <code>{job_id}</code>...",
            reply_markup=InlineKeyboardMarkup(
                [[styled_button("❌ Cancel", callback_data=f"enc:cancel:{job_id}", style=STYLE_DANGER)]]
            ),
        )
        reporter = ProgressReporter(status_msg, min_interval=4.5)
        max_bytes = limits.max_file_size_mb * 1024 * 1024

        try:
            local_path = await download_direct_url(
                url=url,
                dest_dir=work_dir,
                job_id=job_id,
                max_bytes=max_bytes,
                reporter=reporter,
                cancel_event=cancel_ev,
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
                chat_id=message.chat.id,
                group_id=group_id,
                source_type="url",
                local_path=local_path,
                media=media_info,
                source_message=message,
                group_doc=group_doc,
                job_id=job_id,
                source_url=url,
                custom_filename=custom_filename,
            )

            user_doc = await db.get_user(user.id)
            if user_doc and (user_doc.get("user_settings") or {}).get("auto_encode"):
                ok, msg_txt, _ = await queue_manager.enqueue_job(
                    job_doc=job_doc,
                    source_message=message,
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

            text, kb = await render_encoding_view(job_id, view="main")
            await safe_edit_text(status_msg, text, reply_markup=kb)

        except (DownloadCancelledError, DownloadSizeExceededError, ValueError) as exc:
            cleanup_job_workspace(job_id)
            await safe_edit_text(status_msg, f"❌ {escape_html(str(exc))}")
        except Exception as exc:
            cleanup_job_workspace(job_id)
            await safe_edit_text(status_msg, f"❌ Direct download failed: <code>{escape_html(str(exc)[:300])}</code>")
        finally:
            clear_inspect_cancel(job_id)
