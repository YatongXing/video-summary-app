"""Shared FFmpeg/FFprobe bounded subprocess runner, protocol whitelist, and silence detection."""

import os
import re
import subprocess
import tempfile
import time

from app import maintenance, task_locks

SAFE_MOV_WHITELIST = ("-protocol_whitelist", "file,pipe", "-format_whitelist", "mov")
ASTATS_FILTER = "astats=measure_perchannel=none:measure_overall=Peak_level+RMS_level"


class PreprocessError(Exception):
    def __init__(self, code="PREPROCESS_FAILED", category="INTERNAL"):
        self.code, self.category = code, category
        super().__init__(code)


def check_media_checkpoint(checkpoint) -> None:
    maintenance.ensure_open()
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
    levels = {kind: float(level) for kind, level in stats}
    return levels.get(b"Peak", 0) <= -85 and levels.get(b"RMS", 0) <= -95


def run_media_command(
    command,
    *,
    checkpoint=None,
    timeout=3600,
    check=False,
    capture_output=False,
    stdout=None,
    stderr=None,
    **kwargs,
):
    """Drain output to private temporary files while polling cancellation."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        output = out if capture_output or stdout == subprocess.PIPE else stdout
        errors = err if capture_output or stderr == subprocess.PIPE else stderr
        check_media_checkpoint(checkpoint)
        if os.name != "nt":
            kwargs["pass_fds"] = tuple(set(kwargs.get("pass_fds", ())) | set(task_locks.inherited_fds()))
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
                raise subprocess.CalledProcessError(result.returncode, command)
            return result
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
