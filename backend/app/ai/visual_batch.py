"""Concurrent visual batch planner, cache key builder, and summarizer."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from hashlib import sha256
import json
import logging
import threading
import time

from app.ai.contracts import AdapterError, TokenUsage, validate_response
from app.core.config import get_settings

logger = logging.getLogger(__name__)
VISUAL_CALL_MAX_SECONDS = 300
SYNTHESIS_RESERVE_SECONDS = 150
NO_SPEECH = {
    "zh": "没有可用的语音文字材料，摘要依据采样画面。",
    "en": "No usable speech text was available. The summary uses sampled visuals.",
}


def plan_batches(request, adapter) -> list:
    limit = getattr(adapter, "visual_batch_bytes", adapter.max_summary_bytes)
    frames = request.frames

    def make_batch(start: int, stop: int):
        left = frames[start].timestamp_seconds if start else 0.0
        right = frames[stop].timestamp_seconds if stop < len(frames) else request.duration_seconds
        return replace(
            request,
            frames=frames[start:stop],
            transcript=tuple(
                seg for seg in request.transcript if seg.start_seconds < right and seg.end_seconds > left
            ),
            limitations=(*request.limitations, f"This batch covers {left:g}–{right:g} seconds on the original timeline."),
        )

    batches = []
    start = 0
    while start < len(frames):
        low, high = start + 1, min(len(frames), start + adapter.max_summary_images)
        best = None
        while low <= high:
            stop = (low + high) // 2
            candidate = make_batch(start, stop)
            size = len(adapter.summary_payload(candidate))
            if getattr(adapter, "supports_visual_facts", False) and len(candidate.frames) < len(frames):
                size = max(size, len(adapter.summary_payload(replace(candidate, visual_facts_only=True))))
            if size <= limit:
                best = candidate
                low = stop + 1
            else:
                high = stop - 1
        if best is None:
            raise AdapterError("evidence_budget")
        batches.append(best)
        start += len(best.frames)
    return batches


def _sum_usage(uses: list[TokenUsage], *, known_only: bool = False) -> TokenUsage:
    def total(key: str):
        values = [getattr(usage, key) for usage in uses]
        known = [v for v in values if v is not None]
        return sum(known) if known and (known_only or len(known) == len(values)) else None

    return TokenUsage(*(total(key) for key in ("input_tokens", "output_tokens", "cached_tokens")))


def _compact(batch, response, *, max_chars: int = 6000) -> dict:
    candidate = response.candidate if isinstance(response.candidate, dict) else {}
    markdown = candidate.get("markdown", "")
    return {
        "first_sample": batch.frames[0].sampled_seconds[0],
        "last_sample": batch.frames[-1].sampled_seconds[-1],
        "language": candidate.get("language", batch.language),
        "markdown": markdown[:max_chars],
    }


def _fit_synthesis_request(base_request, summaries: list[dict], adapter):
    final = replace(base_request, batch_summaries=tuple(summaries))
    limit = adapter.max_summary_bytes
    if len(adapter.summary_payload(final)) <= limit:
        return final
    for cap in (4000, 2500, 1500, 800, 400):
        shrunk = tuple(
            {**entry, "markdown": entry["markdown"][:cap]} if "markdown" in entry else entry
            for entry in summaries
        )
        final = replace(base_request, batch_summaries=shrunk)
        if len(adapter.summary_payload(final)) <= limit:
            return final
    raise AdapterError("evidence_budget")


def visual_cache_key(request, adapter, batches) -> str:
    material = {
        "model": getattr(adapter, "model_version", None),
        "adapter": getattr(adapter, "adapter_version", None),
        "prompt": getattr(request, "prompt_version", None),
        "batch_count": len(batches),
        "ranges": [
            [batch.frames[0].sampled_seconds[0], batch.frames[-1].sampled_seconds[-1]]
            for batch in batches
        ],
    }
    return sha256(json.dumps(material, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def summarize_visual(
    request,
    adapter,
    invoke,
    checkpoint,
    *,
    deadline: float,
    cached_batches: dict | None = None,
    on_batch_complete=None,
    max_concurrency: int | None = None,
):
    """Run visual batches with bounded concurrency, checkpointing, and deterministic synthesis."""
    batches = plan_batches(request, adapter)
    if not batches:
        raise AdapterError("visual_too_few")

    concurrency = max(1, max_concurrency or get_settings().visual_batch_concurrency)
    facts_mode = len(batches) > 1 and bool(getattr(adapter, "supports_visual_facts", False))
    cache_key = visual_cache_key(request, adapter, batches) if facts_mode else None
    cached_map = (
        cached_batches.get("batches", {})
        if (
            facts_mode
            and isinstance(cached_batches, dict)
            and cached_batches.get("key") == cache_key
            and isinstance(cached_batches.get("batches"), dict)
        )
        else {}
    )

    state_lock = threading.Lock()
    usages: list[TokenUsage] = []
    results_by_index: dict[int, dict] = {}
    abort_event = threading.Event()

    def run_call(item, number: int):
        if abort_event.is_set():
            raise AdapterError("cancelled")
        checkpoint()
        start = time.monotonic()
        budget = min(deadline - start, item.timeout_seconds, VISUAL_CALL_MAX_SECONDS)
        if item.visual_facts_only:
            budget = min(budget, max(1.0, deadline - start - SYNTHESIS_RESERVE_SECONDS))
        if budget <= 0:
            raise AdapterError("timeout")
        response = invoke(item, start + budget)
        validate_response(response, request.duration_seconds)
        if item.visual_facts_only != (response.visual_facts is not None):
            raise AdapterError("invalid_response")
        with state_lock:
            usages.append(response.usage)
        logger.info(
            "Visual batch request complete call=%d phase=%s ms=%d",
            number,
            "facts" if item.visual_facts_only else "synthesis" if item.batch_summaries else "summary",
            round((time.monotonic() - start) * 1000),
        )
        return response

    pending: list[tuple[int, object]] = []
    for number, item in enumerate(batches, 1):
        first_sample = item.frames[0].sampled_seconds[0]
        last_sample = item.frames[-1].sampled_seconds[-1]
        cached_entry = cached_map.get(str(number)) if facts_mode else None
        if (
            isinstance(cached_entry, dict)
            and cached_entry.get("first_sample") == first_sample
            and cached_entry.get("last_sample") == last_sample
            and isinstance(cached_entry.get("facts"), list)
            and cached_entry["facts"]
        ):
            results_by_index[number] = {
                "first_sample": first_sample,
                "last_sample": last_sample,
                "facts": tuple(cached_entry["facts"]),
            }
        else:
            pending.append((number, item))

    try:
        single_response = None
        if len(batches) == 1 and pending:
            number, item = pending[0]
            single_response = run_call(replace(item, visual_facts_only=False), number)
        elif pending:
            workers = min(concurrency, len(pending))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {
                    pool.submit(run_call, replace(item, visual_facts_only=facts_mode), number): (number, item)
                    for number, item in pending
                }
                for future in as_completed(future_map):
                    number, item = future_map[future]
                    try:
                        response = future.result()
                    except Exception:
                        abort_event.set()
                        raise
                    first_sample = item.frames[0].sampled_seconds[0]
                    last_sample = item.frames[-1].sampled_seconds[-1]
                    if facts_mode:
                        entry = {
                            "first_sample": first_sample,
                            "last_sample": last_sample,
                            "facts": list(response.visual_facts),
                        }
                        with state_lock:
                            results_by_index[number] = {
                                "first_sample": first_sample,
                                "last_sample": last_sample,
                                "facts": response.visual_facts,
                            }
                            if on_batch_complete is not None:
                                on_batch_complete(cache_key, number, entry)
                    else:
                        with state_lock:
                            results_by_index[number] = _compact(item, response)

        if single_response is not None:
            response = single_response
        else:
            summaries = [results_by_index[i] for i in range(1, len(batches) + 1)]
            last_picture = request.frames[-1].sampled_seconds[-1]
            speech_tail = tuple(cue for cue in request.transcript if cue.end_seconds > last_picture) if facts_mode else ()
            base_final = replace(request, frames=(), transcript=speech_tail)
            final = _fit_synthesis_request(base_final, summaries, adapter)
            response = run_call(final, len(batches) + 1)
    except AdapterError as error:
        known = _sum_usage([*usages, error.usage], known_only=True)
        raise AdapterError(error.kind, request_id=error.request_id, usage=known, diagnostic_reason=error.diagnostic_reason or error.kind) from None

    if not request.transcript:
        if isinstance(response.candidate, dict) and "markdown" in response.candidate:
            response.candidate["markdown"] += "\n\n" + NO_SPEECH[request.language]
        if response.localized_candidates:
            for language, output in response.localized_candidates.items():
                if output is not response.candidate and "markdown" in output:
                    output["markdown"] += "\n\n" + NO_SPEECH[language]
    return replace(response, usage=_sum_usage(usages))
