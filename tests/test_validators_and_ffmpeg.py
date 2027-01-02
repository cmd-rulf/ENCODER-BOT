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


def test_av1_crf_45_preset_6_and_custom_crf():
    from handlers.input_router import _parse_crf_input
    from services.ffmpeg import resolve_standard_preset, resolve_svtav1_preset

    # Default encoding settings for AV1 must use CRF 45 and Preset 6
    s_av1 = default_encoding_settings({"default_codec": "libsvtav1"})
    assert s_av1["crf"] == 45
    assert s_av1["preset"] == "6"

    media = _sample_media()
    cmd = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_av1)
    assert cmd[cmd.index("-preset") + 1] == "6"
    assert cmd[cmd.index("-crf") + 1] == "45"

    cmd_merge = build_merge_reencode_command(["/tmp/a.mp4", "/tmp/b.mp4"], [media, media], "/tmp/m.mp4", s_av1)
    assert cmd_merge[cmd_merge.index("-preset") + 1] == "6"
    assert cmd_merge[cmd_merge.index("-crf") + 1] == "45"

    # Switching numeric SVT preset back to standard preset resolves cleanly
    assert resolve_svtav1_preset("6") == "6"
    assert resolve_standard_preset("6") == "fast"
    assert resolve_standard_preset("5") == "medium"

    # Custom CRF parsing accepts plain digits and 'crf <num>' and honors 0..63 for AV1 vs 0..51 for H.264
    assert _parse_crf_input("45", 63) == 45
    assert _parse_crf_input("crf 55", 63) == 55
    assert _parse_crf_input("crf=45", 51) == 45
    assert _parse_crf_input("55", 51) is None
    assert _parse_crf_input("64", 63) is None
    assert _parse_crf_input("abc", 63) is None

    # AV1 keyboards include CRF 45, Preset 6, custom CRF indicator, and <=64-byte callbacks
    limits = EffectiveLimits("free", 1800, 5, 1, 5, ["libx264", "libx265", "libsvtav1"], ["mp4", "mkv"], ["original", "720p"], 2, True)
    s_custom = dict(s_av1)
    s_custom["crf"] = 52
    for kb in (
        encoding_main_keyboard("a1b2c3d4e5", s_custom, limits),
        presets_keyboard("a1b2c3d4e5", "6", "libsvtav1"),
        user_settings_keyboard({"default_codec": "libsvtav1", "default_crf": 52, "default_preset": "6"}),
    ):
        for row in kb.inline_keyboard:
            for btn in row:
                if btn.callback_data:
                    assert len(btn.callback_data.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_safe_edit_text_ignores_message_not_modified_and_no_circular_import():
    from pyrogram.errors import MessageNotModified
    from utils.formatting import safe_edit_text
    import handlers.settings as h_settings
    import keyboards.settings as kb_settings

    assert callable(kb_settings.user_settings_keyboard)
    assert callable(h_settings.register_settings_handlers)

    class _DummyMsg:
        async def edit_text(self, *args, **kwargs):
            raise MessageNotModified()

    # Should swallow MessageNotModified silently without raising
    await safe_edit_text(_DummyMsg(), "same text")


def test_av1_odd_dimensions_svt_fallback_and_cgroup_inactive_cache(tmp_path):
    from services.cleanup import _read_cgroup_inactive_file_bytes
    from services.encoder import _is_codec_param_option_error

    # Odd-dimension input with resolution="original" must pad to even for SVT-AV1
    media = _sample_media()
    media.width, media.height = 853, 480
    s_av1 = default_encoding_settings({"default_codec": "libsvtav1"})
    cmd = build_ffmpeg_command("/tmp/odd.mp4", "/tmp/out.mp4", media, s_av1)
    assert "-vf" in cmd and "pad=ceil(iw/2)*2:ceil(ih/2)*2" in cmd[cmd.index("-vf") + 1]

    # libaom-av1 includes -row-mt 1 for usable encoding throughput
    s_aom = dict(s_av1)
    s_aom["video_codec"] = "libaom-av1"
    cmd_aom = build_ffmpeg_command("/tmp/in.mp4", "/tmp/out.mp4", _sample_media(), s_aom)
    assert "-row-mt" in cmd_aom and cmd_aom[cmd_aom.index("-row-mt") + 1] == "1"

    # FFmpeg 5.1 / SVT-AV1 param rejection strings trigger retry; OOM 'Killed' does not
    assert _is_codec_param_option_error("Error setting encoder parameters") is True
    assert _is_codec_param_option_error("Svt[error]: Invalid parameter") is True
    assert _is_codec_param_option_error("Generic error in an external library") is True
    assert _is_codec_param_option_error("Killed") is False

    # cgroup memory.stat inactive_file parsing
    stat_file = tmp_path / "memory.stat"
    stat_file.write_text("anon 123456\ninactive_file 524288000\n", encoding="utf-8")
    assert _read_cgroup_inactive_file_bytes(str(stat_file), ("inactive_file",)) == 524288000


@pytest.mark.asyncio
async def test_queue_cancel_all_and_inspect_tracking(monkeypatch):
    import asyncio
    import handlers.status as status_mod
    import handlers.state as state_mod
    import services.queue as queue_mod
    import services.quota as quota_mod
    from tests.fakes import FakeDB

    fdb = FakeDB()
    monkeypatch.setattr(status_mod, "db", fdb)
    monkeypatch.setattr(queue_mod, "db", fdb)
    monkeypatch.setattr(quota_mod, "db", fdb)

    await fdb.create_job({"job_id": "q1", "user_id": 5001, "status": "queued", "file_name": "a.mp4", "file_size": 100})
    await fdb.create_job({"job_id": "e1", "user_id": 5001, "status": "encoding", "file_name": "b.mp4", "file_size": 200})
    await fdb.create_job({"job_id": "o1", "user_id": 9999, "status": "queued", "file_name": "c.mp4", "file_size": 300})

    ev = asyncio.Event()
    state_mod.register_inspect_cancel("insp1", 5001, "clip.mkv", ev)

    txt, kb = await status_mod.build_queue_view(5001, viewer_is_admin=False)
    assert "q1" in txt and "e1" in txt and "insp1" in txt
    callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row if btn.callback_data]
    assert "queue:cancelmine:5001" in callbacks
    assert "queue:cancelall" not in callbacks
    for cb in callbacks:
        assert len(cb.encode("utf-8")) <= 64

    cancelled = await status_mod._cancel_all_for_user(5001)
    assert cancelled == 3
    assert ev.is_set() is True
    assert (await fdb.get_job("q1"))["status"] == "cancelled"
    assert (await fdb.get_job("e1"))["status"] == "cancelled"
    assert (await fdb.get_job("o1"))["status"] == "queued"
    state_mod.clear_inspect_cancel("insp1")


