"""
FFmpeg command construction, hardware acceleration detection, output size estimation,
subtitle extraction, and thumbnail generation.
Never uses shell=True; all arguments are passed as a list to create_subprocess_exec.
"""

from __future__ import annotations

import asyncio
import copy
import os
import shutil
from typing import Any, Dict, List, Optional, Tuple

from services.cleanup import get_memory_profile
from services.ffprobe import MediaInfo
from utils.logger import logger
from utils.validators import (
    SUPPORTED_VIDEO_EXTS,
    sanitize_filename,
    validate_custom_ffmpeg_params,
    validate_custom_resolution,
)


REFRAME_OPTIONS = ("pass", "4", "8", "16")
ASPECT_OPTIONS = ("source", "16:9")

REFRAME_ALERT_TEXT = (
    "Reframe = reference frames: how many frames the encoder uses to build each frame.\n\n"
    "• Pass: uses preset default (best).\n"
    "• 4/8/16: slightly smaller size, slower & may not play on some devices."
)


def normalize_reframe(value: Any) -> str:
    raw = str(value if value is not None else "pass").strip().lower()
    return raw if raw in {"4", "8", "16"} else "pass"


def normalize_aspect_ratio(value: Any) -> str:
    raw = str(value if value is not None else "source").strip().lower()
    return "16:9" if raw == "16:9" else "source"


def resolve_output_filename(
    custom_filename: str | None,
    fallback_name: str,
    out_fmt: str,
    append_encoded_default: bool = True,
    input_path: str | None = None,
) -> str:
    """
    Computes a sanitized output filename ending in `.<out_fmt>`, preserving dots in
    release/episode titles while stripping trailing video container extensions.
    Also guards against colliding with `input_path`.
    """
    ext = (out_fmt or "mp4").strip().lstrip(".").lower() or "mp4"

    raw_custom = str(custom_filename or "").strip()
    if raw_custom and raw_custom.lower() not in {"clear", "reset", "auto", "default"}:
        clean_custom = sanitize_filename(raw_custom, "video")
        c_stem, c_ext = os.path.splitext(clean_custom)
        stem = c_stem if (c_ext.lower() in SUPPORTED_VIDEO_EXTS or c_ext.lower() == f".{ext}") else clean_custom
        stem = stem[:120].strip(" .") or "video"
        candidate = f"{stem}.{ext}"
    else:
        clean_fb = sanitize_filename(fallback_name, "video")
        fb_stem = os.path.splitext(clean_fb)[0][:120].strip(" .") or "video"
        suffix = "_encoded" if append_encoded_default else ""
        candidate = f"{fb_stem}{suffix}.{ext}"

    if input_path and os.path.basename(input_path).lower() == candidate.lower():
        base_stem = os.path.splitext(candidate)[0]
        candidate = f"{base_stem}_encoded.{ext}"
    return candidate


VIDEO_PRESETS = [
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
]

RESOLUTION_HEIGHTS: Dict[str, int] = {
    "1080p": 1080,
    "720p": 720,
    "540p": 540,
    "480p": 480,
    "360p": 360,
}

AUDIO_CODEC_MAP: Dict[str, str] = {
    "copy": "copy",
    "aac": "aac",
    "ac3": "ac3",
    "opus": "libopus",
    "mp3": "libmp3lame",
    "flac": "flac",
    "none": "none",
}

CHANNEL_COUNT_MAP: Dict[str, int] = {
    "mono": 1,
    "stereo": 2,
    "5.1": 6,
}

HW_ENCODER_CANDIDATES = {
    "libx264": ["h264_nvenc", "h264_qsv", "h264_vaapi"],
    "libx265": ["hevc_nvenc", "hevc_qsv", "hevc_vaapi"],
    "libsvtav1": ["av1_nvenc", "av1_qsv", "av1_vaapi"],
}

AV1_CODECS = {"libsvtav1", "libaom-av1", "librav1e"}
DEFAULT_AV1_CRF = 45
DEFAULT_AV1_PRESET = "6"

AV1_SVT_PRESET_MAP: Dict[str, str] = {
    "ultrafast": "8",
    "superfast": "8",
    "veryfast": "7",
    "faster": "7",
    "fast": "6",
    "medium": "5",
    "slow": "4",
    "slower": "3",
    "veryslow": "2",
}

SVT_TO_STANDARD_PRESET_MAP: Dict[str, str] = {
    "13": "ultrafast",
    "12": "ultrafast",
    "11": "ultrafast",
    "10": "ultrafast",
    "9": "superfast",
    "8": "veryfast",
    "7": "faster",
    "6": "fast",
    "5": "medium",
    "4": "slow",
    "3": "slower",
    "2": "veryslow",
    "1": "veryslow",
    "0": "veryslow",
}


def resolve_svtav1_preset(preset: Any, default: str = DEFAULT_AV1_PRESET) -> str:
    """Resolves either numeric (0-13) or named preset strings into an SVT-AV1 preset number."""
    raw = str(preset if preset is not None else "").strip().lower()
    if raw.isdigit() and 0 <= int(raw) <= 13:
        return str(int(raw))
    return AV1_SVT_PRESET_MAP.get(raw, default)


def resolve_standard_preset(preset: Any, default: str = "medium") -> str:
    """Resolves named or numeric presets into a valid libx264/libx265 preset name."""
    raw = str(preset if preset is not None else "").strip().lower()
    if raw in VIDEO_PRESETS:
        return raw
    if raw in SVT_TO_STANDARD_PRESET_MAP:
        return SVT_TO_STANDARD_PRESET_MAP[raw]
    return default

