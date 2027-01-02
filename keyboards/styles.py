"""
Centralized inline keyboard button styling helpers for Telegram colored buttons
via Kurigram's native `ButtonStyle` (MTProto Layer 223+ / Bot API 9.4+).
Gracefully omits styling if running against an older Pyrogram layer without `ButtonStyle`.
"""

from __future__ import annotations

from typing import Any, Optional

from pyrogram import enums
from pyrogram.types import InlineKeyboardButton

_BUTTON_STYLE_ENUM = getattr(enums, "ButtonStyle", None)

STYLE_DEFAULT = "default"
STYLE_PRIMARY = "primary"
STYLE_SUCCESS = "success"
STYLE_DANGER = "danger"


def resolve_button_style(style: Any) -> Any:
    """Maps string or enum style names to `pyrogram.enums.ButtonStyle` when supported."""
    if _BUTTON_STYLE_ENUM is None or style is None:
        return None
    if isinstance(style, _BUTTON_STYLE_ENUM):
        return style
    key = str(style).strip().upper()
    if not key or key == "DEFAULT":
        return getattr(_BUTTON_STYLE_ENUM, "DEFAULT", None)
    return getattr(_BUTTON_STYLE_ENUM, key, None)


def styled_button(
    text: str,
    *,
    style: Optional[str] = None,
    icon_custom_emoji_id: Optional[str] = None,
    **kwargs: Any,
) -> InlineKeyboardButton:
    """Builds an InlineKeyboardButton applying Telegram button colors when supported."""
    resolved = resolve_button_style(style)
    if resolved is not None and resolved != getattr(_BUTTON_STYLE_ENUM, "DEFAULT", None):
        kwargs["style"] = resolved
    if icon_custom_emoji_id and _BUTTON_STYLE_ENUM is not None:
        kwargs["icon_custom_emoji_id"] = icon_custom_emoji_id
    return InlineKeyboardButton(text, **kwargs)


def choice_style(active: bool, active_style: str = STYLE_PRIMARY) -> Optional[str]:
    """Returns `active_style` when selected, otherwise default button styling."""
    return active_style if active else None


def toggle_style(
    enabled: bool,
    on_style: str = STYLE_SUCCESS,
    off_style: Optional[str] = STYLE_DANGER,
) -> Optional[str]:
    """Returns semantic color style for ON/OFF toggle buttons."""
    return on_style if enabled else off_style
