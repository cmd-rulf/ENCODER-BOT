"""
/merge command handler for merging/concatenating multiple videos or direct URLs
into a single output video (Fast Stream-Copy or Normalized Re-Encode).
"""

from __future__ import annotations

import copy
import time
import uuid
from typing import Any, Dict, List

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database import db
from handlers.download import extract_media_descriptor
from handlers.state import clamp_settings_to_limits, clear_awaiting_input, prompt_reply_markup, set_awaiting_input
from keyboards.styles import STYLE_DANGER, STYLE_SUCCESS, choice_style, styled_button
from services.ffmpeg import (
    AV1_CODECS,
    DEFAULT_AV1_CRF,
    DEFAULT_AV1_PRESET,
    default_encoding_settings,
    normalize_video_codec,
    resolve_output_filename,
)
from services.group_auth import check_group_access
from services.queue import generate_job_id, queue_manager
from services.quota import get_remaining_daily_quota
from services.subscription import enforce_force_subscription
from utils.formatting import escape_html, format_bytes, safe_edit_text
from utils.limits import get_effective_limits
from utils.permissions import check_pm_access, check_user_not_banned, verify_callback_owner
from utils.validators import validate_url_ssrf


MERGE_DRAFTS: Dict[str, Dict[str, Any]] = {}
_MAX_MERGE_DRAFTS = 200


def evict_expired_merge_drafts(max_age_seconds: int = 1200) -> int:
    now = time.monotonic()
    expired = [
        mid
        for mid, d in list(MERGE_DRAFTS.items())
        if (now - float(d.get("created_at_mono", now))) >= max_age_seconds
    ]
    for mid in expired:
        MERGE_DRAFTS.pop(mid, None)
    return len(expired)


def _merge_keyboard(merge_id: str, draft: Dict[str, Any]) -> InlineKeyboardMarkup:
    items: List[Dict[str, Any]] = draft["items"]
    mode = draft.get("merge_mode", "fast_copy")
    fmt = draft.get("output_format", "mp4")
    codec = draft.get("video_codec", "libx264")
    allowed_codecs = draft.get("allowed_codecs", ["libx264", "libx265", "libsvtav1"])

    rows: List[List[InlineKeyboardButton]] = []
    for idx, item in enumerate(items[:8]):
        label = item.get("file_name") or item.get("url", "Clip")
        rows.append(
            [
                styled_button(f"#{idx+1} {label[:22]}", callback_data=f"mrg:noop:{merge_id}"),
                styled_button("⬆️", callback_data=f"mrg:up:{merge_id}:{idx}"),
                styled_button("⬇️", callback_data=f"mrg:dn:{merge_id}:{idx}"),
                styled_button("🗑️", callback_data=f"mrg:rm:{merge_id}:{idx}", style=STYLE_DANGER),
            ]
        )

    rows.append(
        [
            styled_button(
                f"{'✓ ' if mode=='fast_copy' else ''}⚡ Fast Copy",
                callback_data=f"mrg:mode:{merge_id}:fast_copy",
                style=choice_style(mode == "fast_copy"),
            ),
            styled_button(
                f"{'✓ ' if mode=='reencode' else ''}🎬 Re-Encode",
                callback_data=f"mrg:mode:{merge_id}:reencode",
                style=choice_style(mode == "reencode"),
            ),
        ]
    )
    rows.append(
        [
            styled_button(
                f"{'✓ ' if fmt=='mp4' else ''}MP4",
                callback_data=f"mrg:fmt:{merge_id}:mp4",
                style=choice_style(fmt == "mp4"),
            ),
            styled_button(
                f"{'✓ ' if fmt=='mkv' else ''}MKV",
                callback_data=f"mrg:fmt:{merge_id}:mkv",
                style=choice_style(fmt == "mkv"),
            ),
        ]
    )
    if mode == "reencode":
        cdc_row = []
        if "libx264" in allowed_codecs:
            cdc_row.append(
                styled_button(
                    f"{'✓ ' if codec=='libx264' else ''}H.264",
                    callback_data=f"mrg:vc:{merge_id}:libx264",
                    style=choice_style(codec == "libx264"),
                )
            )
        if "libx265" in allowed_codecs:
            cdc_row.append(
                styled_button(
                    f"{'✓ ' if codec=='libx265' else ''}H.265",
                    callback_data=f"mrg:vc:{merge_id}:libx265",
                    style=choice_style(codec == "libx265"),
                )
            )
        if "libsvtav1" in allowed_codecs:
            cdc_row.append(
                styled_button(
                    f"{'✓ ' if codec=='libsvtav1' else ''}AV1",
                    callback_data=f"mrg:vc:{merge_id}:libsvtav1",
                    style=choice_style(codec == "libsvtav1"),
                )
            )
        if cdc_row:
            rows.append(cdc_row)

    has_rename = bool(str(draft.get("custom_filename") or "").strip())
    rows.append([styled_button(f"📝 {'✓ ' if has_rename else ''}Rename Output", callback_data=f"mrg:askname:{merge_id}", style=choice_style(has_rename))])

    action_row = []
    if len(items) >= 2:
        action_row.append(
            styled_button(f"▶️ Merge ({len(items)})", callback_data=f"mrg:go:{merge_id}", style=STYLE_SUCCESS)
        )
    action_row.append(styled_button("🛑 Cancel", callback_data=f"mrg:cancel:{merge_id}", style=STYLE_DANGER))
    rows.append(action_row)
    return InlineKeyboardMarkup(rows)


