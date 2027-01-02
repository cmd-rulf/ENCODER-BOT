"""
Resource-controlled asynchronous encoding queue with priority scheduling,
concurrency enforcement (global, per-user, per-group), duplicate protection,
cancellation, timeout, and MongoDB persistence.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, Message

from config import config
from database import db, utcnow
from keyboards.styles import STYLE_DANGER, styled_button
from services.cleanup import (
    check_system_resources,
    cleanup_job_workspace,
    get_job_workspace,
    get_memory_profile,
    trim_process_memory,
)
from services.downloader import (
    DownloadCancelledError,
    DownloadSizeExceededError,
    download_direct_url,
    download_telegram_media,
)
from services.encoder import (
    EncodingCancelledError,
    EncodingTimeoutError,
    run_encode_job,
    run_merge_job,
)
from services.ffmpeg import resolve_output_filename
from services.ffprobe import MediaInfo, probe_media
from services.progress import ProgressReporter
from services.quota import record_job_terminal_usage, release_quota_if_prestart, reserve_quota_for_job
from services.uploader import (
    UploadCancelledError,
    build_completion_caption,
    deliver_to_private_or_fallback,
    upload_encoded_media,
)
from utils.formatting import escape_html, format_bytes
from utils.limits import get_effective_limits
from utils.logger import logger
from utils.validators import sanitize_filename


@dataclass
class ActiveJobRuntime:
    job_id: str
    user_id: int
    group_id: Optional[int]
    chat_id: int
    source_key: str
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    status_message: Optional[Message] = None
    source_message: Optional[Message] = None  # Replied Telegram message for TG downloads
    local_input_path: Optional[str] = None
    media_info: Optional[MediaInfo] = None
    merge_messages: Dict[int, Message] = field(default_factory=dict)


class JobQueueManager:
    """Manages queued & active encoding jobs across workers."""

    def __init__(self) -> None:
        self._queue: asyncio.PriorityQueue[Tuple[int, int, str]] = asyncio.PriorityQueue()
        self._seq = itertools.count(1)
        self._workers: List[asyncio.Task] = []
        self._running = False
        self._runtimes: Dict[str, ActiveJobRuntime] = {}
        self._active_source_keys: Dict[str, str] = {}  # source_key -> job_id
        self._active_job_ids: set[str] = set()
        self._ffmpeg_semaphore: Optional[asyncio.Semaphore] = None
        self._dispatch_lock = asyncio.Lock()
        self._cleanup_task: Optional[asyncio.Task] = None
        self._started_monotonic: float = time.monotonic()

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self._started_monotonic

    @property
    def active_count(self) -> int:
        return len(self._active_job_ids)

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    @property
    def worker_count(self) -> int:
        return len([w for w in self._workers if not w.done()])

    def get_runtime(self, job_id: str) -> Optional[ActiveJobRuntime]:
        return self._runtimes.get(job_id)

    async def start(self, client: Client) -> None:
        if self._running:
            return
        self._running = True
        self._started_monotonic = time.monotonic()
        interrupted = await db.mark_interrupted_jobs_on_startup()
        if interrupted:
            logger.info("Marked %d leftover job(s) from previous run as interrupted.", interrupted)

        admin_settings = await db.get_admin_settings()
        num_workers = max(1, int(admin_settings.get("concurrent_job_limit", config.MAX_CONCURRENT_JOBS)))
        max_ffmpeg = max(1, int(admin_settings.get("max_ffmpeg_processes", config.MAX_FFMPEG_PROCESSES)))
        mem_profile = get_memory_profile()
        if mem_profile.is_strict_low_memory:
            capped = max(1, mem_profile.recommended_max_ffmpeg)
            if num_workers > capped or max_ffmpeg > capped:
                logger.info(
                    "Low-memory host (%.0f MB RAM): capping workers (%d->%d) and FFmpeg processes (%d->%d).",
                    mem_profile.total_ram_mb,
                    num_workers,
                    capped,
                    max_ffmpeg,
                    capped,
                )
                num_workers = min(num_workers, capped)
                max_ffmpeg = min(max_ffmpeg, capped)
        self._ffmpeg_semaphore = asyncio.Semaphore(max_ffmpeg)

        for idx in range(num_workers):
            task = asyncio.create_task(self._worker_loop(client, idx + 1), name=f"enc-worker-{idx+1}")
            self._workers.append(task)
        self._cleanup_task = asyncio.create_task(self._periodic_cleanup_loop(), name="enc-cleanup")
        logger.info("Started JobQueueManager with %d worker(s) and max %d FFmpeg process(es).", num_workers, max_ffmpeg)

    async def stop(self) -> None:
        self._running = False
        for rt in list(self._runtimes.values()):
            rt.cancel_event.set()
        if self._cleanup_task:
            self._cleanup_task.cancel()
        for w in self._workers:
            w.cancel()
        tasks = list(self._workers) + ([self._cleanup_task] if self._cleanup_task else [])
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._workers.clear()
        self._cleanup_task = None

    async def _periodic_cleanup_loop(self) -> None:
        from handlers.batch import evict_expired_batch_drafts
        from handlers.merge import evict_expired_merge_drafts
        from handlers.state import evict_expired_configuring_sessions
        from services.cleanup import cleanup_stale_temp_dirs

        while self._running:
            try:
                await asyncio.sleep(300)
                evicted = evict_expired_configuring_sessions(max_age_seconds=1200)
                evicted += evict_expired_batch_drafts(max_age_seconds=1200)
                evicted += evict_expired_merge_drafts(max_age_seconds=1200)
                stale = cleanup_stale_temp_dirs(max_age_seconds=3600 * 6)
                if evicted or stale:
                    trim_process_memory()
                    logger.info("Periodic cleanup: evicted %d expired session(s), %d stale dir(s).", evicted, stale)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Periodic cleanup error: %s", exc)

    def build_source_key(self, user_id: int, source_type: str, identifier: str) -> str:
        return f"{user_id}:{source_type}:{identifier}"

    def is_duplicate_source(self, source_key: str) -> Optional[str]:
        return self._active_source_keys.get(source_key)

    async def enqueue_job(
        self,
        job_doc: Dict[str, Any],
        source_message: Optional[Message] = None,
        status_message: Optional[Message] = None,
        local_input_path: Optional[str] = None,
        media_info: Optional[MediaInfo] = None,
        group_doc: Optional[Dict[str, Any]] = None,
        source_key: str = "",
        merge_messages: Optional[Dict[int, Message]] = None,
    ) -> Tuple[bool, str, int]:
        """
        Validates maintenance, resources, duplicates, concurrency limits, and atomic daily quota,
        then queues the job.
        Returns (accepted, message, queue_position).
        """
        job_id = job_doc["job_id"]
        user_id = job_doc["user_id"]
        group_id = job_doc.get("group_id")

        admin_settings = await db.get_admin_settings()
        if admin_settings.get("maintenance_mode") or admin_settings.get("stop_new_jobs"):
            return False, "🔧 Bot is currently in maintenance mode and not accepting new jobs.", 0

        max_q = int(admin_settings.get("max_queue_size", config.MAX_QUEUE_SIZE))
        if max_q > 0 and self._queue.qsize() >= max_q:
            return False, f"⏳ Server queue is currently full ({self._queue.qsize()}/{max_q}). Please try again shortly.", 0

        if source_key and source_key in self._active_source_keys:
            existing_id = self._active_source_keys[source_key]
            return False, f"⚠️ This media is already queued/processing as job <code>{existing_id}</code>.", 0

        ok_res, res_msg = check_system_resources()
        if not ok_res:
            return False, res_msg, 0

        limits = await get_effective_limits(user_id, group_doc=group_doc)

        # Check file size if known upfront
        file_size = int(job_doc.get("file_size") or 0)
        max_bytes = limits.max_file_size_mb * 1024 * 1024
        if file_size > 0 and max_bytes > 0 and file_size > max_bytes:
            return (
                False,
                f"❌ File size ({format_bytes(file_size)}) exceeds your tier limit "
                f"({limits.max_file_size_mb} MB).",
                0,
            )

        # Per-user task concurrency cap:
        # Non-batch tasks strictly enforce limits.max_concurrent_jobs (default 1 for free users).
        # Batch items share a single batch_id and may queue up to max_batch_size while workers
        # still execute at most limits.max_concurrent_jobs concurrently.
        user_queued_or_active = await db.count_active_jobs_for_user(user_id, include_queued=True)
        is_batch_item = bool(job_doc.get("batch_id"))
        queue_cap = (
            max(limits.max_concurrent_jobs, limits.max_batch_size)
            if is_batch_item
            else limits.max_concurrent_jobs
        )
        if user_queued_or_active >= queue_cap:
            return (
                False,
                f"⏳ You can only run <b>{limits.max_concurrent_jobs}</b> task(s) at a time "
                f"({user_queued_or_active}/{queue_cap} active/queued). "
                "Wait for completion or cancel with /cancel.",
                0,
            )

        # Per-group queue cap
        if group_id is not None and group_doc:
            grp_max = int(group_doc.get("group_settings", {}).get("max_concurrent_jobs", config.GROUP_MAX_CONCURRENT_JOBS))
            grp_cap = max(grp_max, limits.max_batch_size)
            if grp_max > 0:
                grp_active = await db.count_active_jobs_for_group(group_id, include_queued=True)
                if grp_active >= grp_cap:
                    return (
                        False,
                        f"⏳ This group has reached its queued/active job limit ({grp_active}/{grp_cap}).",
                        0,
                    )

        # Atomic daily quota reservation
        ok_quota, _, quota_err = await reserve_quota_for_job(job_id, user_id, group_doc=group_doc)
        if not ok_quota:
            return False, quota_err, 0

        await db.update_job(job_id, {"status": "queued"})
        rt = ActiveJobRuntime(
            job_id=job_id,
            user_id=user_id,
            group_id=group_id,
            chat_id=job_doc["chat_id"],
            source_key=source_key,
            status_message=status_message,
            source_message=source_message,
            local_input_path=local_input_path,
            media_info=media_info,
            merge_messages=merge_messages or {},
        )
        self._runtimes[job_id] = rt
        if source_key:
            self._active_source_keys[source_key] = job_id

        pos = self._queue.qsize() + 1
        await self._queue.put((limits.queue_priority, next(self._seq), job_id))
        return True, f"Queued at position #{pos}", pos

    async def cancel_job(self, job_id: str, cancelled_by: int | None = None) -> Tuple[bool, str]:
        job = await db.get_job(job_id)
        if not job:
            return False, "Job not found."

        status = job.get("status")
        if status in {"completed", "failed", "cancelled", "interrupted"}:
            return False, f"Job <code>{job_id}</code> is already {status}."

        rt = self._runtimes.get(job_id)
        if rt:
            rt.cancel_event.set()

        if status in {"configuring", "queued"}:
            released = await release_quota_if_prestart(job_id, count_as_cancelled=True)
            await db.update_job(
                job_id,
                {
                    "status": "cancelled",
                    "error_message": f"Cancelled by user {cancelled_by}" if cancelled_by else "Cancelled.",
                    "completed_at": utcnow(),
                },
            )
            if not released:
                await record_job_terminal_usage(job_id, "cancelled")
            self._cleanup_runtime(job_id)
            cleanup_job_workspace(job_id)
            return True, f"🚫 Job <code>{job_id}</code> cancelled."

        await db.update_job(
            job_id,
            {
                "status": "cancelled",
                "error_message": f"Cancelled during {status}.",
                "completed_at": utcnow(),
            },
        )
        return True, f"🛑 Cancellation signal sent to active job <code>{job_id}</code>."

    async def cancel_all_jobs(
        self,
        statuses: tuple[str, ...] = ("queued", "downloading", "encoding", "uploading"),
        user_id: Optional[int] = None,
    ) -> int:
        query: Dict[str, Any] = {"status": {"$in": list(statuses)}}
        if user_id is not None:
            query["user_id"] = user_id
        jobs = await db.list_jobs(query, limit=500)
        count = 0
        for j in jobs:
            ok, _ = await self.cancel_job(j["job_id"], cancelled_by=user_id)
            if ok:
                count += 1
        return count

    async def cancel_user_jobs(
        self,
        user_id: int,
        include_configuring: bool = True,
    ) -> int:
        statuses: tuple[str, ...] = (
            ("configuring", "queued", "downloading", "encoding", "uploading")
            if include_configuring
            else ("queued", "downloading", "encoding", "uploading")
        )
        return await self.cancel_all_jobs(statuses=statuses, user_id=user_id)

    def _cleanup_runtime(self, job_id: str) -> None:
        rt = self._runtimes.pop(job_id, None)
        if rt and rt.source_key:
            self._active_source_keys.pop(rt.source_key, None)
        self._active_job_ids.discard(job_id)

    async def _worker_loop(self, client: Client, worker_id: int) -> None:
        logger.debug("Queue worker #%d started.", worker_id)
        while self._running:
            try:
                priority, seq, job_id = await self._queue.get()
            except asyncio.CancelledError:
                break

            try:
                deferred = False
                async with self._dispatch_lock:
                    job = await db.get_job(job_id)
                    if job and job.get("status") == "queued":
                        grp_doc = await db.get_group(job["group_id"]) if job.get("group_id") else None
                        lim = await get_effective_limits(job["user_id"], group_doc=grp_doc)
                        running_user = await db.count_active_jobs_for_user(job["user_id"], include_queued=False)
                        running_grp = (
                            await db.count_active_jobs_for_group(job["group_id"], include_queued=False)
                            if job.get("group_id") is not None
                            else 0
                        )
                        grp_max = (
                            int(grp_doc.get("group_settings", {}).get("max_concurrent_jobs", config.GROUP_MAX_CONCURRENT_JOBS))
                            if grp_doc
                            else 0
                        )
                        if running_user >= lim.max_concurrent_jobs or (grp_max > 0 and running_grp >= grp_max):
                            await self._queue.put((priority, seq, job_id))
                            deferred = True
                        else:
                            await db.update_job(job_id, {"status": "downloading", "started_at": utcnow()})
                if deferred:
                    await asyncio.sleep(1.5)
                    continue
                await self._process_job(client, job_id)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Unhandled error in worker #%d for job %s: %s", worker_id, job_id, exc)
            finally:
                self._queue.task_done()

    async def _process_job(self, client: Client, job_id: str) -> None:
        job = await db.get_job(job_id)
        rt = self._runtimes.get(job_id)
        if not job or not rt:
            return
        if job.get("status") == "cancelled" or rt.cancel_event.is_set():
            self._cleanup_runtime(job_id)
            return

        self._active_job_ids.add(job_id)
        work_dir = get_job_workspace(job_id)
        cancel_kb = InlineKeyboardMarkup(
            [[styled_button("❌ Cancel Job", callback_data=f"job:cancel:{job_id}", style=STYLE_DANGER)]]
        )
        reporter = ProgressReporter(
            rt.status_message,
            min_interval=4.5,
            reply_markup_factory=lambda: cancel_kb,
        )

        admin_settings = await db.get_admin_settings()
        group_doc = await db.get_group(job["group_id"]) if job.get("group_id") else None
        limits = await get_effective_limits(job["user_id"], group_doc=group_doc)
        max_bytes = limits.max_file_size_mb * 1024 * 1024

        try:
            await db.update_job(job_id, {"started_at": utcnow()})
            source_type = job.get("source_type", "telegram")
            enc_settings = job.get("encoding_settings") or {}
            out_fmt = str(enc_settings.get("output_format", "mp4")).lower()
            reply_to_id = rt.source_message.id if rt.source_message else None

            if source_type == "merge":
                merge_items = job.get("merge_items") or []
                if len(merge_items) < 2:
                    raise ValueError("Merge job requires at least 2 input clips.")
                await db.update_job(job_id, {"status": "downloading"})
                merge_paths: List[str] = []
                merge_medias: List[MediaInfo] = []
                total_orig_size = 0

                for idx, item in enumerate(merge_items):
                    if rt.cancel_event.is_set():
                        raise DownloadCancelledError("Merge cancelled.")
                    clip_dir = os.path.join(work_dir, f"clip_{idx}")
                    os.makedirs(clip_dir, exist_ok=True)
                    await reporter.update(
                        f"📥 Downloading merge clip <b>{idx + 1}/{len(merge_items)}</b> (<code>{job_id}</code>)...",
                        force=True,
                    )
                    if item["type"] == "url":
                        c_path = await download_direct_url(
                            url=item["url"],
                            dest_dir=clip_dir,
                            job_id=job_id,
                            max_bytes=max_bytes,
                            reporter=reporter,
                            cancel_event=rt.cancel_event,
                        )
                    else:
                        msg_obj = rt.merge_messages.get(idx)
                        if not msg_obj:
                            raise RuntimeError(f"Source Telegram message for clip #{idx + 1} is unavailable.")
                        c_path = await download_telegram_media(
                            client=client,
                            message=msg_obj,
                            dest_dir=clip_dir,
                            job_id=job_id,
                            max_bytes=max_bytes,
                            reporter=reporter,
                            cancel_event=rt.cancel_event,
                            file_name_hint=item.get("file_name") or f"clip_{idx + 1}.mp4",
                        )
                    await db.increment_global_stat("total_downloads", 1)
                    await db.increment_user_stat(job["user_id"], "downloads_count", 1)
                    c_media = await probe_media(c_path)
                    merge_paths.append(c_path)
                    merge_medias.append(c_media)
                    total_orig_size += c_media.file_size or os.path.getsize(c_path)

                rt.merge_messages.clear()
                rt.source_message = None
                rt.media_info = None
                trim_process_memory()

                total_dur = sum(max(0.0, m.duration) for m in merge_medias)
                if limits.max_duration_sec > 0 and total_dur > limits.max_duration_sec:
                    raise ValueError(
                        f"Combined merge duration ({int(total_dur)}s) exceeds your tier limit "
                        f"({limits.max_duration_sec}s)."
                    )
                orig_size = total_orig_size
                fallback_name = job.get("file_name") or f"merged_{job_id}.{out_fmt}"
                out_name = resolve_output_filename(
                    custom_filename=enc_settings.get("custom_filename"),
                    fallback_name=fallback_name,
                    out_fmt=out_fmt,
                    append_encoded_default=False,
                )
                output_path = os.path.join(work_dir, out_name)
                media = MediaInfo(
                    file_path=output_path,
                    file_name=out_name,
                    file_size=orig_size,
                    format_name=out_fmt,
                    duration=total_dur,
                    bitrate=0,
                )
                await db.update_job(job_id, {"file_name": out_name, "file_size": orig_size})
                await db.update_job(job_id, {"status": "encoding"})
                await reporter.update(f"🔗 Merging {len(merge_paths)} clips for job <code>{job_id}</code>...", force=True)

                assert self._ffmpeg_semaphore is not None
                async with self._ffmpeg_semaphore:
                    enc_summary = await run_merge_job(
                        input_paths=merge_paths,
                        medias=merge_medias,
                        output_path=output_path,
                        settings=enc_settings,
                        job_id=job_id,
                        work_dir=work_dir,
                        reporter=reporter,
                        cancel_event=rt.cancel_event,
                        max_encoding_duration=int(admin_settings.get("max_encoding_duration", config.MAX_ENCODING_DURATION)),
                    )
            else:
                input_path = rt.local_input_path

                # 1. Download if needed
                if not input_path or not os.path.exists(input_path):
                    await db.update_job(job_id, {"status": "downloading"})
                    if source_type == "url":
                        await reporter.update(f"🌐 Starting direct download for job <code>{job_id}</code>...", force=True)
                        input_path = await download_direct_url(
                            url=job["source_url"],
                            dest_dir=work_dir,
                            job_id=job_id,
                            max_bytes=max_bytes,
                            reporter=reporter,
                            cancel_event=rt.cancel_event,
                        )
                        await db.increment_global_stat("total_downloads", 1)
                        await db.increment_user_stat(job["user_id"], "downloads_count", 1)
                    else:
                        if not rt.source_message:
                            raise RuntimeError("Source Telegram message is unavailable.")
                        await reporter.update(f"⬇️ Starting Telegram download for job <code>{job_id}</code>...", force=True)
                        input_path = await download_telegram_media(
                            client=client,
                            message=rt.source_message,
                            dest_dir=work_dir,
                            job_id=job_id,
                            max_bytes=max_bytes,
                            reporter=reporter,
                            cancel_event=rt.cancel_event,
                            file_name_hint=job.get("file_name") or "video.mp4",
                        )
                        await db.increment_global_stat("total_downloads", 1)
                        await db.increment_user_stat(job["user_id"], "downloads_count", 1)

                if rt.cancel_event.is_set():
                    raise EncodingCancelledError("Cancelled before encoding.")

                # 2. FFprobe inspection
                media = rt.media_info
                if not media:
                    media = await probe_media(input_path)
                rt.source_message = None
                rt.media_info = None
                trim_process_memory()
                if limits.max_duration_sec > 0 and media.duration > limits.max_duration_sec:
                    raise ValueError(
                        f"Video duration ({int(media.duration)}s) exceeds your tier limit "
                        f"({limits.max_duration_sec}s)."
                    )
                orig_size = media.file_size or os.path.getsize(input_path)
                await db.update_job(job_id, {"file_name": media.file_name, "file_size": orig_size})

                # 3. FFmpeg encoding (under semaphore)
                await db.update_job(job_id, {"status": "encoding"})
                await reporter.update(f"⚙️ Preparing FFmpeg for job <code>{job_id}</code>...", force=True)

                out_name = resolve_output_filename(
                    custom_filename=enc_settings.get("custom_filename"),
                    fallback_name=media.file_name,
                    out_fmt=out_fmt,
                    append_encoded_default=True,
                    input_path=input_path,
                )
                output_path = os.path.join(work_dir, out_name)

                assert self._ffmpeg_semaphore is not None
                async with self._ffmpeg_semaphore:
                    enc_summary = await run_encode_job(
                        input_path=input_path,
                        output_path=output_path,
                        media=media,
                        settings=enc_settings,
                        job_id=job_id,
                        reporter=reporter,
                        cancel_event=rt.cancel_event,
                        hw_accel_allowed=bool(admin_settings.get("hw_accel_enabled", True)),
                        max_encoding_duration=int(admin_settings.get("max_encoding_duration", config.MAX_ENCODING_DURATION)),
                    )

            if rt.cancel_event.is_set():
                raise UploadCancelledError("Cancelled before upload.")

            # 4. Upload
            await db.update_job(job_id, {"status": "uploading"})
            encoded_size = enc_summary["output_size"]
            res_label = enc_settings.get("resolution", "original")
            if res_label == "custom":
                res_label = enc_settings.get("custom_resolution") or "custom"
            caption = build_completion_caption(
                file_name=os.path.basename(output_path),
                original_size=orig_size,
                encoded_size=encoded_size,
                encode_seconds=enc_summary["duration_sec"],
                codec=enc_summary["used_codec"],
                resolution=res_label,
                output_format=out_fmt,
            )

            delivery_mode = job.get("delivery_mode", "chat")
            thumb_mode = enc_settings.get("thumb_mode", "custom")
            job_thumb_path = None
            job_thumb_fid = None
            if thumb_mode != "auto":
                cand_path = str(enc_settings.get("custom_thumb_path") or "").strip()
                if cand_path and os.path.exists(cand_path):
                    job_thumb_path = cand_path
                else:
                    job_thumb_fid = str(enc_settings.get("custom_thumb_file_id") or "").strip() or None
                    if not job_thumb_fid:
                        u_doc = await db.get_user(job["user_id"])
                        job_thumb_fid = str(((u_doc or {}).get("user_settings") or {}).get("custom_thumb_file_id") or "").strip() or None

            if job.get("group_id") and delivery_mode == "private":
                await deliver_to_private_or_fallback(
                    client=client,
                    user_id=job["user_id"],
                    group_chat_id=job["chat_id"],
                    reply_to_message_id=reply_to_id,
                    output_path=output_path,
                    caption=caption,
                    job_id=job_id,
                    reporter=reporter,
                    cancel_event=rt.cancel_event,
                    bot_username=config.BOT_USERNAME,
                    custom_thumb_path=job_thumb_path,
                    custom_thumb_file_id=job_thumb_fid,
                )
            else:
                await upload_encoded_media(
                    client=client,
                    target_chat_id=job["chat_id"],
                    reply_to_message_id=reply_to_id,
                    output_path=output_path,
                    caption=caption,
                    job_id=job_id,
                    reporter=reporter,
                    cancel_event=rt.cancel_event,
                    custom_thumb_path=job_thumb_path,
                    custom_thumb_file_id=job_thumb_fid,
                )

            # 5. Update stats & completion
            bytes_saved = max(0, orig_size - encoded_size)
            await db.update_job(
                job_id,
                {
                    "status": "completed",
                    "output_size": encoded_size,
                    "completed_at": utcnow(),
                },
            )
            await record_job_terminal_usage(job_id, "completed")
            await db.increment_global_stat("total_encoded", 1)
            await db.increment_global_stat("total_uploads", 1)
            await db.increment_global_stat("total_bytes_saved", bytes_saved)
            await db.increment_user_stat(job["user_id"], "encoded_count", 1)
            await db.increment_user_stat(job["user_id"], "uploads_count", 1)
            await db.increment_user_stat(job["user_id"], "bytes_saved", bytes_saved)

            if rt.status_message:
                try:
                    await rt.status_message.delete()
                except Exception:
                    await reporter.update(f"✅ Job <code>{job_id}</code> completed!", force=True)

            await self._notify_log_channel(
                client,
                f"✅ <b>Job Completed</b> | <code>{job_id}</code> | User: <code>{job['user_id']}</code>\n"
                f"📄 {escape_html(media.file_name)} ({format_bytes(orig_size)} → {format_bytes(encoded_size)})",
            )

        except (DownloadCancelledError, EncodingCancelledError, UploadCancelledError):
            await db.update_job(
                job_id,
                {"status": "cancelled", "error_message": "Cancelled by user.", "completed_at": utcnow()},
            )
            await record_job_terminal_usage(job_id, "cancelled")
            if rt.status_message:
                try:
                    await rt.status_message.edit_text(f"🚫 Job <code>{job_id}</code> was cancelled.")
                except Exception:
                    pass
        except (DownloadSizeExceededError, EncodingTimeoutError, ValueError) as exc:
            await db.update_job(
                job_id,
                {"status": "failed", "error_message": str(exc), "completed_at": utcnow()},
            )
            await record_job_terminal_usage(job_id, "failed")
            if rt.status_message:
                try:
                    await rt.status_message.edit_text(f"❌ <b>Job Failed</b> (<code>{job_id}</code>)\n\n{escape_html(str(exc))}")
                except Exception:
                    pass
        except Exception as exc:
            logger.exception("Job %s failed: %s", job_id, exc)
            await db.update_job(
                job_id,
                {"status": "failed", "error_message": str(exc)[:500], "completed_at": utcnow()},
            )
            await record_job_terminal_usage(job_id, "failed")
            if rt.status_message:
                try:
                    await rt.status_message.edit_text(
                        f"❌ <b>Job Failed</b> (<code>{job_id}</code>)\n\n<code>{escape_html(str(exc)[:300])}</code>"
                    )
                except Exception:
                    pass
            await self._notify_log_channel(
                client,
                f"❌ <b>Job Failed</b> | <code>{job_id}</code> | User: <code>{job['user_id']}</code>\n"
                f"Error: <code>{escape_html(str(exc)[:300])}</code>",
            )
        finally:
            self._cleanup_runtime(job_id)
            if admin_settings.get("auto_cleanup", True):
                cleanup_job_workspace(job_id)
            trim_process_memory()

    async def _notify_log_channel(self, client: Client, text: str) -> None:
        if not config.LOG_CHANNEL:
            return
        try:
            await client.send_message(config.LOG_CHANNEL, text)
        except Exception:
            pass


def generate_job_id() -> str:
    return uuid.uuid4().hex[:10]


queue_manager = JobQueueManager()
