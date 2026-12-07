"""Bounded metadata preview with best-effort delivery outside the business thread.

This component performs no authentication or network export. The default sink is
the local application logger. Queue size AND per-record bytes are bounded. Forked
workers replace inherited locks/queues without joining the parent's worker thread.
"""

import logging
import os
import queue
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping

from integrations.agent365.events import SUPPORTED_EVENTS, build_preview
from integrations.agent365.identity import IdentityRegistry

logger = logging.getLogger(__name__)


def log_preview(record: str) -> None:
    logger.info("agent365.local_preview %s", record)


class PreviewObserver:
    _registry: IdentityRegistry
    _capacity: int
    _max_bytes: int
    _max_age: float
    _sink: Callable[[str], None]
    _queue: queue.Queue[tuple[float, str]]
    _lock: threading.Lock
    _stop: threading.Event
    _thread: threading.Thread | None
    _counts: Counter[str]
    _pid: int
    _closed: bool

    def __init__(
        self,
        registry: IdentityRegistry,
        capacity: int = 256,
        max_bytes: int = 8192,
        max_age: float = 60,
        sink: Callable[[str], None] = log_preview,
    ) -> None:
        if capacity < 1 or max_bytes < 1 or max_age <= 0:
            raise ValueError("Preview limits must be positive")
        self._registry = registry
        self._capacity = capacity
        self._max_bytes = max_bytes
        self._max_age = max_age
        self._sink = sink
        self._reset_process_state()

    def _reset_process_state(self) -> None:
        self._queue = queue.Queue(maxsize=self._capacity)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._counts = Counter()
        self._pid = os.getpid()
        self._closed = False

    def after_fork(self) -> None:
        """Called by os.register_at_fork before child requests can race."""
        self._reset_process_state()

    def _count(self, reason: str) -> None:
        with self._lock:
            self._counts[reason] += 1

    def observe(self, event_name: str, app_id: str, tenant_id: str | None, payload: Mapping[str, object]) -> None:
        """Best effort: failures only affect preview counters, never business control flow."""
        try:
            if self._closed or os.getpid() != self._pid:
                return  # No use of potentially inherited locks without an after-fork reset.
            if event_name not in SUPPORTED_EVENTS:
                self._count("unsupported")
                return
            binding = self._registry.resolve(app_id, tenant_id)
            if binding is None:
                self._count("unmapped_or_mismatched")
                return
            record = build_preview(event_name, binding, payload)
            if len(record.encode("utf-8")) > self._max_bytes:
                self._count("oversized")
                return
            with self._lock:
                if self._closed:
                    return
                try:
                    self._queue.put_nowait((time.monotonic(), record))
                except queue.Full:
                    self._counts["queue_full"] += 1
                    return
                self._counts["enqueued"] += 1
                if self._thread is None:
                    thread = threading.Thread(target=self._run, name="agent365-preview", daemon=True)
                    thread.start()
                    self._thread = thread
        except Exception:
            self._count("capture_failed")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                queued_at, record = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                if time.monotonic() - queued_at > self._max_age:
                    self._count("expired")
                elif self._stop.is_set():
                    self._count("shutdown_discarded")
                else:
                    self._sink(record)
                    self._count("delivered")
            except Exception:
                self._count("sink_failed")
            finally:
                self._queue.task_done()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {**self._counts, "queued": self._queue.qsize()}

    def close(self, timeout: float = 1) -> None:
        """Stop with a bounded wait; discard queued preview records rather than replaying them."""
        if os.getpid() != self._pid:
            return
        with self._lock:
            self._closed = True
            self._stop.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0, timeout))
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
                self._count("shutdown_discarded")
            except queue.Empty:
                break
