"""Run one owner-requested preview in the local worker."""

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
from time import monotonic, sleep, time

from repair.previews import DEFAULT_LOCAL_ROOT, PreviewError, cleanup_managed_preview, open_candidate_preview
from repair.queue_log import queue_event
from repair.storage import StorageError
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


def process_preview(store: VerificationStore, *, local_root: Path = DEFAULT_LOCAL_ROOT) -> bool:
    """Handle a pending preview, returning after it closes or startup fails."""
    request = store.claim()
    if request is None:
        return False
    result = "failed"
    cleaned = False
    try:
        with open_candidate_preview(
            request.investigation_id, local_root=local_root, session_id=request.id,
            expected_digest=request.candidate_digest, expires_at=request.expires_at,
        ) as session:
            try:
                if store.ready(request.id, session.password):
                    check_at = monotonic() + 5
                    failures = 0
                    while store.status(request.id) == "ready" and time() < request.expires_at:
                        if monotonic() >= check_at:
                            failures = 0 if session.healthy() else failures + 1
                            if failures >= 3:
                                break
                            check_at = monotonic() + 5
                        sleep(0.5)
                    if time() >= request.expires_at:
                        result = "expired"
                    elif failures < 3:
                        result = "closed"
                elif store.status(request.id) == "stopping":
                    result = "closed"
            finally:
                store.revoke(request.id)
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
