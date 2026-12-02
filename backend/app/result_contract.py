"""Pure bilingual summary JSON parsing, 1.0 contract validation, and Markdown rendering."""

from copy import deepcopy
import json
import math
import os
import re


class OutputError(ValueError):
    def __init__(self, reason="fields"):
        self.reason = reason
        super().__init__("Model output does not satisfy the result contract")


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise OutputError()


def _text(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise OutputError()
    return value


def _number(value, maximum):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= maximum
        or not math.isfinite(value)
    ):
        raise OutputError("timestamp")
    return value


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

    def parse(raw):
        return json.loads(
            raw,
            object_pairs_hook=_duplicates,
            parse_constant=lambda _: (_ for _ in ()).throw(OutputError()),
        )

    try:
        return parse(value)
    except (ValueError, TypeError, RecursionError):
        pass
    # One optional local repair: unwrap a whole fenced JSON document. Never
    # discard fields, reorder events, infer missing text or call a model again.
    attempts = int(os.getenv("OUTPUT_REPAIR_ATTEMPTS", "1"))
    if attempts not in (0, 1):
        raise OutputError()
    if attempts:
        match = re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\s*", value, re.DOTALL)
        if match:
            try:
                return parse(match.group(1))
            except (ValueError, TypeError, RecursionError):
                pass
    raise OutputError()


def validate_export(document):
    _keys(document, ("schema_version", "video", "language", "summary", "key_events"))
    if document["schema_version"] != "1.0" or document["language"] not in ("zh", "en"):
        raise OutputError()
    video = document["video"]
    _keys(video, ("filename", "duration_seconds"))
    name = _text(video["filename"])
    if name in (".", "..") or any(ch in name for ch in ("/", "\\", ":", "?", "\r", "\n")):
        raise OutputError()
    duration = _number(video["duration_seconds"], 7200)
    if duration <= 0:
        raise OutputError()
    _text(document["summary"])
    events = document["key_events"]
    if not isinstance(events, list):
        raise OutputError()
    previous = -1
    for event in events:
        _keys(event, ("timestamp_seconds", "title", "description"))
        stamp = _number(event["timestamp_seconds"], duration)
        if stamp < previous:
            raise OutputError("timestamp")
        previous = stamp
        _text(event["title"])
        _text(event["description"])
    return document


def validate_output(candidate, filename, duration, language):
    candidate = parse_json_candidate(candidate)
    _keys(candidate, ("language", "summary", "key_events", "overview", "points", "chapters", "limitations"))
    if candidate["language"] != language or language not in ("zh", "en"):
        raise OutputError("language")
    document = validate_export(
        {
            "schema_version": "1.0",
            "video": {"filename": filename, "duration_seconds": float(duration)},
            "language": language,
            "summary": candidate["summary"],
            "key_events": candidate["key_events"],
        }
    )
    _text(candidate["overview"])
    points = candidate["points"]
    if not isinstance(points, list) or not 3 <= len(points) <= 7:
        raise OutputError()
    for item in points:
        _text(item)
    limitations = candidate["limitations"]
    if not isinstance(limitations, list):
        raise OutputError()
    for item in limitations:
        _text(item)
    if len(document["key_events"]) < 3 and not limitations:
        raise OutputError()
    chapters = candidate["chapters"]
    if not isinstance(chapters, list) or not chapters:
        raise OutputError()
    previous = -1
    for chapter in chapters:
        _keys(chapter, ("timestamp_seconds", "title"))
        stamp = _number(chapter["timestamp_seconds"], float(duration))
        if stamp < previous:
            raise OutputError("timestamp")
        previous = stamp
        _text(chapter["title"])
    return {
        "export": document,
        "presentation": {key: candidate[key] for key in ("overview", "points", "chapters", "limitations")},
    }


