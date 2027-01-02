"""
Group settings and authorization confirmation keyboards.
"""

from __future__ import annotations

from typing import Any, Dict

from pyrogram.types import InlineKeyboardMarkup

from keyboards.styles import (
    STYLE_DANGER,
    STYLE_PRIMARY,
    STYLE_SUCCESS,
    choice_style,
    styled_button,
    toggle_style,
)


def group_settings_keyboard(group_id: int, gs: Dict[str, Any]) -> InlineKeyboardMarkup:
    enabled = bool(gs.get("encoding_enabled", True))
    deliv = gs.get("delivery_mode", "ask")
    fsub = bool(gs.get("force_sub_enabled", False))
    notif = bool(gs.get("notifications_enabled", True))
    codecs = gs.get("allowed_codecs", ["libx264", "libx265", "libsvtav1"])
    fmts = gs.get("allowed_formats", ["mp4", "mkv", "avi"])

    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"Encoding: {'🟢 Enabled' if enabled else '🔴 Disabled'}",
                    callback_data=f"gset:tog:{group_id}:encoding_enabled",
                    style=toggle_style(enabled),
                )
            ],
            [
                styled_button(
                    f"{'✓ ' if deliv=='group' else ''}Group",
                    callback_data=f"gset:del:{group_id}:group",
                    style=choice_style(deliv == "group"),
                ),
                styled_button(
                    f"{'✓ ' if deliv=='private' else ''}Private",
                    callback_data=f"gset:del:{group_id}:private",
                    style=choice_style(deliv == "private"),
                ),
                styled_button(
                    f"{'✓ ' if deliv=='ask' else ''}Ask",
                    callback_data=f"gset:del:{group_id}:ask",
                    style=choice_style(deliv == "ask"),
                ),
            ],
            [
                styled_button(
                    f"{'✓ ' if 'libx264' in codecs else ''}H.264",
                    callback_data=f"gset:cdc:{group_id}:libx264",
                    style=choice_style("libx264" in codecs),
                ),
                styled_button(
                    f"{'✓ ' if 'libx265' in codecs else ''}H.265",
                    callback_data=f"gset:cdc:{group_id}:libx265",
                    style=choice_style("libx265" in codecs),
                ),
                styled_button(
                    f"{'✓ ' if 'libsvtav1' in codecs else ''}AV1",
                    callback_data=f"gset:cdc:{group_id}:libsvtav1",
                    style=choice_style("libsvtav1" in codecs),
                ),
            ],
            [
                styled_button(
                    f"{'✓ ' if 'mp4' in fmts else ''}MP4",
                    callback_data=f"gset:fmt:{group_id}:mp4",
                    style=choice_style("mp4" in fmts),
                ),
                styled_button(
                    f"{'✓ ' if 'mkv' in fmts else ''}MKV",
                    callback_data=f"gset:fmt:{group_id}:mkv",
                    style=choice_style("mkv" in fmts),
                ),
                styled_button(
                    f"{'✓ ' if 'avi' in fmts else ''}AVI",
                    callback_data=f"gset:fmt:{group_id}:avi",
                    style=choice_style("avi" in fmts),
                ),
            ],
            [
                styled_button(
                    f"Max MB: {gs.get('max_file_size_mb') or 'Global'}",
                    callback_data=f"gset:ask:{group_id}:max_file_size_mb",
                ),
                styled_button(
                    f"Daily/User: {gs.get('daily_jobs_per_member') or 'Global'}",
                    callback_data=f"gset:ask:{group_id}:daily_jobs_per_member",
                ),
            ],
            [
                styled_button(
                    f"Concurrent: {gs.get('max_concurrent_jobs', 2)}",
                    callback_data=f"gset:ask:{group_id}:max_concurrent_jobs",
                ),
                styled_button(
                    f"Max Batch: {gs.get('max_batch_size') or 'Global'}",
                    callback_data=f"gset:ask:{group_id}:max_batch_size",
                ),
            ],
            [
                styled_button(
                    f"Group ForceSub: {'🟢' if fsub else '🔴'}",
                    callback_data=f"gset:tog:{group_id}:force_sub_enabled",
                    style=toggle_style(fsub, STYLE_SUCCESS, None),
                ),
                styled_button(
                    f"Notify: {'🟢' if notif else '🔴'}",
                    callback_data=f"gset:tog:{group_id}:notifications_enabled",
                    style=toggle_style(notif, STYLE_PRIMARY, None),
                ),
            ],
            [
                styled_button("🎛️ Allowed Commands", callback_data=f"gset:cmds:{group_id}", style=STYLE_PRIMARY),
                styled_button("❌ Close", callback_data=f"gset:close:{group_id}", style=STYLE_DANGER),
            ],
        ]
    )


def unauthorize_confirm_keyboard(group_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button("✅ Confirm Remove", callback_data=f"gauth:unauth:{group_id}", style=STYLE_DANGER),
                styled_button("❌ Cancel", callback_data=f"gauth:cancel:{group_id}"),
            ]
        ]
    )
