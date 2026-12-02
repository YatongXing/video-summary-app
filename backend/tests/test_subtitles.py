"""Unit and synthetic media tests for embedded subtitle extraction and WebVTT parsing."""

from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app import subtitles
from app.maintenance import MaintenanceClosed
from app.media_exec import PreprocessError
from app.model_adapter import TranscriptSegment


def test_parse_webvtt_cleans_tags_clamps_and_orders():
    vtt = (
        "\ufeffWEBVTT\n\n"
        "NOTE comment block\nwith second line\n\n"
        "1\n"
        "00:00:01.200 --> 00:00:03.500 align:start position:0%\n"
        "<c.color>First</c> &amp; <b>second</b>\nline\n\n"
        "00:02.000 --> 00:04.000\n"
        "Overlap starts earlier\n\n"
        "00:04.500 --> 00:04.500\n"
        "Zero length dropped\n\n"
        "00:08.000 --> 00:12.000\n"
        "Clamped at duration\n\n"
        "00:15.000 --> 00:18.000\n"
        "Past duration dropped\n"
    )
    cues = subtitles.parse_webvtt(vtt, 10.0)
    assert cues == (
        TranscriptSegment(1.2, 3.5, "First & second line"),
        TranscriptSegment(2.0, 4.0, "Overlap starts earlier"),
        TranscriptSegment(8.0, 10.0, "Clamped at duration"),
    )


def test_parse_webvtt_rejects_empty_or_invalid_duration():
    assert subtitles.parse_webvtt("WEBVTT\n\n", 10.0) == ()
    assert subtitles.parse_webvtt("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhi\n", 0.0) == ()
    assert subtitles.parse_webvtt("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhi\n", float("nan")) == ()


def test_extract_embedded_subtitles_selects_first_text_track(monkeypatch, tmp_path):
    media = tmp_path / "video.mp4"
    media.write_bytes(b"synthetic")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if "ffprobe" in command[0]:
            payload = {
                "streams": [
                    {"index": 0, "codec_type": "video", "codec_name": "h264"},
                    {"index": 1, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"},
                    {"index": 2, "codec_type": "subtitle", "codec_name": "mov_text"},
                ]
            }
            return SimpleNamespace(stdout=json.dumps(payload).encode(), stderr=b"", returncode=0)
        assert "0:s:1" in command
        return SimpleNamespace(
            stdout=b"WEBVTT\n\n00:00:00.500 --> 00:00:02.000\nHello world\n",
            stderr=b"",
            returncode=0,
        )

    monkeypatch.setattr(subtitles, "run_media_command", fake_run)
    cues = subtitles.extract_embedded_subtitles(media, 10.0)
    assert cues == (TranscriptSegment(0.5, 2.0, "Hello world"),)
    assert len(calls) == 2


def test_extract_embedded_subtitles_soft_fails_and_propagates_cancel_or_maintenance(monkeypatch, tmp_path):
    media = tmp_path / "video.mp4"
    media.write_bytes(b"synthetic")

    def no_text(command, **kwargs):
        payload = {"streams": [{"index": 1, "codec_type": "subtitle", "codec_name": "dvd_subtitle"}]}
        return SimpleNamespace(stdout=json.dumps(payload).encode(), stderr=b"", returncode=0)

    monkeypatch.setattr(subtitles, "run_media_command", no_text)
    assert subtitles.extract_embedded_subtitles(media, 10.0) == ()

    def probe_error(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subtitles, "run_media_command", probe_error)
    assert subtitles.extract_embedded_subtitles(media, 10.0) == ()

    def cancelled(command, **kwargs):
        raise PreprocessError("PREPROCESS_CANCELLED")

    monkeypatch.setattr(subtitles, "run_media_command", cancelled)
    with pytest.raises(PreprocessError):
        subtitles.extract_embedded_subtitles(media, 10.0)

    def closed(command, **kwargs):
        raise MaintenanceClosed("closed")

    monkeypatch.setattr(subtitles, "run_media_command", closed)
    with pytest.raises(MaintenanceClosed):
        subtitles.extract_embedded_subtitles(media, 10.0)


def test_extract_embedded_subtitles_from_real_synthetic_mp4(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and FFprobe required")
    srt = tmp_path / "track.srt"
    srt.write_text("1\n00:00:00,200 --> 00:00:01,500\nSynthetic cue\n", encoding="utf-8")
    with_sub = tmp_path / "with_sub.mp4"
    no_sub = tmp_path / "no_sub.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=32x32:r=5:d=2",
            "-i",
            str(srt),
            "-c:v",
            "libx264",
            "-c:s",
            "mov_text",
            "-shortest",
            str(with_sub),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=32x32:r=5:d=2",
            "-c:v",
            "libx264",
            str(no_sub),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    cues = subtitles.extract_embedded_subtitles(with_sub, 2.0)
    assert len(cues) == 1
    assert cues[0].text == "Synthetic cue"
    assert 0.0 <= cues[0].start_seconds < cues[0].end_seconds <= 2.0
    assert subtitles.extract_embedded_subtitles(no_sub, 2.0) == ()
