"""Cooperative cancellation scoped to one background operation."""
from contextlib import contextmanager
from contextvars import ContextVar


class OperationCancelled(Exception):
    pass


_event = ContextVar('tracecam_cancel_event', default=None)


def checkpoint():
    event = _event.get()
    if event is not None and event.is_set():
        raise OperationCancelled('Operation cancelled')


@contextmanager
def cancellation_scope(event):
    token = _event.set(event)
    try:
        checkpoint()
        yield
        checkpoint()
    finally:
        _event.reset(token)
