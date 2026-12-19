"""
Tests for URL/SSRF validation, filename sanitization, FFmpeg command building,
output size estimation, and Telegram 64-byte callback payload limits.
"""

from __future__ import annotations

import pytest

from config import config
from keyboards.admin import (
    admin_broadcast_keyboard,
    admin_encoding_keyboard,
    admin_fsub_keyboard,
    admin_groups_keyboard,
    admin_limits_keyboard,
    admin_main_keyboard,
    admin_maintenance_keyboard,
    admin_user_detail_keyboard,
    admin_users_keyboard,
)
from keyboards.encoding import (
    advanced_encoding_keyboard,
    audio_menu_keyboard,
    audio_rearrange_keyboard,
    encoding_main_keyboard,
    metadata_menu_keyboard,
    presets_keyboard,
    subtitle_menu_keyboard,
    watermark_menu_keyboard,
)
from keyboards.groups import group_settings_keyboard, unauthorize_confirm_keyboard
from keyboards.main import help_keyboard, start_keyboard
from keyboards.settings import user_settings_keyboard
from services.cleanup import get_memory_profile, trim_process_memory
from services.encoder import _safe_int
from services.ffmpeg import (
    _append_low_memory_flags,
    build_ffmpeg_command,
    build_merge_concat_demuxer_command,
    build_merge_reencode_command,
    default_encoding_settings,
    estimate_output_size_bytes,
    normalize_video_codec,
)
from services.ffprobe import AudioStreamInfo, MediaInfo, SubtitleStreamInfo
from utils.limits import EffectiveLimits
from utils.validators import (
    sanitize_filename,
    validate_custom_ffmpeg_params,
    validate_custom_resolution,
    validate_url_ssrf,
    validate_url_syntax,
)


def _sample_media() -> MediaInfo:
    return MediaInfo(
        file_path="/tmp/input.mkv",
        file_name="sample_movie.mkv",
        file_size=500 * 1024 * 1024,
        format_name="matroska,webm",
        duration=3600.0,
        bitrate=1_200_000,
        video_codec="h264",
        width=1920,
        height=1080,
        fps=23.976,
        pix_fmt="yuv420p",
        bit_depth=8,
        audio_streams=[
            AudioStreamInfo(1, 0, "aac", 2, "stereo", 48000, 128000, "eng", "English", True),
            AudioStreamInfo(2, 1, "ac3", 6, "5.1", 48000, 384000, "jpn", "Japanese", False),
        ],
        subtitle_streams=[
            SubtitleStreamInfo(3, 0, "subrip", "eng", "English SRT", True, False, True),
            SubtitleStreamInfo(4, 1, "ass", "jpn", "Japanese ASS", False, True, True),
        ],
    )


def test_sanitize_filename():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("my:video*name?.mp4") == "my_video_name_.mp4"
    assert sanitize_filename("   ...  ") == "video.mp4"


def test_ssrf_url_syntax_blocks_unsafe_targets():
    assert validate_url_syntax("https://example.com/video.mp4")[0] is True
    assert validate_url_syntax("http://127.0.0.1/secret.mp4")[0] is False
    assert validate_url_syntax("http://localhost:8080/a.mp4")[0] is False
    assert validate_url_syntax("http://169.254.169.254/latest/meta-data/")[0] is False
    assert validate_url_syntax("http://10.0.0.5/internal.mp4")[0] is False
    assert validate_url_syntax("http://192.168.1.1/video.mp4")[0] is False
    assert validate_url_syntax("file:///etc/passwd")[0] is False
    assert validate_url_syntax("ftp://example.com/video.mp4")[0] is False
    assert validate_url_syntax("https://user:pass@example.com/video.mp4")[0] is False


@pytest.mark.asyncio
async def test_ssrf_async_blocks_loopback_and_private():
    ok, _, _ = await validate_url_ssrf("http://127.0.0.1/test.mp4")
    assert ok is False
    ok_meta, _, _ = await validate_url_ssrf("http://169.254.169.254/latest")
    assert ok_meta is False


def test_custom_ffmpeg_params_whitelist():
    ok, tokens, _ = validate_custom_ffmpeg_params("-tune film -g 240 -bf 3")
    assert ok is True
    assert tokens == ["-tune", "film", "-g", "240", "-bf", "3"]

    bad, _, _ = validate_custom_ffmpeg_params("-i /etc/passwd -vf exec")
    assert bad is False

    bad2, _, _ = validate_custom_ffmpeg_params("-tune film;rm -rf /")
    assert bad2 is False


