"""Testy endpointów panelu WWW (TestClient + atrapa Dockera)."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.config import RuntimeConfig, Settings
from app.docker_client import DockerUnavailableError
from app.web.app import create_app

from .conftest import FakeDockerClient, make_image


class UnavailableClient(FakeDockerClient):
    def list_unused_images(self, scope="dangling"):
        raise DockerUnavailableError("Brak /var/run/docker.sock")


class SlowFakeDockerClient(FakeDockerClient):
    """Usuwa pierwszy obraz i czeka, aż test zwolni resztę przebiegu."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = threading.Event()
        self.release = threading.Event()

    def remove_image(self, image_id: str, force: bool = False) -> None:
        self.started.set()
        self.release.wait(5)
        super().remove_image(image_id, force=force)


def test_api_images_returns_503_when_docker_unavailable(tmp_path):
    settings = Settings(mode="web", data_dir=str(tmp_path))
    runtime = RuntimeConfig.from_settings(settings)
    app = create_app(settings, runtime, docker_client=UnavailableClient())
    with TestClient(app) as client:
        res = client.get("/api/images")
    assert res.status_code == 503
    assert "docker.sock" in res.json()["detail"]


def build_client(tmp_path, settings_kwargs=None, images=None):
    settings = Settings(mode="web", data_dir=str(tmp_path), **(settings_kwargs or {}))
    runtime = RuntimeConfig.from_settings(settings)
    fake = FakeDockerClient(images=images or [])
    app = create_app(settings, runtime, docker_client=fake)
    return TestClient(app), fake, runtime


def test_healthz_ok(tmp_path):
    client, _fake, _rt = build_client(tmp_path)
    with client:
        res = client.get("/healthz")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_list_images(tmp_path):
    images = [make_image("a", tags=["x:1"], size=2000), make_image("b", size=1000)]
    client, _fake, _rt = build_client(tmp_path, images=images)
    with client:
        res = client.get("/api/images")
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 2
    # sortowane malejąco po rozmiarze
    assert data["images"][0]["id"] == "a"


def test_delete_images(tmp_path):
    images = [make_image("a"), make_image("b")]
    client, fake, _rt = build_client(tmp_path, images=images)
    with client:
        res = client.post("/api/images/delete", json={"ids": ["a"]})
    assert res.status_code == 200
    assert res.json()["removed"] == ["a"]
    assert fake.removed == ["a"]


def test_delete_reports_errors(tmp_path):
    images = [make_image("a")]
    settings = Settings(mode="web", data_dir=str(tmp_path))
    runtime = RuntimeConfig.from_settings(settings)
    fake = FakeDockerClient(images=images, fail_ids=["a"])
    app = create_app(settings, runtime, docker_client=fake)
    with TestClient(app) as client:
        res = client.post("/api/images/delete", json={"ids": ["a"]})
    assert res.status_code == 200
    body = res.json()
    assert body["removed"] == []
    assert len(body["errors"]) == 1


def test_get_and_update_settings_persist(tmp_path):
    client, _fake, _rt = build_client(tmp_path)
    with client:
        res = client.get("/api/settings")
        assert res.status_code == 200

        update = {
            "auto_clean": True,
            "clean_scope": "all",
            "clean_build_cache": True,
            "min_age": "48h",
            "clean_interval": "6h",
            "clean_cron": None,
        }
        res = client.put("/api/settings", json=update)
        assert res.status_code == 200
        assert res.json()["saved"] is True
        assert res.json()["next_run"] is not None

        # Po zapisie odczyt zwraca nowe wartości.
        res = client.get("/api/settings")
        assert res.json()["clean_scope"] == "all"

    # Plik settings.json został zapisany w data_dir.
    assert (tmp_path / "settings.json").exists()


def test_update_settings_rejects_bad_cron(tmp_path):
    client, _fake, _rt = build_client(tmp_path)
    with client:
        res = client.put("/api/settings", json={
            "auto_clean": True,
            "clean_scope": "dangling",
            "clean_build_cache": False,
            "min_age": "168h",
            "clean_interval": "24h",
            "clean_cron": "totally invalid",
        })
    assert res.status_code == 400


def test_update_settings_rejects_cron_the_scheduler_cannot_run(tmp_path):
    client, _fake, _rt = build_client(tmp_path)
    with client:
        res = client.put("/api/settings", json={
            "auto_clean": True,
            "clean_scope": "dangling",
            "clean_build_cache": False,
            "min_age": "168h",
            "clean_interval": "24h",
            "clean_cron": "@daily",
        })
    assert res.status_code == 400
    assert not (tmp_path / "settings.json").exists()


def test_basic_auth_required_when_configured(tmp_path):
    client, _fake, _rt = build_client(
        tmp_path,
        settings_kwargs={"web_auth_user": "admin", "web_auth_password": "secret"},
    )
    with client:
        res = client.get("/api/images")
        assert res.status_code == 401

        res = client.get("/api/images", auth=("admin", "secret"))
        assert res.status_code == 200

        res = client.get("/api/images", auth=("admin", "wrong"))
        assert res.status_code == 401


