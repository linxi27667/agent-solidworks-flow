"""Dedicated Single-Threaded Apartment (STA) COM worker with modal dialog timeout guard.

Inspired by `soheil-mp/solidworks-mcp` (dedicated STA thread + DIALOG_BLOCKING timeout guard)
and `hjbaard/SolidWorks-MCP` (`com_worker.py` single COM session affinity).
"""

from __future__ import annotations

import queue
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

T = TypeVar("T")


class ComWorkerError(RuntimeError):
    """Base error raised by the STA COM worker."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class DialogBlockingError(ComWorkerError):
    """Raised when a SolidWorks COM call exceeds its timeout (likely modal dialog)."""

    def __init__(self, op_name: str, timeout_s: float) -> None:
        super().__init__(
            "DIALOG_BLOCKING",
            f"COM operation '{op_name}' timed out after {timeout_s:.1f}s. "
            "A SolidWorks modal dialog or heavy rebuild may be blocking the STA thread.",
        )


@dataclass(slots=True)
class _ComTask:
    op_name: str
    fn: Callable[[], Any]
    done: threading.Event
    result: Any = None
    exc: BaseException | None = None


class STAComWorker:
    """Funnels all SolidWorks COM calls onto one dedicated STA worker thread."""

    def __init__(self, default_timeout_s: float = 15.0) -> None:
        self._default_timeout_s = default_timeout_s
        self._queue: queue.Queue[_ComTask | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._started = False
        self._busy_op: str | None = None

    @property
    def is_running(self) -> bool:
        return self._started and self._thread is not None and self._thread.is_alive()

    @property
    def current_operation(self) -> str | None:
        return self._busy_op

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            ready = threading.Event()
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(ready,),
                name="solidworks-sta-com-worker",
                daemon=True,
            )
            self._thread.start()
            ready.wait(timeout=5.0)
            self._started = True

    def _run_loop(self, ready: threading.Event) -> None:
        pythoncom = None
        if sys.platform == "win32":
            try:
                import pythoncom as _pythoncom

                pythoncom = _pythoncom
                pythoncom.CoInitialize()
            except Exception:
                pythoncom = None

        ready.set()
        try:
            while True:
                task = self._queue.get()
                if task is None:
                    break
                self._busy_op = task.op_name
                try:
                    task.result = task.fn()
                except BaseException as exc:  # noqa: BLE001
                    task.exc = exc
                finally:
                    self._busy_op = None
                    task.done.set()
        finally:
            if pythoncom is not None:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    def call(
        self,
        op_name: str,
        fn: Callable[[], T],
        *,
        timeout_s: float | None = None,
    ) -> T:
        """Execute `fn` on the STA thread and fail loud if blocked."""
        if not self.is_running:
            self.start()
        eff_timeout = timeout_s if timeout_s is not None else self._default_timeout_s
        task = _ComTask(op_name=op_name, fn=fn, done=threading.Event())
        self._queue.put(task)
        if not task.done.wait(timeout=eff_timeout):
            raise DialogBlockingError(op_name, eff_timeout)
        if task.exc is not None:
            if isinstance(task.exc, ComWorkerError):
                raise task.exc
            raise ComWorkerError("COM_CALL_FAILED", f"{op_name} failed: {task.exc}") from task.exc
        return task.result

    def close(self) -> None:
        with self._lock:
            if not self.is_running:
                return
            self._queue.put(None)
            if self._thread is not None:
                self._thread.join(timeout=3.0)
            self._started = False
            self._thread = None