CODEC_ALIASES: Dict[str, str] = {
    "av1": "libsvtav1",
    "svtav1": "libsvtav1",
    "libsvtav1": "libsvtav1",
    "libaom-av1": "libaom-av1",
    "aom": "libaom-av1",
    "librav1e": "librav1e",
    "rav1e": "librav1e",
    "h264": "libx264",
    "x264": "libx264",
    "libx264": "libx264",
    "h265": "libx265",
    "hevc": "libx265",
    "x265": "libx265",
    "libx265": "libx265",
}


def normalize_video_codec(codec: str | None) -> str:
    raw = str(codec or "libx264").strip().lower()
    return CODEC_ALIASES.get(raw, "libx264")

AV1_AOM_CPU_USED_MAP: Dict[str, str] = {
    "ultrafast": "8",
    "superfast": "7",
    "veryfast": "6",
    "faster": "5",
    "fast": "5",
    "medium": "4",
    "slow": "3",
    "slower": "2",
    "veryslow": "1",
}

_DETECTED_HW_ENCODERS: Optional[Dict[str, str]] = None
_DETECTED_AV1_SW_ENCODER: Optional[str] = None


def is_ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


async def _probe_hw_encoder_usable(hw_encoder: str) -> bool:
    """Runs a tiny 1-frame null encode to ensure the GPU/driver actually supports `hw_encoder`."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=256x256:d=0.1",
            "-frames:v",
            "1",
            "-c:v",
            hw_encoder,
            "-f",
            "null",
            "-",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
        return proc.returncode == 0
    except Exception:
        return False


async def detect_hardware_encoders(force_refresh: bool = False) -> Dict[str, str]:
    """
    Probes `ffmpeg -hide_banner -encoders` and tests candidates with a 1-frame null encode
    so only hardware encoders backed by working GPU drivers are reported/used.
    """
    global _DETECTED_HW_ENCODERS
    if _DETECTED_HW_ENCODERS is not None and not force_refresh:
        return dict(_DETECTED_HW_ENCODERS)

    detected: Dict[str, str] = {}
    if not is_ffmpeg_available():
        _DETECTED_HW_ENCODERS = detected
        return detected

    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-encoders",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        output = stdout.decode("utf-8", errors="ignore")
        for sw_codec, candidates in HW_ENCODER_CANDIDATES.items():
            for hw in candidates:
                if f" {hw} " in output or f"\n {hw}" in output:
                    if await _probe_hw_encoder_usable(hw):
                        detected[sw_codec] = hw
                        break
    except Exception as exc:
        logger.debug("HW encoder detection failed: %s", exc)

    _DETECTED_HW_ENCODERS = detected
    return dict(detected)


async def detect_av1_sw_encoder(force_refresh: bool = False) -> str:
    """Detects the best available software AV1 encoder (libsvtav1 -> libaom-av1 -> librav1e)."""
    global _DETECTED_AV1_SW_ENCODER
    if _DETECTED_AV1_SW_ENCODER is not None and not force_refresh:
        return _DETECTED_AV1_SW_ENCODER

    chosen = "libsvtav1"
    if is_ffmpeg_available():
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-hide_banner",
                "-encoders",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
            output = stdout.decode("utf-8", errors="ignore")
            for cand in ("libsvtav1", "libaom-av1", "librav1e"):
                if f" {cand} " in output or f"\n {cand}" in output:
                    chosen = cand
                    break
        except Exception as exc:
            logger.debug("AV1 encoder detection failed: %s", exc)

    _DETECTED_AV1_SW_ENCODER = chosen
    return chosen


def default_encoding_settings(user_settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    us = user_settings or {}
    wm = copy.deepcopy(us.get("watermark_pref") or {})
    v_codec = normalize_video_codec(us.get("default_codec", "libx264"))
    is_av1 = v_codec in AV1_CODECS
    default_crf = int(us.get("default_crf", DEFAULT_AV1_CRF if is_av1 else 23))
    default_preset = str(
        us.get("default_preset") or (DEFAULT_AV1_PRESET if v_codec == "libsvtav1" else "medium")
    )
    return {
        "video_codec": us.get("default_codec", "libx264"),
        "output_format": us.get("default_format", "mp4"),
        "rate_mode": "crf",  # crf | cbr | vbr
        "crf": default_crf,
        "video_bitrate": "1500k",
        "preset": default_preset,
        "bit_depth": 8,  # 8 | 10
        "pix_fmt": "",  # auto based on bit_depth unless overridden
        "resolution": us.get("default_resolution", "original"),
        "custom_resolution": "",
        "aspect_ratio": normalize_aspect_ratio(us.get("aspect_ratio")),
        "reframe": normalize_reframe(us.get("reframe")),
        "tune": "",
        "profile": "",
        "level": "",
        "faststart": True,
        "use_hw_accel": False,
        "custom_params": "",
        "custom_filename": "",
        # Thumbnail
        "thumb_mode": "custom" if us.get("custom_thumb_file_id") else "auto",  # auto | custom
        "custom_thumb_path": "",
        "custom_thumb_file_id": str(us.get("custom_thumb_file_id") or ""),
        # Audio
        "audio_codec": us.get("default_audio_codec", "aac"),
        "audio_bitrate": us.get("audio_bitrate", "128k"),
        "sample_rate": int(us.get("sample_rate", 48000)),
        "audio_channels": us.get("audio_channels", "stereo"),
        "audio_volume": 1.0,  # multiplier (e.g. 1.0 = 100%)
        "audio_sync_ms": 0,   # +/- ms offset
        "audio_track_order": [],  # list of audio_order ints; empty = keep all in order
        "default_audio_track": 0,  # relative index within audio_track_order
        # Subtitles
        "sub_mode": "copy" if not us.get("force_subtitle") else "hardcode",  # none | copy | hardcode
        "selected_sub_order": None,  # None = auto / force-sub match
        "external_sub_path": "",
        "force_subtitle": bool(us.get("force_subtitle", False)),
        "preferred_sub_lang": us.get("preferred_sub_lang", "eng"),
        "sub_font_size": 22,
        "sub_color": "&H00FFFFFF",
        # Watermark
        "watermark": {
            "enabled": bool(wm.get("enabled", False)),
            "type": wm.get("type", "text"),
            "text": wm.get("text", ""),
            "image_path": wm.get("image_path", ""),
            "opacity": float(wm.get("opacity", 0.7)),
            "font_size": int(wm.get("font_size", 24)),
            "position": wm.get("position", "bottom_right"),
            "margin": int(wm.get("margin", 20)),
            "moving": bool(wm.get("moving", False)),
            "start_sec": float(wm.get("start_sec", 0)),
            "end_sec": float(wm.get("end_sec", 0)),
        },
        # Metadata
        "remove_metadata": bool(us.get("remove_metadata", False)),
        "metadata": {
            "title": "",
            "artist": "",
            "album": "",
            "comment": "",
            "description": "",
            "copyright": "",
            "encoder": "",
            "creation_time": "",
        },
    }


def estimate_output_size_bytes(media: MediaInfo, settings: Dict[str, Any]) -> int:
    """
    Produces a realistic estimated output size in bytes based on bitrate/CRF/resolution/codec.
    """
    if media.duration <= 0 or media.file_size <= 0:
        return 0

    rate_mode = settings.get("rate_mode", "crf")
    audio_codec = settings.get("audio_codec", "aac")

    # Audio bitrate estimate in bps
    if audio_codec == "none":
        audio_bps = 0
    elif audio_codec == "copy" and media.audio_streams:
        audio_bps = sum(s.bitrate or 128_000 for s in media.audio_streams)
    else:
        br_str = str(settings.get("audio_bitrate", "128k")).lower().rstrip("k")
        try:
            audio_bps = int(float(br_str) * 1000)
        except ValueError:
            audio_bps = 128_000

    if rate_mode in {"cbr", "vbr"}:
        v_str = str(settings.get("video_bitrate", "1500k")).lower().rstrip("k")
        try:
            video_bps = int(float(v_str) * 1000)
        except ValueError:
            video_bps = 1_500_000
        return int(((video_bps + audio_bps) / 8.0) * media.duration)

    # CRF-based heuristic relative to source bitrate and resolution scaling
    crf = int(settings.get("crf", 23))
    codec = settings.get("video_codec", "libx264")
    base_video_bps = max(media.bitrate - audio_bps, 300_000) if media.bitrate > 0 else 1_500_000

    # Resolution factor
    res = settings.get("resolution", "original")
    res_factor = 1.0
    if res in RESOLUTION_HEIGHTS and media.height > 0:
        target_h = min(RESOLUTION_HEIGHTS[res], media.height)
        res_factor = (target_h / media.height) ** 1.6
    elif res == "custom" and media.width and media.height:
        parsed = validate_custom_resolution(settings.get("custom_resolution", ""))
        if parsed:
            tw, th = parsed
            if th < media.height:
                res_factor = (th / media.height) ** 1.6

    # CRF factor (~23 baseline -> ~0.65x of raw/high-bitrate source; +/- 12% per CRF step)
    crf_factor = 0.65 * (0.89 ** (crf - 23))
    codec_norm = normalize_video_codec(codec)
    codec_factor = {"libx265": 0.72, "libsvtav1": 0.56, "libaom-av1": 0.56, "librav1e": 0.58}.get(codec_norm, 1.0)
    est_video_bps = max(120_000, base_video_bps * res_factor * crf_factor * codec_factor)
    return int(((est_video_bps + audio_bps) / 8.0) * media.duration)


def _escape_ffmpeg_filter_value(val: str) -> str:
    """Escapes text/paths for FFmpeg filter arguments (drawtext, subtitles)."""
    return (
        val.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace(",", "\\,")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def _build_scale_filter(media: MediaInfo, settings: Dict[str, Any]) -> Optional[str]:
    res = settings.get("resolution", "original")
    has_odd_dims = (media.width > 0 and media.width % 2 != 0) or (
        media.height > 0 and media.height % 2 != 0
    )
    if res == "original":
        return "pad=ceil(iw/2)*2:ceil(ih/2)*2" if has_odd_dims else None
    if res == "custom":
        parsed = validate_custom_resolution(settings.get("custom_resolution", ""))
        if not parsed:
            return "pad=ceil(iw/2)*2:ceil(ih/2)*2" if has_odd_dims else None
        tw, th = parsed
        # Avoid upscaling while preserving aspect ratio and even dimensions
        return (
            f"scale=w='min({tw},iw)':h='min({th},ih)':"
            "force_original_aspect_ratio=decrease,"
            "pad=ceil(iw/2)*2:ceil(ih/2)*2"
        )
    if res in RESOLUTION_HEIGHTS:
        target_h = RESOLUTION_HEIGHTS[res]
        if media.height and media.height <= target_h:
            # Never upscale, but keep even dimensions for SVT-AV1 / x264 / x265
            return "pad=ceil(iw/2)*2:ceil(ih/2)*2" if has_odd_dims else None
        if media.height and media.height > target_h:
            return f"scale=-2:'min({target_h},ih)'"
        return f"scale=-2:'trunc(min({target_h},ih)/2)*2'"
    return "pad=ceil(iw/2)*2:ceil(ih/2)*2" if has_odd_dims else None


def _build_position_expr(position: str, margin: int, moving: bool) -> Tuple[str, str]:
    m = max(0, int(margin))
    if moving:
        # Smooth bouncing motion across the frame
        x_expr = f"abs(mod(t*80\\,2*(W-w-{2*m}))-(W-w-{2*m}))+{m}"
        y_expr = f"abs(mod(t*50\\,2*(H-h-{2*m}))-(H-h-{2*m}))+{m}"
        return x_expr, y_expr
    positions = {
        "top_left": (str(m), str(m)),
        "top_right": (f"W-w-{m}", str(m)),
        "bottom_left": (str(m), f"H-h-{m}"),
        "bottom_right": (f"W-w-{m}", f"H-h-{m}"),
        "center": ("(W-w)/2", "(H-h)/2"),
    }
    return positions.get(position, (f"W-w-{m}", f"H-h-{m}"))


def _build_enable_expr(start_sec: float, end_sec: float) -> str:
    if start_sec > 0 and end_sec > start_sec:
        return f":enable='between(t,{start_sec:.2f},{end_sec:.2f})'"
    if start_sec > 0:
        return f":enable='gte(t,{start_sec:.2f})'"
    if end_sec > 0:
        return f":enable='lte(t,{end_sec:.2f})'"
    return ""


def resolve_selected_subtitle(media: MediaInfo, settings: Dict[str, Any]) -> Optional[int]:
    """Returns the relative subtitle order (0:s:<idx>) based on explicit selection or force-subtitle language."""
    if not media.subtitle_streams:
        return None
    explicit = settings.get("selected_sub_order")
    if explicit is not None:
        for s in media.subtitle_streams:
            if s.sub_order == int(explicit):
                return s.sub_order
    if settings.get("force_subtitle"):
        pref_lang = str(settings.get("preferred_sub_lang", "eng")).lower().strip()
        for s in media.subtitle_streams:
            if pref_lang and pref_lang in s.language.lower():
                return s.sub_order
        for s in media.subtitle_streams:
            if s.is_forced or s.is_default:
                return s.sub_order
        return media.subtitle_streams[0].sub_order
    return None


def _append_low_memory_flags(
    cmd: List[str],
    v_codec: str,
    extra_tokens: List[str] | None = None,
    apply_codec_mem_params: bool = True,
) -> None:
    """
    Caps FFmpeg thread pools, filter threads, and encoder lookahead buffers on low-RAM
    containers (e.g. Heroku 512MB/1024MB dynos) to prevent R14/R15 memory crashes.
    """
    mem = get_memory_profile()
    tokens = set(extra_tokens or [])

    if mem.recommended_threads > 0 and "-threads" not in tokens and "-threads" not in cmd:
        cmd.extend(["-threads", str(mem.recommended_threads)])
    if mem.is_low_memory and "-filter_threads" not in tokens and "-filter_threads" not in cmd:
        cmd.extend(["-filter_threads", "1", "-filter_complex_threads", "1"])

    if not apply_codec_mem_params or not mem.is_low_memory:
        return

    if v_codec == "libsvtav1" and "-svtav1-params" not in tokens:
        lp = 1 if mem.is_strict_low_memory else 2
        la = 4 if mem.is_strict_low_memory else 8
        cmd.extend(["-svtav1-params", f"lp={lp}:lookahead={la}"])
    elif v_codec == "libx265" and "-x265-params" not in tokens:
        if mem.is_strict_low_memory:
            cmd.extend(["-x265-params", "pools=1:frame-threads=1:rc-lookahead=10"])
        else:
            cmd.extend(["-x265-params", "pools=2:frame-threads=2:rc-lookahead=15"])
    elif v_codec == "libx264" and "-rc-lookahead" not in tokens:
        cmd.extend(["-rc-lookahead", "15"])


def build_ffmpeg_command(
    input_path: str,
    output_path: str,
    media: MediaInfo,
    settings: Dict[str, Any],
    hw_encoder: Optional[str] = None,
    apply_codec_mem_params: bool = True,
) -> List[str]:
    """
    Constructs a full, validated FFmpeg command argument list.
    """
    cmd: List[str] = ["ffmpeg", "-y", "-hide_banner", "-i", input_path]

    ext_sub_path = str(settings.get("external_sub_path") or "").strip()
    has_ext_sub = bool(ext_sub_path and os.path.exists(ext_sub_path))

    wm = settings.get("watermark") or {}
    wm_enabled = bool(wm.get("enabled"))
    wm_type = wm.get("type", "text")
    wm_img_path = str(wm.get("image_path") or "").strip()
    has_wm_image = wm_enabled and wm_type == "image" and bool(wm_img_path and os.path.exists(wm_img_path))

    # Optional additional inputs
    audio_sync_ms = int(settings.get("audio_sync_ms") or 0)
    # Track extra input indices
    next_input_idx = 1
    wm_input_idx: Optional[int] = None
    ext_sub_input_idx: Optional[int] = None

    if has_wm_image:
        cmd.extend(["-i", wm_img_path])
        wm_input_idx = next_input_idx
        next_input_idx += 1

    if has_ext_sub and settings.get("sub_mode") != "hardcode":
        cmd.extend(["-i", ext_sub_path])
        ext_sub_input_idx = next_input_idx
        next_input_idx += 1

    # Video filter chain
    vf_parts: List[str] = []
    scale_filter = _build_scale_filter(media, settings)
    if scale_filter:
        vf_parts.append(scale_filter)

    # Subtitle hardcoding
    sub_mode = settings.get("sub_mode", "copy")
    if sub_mode == "hardcode":
        sub_font = int(settings.get("sub_font_size", 22))
        sub_color = str(settings.get("sub_color", "&H00FFFFFF"))
        style_str = f"FontSize={sub_font},PrimaryColour={sub_color}"
        if has_ext_sub:
            esc_sub = _escape_ffmpeg_filter_value(ext_sub_path)
            if ext_sub_path.lower().endswith((".ass", ".ssa")):
                vf_parts.append(f"ass='{esc_sub}'")
            else:
                vf_parts.append(f"subtitles='{esc_sub}':force_style='{style_str}'")
        else:
            sel_sub = resolve_selected_subtitle(media, settings)
            if (
                sel_sub is not None
                and 0 <= sel_sub < len(media.subtitle_streams)
                and media.subtitle_streams[sel_sub].is_text_based
            ):
                esc_in = _escape_ffmpeg_filter_value(input_path)
                vf_parts.append(
                    f"subtitles='{esc_in}':si={sel_sub}:force_style='{style_str}'"
                )

    # Text watermark
    if wm_enabled and wm_type == "text" and str(wm.get("text") or "").strip():
        text_esc = _escape_ffmpeg_filter_value(str(wm["text"]).strip())
        font_size = max(10, min(120, int(wm.get("font_size", 24))))
        opacity = max(0.05, min(1.0, float(wm.get("opacity", 0.7))))
        margin = int(wm.get("margin", 20))
        moving = bool(wm.get("moving", False))
        x_expr, y_expr = _build_position_expr(wm.get("position", "bottom_right"), margin, moving)
        enable_expr = _build_enable_expr(float(wm.get("start_sec", 0)), float(wm.get("end_sec", 0)))
        fontfile_opt = ""
        if os.name == "nt":
            win_font = "C:\\Windows\\Fonts\\arial.ttf"
            if os.path.exists(win_font):
                fontfile_opt = f"fontfile='{_escape_ffmpeg_filter_value(win_font)}':"
        vf_parts.append(
            f"drawtext={fontfile_opt}text='{text_esc}':expansion=none:fontsize={font_size}:"
            f"fontcolor=white@{opacity:.2f}:shadowcolor=black@{opacity * 0.7:.2f}:"
            f"shadowx=2:shadowy=2:x={x_expr}:y={y_expr}{enable_expr}"
        )

    use_filter_complex = has_wm_image and wm_input_idx is not None
    if use_filter_complex:
        # Build filter_complex combining vf_parts + image watermark overlay
        opacity = max(0.05, min(1.0, float(wm.get("opacity", 0.7))))
        margin = int(wm.get("margin", 20))
        moving = bool(wm.get("moving", False))
        x_expr, y_expr = _build_position_expr(wm.get("position", "bottom_right"), margin, moving)
        enable_expr = _build_enable_expr(float(wm.get("start_sec", 0)), float(wm.get("end_sec", 0)))

        fc_steps: List[str] = []
        base_label = "[0:v]"
        if vf_parts:
            fc_steps.append(f"[0:v]{','.join(vf_parts)}[vbase]")
            base_label = "[vbase]"
        fc_steps.append(f"[{wm_input_idx}:v]format=rgba,colorchannelmixer=aa={opacity:.2f}[wm]")
        fc_steps.append(f"{base_label}[wm]overlay=x={x_expr}:y={y_expr}{enable_expr}[vout]")
        cmd.extend(["-filter_complex", ";".join(fc_steps), "-map", "[vout]"])
    else:
        cmd.extend(["-map", "0:v:0"])
        if vf_parts:
            cmd.extend(["-vf", ",".join(vf_parts)])

    # Audio stream mapping (/af rearrangement & removal)
    out_fmt = str(settings.get("output_format", "mp4")).lower()
    audio_codec_key = settings.get("audio_codec", "aac")
    audio_ffmpeg_codec = AUDIO_CODEC_MAP.get(audio_codec_key, "aac")

    selected_audio_orders: List[int] = list(settings.get("audio_track_order") or [])
    if not selected_audio_orders and media.audio_streams:
        selected_audio_orders = [s.audio_order for s in media.audio_streams]

    # Auto-resolve container/audio codec incompatibilities so muxers never crash
    if out_fmt == "avi" and audio_ffmpeg_codec in {"libopus", "flac"}:
        audio_ffmpeg_codec = "libmp3lame"
    elif audio_ffmpeg_codec == "copy" and media.audio_streams and selected_audio_orders:
        selected_codecs = {
            s.codec.lower()
            for s in media.audio_streams
            if s.audio_order in selected_audio_orders
        }
        if out_fmt == "avi" and (selected_codecs & {"opus", "flac", "vorbis", "dts", "truehd", "mlp"}):
            audio_ffmpeg_codec = "libmp3lame"
        elif out_fmt == "mp4" and any(
            c in {"vorbis", "dts", "truehd", "mlp"} or c.startswith("pcm_")
            for c in selected_codecs
        ):
            audio_ffmpeg_codec = "aac"

    if audio_ffmpeg_codec == "none" or not selected_audio_orders:
        cmd.append("-an")
    else:
        for order_idx in selected_audio_orders:
            cmd.extend(["-map", f"0:a:{order_idx}?"])

        cmd.extend(["-c:a", audio_ffmpeg_codec])

        if audio_ffmpeg_codec != "copy":
            if audio_ffmpeg_codec != "flac":
                cmd.extend(["-b:a", str(settings.get("audio_bitrate", "128k"))])
            sr = int(settings.get("sample_rate", 48000))
            if sr > 0:
                cmd.extend(["-ar", str(sr)])
            ch_key = str(settings.get("audio_channels", "stereo"))
            if ch_key in CHANNEL_COUNT_MAP:
                cmd.extend(["-ac", str(CHANNEL_COUNT_MAP[ch_key])])

            af_filters: List[str] = []
            vol = float(settings.get("audio_volume", 1.0))
            if abs(vol - 1.0) > 0.01:
                vol = max(0.1, min(5.0, vol))
                af_filters.append(f"volume={vol:.2f}")
            if audio_sync_ms > 0:
                af_filters.append(f"adelay={audio_sync_ms}:all=1")
            elif audio_sync_ms < 0:
                trim_sec = abs(audio_sync_ms) / 1000.0
                af_filters.append(f"atrim=start={trim_sec:.3f},asetpts=PTS-STARTPTS")
            if af_filters:
                cmd.extend(["-af", ",".join(af_filters)])

        # Default audio track disposition
        default_idx = int(settings.get("default_audio_track", 0))
        for out_a_idx in range(len(selected_audio_orders)):
            disp = "default" if out_a_idx == default_idx else "0"
            cmd.extend([f"-disposition:a:{out_a_idx}", disp])

    # Soft subtitle mapping
    if out_fmt == "mp4" and audio_ffmpeg_codec == "flac":
        cmd.extend(["-strict", "-2"])
    if sub_mode == "copy" and out_fmt != "avi":
        if has_ext_sub and ext_sub_input_idx is not None:
            cmd.extend(["-map", f"{ext_sub_input_idx}:s:0?"])
            cmd.extend(["-c:s", "mov_text" if out_fmt == "mp4" else "copy"])
            cmd.extend(["-disposition:s:0", "default+forced" if settings.get("force_subtitle") else "default"])
        elif media.subtitle_streams:
            sel_sub = resolve_selected_subtitle(media, settings)
            if sel_sub is not None and 0 <= sel_sub < len(media.subtitle_streams):
                st_sub = media.subtitle_streams[sel_sub]
                if out_fmt == "mp4" and not st_sub.is_text_based:
                    # MP4 mov_text cannot encode bitmap subtitles (PGS/VobSub)
                    cmd.append("-sn")
                else:
                    cmd.extend(["-map", f"0:s:{sel_sub}?"])
                    if out_fmt == "mp4":
                        sub_codec = "mov_text"
                    elif out_fmt == "mkv" and st_sub.codec.lower() == "mov_text":
                        sub_codec = "srt"
                    else:
                        sub_codec = "copy"
                    cmd.extend(["-c:s", sub_codec])
                    if settings.get("force_subtitle"):
                        cmd.extend(["-disposition:s:0", "default+forced"])
            else:
                text_subs = [s for s in media.subtitle_streams if s.is_text_based]
                if out_fmt == "mp4":
                    if text_subs:
                        for s in text_subs:
                            cmd.extend(["-map", f"0:s:{s.sub_order}?"])
                        cmd.extend(["-c:s", "mov_text"])
                    else:
                        cmd.append("-sn")
                else:
                    cmd.extend(["-map", "0:s?"])
                    has_mov_text = any(s.codec.lower() == "mov_text" for s in media.subtitle_streams)
                    cmd.extend(["-c:s", "srt" if (out_fmt == "mkv" and has_mov_text) else "copy"])
        else:
            cmd.append("-sn")
    else:
        cmd.append("-sn")

    # Video codec & quality options
    sw_codec = normalize_video_codec(settings.get("video_codec", "libx264"))
    v_codec = hw_encoder if hw_encoder else sw_codec
    cmd.extend(["-c:v", v_codec])

    bit_depth = int(settings.get("bit_depth", 8))
    pix_fmt = str(settings.get("pix_fmt") or "").strip()
    if not pix_fmt:
        pix_fmt = "yuv420p10le" if (bit_depth == 10 and not hw_encoder) else "yuv420p"
    cmd.extend(["-pix_fmt", pix_fmt])

    rate_mode = settings.get("rate_mode", "crf")
    crf = max(0, min(63 if v_codec in AV1_CODECS else 51, int(settings.get("crf", DEFAULT_AV1_CRF if v_codec in AV1_CODECS else 23))))
    raw_preset = str(settings.get("preset", DEFAULT_AV1_PRESET if v_codec == "libsvtav1" else "medium"))
    preset = resolve_standard_preset(raw_preset)

    if hw_encoder:
        if "nvenc" in hw_encoder:
            cmd.extend(["-preset", "p4"])
            if rate_mode == "crf":
                cmd.extend(["-cq", str(crf)])
            else:
                cmd.extend(["-b:v", str(settings.get("video_bitrate", "1500k"))])
        else:
            cmd.extend(["-b:v", str(settings.get("video_bitrate", "2000k"))])
    elif v_codec == "libsvtav1":
        svt_preset = resolve_svtav1_preset(raw_preset, default=DEFAULT_AV1_PRESET)
        cmd.extend(["-preset", svt_preset])
        if rate_mode == "crf":
            cmd.extend(["-crf", str(crf)])
        else:
            # SVT-AV1 random-access mode does not support -maxrate/-bufsize with -b:v (CBR); use VBR target bitrate
            cmd.extend(["-b:v", str(settings.get("video_bitrate", "1500k"))])
    elif v_codec == "libaom-av1":
        cmd.extend(["-cpu-used", AV1_AOM_CPU_USED_MAP.get(preset, "4"), "-row-mt", "1"])
        if rate_mode == "crf":
            cmd.extend(["-crf", str(crf), "-b:v", "0"])
        elif rate_mode == "cbr":
            vb = str(settings.get("video_bitrate", "1500k"))
            cmd.extend(["-b:v", vb, "-minrate", vb, "-maxrate", vb])
        else:
            cmd.extend(["-b:v", str(settings.get("video_bitrate", "1500k"))])
    elif v_codec == "librav1e":
        cmd.extend(["-speed", AV1_AOM_CPU_USED_MAP.get(preset, "4")])
        if rate_mode == "crf":
            cmd.extend(["-qp", str(min(255, crf * 4))])
        else:
            cmd.extend(["-b:v", str(settings.get("video_bitrate", "1500k"))])
    else:
        cmd.extend(["-preset", preset])
        if rate_mode == "crf":
            cmd.extend(["-crf", str(crf)])
        elif rate_mode == "cbr":
            vb = str(settings.get("video_bitrate", "1500k"))
            cmd.extend(["-b:v", vb, "-minrate", vb, "-maxrate", vb, "-bufsize", "3000k"])
        else:
            cmd.extend(["-b:v", str(settings.get("video_bitrate", "1500k"))])

    # Tune, profile, level (H.264 / H.265 software encoders)
    if not hw_encoder and v_codec in {"libx264", "libx265"}:
        tune = str(settings.get("tune") or "").strip()
        if tune:
            cmd.extend(["-tune", tune])
        profile = str(settings.get("profile") or "").strip()
        if v_codec == "libx264" and "10" in pix_fmt and profile in {"baseline", "main", "high"}:
            profile = "high10"
        elif v_codec == "libx265" and "10" in pix_fmt and profile == "main":
            profile = "main10"
        if profile:
            cmd.extend(["-profile:v", profile])
        level = str(settings.get("level") or "").strip()
        if level:
            cmd.extend(["-level", level])

    # Safe custom parameters
    raw_custom = str(settings.get("custom_params") or "").strip()
    extra_tokens: List[str] = []
    if raw_custom:
        ok, extra_tokens, err = validate_custom_ffmpeg_params(raw_custom)
        if ok and extra_tokens:
            cmd.extend(extra_tokens)
        else:
            extra_tokens = []
            logger.warning("Ignoring unsafe custom FFmpeg params: %s", err)

    # Reframe (reference frames: Pass=preset default, or 4/8/16 for H.264/H.265)
    reframe = normalize_reframe(settings.get("reframe"))
    if (
        not hw_encoder
        and v_codec in {"libx264", "libx265"}
        and reframe in {"4", "8", "16"}
        and "-refs" not in extra_tokens
    ):
        cmd.extend(["-refs", reframe])

    # Aspect ratio override (Source = keep input DAR, 16:9 = force 16:9 DAR)
    if normalize_aspect_ratio(settings.get("aspect_ratio")) == "16:9":
        cmd.extend(["-aspect", "16:9"])

    if not hw_encoder:
        _append_low_memory_flags(
            cmd,
            v_codec,
            extra_tokens=extra_tokens,
            apply_codec_mem_params=apply_codec_mem_params,
        )

    # Metadata handling
    if settings.get("remove_metadata"):
        cmd.extend(["-map_metadata", "-1"])

    meta = settings.get("metadata") or {}
    # Container-aware metadata keys
    supported_meta_keys = {
        "mp4": {"title", "artist", "album", "comment", "description", "copyright", "encoder", "creation_time"},
        "mkv": {"title", "artist", "album", "comment", "description", "copyright", "encoder", "creation_time"},
        "avi": {"title", "artist", "comment", "copyright", "encoder"},
    }.get(out_fmt, {"title", "artist", "comment"})

    for key in supported_meta_keys:
        val = str(meta.get(key) or "").strip()
        if val:
            cmd.extend(["-metadata", f"{key}={val[:200]}"])

    # Container optimization
    if out_fmt == "mp4" and settings.get("faststart", True):
        cmd.extend(["-movflags", "+faststart"])

    # Progress reporting to stdout
    cmd.extend(["-progress", "pipe:1", "-nostats", output_path])
    return cmd


async def extract_subtitle_stream(
    input_path: str, sub_order: int, output_path: str
) -> bool:
    """Extracts an embedded subtitle stream to a standalone .srt/.ass file."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        input_path,
        "-map",
        f"0:s:{sub_order}",
        output_path,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
    if proc.returncode != 0:
        logger.warning("Subtitle extraction failed: %s", stderr.decode("utf-8", errors="ignore"))
        return False
    return os.path.exists(output_path) and os.path.getsize(output_path) > 0