def test_auth_disabled_via_toggle_even_with_credentials(tmp_path):
    client, _fake, _rt = build_client(
        tmp_path,
        settings_kwargs={
            "web_auth_enabled": False,
            "web_auth_user": "admin",
            "web_auth_password": "secret",
        },
    )
    with client:
        res = client.get("/api/images")
    assert res.status_code == 200  # otwarte mimo podanych danych


# --- czyszczenie: mutex, stan, odroczony harmonogram -------------------

def _assert_summary_backwards_compatible(body: dict) -> None:
    # Dotychczasowe pola /api/clean/run muszą zostać (ustawienia te same).
    for key in (
        "timestamp",
        "scope",
        "dry_run",
        "removed_count",
        "removed",
        "reclaimed_bytes",
        "build_cache_reclaimed_bytes",
        "errors",
    ):
        assert key in body
    # Nowe pola są addytywne.
    for key in ("status", "run_id", "trigger", "started_at", "finished_at", "cancelled"):
        assert key in body


def test_clean_run_keeps_existing_response_shape(tmp_path):
    images = [make_image("a", size=1000, age_seconds=10_000)]
    client, fake, _rt = build_client(tmp_path, images=images, settings_kwargs={"min_age": "0h"})
    with client:
        res = client.post("/api/clean/run")
    assert res.status_code == 200
    body = res.json()
    _assert_summary_backwards_compatible(body)
    assert body["status"] == "completed"
    assert body["trigger"] == "manual"
    assert body["cancelled"] is False
    assert body["removed_count"] == 1
    assert fake.removed == ["a"]
    # Jedna, kompletna linia logu.
    log_lines = (tmp_path / "cleanup.log").read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 1


def test_clean_run_accepts_empty_body_and_dry_run(tmp_path):
    images = [make_image("a", size=1000, age_seconds=10_000)]
    client, fake, _rt = build_client(tmp_path, images=images, settings_kwargs={"min_age": "0h"})
    with client:
        # pusta treść zachowuje się jak wcześniej (czeka, wykonuje)
        res = client.post("/api/clean/run", json={})
        assert res.status_code == 200
        assert fake.removed == ["a"]
        # podgląd niczego nie usuwa; tu obraz już zniknął, więc kandydatów brak
        res = client.post("/api/clean/run", json={"dry_run": True})
        assert res.status_code == 200
        assert res.json()["dry_run"] is True
        assert res.json()["removed_count"] == 0
        assert fake.removed == ["a"]


def test_concurrent_clean_run_does_not_delete_twice(tmp_path):
    images = [
        make_image("a", size=1000, age_seconds=10_000),
        make_image("b", size=1000, age_seconds=10_000),
    ]
    settings = Settings(mode="web", data_dir=str(tmp_path), min_age="0h")
    runtime = RuntimeConfig.from_settings(settings)
    fake = SlowFakeDockerClient(images=images)
    app = create_app(settings, runtime, docker_client=fake)

    with TestClient(app) as client:
        results = []

        def first():
            results.append(client.post("/api/clean/run"))

        thread = threading.Thread(target=first)
        thread.start()
        assert fake.started.wait(2)

        # Trwa czyszczenie: status to widzi...
        status = client.get("/api/status").json()
        assert status["running"] is True
        assert status["trigger"] == "manual"
        assert status["run_id"]
        assert status["last_run"] is None

        # ...a drugie ręczne żądanie nie startuje kolejnego usuwania.
        res = client.post("/api/clean/run", json={"wait": False})
        assert res.status_code == 409
        body = res.json()
        assert body["status"] == "already_running"
        assert body["running"] is True

        fake.release.set()
        thread.join(5)
        assert results[0].status_code == 200

        status = client.get("/api/status").json()
        assert status["running"] is False
        assert status["last_run"]["status"] == "completed"

    # Każdy obraz usunięty dokładnie raz i jedna linia logu.
    assert sorted(fake.removed) == ["a", "b"]
    assert len((tmp_path / "cleanup.log").read_text(encoding="utf-8").splitlines()) == 1


def test_scheduler_trigger_during_manual_run_is_skipped(tmp_path):
    """Harmonogram i ręczne czyszczenie dzielą tę samą mutex."""
    images = [
        make_image("a", size=1000, age_seconds=10_000),
        make_image("b", size=1000, age_seconds=10_000),
    ]
    settings = Settings(mode="web", data_dir=str(tmp_path), min_age="0h")
    runtime = RuntimeConfig.from_settings(settings)
    fake = SlowFakeDockerClient(images=images)
    app = create_app(settings, runtime, docker_client=fake)
    runner = app.state.runner
    cleanup_calls = []

    def counting_cleanup(*args, **kwargs):
        cleanup_calls.append(1)
        from app.cleaner import run_cleanup

        return run_cleanup(*args, **kwargs)

    runner._cleanup = counting_cleanup

    with TestClient(app) as client:
        results = []
        thread = threading.Thread(target=lambda: results.append(client.post("/api/clean/run")))
        thread.start()
        assert fake.started.wait(2)

        # Normalne wyzwolenie harmonogramu w trakcie ręcznego przebiegu.
        job = app.state.scheduler._job_func
        job()

        fake.release.set()
        thread.join(5)
        assert results[0].status_code == 200

        status = client.get("/api/status").json()
        assert status["running"] is False
        assert status["last_run"]["trigger"] == "manual"

    assert cleanup_calls == [1]              # nie powstał drugi przebieg
    assert sorted(fake.removed) == ["a", "b"]
    assert len((tmp_path / "cleanup.log").read_text(encoding="utf-8").splitlines()) == 1


