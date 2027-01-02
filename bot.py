"""
Main application entrypoint for the Advanced Telegram Video Encoder & Compressor Bot.
"""

from __future__ import annotations

import asyncio
import os
import sys

# Limit glibc heap arenas before importing native extensions / launching FFmpeg
os.environ.setdefault("MALLOC_ARENA_MAX", "2")

# Activate C/Rust MTProto crypto acceleration before importing Pyrogram/Kurigram
from utils.crypto_accel import ensure_tgcrypto_accelerated  # noqa: E402

_CRYPTO_BACKEND = ensure_tgcrypto_accelerated()

try:
    import dns.resolver  # type: ignore

    _res = dns.resolver.get_default_resolver()
    for _ns in ("8.8.8.8", "1.1.1.1"):
        if _ns not in _res.nameservers:
            _res.nameservers.append(_ns)
except Exception:
    pass

from pyrogram import Client, idle
from pyrogram.enums import ParseMode
from pyrogram.types import BotCommand

from admin.broadcast import register_admin_broadcast
from admin.channels import register_admin_channels
from admin.dashboard import register_admin_dashboard
from admin.encoding_config import register_admin_encoding
from admin.groups import register_admin_groups
from admin.limits import register_admin_limits
from admin.maintenance import register_admin_maintenance
from admin.premium import register_admin_premium
from admin.statistics import register_admin_statistics
from admin.users import register_admin_users
from config import config
from database import db
from handlers.audio import register_audio_handlers
from handlers.batch import register_batch_handlers
from handlers.direct_download import register_direct_download_handlers
from handlers.download import register_download_handlers
from handlers.encoding import register_encoding_handlers
from handlers.force_sub import register_force_sub_handlers
from handlers.group import register_group_handlers
from handlers.help import register_help_handlers
from handlers.inline import register_inline_handlers
from handlers.input_router import register_input_router
from handlers.merge import register_merge_handlers
from handlers.metadata import register_metadata_handlers
from handlers.settings import register_settings_handlers
from handlers.speedtest import register_speedtest_handlers
from handlers.start import register_start_handlers
from handlers.status import register_status_handlers
from handlers.subtitles import register_subtitle_handlers
from handlers.thumbnail import register_thumbnail_handlers
from handlers.watermark import register_watermark_handlers
from services.cleanup import cleanup_stale_temp_dirs, get_memory_profile
from services.ffmpeg import detect_hardware_encoders, is_ffmpeg_available
from services.ffprobe import is_ffprobe_available
from services.pyro_speed import apply_pyro_speed_patches
from services.queue import queue_manager
from utils.logger import logger


def create_bot_client() -> Client:
    mem = get_memory_profile()
    workers = 4 if mem.is_strict_low_memory else max(12, config.BOT_WORKERS)
    max_tx = 8 if mem.is_strict_low_memory else max(8, config.MAX_CONCURRENT_TRANSMISSIONS)
    return Client(
        name="video_encoder_bot",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        bot_token=config.BOT_TOKEN,
        parse_mode=ParseMode.HTML,
        workdir=config.TEMP_DIR,
        workers=workers,
        max_concurrent_transmissions=max_tx,
        sleep_threshold=max(10, config.PYROFORK_SLEEP_THRESHOLD),
        ipv6=config.PYROFORK_IPV6,
        max_message_cache_size=250,
    )


def register_all_handlers(app: Client) -> None:
    register_input_router(app)
    register_start_handlers(app)
    register_help_handlers(app)
    register_force_sub_handlers(app)
    register_status_handlers(app)
    register_speedtest_handlers(app)
    register_settings_handlers(app)
    register_download_handlers(app)
    register_direct_download_handlers(app)
    register_batch_handlers(app)
    register_merge_handlers(app)
    register_encoding_handlers(app)
    register_audio_handlers(app)
    register_subtitle_handlers(app)
    register_watermark_handlers(app)
    register_thumbnail_handlers(app)
    register_metadata_handlers(app)
    register_group_handlers(app)
    register_inline_handlers(app)

    register_admin_dashboard(app)
    register_admin_users(app)
    register_admin_limits(app)
    register_admin_premium(app)
    register_admin_groups(app)
    register_admin_channels(app)
    register_admin_encoding(app)
    register_admin_broadcast(app)
    register_admin_statistics(app)
    register_admin_maintenance(app)


async def _set_commands(app: Client) -> None:
    commands = [
        BotCommand("start", "Start the bot & main menu"),
        BotCommand("help", "View help & command guide"),
        BotCommand("encode", "Encode replied video or document"),
        BotCommand("dl", "Download & encode Telegram media"),
        BotCommand("ddl", "Download & encode direct HTTP/HTTPS URL"),
        BotCommand("batch", "Batch process multiple videos/URLs"),
        BotCommand("merge", "Merge multiple videos into one file"),
        BotCommand("af", "Rearrange & select audio tracks"),
        BotCommand("crf", "Set custom CRF value (e.g. /crf 45)"),
        BotCommand("rename", "Rename output video file"),
        BotCommand("setthumb", "Save default upload thumbnail"),
        BotCommand("viewthumb", "Preview saved upload thumbnail"),
        BotCommand("delthumb", "Remove saved upload thumbnail"),
        BotCommand("settings", "Personal encoding preferences"),
        BotCommand("mystats", "Daily quota & membership status"),
        BotCommand("status", "Server CPU, RAM, Disk & queue status"),
        BotCommand("queue", "View active & pending encoding queue"),
        BotCommand("cancel", "Cancel an active or queued job"),
        BotCommand("cancelall", "Cancel all your running & queued jobs"),
        BotCommand("speedtest", "Run server speedtest"),
        BotCommand("id", "Display user, chat & group IDs"),
        BotCommand("groupinfo", "Display group authorization & permissions"),
    ]
    try:
        await app.set_bot_commands(commands)
    except Exception as exc:
        logger.debug("Could not set bot commands: %s", exc)


async def main() -> None:
    errors = config.validate()
    if errors:
        for err in errors:
            logger.error("Configuration error: %s", err)
        sys.exit(1)

    config.ensure_directories()
    removed_stale = cleanup_stale_temp_dirs()
    if removed_stale:
        logger.info("Cleaned up %d stale temp directory(ies).", removed_stale)

    if not is_ffmpeg_available() or not is_ffprobe_available():
        logger.warning("FFmpeg or FFprobe not found on PATH! Encoding/probing will fail until installed.")
    else:
        hw = await detect_hardware_encoders()
        logger.info("FFmpeg & FFprobe detected. HW encoders: %s", hw or "None")

    await db.connect()

    patched = apply_pyro_speed_patches()
    transfer_mode = (
        "patched parallel"
        if patched
        else ("native kurigram pipelined" if hasattr(Client, "get_session") else "already active")
    )
    logger.info(
        "MTProto crypto backend: %s | Parallel transfer: %s",
        _CRYPTO_BACKEND,
        transfer_mode,
    )

    app = create_bot_client()
    register_all_handlers(app)

    await app.start()
    me = await app.get_me()
    logger.info("Bot started as @%s (id=%s)", me.username, me.id)

    await _set_commands(app)
    await queue_manager.start(app)

    try:
        await idle()
    finally:
        logger.info("Shutting down bot...")
        await queue_manager.stop()
        await app.stop()
        await db.close()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
