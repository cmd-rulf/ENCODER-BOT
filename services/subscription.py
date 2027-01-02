"""
Force subscription verification service using Telegram getChatMember.
Supports global required channels and per-group required channels.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from pyrogram import Client
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import ChatAdminRequired, FloodWait, UserNotParticipant
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from database import db
from keyboards.styles import STYLE_SUCCESS, styled_button
from utils.logger import logger
from utils.permissions import is_bot_admin


SUBSCRIBED_STATUSES = {
    ChatMemberStatus.OWNER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.RESTRICTED,
}


async def check_user_subscriptions(
    client: Client,
    user_id: int,
    group_id: Optional[int] = None,
) -> Tuple[bool, List[Dict], str]:
    """
    Checks whether `user_id` is a member of all required global and (if applicable) group channels.
    Never treats API errors as subscribed.
    Returns (passed, missing_channels, prompt_message).
    """
    if await is_bot_admin(user_id):
        return True, [], ""

    admin_settings = await db.get_admin_settings()
    fsub_cfg = admin_settings.get("force_subscription_settings") or {}
    channels_to_check: List[Dict] = []

    if fsub_cfg.get("enabled"):
        global_channels = await db.list_force_sub_channels(group_id=None, enabled_only=True)
        channels_to_check.extend(global_channels)

    if group_id is not None:
        grp = await db.get_group(group_id)
        if grp and grp.get("group_settings", {}).get("force_sub_enabled"):
            grp_channels = await db.list_force_sub_channels(group_id=group_id, enabled_only=True)
            channels_to_check.extend(grp_channels)

    if not channels_to_check:
        return True, [], ""

    missing: List[Dict] = []
    for ch in channels_to_check:
        cid = ch["channel_id"]
        try:
            member = await client.get_chat_member(cid, user_id)
            if member.status not in SUBSCRIBED_STATUSES:
                missing.append(ch)
        except UserNotParticipant:
            missing.append(ch)
        except (ChatAdminRequired, FloodWait) as exc:
            logger.warning("Force-sub check failed for channel %s (user %s): %s", cid, user_id, exc)
            missing.append(ch)
        except Exception as exc:
            logger.warning("Force-sub API error for channel %s (user %s): %s", cid, user_id, exc)
            missing.append(ch)

    prompt = fsub_cfg.get(
        "message",
        "🔒 <b>ACCESS RESTRICTED</b>\n\nJoin our required channels to continue using the bot.",
    )
    return len(missing) == 0, missing, prompt


def build_force_sub_keyboard(
    missing_channels: List[Dict],
    verify_callback: str = "fsub:verify",
) -> InlineKeyboardMarkup:
    rows = []
    for idx, ch in enumerate(missing_channels, start=1):
        label = ch.get("button_label") or f"JOIN {ch.get('channel_title') or f'CHANNEL {idx}'}"
        url = ch.get("invite_url") or ""
        if not url and isinstance(ch.get("channel_id"), str) and str(ch["channel_id"]).startswith("@"):
            url = f"https://t.me/{str(ch['channel_id']).lstrip('@')}"
        if url:
            rows.append([styled_button(label[:64], url=url, style=STYLE_SUCCESS)])
    rows.append([styled_button("✅ VERIFY SUBSCRIPTION", callback_data=verify_callback, style=STYLE_SUCCESS)])
    return InlineKeyboardMarkup(rows)


async def enforce_force_subscription(
    client: Client,
    event: Message | CallbackQuery,
    group_id: Optional[int] = None,
) -> bool:
    """
    Sends the restriction prompt and returns False if the user hasn't joined required channels.
    """
    user = event.from_user
    if not user:
        return False
    passed, missing, prompt = await check_user_subscriptions(client, user.id, group_id=group_id)
    if passed:
        return True

    markup = build_force_sub_keyboard(missing, verify_callback=f"fsub:verify:{user.id}")
    if isinstance(event, CallbackQuery):
        await event.answer("Please join all required channels first.", show_alert=True)
        try:
            await event.message.reply_text(prompt, reply_markup=markup, disable_web_page_preview=True)
        except Exception:
            pass
    else:
        await event.reply_text(prompt, reply_markup=markup, disable_web_page_preview=True)
    return False