def test_settings_save_during_cleanup_defers_scheduler_and_keeps_run(tmp_path):
    images = [make_image("a", size=1000, age_seconds=10_000)]
    # Początkowy próg 1h: obraz (2,7h) jest kandydatem. Zapis w trakcie zmieni
    # próg na 168h — gdyby wszedł w życie od razu, obraz pozostałby nietknięty.
    settings = Settings(mode="web", data_dir=str(tmp_path), min_age="1h")
    runtime = RuntimeConfig.from_settings(settings)
    fake = SlowFakeDockerClient(images=images)
    app = create_app(settings, runtime, docker_client=fake)
    runner = app.state.runner
    scheduler_applied = []
    original_apply = app.state.scheduler.apply
    app.state.scheduler.apply = lambda cfg: (scheduler_applied.append(1), original_apply(cfg))

    with TestClient(app) as client:
        results = []
        thread = threading.Thread(target=lambda: results.append(client.post("/api/clean/run")))
        thread.start()
        assert fake.started.wait(2)

        update = {
            "auto_clean": True,
            "clean_scope": "all",
            "clean_build_cache": True,
            "min_age": "168h",
            "clean_interval": "6h",
            "clean_cron": None,
        }
        res = client.put("/api/settings", json=update)
        assert res.status_code == 200
        assert res.json()["schedule_update_pending"] is True
        # W trakcie: apply wywołał tylko start/aktualizację przy wejściu TestClient.
        assert scheduler_applied == [1]
        assert runner.status()["running"] is True
        # Mimo odroczenia odpowiedź podaje termin, w którym wejdzie nowy plan.
        assert res.json()["next_run"] is not None

        fake.release.set()
        thread.join(5)
        assert results[0].status_code == 200

        # Po zakończeniu czyszczenia harmonogram dostaje nową konfigurację.
        deadline = time.monotonic() + 5
        while len(scheduler_applied) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert scheduler_applied == [1, 1]
        # Po odroczeniu termin pochodzi już z prawdziwego, nowego planu.
        assert client.get("/api/status").json()["next_run"] is not None

    # Przebieg użył konfiguracji z momentu startu (min_age 1h), nie nowej (168h):
    # obraz ma 10 000 s, więc przechodził stary próg, a nie przechodziłby nowego.
    assert fake.removed == ["a"]
    log_lines = (tmp_path / "cleanup.log").read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 1
    assert runner.status()["last_run"]["status"] == "completed"


def test_status_is_clean_idle_before_any_run(tmp_path):
    client, _fake, _rt = build_client(tmp_path)
    with client:
        status = client.get("/api/status").json()
    assert status["running"] is False
    assert status["last_run"] is None
    # istniejące pola bez zmian
    assert status["auto_clean"] is False
    assert "disk" in status


def test_lifespan_shutdown_cancels_running_cleanup(tmp_path):
    """Zamknięcie aplikacji nie zostawia wątku ani niedokończonego logu."""
    images = [make_image("a", size=1000, age_seconds=10_000)]
    settings = Settings(mode="web", data_dir=str(tmp_path))
    runtime = RuntimeConfig.from_settings(settings)
    fake = FakeDockerClient(images=images)
    app = create_app(settings, runtime, docker_client=fake)

    # Zamiast blokować Dockerem (anulowanie jest kooperatywne, nie przerywa
    # pojedynczego ``remove_image``), wstrzykujemy przebieg czekający na event.
    runner = app.state.runner
    entered = threading.Event()

    def slow_cleanup(client, config, data_dir=None, dry_run=False, cancel_event=None):
        entered.set()
        while not cancel_event.is_set():
            cancel_event.wait(0.01)
        return {
            "timestamp": "t",
            "scope": config.clean_scope,
            "dry_run": dry_run,
            "cancelled": True,
            "removed_count": 0,
            "removed": [],
            "reclaimed_bytes": 0,
            "build_cache_reclaimed_bytes": 0,
            "errors": [],
        }

    runner._cleanup = slow_cleanup

    with TestClient(app) as client:
        started = runner.run(runtime, trigger="manual", wait=False)
        assert started["status"] == "started"
        assert entered.wait(2)
        assert client.get("/api/status").json()["running"] is True
    # Wyjście z ``with`` wykonuje lifespan shutdown — zwolnienie nie może trwać
    # w nieskończoność i ma zdążyć z domknięciem przebiegu.
    assert runner.is_running() is False
    assert runner.status()["last_run"]["cancelled"] is True
