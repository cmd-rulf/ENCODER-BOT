"""
Admin statistics & reports: /stats and adm:stats* callbacks.
"""

from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from keyboards.styles import STYLE_PRIMARY, choice_style, styled_button
from services.cleanup import get_system_metrics
from utils.formatting import format_bytes, safe_edit_text
from utils.permissions import has_admin_permission


def _stats_keyboard(days: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button(f"{'✓ ' if days==1 else ''}Daily (24h)", callback_data="adm:stats:1", style=choice_style(days == 1)),
                styled_button(f"{'✓ ' if days==7 else ''}Weekly (7d)", callback_data="adm:stats:7", style=choice_style(days == 7)),
                styled_button(f"{'✓ ' if days==30 else ''}Monthly (30d)", callback_data="adm:stats:30", style=choice_style(days == 30)),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )


async def build_stats_text(days: int = 1) -> str:
    p = await db.get_period_stats(days=days)
    adm_s = await db.get_admin_settings()
    gstats = adm_s.get("global_stats") or {}
    m = get_system_metrics()

    in_b = int(p.get("total_input_bytes", 0))
    out_b = int(p.get("total_output_bytes", 0))
    saved_b = max(0, in_b - out_b)

    codecs_str = ", ".join(
        f"{c['_id'] or 'N/A'} ({c['count']})" for c in p.get("top_codecs", [])
    ) or "None"
    fmts_str = ", ".join(
        f"{(f['_id'] or 'N/A').upper()} ({f['count']})" for f in p.get("top_formats", [])
    ) or "None"

    label = {1: "DAILY (24h)", 7: "WEEKLY (7d)", 30: "MONTHLY (30d)"}.get(days, f"{days}d")

    return (
        f"📈 <b>STATISTICS REPORT — {label}</b>\n\n"
        f"• Jobs Submitted: <b>{p.get('total_jobs', 0)}</b>\n"
        f"• Completed: <b>{p.get('completed', 0)}</b> | "
        f"Failed: <b>{p.get('failed', 0)}</b> | "
        f"Cancelled: <b>{p.get('cancelled', 0)}</b>\n"
        f"• Period Compression Savings: <b>{format_bytes(saved_b)}</b>\n"
        f"• Most-Used Codecs: <code>{codecs_str}</code>\n"
        f"• Most-Used Formats: <code>{fmts_str}</code>\n\n"
        f"🌐 <b>Lifetime Totals:</b>\n"
        f"• Encoded Files: <b>{gstats.get('total_encoded', 0)}</b>\n"
        f"• Total Space Saved: <b>{format_bytes(gstats.get('total_bytes_saved', 0))}</b>\n"
        f"• Storage Free: <b>{m['disk_free_mb']:.0f} MB</b> ({m['disk_percent']:.1f}% used)"
    )


def register_admin_statistics(app: Client) -> None:
    @app.on_message(filters.command("stats"))
    async def cmd_stats(client: Client, message: Message) -> None:
        if not message.from_user or not await has_admin_permission(message.from_user.id, "view_stats"):
            await message.reply_text("⛔ Permission denied.")
            return
        await message.reply_text(await build_stats_text(1), reply_markup=_stats_keyboard(1))

    @app.on_callback_query(filters.regex(r"^adm:stats(?::(\d+))?$"))
    async def cb_stats(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "view_stats"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        parts = query.data.split(":")
        days = int(parts[2]) if len(parts) > 2 else 1
        await query.answer()
        await safe_edit_text(query.message, await build_stats_text(days), reply_markup=_stats_keyboard(days))