def test_crypto_accel_ige_and_ctr_parity():
    import os
    import pyaes
    from utils.crypto_accel import ensure_tgcrypto_accelerated

    backend = ensure_tgcrypto_accelerated()
    assert backend in {"kuricrypt", "tgcrypto", "cryptg+cryptography"}
    import tgcrypto  # type: ignore

    key = os.urandom(32)
    iv_ige = os.urandom(32)
    plain = os.urandom(4096)
    enc = tgcrypto.ige256_encrypt(plain, key, iv_ige)
    assert enc != plain
    assert tgcrypto.ige256_decrypt(enc, key, iv_ige) == plain

    # Compare CTR across partial counter offsets byte-for-byte with pure-Python pyaes reference
    def ref_ctr(data: bytes, k: bytes, iv_ref: bytearray, st_ref: bytearray) -> bytes:
        cipher = pyaes.AES(k)
        out = bytearray(data)
        chunk = cipher.encrypt(iv_ref)
        for i in range(0, len(data), 16):
            for j in range(0, min(len(data) - i, 16)):
                out[i + j] ^= chunk[st_ref[0]]
                st_ref[0] += 1
                if st_ref[0] >= 16:
                    st_ref[0] = 0
                if st_ref[0] == 0:
                    for idx in range(15, -1, -1):
                        iv_ref[idx] = (iv_ref[idx] + 1) & 0xFF
                        if iv_ref[idx] != 0:
                            break
                    chunk = cipher.encrypt(iv_ref)
        return bytes(out)

    iv0 = bytearray(os.urandom(16))
    iv_a, st_a = bytearray(iv0), bytearray(1)
    iv_b, st_b = bytearray(iv0), bytearray(1)
    for sz in (7, 9, 16, 17, 63, 128):
        blk = os.urandom(sz)
        got = bytes(tgcrypto.ctr256_encrypt(blk, key, iv_a, st_a))
        exp = ref_ctr(blk, key, iv_b, st_b)
        assert got == exp
        assert iv_a == iv_b
        assert st_a == st_b


