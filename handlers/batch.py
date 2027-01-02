"""
/batch processing handler for multiple Telegram files and HTTP/HTTPS URLs.
Enforces max_batch_size and daily quota strictly so batches never bypass user limits.
"""

from __future__ import annotations

import copy
import time
import uuid
from typing import Any, Dict, List

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.download import extract_media_descriptor
from handlers.state import clamp_settings_to_limits, clear_awaiting_input, set_awaiting_input
from keyboards.styles import STYLE_DANGER, STYLE_SUCCESS, styled_button
from services.ffmpeg import default_encoding_settings
from services.group_auth import check_group_access
from services.queue import generate_job_id, queue_manager
from services.quota import get_remaining_daily_quota
from services.subscription import enforce_force_subscription
from utils.formatting import escape_html, format_bytes, safe_edit_text
from utils.limits import get_effective_limits
from utils.permissions import check_pm_access, check_user_not_banned, verify_callback_owner
from utils.validators import validate_url_ssrf


# Active batch collection drafts keyed by batch_id
BATCH_DRAFTS: Dict[str, Dict[str, Any]] = {}
_MAX_BATCH_DRAFTS = 200


def evict_expired_batch_drafts(max_age_seconds: int = 1200) -> int:
    now = time.monotonic()
    expired = [
        bid
        for bid, d in list(BATCH_DRAFTS.items())
        if (now - float(d.get("created_at_mono", now))) >= max_age_seconds
    ]
    for bid in expired:
        BATCH_DRAFTS.pop(bid, None)
    return len(expired)


