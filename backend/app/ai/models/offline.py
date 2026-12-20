"""Explicit offline test double for end-to-end demo & automated testing."""

from __future__ import annotations

import hashlib
import math
import time

from app.ai.contracts import (
    AdapterError,
    ModelRequest,
    ModelResponse,
    Observation,
    TokenUsage,
    validate_response,
)


class FakeModelAdapter:
    model_version = "offline-fake-v1"
    adapter_version = "offline-adapter-v1"
    prompt_version = "summary-v1"
    policy_version = "offline-evidence-v1"
    uses_evidence_pipeline = False

    def __init__(self, error_kind: str | None = None):
        self.error_kind = error_kind

    def analyze(self, request: ModelRequest, checkpoint=None, phase=None, *, deadline=None) -> ModelResponse:
        if (
            not isinstance(request, ModelRequest)
            or not math.isfinite(request.duration_seconds)
            or not 0 < request.duration_seconds <= 7200
            or request.language not in ("zh", "en")
            or not math.isfinite(request.timeout_seconds)
            or request.timeout_seconds <= 0
        ):
            raise AdapterError("input")

        if deadline is None:
            deadline = time.monotonic() + request.timeout_seconds

        def check():
            if time.monotonic() > deadline:
                raise AdapterError("timeout")
            if checkpoint is not None and checkpoint() is False:
                raise AdapterError("cancelled")

        hasher = hashlib.sha256()
        observations: list[Observation] = []
        seen_tracks: set[int] = set()
        for frame in request.frames:
            check()
            if not frame.data:
                raise AdapterError("input")
            hasher.update(frame.data)
            if frame.track_index not in seen_tracks:
                observations.append(Observation("visual", min(request.duration_seconds, max(0.0, frame.timestamp_seconds)), "OFFLINE TEST: visual evidence supplied", frame.track_index))
                seen_tracks.add(frame.track_index)

        for track in request.audio_tracks:
            check()
            total = 0
            with track.open_stream() as stream:
                while True:
                    check()
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    total += len(chunk)
            if total > 0:
                observations.append(Observation("audio", min(request.duration_seconds, max(0.0, track.start_seconds)), "OFFLINE TEST: audio evidence supplied", track.track_index))

        for seg in request.transcript:
            hasher.update(seg.text.encode("utf-8", errors="ignore"))

        request_id = "fake-" + hasher.hexdigest()[:32]
        if self.error_kind:
            raise AdapterError(self.error_kind, request_id=request_id)

        language = request.language
        note_style = getattr(request, "note_style", "detailed") or "detailed"
        if language == "zh":
            markdown = (
                "# OFFLINE TEST · 离线测试笔记\n\n"
                "## 1. 证据传递验证\n\n"
                "- **状态**：仅验证证据传递，不代表视频内容理解结果。\n"
                f"- **抽样画面**：已传递 {len(request.frames)} 张画面证据。\n"
                + (f"- **字幕转写**：已传递 {len(request.transcript)} 条字幕。\n" if request.transcript else "")
                + (f"- **音轨信息**：已传递 {len(request.audio_tracks)} 条音轨。\n\n" if request.audio_tracks else "- **音轨信息**：输入没有可用音轨。\n\n")
                + "## 总结与启示\n\n"
                "- 未调用外部模型；当前结果仅用于离线流程验证。"
            )
        else:
            markdown = (
                "# OFFLINE TEST · Synthetic Video Note\n\n"
                "## 1. Evidence Plumbing Check\n\n"
                "- **Status**: Evidence plumbing only; this is not an interpretation of the video.\n"
                f"- **Frames**: Supplied {len(request.frames)} visual evidence frame(s).\n"
                + (f"- **Transcript**: Supplied {len(request.transcript)} transcript cue(s).\n" if request.transcript else "")
                + (f"- **Audio**: Supplied {len(request.audio_tracks)} audio track(s).\n\n" if request.audio_tracks else "- **Audio**: The input has no usable audio track.\n\n")
                + "## Summary and Takeaways\n\n"
                "- No external model was called; this output verifies offline pipeline flow only."
            )
        candidate = {"language": language, "note_style": note_style, "markdown": markdown}
        return validate_response(
            ModelResponse(
                candidate,
                tuple(observations),
                request_id,
                TokenUsage(),
                self.model_version,
                self.adapter_version,
                {language: candidate},
            ),
            request.duration_seconds,
        )