def test_custom_resolution_even_dimensions():
    assert validate_custom_resolution("1280x720") == (1280, 720)
    assert validate_custom_resolution("1281x721") == (1280, 720)
    assert validate_custom_resolution("10x10") is None


def test_ffmpeg_command_builder_comprehensive():
    media = _sample_media()
    settings = default_encoding_settings()
    settings["video_codec"] = "libx265"
    settings["output_format"] = "mkv"
    settings["crf"] = 24
    settings["preset"] = "slow"
    settings["bit_depth"] = 10
    settings["resolution"] = "720p"
    settings["audio_codec"] = "opus"
    settings["audio_bitrate"] = "96k"
    settings["audio_channels"] = "stereo"
    settings["audio_track_order"] = [1, 0]
    settings["default_audio_track"] = 0
    settings["sub_mode"] = "hardcode"
    settings["force_subtitle"] = True
    settings["preferred_sub_lang"] = "jpn"
    settings["remove_metadata"] = True
    settings["metadata"]["title"] = "Encoded Movie"
    settings["watermark"] = {
        "enabled": True,
        "type": "text",
        "text": "MyChannel",
        "opacity": 0.6,
        "font_size": 28,
        "position": "top_right",
        "margin": 15,
        "moving": False,
        "start_sec": 5,
        "end_sec": 30,
    }

    cmd = build_ffmpeg_command("/tmp/input.mkv", "/tmp/out.mkv", media, settings)
    joined = " ".join(cmd)
    assert cmd[0] == "ffmpeg"
    assert "libx265" in cmd
    assert "yuv420p10le" in cmd
    assert "libopus" in cmd
    assert "0:a:1?" in cmd and "0:a:0?" in cmd
    assert "-disposition:a:0" in cmd
    assert "-map_metadata" in cmd
    assert "title=Encoded Movie" in cmd
    assert "scale=-2:'min(720,ih)'" in joined
    assert "drawtext=" in joined
    assert "subtitles=" in joined


def test_ffmpeg_no_upscaling_when_target_larger():
    media = _sample_media()
    media.width, media.height = 854, 480
    settings = default_encoding_settings()
    settings["resolution"] = "1080p"
    cmd = build_ffmpeg_command("/tmp/in.mp4", "/tmp/out.mp4", media, settings)
    assert "-vf" not in cmd  # No upscaling filter added!


def test_estimate_output_size():
    media = _sample_media()
    s264 = default_encoding_settings()
    s265 = default_encoding_settings()
    s265["video_codec"] = "libx265"
    sav1 = default_encoding_settings()
    sav1["video_codec"] = "libsvtav1"
    e1 = estimate_output_size_bytes(media, s264)
    e2 = estimate_output_size_bytes(media, s265)
    e3 = estimate_output_size_bytes(media, sav1)
    assert e1 > 0 and e2 > 0 and e3 > 0 and e3 < e2 < e1


def test_ffmpeg_av1_command_builder():
    media = _sample_media()
    s = default_encoding_settings()
    s["video_codec"] = "libsvtav1"
    s["preset"] = "medium"
    s["bit_depth"] = 10
    s["tune"] = "film"  # Should not be passed to SVT-AV1
    cmd = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s)
    assert "libsvtav1" in cmd
    assert "yuv420p10le" in cmd
    assert "-tune" not in cmd
    p_idx = cmd.index("-preset")
    assert cmd[p_idx + 1] == "5"

    # SVT-AV1 CBR mode must not pass -maxrate/-bufsize (unsupported in random-access mode)
    s_cbr = default_encoding_settings()
    s_cbr["video_codec"] = "av1"
    s_cbr["rate_mode"] = "cbr"
    s_cbr["video_bitrate"] = "1500k"
    cmd_cbr = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_cbr)
    assert "libsvtav1" in cmd_cbr
    assert "-b:v" in cmd_cbr
    assert "-maxrate" not in cmd_cbr
    assert "-bufsize" not in cmd_cbr

    assert normalize_video_codec("av1") == "libsvtav1"
    assert normalize_video_codec("hevc") == "libx265"
    assert _safe_int("N/A", 0) == 0
    assert _safe_int("12345", 0) == 12345

    s_aom = default_encoding_settings()
    s_aom["video_codec"] = "libaom-av1"
    cmd_aom = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mkv", media, s_aom)
    assert "libaom-av1" in cmd_aom
    assert "-cpu-used" in cmd_aom


