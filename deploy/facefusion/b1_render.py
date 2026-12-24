"""Child-side render progress on a private inherited datagram socket."""
import functools
import fcntl
import os
import socket
import threading
import time

_fd = os.environ.pop("B1_RENDER_FD", None)
_channel = socket.socket(fileno=int(_fd)) if _fd else None
if _channel:
    _channel.set_inheritable(False)
    _channel.setblocking(False)
_lock = threading.Lock()
_count = 0
_last = 0.0


def _report(delta=0):
    global _count, _last
    with _lock:
        _count += delta
        now = time.monotonic()
        if _channel is None or (not delta and (not _count or now - _last < 5)):
            return
        try:
            _channel.send(str(_count).encode("ascii"))
            _last = now
        except OSError:
            # Progress must not block a render. Missing evidence cannot renew a lease.
            pass


def track_job(run):
    @functools.wraps(run)
    def tracked(*args, **kwargs):
        fd = os.open("/data/output", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if _channel else None
        try:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_SH)
            _report(1)
            try:
                return run(*args, **kwargs)
            finally:
                _report(-1)
        finally:
            if fd is not None:
                os.close(fd)
    return tracked


def progress():
    _report()


def preview_path(path):
    """Keep durable output private; Gradio accepts a copy in its own cache."""
    from pathlib import Path
    result = Path(path)
    if result.parent != Path("/data/output") or result.is_symlink():
        return path
    from gradio.processing_utils import save_file_to_cache
    from gradio.utils import get_upload_folder
    return save_file_to_cache(result, get_upload_folder())
