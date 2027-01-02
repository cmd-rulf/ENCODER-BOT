"""
Main navigation, help, and general user keyboards.
"""

from __future__ import annotations

from pyrogram.types import InlineKeyboardMarkup

from keyboards.styles import STYLE_DANGER, STYLE_PRIMARY, styled_button


def start_keyboard(is_admin: bool = False, bot_username: str = "") -> InlineKeyboardMarkup:
    rows = [
        [
            styled_button("⚙️ Settings", callback_data="menu:settings"),
            styled_button("📊 My Stats", callback_data="menu:mystats"),
        ],
        [
            styled_button("📖 Help & Commands", callback_data="menu:help"),
            styled_button("📡 Server Status", callback_data="menu:status"),
        ],
    ]
    if bot_username:
        rows.append(
            [
                styled_button(
                    "➕ Add to Group",
                    url=f"https://t.me/{bot_username}?startgroup=true",
                    style=STYLE_PRIMARY,
                )
            ]
        )
    if is_admin:
        rows.append([styled_button("🛡️ Admin Dashboard", callback_data="adm:home", style=STYLE_PRIMARY)])
    rows.append([styled_button("❌ Close", callback_data="menu:close", style=STYLE_DANGER)])
    return InlineKeyboardMarkup(rows)


def help_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button("🎬 Encoding", callback_data="help:encode"),
                styled_button("🎧 Audio & /af", callback_data="help:audio"),
            ],
            [
                styled_button("💬 Subtitles", callback_data="help:subs"),
                styled_button("💧 Watermark & Meta", callback_data="help:wm"),
            ],
            [
                styled_button("👥 Groups", callback_data="help:groups"),
                styled_button("💎 Plans & Quotas", callback_data="help:plans"),
            ],
            [
                styled_button("🏠 Home", callback_data="menu:start", style=STYLE_PRIMARY),
                styled_button("❌ Close", callback_data="menu:close", style=STYLE_DANGER),
            ],
        ]
    )