@pytest.mark.asyncio
async def test_ffmpeg_compat_fixes_progress_html_and_direct_links(monkeypatch):
    from services.ffprobe import AudioStreamInfo, SubtitleStreamInfo
    from services.progress import format_encode_progress, format_transfer_progress
    from services.pyro_speed import apply_pyro_speed_patches
    import utils.direct_links as dl_mod

    assert apply_pyro_speed_patches() in {True, False}

    # Progress formatters must escape <, >, & in filenames
    tp = format_transfer_progress("DL", "Movie <1080p> & Subs.mkv", 500, 1000, 0.0, "job1")
    ep = format_encode_progress("Movie <1080p> & Subs.mkv", "job1", 50.0, 5.0, 10.0, "2x", "100k", 500, "x264", "fast")
    assert "&lt;1080p&gt; &amp; Subs.mkv" in tp
    assert "&lt;1080p&gt; &amp; Subs.mkv" in ep

    # Drawtext watermark uses expansion=none so % does not break FFmpeg
    media = _sample_media()
    s_wm = default_encoding_settings()
    s_wm["watermark"] = {"enabled": True, "type": "text", "text": "Save 50%: Promo", "opacity": 0.7, "font_size": 24, "position": "bottom_right", "margin": 10, "moving": True}
    cmd_wm = build_ffmpeg_command("/tmp/in.mp4", "/tmp/out.mp4", media, s_wm)
    vf_val = cmd_wm[cmd_wm.index("-vf") + 1]
    assert "expansion=none" in vf_val

    # Container-incompatible audio normalization (Opus in AVI -> libmp3lame; Vorbis copy in MP4 -> aac)
    s_avi_opus = default_encoding_settings()
    s_avi_opus.update({"output_format": "avi", "audio_codec": "opus"})
    cmd_avi = build_ffmpeg_command("/tmp/in.mp4", "/tmp/out.avi", media, s_avi_opus)
    assert cmd_avi[cmd_avi.index("-c:a") + 1] == "libmp3lame"

    m_vorbis = _sample_media()
    m_vorbis.audio_streams = [AudioStreamInfo(1, 0, "vorbis", 2, "stereo", 48000, 128000, "eng", "", True)]
    m_vorbis.subtitle_streams = [SubtitleStreamInfo(2, 0, "mov_text", "eng", "", True, False, True)]
    s_mp4_copy = default_encoding_settings()
    s_mp4_copy.update({"output_format": "mp4", "audio_codec": "copy"})
    cmd_mp4 = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", m_vorbis, s_mp4_copy)
    assert cmd_mp4[cmd_mp4.index("-c:a") + 1] == "aac"

    s_mkv_sub = default_encoding_settings()
    s_mkv_sub.update({"output_format": "mkv", "sub_mode": "copy"})
    cmd_mkv = build_ffmpeg_command("/tmp/in.mp4", "/tmp/out.mkv", m_vorbis, s_mkv_sub)
    assert cmd_mkv[cmd_mkv.index("-c:s") + 1] == "srt"

    # H.264 10-bit upgrades incompatible main/high profile -> high10
    s_10 = default_encoding_settings()
    s_10.update({"video_codec": "libx264", "bit_depth": 10, "profile": "main"})
    cmd_10 = build_ffmpeg_command("/tmp/in.mp4", "/tmp/out.mp4", media, s_10)
    assert cmd_10[cmd_10.index("-profile:v") + 1] == "high10"

    # Direct link transformations (offline SSRF stub)
    async def _fake_ssrf(u: str):
        return True, "", ["93.184.216.34"]

    monkeypatch.setattr(dl_mod, "validate_url_ssrf", _fake_ssrf)
    u1, _ = await dl_mod.resolve_direct_url("https://www.dropbox.com/s/abc123/test.mp4?dl=0")
    assert "dl=1" in u1
    u2, _ = await dl_mod.resolve_direct_url("https://example.com/vid.mp4?a=view")
    assert u2 == "https://example.com/vid.mp4"
    u3, _ = await dl_mod.resolve_direct_url("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view")
    assert "drive.usercontent.google.com/download" in u3
    u4, _ = await dl_mod.resolve_direct_url("https://pixeldrain.com/u/AbCdEf12")
    assert "pixeldrain.com/api/file/AbCdEf12" in u4


