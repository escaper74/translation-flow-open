"""One bounded recovery attempt for a local operation after its tool exited."""
import time

from .cancellation import check_cancelled


def retry_reporter(events, *, stage="picture_workflow"):
    def report(step, reason, seconds):
        events.emit("resource_retry", stage=stage, reason=reason, step=step, retry_id=stage,
                    state="waiting" if seconds else "finished", attempt=1, max_attempts=1,
                    delay_seconds=seconds)
    return report


def run_local_step(operation, label, *, process_error, cancelled, on_retry=None):
    # Only the caller's explicit process errors and Windows sharing violations
    # qualify. Configuration, validation, access denial and full disks propagate.
    try:
        return operation()
    except (process_error, OSError) as exc:
        if isinstance(exc, OSError):
            if getattr(exc, "winerror", None) not in (32, 33):
                raise
            reason, seconds = "file_busy", 2
        else:
            reason, seconds = exc.retry_reason, exc.retry_seconds
        first_error = str(exc)

    check_cancelled(cancelled)
    if on_retry:
        on_retry(label, reason, seconds)
    try:
        for _ in range(seconds):
            time.sleep(1)
            check_cancelled(cancelled)
    finally:
        if on_retry:
            on_retry(label, reason, 0)
    check_cancelled(cancelled)
    try:
        return operation()
    except process_error as exc:
        previous = f" 首次异常为 {first_error}" if first_error != str(exc) else ""
        raise type(exc)(f"{label}已自动重试 1 次，仍未完成。{exc}{previous}") from exc
    except OSError as exc:
        if getattr(exc, "winerror", None) not in (32, 33):
            raise
        raise PermissionError(f"{label}已自动重试 1 次，文件仍被占用。{exc}") from exc
