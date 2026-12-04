"""Shared test fixtures.

Every test gets its own temporary ``DATA_DIR`` so the file-backed state
never leaks between tests.  The Kubernetes client is replaced with an in-memory
fake: no cluster (or kubeconfig) is required to run the suite.
"""

import copy
import threading

import pytest
from kubernetes import client

from app import state, waker

from tests.helpers import make_deployment  # noqa: F401  (re-exported for tests)


@pytest.fixture
def deployment():
    return make_deployment


class FakeAppsV1:
    """In-memory AppsV1 client that counts reads and patches.

    ``read_delay`` widens the race window so concurrency tests actually
    contend.  All counters are guarded by a lock because the waker may be
    exercised from several threads.
    """

    def __init__(self, deployments=None, read_delay=0.0, patch_delay=0.0):
        self.deployments = deployments or {}
        self.read_delay = read_delay
        self.patch_delay = patch_delay
        self.read_calls = []
        self.patch_calls = []
        self._lock = threading.Lock()

    def read_namespaced_deployment(self, name, namespace):
        if self.read_delay:
            __import__("time").sleep(self.read_delay)
        with self._lock:
            self.read_calls.append((namespace, name))
        deployment = self.deployments.get((namespace, name))
        if deployment is None:
            raise client.ApiException(status=404, reason="Not Found")
        return copy.deepcopy(deployment)

    def patch_namespaced_deployment(self, name, namespace, patch):
        if self.patch_delay:
            __import__("time").sleep(self.patch_delay)
        deployment = self.deployments.get((namespace, name))
        if deployment is None:
            raise client.ApiException(status=404, reason="Not Found")
        with self._lock:
            self.patch_calls.append(copy.deepcopy(patch))
        with self._lock:
            deployment.spec.replicas = patch.get(
                "spec", {}
            ).get("replicas", deployment.spec.replicas)
        return deployment


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point the state layer at a fresh temporary directory."""

    directory = tmp_path / "data"
    monkeypatch.setattr(state, "DATA_DIR", str(directory))
    monkeypatch.setattr(state, "STATE_FILE", str(directory / "wake-history.json"))
    return directory


@pytest.fixture
def fake_api(monkeypatch, data_dir):
    """Install a fake AppsV1 client into the waker module."""

    def _install(deployments=None, **kwargs):
        fake = FakeAppsV1(deployments=deployments, **kwargs)
        monkeypatch.setattr(waker, "apps_v1", fake)
        return fake

    return _install
