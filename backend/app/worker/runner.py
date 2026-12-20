"""Multi-slot concurrent PostgreSQL queue worker runner and healthcheck."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from uuid import uuid4

from app.ai.models.registry import (
    available_models,
    build_adapter,
    deepseek_enabled,
    default_model_id,
    resolve_model_alias,
)
from app.core import database, migrations, storage
from app.core.config import get_settings
from app.services import cleanup_service, model_provider_service, task_service
from app.worker import queue as task_queue
from app.worker.pipeline import execute_task

logger = logging.getLogger(__name__)


class WorkerContext:
    def __init__(self, task: dict, worker_id: str):
        self.task = task
        self.id = task["id"]
        self.generation = task["generation"]
        self.worker_id = worker_id
        self.cancelled = threading.Event()
        self.settled = threading.Event()
        self._settle_lock = threading.Lock()

    def checkpoint(self) -> bool:
        if self.cancelled.is_set() or self.settled.is_set():
            return False
        try:
            valid = task_queue.heartbeat(self.id, self.generation, self.worker_id)
        except Exception:
            self.cancelled.set()
            raise
        if not valid:
            self.cancelled.set()
        return valid

    def fenced_write(self, callback):
        if self.cancelled.is_set() or self.settled.is_set():
            raise RuntimeError("Worker attempt is no longer writable")
        try:
            return task_queue.fenced_write(self.id, self.generation, self.worker_id, callback)
        except Exception:
            self.cancelled.set()
            raise

    def set_stage(self, stage: str) -> None:
        if not self.cancelled.is_set() and not self.settled.is_set():
            task_queue.update_stage(self.id, self.generation, self.worker_id, stage)

    def fail(self, category: str = "INTERNAL", code: str = "PROCESSOR_FAILED"):
        with self._settle_lock:
            if self.cancelled.is_set() or self.settled.is_set():
                return None
            result = task_service.fail_task(self.id, self.generation, category, code, owner=self.worker_id)
            self.settled.set()
            return result

    def stop_owned(self, code: str) -> None:
        self.cancelled.set()
        with self._settle_lock:
            if self.settled.is_set():
                return
            try:
                task_service.fail_task(self.id, self.generation, "INTERNAL", code, owner=self.worker_id)
                self.settled.set()
            except Exception:
                logger.warning("Task settlement deferred to lease recovery")


def build_configured_processor():
    settings = get_settings()
    mode = settings.worker_processor_mode
    enabled = settings.model_calls_enabled_raw
    if mode == "disabled" and enabled == "false":
        return None
    if mode == "offline" and enabled == "false":
        if deepseek_enabled():
            raise ValueError("DeepSeek requires external model mode")
        return lambda context: execute_task(context, adapter=None)
    if mode not in ("auto", "real", "qwen") or enabled not in ("auto", "true", "false"):
        raise ValueError("WORKER_PROCESSOR_MODE and MODEL_CALLS_ENABLED do not match")
    if enabled == "false":
        return lambda context: execute_task(context, adapter=None)

    def process(context: WorkerContext):
        # Always attempt dynamic DB resolution first so custom user/admin providers work
        # even when .env has no DASHSCOPE_API_KEY configured.
        try:
            adapter = model_provider_service.build_task_video_adapter(context.task)
        except Exception as exc:
            logger.warning("Failed to build model adapter for task=%s: %s", context.id, type(exc).__name__)
            context.fail("EXTERNAL_UNAVAILABLE", "MODEL_DISABLED")
            return
        if adapter is not None:
            return execute_task(context, adapter=adapter)
        if mode == "auto" and enabled == "auto" and not settings.dashscope_api_key and not model_provider_service.has_any_enabled_provider_with_key():
            return execute_task(context, adapter=None)
        context.fail("EXTERNAL_UNAVAILABLE", "MODEL_DISABLED")

    return process


def _run_slot(slot_name: str, stop_event: threading.Event, processor) -> None:
    settings = get_settings()
    heartbeat_seconds = float(settings.worker_heartbeat_seconds)
    interval = settings.worker_poll_seconds
    while not stop_event.is_set():
        try:
            task = task_queue.claim_next(slot_name)
        except Exception as exc:
            logger.warning("Worker slot=%s queue error: %s", slot_name, type(exc).__name__)
            stop_event.wait(interval)
            continue
        if task is None:
            stop_event.wait(interval)
            continue

        context = WorkerContext(task, slot_name)
        finished = threading.Event()
        failed = threading.Event()

        def execute():
            try:
                processor(context)
            except BaseException:
                failed.set()
            finally:
                finished.set()

        thread = threading.Thread(target=execute, name=f"exec-{slot_name}", daemon=True)
        thread.start()
        next_heartbeat = time.monotonic() + heartbeat_seconds
        while not finished.wait(min(0.2, heartbeat_seconds)):
            if stop_event.is_set():
                context.cancelled.set()
                context.stop_owned("WORKER_STOPPED")
                thread.join(timeout=settings.worker_shutdown_seconds)
                return
            if not context.cancelled.is_set() and not context.settled.is_set() and time.monotonic() >= next_heartbeat:
                try:
                    context.checkpoint()
                except Exception:
                    logger.warning("Heartbeat failed for task=%s", context.id)
                next_heartbeat = time.monotonic() + heartbeat_seconds
        thread.join()
        if not context.cancelled.is_set() and not context.settled.is_set():
            try:
                context.fail("INTERNAL", "PROCESSOR_FAILED" if failed.is_set() else "PROCESSOR_INCOMPLETE")
            except Exception:
                pass


def _maintenance_loop(stop_event: threading.Event) -> None:
    settings = get_settings()
    next_cleanup = 0.0
    while not stop_event.is_set():
        try:
            task_queue.recover_expired_leases()
        except Exception as exc:
            logger.warning("Lease recovery failed: %s", type(exc).__name__)
        if settings.cleanup_enabled and time.monotonic() >= next_cleanup:
            try:
                cleanup_service.run_cleanup_pass()
            except Exception as exc:
                logger.warning("Cleanup pass failed: %s", type(exc).__name__)
            next_cleanup = time.monotonic() + settings.cleanup_poll_seconds
        stop_event.wait(min(5.0, settings.cleanup_poll_seconds))


def main() -> int:
    parser = argparse.ArgumentParser(description="Video Summary App concurrent worker")
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args()
    if args.healthcheck:
        return 0 if database.database_ready() and storage.object_store_ready() else 1

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    if not settings.database_url or not settings.s3_bucket:
        logger.error("DATABASE_URL and S3 storage configuration are required")
        return 1

    migrations.ensure_migrated()
    storage.ensure_bucket()
    settings.work_dir.mkdir(parents=True, exist_ok=True)

    processor = build_configured_processor()
    stop_event = threading.Event()

    def handle_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    maint_thread = threading.Thread(target=_maintenance_loop, args=(stop_event,), name="worker-maint", daemon=True)
    maint_thread.start()

    worker_prefix = f"{os.getenv('HOSTNAME', 'worker')[:32]}-{uuid4().hex[:8]}"
    slots: list[threading.Thread] = []
    if processor is not None:
        logger.info("Starting worker pool prefix=%s concurrency=%d", worker_prefix, settings.worker_concurrency)
        for idx in range(settings.worker_concurrency):
            slot_name = f"{worker_prefix}-{idx}"
            t = threading.Thread(target=_run_slot, args=(slot_name, stop_event, processor), name=f"slot-{idx}", daemon=True)
            t.start()
            slots.append(t)
    else:
        logger.info("Worker running in maintenance-only mode (processor disabled)")

    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        stop_event.set()
        for t in slots:
            t.join(timeout=settings.worker_shutdown_seconds)
        maint_thread.join(timeout=5.0)
        database.close_pool()
    logger.info("Worker stopped cleanly")
    return 0
