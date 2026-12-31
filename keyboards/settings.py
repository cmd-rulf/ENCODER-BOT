"""
Personal user settings inline keyboards.
"""

from __future__ import annotations

from typing import Any, Dict

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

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

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(_mark("H.264", codec == "libx264"), callback_data="uset:vc:libx264"),
                InlineKeyboardButton(_mark("H.265", codec == "libx265"), callback_data="uset:vc:libx265"),
                InlineKeyboardButton(_mark("AV1", codec == "libsvtav1"), callback_data="uset:vc:libsvtav1"),
            ],
            [
                InlineKeyboardButton(_mark("MP4", fmt == "mp4"), callback_data="uset:fmt:mp4"),
                InlineKeyboardButton(_mark("MKV", fmt == "mkv"), callback_data="uset:fmt:mkv"),
                InlineKeyboardButton(_mark("AVI", fmt == "avi"), callback_data="uset:fmt:avi"),
            ],
            [
                *(
                    [
                        InlineKeyboardButton(_mark(f"CRF {c}", crf == c), callback_data=f"uset:crf:{c}")
                        for c in (35, 45, 50)
                    ]
                    if is_av1
                    else [
                        InlineKeyboardButton(_mark(f"CRF {c}", crf == c), callback_data=f"uset:crf:{c}")
                        for c in (18, 23, 28)
                    ]
                ),
                InlineKeyboardButton(
                    f"✓ Custom ({crf})"
                    if crf not in ({35, 45, 50} if is_av1 else {18, 23, 28})
                    else "Custom CRF",
                    callback_data="uset:ask:crf",
                ),
            ],
            (
                [
                    InlineKeyboardButton(
                        _mark("Preset 4", resolve_svtav1_preset(preset) == "4"),
                        callback_data="uset:pre:4",
                    ),
                    InlineKeyboardButton(
                        _mark("Preset 6", resolve_svtav1_preset(preset) == "6"),
                        callback_data="uset:pre:6",
                    ),
                    InlineKeyboardButton(
                        _mark("Preset 8", resolve_svtav1_preset(preset) == "8"),
                        callback_data="uset:pre:8",
                    ),
                ]
                if codec == "libsvtav1"
                else [
                    InlineKeyboardButton(
                        _mark("Fast", resolve_standard_preset(preset) == "fast"),
                        callback_data="uset:pre:fast",
                    ),
                    InlineKeyboardButton(
                        _mark("Medium", resolve_standard_preset(preset) == "medium"),
                        callback_data="uset:pre:medium",
                    ),
                    InlineKeyboardButton(
                        _mark("Slow", resolve_standard_preset(preset) == "slow"),
                        callback_data="uset:pre:slow",
                    ),
                ]
            ),
            [
                InlineKeyboardButton(_mark("Orig", res == "original"), callback_data="uset:res:original"),
                InlineKeyboardButton(_mark("1080p", res == "1080p"), callback_data="uset:res:1080p"),
                InlineKeyboardButton(_mark("720p", res == "720p"), callback_data="uset:res:720p"),
                InlineKeyboardButton(_mark("480p", res == "480p"), callback_data="uset:res:480p"),
            ],
            [
                InlineKeyboardButton(f"📐 Aspect: {aspect_disp}", callback_data="uset:arcycle"),
                InlineKeyboardButton(f"🎞️ Reframe: {reframe_disp}", callback_data="uset:rfcycle"),
                InlineKeyboardButton("❓ Reframe Info", callback_data="uset:rfinfo"),
            ],
            [
                InlineKeyboardButton(_mark("Copy", acodec == "copy"), callback_data="uset:ac:copy"),
                InlineKeyboardButton(_mark("AAC", acodec == "aac"), callback_data="uset:ac:aac"),
                InlineKeyboardButton(_mark("OPUS", acodec == "opus"), callback_data="uset:ac:opus"),
                InlineKeyboardButton(_mark("MP3", acodec == "mp3"), callback_data="uset:ac:mp3"),
            ],
            [
                InlineKeyboardButton(f"Audio BR: {us.get('audio_bitrate', '128k')}", callback_data="uset:ask:abr"),
                InlineKeyboardButton(f"Channels: {us.get('audio_channels', 'stereo')}", callback_data="uset:chcycle"),
                InlineKeyboardButton(f"SR: {us.get('sample_rate', 48000)}", callback_data="uset:srcycle"),
            ],
            [
                InlineKeyboardButton(
                    f"Force Sub: {'🟢' if force_sub else '🔴'}",
                    callback_data="uset:tog:force_subtitle",
                ),
                InlineKeyboardButton(
                    f"Sub Lang: {us.get('preferred_sub_lang', 'eng')}",
                    callback_data="uset:ask:sublang",
                ),
            ],
            [
                InlineKeyboardButton(
                    f"Strip Meta: {'🟢' if rem_meta else '🔴'}",
                    callback_data="uset:tog:remove_metadata",
                ),
                InlineKeyboardButton(
                    f"Auto Watermark: {'🟢' if wm_on else '🔴'}",
                    callback_data="uset:togwm",
                ),
            ],
            [
                InlineKeyboardButton(
                    f"Auto Encode: {'🟢' if auto_enc else '🔴'}",
                    callback_data="uset:tog:auto_encode",
                ),
                InlineKeyboardButton(
                    f"Notify: {'🟢' if notify else '🔴'}",
                    callback_data="uset:tog:notify_pref",
                ),
            ],
            (
                [
                    InlineKeyboardButton("🖼️ Change Thumb", callback_data="uset:ask:thumb"),
                    InlineKeyboardButton("👁️ View Thumb", callback_data="uset:viewthumb"),
                    InlineKeyboardButton("🗑️ Del Thumb", callback_data="uset:delthumb"),
                ]
                if has_thumb
                else [
                    InlineKeyboardButton("🖼️ Set Custom Thumbnail", callback_data="uset:ask:thumb"),
                ]
            ),
            [
                InlineKeyboardButton("🔄 Reset to Defaults", callback_data="uset:reset"),
                InlineKeyboardButton("🏠 Home", callback_data="menu:start"),
            ],
        ]
    )