def _batch_keyboard(batch_id: str, items: List[Dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = []
    for idx, item in enumerate(items[:10]):
        label = item.get("file_name") or item.get("url", "Item")
        rows.append(
            [
                styled_button(
                    f"❌ Remove #{idx+1}: {label[:28]}",
                    callback_data=f"bat:rm:{batch_id}:{idx}",
                    style=STYLE_DANGER,
                )
            ]
        )
    if items:
        rows.append(
            [
                styled_button(f"▶️ Start Batch ({len(items)})", callback_data=f"bat:go:{batch_id}", style=STYLE_SUCCESS),
                styled_button("🛑 Cancel Batch", callback_data=f"bat:cancel:{batch_id}", style=STYLE_DANGER),
            ]
        )
    else:
        rows.append([styled_button("🛑 Cancel Batch", callback_data=f"bat:cancel:{batch_id}", style=STYLE_DANGER)])
    return InlineKeyboardMarkup(rows)


def _format_batch_text(batch_id: str, draft: Dict[str, Any]) -> str:
    items = draft["items"]
    max_allowed = draft["max_allowed"]
    lines = [
        f"📦 <b>BATCH QUEUE BUILDER</b> (<code>{batch_id}</code>)\n",
        f"• Items added: <b>{len(items)} / {max_allowed}</b>",
        "• Send videos/documents or direct HTTP/HTTPS URLs (one per message or space-separated).",
        "• Click <b>Start Batch</b> when ready.\n",
    ]
    for idx, it in enumerate(items, start=1):
        kind = "🌐 URL" if it["type"] == "url" else "📄 TG"
        name = escape_html(it.get("file_name") or it.get("url", ""))
        size_s = f" ({format_bytes(it['file_size'])})" if it.get("file_size") else ""
        lines.append(f"{idx}. [{kind}] <code>{name[:48]}</code>{size_s}")
    return "\n".join(lines)


async def add_item_to_batch_draft(
    client: Client,
    batch_id: str,
    message: Message,
) -> tuple[bool, str]:
    draft = BATCH_DRAFTS.get(batch_id)
    if not draft:
        return False, "Batch session expired."

    items = draft["items"]
    max_allowed = draft["max_allowed"]
    max_bytes = draft["max_file_size_mb"] * 1024 * 1024

    # Check if message contains video/document
    valid, fname, fsize = extract_media_descriptor(message)
    if valid:
        if len(items) >= max_allowed:
            return False, f"⚠️ Batch limit reached ({max_allowed} items max based on batch/daily quota)."
        if fsize > 0 and max_bytes > 0 and fsize > max_bytes:
            return False, f"❌ {fname} exceeds max file size ({draft['max_file_size_mb']} MB)."
        items.append(
            {
                "type": "telegram",
                "file_name": fname,
                "file_size": fsize,
                "message": message,
            }
        )
        return True, f"Added {fname}"

    # Check for URLs in text
    text = (message.text or message.caption or "").strip()
    urls = [tok for tok in text.split() if tok.lower().startswith(("http://", "https://"))]
    if not urls:
        return False, "Send a valid video/document or HTTP/HTTPS URL."

    added = 0
    for url in urls:
        if len(items) >= max_allowed:
            break
        ok, err, _ = await validate_url_ssrf(url)
        if not ok:
            return False, f"⛔ URL rejected ({err})"
        items.append({"type": "url", "url": url, "file_name": url.split("/")[-1][:60] or "url_video.mp4", "file_size": 0})
        added += 1

    return True, f"Added {added} URL(s)"


def register_batch_handlers(app: Client) -> None:
    @app.on_message(filters.command("batch"))
    async def cmd_batch(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await check_pm_access(message):
            return
        user = message.from_user
        if not user:
            return

        is_grp = message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        group_id = message.chat.id if is_grp else None

        allowed_grp, group_doc, grp_err = await check_group_access(message, "batch")
        if not allowed_grp:
            await message.reply_text(grp_err)
            return

        if not await enforce_force_subscription(client, message, group_id=group_id):
            return

        remaining, accepted, daily_limit, limits = await get_remaining_daily_quota(
            user.id, group_doc=group_doc
        )
        if not limits.allow_batch:
            await message.reply_text("🔒 Batch processing (/batch) is restricted for your tier by an administrator.")
            return
        user_active = await db.count_active_jobs_for_user(user.id, include_queued=True)
        if user_active >= limits.max_concurrent_jobs:
            await message.reply_text(
                f"⏳ You can only run <b>{limits.max_concurrent_jobs}</b> task(s) at a time "
                f"({user_active}/{limits.max_concurrent_jobs} active/queued). "
                "Wait for completion or cancel with /cancel."
            )
            return
        if remaining is not None and remaining <= 0:
            await message.reply_text(
                f"📊 Daily quota exhausted ({accepted}/{daily_limit}). Cannot start a batch."
            )
            return

        max_allowed = limits.max_batch_size
        if remaining is not None:
            max_allowed = min(max_allowed, remaining)

        if max_allowed <= 0:
            await message.reply_text("📊 No remaining batch quota available today.")
            return

        batch_id = uuid.uuid4().hex[:8]
        draft: Dict[str, Any] = {
            "batch_id": batch_id,
            "user_id": user.id,
            "chat_id": message.chat.id,
            "group_id": group_id,
            "group_doc": group_doc,
            "max_allowed": max_allowed,
            "max_file_size_mb": limits.max_file_size_mb,
            "created_at_mono": time.monotonic(),
            "items": [],
        }
        if len(BATCH_DRAFTS) >= _MAX_BATCH_DRAFTS:
            evict_expired_batch_drafts(max_age_seconds=1200)
            while len(BATCH_DRAFTS) >= _MAX_BATCH_DRAFTS:
                BATCH_DRAFTS.pop(next(iter(BATCH_DRAFTS)), None)
        BATCH_DRAFTS[batch_id] = draft

        # Support inline URLs passed right after /batch
        extra_tokens = message.text.split()[1:] if message.text else []
        for url in extra_tokens:
            if len(draft["items"]) >= max_allowed:
                break
            if url.lower().startswith(("http://", "https://")):
                ok, _, _ = await validate_url_ssrf(url)
                if ok:
                    draft["items"].append(
                        {"type": "url", "url": url, "file_name": url.split("/")[-1][:60] or "url_video.mp4", "file_size": 0}
                    )

        panel = await message.reply_text(
            _format_batch_text(batch_id, draft),
            reply_markup=_batch_keyboard(batch_id, draft["items"]),
        )
        draft["panel_msg_id"] = panel.id

        await set_awaiting_input(
            user.id,
            message.chat.id,
            {"kind": "batch", "batch_id": batch_id, "msg_id": panel.id},
            ttl=1200,
        )

    @app.on_callback_query(filters.regex(r"^bat:(rm|go|cancel):([a-zA-Z0-9]+)(?::(\d+))?$"))
    async def cb_batch(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        parts = query.data.split(":")
        action = parts[1]
        batch_id = parts[2]
        draft = BATCH_DRAFTS.get(batch_id)
        if not draft:
            await query.answer("Batch session expired or already submitted.", show_alert=True)
            return
        if not await verify_callback_owner(query, draft["user_id"]):
            return

        if action == "rm":
            idx = int(parts[3])
            if 0 <= idx < len(draft["items"]):
                draft["items"].pop(idx)
            await query.answer("Removed item.")
            await safe_edit_text(
                query.message,
                _format_batch_text(batch_id, draft),
                reply_markup=_batch_keyboard(batch_id, draft["items"]),
            )
            return

        if action == "cancel":
            BATCH_DRAFTS.pop(batch_id, None)
            await clear_awaiting_input(draft["user_id"], draft["chat_id"])
            await query.answer("Batch cancelled.")
            await safe_edit_text(query.message, f"🚫 Batch <code>{batch_id}</code> cancelled.")
            return

        if action == "go":
            if not await check_pm_access(query):
                return
            items = list(draft["items"])
            if not items:
                await query.answer("Add at least 1 video or URL first.", show_alert=True)
                return

            BATCH_DRAFTS.pop(batch_id, None)
            await clear_awaiting_input(draft["user_id"], draft["chat_id"])
            await query.answer("Queuing batch jobs...")

            user_doc = await db.get_user(draft["user_id"])
            group_doc = draft.get("group_doc")
            limits = await get_effective_limits(draft["user_id"], group_doc=group_doc)
            base_settings = clamp_settings_to_limits(
                default_encoding_settings((user_doc or {}).get("user_settings")),
                limits,
            )
            delivery_mode = "chat"
            if group_doc:
                dm = group_doc.get("group_settings", {}).get("delivery_mode", "ask")
                delivery_mode = "private" if dm == "private" else "group"

            await db.create_batch(
                {
                    "batch_id": batch_id,
                    "user_id": draft["user_id"],
                    "chat_id": draft["chat_id"],
                    "group_id": draft["group_id"],
                    "total_items": len(items),
                    "status": "queued",
                }
            )

            queued_lines = []
            rejected_lines = []
            for idx, item in enumerate(items, start=1):
                jid = generate_job_id()
                source_type = item["type"]
                source_url = item.get("url", "")
                source_key = queue_manager.build_source_key(
                    draft["user_id"],
                    source_type,
                    source_url if source_type == "url" else f"{draft['chat_id']}:{item['message'].id}",
                )
                job_doc = {
                    "job_id": jid,
                    "user_id": draft["user_id"],
                    "group_id": draft["group_id"],
                    "chat_id": draft["chat_id"],
                    "batch_id": batch_id,
                    "source_type": source_type,
                    "source_url": source_url,
                    "file_name": item.get("file_name", f"batch_{idx}.mp4"),
                    "file_size": int(item.get("file_size", 0)),
                    "status": "configuring",
                    "encoding_settings": copy.deepcopy(base_settings),
                    "delivery_mode": delivery_mode,
                }
                await db.create_job(job_doc)

                status_msg = await client.send_message(
                    draft["chat_id"],
                    f"📦 [Batch <code>{batch_id}</code> #{idx}] Job <code>{jid}</code> queued...",
                    reply_markup=InlineKeyboardMarkup(
                        [[styled_button("❌ Cancel Job", callback_data=f"job:cancel:{jid}", style=STYLE_DANGER)]]
                    ),
                )
                ok, res_msg, _ = await queue_manager.enqueue_job(
                    job_doc=job_doc,
                    source_message=item.get("message"),
                    status_message=status_msg,
                    group_doc=group_doc,
                    source_key=source_key,
                )
                if ok:
                    queued_lines.append(f"• <code>{jid}</code>: {res_msg}")
                else:
                    await db.update_job(jid, {"status": "failed", "error_message": res_msg})
                    await safe_edit_text(status_msg, f"❌ Batch #{idx} rejected: {res_msg}")
                    rejected_lines.append(f"• #{idx}: {res_msg}")

            summary = (
                f"📦 <b>BATCH SUBMITTED</b> (<code>{batch_id}</code>)\n\n"
                f"✅ Queued: <b>{len(queued_lines)}</b> | ❌ Rejected: <b>{len(rejected_lines)}</b>\n"
                + ("\n".join(queued_lines[:10]))
            )
            await safe_edit_text(query.message, summary)
