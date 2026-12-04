"""HTTP-level tests for the routes and the /api/wake-status payload."""

import threading
from datetime import datetime, timedelta, timezone

import pytest

from app import state
from app.main import app as flask_app

from tests.helpers import make_deployment


@pytest.fixture
def client(fake_api, data_dir):
    flask_app.config.update(TESTING=True)
    return flask_app.test_client()


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.data == b"ok"


def test_direct_hit_without_service_header(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Nothing to wake" in response.data


def test_503_forward_renders_waking_page(client, fake_api, data_dir):
    fake_api({("default", "app"): make_deployment(replicas=0, ready_replicas=0)})

    response = client.get(
        "/",
        headers={
            "X-Original-URI": "/dashboard",
            "X-Service-Name": "app",
            "X-Namespace": "default",
            "X-Ingress-Name": "app",
            "X-Code": "503",
        },
    )

    assert response.status_code == 200
    assert b"Waking up app" in response.data
    # Template fields stay intact.
    assert b"dashboard" in response.data


def test_wake_status_waking_payload(client, fake_api, data_dir):
    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=0)})
    _seed_history("ns", "app", [20.0])
    state.record_wake_start("ns", "app", _ago(3))

    response = client.get("/api/wake-status/ns/app")
    assert response.status_code == 200
    payload = response.get_json()

    assert payload["status"] == "waking"
    assert payload["service"] == "app"
    assert payload["eta"] == 20.0
    assert payload["elapsed"] is not None
    assert payload["remaining"] == max(0, round(20.0 - payload["elapsed"], 1))


def test_wake_status_waking_without_history_sets_eta_null(client, fake_api, data_dir):
    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=0)})
    state.record_wake_start("ns", "app")

    payload = client.get("/api/wake-status/ns/app").get_json()
    assert payload["status"] == "waking"
    assert payload["eta"] is None
    assert payload["remaining"] is None
    assert payload["elapsed"] is not None


def test_wake_status_ready_payload_has_duration(client, fake_api, data_dir):
    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=1)})
    state.record_wake_start("ns", "app", _ago(10))

    payload = client.get("/api/wake-status/ns/app").get_json()
    assert payload["status"] == "ready"
    assert payload["duration"] is not None
    assert abs(payload["duration"] - 10.0) <= 1.0
    assert payload["elapsed"] == payload["duration"]
    # The recorded duration becomes the ETA baseline for the next wake.
    assert payload["eta"] == payload["duration"]


def test_wake_status_waking_after_first_history_entry(client, fake_api, data_dir):
    """With one completed wake, the second wake's polling reports eta/remaining."""

    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=0)})
    state.record_wake_start("ns", "app", _ago(30))
    state.complete_wake("ns", "app", _ago(18))

    state.record_wake_start("ns", "app", _ago(4))
    payload = client.get("/api/wake-status/ns/app").get_json()
    assert payload["status"] == "waking"
    assert payload["eta"] == 12.0
    assert payload["remaining"] == max(0, round(12.0 - payload["elapsed"], 1))


def test_wake_status_ready_after_prior_history(client, fake_api, data_dir):
    fake_api({("ns", "app"): make_deployment(replicas=1, ready_replicas=1)})

    # No active wake (e.g. another worker finished it first), but history exists.
    state.record_wake_start("ns", "app", _at(0))
    state.complete_wake("ns", "app", _at(9))

    payload = client.get("/api/wake-status/ns/app").get_json()
    assert payload["status"] == "ready"
    assert payload["duration"] == 9.0
    assert payload["eta"] == 9.0


def test_wake_status_missing_deployment(client, fake_api, data_dir):
    fake_api({})
    payload = client.get("/api/wake-status/ns/app").get_json()
    assert payload["status"] == "error"
    assert "not found" in payload["message"].lower()


def test_wake_status_route_shape_is_unchanged(client):
    # The route is still /api/wake-status/<namespace>/<deployment>.
    rules = sorted(str(rule) for rule in flask_app.url_map.iter_rules())
    assert "/api/wake-status/<namespace>/<deployment>" in rules
    assert "/<path:path>" in rules


def test_waking_page_passes_eta_and_namespace(client, fake_api, data_dir):
    fake_api({("ns", "app"): make_deployment(replicas=0, ready_replicas=0)})

    response = client.get(
        "/",
        headers={"X-Service-Name": "app", "X-Namespace": "ns"},
    )
    # No history yet: the page receives a null eta and shows "learning...".
    assert b"learning..." in response.data
    assert b"ns" in response.data


def test_concurrent_http_requests_single_patch(fake_api, data_dir):
    fake = fake_api(
        {("ns", "app"): make_deployment(replicas=0, ready_replicas=0)},
        read_delay=0.02,
    )
    flask_app.config.update(TESTING=True)

    statuses = []
    barrier = threading.Barrier(5)

    def call():
        with flask_app.test_client() as test_client:
            barrier.wait()
            response = test_client.get(
                "/",
                headers={"X-Service-Name": "app", "X-Namespace": "ns"},
            )
            statuses.append(response.status_code)

    threads = [threading.Thread(target=call) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert statuses == [200] * 5
    assert len(fake.patch_calls) == 1


def _at(seconds):
    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)


def _ago(seconds):
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


def _seed_history(namespace, name, durations):
    """Pretend earlier wakes already produced this history."""

    key = f"{namespace}/{name}"
    with state._state_lock():
        data = state._load_unlocked()
        data["history"][key] = list(durations)
        state._save_unlocked(data)
