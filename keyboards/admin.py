"""
Admin dashboard, user management, limits, premium, groups, force-sub, encoding config,
broadcast, statistics, roles, and maintenance keyboards.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from keyboards.styles import (
    STYLE_DANGER,
    STYLE_PRIMARY,
    STYLE_SUCCESS,
    choice_style,
    styled_button,
    toggle_style,
)


def admin_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button("👥 Users", callback_data="adm:users"),
                styled_button("💎 Premium", callback_data="adm:prem"),
            ],
            [
                styled_button("⚖️ Free/Prem Limits", callback_data="adm:lim"),
                styled_button("🏢 Groups", callback_data="adm:grp"),
            ],
            [
                styled_button("📢 Force Sub", callback_data="adm:fsub"),
                styled_button("⚙️ Encoding Config", callback_data="adm:enc"),
            ],
            [
                styled_button("📣 Broadcast", callback_data="adm:bc"),
                styled_button("📈 Statistics", callback_data="adm:stats"),
            ],
            [
                styled_button("🛡️ Admin Roles", callback_data="adm:roles"),
                styled_button("🔧 Access & Maint", callback_data="adm:maint"),
            ],
            [
                styled_button("🔄 Refresh", callback_data="adm:home", style=STYLE_PRIMARY),
                styled_button("🏠 User Home", callback_data="menu:start"),
            ],
            [styled_button("❌ Close", callback_data="menu:close", style=STYLE_DANGER)],
        ]
    )


def admin_users_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [styled_button("🔍 Search User by ID", callback_data="adm:usr:search", style=STYLE_PRIMARY)],
            [
                styled_button("📋 Recent Users", callback_data="adm:usr:list:0"),
                styled_button("🚫 Banned Users", callback_data="adm:usr:banned:0", style=STYLE_DANGER),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )


def admin_user_detail_keyboard(user_doc: Dict[str, Any]) -> InlineKeyboardMarkup:
    uid = user_doc["user_id"]
    banned = bool(user_doc.get("banned"))
    prem = bool(user_doc.get("premium_status"))
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    "✅ Unban User" if banned else "🚫 Ban User",
                    callback_data=f"adm:usr:{'unban' if banned else 'ban'}:{uid}",
                    style=STYLE_SUCCESS if banned else STYLE_DANGER,
                ),
                styled_button(
                    "❌ Remove Premium" if prem else "💎 Grant 30d Prem",
                    callback_data=f"adm:usr:{'rmprem' if prem else 'addprem30'}:{uid}",
                    style=STYLE_DANGER if prem else STYLE_SUCCESS,
                ),
            ],
            [
                styled_button("⏳ Custom Prem Days", callback_data=f"adm:usr:premcustom:{uid}"),
                styled_button("♾️ Permanent Prem", callback_data=f"adm:usr:premperm:{uid}"),
            ],
            [
                styled_button("➕ Extend +30d", callback_data=f"adm:usr:premext30:{uid}", style=STYLE_SUCCESS),
                styled_button("🔄 Reset Daily Limit", callback_data=f"adm:usr:rstquota:{uid}", style=STYLE_DANGER),
            ],
            [styled_button("📜 User Activity", callback_data=f"adm:usr:act:{uid}")],
            [styled_button("⬅️ Back to Users", callback_data="adm:users", style=STYLE_PRIMARY)],
        ]
    )


def admin_limits_keyboard(settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"Free Size: {settings.get('free_file_size_limit', 1800)} MB",
                    callback_data="adm:lim:ask:free_file_size_limit",
                ),
                styled_button(
                    f"Free Daily: {settings.get('free_daily_limit', 5)}",
                    callback_data="adm:lim:ask:free_daily_limit",
                ),
            ],
            [
                styled_button(
                    f"Free Conc: {settings.get('free_concurrent_limit', 1)}",
                    callback_data="adm:lim:ask:free_concurrent_limit",
                ),
                styled_button(
                    f"Free Batch: {settings.get('free_batch_limit', 5)}",
                    callback_data="adm:lim:ask:free_batch_limit",
                ),
            ],
            [
                styled_button(
                    f"Prem Size: {settings.get('premium_file_size_limit', 1800)} MB",
                    callback_data="adm:lim:ask:premium_file_size_limit",
                ),
                styled_button(
                    f"Prem Daily: {settings.get('premium_daily_limit', 0) or 'Unlim'}",
                    callback_data="adm:lim:ask:premium_daily_limit",
                ),
            ],
            [
                styled_button(
                    f"Prem Conc: {settings.get('premium_concurrent_limit', 2)}",
                    callback_data="adm:lim:ask:premium_concurrent_limit",
                ),
                styled_button(
                    f"Prem Batch: {settings.get('premium_batch_limit', 10)}",
                    callback_data="adm:lim:ask:premium_batch_limit",
                ),
            ],
            [
                styled_button(
                    f"Free Merge: {settings.get('free_max_merge_files', 5)} clips",
                    callback_data="adm:lim:ask:free_max_merge_files",
                ),
                styled_button(
                    f"Prem Merge: {settings.get('premium_max_merge_files', 10)} clips",
                    callback_data="adm:lim:ask:premium_max_merge_files",
                ),
            ],
            [
                styled_button(
                    f"Free Max Dur: {settings.get('free_max_duration_sec', 0) or 'Unlim'}s",
                    callback_data="adm:lim:ask:free_max_duration_sec",
                ),
                styled_button("🎛️ Free Functions", callback_data="adm:lim:freefuncs"),
            ],
            [
                styled_button("🎬 Free Codecs/Formats", callback_data="adm:lim:freeopts"),
                styled_button("⬅️ Back", callback_data="adm:home", style=STYLE_PRIMARY),
            ],
        ]
    )


def admin_groups_keyboard(is_in_group: bool = False) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if is_in_group:
        rows.append([styled_button("✅ Authorize Current Group", callback_data="adm:grp:authcur", style=STYLE_SUCCESS)])
    rows.extend(
        [
            [
                styled_button("📋 View Authorized Groups", callback_data="adm:grp:list:0"),
                styled_button("🔍 Search Group ID", callback_data="adm:grp:search", style=STYLE_PRIMARY),
            ],
            [
                styled_button("🗑️ Remove Group Auth", callback_data="adm:grp:askrm", style=STYLE_DANGER),
                styled_button("📊 Group Statistics", callback_data="adm:grp:stats"),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )
    return InlineKeyboardMarkup(rows)


def admin_fsub_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"Force Sub: {'🟢 Enabled' if enabled else '🔴 Disabled'}",
                    callback_data="adm:fsub:tog",
                    style=toggle_style(enabled),
                )
            ],
            [
                styled_button("➕ Add Channel", callback_data="adm:fsub:add", style=STYLE_SUCCESS),
                styled_button("➖ Remove Channel", callback_data="adm:fsub:rm", style=STYLE_DANGER),
            ],
            [
                styled_button("✏️ Edit Message", callback_data="adm:fsub:msg"),
                styled_button("📋 View Channels", callback_data="adm:fsub:list"),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )


def admin_encoding_keyboard(settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    hw_on = bool(settings.get("hw_accel_enabled", True))
    cleanup_on = bool(settings.get("auto_cleanup", True))
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"Codec: {settings.get('default_codec', 'libx264')}",
                    callback_data="adm:enc:ask:default_codec",
                ),
                styled_button(
                    f"Format: {settings.get('default_format', 'mp4')}",
                    callback_data="adm:enc:ask:default_format",
                ),
            ],
            [
                styled_button(
                    f"CRF: {settings.get('default_crf', 23)}",
                    callback_data="adm:enc:ask:default_crf",
                ),
                styled_button(
                    f"Preset: {settings.get('default_preset', 'medium')}",
                    callback_data="adm:enc:ask:default_preset",
                ),
            ],
            [
                styled_button(
                    f"Max FFmpeg: {settings.get('max_ffmpeg_processes', 2)}",
                    callback_data="adm:enc:ask:max_ffmpeg_processes",
                ),
                styled_button(
                    f"Max Conc: {settings.get('concurrent_job_limit', 2)}",
                    callback_data="adm:enc:ask:concurrent_job_limit",
                ),
            ],
            [
                styled_button(
                    f"Max Dur(s): {settings.get('max_encoding_duration', 7200)}",
                    callback_data="adm:enc:ask:max_encoding_duration",
                ),
                styled_button(
                    f"HW Accel: {'🟢' if hw_on else '🔴'}",
                    callback_data="adm:enc:tog:hw_accel_enabled",
                    style=toggle_style(hw_on, STYLE_SUCCESS, None),
                ),
            ],
            [
                styled_button(
                    f"Auto Cleanup: {'🟢' if cleanup_on else '🔴'}",
                    callback_data="adm:enc:tog:auto_cleanup",
                    style=toggle_style(cleanup_on, STYLE_SUCCESS, None),
                ),
                styled_button(
                    f"TZ: {settings.get('timezone', 'UTC')}",
                    callback_data="adm:enc:ask:timezone",
                ),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )


def admin_maintenance_keyboard(settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    maint = bool(settings.get("maintenance_mode", False))
    stop_new = bool(settings.get("stop_new_jobs", False))
    pm_on = bool(settings.get("pm_mode_enabled", True))
    inline_on = bool(settings.get("inline_mode_enabled", True))
    grp_on = bool(settings.get("group_mode_enabled", True))
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"PM Tasks: {'🟢 Open' if pm_on else '🔴 Closed'}",
                    callback_data="adm:acc:pm",
                    style=toggle_style(pm_on),
                ),
                styled_button(
                    f"Inline Mode: {'🟢 Open' if inline_on else '🔴 Closed'}",
                    callback_data="adm:acc:inline",
                    style=toggle_style(inline_on),
                ),
            ],
            [
                styled_button(
                    f"Group Mode: {'🟢 Open' if grp_on else '🔴 Closed'}",
                    callback_data="adm:acc:group",
                    style=toggle_style(grp_on),
                ),
                styled_button(
                    "🟢 Maint OFF" if maint else "🔧 Maint ON",
                    callback_data="adm:maint:tog",
                    style=STYLE_DANGER if maint else STYLE_PRIMARY,
                ),
            ],
            [
                styled_button(
                    "▶️ Resume New Jobs" if stop_new else "⏸ Stop New Jobs",
                    callback_data="adm:maint:stopnew",
                    style=STYLE_SUCCESS if stop_new else STYLE_DANGER,
                ),
                styled_button("♻️ Process Restart", callback_data="adm:maint:restart", style=STYLE_DANGER),
            ],
            [
                styled_button("🗑️ Cancel Queued Jobs", callback_data="adm:maint:cancelq", style=STYLE_DANGER),
                styled_button("🛑 Cancel Active Jobs", callback_data="adm:maint:cancela", style=STYLE_DANGER),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )


def admin_broadcast_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_button("🌍 All Users", callback_data="adm:bc:target:all"),
                styled_button("💎 Premium Users", callback_data="adm:bc:target:premium"),
            ],
            [
                styled_button("🆓 Free Users", callback_data="adm:bc:target:free"),
                styled_button("🏢 Authorized Groups", callback_data="adm:bc:target:groups"),
            ],
            [styled_button("⬅️ Back to Admin", callback_data="adm:home", style=STYLE_PRIMARY)],
        ]
    )
