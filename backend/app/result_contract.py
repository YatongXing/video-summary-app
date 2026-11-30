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
