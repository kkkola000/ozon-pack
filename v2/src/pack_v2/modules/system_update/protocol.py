"""Small, dependency-free protocol shared with the separately installed updater."""

import fcntl
import json
import os
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

BRANCH = "refactor/modular-architecture"
REMOTE = "https://github.com/kkkola000/ozon-pack.git"
DEFAULT_STATE = Path("/var/lib/ozon-pack-v2/update/requests")
BUSY = {"queued", "running"}


def now():
    return datetime.now(timezone.utc).isoformat()


def read(directory):
    with (Path(directory) / "status.json").open() as source:
        raw = source.read(131073)
    if len(raw) > 131072:
        raise ValueError("Update state exceeds the protocol limit")
    state = json.loads(raw)
    if not isinstance(state, dict) or state.get("protocol") != 1:
        raise ValueError("Unsupported update state")
    if state.get("status") not in {"idle", "queued", "running", "succeeded", "failed"}:
        raise ValueError("Unsupported update status")
    return state


def write(path, value):
    path = Path(path)
    raw = json.dumps(value, ensure_ascii=False).encode()
    if len(raw) > 131072:
        raise ValueError("Update state exceeds the protocol limit")
    descriptor, temporary = tempfile.mkstemp(prefix=".update-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as target:
            os.fchmod(descriptor, 0o660)
            target.write(raw)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def locked(path, *, exclusive=True, blocking=False):
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o660), "a+") as descriptor:
        try:
            fcntl.flock(
                descriptor,
                (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB),
            )
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)


def reconcile(directory, state):
    """Called under request.lock; an absent process must never look permanently busy."""
    if state.get("status") not in BUSY:
        return state
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(state["requested_at"])).total_seconds()
    if age < (60 if state["status"] == "queued" else 10):
        return state
    with locked(Path(directory) / "runner.lock") as available:
        if not available:
            return state
        state.update(
            status="failed", finished_at=now(), message="Служба обновления не запустилась или была прервана."
        )
        state["maintenance"] = not state.get("safe_to_resume", True)
        write(Path(directory) / "status.json", state)
    return state


@contextmanager
def runtime_guard(directory):
    """No database connection is held while a request/job owns this shared file lock."""
    if directory is None:
        yield True
        return
    with ExitStack() as stack:
        try:
            acquired = stack.enter_context(locked(Path(directory) / "runtime.lock", exclusive=False))
            allowed = acquired and not read(directory).get("maintenance", False)
        except (OSError, ValueError, KeyError):
            allowed = False
        # Denied work must not keep a shared lock while the worker sleeps or an
        # HTTP 503 is sent. Only an operation that is actually allowed to run
        # participates in draining before the updater switches code.
        if not allowed:
            stack.close()
        yield allowed
