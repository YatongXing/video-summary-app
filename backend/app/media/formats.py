"""Safe container, codec, extension, and MIME type definitions."""

from __future__ import annotations

SAFE_PROTOCOL_WHITELIST = ("-protocol_whitelist", "file,pipe")

ALLOWED_DEMUXERS = frozenset({
    "mov",
    "mp4",
    "m4a",
    "3gp",
    "3g2",
    "mj2",
    "matroska",
    "webm",
    "avi",
    "flv",
    "mpegts",
})

ALLOWED_VIDEO_CODECS = frozenset({
    "h264",
    "hevc",
    "vp8",
    "vp9",
    "av1",
    "mpeg4",
    "mpeg2video",
})

ALLOWED_AUDIO_CODECS = frozenset({
    "aac",
    "mp3",
    "opus",
    "vorbis",
    "flac",
    "pcm_s16le",
    "pcm_s24le",
    "pcm_f32le",
    "ac3",
    "eac3",
})

SUPPORTED_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".ts", ".m4v")

EXTENSION_BY_DEMUXER: dict[str, str] = {
    "mov": "mov",
    "mp4": "mp4",
    "m4a": "m4a",
    "3gp": "3gp",
    "3g2": "3g2",
    "mj2": "mj2",
    "matroska": "mkv",
    "webm": "webm",
    "avi": "avi",
    "flv": "flv",
    "mpegts": "ts",
}

MIME_BY_EXTENSION: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
    ".flv": "video/x-flv",
    ".ts": "video/mp2t",
    ".m4a": "audio/mp4",
}

SAFE_FORMAT_WHITELIST = (
    "-protocol_whitelist",
    "file,pipe",
    "-format_whitelist",
    ",".join(sorted(ALLOWED_DEMUXERS)),
)


def mime_for_filename(filename: str | None) -> str:
    lower = (filename or "").strip().lower()
    for ext, mime in MIME_BY_EXTENSION.items():
        if lower.endswith(ext):
            return mime
    return "video/mp4"


def container_from_format_names(format_name: str, filename: str | None = None) -> str | None:
    names = {part.strip().lower() for part in (format_name or "").split(",") if part.strip()}
    matched = names & ALLOWED_DEMUXERS
    if not matched:
        return None
    if "matroska" in matched or "webm" in matched:
        if filename and filename.lower().endswith(".webm"):
            return "webm"
        if filename and filename.lower().endswith(".mkv"):
            return "mkv"
        return "webm" if matched == {"webm"} else "mkv"
    if "avi" in matched:
        return "avi"
    if "flv" in matched:
        return "flv"
    if "mpegts" in matched:
        return "ts"
    if "mov" in matched:
        if filename and filename.lower().endswith(".mov"):
            return "mov"
        if filename and filename.lower().endswith(".m4a"):
            return "m4a"
        return "mp4"
    first = next(iter(matched))
    return EXTENSION_BY_DEMUXER.get(first, first)
