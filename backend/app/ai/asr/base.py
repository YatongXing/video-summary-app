"""ASR adapter protocol and shared timeout constant."""

from __future__ import annotations

from typing import Callable, Protocol

from app.ai.contracts import TranscriptSegment

ASR_SECONDS = 600


class AsrAdapter(Protocol):
    model_version: str

    def upload_audio(self, path, checkpoint: Callable[[], bool]) -> str: ...

    def transcribe(
        self,
        audio_url: str,
        audio,
        duration: float,
        checkpoint: Callable[[], bool],
        phase: Callable[..., None],
    ) -> tuple[TranscriptSegment, ...]: ...