def _format_merge_text(merge_id: str, draft: Dict[str, Any]) -> str:
    items = draft["items"]
    max_files = draft["max_files"]
    mode = draft.get("merge_mode", "fast_copy")
    fmt = draft.get("output_format", "mp4").upper()
    codec = draft.get("video_codec", "libx264")
    custom_name = str(draft.get("custom_filename") or "").strip()
    out_disp = (
        resolve_output_filename(custom_name, f"merged_{merge_id}", fmt.lower(), append_encoded_default=False)
        if custom_name
        else f"merged_{merge_id}.{fmt.lower()}"
    )
    mode_desc = (
        "⚡ Fast Stream Copy (auto-falls back to Re-Encode if streams differ)"
        if mode == "fast_copy"
        else f"🎬 Normalized Re-Encode ({codec})"
    )

    lines = [
        f"🔗 <b>VIDEO MERGE BUILDER</b> (<code>{merge_id}</code>)\n",
        f"• Clips added: <b>{len(items)} / {max_files}</b> (min 2)",
        f"• Output Name: <code>{escape_html(out_disp)}</code>",
        f"• Mode: {mode_desc}",
        f"• Output Format: <code>{fmt}</code>",
        "• Send videos/documents or direct HTTP/HTTPS URLs in the order you want to merge them.\n",
    ]
    for idx, it in enumerate(items, start=1):
        kind = "🌐 URL" if it["type"] == "url" else "📄 TG"
        name = escape_html(it.get("file_name") or it.get("url", ""))
        size_s = f" ({format_bytes(it['file_size'])})" if it.get("file_size") else ""
        lines.append(f"{idx}. [{kind}] <code>{name[:46]}</code>{size_s}")
    return "\n".join(lines)


async def add_item_to_merge_draft(merge_id: str, message: Message) -> tuple[bool, str]:
    draft = MERGE_DRAFTS.get(merge_id)
    if not draft:
        return False, "Merge session expired."

    items = draft["items"]
    max_files = draft["max_files"]
    max_bytes = draft["max_file_size_mb"] * 1024 * 1024

    valid, fname, fsize = extract_media_descriptor(message)
    if valid:
        if len(items) >= max_files:
            return False, f"⚠️ Merge limit reached ({max_files} clips max)."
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
        return True, f"Added clip #{len(items)}: {fname}"

    text = (message.text or message.caption or "").strip()
    urls = [tok for tok in text.split() if tok.lower().startswith(("http://", "https://"))]
    if not urls:
        return False, "Send a valid video/document or HTTP/HTTPS URL."

    added = 0
    for url in urls:
        if len(items) >= max_files:
            break
        ok, err, _ = await validate_url_ssrf(url)
        if not ok:
            return False, f"⛔ URL rejected ({err})"
        items.append(
            {
                "type": "url",
                "url": url,
                "file_name": url.split("/")[-1][:60] or f"clip_{len(items) + 1}.mp4",
                "file_size": 0,
            }
        )
        added += 1

    return True, f"Added {added} URL clip(s)"


