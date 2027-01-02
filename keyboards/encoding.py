"""
Interactive video encoding, audio (/af), subtitle, watermark, metadata,
and advanced encoding configuration keyboards.
All callback_data payloads are compact and <= 64 bytes.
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
from services.ffmpeg import (
    AV1_CODECS,
    VIDEO_PRESETS,
    normalize_aspect_ratio,
    normalize_reframe,
    normalize_video_codec,
    resolve_standard_preset,
    resolve_svtav1_preset,
)
from services.ffprobe import MediaInfo
from utils.limits import EffectiveLimits


def _mark(label: str, active: bool) -> str:
    return f"✓ {label}" if active else label


def encoding_main_keyboard(
    job_id: str,
    settings: Dict[str, Any],
    limits: EffectiveLimits,
    is_group: bool = False,
    delivery_mode: str = "chat",
) -> InlineKeyboardMarkup:
    codec = normalize_video_codec(settings.get("video_codec", "libx264"))
    is_av1 = codec in AV1_CODECS
    fmt = settings.get("output_format", "mp4")
    crf = int(settings.get("crf", 45 if is_av1 else 23))
    rate_mode = settings.get("rate_mode", "crf")
    preset = str(settings.get("preset", "6" if codec == "libsvtav1" else "medium"))
    res = settings.get("resolution", "original")
    acodec = settings.get("audio_codec", "aac")

    rows: List[List[InlineKeyboardButton]] = []

    # Video Codec row
    codec_btns = []
    if "libx264" in limits.allowed_codecs:
        codec_btns.append(
            styled_button(
                _mark("H.264", codec == "libx264"),
                callback_data=f"enc:vc:{job_id}:libx264",
                style=choice_style(codec == "libx264"),
            )
        )
    if "libx265" in limits.allowed_codecs:
        codec_btns.append(
            styled_button(
                _mark("H.265", codec == "libx265"),
                callback_data=f"enc:vc:{job_id}:libx265",
                style=choice_style(codec == "libx265"),
            )
        )
    if "libsvtav1" in limits.allowed_codecs:
        codec_btns.append(
            styled_button(
                _mark("AV1", codec == "libsvtav1"),
                callback_data=f"enc:vc:{job_id}:libsvtav1",
                style=choice_style(codec == "libsvtav1"),
            )
        )
    if codec_btns:
        rows.append(codec_btns)

    # Output Format row
    fmt_btns = [
        styled_button(
            _mark(f.upper(), fmt == f),
            callback_data=f"enc:fmt:{job_id}:{f}",
            style=choice_style(fmt == f),
        )
        for f in ("mp4", "mkv", "avi")
        if f in limits.allowed_formats
    ]
    if fmt_btns:
        rows.append(fmt_btns)

    # Quality row
    crf_choices = (35, 45, 50) if is_av1 else (18, 23, 28)
    is_custom_crf = rate_mode == "crf" and crf not in set(crf_choices)
    custom_label = f"Custom ({crf})" if is_custom_crf else "Custom"
    rows.append(
        [
            styled_button(
                _mark(f"CRF {c}", rate_mode == "crf" and crf == c),
                callback_data=f"enc:crf:{job_id}:{c}",
                style=choice_style(rate_mode == "crf" and crf == c),
            )
            for c in crf_choices
        ]
        + [
            styled_button(
                _mark(custom_label, is_custom_crf),
                callback_data=f"enc:askcrf:{job_id}",
                style=choice_style(is_custom_crf),
            )
        ]
    )

    # Preset row
    if codec == "libsvtav1":
        svt_pre = resolve_svtav1_preset(preset)
        rows.append(
            [
                styled_button(_mark("Preset 4", svt_pre == "4"), callback_data=f"enc:pre:{job_id}:4", style=choice_style(svt_pre == "4")),
                styled_button(_mark("Preset 6", svt_pre == "6"), callback_data=f"enc:pre:{job_id}:6", style=choice_style(svt_pre == "6")),
                styled_button(_mark("Preset 8", svt_pre == "8"), callback_data=f"enc:pre:{job_id}:8", style=choice_style(svt_pre == "8")),
                styled_button("All Presets", callback_data=f"enc:premenu:{job_id}"),
            ]
        )
    else:
        std_pre = resolve_standard_preset(preset)
        rows.append(
            [
                styled_button(_mark("Fast", std_pre == "fast"), callback_data=f"enc:pre:{job_id}:fast", style=choice_style(std_pre == "fast")),
                styled_button(_mark("Medium", std_pre == "medium"), callback_data=f"enc:pre:{job_id}:medium", style=choice_style(std_pre == "medium")),
                styled_button(_mark("Slow", std_pre == "slow"), callback_data=f"enc:pre:{job_id}:slow", style=choice_style(std_pre == "slow")),
                styled_button("All Presets", callback_data=f"enc:premenu:{job_id}"),
            ]
        )

    # Resolution rows
    res_pool = ["original", "1080p", "720p", "540p", "480p", "360p"]
    res_btns = [
        styled_button(
            _mark(r.title() if r == "original" else r, res == r),
            callback_data=f"enc:res:{job_id}:{r}",
            style=choice_style(res == r),
        )
        for r in res_pool
        if r in limits.allowed_resolutions
    ]
    if res_btns:
        rows.append(res_btns[:3])
        if len(res_btns) > 3:
            rows.append(res_btns[3:6])
    if "custom" in limits.allowed_resolutions or limits.allow_custom_res:
        rows.append(
            [
                styled_button(
                    _mark(f"Custom ({settings.get('custom_resolution') or 'WxH'})", res == "custom"),
                    callback_data=f"enc:askres:{job_id}",
                    style=choice_style(res == "custom"),
                )
            ]
        )

    # Aspect ratio & Reframe row
    aspect_disp = "16:9" if normalize_aspect_ratio(settings.get("aspect_ratio")) == "16:9" else "Source"
    rf_val = normalize_reframe(settings.get("reframe"))
    reframe_disp = "Pass" if rf_val == "pass" else rf_val
    rows.append(
        [
            styled_button(f"📐 Aspect: {aspect_disp}", callback_data=f"enc:ar:{job_id}", style=choice_style(aspect_disp == "16:9")),
            styled_button(f"🎞️ Reframe: {reframe_disp}", callback_data=f"enc:rf:{job_id}", style=choice_style(rf_val != "pass")),
            styled_button("❓ Reframe Info", callback_data=f"enc:rfinfo:{job_id}"),
        ]
    )

    # Audio row
    rows.append(
        [
            styled_button(_mark("Copy", acodec == "copy"), callback_data=f"enc:ac:{job_id}:copy", style=choice_style(acodec == "copy")),
            styled_button(_mark("AAC", acodec == "aac"), callback_data=f"enc:ac:{job_id}:aac", style=choice_style(acodec == "aac")),
            styled_button(_mark("OPUS", acodec == "opus"), callback_data=f"enc:ac:{job_id}:opus", style=choice_style(acodec == "opus")),
            styled_button(_mark("MP3", acodec == "mp3"), callback_data=f"enc:ac:{job_id}:mp3", style=choice_style(acodec == "mp3")),
        ]
    )

    # Feature sub-menus
    rows.append(
        [
            styled_button(
                "🎧 Audio / Tracks" if limits.allow_af else "🎧 Audio (No /af)",
                callback_data=f"enc:af:{job_id}",
            ),
            styled_button(
                "💬 Subtitles" if limits.allow_subtitles else "🔒 Subtitles",
                callback_data=f"enc:sub:{job_id}",
            ),
        ]
    )
    rows.append(
        [
            styled_button(
                "💧 Watermark" if limits.allow_watermark else "🔒 Watermark",
                callback_data=f"enc:wm:{job_id}",
            ),
            styled_button(
                "🏷️ Metadata" if limits.allow_metadata else "🔒 Metadata",
                callback_data=f"enc:meta:{job_id}",
            ),
        ]
    )
    has_rename = bool(str(settings.get("custom_filename") or "").strip())
    has_thumb = settings.get("thumb_mode", "custom") != "auto" and bool(
        settings.get("custom_thumb_path") or settings.get("custom_thumb_file_id")
    )
    rows.append(
        [
            styled_button(_mark("📝 Rename", has_rename), callback_data=f"enc:rename:{job_id}", style=choice_style(has_rename)),
            styled_button(_mark("🖼️ Thumbnail", has_thumb), callback_data=f"enc:thumb:{job_id}", style=choice_style(has_thumb)),
        ]
    )
    rows.append(
        [
            styled_button(
                "🛠️ Advanced Settings" if limits.can_use_advanced else "🔒 Advanced Settings",
                callback_data=f"enc:adv:{job_id}",
            )
        ]
    )

    if is_group and delivery_mode == "ask":
        chosen = settings.get("delivery_choice", "group")
        rows.append(
            [
                styled_button(
                    _mark("Send in Group", chosen == "group"),
                    callback_data=f"enc:deliv:{job_id}:group",
                    style=choice_style(chosen == "group"),
                ),
                styled_button(
                    _mark("Send Privately", chosen == "private"),
                    callback_data=f"enc:deliv:{job_id}:private",
                    style=choice_style(chosen == "private"),
                ),
            ]
        )

    rows.append(
        [
            styled_button("▶️ START ENCODING", callback_data=f"enc:start:{job_id}", style=STYLE_SUCCESS),
            styled_button("❌ CANCEL", callback_data=f"enc:cancel:{job_id}", style=STYLE_DANGER),
        ]
    )
    return InlineKeyboardMarkup(rows)


def presets_keyboard(job_id: str, current_preset: str, video_codec: str = "libx264") -> InlineKeyboardMarkup:
    norm_codec = normalize_video_codec(video_codec)
    rows = []
    if norm_codec == "libsvtav1":
        svt_pre = resolve_svtav1_preset(current_preset)
        svt_choices = [
            ("2", "2 (VerySlow)"),
            ("3", "3 (Slower)"),
            ("4", "4 (Slow)"),
            ("5", "5 (Medium)"),
            ("6", "6 (Fast)"),
            ("7", "7 (Faster)"),
            ("8", "8 (VeryFast)"),
            ("9", "9 (SuperFast)"),
            ("10", "10 (UltraFast)"),
        ]
        for i in range(0, len(svt_choices), 3):
            chunk = svt_choices[i : i + 3]
            rows.append(
                [
                    styled_button(
                        _mark(label, p == svt_pre),
                        callback_data=f"enc:pre:{job_id}:{p}",
                        style=choice_style(p == svt_pre),
                    )
                    for p, label in chunk
                ]
            )
    else:
        std_pre = resolve_standard_preset(current_preset)
        for i in range(0, len(VIDEO_PRESETS), 3):
            chunk = VIDEO_PRESETS[i : i + 3]
            rows.append(
                [
                    styled_button(
                        _mark(p.title(), p == std_pre),
                        callback_data=f"enc:pre:{job_id}:{p}",
                        style=choice_style(p == std_pre),
                    )
                    for p in chunk
                ]
            )
    rows.append([styled_button("⬅️ Back", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY)])
    return InlineKeyboardMarkup(rows)


def advanced_encoding_keyboard(job_id: str, settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    bit_depth = int(settings.get("bit_depth", 8))
    rate_mode = settings.get("rate_mode", "crf")
    faststart = bool(settings.get("faststart", True))
    hw = bool(settings.get("use_hw_accel", False))
    tune = settings.get("tune") or "None"
    profile = settings.get("profile") or "Auto"
    level = settings.get("level") or "Auto"

    return InlineKeyboardMarkup(
        [
            [
                styled_button(_mark("8-bit", bit_depth == 8), callback_data=f"adv:bit:{job_id}:8", style=choice_style(bit_depth == 8)),
                styled_button(_mark("10-bit", bit_depth == 10), callback_data=f"adv:bit:{job_id}:10", style=choice_style(bit_depth == 10)),
            ],
            [
                styled_button(_mark("CRF", rate_mode == "crf"), callback_data=f"adv:rm:{job_id}:crf", style=choice_style(rate_mode == "crf")),
                styled_button(_mark("CBR", rate_mode == "cbr"), callback_data=f"adv:rm:{job_id}:cbr", style=choice_style(rate_mode == "cbr")),
                styled_button(_mark("VBR", rate_mode == "vbr"), callback_data=f"adv:rm:{job_id}:vbr", style=choice_style(rate_mode == "vbr")),
            ],
            [
                styled_button(
                    f"📶 Bitrate: {settings.get('video_bitrate', '1500k')}",
                    callback_data=f"adv:askvb:{job_id}",
                ),
                styled_button(f"🎯 Tune: {tune}", callback_data=f"adv:tune:{job_id}"),
            ],
            [
                styled_button(f"📐 Profile: {profile}", callback_data=f"adv:prof:{job_id}"),
                styled_button(f"🔢 Level: {level}", callback_data=f"adv:lvl:{job_id}"),
            ],
            [
                styled_button(
                    _mark("FastStart MP4", faststart),
                    callback_data=f"adv:fs:{job_id}",
                    style=choice_style(faststart, STYLE_SUCCESS),
                ),
                styled_button(
                    _mark("HW Accel", hw),
                    callback_data=f"adv:hw:{job_id}",
                    style=choice_style(hw, STYLE_SUCCESS),
                ),
            ],
            [
                styled_button("🎨 Pixel Format", callback_data=f"adv:askpix:{job_id}"),
                styled_button("⌨️ Custom Params", callback_data=f"adv:askprm:{job_id}"),
            ],
            [styled_button("⬅️ Back to Menu", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY)],
        ]
    )


def audio_menu_keyboard(
    job_id: str,
    settings: Dict[str, Any],
    media: MediaInfo,
) -> InlineKeyboardMarkup:
    acodec = settings.get("audio_codec", "aac")
    abr = settings.get("audio_bitrate", "128k")
    sr = int(settings.get("sample_rate", 48000))
    ch = settings.get("audio_channels", "stereo")
    vol = float(settings.get("audio_volume", 1.0))
    sync_ms = int(settings.get("audio_sync_ms", 0))

    rows: List[List[InlineKeyboardButton]] = [
        [
            styled_button(_mark("Copy", acodec == "copy"), callback_data=f"aud:c:{job_id}:copy", style=choice_style(acodec == "copy")),
            styled_button(_mark("AAC", acodec == "aac"), callback_data=f"aud:c:{job_id}:aac", style=choice_style(acodec == "aac")),
            styled_button(_mark("AC3", acodec == "ac3"), callback_data=f"aud:c:{job_id}:ac3", style=choice_style(acodec == "ac3")),
        ],
        [
            styled_button(_mark("OPUS", acodec == "opus"), callback_data=f"aud:c:{job_id}:opus", style=choice_style(acodec == "opus")),
            styled_button(_mark("MP3", acodec == "mp3"), callback_data=f"aud:c:{job_id}:mp3", style=choice_style(acodec == "mp3")),
            styled_button(_mark("FLAC", acodec == "flac"), callback_data=f"aud:c:{job_id}:flac", style=choice_style(acodec == "flac")),
        ],
        [
            styled_button(
                _mark("Remove Audio", acodec == "none"),
                callback_data=f"aud:c:{job_id}:none",
                style=STYLE_DANGER if acodec == "none" else None,
            ),
        ],
        [
            styled_button(_mark("64k", abr == "64k"), callback_data=f"aud:br:{job_id}:64k", style=choice_style(abr == "64k")),
            styled_button(_mark("128k", abr == "128k"), callback_data=f"aud:br:{job_id}:128k", style=choice_style(abr == "128k")),
            styled_button(_mark("192k", abr == "192k"), callback_data=f"aud:br:{job_id}:192k", style=choice_style(abr == "192k")),
            styled_button(_mark("320k", abr == "320k"), callback_data=f"aud:br:{job_id}:320k", style=choice_style(abr == "320k")),
        ],
        [
            styled_button(_mark("Mono", ch == "mono"), callback_data=f"aud:ch:{job_id}:mono", style=choice_style(ch == "mono")),
            styled_button(_mark("Stereo", ch == "stereo"), callback_data=f"aud:ch:{job_id}:stereo", style=choice_style(ch == "stereo")),
            styled_button(_mark("5.1", ch == "5.1"), callback_data=f"aud:ch:{job_id}:5.1", style=choice_style(ch == "5.1")),
        ],
        [
            styled_button(_mark("44.1kHz", sr == 44100), callback_data=f"aud:sr:{job_id}:44100", style=choice_style(sr == 44100)),
            styled_button(_mark("48kHz", sr == 48000), callback_data=f"aud:sr:{job_id}:48000", style=choice_style(sr == 48000)),
            styled_button(_mark("96kHz", sr == 96000), callback_data=f"aud:sr:{job_id}:96000", style=choice_style(sr == 96000)),
        ],
        [
            styled_button(f"🔊 Vol: {int(vol * 100)}%", callback_data=f"aud:askvol:{job_id}"),
            styled_button(f"⏱ Sync: {sync_ms}ms", callback_data=f"aud:asksync:{job_id}"),
        ],
    ]

    if media.audio_streams:
        rows.append([styled_button("🎛️ Rearrange / Select Audio Tracks (/af)", callback_data=f"af:open:{job_id}", style=STYLE_PRIMARY)])

    rows.append([styled_button("⬅️ Back to Menu", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY)])
    return InlineKeyboardMarkup(rows)


def audio_rearrange_keyboard(
    job_id: str,
    settings: Dict[str, Any],
    media: MediaInfo,
) -> InlineKeyboardMarkup:
    order: List[int] = list(settings.get("audio_track_order") or [])
    if not order and media.audio_streams:
        order = [s.audio_order for s in media.audio_streams]
    default_pos = int(settings.get("default_audio_track", 0))

    stream_map = {s.audio_order: s for s in media.audio_streams}
    rows: List[List[InlineKeyboardButton]] = []

    for pos, a_idx in enumerate(order):
        st = stream_map.get(a_idx)
        lang = st.language if st else "und"
        codec = st.codec if st else "?"
        star = "⭐" if pos == default_pos else ""
        label = f"{star}#{a_idx+1} {lang} ({codec})"
        rows.append(
            [
                styled_button(label[:30], callback_data=f"af:def:{job_id}:{pos}", style=choice_style(pos == default_pos)),
                styled_button("⬆️", callback_data=f"af:up:{job_id}:{pos}"),
                styled_button("⬇️", callback_data=f"af:dn:{job_id}:{pos}"),
                styled_button("🗑️", callback_data=f"af:rm:{job_id}:{pos}", style=STYLE_DANGER),
            ]
        )

    rows.append(
        [
            styled_button("🔄 Reset Tracks", callback_data=f"af:rst:{job_id}", style=STYLE_DANGER),
            styled_button("👁️ Preview Config", callback_data=f"af:prev:{job_id}"),
        ]
    )
    rows.append(
        [
            styled_button("▶️ Encode With Tracks", callback_data=f"enc:start:{job_id}", style=STYLE_SUCCESS),
            styled_button("⬅️ Back", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY),
        ]
    )
    return InlineKeyboardMarkup(rows)


def subtitle_menu_keyboard(
    job_id: str,
    settings: Dict[str, Any],
    media: MediaInfo,
) -> InlineKeyboardMarkup:
    sub_mode = settings.get("sub_mode", "copy")
    force_sub = bool(settings.get("force_subtitle", False))
    sel_sub = settings.get("selected_sub_order")
    rows: List[List[InlineKeyboardButton]] = [
        [
            styled_button(_mark("None", sub_mode == "none"), callback_data=f"sub:m:{job_id}:none", style=choice_style(sub_mode == "none")),
            styled_button(_mark("Soft Copy", sub_mode == "copy"), callback_data=f"sub:m:{job_id}:copy", style=choice_style(sub_mode == "copy")),
            styled_button(_mark("Hardcode", sub_mode == "hardcode"), callback_data=f"sub:m:{job_id}:hardcode", style=choice_style(sub_mode == "hardcode")),
        ],
        [
            styled_button(
                _mark("Force Subtitle", force_sub),
                callback_data=f"sub:force:{job_id}",
                style=choice_style(force_sub, STYLE_SUCCESS),
            ),
            styled_button(
                f"🌐 Lang: {settings.get('preferred_sub_lang', 'eng')}",
                callback_data=f"sub:asklang:{job_id}",
            ),
        ],
        [
            styled_button("📎 Upload External Sub", callback_data=f"sub:askext:{job_id}"),
            styled_button(f"🔤 Size: {settings.get('sub_font_size', 22)}", callback_data=f"sub:askfs:{job_id}"),
        ],
    ]

    for s in media.subtitle_streams[:6]:
        rows.append(
            [
                styled_button(
                    _mark(f"Track #{s.sub_order+1} [{s.language}] ({s.codec})", sel_sub == s.sub_order),
                    callback_data=f"sub:sel:{job_id}:{s.sub_order}",
                    style=choice_style(sel_sub == s.sub_order),
                ),
                styled_button("📤 Extract", callback_data=f"sub:ext:{job_id}:{s.sub_order}"),
            ]
        )

    rows.append([styled_button("⬅️ Back to Menu", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY)])
    return InlineKeyboardMarkup(rows)


def watermark_menu_keyboard(job_id: str, settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    wm = settings.get("watermark") or {}
    enabled = bool(wm.get("enabled", False))
    wm_type = wm.get("type", "text")
    moving = bool(wm.get("moving", False))
    pos = wm.get("position", "bottom_right")

    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"Status: {'🟢 ON' if enabled else '🔴 OFF'}",
                    callback_data=f"wm:tog:{job_id}",
                    style=toggle_style(enabled),
                ),
                styled_button(
                    _mark("Text", wm_type == "text"),
                    callback_data=f"wm:tp:{job_id}:text",
                    style=choice_style(wm_type == "text"),
                ),
                styled_button(
                    _mark("Image", wm_type == "image"),
                    callback_data=f"wm:tp:{job_id}:image",
                    style=choice_style(wm_type == "image"),
                ),
            ],
            [
                styled_button("✏️ Set Text", callback_data=f"wm:asktxt:{job_id}"),
                styled_button("🖼️ Upload Image", callback_data=f"wm:askimg:{job_id}"),
            ],
            [
                styled_button(f"💧 Opacity: {wm.get('opacity', 0.7)}", callback_data=f"wm:askop:{job_id}"),
                styled_button(f"🔤 Font: {wm.get('font_size', 24)}", callback_data=f"wm:askfs:{job_id}"),
            ],
            [
                styled_button(f"📏 Margin: {wm.get('margin', 20)}px", callback_data=f"wm:askmg:{job_id}"),
                styled_button(
                    _mark("Moving", moving),
                    callback_data=f"wm:mov:{job_id}",
                    style=choice_style(moving),
                ),
            ],
            [
                styled_button(_mark("TL", pos == "top_left"), callback_data=f"wm:pos:{job_id}:top_left", style=choice_style(pos == "top_left")),
                styled_button(_mark("TR", pos == "top_right"), callback_data=f"wm:pos:{job_id}:top_right", style=choice_style(pos == "top_right")),
                styled_button(_mark("CTR", pos == "center"), callback_data=f"wm:pos:{job_id}:center", style=choice_style(pos == "center")),
                styled_button(_mark("BL", pos == "bottom_left"), callback_data=f"wm:pos:{job_id}:bottom_left", style=choice_style(pos == "bottom_left")),
                styled_button(_mark("BR", pos == "bottom_right"), callback_data=f"wm:pos:{job_id}:bottom_right", style=choice_style(pos == "bottom_right")),
            ],
            [
                styled_button("⏱ Display Duration", callback_data=f"wm:askdur:{job_id}"),
                styled_button("⬅️ Back", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY),
            ],
        ]
    )


def metadata_menu_keyboard(job_id: str, settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    strip = bool(settings.get("remove_metadata", False))
    return InlineKeyboardMarkup(
        [
            [
                styled_button(
                    f"🧹 Remove Existing Metadata: {'ON' if strip else 'OFF'}",
                    callback_data=f"meta:strip:{job_id}",
                    style=toggle_style(strip, STYLE_SUCCESS, None),
                )
            ],
            [
                styled_button("📝 Title", callback_data=f"meta:ask:{job_id}:title"),
                styled_button("👤 Artist", callback_data=f"meta:ask:{job_id}:artist"),
            ],
            [
                styled_button("💿 Album", callback_data=f"meta:ask:{job_id}:album"),
                styled_button("💬 Comment", callback_data=f"meta:ask:{job_id}:comment"),
            ],
            [
                styled_button("📄 Description", callback_data=f"meta:ask:{job_id}:description"),
                styled_button("©️ Copyright", callback_data=f"meta:ask:{job_id}:copyright"),
            ],
            [
                styled_button("⚙️ Encoder", callback_data=f"meta:ask:{job_id}:encoder"),
                styled_button("📅 Creation Date", callback_data=f"meta:ask:{job_id}:creation_time"),
            ],
            [styled_button("⬅️ Back to Menu", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY)],
        ]
    )


def thumbnail_menu_keyboard(job_id: str, settings: Dict[str, Any]) -> InlineKeyboardMarkup:
    mode = settings.get("thumb_mode", "custom")
    return InlineKeyboardMarkup(
        [
            [
                styled_button(_mark("🖼️ Custom", mode != "auto"), callback_data=f"thb:mode:{job_id}:custom", style=choice_style(mode != "auto")),
                styled_button(_mark("🎞️ Auto Frame", mode == "auto"), callback_data=f"thb:mode:{job_id}:auto", style=choice_style(mode == "auto")),
            ],
            [
                styled_button("📸 Upload Thumbnail", callback_data=f"thb:ask:{job_id}", style=STYLE_PRIMARY),
                styled_button("🗑️ Clear Custom", callback_data=f"thb:clear:{job_id}", style=STYLE_DANGER),
            ],
            [styled_button("⬅️ Back to Menu", callback_data=f"enc:back:{job_id}", style=STYLE_PRIMARY)],
        ]
    )
