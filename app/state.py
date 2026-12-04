"""Cross-process wake state, guarded by an on-disk lock file.

The waker runs several gunicorn workers (and may run several replicas), so
per-process dictionaries are not enough to coordinate wake-ups.  All state
lives in a single JSON file under ``DATA_DIR`` and every read-modify-write
transaction is serialised with a lock file:

* POSIX: ``fcntl.flock``
* Windows: ``msvcrt.locking``

Writes are atomic (temporary file + ``os.replace``), so readers never observe
a half-written JSON document.  Because ``active`` and ``cooldown`` are
persisted, a process restart does not lose an in-flight wake or re-enable a
burst of duplicate Kubernetes patches.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

DATA_DIR = os.environ.get("DATA_DIR", "/data")
STATE_FILE = os.path.join(DATA_DIR, "wake-history.json")
MAX_HISTORY = 10
STALE_SECONDS = 300  # An in-flight wake older than 5 minutes is considered stale
COOLDOWN_RETENTION_SECONDS = 24 * 60 * 60  # Prune irrelevant cooldown timestamps
DEFAULT_COOLDOWN_SECONDS = 30.0

# Remember the import-time defaults so tests can override either the
# environment variable or the module attribute after this module is imported.
_INITIAL_DATA_DIR = DATA_DIR
_INITIAL_STATE_FILE = STATE_FILE

_thread_lock = threading.Lock()

try:  # POSIX
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover - platform specific
    fcntl = None  # type: ignore

try:  # Windows
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover - platform specific
    msvcrt = None  # type: ignore


# ---------------------------------------------------------------------------
# Paths


def _data_dir() -> str:
    """Return the effective data directory.

    Supports both styles of test/runtime configuration: setting ``DATA_DIR``
    in the environment after import, or monkeypatching the module attribute.
    """

    if DATA_DIR != _INITIAL_DATA_DIR:
        return DATA_DIR
    return os.environ.get("DATA_DIR", DATA_DIR)


def _state_file() -> str:
    if STATE_FILE != _INITIAL_STATE_FILE:
        return STATE_FILE
    return os.path.join(_data_dir(), "wake-history.json")


def _lock_file() -> str:
    return _state_file() + ".lock"


def get_state_file() -> str:
    """Public accessor for the effective state file path."""

    return _state_file()


# ---------------------------------------------------------------------------
# File locking


def _acquire_file_lock(handle) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return

    if msvcrt is not None:
        # msvcrt byte-range locks are not recursive and the region must exist.
        handle.seek(0)
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"\0")
            handle.flush()
            handle.seek(0)
        deadline = time.monotonic() + 10.0
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for state lock {_lock_file()}")
                time.sleep(0.005)  # pragma: no cover - timing dependent

    # No platform lock available (very unusual); the in-process lock still
    # protects every code path that uses this context manager.
    return


def _release_file_lock(handle) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def _state_lock():
    """Serialise a state transaction between threads and processes.

    The threading lock comes first so that threads in the same worker do not
    have to fight over the OS lock.  The file lock is what makes the
    transaction safe across gunicorn workers and replicas.
    """

    directory = os.path.dirname(_state_file()) or "."
    os.makedirs(directory, exist_ok=True)
    with _thread_lock:
        handle = open(_lock_file(), "a+b")
        try:
            _acquire_file_lock(handle)
            try:
                yield
            finally:
                _release_file_lock(handle)
        finally:
            handle.close()


# ---------------------------------------------------------------------------
# Serialisation


def _now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _now(value).isoformat()


def _parse_dt(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _now(parsed)


def _empty_state() -> dict:
    return {"history": {}, "active": {}, "cooldown": {}}


def _normalize(raw) -> dict:
    """Return a well-formed state dict, tolerating partial/corrupt fields."""

    data = _empty_state()
    if not isinstance(raw, dict):
        return data

    history = raw.get("history")
    if isinstance(history, dict):
        for key, durations in history.items():
            if not isinstance(key, str) or not isinstance(durations, list):
                continue
            values = [
                float(item)
                for item in durations
                if isinstance(item, (int, float)) and not isinstance(item, bool)
            ]
            if values:
                data["history"][key] = values[-MAX_HISTORY:]

    for section in ("active", "cooldown"):
        source = raw.get(section)
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            if isinstance(key, str) and _parse_dt(value) is not None:
                data[section][key] = value

    return data


def _load_unlocked() -> dict:
    """Read the state file.  Must only be called while holding the state lock."""

    path = _state_file()
    deadline = time.monotonic() + 2.0
    while True:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = handle.read()
            break
        except (FileNotFoundError, NotADirectoryError):
            return _empty_state()
        except PermissionError as exc:
            # Windows can refuse a read while another process renames the
            # file.  Retry instead of treating the state as empty.
            if time.monotonic() >= deadline:
                log.warning("Could not read wake state %s: %s", path, exc)
                raise
            time.sleep(0.005)
        except OSError as exc:  # Unreadable file is still usable as "no state"
            log.warning("Could not read wake state %s: %s", path, exc)
            return _empty_state()

    if not payload.strip():
        log.warning("Wake state %s is empty; starting from scratch", path)
        return _empty_state()

    try:
        raw = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        log.warning("Wake state %s is corrupt (%s); starting from scratch", path, exc)
        return _empty_state()

    return _normalize(raw)


def _save_unlocked(data: dict) -> None:
    """Atomically persist state.  Must only be called while holding the lock."""

    path = _state_file()
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".wake-history-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_path, path)
        _fsync_directory(directory)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _replace_with_retry(tmp_path: str, path: str) -> None:
    """Atomically replace ``path`` with ``tmp_path``.

    On Windows a concurrent reader holding the target open can make
    ``os.replace`` fail with ``PermissionError``.  Retrying briefly avoids
    surfacing a transient sharing violation as a hard failure; retries never
    loop forever so a genuinely broken filesystem still errors out.
    """

    if os.name != "nt":
        os.replace(tmp_path, path)
        return

    deadline = time.monotonic() + 2.0
    delay = 0.005
    while True:
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)


def _fsync_directory(directory: str) -> None:
    """Best-effort durability of the rename on POSIX filesystems."""

    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _cleanup(data: dict, now: datetime) -> bool:
    """Drop stale in-flight wakes and ancient cooldown timestamps.

    Returns ``True`` when anything was removed, so callers can avoid rewriting
    the file on read-only-ish paths (for example the 2s status poll).
    """

    removed = False
    for key, value in list(data["active"].items()):
        started = _parse_dt(value)
        if started is None or (now - started).total_seconds() > STALE_SECONDS:
            del data["active"][key]
            removed = True
            log.info("Cleaned stale active wake: %s", key)

    cutoff = now - timedelta(seconds=COOLDOWN_RETENTION_SECONDS)
    for key, value in list(data["cooldown"].items()):
        claimed = _parse_dt(value)
        if claimed is None or claimed < cutoff:
            del data["cooldown"][key]
            removed = True
    return removed


# ---------------------------------------------------------------------------
# Public state API


def try_claim_wake(
    namespace: str,
    name: str,
    cooldown_seconds: float | None = None,
    now: datetime | None = None,
) -> datetime | None:
    """Atomically claim the right to patch this deployment.

    Returns the claim timestamp when the caller should perform the Kubernetes
    patch, or ``None`` when another worker already started/patched the wake.

    A live ``active`` entry always blocks a second patch, even if the cooldown
    has been disabled.  The persisted ``cooldown`` timestamp then throttles
    duplicate patches once the wake has completed.
    """

    key = f"{namespace}/{name}"
    claimed_at = _now(now)
    cooldown = DEFAULT_COOLDOWN_SECONDS if cooldown_seconds is None else float(cooldown_seconds)

    with _state_lock():
        data = _load_unlocked()
        cleaned = _cleanup(data, claimed_at)

        if key in data["active"]:
            log.info("Wake for %s already in progress; not patching again", key)
            if cleaned:
                _save_unlocked(data)
            return None

        last_claim = _parse_dt(data["cooldown"].get(key))
        if last_claim is not None:
            elapsed = (claimed_at - last_claim).total_seconds()
            if elapsed < cooldown:
                log.info("Skipping wake for %s (claimed %.1fs ago)", key, elapsed)
                if cleaned:
                    _save_unlocked(data)
                return None

        data["cooldown"][key] = _iso(claimed_at)
        _save_unlocked(data)
        log.info("Claimed wake for %s", key)
        return claimed_at


def release_wake_claim(
    namespace: str,
    name: str,
    claimed_at: datetime | None = None,
) -> bool:
    """Release a claim whose Kubernetes patch never happened.

    Does nothing when a wake is already in flight, and only removes the
    cooldown entry when it matches the caller's claim (so one failed worker
    cannot erase another worker's newer claim).
    """

    key = f"{namespace}/{name}"

    with _state_lock():
        data = _load_unlocked()
        if key in data["active"]:
            return False

        stored = _parse_dt(data["cooldown"].get(key))
        if stored is None:
            return False
        if claimed_at is not None and stored != _now(claimed_at):
            return False

        del data["cooldown"][key]
        _save_unlocked(data)
        log.info("Released unused wake claim for %s", key)
        return True


def record_wake_start(
    namespace: str,
    name: str,
    started_at: datetime | None = None,
) -> datetime | None:
    """Record the start of a wake exactly once.

    Called after a successful patch.  If a live active entry already exists
    (another worker owns the wake), the existing timestamp is returned and the
    state is left untouched.
    """

    key = f"{namespace}/{name}"
    started = _now(started_at)

    with _state_lock():
        data = _load_unlocked()
        # A stale entry for this very key is an abandoned wake; replacing it
        # is correct.  A live entry (younger than STALE_SECONDS) is preserved
        # because another worker legitimately owns the wake.
        cleaned = _cleanup(data, started)

        existing = _parse_dt(data["active"].get(key))
        if existing is not None:
            log.info("Wake for %s already started; not recording another start", key)
            if cleaned:
                _save_unlocked(data)
            return existing

        data["active"][key] = _iso(started)
        _save_unlocked(data)
        log.info("Recorded wake start for %s", key)
        return started


def record_wake_complete(
    namespace: str,
    name: str,
    completed_at: datetime | None = None,
) -> float | None:
    """Finish an in-flight wake, appending its duration exactly once.

    Returns the duration in seconds, or ``None`` when there is no in-flight
    wake (for example because another worker already completed it).
    """

    return complete_wake(namespace, name, completed_at)["recorded"]


def complete_wake(
    namespace: str,
    name: str,
    completed_at: datetime | None = None,
) -> dict:
    """Complete a wake in a single transaction and return its statistics.

    The duration is appended exactly once: only the worker that pops the
    live ``active`` entry records history.  Later callers (other pollers, or
    the same browser after a redirect) get the most recently recorded
    duration back instead of duplicating the entry.
    """

    key = f"{namespace}/{name}"
    completed = _now(completed_at)

    with _state_lock():
        data = _load_unlocked()
        start = _parse_dt(data["active"].pop(key, None))
        recorded = None

        if start is not None:
            recorded = round(max(0.0, (completed - start).total_seconds()), 1)
            durations = data["history"].get(key, [])
            durations = durations + [recorded]
            data["history"][key] = durations[-MAX_HISTORY:]
            log.info("Wake complete for %s: %.1fs", key, recorded)

        # Persist at least the popped active entry (and any stale cleanup).
        data_changed = _cleanup(data, completed)
        if start is not None or data_changed:
            _save_unlocked(data)

        durations = data["history"].get(key, [])
        eta = round(sum(durations) / len(durations), 1) if durations else None
        return {
            "recorded": recorded,
            "duration": recorded if recorded is not None else (durations[-1] if durations else None),
            "elapsed": recorded,
            "eta": eta,
        }


def get_eta(namespace: str, name: str) -> float | None:
    """Average of the most recent wake durations, or ``None`` with no history."""

    key = f"{namespace}/{name}"
    with _state_lock():
        data = _load_unlocked()
        durations = data["history"].get(key, [])
        if not durations:
            return None
        return round(sum(durations) / len(durations), 1)


def get_wake_start(namespace: str, name: str) -> datetime | None:
    key = f"{namespace}/{name}"
    with _state_lock():
        data = _load_unlocked()
        return _parse_dt(data["active"].get(key))


def get_status_snapshot(namespace: str, name: str) -> tuple[datetime | None, float | None]:
    """Read start time and ETA from one consistent snapshot of the state file."""

    key = f"{namespace}/{name}"
    with _state_lock():
        data = _load_unlocked()
        start = _parse_dt(data["active"].get(key))
        durations = data["history"].get(key, [])
        eta = round(sum(durations) / len(durations), 1) if durations else None
        return start, eta