async def generate_thumbnail(
    input_path: str, output_jpg: str, duration: float = 0.0
) -> Optional[str]:
    """Extracts a JPEG thumbnail at 15% of video duration (or 1s fallback)."""
    seek_pos = max(1.0, min(duration * 0.15, 60.0)) if duration > 2.0 else 0.0
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        f"{seek_pos:.2f}",
        "-i",
        input_path,
        "-vframes",
        "1",
        "-vf",
        "scale='min(640,iw)':-2",
        output_jpg,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.wait_for(proc.communicate(), timeout=30)
    if proc.returncode == 0 and os.path.exists(output_jpg) and os.path.getsize(output_jpg) > 0:
        return output_jpg
    return None


def build_merge_concat_demuxer_command(
    concat_list_path: str,
    output_path: str,
    out_fmt: str = "mp4",
) -> List[str]:
    """Fast lossless stream-copy concatenation command using FFmpeg concat demuxer."""
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        concat_list_path,
        "-c",
        "copy",
    ]
    if out_fmt.lower() == "mp4":
        cmd.extend(["-movflags", "+faststart"])
    cmd.extend(["-progress", "pipe:1", "-nostats", output_path])
    return cmd


def build_merge_reencode_command(
    input_paths: List[str],
    medias: List[MediaInfo],
    output_path: str,
    settings: Dict[str, Any],
    apply_codec_mem_params: bool = True,
) -> List[str]:
    """
    Safe re-encoding video merge command normalizing resolution, pixel format, SAR,
    and audio channels across heterogeneous clips before concatenating.
    """
    if len(input_paths) < 2:
        raise ValueError("At least 2 input files are required to merge.")

    cmd: List[str] = ["ffmpeg", "-y", "-hide_banner"]
    for p in input_paths:
        cmd.extend(["-i", p])

    # Target dimensions based on first clip with valid dimensions (even numbers)
    ref_w = next((m.width for m in medias if m.width > 0), 1280)
    ref_h = next((m.height for m in medias if m.height > 0), 720)
    ref_w -= ref_w % 2
    ref_h -= ref_h % 2
    ref_w = max(128, ref_w)
    ref_h = max(128, ref_h)

    has_any_audio = any(bool(m.audio_streams) for m in medias)
    fc_parts: List[str] = []
    concat_inputs: List[str] = []

    for idx, m in enumerate(medias):
        fc_parts.append(
            f"[{idx}:v]scale={ref_w}:{ref_h}:force_original_aspect_ratio=decrease,"
            f"pad={ref_w}:{ref_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{idx}]"
        )
        if has_any_audio:
            if m.audio_streams:
                fc_parts.append(
                    f"[{idx}:a:0]aformat=sample_rates=48000:channel_layouts=stereo,aresample=async=1[a{idx}]"
                )
            else:
                dur = max(0.1, m.duration or 1.0)
                fc_parts.append(
                    f"anullsrc=channel_layout=stereo:sample_rate=48000:d={dur:.3f}[a{idx}]"
                )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        else:
            concat_inputs.append(f"[v{idx}]")

    n = len(input_paths)
    if has_any_audio:
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=1[vout][aout]")
    else:
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0[vout]")

    cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", "[vout]"])
    if has_any_audio:
        cmd.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "128k"])
    else:
        cmd.append("-an")

    v_codec = normalize_video_codec(settings.get("video_codec", "libx264"))
    cmd.extend(["-c:v", v_codec])

    crf = max(0, min(63 if v_codec in AV1_CODECS else 51, int(settings.get("crf", DEFAULT_AV1_CRF if v_codec in AV1_CODECS else 23))))
    raw_preset = str(settings.get("preset", DEFAULT_AV1_PRESET if v_codec == "libsvtav1" else "medium"))
    std_preset = resolve_standard_preset(raw_preset)
    if v_codec == "libsvtav1":
        cmd.extend(["-preset", resolve_svtav1_preset(raw_preset, default=DEFAULT_AV1_PRESET), "-crf", str(crf)])
    elif v_codec == "libaom-av1":
        cmd.extend(["-cpu-used", AV1_AOM_CPU_USED_MAP.get(std_preset, "4"), "-crf", str(crf), "-b:v", "0"])
    elif v_codec == "librav1e":
        cmd.extend(["-speed", AV1_AOM_CPU_USED_MAP.get(std_preset, "4"), "-qp", str(min(255, crf * 4))])
    else:
        cmd.extend(["-preset", std_preset, "-crf", str(crf)])

    reframe = normalize_reframe(settings.get("reframe"))
    if v_codec in {"libx264", "libx265"} and reframe in {"4", "8", "16"}:
        cmd.extend(["-refs", reframe])
    if normalize_aspect_ratio(settings.get("aspect_ratio")) == "16:9":
        cmd.extend(["-aspect", "16:9"])

    _append_low_memory_flags(
        cmd,
        v_codec,
        apply_codec_mem_params=apply_codec_mem_params,
    )

    out_fmt = str(settings.get("output_format", "mp4")).lower()
    if out_fmt == "mp4":
        cmd.extend(["-movflags", "+faststart"])

    cmd.extend(["-progress", "pipe:1", "-nostats", output_path])
    return cmd
