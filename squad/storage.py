"""Server-side filesystem primitives. Keep locks outside exchanged directories."""
import ctypes
import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def clean(path):
    p = Path(path).absolute()
    require(p == p.resolve() and p not in (Path.home(), Path('/')) and
            not p.is_relative_to('/etc') and not p.is_relative_to('/usr') and
            not p.is_relative_to('/sys') and not p.is_relative_to('/proc'), f"unsafe path {p}")
    return p


def separate(*paths):
    for i, p in enumerate(paths):
        for other in paths[i+1:]:
            require(not (p.is_relative_to(other) or other.is_relative_to(p)),
                    f"overlap: {p}, {other}")


@contextmanager
def lock(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def exchange(a, b):
    if not b.exists():
        a.rename(b)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), "atomic directory exchange failed")
