"""
Telegram Inline Mode (@YourBotUsername) handler.
Provides honest, Pyrofork-compatible inline results for commands, encoding workflows,
help, and bot capabilities without claiming unsupported private-chat file access.
"""

from __future__ import annotations

from pyrogram import Client
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
)

from config import config
from database import db
from keyboards.styles import STYLE_PRIMARY, styled_button
from utils.permissions import is_bot_admin


def register_inline_handlers(app: Client) -> None:
    @app.on_inline_query()
    async def on_inline_query(client: Client, inline_query: InlineQuery) -> None:
        adm_settings = await db.get_admin_settings()
        inline_enabled = adm_settings.get("inline_mode_enabled", config.INLINE_MODE_ENABLED)
        uid = inline_query.from_user.id if inline_query.from_user else 0
        if not inline_enabled and not await is_bot_admin(uid):
            await inline_query.answer(
                [],
                cache_time=5,
                switch_pm_text="🔒 Inline mode is disabled by admin",
                switch_pm_parameter="inline_closed",
            )
            return

        q = (inline_query.query or "").strip().lower()
        bot_uname = config.BOT_USERNAME
        if not bot_uname:
            try:
                me = await client.get_me()
                bot_uname = me.username or ""
            except Exception:
                bot_uname = ""

        pm_markup = (
            InlineKeyboardMarkup(
                [[styled_button("🤖 Open Video Encoder Bot", url=f"https://t.me/{bot_uname}?start=inline", style=STYLE_PRIMARY)]]
            )
            if bot_uname
            else None
        )

        catalog = [
            (
                "encode",
                "🎬 Encode Video (/encode & /dl)",
                "Reply to any video/document in a group or send it in PM to encode.",
                (
                    "🎬 <b>How to Encode a Video</b>\n\n"
                    "• <b>Private Chat:</b> Send or forward any video/document directly to the bot.\n"
                    "• <b>Authorized Group:</b> Reply to a video or document with <code>/encode</code> or <code>/dl</code>.\n\n"
                    "<i>Note: Telegram inline mode cannot independently access arbitrary videos in chat history.</i>"
                ),
            ),
            (
                "ddl",
                "🌐 Direct URL Encoding (/ddl)",
                "Download & encode videos from direct HTTP/HTTPS URLs.",
                (
                    "🌐 <b>Direct URL Encoding (/ddl)</b>\n\n"
                    "Usage: <code>/ddl https://example.com/video.mp4</code>\n"
                    "Supports progress tracking, SSRF protection, size validation, and full FFprobe inspection."
                ),
            ),
            (
                "batch",
                "📦 Batch Processing (/batch)",
                "Queue multiple Telegram videos and direct URLs in one batch.",
                (
                    "📦 <b>Batch Processing (/batch)</b>\n\n"
                    "Use <code>/batch</code> to add multiple videos or direct URLs into a single queued batch "
                    "subject to your daily quota and batch limits."
                ),
            ),
            (
                "merge",
                "🔗 Merge Videos (/merge)",
                "Combine multiple Telegram videos or URLs into one file.",
                (
                    "🔗 <b>Video Merging (/merge)</b>\n\n"
                    "Use <code>/merge</code> to combine multiple videos or direct URLs in order "
                    "using Fast Stream Copy or Normalized Re-Encode (H.264 / H.265 / AV1)."
                ),
            ),
            (
                "af",
                "🎧 Audio Track Rearrangement (/af)",
                "Reorder, set default, or remove audio tracks interactively.",
                (
                    "🎧 <b>Audio Track Management (/af)</b>\n\n"
                    "Reply to a multi-audio video with <code>/af</code> to inspect languages/codecs, "
                    "reorder streams, set the default audio track, or remove unwanted tracks."
                ),
            ),
            (
                "formats",
                "🎞️ Supported Codecs, Formats & Features",
                "H.264, H.265, MP4, MKV, AVI, 10-bit, Watermarks, Subtitles, Force-Sub",
                (
                    "🎞️ <b>Supported Features</b>\n\n"
                    "• <b>Video Codecs:</b> H.264 (libx264), H.265 (libx265), AV1 (libsvtav1), 8-bit &amp; 10-bit\n"
                    "• <b>Formats:</b> MP4 (FastStart), MKV, AVI\n"
                    "• <b>Audio:</b> Copy, AAC, AC3, OPUS, MP3, FLAC\n"
                    "• <b>Extras:</b> SRT/ASS/SSA/VTT Subtitles, Force-Sub, Text/Image Watermarks, Metadata Editing"
                ),
            ),
            (
                "help",
                "📖 Bot Help & Commands",
                "View all user, group, and admin commands.",
                (
                    "📖 <b>Bot Commands</b>\n\n"
                    "• /start, /help, /settings, /mystats\n"
                    "• /encode, /dl, /ddl, /batch, /af\n"
                    "• /status, /queue, /cancel, /speedtest\n"
                    "• /groupinfo, /authorize, /groupsettings"
                ),
            ),
        ]

        results = []
        for idx, (key, title, desc, body) in enumerate(catalog):
            if q and q not in key and q not in title.lower() and q not in desc.lower():
                continue
            results.append(
                InlineQueryResultArticle(
                    id=f"inl_{idx}_{key}",
                    title=title,
                    description=desc,
                    input_message_content=InputTextMessageContent(body),
                    reply_markup=pm_markup,
                )
            )

        if not results:
            # Return full list if query didn't match a specific keyword
            for idx, (key, title, desc, body) in enumerate(catalog):
                results.append(
                    InlineQueryResultArticle(
                        id=f"inl_all_{idx}_{key}",
                        title=title,
                        description=desc,
                        input_message_content=InputTextMessageContent(body),
                        reply_markup=pm_markup,
                    )
                )

        await inline_query.answer(results[:10], cache_time=60, is_personal=True)
