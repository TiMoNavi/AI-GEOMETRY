"""Structured progress events emitted by long-running geometry operations."""

from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
from time import monotonic


_progress_callback = ContextVar("angrid_operation_progress", default=None)


def with_operation_progress(handler):
    """Expose a request-scoped progress callback to nested geometry queries."""
    @wraps(handler)
    def wrapped(*args, **kwargs):
        callback = kwargs.get("progress")
        token = _progress_callback.set(callback if callable(callback) else None)
        try:
            return handler(*args, **kwargs)
        finally:
            _progress_callback.reset(token)

    return wrapped


class OperationEventBuffer(list):
    """Keep the final event sequence while publishing bounded progress batches."""

    batch_size = 512
    minimum_interval = 0.2

    def __init__(self, metadata=None, callback=None, retain=True):
        super().__init__()
        self.metadata = metadata
        self.callback = callback
        self.retain = retain
        self.pending = []
        self.last_publish = monotonic()
        self.published_count = 0

    def append(self, event):
        if self.retain:
            super().append(event)
        self.published_count += 1
        if self.callback is None:
            return
        self.pending.append(event)
        now = monotonic()
        if len(self.pending) >= self.batch_size or now - self.last_publish >= self.minimum_interval:
            self.flush()

    def flush(self):
        if not self.pending or self.callback is None:
            return
        batch, self.pending = self.pending, []
        self.last_publish = monotonic()
        self.callback({"metadata": self.metadata, "event_count": self.published_count,
                       "event": batch[-1], "batch": batch})

    def __deepcopy__(self, memo):
        return deepcopy(list(self), memo)


def operation_event_buffer(metadata=None, *, retain=True):
    callback = _progress_callback.get()
    if not retain and callback is None:
        return None
    return OperationEventBuffer(metadata, callback, retain)
