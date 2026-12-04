"""Testy trybu konsolowego: czyszczenie przy starcie (RUN_ON_START)."""

from __future__ import annotations

import app.console as console
from app.config import RuntimeConfig, Settings
from tests.conftest import FakeDockerClient


class _FakeScheduler:
    def __init__(self, job, timezone=None):
        self.job = job

    def start(self, runtime):
        pass

    def next_run(self):
        return None

    def shutdown(self):
        pass


class _ImmediateEvent:
    def set(self):
        pass

    def wait(self, _timeout=None):
        return True          # kończy pętlę demona od razu


def _run(monkeypatch, tmp_path, **env):
    calls = []

    class _RecordingRunner:
        def __init__(self, client, data_dir=None):
            pass

        def run(self, runtime, trigger="manual", *, wait=True, dry_run=False):
            calls.append(trigger)
            return {"removed_count": 0}

        def shutdown(self, timeout=5.0):
            pass

    monkeypatch.setattr(console, "CleanupScheduler", _FakeScheduler)
    monkeypatch.setattr(console, "CleanupRunner", _RecordingRunner)
    monkeypatch.setattr(console.threading, "Event", _ImmediateEvent)
    settings = Settings(mode="console", data_dir=str(tmp_path), **env)
    console.run_console(settings, RuntimeConfig.from_settings(settings), docker_client=FakeDockerClient())
    return calls


def test_cleanup_runs_on_start_by_default(monkeypatch, tmp_path):
    assert _run(monkeypatch, tmp_path) == ["start"]


def test_run_on_start_false_skips_initial_cleanup(monkeypatch, tmp_path):
    assert _run(monkeypatch, tmp_path, run_on_start=False) == []


def test_run_on_start_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("RUN_ON_START", "false")
    assert Settings().run_on_start is False