def markdown_escape(text: str) -> str:
    # Stored prose is plain text in the UI. Keep it from introducing markup or resources.
    text = "\n".join(line.strip() for line in text.strip().splitlines())
    text = re.sub(r"([\\\x60*_\[\]<>#~|&])", r"\\\1", text)
    return re.sub(
        r"^(?:([-+=])|(\d+)([.)])(?=\s))",
        lambda m: "\\" + m[1] if m[1] else m[2] + "\\" + m[3],
        text,
        flags=re.MULTILINE,
    )


def render_markdown(result: dict, language: str) -> str:
    summary_heading, chapters_heading = ("摘要", "章节") if language == "zh" else ("Summary", "Chapters")
    lines = [f"## {summary_heading}", ""]
    if result.get("evidence"):
        lines.extend([markdown_escape(result["evidence"]), ""])
    lines.extend([markdown_escape(result["export"]["summary"]), "", f"## {chapters_heading}", ""])
    for chapter in result["presentation"]["chapters"]:
        hours, remainder = divmod(int(chapter["timestamp_seconds"]), 3600)
        minutes, seconds = divmod(remainder, 60)
        title = markdown_escape(" ".join(chapter["title"].split()))
        lines.append(f"- {hours:02d}:{minutes:02d}:{seconds:02d} {title}")
    return "\n".join(lines) + "\n"


def _strip_outer_markdown_fence(text: str) -> str:
    lines = text.split("\n")
    if len(lines) < 3:
        return text
    first = lines[0].strip()
    last = lines[-1].strip()
    if last != "```":
        return text
    if re.fullmatch(r"```(?:markdown|md)", first, re.IGNORECASE):
        return "\n".join(lines[1:-1]).strip()
    if first == "```":
        middle = lines[1:-1]
        if not any(line.strip().startswith("```") for line in middle):
            return "\n".join(middle).strip()
    return text


_INLINE_CODE_SPLIT = re.compile(r"(`+[^`\n]*?`+)")
_LINK_OR_IMAGE = re.compile(r"(!?)\[([^\]\n]+)\]\(([^)\n]+)\)")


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
    """Validate and sanitize a native Markdown note while preserving safe Markdown formatting."""
    if not isinstance(raw, str) or "\x00" in raw:
        raise OutputError("markdown")
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise OutputError("markdown")
    text = _strip_outer_markdown_fence(text)
    lines = text.split("\n")
    cleaned_lines: list[str] = []
    fence_marker: str | None = None
    for line in lines:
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
    """Validate schema_version 2.0 single-language pure Markdown note export document."""
    from app.note_prompts import VALID_LANGUAGES, VALID_NOTE_STYLES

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
        "video": {"filename": name, "duration_seconds": float(duration)},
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
    """Render exported .md with lightweight metadata header + sanitized native Markdown note (no subtitles)."""
    from app.note_prompts import language_label, style_label

    language = result["language"]
    note_style = result["note_style"]
    filename = markdown_escape(" ".join(str(result.get("filename") or "video").split()))
    duration_text = _format_duration_hms(float(result.get("duration_seconds") or 0))
    lang_text = language_label(language, "zh") if language == "zh" else f"{language_label(language, 'zh')} ({language_label(language, 'en')})"
    style_text = style_label(note_style, "zh") if language == "zh" else style_label(note_style, "en")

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
            f"- **Language**: {language_label(language, 'en')}",
            f"- **Style**: {style_text}",
        ]
    if result.get("evidence"):
        label = "**证据来源**" if language == "zh" else "**Evidence**"
        lines.append(f"- {label}: {markdown_escape(str(result['evidence']))}")
    lines.extend(["", "---", "", sanitize_note_markdown(result["markdown"])])
    return "\n".join(lines) + "\n"


def render_legacy_markdown(result: dict, language: str) -> str:
    """Read-only plain-text fallback Markdown export for legacy 1.0 tasks (no chapters)."""
    heading = "摘要" if language == "zh" else "Summary"
    lines = [f"## {heading}", ""]
    if result.get("evidence"):
        lines.extend([markdown_escape(result["evidence"]), ""])
    lines.append(markdown_escape(result["summary"]))
    return "\n".join(lines) + "\n"
