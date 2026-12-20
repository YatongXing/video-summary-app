"""Clean v2 single-language pure Markdown note contract and sanitizer."""

from __future__ import annotations

from copy import deepcopy
import json
import math
import re

from app.ai.prompts import VALID_LANGUAGES, VALID_NOTE_STYLES, language_label, style_label

_INLINE_CODE_SPLIT = re.compile(r"(`+[^`\n]*?`+)")
_LINK_OR_IMAGE = re.compile(r"(!?)\[([^\]\n]+)\]\(([^)\n]+)\)")


class OutputError(ValueError):
    def __init__(self, reason: str = "fields"):
        self.reason = reason
        super().__init__("Model output does not satisfy the result contract")


def _keys(value, expected) -> None:
    if not isinstance(value, dict) or set(value) != set(expected):
        raise OutputError()


def _text(value) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise OutputError()
    return value


def _number(value, maximum: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= maximum
        or not math.isfinite(value)
    ):
        raise OutputError("timestamp")
    return float(value)


def _duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise OutputError()
        result[key] = value
    return result


def parse_json_candidate(value):
    if not isinstance(value, str):
        return deepcopy(value)

    def parse(raw: str):
        return json.loads(
            raw,
            object_pairs_hook=_duplicates,
            parse_constant=lambda _: (_ for _ in ()).throw(OutputError()),
        )

    try:
        return parse(value)
    except (ValueError, TypeError, RecursionError):
        pass
    match = re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\s*", value, re.DOTALL)
    if match:
        try:
            return parse(match.group(1))
        except (ValueError, TypeError, RecursionError):
            pass
    raise OutputError()


def markdown_escape(text: str) -> str:
    cleaned = "\n".join(line.strip() for line in text.strip().splitlines())
    cleaned = re.sub(r"([\\\x60*_\[\]<>#~|&])", r"\\\1", cleaned)
    return re.sub(
        r"^(?:([-+=])|(\d+)([.)])(?=\s))",
        lambda m: "\\" + m[1] if m[1] else m[2] + "\\" + m[3],
        cleaned,
        flags=re.MULTILINE,
    )


def _strip_outer_markdown_fence(text: str) -> str:
    lines = text.split("\n")
    if len(lines) < 3:
        return text
    first, last = lines[0].strip(), lines[-1].strip()
    if last != "```":
        return text
    if re.fullmatch(r"```(?:markdown|md)", first, re.IGNORECASE):
        return "\n".join(lines[1:-1]).strip()
    if first == "```":
        middle = lines[1:-1]
        if not any(line.strip().startswith("```") for line in middle):
            return "\n".join(middle).strip()
    return text


def _sanitize_markdown_segment(segment: str) -> str:
    def _clean_link(match: re.Match[str]) -> str:
        bang, label, target = match.group(1), match.group(2), match.group(3).strip()
        url_part = target.split(None, 1)[0].strip("<>")
        if re.match(r"^https?://", url_part, re.IGNORECASE):
            return match.group(0)
        return f"[{label}]" if bang else label

    segment = _LINK_OR_IMAGE.sub(_clean_link, segment)
    return re.sub(r"<(?=[!/a-zA-Z?])", "&lt;", segment)


def sanitize_note_markdown(raw: str) -> str:
    if not isinstance(raw, str) or "\x00" in raw:
        raise OutputError("markdown")
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise OutputError("markdown")
    text = _strip_outer_markdown_fence(text)
    cleaned_lines: list[str] = []
    fence_marker: str | None = None
    for line in text.split("\n"):
        stripped = line.lstrip()
        if fence_marker is None:
            match = re.match(r"^(`{3,}|~{3,})", stripped)
            if match:
                fence_marker = match.group(1)[0] * len(match.group(1))
                cleaned_lines.append(line)
                continue
            parts = _INLINE_CODE_SPLIT.split(line)
            for idx in range(0, len(parts), 2):
                parts[idx] = _sanitize_markdown_segment(parts[idx])
            cleaned_lines.append("".join(parts))
        else:
            cleaned_lines.append(line)
            if re.match(rf"^{re.escape(fence_marker[0])}{{{len(fence_marker)},}}\s*$", stripped):
                fence_marker = None
    cleaned = "\n".join(cleaned_lines).strip()
    if not cleaned:
        raise OutputError("markdown")
    return cleaned


def validate_note_export(document: dict) -> dict:
    _keys(document, ("schema_version", "video", "language", "note_style", "markdown"))
    if document["schema_version"] != "2.0":
        raise OutputError()
    if document["language"] not in VALID_LANGUAGES:
        raise OutputError("language")
    if document["note_style"] not in VALID_NOTE_STYLES:
        raise OutputError()
    video = document["video"]
    _keys(video, ("filename", "duration_seconds"))
    name = _text(video["filename"])
    if name in (".", "..") or any(ch in name for ch in ("/", "\\", ":", "?", "\r", "\n")):
        raise OutputError()
    duration = _number(video["duration_seconds"], 7200)
    if duration <= 0:
        raise OutputError()
    markdown = sanitize_note_markdown(document["markdown"])
    return {
        "schema_version": "2.0",
        "video": {"filename": name, "duration_seconds": duration},
        "language": document["language"],
        "note_style": document["note_style"],
        "markdown": markdown,
    }


def _format_duration_hms(duration_seconds: float) -> str:
    total = max(0, int(round(duration_seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def render_note_markdown(result: dict) -> str:
    language = result["language"]
    note_style = result["note_style"]
    filename = markdown_escape(" ".join(str(result.get("filename") or "video").split()))
    duration_text = _format_duration_hms(float(result.get("duration_seconds") or 0))
    lang_text = language_label(language, "zh") if language == "zh" else language_label(language, "en")
    style_text = style_label(note_style, language)

    if language == "zh":
        lines = [
            f"- **视频名称**：{filename}",
            f"- **视频时长**：{duration_text}",
            f"- **输出语言**：{lang_text}",
            f"- **笔记风格**：{style_text}",
        ]
    else:
        lines = [
            f"- **Video**: {filename}",
            f"- **Duration**: {duration_text}",
            f"- **Language**: {lang_text}",
            f"- **Style**: {style_text}",
        ]
    if result.get("evidence"):
        label = "**证据来源**" if language == "zh" else "**Evidence**"
        lines.append(f"- {label}: {markdown_escape(str(result['evidence']))}")
    lines.extend(["", "---", "", sanitize_note_markdown(result["markdown"])])
    return "\n".join(lines) + "\n"