def test_ffmpeg_merge_commands():
    m1 = _sample_media()
    m2 = _sample_media()
    m2.audio_streams = []  # Second clip silent; concat filter should synthesize anullsrc

    cmd_fast = build_merge_concat_demuxer_command("/tmp/list.txt", "/tmp/merged.mp4", out_fmt="mp4")
    assert "concat" in cmd_fast and "-c" in cmd_fast and "copy" in cmd_fast

    s = default_encoding_settings()
    s["video_codec"] = "libx264"
    cmd_re = build_merge_reencode_command(["/tmp/a.mp4", "/tmp/b.mp4"], [m1, m2], "/tmp/merged.mp4", s)
    joined = " ".join(cmd_re)
    assert "concat=n=2:v=1:a=1[vout][aout]" in joined
    assert "anullsrc=" in joined


def test_all_callback_data_under_64_bytes():
    media = _sample_media()
    settings = default_encoding_settings()
    limits = EffectiveLimits("free", 1800, 5, 1, 5, ["libx264", "libx265", "libsvtav1"], ["mp4", "mkv", "avi"], ["original", "1080p", "720p", "540p", "480p", "360p"], 2, True)
    jid = "a1b2c3d4e5"

    markups = [
        start_keyboard(is_admin=True, bot_username="TestEncoderBot"),
        help_keyboard(),
        encoding_main_keyboard(jid, settings, limits, is_group=True, delivery_mode="ask"),
        presets_keyboard(jid, "medium"),
        advanced_encoding_keyboard(jid, settings),
        audio_menu_keyboard(jid, settings, media),
        audio_rearrange_keyboard(jid, settings, media),
        subtitle_menu_keyboard(jid, settings, media),
        watermark_menu_keyboard(jid, settings),
        metadata_menu_keyboard(jid, settings),
        user_settings_keyboard({}),
        group_settings_keyboard(-1001234567890, {}),
        unauthorize_confirm_keyboard(-1001234567890),
        admin_main_keyboard(),
        admin_users_keyboard(),
        admin_user_detail_keyboard({"user_id": 1234567890, "banned": False, "premium_status": False}),
        admin_limits_keyboard({}),
        admin_groups_keyboard(is_in_group=True),
        admin_fsub_keyboard(True),
        admin_encoding_keyboard({}),
        admin_maintenance_keyboard({}),
        admin_broadcast_keyboard(),
    ]

    for kb in markups:
        for row in kb.inline_keyboard:
            for btn in row:
                if btn.callback_data:
                    assert len(btn.callback_data.encode("utf-8")) <= 64, (
                        f"Callback too long: {btn.callback_data}"
                    )


def test_memory_profile_and_trim(monkeypatch):
    from dataclasses import replace
    import services.cleanup as cleanup_mod

    monkeypatch.setenv("DYNO", "worker.1")
    monkeypatch.setattr(cleanup_mod, "config", replace(config, LOW_MEMORY_MODE="auto", FFMPEG_THREADS=0))
    monkeypatch.setattr(cleanup_mod, "_read_cgroup_memory_limit_mb", lambda: 1024.0)

    prof = get_memory_profile()
    assert prof.total_ram_mb == 1024.0
    assert prof.is_low_memory is True
    assert prof.is_strict_low_memory is True
    assert prof.recommended_max_ffmpeg == 1
    assert prof.recommended_threads == 1

    monkeypatch.setattr(cleanup_mod, "config", replace(config, LOW_MEMORY_MODE="false", FFMPEG_THREADS=0))
    prof_off = get_memory_profile()
    assert prof_off.is_low_memory is False
    assert prof_off.is_strict_low_memory is False

    # trim_process_memory must execute safely on both Windows and Linux
    trim_process_memory()


