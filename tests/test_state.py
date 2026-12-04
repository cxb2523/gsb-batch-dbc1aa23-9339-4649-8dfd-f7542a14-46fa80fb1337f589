import json

from app import state

from tests.helpers import fresh_state_module


def test_claim_is_single_within_cooldown(data_dir):
    first = state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(0))
    assert first is not None

    second = state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(10))
    assert second is None
    assert state._load_unlocked()["cooldown"]["ns/app"] == first.isoformat()


def test_claim_allowed_after_cooldown_expires(data_dir):
    state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(0))
    later = state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(31))
    assert later is not None


def test_live_wake_blocks_claim_even_without_cooldown(data_dir):
    state.record_wake_start("ns", "app", _at(0))
    assert state.try_claim_wake("ns", "app", cooldown_seconds=0, now=_at(1)) is None


def test_complete_records_duration_only_once(data_dir):
    state.record_wake_start("ns", "app", _at(0))

    first = state.complete_wake("ns", "app", _at(12))
    assert first == {"recorded": 12.0, "duration": 12.0, "elapsed": 12.0, "eta": 12.0}

    second = state.complete_wake("ns", "app", _at(13))
    assert second["recorded"] is None
    # Later polls still see the previously recorded duration.
    assert second["duration"] == 12.0
    assert second["eta"] == 12.0

    history = _read_state(data_dir)["history"]["ns/app"]
    assert history == [12.0]


def test_complete_without_active_wake_is_a_noop(data_dir):
    assert state.complete_wake("ns", "app", _at(5))["recorded"] is None
    assert state.get_eta("ns", "app") is None


def test_history_keeps_only_latest_ten(data_dir):
    for index in range(12):
        start = _at(index * 100)
        state.record_wake_start("ns", "app", start)
        state.complete_wake("ns", "app", _at(index * 100 + index + 1))

    durations = _read_state(data_dir)["history"]["ns/app"]
    assert len(durations) == 10
    assert durations == [float(value) for value in range(3, 13)]


def test_eta_is_average_and_none_without_history(data_dir):
    assert state.get_eta("ns", "app") is None

    state.record_wake_start("ns", "app", _at(0))
    state.complete_wake("ns", "app", _at(10))
    state.record_wake_start("ns", "app", _at(100))
    state.complete_wake("ns", "app", _at(120))

    assert state.get_eta("ns", "app") == 15.0


def test_corrupt_state_file_falls_back_to_empty(data_dir):
    state_path = data_dir / "wake-history.json"
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{ this is not json", encoding="utf-8")

    assert state.get_eta("ns", "app") is None
    assert state.get_wake_start("ns", "app") is None

    # A subsequent transaction must succeed and replace the corrupt document.
    assert state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(0)) is not None

    persisted = _read_state(data_dir)
    assert persisted["cooldown"]["ns/app"]


def test_corrupt_state_is_rebuilt_and_history_resumes(data_dir):
    state_path = data_dir / "wake-history.json"
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text("garbage after a crash", encoding="utf-8")

    # Corruption loses past history, but the app keeps working: a full wake
    # start -> complete cycle writes a valid document again.
    state.record_wake_start("ns", "app", _at(0))
    duration = state.record_wake_complete("ns", "app", _at(12))

    assert duration == 12.0
    persisted = _read_state(data_dir)
    assert persisted["history"]["ns/app"] == [12.0]
    assert persisted["active"] == {}


def test_partially_valid_state_keeps_good_sections(data_dir):
    state_path = data_dir / "wake-history.json"
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "history": {"ns/app": [5.0, "oops", True, 7.0], "ns/bad": "not-a-list"},
                "active": {"ns/app": "2026-01-01T00:00:00+00:00", "ns/x": 123},
                "cooldown": {"ns/app": "not-a-date"},
            }
        ),
        encoding="utf-8",
    )

    assert state.get_eta("ns", "app") == 6.0  # only numeric 5.0 and 7.0 survive
    assert state.get_wake_start("ns", "app") == _at(0)
    # The live active entry blocks a second patch.
    assert state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(10)) is None

    # Once the wake completes, the malformed cooldown must not be treated as a
    # recent claim (it would otherwise throttle the next wake for 30s).
    state.complete_wake("ns", "app", _at(11))
    assert state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(12)) is not None


def test_truncated_and_empty_files_fall_back(data_dir):
    state_path = data_dir / "wake-history.json"
    data_dir.mkdir(parents=True, exist_ok=True)

    state_path.write_text('{"history": {"ns/app": [3', encoding="utf-8")
    assert state.get_eta("ns", "app") is None

    state_path.write_text("", encoding="utf-8")
    assert state.get_eta("ns", "app") is None

    assert state.record_wake_start("ns", "app", _at(0)) is not None


def test_state_survives_process_restart(data_dir):
    state.record_wake_start("ns", "app", _at(0))
    state.try_claim_wake("ns", "other", cooldown_seconds=30, now=_at(0))
    state.complete_wake("ns", "app", _at(8))

    # A fresh module instance mimics a new gunicorn worker / restarted pod.
    fresh = fresh_state_module(state.get_state_file(), data_dir, "app_state_restart_t")

    assert fresh.get_wake_start("ns", "app") is None
    assert fresh.get_eta("ns", "app") == 8.0
    assert fresh.try_claim_wake("ns", "other", cooldown_seconds=30, now=_at(5)) is None


def test_stale_active_entries_are_cleaned(data_dir):
    state.record_wake_start("ns", "app", _at(0))
    state.record_wake_start("ns", "app", _at(state.STALE_SECONDS + 1))

    # Calling with a later timestamp prunes the stale entry before writing.
    state.record_wake_start("ns", "fresh", _at(state.STALE_SECONDS + 2))
    persisted = _read_state(data_dir)
    assert "ns/app" in persisted["active"]  # replaced, not stale anymore
    assert "ns/fresh" in persisted["active"]


def test_release_claim_allows_retry(data_dir):
    claimed = state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(0))
    assert claimed is not None
    assert state.release_wake_claim("ns", "app", claimed) is True
    assert state.try_claim_wake("ns", "app", cooldown_seconds=30, now=_at(1)) is not None


def test_release_claim_does_not_steal_a_newer_claim(data_dir):
    first = state.try_claim_wake("ns", "app", cooldown_seconds=0, now=_at(0))
    second = state.try_claim_wake("ns", "app", cooldown_seconds=0, now=_at(1))
    assert first is not None and second is not None
    assert state.release_wake_claim("ns", "app", first) is False
    assert state.try_claim_wake("ns", "app", cooldown_seconds=0, now=_at(2)) is not None


def test_status_snapshot_is_consistent(data_dir):
    state.record_wake_start("ns", "app", _at(0))
    state.complete_wake("ns", "app", _at(10))
    state.record_wake_start("ns", "app", _at(100))

    start, eta = state.get_status_snapshot("ns", "app")
    assert start == _at(100)
    assert eta == 10.0


def _at(seconds):
    from datetime import datetime, timedelta, timezone

    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)


def _read_state(data_dir):
    return json.loads((data_dir / "wake-history.json").read_text(encoding="utf-8"))
