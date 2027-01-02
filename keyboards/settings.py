"""
Personal user settings inline keyboards.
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
from services.ffmpeg import (
    AV1_CODECS,
    normalize_aspect_ratio,
    normalize_reframe,
    normalize_video_codec,
    resolve_standard_preset,
    resolve_svtav1_preset,
)


def _mark(label: str, active: bool) -> str:
    return f"✓ {label}" if active else label


def user_settings_keyboard(us: Dict[str, Any]) -> InlineKeyboardMarkup:
    codec = normalize_video_codec(us.get("default_codec", "libx264"))
    is_av1 = codec in AV1_CODECS
    fmt = us.get("default_format", "mp4")
    crf = int(us.get("default_crf", 45 if is_av1 else 23))
    preset = str(us.get("default_preset", "6" if codec == "libsvtav1" else "medium"))
    res = us.get("default_resolution", "original")
    aspect_disp = "16:9" if normalize_aspect_ratio(us.get("aspect_ratio")) == "16:9" else "Source"
    rf_val = normalize_reframe(us.get("reframe"))
    reframe_disp = "Pass" if rf_val == "pass" else rf_val
    acodec = us.get("default_audio_codec", "aac")
    force_sub = bool(us.get("force_subtitle", False))
    rem_meta = bool(us.get("remove_metadata", False))
    auto_enc = bool(us.get("auto_encode", False))
    notify = bool(us.get("notify_pref", True))
    wm_on = bool((us.get("watermark_pref") or {}).get("enabled", False))
    has_thumb = bool(str(us.get("custom_thumb_file_id") or "").strip())
    is_custom_crf = crf not in ({35, 45, 50} if is_av1 else {18, 23, 28})

    return InlineKeyboardMarkup(
        [
            [
                styled_button(_mark("H.264", codec == "libx264"), callback_data="uset:vc:libx264", style=choice_style(codec == "libx264")),
                styled_button(_mark("H.265", codec == "libx265"), callback_data="uset:vc:libx265", style=choice_style(codec == "libx265")),
                styled_button(_mark("AV1", codec == "libsvtav1"), callback_data="uset:vc:libsvtav1", style=choice_style(codec == "libsvtav1")),
            ],
            [
                styled_button(_mark("MP4", fmt == "mp4"), callback_data="uset:fmt:mp4", style=choice_style(fmt == "mp4")),
                styled_button(_mark("MKV", fmt == "mkv"), callback_data="uset:fmt:mkv", style=choice_style(fmt == "mkv")),
                styled_button(_mark("AVI", fmt == "avi"), callback_data="uset:fmt:avi", style=choice_style(fmt == "avi")),
            ],
            [
                *(
                    [
                        styled_button(_mark(f"CRF {c}", crf == c), callback_data=f"uset:crf:{c}", style=choice_style(crf == c))
                        for c in (35, 45, 50)
                    ]
                    if is_av1
                    else [
                        styled_button(_mark(f"CRF {c}", crf == c), callback_data=f"uset:crf:{c}", style=choice_style(crf == c))
                        for c in (18, 23, 28)
                    ]
                ),
                styled_button(
                    f"✓ Custom ({crf})" if is_custom_crf else "Custom CRF",
                    callback_data="uset:ask:crf",
                    style=choice_style(is_custom_crf),
                ),
            ],
            (
                [
                    styled_button(
                        _mark("Preset 4", resolve_svtav1_preset(preset) == "4"),
                        callback_data="uset:pre:4",
                        style=choice_style(resolve_svtav1_preset(preset) == "4"),
                    ),
                    styled_button(
                        _mark("Preset 6", resolve_svtav1_preset(preset) == "6"),
                        callback_data="uset:pre:6",
                        style=choice_style(resolve_svtav1_preset(preset) == "6"),
                    ),
                    styled_button(
                        _mark("Preset 8", resolve_svtav1_preset(preset) == "8"),
                        callback_data="uset:pre:8",
                        style=choice_style(resolve_svtav1_preset(preset) == "8"),
                    ),
                ]
                if codec == "libsvtav1"
                else [
                    styled_button(
                        _mark("Fast", resolve_standard_preset(preset) == "fast"),
                        callback_data="uset:pre:fast",
                        style=choice_style(resolve_standard_preset(preset) == "fast"),
                    ),
                    styled_button(
                        _mark("Medium", resolve_standard_preset(preset) == "medium"),
                        callback_data="uset:pre:medium",
                        style=choice_style(resolve_standard_preset(preset) == "medium"),
                    ),
                    styled_button(
                        _mark("Slow", resolve_standard_preset(preset) == "slow"),
                        callback_data="uset:pre:slow",
                        style=choice_style(resolve_standard_preset(preset) == "slow"),
                    ),
                ]
            ),
            [
                styled_button(_mark("Orig", res == "original"), callback_data="uset:res:original", style=choice_style(res == "original")),
                styled_button(_mark("1080p", res == "1080p"), callback_data="uset:res:1080p", style=choice_style(res == "1080p")),
                styled_button(_mark("720p", res == "720p"), callback_data="uset:res:720p", style=choice_style(res == "720p")),
                styled_button(_mark("480p", res == "480p"), callback_data="uset:res:480p", style=choice_style(res == "480p")),
            ],
            [
                styled_button(f"📐 Aspect: {aspect_disp}", callback_data="uset:arcycle"),
                styled_button(f"🎞️ Reframe: {reframe_disp}", callback_data="uset:rfcycle"),
                styled_button("❓ Reframe Info", callback_data="uset:rfinfo"),
            ],
            [
                styled_button(_mark("Copy", acodec == "copy"), callback_data="uset:ac:copy", style=choice_style(acodec == "copy")),
                styled_button(_mark("AAC", acodec == "aac"), callback_data="uset:ac:aac", style=choice_style(acodec == "aac")),
                styled_button(_mark("OPUS", acodec == "opus"), callback_data="uset:ac:opus", style=choice_style(acodec == "opus")),
                styled_button(_mark("MP3", acodec == "mp3"), callback_data="uset:ac:mp3", style=choice_style(acodec == "mp3")),
            ],
            [
                styled_button(f"Audio BR: {us.get('audio_bitrate', '128k')}", callback_data="uset:ask:abr"),
                styled_button(f"Channels: {us.get('audio_channels', 'stereo')}", callback_data="uset:chcycle"),
                styled_button(f"SR: {us.get('sample_rate', 48000)}", callback_data="uset:srcycle"),
            ],
            [
                styled_button(
                    f"Force Sub: {'🟢' if force_sub else '🔴'}",
                    callback_data="uset:tog:force_subtitle",
                    style=toggle_style(force_sub, STYLE_SUCCESS, None),
                ),
                styled_button(
                    f"Sub Lang: {us.get('preferred_sub_lang', 'eng')}",
                    callback_data="uset:ask:sublang",
                ),
            ],
            [
                styled_button(
                    f"Strip Meta: {'🟢' if rem_meta else '🔴'}",
                    callback_data="uset:tog:remove_metadata",
                    style=toggle_style(rem_meta, STYLE_SUCCESS, None),
                ),
                styled_button(
                    f"Auto Watermark: {'🟢' if wm_on else '🔴'}",
                    callback_data="uset:togwm",
                    style=toggle_style(wm_on, STYLE_SUCCESS, None),
                ),
            ],
            [
                styled_button(
                    f"Auto Encode: {'🟢' if auto_enc else '🔴'}",
                    callback_data="uset:tog:auto_encode",
                    style=toggle_style(auto_enc, STYLE_SUCCESS, None),
                ),
                styled_button(
                    f"Notify: {'🟢' if notify else '🔴'}",
                    callback_data="uset:tog:notify_pref",
                    style=toggle_style(notify, STYLE_PRIMARY, None),
                ),
            ],
            (
                [
                    styled_button("🖼️ Change Thumb", callback_data="uset:ask:thumb", style=STYLE_PRIMARY),
                    styled_button("👁️ View Thumb", callback_data="uset:viewthumb"),
                    styled_button("🗑️ Del Thumb", callback_data="uset:delthumb", style=STYLE_DANGER),
                ]
                if has_thumb
                else [
                    styled_button("🖼️ Set Custom Thumbnail", callback_data="uset:ask:thumb"),
                ]
            ),
            [
                styled_button("🔄 Reset to Defaults", callback_data="uset:reset", style=STYLE_DANGER),
                styled_button("🏠 Home", callback_data="menu:start", style=STYLE_PRIMARY),
            ],
            [
                styled_button("❌ Close", callback_data="menu:close", style=STYLE_DANGER),
            ],
        ]
    )