@pytest.mark.asyncio
async def test_pyro_speed_parallel_upload_and_download(tmp_path, monkeypatch):
    import asyncio
    import os
    from pyrogram import raw
    from pyrogram.file_id import FileId, FileType
    import services.pyro_speed as ps

    # Build a >2 MiB payload to exercise chunked _fast_get_file and _fast_save_file
    payload = os.urandom(2 * 1024 * 1024 + 500)
    src_file = tmp_path / "sample.bin"
    src_file.write_bytes(payload)

    uploaded_parts = {}

    class _DummySession:
        def __init__(self, *args, **kwargs):
            self.is_started = asyncio.Event()
            self.is_started.set()

        async def start(self):
            pass

        async def stop(self):
            pass

        async def invoke(self, req, **kwargs):
            if isinstance(req, raw.functions.upload.SaveFilePart):
                uploaded_parts[req.file_part] = req.bytes
                return True
            if isinstance(req, raw.functions.upload.GetFile):
                chunk = payload[req.offset : req.offset + req.limit]
                return raw.types.upload.File(
                    type=raw.types.storage.FilePartial(),
                    mtime=0,
                    bytes=chunk,
                )
            return True

    class _DummyStorage:
        async def dc_id(self):
            return 2

        async def auth_key(self):
            return b"\x00" * 256

        async def test_mode(self):
            return False

    class _DummyClient:
        save_file_semaphore = asyncio.Semaphore(2)
        get_file_semaphore = asyncio.Semaphore(2)
        max_concurrent_transmissions = 8
        storage = _DummyStorage()
        me = type("_Me", (), {"is_premium": False})()
        loop = asyncio.get_running_loop()
        executor = None

        def rnd_id(self):
            return 123456789

    monkeypatch.setattr(ps, "Session", _DummySession)
    client = _DummyClient()

    res = await ps._fast_save_file(client, str(src_file))
    assert isinstance(res, raw.types.InputFile)
    reassembled_up = b"".join(uploaded_parts[i] for i in sorted(uploaded_parts))
    assert reassembled_up == payload

    fid = FileId(
        file_type=FileType.DOCUMENT,
        dc_id=2,
        media_id=1,
        access_hash=2,
        file_reference=b"",
    )
    chunks = []
    async for ch in ps._fast_get_file(client, fid, file_size=len(payload)):
        chunks.append(ch)
    assert b"".join(chunks) == payload


