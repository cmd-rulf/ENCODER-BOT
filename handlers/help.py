"""
/help command and interactive help topic callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message

from keyboards.main import help_keyboard
from utils.formatting import safe_edit_text
from utils.permissions import check_user_not_banned


HELP_OVERVIEW_TEXT = (
    "📖 <b>COMMAND REFERENCE &amp; GUIDE</b>\n\n"
    "<b>User Commands:</b>\n"
    "• /start — Welcome &amp; main menu\n"
    "• /help — This help guide\n"
    "• /encode — Encode replied video or document\n"
    "• /dl — Download &amp; encode replied Telegram media\n"
    "• /ddl <code>&lt;url&gt;</code> — Download &amp; encode direct HTTP/HTTPS URL (supports <code>url | filename</code>)\n"
    "• /batch — Batch process multiple files &amp; URLs\n"
    "• /merge — Merge multiple videos into one file\n"
    "• /af — Interactive audio track rearrangement\n"
    "• /rename <code>&lt;name&gt;</code> — Rename output file before encoding\n"
    "• /setthumb · /viewthumb · /delthumb — Custom upload thumbnail manager\n"
    "• /settings — Personal default encoding settings\n"
    "• /status — Server CPU, RAM, Disk &amp; worker status\n"
    "• /speedtest — Run server network speed test\n"
    "• /queue — View active &amp; pending jobs\n"
    "• /cancel <code>[job_id]</code> — Cancel an active or queued job\n"
    "• /mystats — Daily quota &amp; membership info\n"
    "• /id — Show user, chat, and group IDs\n"
    "• /groupinfo — Show group authorization &amp; permissions\n\n"
    "<b>Group &amp; Admin Commands:</b>\n"
    "• /authorize, /unauthorize, /groups, /groupsettings\n"
    "• /admin, /users, /limits, /forcesub, /broadcast, /stats, /maintenance, /restart"
)

HELP_TOPICS = {
    "encode": (
        "🎬 <b>VIDEO ENCODING</b>\n\n"
        "Send a video or document (or reply to one with /encode or /dl).\n"
        "• Codecs: H.264 (<code>libx264</code>), H.265 (<code>libx265</code>) &amp; AV1 (<code>libsvtav1</code>)\n"
        "• Formats: MP4 (FastStart), MKV, AVI\n"
        "• Quality: CRF 18–28 / Custom, CBR, VBR, 8-bit &amp; 10-bit\n"
        "• Resolutions: Original, 1080p, 720p, 540p, 480p, 360p, Custom WxH (no upscaling)\n"
        "• <b>Aspect Ratio:</b> choose <code>Source</code> or force <code>16:9</code> if a video plays stretched/squished.\n"
        "• <b>Reframe (Reference Frames):</b> how many other frames the encoder can use to help build each frame:\n"
        "   - <code>Pass</code>: bot doesn't set a value, so the preset's default is used (<i>best to leave on Pass</i>).\n"
        "   - <code>4 / 8 / 16</code>: slightly better compression, but slower encoding and some devices may have trouble playing it."
    ),
    "audio": (
        "🎧 <b>AUDIO &amp; /af TRACK REARRANGEMENT</b>\n\n"
        "• Supported codecs: Copy, AAC, AC3, OPUS, MP3, FLAC, or Remove Audio\n"
        "• Customize bitrate, sample rate, channels (Mono, Stereo, 5.1), volume &amp; sync\n"
        "• Use /af (replying to a video) or tap <b>Audio / Tracks</b> in the menu to reorder, "
        "set default track, or remove unwanted audio streams."
    ),
    "subs": (
        "💬 <b>SUBTITLES &amp; FORCE SUBTITLE</b>\n\n"
        "• Supports SRT, ASS, SSA, VTT\n"
        "• Copy soft subtitles, hardcode (burn-in), extract tracks, or upload external subtitles\n"
        "• Enable <b>Force Subtitle</b> in /settings or the encoding menu to auto-select your preferred language."
    ),
    "wm": (
        "💧 <b>WATERMARK, THUMBNAIL, RENAME &amp; METADATA</b>\n\n"
        "• Add static or moving text/image watermarks with custom opacity, font size, margins, and time windows\n"
        "• Rename output files via the <b>📝 Rename</b> menu button, <code>/rename &lt;name&gt;</code>, or <code>/ddl url | filename</code>\n"
        "• Set a persistent default thumbnail via <code>/setthumb</code> (manage with <code>/viewthumb</code>, <code>/delthumb</code>) or per-job via <b>🖼️ Thumbnail</b>\n"
        "• Edit Title, Artist, Album, Comment, Description, Copyright, Encoder, Creation Date, or strip all metadata."
    ),
    "groups": (
        "👥 <b>GROUPS &amp; AUTHORIZATION</b>\n\n"
        "• Protected commands only work in authorized groups.\n"
        "• Bot administrators run /authorize inside a group to enable it and /unauthorize to revoke access.\n"
        "• Group admins configure delivery mode (Group, Private, or Ask), limits, and commands via /groupsettings."
    ),
    "plans": (
        "💎 <b>MEMBERSHIP &amp; QUOTAS</b>\n\n"
        "• Free and Premium limits (file size, daily jobs, concurrency, batch size) are dynamically managed by admins.\n"
        "• Daily quotas apply consistently across PM, groups, /ddl, and /batch.\n"
        "• Jobs cancelled before processing begins automatically release their reserved daily slot."
    ),
}


def register_help_handlers(app: Client) -> None:
    @app.on_message(filters.command("help"))
    async def cmd_help(client: Client, message: Message) -> None:
        if not await check_user_not_banned(message):
            return
        await message.reply_text(HELP_OVERVIEW_TEXT, reply_markup=help_keyboard())

    @app.on_callback_query(filters.regex(r"^help:(\w+)$"))
    async def cb_help_topic(client: Client, query: CallbackQuery) -> None:
        if not await check_user_not_banned(query):
            return
        topic = query.data.split(":")[1]
        await query.answer()
        text = HELP_TOPICS.get(topic, HELP_OVERVIEW_TEXT)
        await safe_edit_text(query.message, text, reply_markup=help_keyboard())
