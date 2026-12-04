"""Testy CleanupRunner — mutex, współdzielenie wyniku, snapshot, anulowanie."""

from __future__ import annotations

import threading
import time

from app.config import RuntimeConfig
from app.runner import CleanupRunner


def _config(**overrides) -> RuntimeConfig:
    base = dict(
        auto_clean=True,
        clean_scope="dangling",
        clean_build_cache=False,
        min_age="0h",
        clean_interval="24h",
        clean_cron=None,
    )
    base.update(overrides)
    return RuntimeConfig(**base)


class BlockingCleanup:
    """Funkcja czyszczenia, która czeka, aż test pozwoli jej skończyć."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.cancel_events = []

    def __call__(self, client, config, data_dir=None, dry_run=False, cancel_event=None):
        self.calls.append(config.model_copy(deep=True))
        self.cancel_events.append(cancel_event)
        self.started.set()
        if cancel_event is not None:
            # Anulowanie kooperatywne: przebieg kończy się, gdy test je zgłosi.
            while not self.release.is_set() and not cancel_event.is_set():
                cancel_event.wait(0.01)
        else:
            self.release.wait(5)
        return {
            "timestamp": "fixed",
            "scope": config.clean_scope,
            "dry_run": dry_run,
            "removed_count": 0,
            "removed": [],
            "reclaimed_bytes": 0,
            "build_cache_reclaimed_bytes": 0,
            "errors": [],
        }


def _run_in_thread(runner, config, results, **kwargs):
    def target():
        try:
            results.append(runner.run(config, **kwargs))
        except BaseException as exc:  # noqa: BLE001
            results.append(exc)

    thread = threading.Thread(target=target)
    thread.start()
    return thread


def test_second_caller_reuses_result_of_running_cleanup():
    cleanup = BlockingCleanup()
    runner = CleanupRunner(object(), cleanup_func=cleanup)

    results = []
    first = _run_in_thread(runner, _config(), results, trigger="manual", wait=True)
    assert cleanup.started.wait(2)

    # Harmonogram zgłasza się w trakcie: nie startuje drugiego przebiegu.
    outcome = runner.run(_config(), trigger="schedule", wait=False)
    assert outcome["status"] == "already_running"
    assert outcome["running"] is True

    # Ręczne żądanie czekające też dostaje wynik tego samego przebiegu.
    second_results = []
    second = _run_in_thread(runner, _config(), second_results, trigger="manual", wait=True)
    cleanup.release.set()
    first.join(5)
    second.join(5)

    assert len(cleanup.calls) == 1                 # tylko jedno czyszczenie
    assert len(results[0]["run_id"]) > 0
    assert second_results[0]["run_id"] == results[0]["run_id"]
    assert second_results[0]["reused_existing"] is True
    assert results[0]["reused_existing"] is False


def test_manual_waiter_gets_summary_owned_by_first_trigger():
    cleanup = BlockingCleanup()
    runner = CleanupRunner(object(), cleanup_func=cleanup)

    results = []
    first = _run_in_thread(runner, _config(), results, trigger="schedule", wait=False)
    assert cleanup.started.wait(2)

    outcome = runner.run(_config(), trigger="manual", wait=False)
    assert outcome["status"] == "already_running"
    assert outcome["trigger"] == "schedule"        # wynik pochodzi z tamtego przebiegu

    cleanup.release.set()
    first.join(5)
    assert results[0]["status"] == "started"
    deadline = time.monotonic() + 5
    while runner.is_running() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert runner.is_running() is False


def test_cleanup_uses_config_snapshot_from_start():
    cleanup = BlockingCleanup()
    runner = CleanupRunner(object(), cleanup_func=cleanup)
    runtime = _config(min_age="168h", clean_scope="dangling")

    results = []
    thread = _run_in_thread(runner, runtime, results, trigger="manual", wait=True)
    assert cleanup.started.wait(2)

    # Zapis ustawień w trakcie nie zmienia trwającego przebiegu.
    runtime.min_age = "1h"
    runtime.clean_scope = "all"
    assert cleanup.calls[0].min_age == "168h"
    assert cleanup.calls[0].clean_scope == "dangling"

    cleanup.release.set()
    thread.join(5)
    assert results[0]["scope"] == "dangling"


def test_deferred_callback_waits_for_running_cleanup():
    cleanup = BlockingCleanup()
    runner = CleanupRunner(object(), cleanup_func=cleanup)
    applied = []

    results = []
    thread = _run_in_thread(runner, _config(), results, trigger="manual", wait=True)
    assert cleanup.started.wait(2)
    assert runner.defer(lambda: applied.append(1)) is True

    time.sleep(0.05)
    assert applied == []                            # nie przerwano przebiegu

    cleanup.release.set()
    thread.join(5)
    assert applied == [1]                            # zastosowane po zakończeniu


def test_defer_runs_immediately_when_idle():
    runner = CleanupRunner(object(), cleanup_func=BlockingCleanup())
    applied = []
    assert runner.defer(lambda: applied.append(1)) is False
    assert applied == [1]


def test_shutdown_cancels_running_cleanup_and_waits():
    cleanup = BlockingCleanup()
    runner = CleanupRunner(object(), cleanup_func=cleanup)

    results = []
    thread = _run_in_thread(runner, _config(), results, trigger="manual", wait=True)
    assert cleanup.started.wait(2)

    started = time.monotonic()
    assert runner.shutdown(timeout=2.0) is True
    assert time.monotonic() - started < 2.0
    thread.join(5)
    assert cleanup.cancel_events[0].is_set()
    assert results[0]["status"] == "completed"
    assert runner.is_running() is False


def test_run_refused_after_shutdown():
    runner = CleanupRunner(object(), cleanup_func=BlockingCleanup())
    runner.shutdown()
    assert runner.run(_config(), trigger="manual", wait=False)["status"] == "closing"


def test_status_reports_running_and_last_run():
    cleanup = BlockingCleanup()
    runner = CleanupRunner(object(), cleanup_func=cleanup)
    assert runner.status()["running"] is False
    assert runner.status()["last_run"] is None

    results = []
    thread = _run_in_thread(runner, _config(), results, trigger="manual", wait=True)
    assert cleanup.started.wait(2)
    status = runner.status()
    assert status["running"] is True
    assert status["trigger"] == "manual"
    assert status["started_at"]
    running_id = status["run_id"]

    cleanup.release.set()
    thread.join(5)

    status = runner.status()
    assert status["running"] is False
    assert status["run_id"] is None
    assert status["last_run"]["run_id"] == running_id
    assert status["last_run"]["removed_count"] == 0


def test_failed_cleanup_is_observable_and_raised():
    def boom(client, config, data_dir=None, dry_run=False, cancel_event=None):
        raise RuntimeError("brak socketu")

    runner = CleanupRunner(object(), cleanup_func=boom)
    try:
        runner.run(_config(), trigger="manual", wait=True)
    except RuntimeError as exc:
        assert str(exc) == "brak socketu"
    else:  # pragma: no cover
        raise AssertionError("oczekiwano wyjątku")

    status = runner.status()
    assert status["running"] is False
    assert status["last_run"]["status"] == "failed"
    assert "brak socketu" in status["last_run"]["error"]
