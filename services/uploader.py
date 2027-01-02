"""
Telegram media uploader with Pillow thumbnail optimization, progress bar, retries,
and group/private delivery mode support.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Optional

from PIL import Image
from pyrogram import Client, StopTransmission
from pyrogram.errors import FloodWait, PeerIdInvalid, UserIsBlocked
from pyrogram.types import InlineKeyboardMarkup, Message

from config import config
from keyboards.styles import STYLE_SUCCESS, styled_button
from services.ffmpeg import generate_thumbnail
from services.ffprobe import MediaInfo, probe_media
from services.progress import ProgressReporter, format_transfer_progress
from utils.formatting import compression_ratio_str, escape_html, format_bytes, format_duration
from utils.logger import logger


class UploadCancelledError(Exception):
    pass


async def _sleep_interruptible(seconds: float, cancel_event: asyncio.Event) -> None:
    try:
        await asyncio.wait_for(cancel_event.wait(), timeout=max(0.1, seconds))
    except asyncio.TimeoutError:
        return


def _prepare_jpeg_thumb(raw_thumb: str) -> Optional[str]:
    """Resizes thumbnail to Telegram-recommended <=320x320 JPEG under 200KB."""
    if not raw_thumb or not os.path.exists(raw_thumb):
        return None
    try:
        out_path = raw_thumb + "_opt.jpg"
        with Image.open(raw_thumb) as img:
            img = img.convert("RGB")
            img.thumbnail((320, 320))
            img.save(out_path, format="JPEG", quality=85, optimize=True)
        return out_path
    except Exception as exc:
        logger.debug("Pillow thumbnail optimization failed: %s", exc)
        return raw_thumb


def build_completion_caption(
    file_name: str,
    original_size: int,
    encoded_size: int,
    encode_seconds: float,
    codec: str,
    resolution: str,
    output_format: str,
) -> str:
    ratio = compression_ratio_str(original_size, encoded_size)
    return (
        f"✅ <b>ENCODING COMPLETED</b>\n\n"
        f"📄 <b>File:</b> <code>{escape_html(file_name)}</code>\n"
        f"📦 <b>Original Size:</b> {format_bytes(original_size)}\n"
        f"📉 <b>Encoded Size:</b> {format_bytes(encoded_size)}\n"
        f"💾 <b>Compression:</b> {ratio}\n"
        f"⏱ <b>Encoding Duration:</b> {format_duration(encode_seconds)}\n"
        f"🎬 <b>Codec:</b> <code>{escape_html(codec)}</code> | "
        f"<b>Resolution:</b> <code>{escape_html(resolution)}</code> | "
        f"<b>Format:</b> <code>{escape_html(output_format.upper())}</code>"
    )


async def upload_encoded_media(
    client: Client,
    target_chat_id: int,
    reply_to_message_id: Optional[int],
    output_path: str,
    caption: str,
    job_id: str,
    reporter: Optional[ProgressReporter],
    cancel_event: asyncio.Event,
    as_document: bool = False,
    max_retries: int = 3,
    custom_thumb_path: Optional[str] = None,
    custom_thumb_file_id: Optional[str] = None,
) -> Message:
    """
    Uploads the encoded video or document to Telegram with progress reporting and retries.
    Applies custom job/user thumbnail if provided, otherwise extracts a frame automatically.
    """
    if not os.path.exists(output_path):
        raise FileNotFoundError(f"Output file not found: {output_path}")

    file_size = os.path.getsize(output_path)
    max_tg_bytes = config.TELEGRAM_MAX_FILE_SIZE_MB * 1024 * 1024
    if file_size > max_tg_bytes:
        raise ValueError(
            f"Encoded file ({format_bytes(file_size)}) exceeds Telegram MTProto bot upload limit "
            f"({config.TELEGRAM_MAX_FILE_SIZE_MB} MB)."
        )

    file_name = os.path.basename(output_path)
    out_media: Optional[MediaInfo] = None
    try:
        out_media = await probe_media(output_path)
    except Exception:
        out_media = None

    thumb_path: Optional[str] = None
    raw_thumb = output_path + ".thumb.jpg"
    dl_custom_thumb: Optional[str] = None
    try:
        if custom_thumb_path and os.path.exists(custom_thumb_path):
            thumb_path = _prepare_jpeg_thumb(custom_thumb_path)
        elif custom_thumb_file_id:
            try:
                dl_target = output_path + ".userthumb.jpg"
                got = await client.download_media(custom_thumb_file_id, file_name=dl_target)
                if got and os.path.exists(got):
                    dl_custom_thumb = got
                    thumb_path = _prepare_jpeg_thumb(got)
            except Exception as exc:
                logger.debug("Custom thumbnail download fallback to video frame: %s", exc)
                thumb_path = None
        if not thumb_path:
            generated = await generate_thumbnail(
                output_path,
                raw_thumb,
                duration=(out_media.duration if out_media else 0.0),
            )
            if generated:
                thumb_path = _prepare_jpeg_thumb(generated)
    except Exception:
        thumb_path = None

    is_streamable_video = (not as_document) and output_path.lower().endswith((".mp4", ".mkv", ".mov"))
    last_exc: Optional[Exception] = None

    try:
        for attempt in range(1, max_retries + 1):
            if cancel_event.is_set():
                raise UploadCancelledError("Upload cancelled.")

            started_at = time.monotonic()

            async def _progress_cb(current: int, total: int) -> None:
                if cancel_event.is_set():
                    raise StopTransmission()
                if reporter and reporter.should_update():
                    text = format_transfer_progress(
                        "⬆️ UPLOADING ENCODED FILE",
                        file_name,
                        current,
                        total or file_size,
                        started_at,
                        job_id,
                    )
                    await reporter.update(text)

            try:
                if is_streamable_video:
                    ul_coro = client.send_video(
                        chat_id=target_chat_id,
                        video=output_path,
                        caption=caption,
                        duration=int(out_media.duration) if out_media else 0,
                        width=out_media.width if out_media else 0,
                        height=out_media.height if out_media else 0,
                        thumb=thumb_path,
                        supports_streaming=output_path.lower().endswith(".mp4"),
                        reply_to_message_id=reply_to_message_id,
                        progress=_progress_cb,
                    )
                else:
                    ul_coro = client.send_document(
                        chat_id=target_chat_id,
                        document=output_path,
                        caption=caption,
                        thumb=thumb_path,
                        reply_to_message_id=reply_to_message_id,
                        progress=_progress_cb,
                    )
                ul_task = asyncio.create_task(ul_coro)
                cancel_wait = asyncio.create_task(cancel_event.wait())
                done, pending = await asyncio.wait(
                    [ul_task, cancel_wait],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

                if cancel_event.is_set():
                    raise UploadCancelledError("Upload cancelled.")
                return ul_task.result()
            except (UserIsBlocked, PeerIdInvalid):
                raise
            except UploadCancelledError:
                raise
            except FloodWait as fw:
                if cancel_event.is_set():
                    raise UploadCancelledError("Upload cancelled.")
                wait_s = min(int(getattr(fw, "value", 5)) + 1, 60)
                logger.warning("FloodWait during upload (attempt %d): %ss", attempt, wait_s)
                await _sleep_interruptible(wait_s, cancel_event)
                last_exc = fw
            except Exception as exc:
                if cancel_event.is_set():
                    raise UploadCancelledError("Upload cancelled.")
                last_exc = exc
                logger.warning("Upload attempt %d/%d failed: %s", attempt, max_retries, exc)
                if attempt < max_retries:
                    await _sleep_interruptible(2 * attempt, cancel_event)

        raise RuntimeError(f"Upload failed after {max_retries} attempts: {last_exc}")
    finally:
        cleanup_thumbs = {raw_thumb, dl_custom_thumb}
        if thumb_path and thumb_path != custom_thumb_path:
            cleanup_thumbs.add(thumb_path)
        for tp in cleanup_thumbs:
            if tp and os.path.exists(tp):
                try:
                    os.remove(tp)
                except OSError:
                    pass


async def deliver_to_private_or_fallback(
    client: Client,
    user_id: int,
    group_chat_id: int,
    reply_to_message_id: Optional[int],
    output_path: str,
    caption: str,
    job_id: str,
    reporter: Optional[ProgressReporter],
    cancel_event: asyncio.Event,
    bot_username: str,
    custom_thumb_path: Optional[str] = None,
    custom_thumb_file_id: Optional[str] = None,
) -> Optional[Message]:
    """
    Attempts private delivery to the requester. If the user hasn't started the bot
    privately yet, sends instructions + deep link in the group.
    """
    try:
        sent = await upload_encoded_media(
            client=client,
            target_chat_id=user_id,
            reply_to_message_id=None,
            output_path=output_path,
            caption=caption,
            job_id=job_id,
            reporter=reporter,
            cancel_event=cancel_event,
            custom_thumb_path=custom_thumb_path,
            custom_thumb_file_id=custom_thumb_file_id,
        )
        await client.send_message(
            chat_id=group_chat_id,
            text=f"📩 Job <code>{job_id}</code> completed and sent to your private chat.",
            reply_to_message_id=reply_to_message_id,
        )
        return sent
    except (UserIsBlocked, PeerIdInvalid):
        deep_link = f"https://t.me/{bot_username}?start=help" if bot_username else None
        buttons = []
        if deep_link:
            buttons.append([styled_button("🤖 Start Bot Privately", url=deep_link, style=STYLE_SUCCESS)])
        await client.send_message(
            chat_id=group_chat_id,
            text=(
                f"⚠️ Could not deliver job <code>{job_id}</code> privately.\n"
                "Please start the bot in private chat first so it can send files to you."
            ),
            reply_to_message_id=reply_to_message_id,
            reply_markup=InlineKeyboardMarkup(buttons) if buttons else None,
        )
        # Fallback: deliver in group so user doesn't lose their encode
        return await upload_encoded_media(
            client=client,
            target_chat_id=group_chat_id,
            reply_to_message_id=reply_to_message_id,
            output_path=output_path,
            caption=caption,
            job_id=job_id,
            reporter=reporter,
            cancel_event=cancel_event,
            custom_thumb_path=custom_thumb_path,
            custom_thumb_file_id=custom_thumb_file_id,
        )
