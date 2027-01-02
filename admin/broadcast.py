"""
Admin broadcast system: /broadcast and adm:bc* callbacks with FloodWait handling,
controlled send rates, delivery stats, and active stop support.
"""

from __future__ import annotations

import asyncio
from typing import Dict

from pyrogram import Client, filters
from pyrogram.errors import FloodWait, InputUserDeactivated, PeerIdInvalid, UserIsBlocked
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from handlers.state import prompt_reply_markup, set_awaiting_input
from keyboards.admin import admin_broadcast_keyboard
from keyboards.styles import STYLE_DANGER, styled_button
from utils.formatting import safe_edit_text
from utils.permissions import has_admin_permission


ACTIVE_BROADCAST_STOP: Dict[str, bool] = {}


async def execute_broadcast(
    client: Client,
    status_msg: Message,
    source_msg: Message,
    target: str,
    bc_id: str,
) -> None:
    ACTIVE_BROADCAST_STOP[bc_id] = False

    if target == "premium":
        filt = {"premium_status": True, "banned": False}
        total = await db.count_users(filt)
        stream = db.iter_user_ids_stream(filt)
    elif target == "free":
        filt = {"premium_status": False, "banned": False}
        total = await db.count_users(filt)
        stream = db.iter_user_ids_stream(filt)
    elif target == "groups":
        total = await db.count_groups(authorized_only=True)
        stream = db.iter_authorized_group_ids_stream()
    else:
        filt = {"banned": False}
        total = await db.count_users(filt)
        stream = db.iter_user_ids_stream(filt)

    sent = 0
    failed = 0
    stop_kb = InlineKeyboardMarkup(
        [[styled_button("🛑 Stop Broadcast", callback_data=f"adm:bc:stop:{bc_id}", style=STYLE_DANGER)]]
    )
    await safe_edit_text(
        status_msg,
        f"📣 Broadcasting to <b>{total}</b> target(s) ({target})...",
        reply_markup=stop_kb,
    )

    idx = 0
    async for chat_id in stream:
        idx += 1
        if ACTIVE_BROADCAST_STOP.get(bc_id):
            break
        try:
            await source_msg.copy(chat_id=chat_id)
            sent += 1
        except FloodWait as fw:
            wait_s = int(getattr(fw, "value", 5)) + 1
            await asyncio.sleep(wait_s)
            try:
                await source_msg.copy(chat_id=chat_id)
                sent += 1
            except Exception:
                failed += 1
        except (UserIsBlocked, InputUserDeactivated, PeerIdInvalid):
            failed += 1
        except Exception:
            failed += 1

        if idx % 20 == 0:
            try:
                await status_msg.edit_text(
                    f"📣 Broadcasting ({idx}/{total})...\n✅ Delivered: {sent} | ❌ Failed: {failed}",
                    reply_markup=stop_kb,
                )
            except Exception:
                pass
        await asyncio.sleep(0.06)

    stopped_note = " (Stopped early)" if ACTIVE_BROADCAST_STOP.get(bc_id) else ""
    ACTIVE_BROADCAST_STOP.pop(bc_id, None)
    await safe_edit_text(
        status_msg,
        f"📣 <b>BROADCAST FINISHED{stopped_note}</b>\n\n"
        f"🎯 <b>Target:</b> {target}\n"
        f"👥 <b>Total:</b> {total}\n"
        f"✅ <b>Successful:</b> {sent}\n"
        f"❌ <b>Failed:</b> {failed}"
    )


def register_admin_broadcast(app: Client) -> None:
    @app.on_message(filters.command("broadcast"))
    async def cmd_broadcast(client: Client, message: Message) -> None:
        if not message.from_user or not await has_admin_permission(message.from_user.id, "broadcast"):
            await message.reply_text("⛔ Permission denied.")
            return
        await message.reply_text(
            "📣 <b>BROADCAST SYSTEM</b>\n\nChoose target audience:",
            reply_markup=admin_broadcast_keyboard(),
        )

    @app.on_callback_query(filters.regex(r"^adm:bc$"))
    async def cb_bc_home(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "broadcast"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        await query.answer()
        await safe_edit_text(
            query.message,
            "📣 <b>BROADCAST SYSTEM</b>\n\nChoose target audience:",
            reply_markup=admin_broadcast_keyboard(),
        )

    @app.on_callback_query(filters.regex(r"^adm:bc:target:(all|premium|free|groups)$"))
    async def cb_bc_target(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "broadcast"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        target = query.data.split(":")[3]
        await set_awaiting_input(
            query.from_user.id,
            query.message.chat.id,
            {"kind": "adm_bc", "target": target, "msg_id": query.message.id},
        )
        await query.answer()
        await query.message.reply_text(
            f"📣 Send the text or media message you want to broadcast to <b>{target}</b>: (or /cancel_input)",
            reply_markup=prompt_reply_markup(query.message),
        )

    @app.on_callback_query(filters.regex(r"^adm:bc:stop:([a-zA-Z0-9]+)$"))
    async def cb_bc_stop(client: Client, query: CallbackQuery) -> None:
        if not await has_admin_permission(query.from_user.id, "broadcast"):
            await query.answer("⛔ Permission denied.", show_alert=True)
            return
        bc_id = query.data.split(":")[3]
        ACTIVE_BROADCAST_STOP[bc_id] = True
        await query.answer("Stopping broadcast...", show_alert=True)
