"""Concurrency tests: the whole point of the shared, file-locked state.

Each scenario runs several threads against the real state layer (file locks +
atomic writes) while the Kubernetes client is a fake.  The fake's ``read_delay``
widens the race window so an unsynchronised implementation would fail reliably.
"""

import json
import threading
import time
from datetime import datetime, timedelta, timezone

from app import state, waker

from tests.helpers import fresh_state_module, make_deployment


def test_concurrent_wake_requests_patch_only_once(fake_api, data_dir):
    fake = fake_api(
        {("ns", "app"): make_deployment(replicas=0, ready_replicas=0)},
        read_delay=0.02,
    )
    results = []
    barrier = threading.Barrier(6)

    def worker():
        barrier.wait()
        results.append(waker.wake_deployment("app", "ns"))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 6
    assert len(fake.patch_calls) == 1
    # Only the claim winner touched the API; everyone else short-circuited.
    assert len(fake.read_calls) == 1
    assert all(result["status"] == "waking" for result in results)
    assert state.get_wake_start("ns", "app") is not None


def test_concurrent_completions_record_duration_once(fake_api, data_dir):
    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=1)})
    state.record_wake_start("ns", "app", _at(0))

    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(waker.check_deployment_status("app", "ns"))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 8
    assert all(result["status"] == "ready" for result in results)
    assert state.get_wake_start("ns", "app") is None

    persisted = _read_state(data_dir)
    assert len(persisted["history"]["ns/app"]) == 1


def test_concurrent_pollers_do_not_pollute_eta(fake_api, data_dir):
    """Every concurrent completion returns the same single duration."""

    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=1)})
    state.record_wake_start("ns", "app", _at(0))

    durations = []
    barrier = threading.Barrier(6)

    def worker():
        barrier.wait()
        durations.append(waker.check_deployment_status("app", "ns")["duration"])

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert durations
    assert set(durations) == {durations[0]}
    assert state.get_eta("ns", "app") == durations[0]


def test_second_wake_after_cooldown_patches_again(fake_api, data_dir):
    fake = fake_api(
        {("ns", "app"): make_deployment(replicas=0, ready_replicas=0)},
        patch_delay=0.0,
    )

    assert waker.wake_deployment("app", "ns")["status"] == "waking"
    assert len(fake.patch_calls) == 1

    # Finish the wake, then rewind the persisted claim beyond the cooldown.
    state.complete_wake("ns", "app")
    with state._state_lock():
        data = state._load_unlocked()
        claimed = datetime.fromisoformat(data["cooldown"]["ns/app"])
        data["cooldown"]["ns/app"] = (claimed - timedelta(seconds=31)).isoformat()
        state._save_unlocked(data)

    fake.deployments[("ns", "app")] = make_deployment(replicas=0, ready_replicas=0)
    assert waker.wake_deployment("app", "ns")["status"] == "waking"
    assert len(fake.patch_calls) == 2


def test_restart_still_sees_cooldown_and_inflight_wake(fake_api, data_dir):
    """A separate module instance (a fresh process) reads the same file state."""

    fake = fake_api({("ns", "app"): make_deployment(replicas=0, ready_replicas=0)})
    assert waker.wake_deployment("app", "ns")["status"] == "waking"
    assert len(fake.patch_calls) == 1

    fresh = fresh_state_module(state.get_state_file(), data_dir, "app_state_restart_c")

    # Cooldown and in-flight wake survive the "restart".
    assert fresh.try_claim_wake("ns", "app", cooldown_seconds=30) is None
    assert fresh.get_wake_start("ns", "app") is not None

    # A completed wake's history survives too.
    fresh.complete_wake("ns", "app")
    assert fresh.get_eta("ns", "app") is not None


def test_lost_claim_is_released_when_patch_fails(fake_api, data_dir):
    fake = fake_api({})  # deployment does not exist -> read raises 404

    result = waker.wake_deployment("app", "ns")
    assert result["status"] == "error"
    assert fake.patch_calls == []

    # The failed attempt must not leave a cooldown behind.
    assert state.try_claim_wake("ns", "app", cooldown_seconds=30) is not None


def test_readers_never_observe_partial_json_during_writes(data_dir):
    """Atomic writes must keep the file parseable while it is being rewritten."""

    stop = threading.Event()
    parse_errors = []

    def writer(index):
        for _ in range(8):
            key = f"svc-{index}"
            state.record_wake_start("ns", key, _at(0))
            state.complete_wake("ns", key, _at(5))

    def reader():
        path = data_dir / "wake-history.json"
        while not stop.is_set():
            try:
                raw = path.read_text(encoding="utf-8")
            except (FileNotFoundError, PermissionError):
                # Windows may transiently refuse a read while os.replace is
                # renaming over the file; that is not a torn document.
                continue
            if not raw:
                continue
            try:
                json.loads(raw)
            except json.JSONDecodeError as exc:  # pragma: no cover - failure path
                parse_errors.append((raw, exc))
            time.sleep(0.002)  # keep the read window short on Windows

    readers = [threading.Thread(target=reader) for _ in range(2)]
    writers = [threading.Thread(target=writer, args=(i,)) for i in range(3)]
    for thread in readers:
        thread.start()
    for thread in writers:
        thread.start()
    for thread in writers:
        thread.join()
    stop.set()
    for thread in readers:
        thread.join()

    assert parse_errors == []
    persisted = _read_state(data_dir)
    assert len(persisted["history"]) == 3


def _at(seconds):
    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)


def _read_state(data_dir):
    return json.loads((data_dir / "wake-history.json").read_text(encoding="utf-8"))