def register_merge_handlers(app: Client) -> None:
    @app.on_message(filters.command("merge"))
    async def cmd_merge(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        if not await check_pm_access(message):
            return
        user = message.from_user
        if not user:
            return

        is_grp = message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        group_id = message.chat.id if is_grp else None

        allowed_grp, group_doc, grp_err = await check_group_access(message, "merge")
        if not allowed_grp:
            await message.reply_text(grp_err)
            return

        if not await enforce_force_subscription(client, message, group_id=group_id):
            return

        remaining, accepted, daily_limit, limits = await get_remaining_daily_quota(
            user.id, group_doc=group_doc
        )
        if not limits.allow_merge:
            await message.reply_text("🔒 Video merging (/merge) is restricted for your tier by an administrator.")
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
                f"📊 Daily quota exhausted ({accepted}/{daily_limit}). Cannot start a merge job."
            )
            return

        merge_id = uuid.uuid4().hex[:8]
        user_doc = await db.get_user(user.id)
        us = (user_doc or {}).get("user_settings") or {}
        default_codec = us.get("default_codec", "libx264")
        if default_codec not in limits.allowed_codecs:
            default_codec = limits.allowed_codecs[0]

        draft: Dict[str, Any] = {
            "merge_id": merge_id,
            "user_id": user.id,
            "chat_id": message.chat.id,
            "group_id": group_id,
            "group_doc": group_doc,
            "max_files": max(2, limits.max_merge_files),
            "max_file_size_mb": limits.max_file_size_mb,
            "allowed_codecs": limits.allowed_codecs,
            "merge_mode": "fast_copy",
            "output_format": "mp4",
            "video_codec": default_codec,
            "created_at_mono": time.monotonic(),
            "items": [],
        }
        if len(MERGE_DRAFTS) >= _MAX_MERGE_DRAFTS:
            evict_expired_merge_drafts(max_age_seconds=1200)
            while len(MERGE_DRAFTS) >= _MAX_MERGE_DRAFTS:
                MERGE_DRAFTS.pop(next(iter(MERGE_DRAFTS)), None)
        MERGE_DRAFTS[merge_id] = draft

        extra_tokens = message.text.split()[1:] if message.text else []
        for url in extra_tokens:
            if len(draft["items"]) >= draft["max_files"]:
                break
            if url.lower().startswith(("http://", "https://")):
                ok, _, _ = await validate_url_ssrf(url)
                if ok:
                    draft["items"].append(
                        {
                            "type": "url",
                            "url": url,
                            "file_name": url.split("/")[-1][:60] or "clip.mp4",
                            "file_size": 0,
                        }
                    )

        panel = await message.reply_text(
            _format_merge_text(merge_id, draft),
            reply_markup=_merge_keyboard(merge_id, draft),
        )
        draft["panel_msg_id"] = panel.id

        await set_awaiting_input(
            user.id,
            message.chat.id,
            {"kind": "merge", "merge_id": merge_id, "msg_id": panel.id},
            ttl=1800,
        )

    @app.on_callback_query(filters.regex(r"^mrg:"))
    async def cb_merge(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        parts = query.data.split(":")
        action = parts[1]
        merge_id = parts[2]
        draft = MERGE_DRAFTS.get(merge_id)
        if not draft:
            await query.answer("Merge session expired or already started.", show_alert=True)
            return
        if not await verify_callback_owner(query, draft["user_id"]):
            return

        items = draft["items"]

        if action == "noop":
            await query.answer()
            return
        if action == "up":
            idx = int(parts[3])
            if 0 < idx < len(items):
                items[idx - 1], items[idx] = items[idx], items[idx - 1]
            await query.answer("Moved up ⬆️")
        elif action == "dn":
            idx = int(parts[3])
            if 0 <= idx < len(items) - 1:
                items[idx + 1], items[idx] = items[idx], items[idx + 1]
            await query.answer("Moved down ⬇️")
        elif action == "rm":
            idx = int(parts[3])
            if 0 <= idx < len(items):
                items.pop(idx)
            await query.answer("Removed clip.")
        elif action == "mode":
            draft["merge_mode"] = parts[3]
            await query.answer(f"Mode: {parts[3]}")
        elif action == "fmt":
            draft["output_format"] = parts[3]
            await query.answer(f"Format: {parts[3].upper()}")
        elif action == "vc":
            draft["video_codec"] = parts[3]
            await query.answer(f"Codec: {parts[3]}")
        elif action == "askname":
            await set_awaiting_input(
                draft["user_id"],
                draft["chat_id"],
                {"kind": "mrg_rename", "merge_id": merge_id, "msg_id": query.message.id},
                ttl=300,
            )
            await query.answer()
            await query.message.reply_text(
                "📝 Send the new output filename for the merged video (or <code>clear</code> to reset, /cancel_input to abort):",
                reply_markup=prompt_reply_markup(query.message),
            )
            return
        elif action == "cancel":
            MERGE_DRAFTS.pop(merge_id, None)
            await clear_awaiting_input(draft["user_id"], draft["chat_id"])
            await query.answer("Merge cancelled.")
            await safe_edit_text(query.message, f"🚫 Merge session <code>{merge_id}</code> cancelled.")
            return
        elif action == "go":
            if len(items) < 2:
                await query.answer("Add at least 2 videos or URLs first.", show_alert=True)
                return
            if not await check_pm_access(query):
                return

            MERGE_DRAFTS.pop(merge_id, None)
            await clear_awaiting_input(draft["user_id"], draft["chat_id"])
            await query.answer("Queuing merge job...")

            user_doc = await db.get_user(draft["user_id"])
            group_doc = draft.get("group_doc")
            limits = await get_effective_limits(draft["user_id"], group_doc=group_doc)
            enc_settings = clamp_settings_to_limits(
                default_encoding_settings((user_doc or {}).get("user_settings")),
                limits,
            )
            enc_settings["merge_mode"] = draft["merge_mode"]
            enc_settings["output_format"] = draft["output_format"]
            enc_settings["video_codec"] = draft["video_codec"]
            if draft.get("custom_filename"):
                enc_settings["custom_filename"] = draft["custom_filename"]
            if normalize_video_codec(draft["video_codec"]) in AV1_CODECS:
                if int(enc_settings.get("crf", 23)) <= 30:
                    enc_settings["crf"] = DEFAULT_AV1_CRF
                if normalize_video_codec(draft["video_codec"]) == "libsvtav1" and str(enc_settings.get("preset", "medium")) == "medium":
                    enc_settings["preset"] = DEFAULT_AV1_PRESET

            delivery_mode = "chat"
            if group_doc:
                dm = group_doc.get("group_settings", {}).get("delivery_mode", "ask")
                delivery_mode = "private" if dm == "private" else "group"

            jid = generate_job_id()
            merge_items_serializable = []
            merge_messages: Dict[int, Message] = {}
            total_known_size = 0
            for idx, it in enumerate(items):
                total_known_size += int(it.get("file_size", 0))
                if it["type"] == "telegram":
                    merge_messages[idx] = it["message"]
                    merge_items_serializable.append(
                        {"type": "telegram", "file_name": it.get("file_name", f"clip_{idx+1}.mp4")}
                    )
                else:
                    merge_items_serializable.append(
                        {"type": "url", "url": it["url"], "file_name": it.get("file_name", f"clip_{idx+1}.mp4")}
                    )

            out_fmt = draft["output_format"]
            job_doc = {
                "job_id": jid,
                "user_id": draft["user_id"],
                "group_id": draft["group_id"],
                "chat_id": draft["chat_id"],
                "batch_id": None,
                "source_type": "merge",
                "merge_items": merge_items_serializable,
                "file_name": f"merged_{jid}.{out_fmt}",
                "file_size": total_known_size,
                "status": "configuring",
                "encoding_settings": enc_settings,
                "delivery_mode": delivery_mode,
            }
            await db.create_job(job_doc)

            cancel_kb = InlineKeyboardMarkup(
                [[styled_button("❌ Cancel Job", callback_data=f"job:cancel:{jid}", style=STYLE_DANGER)]]
            )
            source_key = queue_manager.build_source_key(draft["user_id"], "merge", merge_id)
            ok, res_msg, pos = await queue_manager.enqueue_job(
                job_doc=job_doc,
                status_message=query.message,
                group_doc=group_doc,
                source_key=source_key,
                merge_messages=merge_messages,
            )
            if not ok:
                await db.update_job(jid, {"status": "failed", "error_message": res_msg})
                await safe_edit_text(query.message, f"❌ Merge rejected: {res_msg}")
                return

            await safe_edit_text(
                query.message,
                f"🔗 <b>MERGE JOB QUEUED</b>\n\n"
                f"🆔 <b>Job ID:</b> <code>{jid}</code>\n"
                f"🎞️ <b>Clips:</b> {len(items)} | <b>Position:</b> #{pos}",
                reply_markup=cancel_kb,
            )
            return

        try:
            await query.message.edit_text(
                _format_merge_text(merge_id, draft),
                reply_markup=_merge_keyboard(merge_id, draft),
            )
        except Exception:
            pass