def test_low_memory_ffmpeg_flags(monkeypatch):
    from dataclasses import replace
    import services.cleanup as cleanup_mod

    monkeypatch.setenv("DYNO", "worker.1")
    monkeypatch.setattr(cleanup_mod, "config", replace(config, LOW_MEMORY_MODE="true", FFMPEG_THREADS=0))
    monkeypatch.setattr(cleanup_mod, "_read_cgroup_memory_limit_mb", lambda: 1024.0)

    media = _sample_media()

    # libsvtav1 low-memory flags
    s_av1 = default_encoding_settings()
    s_av1["video_codec"] = "libsvtav1"
    cmd_av1 = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_av1)
    assert "-threads" in cmd_av1 and cmd_av1[cmd_av1.index("-threads") + 1] == "1"
    assert "-filter_threads" in cmd_av1 and cmd_av1[cmd_av1.index("-filter_threads") + 1] == "1"
    assert "-svtav1-params" in cmd_av1
    assert cmd_av1[cmd_av1.index("-svtav1-params") + 1] == "lp=1:lookahead=4"

    # Fallback when apply_codec_mem_params=False
    cmd_av1_fb = build_ffmpeg_command(
        "/tmp/in.mkv", "/tmp/out.mp4", media, s_av1, apply_codec_mem_params=False
    )
    assert "-svtav1-params" not in cmd_av1_fb
    assert "-threads" in cmd_av1_fb

    # libx265 low-memory flags
    s_x265 = default_encoding_settings()
    s_x265["video_codec"] = "libx265"
    cmd_x265 = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_x265)
    assert "-x265-params" in cmd_x265
    assert cmd_x265[cmd_x265.index("-x265-params") + 1] == "pools=1:frame-threads=1:rc-lookahead=10"

    # libx264 low-memory flags
    s_x264 = default_encoding_settings()
    s_x264["video_codec"] = "libx264"
    cmd_x264 = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_x264)
    assert "-rc-lookahead" in cmd_x264
    assert cmd_x264[cmd_x264.index("-rc-lookahead") + 1] == "15"

    # Merge re-encode respects low-memory flags
    cmd_merge = build_merge_reencode_command(
        ["/tmp/a.mp4", "/tmp/b.mp4"], [media, media], "/tmp/merged.mp4", s_av1
    )
    assert "-svtav1-params" in cmd_merge
    assert cmd_merge[cmd_merge.index("-svtav1-params") + 1] == "lp=1:lookahead=4"

    # Direct helper respects apply_codec_mem_params toggle
    sample_cmd: list[str] = []
    _append_low_memory_flags(sample_cmd, "libsvtav1", apply_codec_mem_params=True)
    assert "lp=1:lookahead=4" in sample_cmd


def test_cleanup_stale_preserves_session_files_and_cgroup_metrics(tmp_path, monkeypatch):
    import os
    import time
    from dataclasses import replace
    import services.cleanup as cleanup_mod
    from services.encoder import _is_codec_param_option_error

    monkeypatch.setattr(cleanup_mod, "config", replace(config, TEMP_DIR=str(tmp_path)))

    session_file = tmp_path / "video_encoder_bot.session"
    session_file.write_text("sqlite-session", encoding="utf-8")
    stale_job_dir = tmp_path / "job_deadbeef01"
    stale_job_dir.mkdir()
    fresh_job_dir = tmp_path / "job_fresh00001"
    fresh_job_dir.mkdir()

    old_ts = time.time() - (3600 * 10)
    os.utime(session_file, (old_ts, old_ts))
    os.utime(stale_job_dir, (old_ts, old_ts))

    removed = cleanup_mod.cleanup_stale_temp_dirs(max_age_seconds=3600 * 6)
    assert removed == 1
    assert session_file.exists(), "Pyrofork session file must never be removed by temp dir cleanup"
    assert not stale_job_dir.exists()
    assert fresh_job_dir.exists()

    monkeypatch.setattr(cleanup_mod, "_read_cgroup_memory_limit_mb", lambda: 1024.0)
    monkeypatch.setattr(cleanup_mod, "_read_cgroup_memory_usage_mb", lambda: 512.0)
    metrics = cleanup_mod.get_system_metrics()
    assert metrics["ram_total_mb"] == 1024.0
    assert metrics["ram_used_mb"] == 512.0
    assert metrics["ram_percent"] == pytest.approx(50.0)

    assert _is_codec_param_option_error("Unrecognized option 'svtav1-params'.") is True
    assert _is_codec_param_option_error("Killed") is False
    assert _is_codec_param_option_error("") is False


def test_python_311_fstring_syntax_compatibility():
    import ast
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    violations = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in {".venv", "venv", "__pycache__", ".pytest_cache", ".git"}]
        for fname in fn:
            if not fname.endswith(".py"):
                continue
            path = os.path.join(dp, fname)
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            tree = ast.parse(src, path)
            for node in ast.walk(tree):
                if isinstance(node, ast.FormattedValue):
                    seg = ast.get_source_segment(src, node.value)
                    if seg and "\\" in seg:
                        violations.append((os.path.relpath(path, root), node.lineno, seg))
    assert violations == [], f"Python 3.11 incompatible f-string backslashes found: {violations}"
