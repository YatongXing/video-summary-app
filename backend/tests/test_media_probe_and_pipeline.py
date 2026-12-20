"""Unit & FFmpeg integration tests for multi-format media probing and unified preparation."""

from pathlib import Path
import subprocess

import pytest

from app.core.errors import InputError
from app.media import formats, pipeline, probe, subtitles


def _generate_synthetic_video(path: Path, *, container_args=(), audio: bool = True, duration: float = 2.5) -> None:
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=320x240:rate=10",
    ]
    if audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"])
    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
    if audio:
        cmd.extend(["-c:a", "aac"])
    cmd.extend(list(container_args))
    cmd.append(str(path))
    subprocess.run(cmd, check=True)


def test_format_helpers():
    assert formats.mime_for_filename("clip.mkv") == "video/x-matroska"
    assert formats.mime_for_filename("clip.webm") == "video/webm"
    assert formats.mime_for_filename("clip.mov") == "video/quicktime"
    assert formats.container_from_format_names("matroska,webm", "a.webm") == "webm"
    assert formats.container_from_format_names("matroska,webm", "a.mkv") == "mkv"
    assert formats.container_from_format_names("mov,mp4,m4a,3gp,3g2,mj2", "a.mp4") == "mp4"
    assert formats.container_from_format_names("mov,mp4,m4a,3gp,3g2,mj2", "a.mov") == "mov"
    assert formats.container_from_format_names("hls") is None


def test_probe_empty_file_rejected(tmp_path: Path):
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(InputError) as exc:
        probe.probe_media(empty)
    assert exc.value.code == "INVALID_MEDIA"


def test_probe_and_prepare_mp4_and_mkv_keyframes(tmp_path: Path):
    mp4 = tmp_path / "sample.mp4"
    mkv = tmp_path / "sample.mkv"
    _generate_synthetic_video(mp4, audio=True, duration=2.5)
    _generate_synthetic_video(mkv, audio=False, duration=2.0)

    mp4_info = probe.probe_media(mp4)
    assert mp4_info.container == "mp4"
    assert mp4_info.has_audio is True
    assert mp4_info.video_codec == "h264"

    mkv_info = probe.probe_media(mkv)
    assert mkv_info.container == "mkv"
    assert mkv_info.has_audio is False

    prepared = pipeline.prepare_media(mp4, tmp_path / "work-kf", mode="keyframes", max_frames=4, extract_audio=True, compressed_audio=True)
    assert prepared.policy_version == pipeline.POLICY_KEYFRAMES
    assert 1 <= len(prepared.frames) <= 4
    assert all(f.path.is_file() and f.path.stat().st_size > 0 for f in prepared.frames)
    assert prepared.audio is not None
    assert prepared.audio.path.is_file()


def test_unified_contact_sheets_single_pass(tmp_path: Path):
    video = tmp_path / "sheet.mp4"
    _generate_synthetic_video(video, audio=False, duration=3.0)

    prepared = pipeline.prepare_media(video, tmp_path / "work-cs", mode="contact_sheets", extract_audio=False)
    assert prepared.policy_version == pipeline.POLICY_CONTACT_SHEETS
    assert len(prepared.frames) >= 1
    assert len(prepared.frames[0].sampled_seconds) >= 1
    assert prepared.frames[0].path.stat().st_size <= pipeline.MAX_FRAME_BYTES


def test_webvtt_and_subtitle_validation():
    raw_vtt = "WEBVTT\n\n00:00.000 --> 00:01.500\n<b>Hello</b> world\n\n00:01.500 --> 00:03.000\nSecond line\n"
    cues = subtitles.parse_webvtt(raw_vtt, duration=5.0)
    assert cues == [[0.0, 1.5, "Hello world"], [1.5, 3.0, "Second line"]]

    encoded = subtitles.encode_subtitle_document({"language": "en", "segments": [[0.0, 4.0, "Full clip text"]]})
    assert subtitles.parse_subtitle_document(encoded, 5.0) == [[0.0, 4.0, "Full clip text"]]
