"""Run one queued private preview in the local worker."""

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep, time

from repair.previews import DEFAULT_LOCAL_ROOT, PreviewError, cleanup_managed_preview, open_candidate_preview
from repair.queue_log import queue_event
from repair.storage import StorageBusyError, StorageError
from repair.verification import VerificationStore


@contextmanager
def worker_lock(root: Path = DEFAULT_LOCAL_ROOT) -> Iterator[None]:
    """Hold an OS-released lock for the lifetime of the checkout's worker."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / "repair-worker.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StorageError("A repair worker is already running in this checkout.") from None
        yield


class _PreviewStopped(Exception):
    """A shutdown request interrupted preview startup."""


def process_preview(
    store: VerificationStore, *, local_root: Path = DEFAULT_LOCAL_ROOT, stop: Event | None = None,
) -> bool:
    """Handle a pending preview, returning after it closes or startup fails."""
    if stop is not None and stop.is_set():
        return False
    request = store.claim()
    if request is None:
        return False
    result = "failed"
    cleaned = False

    def checkpoint() -> None:
        if stop is not None and stop.is_set():
            raise _PreviewStopped

    try:
        checkpoint()
        with open_candidate_preview(
            request.investigation_id, local_root=local_root, session_id=request.id,
            expected_digest=request.candidate_digest, expires_at=request.expires_at,
            checkpoint=checkpoint if stop is not None else None,
        ) as session:
            try:
                checkpoint()
                if store.ready(request.id, session.password):
                    check_at = monotonic() + 5
                    failures = 0
                    while store.status(request.id) == "ready" and time() < request.expires_at:
                        if monotonic() >= check_at:
                            failures = 0 if session.healthy() else failures + 1
                            if failures >= 3:
                                break
                            check_at = monotonic() + 5
                        if stop is None:
                            sleep(0.5)
                        elif stop.wait(0.5):
                            break
                    if stop is not None and stop.is_set():
                        result = "closed"
                    elif time() >= request.expires_at:
                        result = "expired"
                    elif failures < 3:
                        result = "closed"
                elif store.status(request.id) == "stopping":
                    result = "closed"
            finally:
                store.revoke(request.id)
        cleaned = True
    except _PreviewStopped:
        result = "closed"
        cleaned = True
    except PreviewError as error:
        queue_event("preview.failed", preview_id=request.id, reason=str(error))
    except KeyboardInterrupt:
        result = "closed"
        raise
    finally:
        if cleaned:
            store.finish(request.id, result)
        else:
            # Startup or teardown can fail after a Docker operation succeeded.
            store.revoke(request.id)
            try:
                cleanup_managed_preview(request.id)
            except (OSError, PreviewError) as error:
                queue_event("preview.cleanup_pending", preview_id=request.id, reason=str(error))
            else:
                store.finish(request.id, result)
    return True


def reconcile_previews(store: VerificationStore) -> None:
    """Withdraw credentials and retry cleanup for interrupted sessions."""
    for session_id in store.interrupted_sessions():
        try:
            cleanup_managed_preview(session_id)
        except (OSError, PreviewError) as error:
            queue_event("preview.cleanup_pending", preview_id=session_id, reason=str(error))
        else:
            store.finish(session_id, "closed")


def run_preview_loop(
    store: VerificationStore, stop: Event, *, poll_seconds: float, local_root: Path = DEFAULT_LOCAL_ROOT,
) -> None:
    """Own preview recovery and one active session until the live worker stops."""
    while not stop.is_set():
        try:
            # Recovery runs only between sessions owned by this loop.
            reconcile_previews(store)
            if process_preview(store, local_root=local_root, stop=stop):
                continue
        except StorageBusyError:
            pass
        stop.wait(poll_seconds)
