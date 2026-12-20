"""Bounded FFmpeg/FFprobe subprocess execution and digital silence detection."""

from __future__ import annotations

import re
import subprocess
import tempfile
import time

ASTATS_FILTER = "astats=measure_perchannel=none:measure_overall=Peak_level+RMS_level"


class PreprocessError(Exception):
    def __init__(self, code: str = "PREPROCESS_FAILED", category: str = "INTERNAL"):
        self.code = code
        self.category = category
        super().__init__(code)


def check_media_checkpoint(checkpoint) -> None:
    if checkpoint is None:
        return
    try:
        if checkpoint() is False:
            raise PreprocessError("PREPROCESS_CANCELLED")
    except PreprocessError:
        raise
    except Exception:
        raise PreprocessError("PREPROCESS_CANCELLED") from None


def is_digital_silence(stderr: bytes) -> bool:
    """Return True when FFmpeg astats reports near-digital-floor peak and RMS over the track."""
    stats = re.findall(rb"astats[^\r\n]*? (Peak|RMS) level dB: (-inf|-?[0-9.]+)", stderr)
    if not stats:
        return False
    levels = {kind: float(level) for kind, level in stats}
    return levels.get(b"Peak", 0.0) <= -85.0 and levels.get(b"RMS", 0.0) <= -95.0


def run_media_command(
    command: list[str],
    *,
    checkpoint=None,
    timeout: float = 1800,
    check: bool = False,
    capture_output: bool = False,
    stdout=None,
    stderr=None,
    **kwargs,
) -> subprocess.CompletedProcess:
    """Execute FFmpeg/FFprobe draining output to private temp files while polling cancellation."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        output = out if capture_output or stdout == subprocess.PIPE else stdout
        errors = err if capture_output or stderr == subprocess.PIPE else stderr
        check_media_checkpoint(checkpoint)
        process = subprocess.Popen(command, stdout=output, stderr=errors, **kwargs)
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                check_media_checkpoint(checkpoint)
                if time.monotonic() >= deadline:
                    raise PreprocessError("PREPROCESS_TIMEOUT")
                time.sleep(0.05)
            check_media_checkpoint(checkpoint)
            out.seek(0)
            err.seek(0)
            result = subprocess.CompletedProcess(
                command,
                process.returncode,
                out.read() if output is out else None,
                err.read() if errors is err else None,
            )
            if check and result.returncode:
                raise subprocess.CalledProcessError(result.returncode, command, result.stdout, result.stderr)
            return result
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