def test_reframe_and_aspect_ratio_options():
    from services.ffmpeg import REFRAME_ALERT_TEXT, normalize_aspect_ratio, normalize_reframe

    # Telegram show_alert popup text must stay within 200 chars
    assert len(REFRAME_ALERT_TEXT) <= 200
    assert "Pass" in REFRAME_ALERT_TEXT and "4/8/16" in REFRAME_ALERT_TEXT

    assert normalize_reframe("pass") == "pass"
    assert normalize_reframe("8") == "8"
    assert normalize_reframe("99") == "pass"
    assert normalize_aspect_ratio("source") == "source"
    assert normalize_aspect_ratio("16:9") == "16:9"

    media = _sample_media()
    s_default = default_encoding_settings()
    assert s_default["reframe"] == "pass"
    assert s_default["aspect_ratio"] == "source"

    cmd_def = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_default)
    assert "-refs" not in cmd_def
    assert "-aspect" not in cmd_def

    s_custom = default_encoding_settings({"reframe": "8", "aspect_ratio": "16:9"})
    cmd_cust = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_custom)
    assert cmd_cust[cmd_cust.index("-refs") + 1] == "8"
    assert cmd_cust[cmd_cust.index("-aspect") + 1] == "16:9"

    # Merge re-encode respects reframe and aspect_ratio too
    cmd_merge = build_merge_reencode_command(
        ["/tmp/a.mp4", "/tmp/b.mp4"], [media, media], "/tmp/m.mp4", s_custom
    )
    assert cmd_merge[cmd_merge.index("-refs") + 1] == "8"
    assert cmd_merge[cmd_merge.index("-aspect") + 1] == "16:9"

    # Explicit custom -refs is not duplicated
    s_explicit = dict(s_custom)
    s_explicit["custom_params"] = "-refs 4"
    cmd_exp = build_ffmpeg_command("/tmp/in.mkv", "/tmp/out.mp4", media, s_explicit)
    assert cmd_exp.count("-refs") == 1
    assert cmd_exp[cmd_exp.index("-refs") + 1] == "4"

    # Keyboard buttons exist and stay within Telegram's 64-byte callback limit
    limits = EffectiveLimits("free", 1800, 5, 1, 5, ["libx264", "libx265"], ["mp4", "mkv"], ["original", "720p"], 2, True)
    for kb in (
        encoding_main_keyboard("a1b2c3d4e5", s_custom, limits),
        user_settings_keyboard({"reframe": "8", "aspect_ratio": "16:9"}),
    ):
        cbs = [btn.callback_data for row in kb.inline_keyboard for btn in row if btn.callback_data]
        assert any(":ar:" in c or "arcycle" in c for c in cbs)
        assert any(":rf:" in c or "rfcycle" in c for c in cbs)
        assert any("rfinfo" in c for c in cbs)
        for c in cbs:
            assert len(c.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_file_rename_and_thumbnail_adder(tmp_path, monkeypatch):
    import asyncio
    import os
    from keyboards.encoding import thumbnail_menu_keyboard
    from services.ffmpeg import resolve_output_filename
    import services.uploader as ul_mod

    # 1. File Rename resolution (preserves release dots, strips video ext, avoids self-overwrite)
    assert resolve_output_filename("", "My.Movie.mkv", "mp4", True) == "My.Movie_encoded.mp4"
    assert resolve_output_filename("Loki.S01E01.720p.mkv", "raw.mp4", "mp4", True) == "Loki.S01E01.720p.mp4"
    assert resolve_output_filename("Episode 05", "raw.mp4", "mkv", True) == "Episode 05.mkv"
    assert resolve_output_filename("in.mp4", "in.mp4", "mp4", True, input_path="/tmp/in.mp4") == "in_encoded.mp4"
    assert resolve_output_filename("clear", "raw.mp4", "mp4", True) == "raw_encoded.mp4"
    assert resolve_output_filename("Merged Final", "merged_123", "mp4", False) == "Merged Final.mp4"

    # 2. Keyboards expose rename & thumbnail buttons within 64-byte callback limit
    s = default_encoding_settings({"custom_thumb_file_id": "AgAC123"})
    assert s["thumb_mode"] == "custom"
    assert s["custom_thumb_file_id"] == "AgAC123"
    limits = EffectiveLimits("free", 1800, 5, 1, 5, ["libx264"], ["mp4"], ["original"], 2, True)
    for kb in (
        encoding_main_keyboard("a1b2c3d4e5", s, limits),
        thumbnail_menu_keyboard("a1b2c3d4e5", s),
        user_settings_keyboard({"custom_thumb_file_id": "AgAC123"}),
    ):
        for row in kb.inline_keyboard:
            for btn in row:
                if btn.callback_data:
                    assert len(btn.callback_data.encode("utf-8")) <= 64

    # 3. Uploader uses custom_thumb_path (JPEG optimized) instead of video-frame extraction when provided
    from PIL import Image

    vid_file = tmp_path / "Renamed.Output.mp4"
    vid_file.write_bytes(b"\x00" * 1024)
    custom_img = tmp_path / "thumb_in.png"
    Image.new("RGB", (640, 360), (20, 120, 220)).save(custom_img)

    captured = {}

    async def _no_probe(_):
        return None

    async def _fail_gen(*args, **kwargs):
        raise AssertionError("Auto frame generator should not run when custom thumbnail succeeds")

    class _DummyUploadClient:
        async def send_video(self, **kwargs):
            captured["thumb_used"] = kwargs.get("thumb")
            assert captured["thumb_used"] is not None
            assert os.path.exists(captured["thumb_used"])
            return type("_Msg", (), {"id": 1})()

    monkeypatch.setattr(ul_mod, "probe_media", _no_probe)
    monkeypatch.setattr(ul_mod, "generate_thumbnail", _fail_gen)

    await ul_mod.upload_encoded_media(
        client=_DummyUploadClient(),
        target_chat_id=12345,
        reply_to_message_id=None,
        output_path=str(vid_file),
        caption="done",
        job_id="t1",
        reporter=None,
        cancel_event=asyncio.Event(),
        custom_thumb_path=str(custom_img),
    )
    assert str(custom_img) in captured["thumb_used"]


@pytest.mark.asyncio
async def test_colored_button_styles_and_kurigram_compat(monkeypatch):
    from pyrogram import raw
    from pyrogram.enums import ButtonStyle
    from pyrogram.types import InlineKeyboardMarkup

    from bot import create_bot_client
    from config import config
    from handlers.batch import _batch_keyboard
    from handlers.merge import _merge_keyboard
    from keyboards.styles import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS, styled_button
    from services.subscription import build_force_sub_keyboard

    # 1. Verify styled_button serializes into native MTProto KeyboardButtonStyle (Layer >= 223)
    kb = InlineKeyboardMarkup(
        [
            [
                styled_button("Go", callback_data="x:go", style=STYLE_SUCCESS),
                styled_button("Opt", callback_data="x:opt", style=STYLE_PRIMARY),
                styled_button("Close", callback_data="x:close", style=STYLE_DANGER),
                styled_button("Plain", callback_data="x:plain"),
            ]
        ]
    )
    tl_markup = await kb.write(None)
    tl_buttons = tl_markup.rows[0].buttons
    assert isinstance(tl_buttons[0].style, raw.types.KeyboardButtonStyle)
    assert tl_buttons[0].style.bg_success and not tl_buttons[0].style.bg_primary and not tl_buttons[0].style.bg_danger
    assert tl_buttons[1].style.bg_primary and not tl_buttons[1].style.bg_success and not tl_buttons[1].style.bg_danger
    assert tl_buttons[2].style.bg_danger and not tl_buttons[2].style.bg_primary and not tl_buttons[2].style.bg_success
    assert tl_buttons[3].style is None

    # 2. Verify key panels carry expected semantic button colors
    start_kb = start_keyboard(is_admin=True, bot_username="EncoderTestBot")
    start_btns = [b for r in start_kb.inline_keyboard for b in r]
    assert any(b.callback_data == "adm:home" and b.style == ButtonStyle.PRIMARY for b in start_btns)
    assert any(b.callback_data == "menu:close" and b.style == ButtonStyle.DANGER for b in start_btns)

    limits = EffectiveLimits("free", 1800, 5, 1, 5, ["libx264", "libx265"], ["mp4"], ["original"], 2, True)
    enc_kb = encoding_main_keyboard("job1234567", default_encoding_settings(), limits)
    enc_btns = [b for r in enc_kb.inline_keyboard for b in r]
    assert any(b.callback_data == "enc:start:job1234567" and b.style == ButtonStyle.SUCCESS for b in enc_btns)
    assert any(b.callback_data == "enc:cancel:job1234567" and b.style == ButtonStyle.DANGER for b in enc_btns)
    assert any(b.callback_data == "enc:vc:job1234567:libx264" and b.style == ButtonStyle.PRIMARY for b in enc_btns)

    fsub_kb = build_force_sub_keyboard(
        [{"channel_title": "Updates", "invite_url": "https://t.me/updates_example", "button_label": "Updates Channel"}],
        verify_callback="fsub:verify:123",
    )
    fsub_btns = [b for r in fsub_kb.inline_keyboard for b in r]
    assert all(b.style == ButtonStyle.SUCCESS for b in fsub_btns)

    batch_kb = _batch_keyboard("bat1", [{"file_name": "ep1.mkv"}])
    batch_btns = [b for r in batch_kb.inline_keyboard for b in r]
    assert any(b.callback_data == "bat:go:bat1" and b.style == ButtonStyle.SUCCESS for b in batch_btns)
    assert any(b.callback_data == "bat:cancel:bat1" and b.style == ButtonStyle.DANGER for b in batch_btns)

    merge_kb = _merge_keyboard("mrg1", {"items": [{"file_name": "a.mp4"}, {"file_name": "b.mp4"}]})
    merge_btns = [b for r in merge_kb.inline_keyboard for b in r]
    assert any(b.callback_data == "mrg:go:mrg1" and b.style == ButtonStyle.SUCCESS for b in merge_btns)
    assert any(b.callback_data == "mrg:cancel:mrg1" and b.style == ButtonStyle.DANGER for b in merge_btns)

    adm_kb = admin_main_keyboard()
    assert any(b.callback_data == "menu:close" and b.style == ButtonStyle.DANGER for r in adm_kb.inline_keyboard for b in r)

    # 3. Verify Kurigram Client instantiation succeeds cleanly with bot config parameters
    import dataclasses
    import bot as bot_mod

    test_cfg = dataclasses.replace(
        config,
        API_ID=12345,
        API_HASH="0123456789abcdef0123456789abcdef",
        BOT_TOKEN="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
    )
    monkeypatch.setattr(bot_mod, "config", test_cfg)
    client = create_bot_client()
    assert client.bot_token == "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"





