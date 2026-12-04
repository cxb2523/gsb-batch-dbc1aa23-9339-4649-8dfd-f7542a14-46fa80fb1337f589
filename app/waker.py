import logging
import threading
from datetime import datetime, timezone

from kubernetes import client, config

from app.state import (
    complete_wake,
    get_status_snapshot,
    record_wake_start,
    release_wake_claim,
    try_claim_wake,
)

log = logging.getLogger(__name__)

COOLDOWN_SECONDS = 30

# ``apps_v1`` stays module-level so tests can inject a fake client.  The real
# client is created lazily, which keeps importing this module free of cluster
# dependencies.
apps_v1 = None
_client_initialised = False
_client_lock = threading.Lock()


def _load_kube_config() -> None:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()


def get_apps_v1():
    """Return the Kubernetes AppsV1 API client, creating it on first use."""

    global apps_v1, _client_initialised

    if apps_v1 is not None:
        return apps_v1
    with _client_lock:
        if apps_v1 is None and not _client_initialised:
            _load_kube_config()
            apps_v1 = client.AppsV1Api()
            _client_initialised = True
    return apps_v1


def wake_deployment(name: str, namespace: str) -> dict:
    """Scale a deployment to 1 replica and set a timestamp annotation.

    The wake claim is taken before the Kubernetes API is consulted, so
    concurrent requests for the same deployment inside the cooldown window
    resolve to a single patch.  Every other request returns ``waking``
    immediately without touching the API.
    """

    # Resolve the client before taking the claim: if Kubernetes config cannot
    # be loaded, raising here must not leave a claim blocking later requests.
    api = get_apps_v1()

    claimed_at = try_claim_wake(namespace, name, COOLDOWN_SECONDS)
    if claimed_at is None:
        log.info("Skipping wake for %s/%s (already waking or cooling down)", namespace, name)
        return {
            "status": "waking",
            "message": f"{name} is already waking up, please wait...",
        }

    try:
        deployment = api.read_namespaced_deployment(name, namespace)
    except client.ApiException as e:
        release_wake_claim(namespace, name, claimed_at)
        if e.status == 404:
            log.warning("Deployment %s not found in namespace %s", name, namespace)
            return {
                "status": "error",
                "message": f"Deployment {name} not found.",
            }
        raise
    except BaseException:
        release_wake_claim(namespace, name, claimed_at)
        raise

    current_replicas = deployment.spec.replicas or 0

    if current_replicas > 0:
        ready = (deployment.status.ready_replicas or 0) > 0
        if ready:
            # Nothing to wake; free the claim so the next request is not
            # throttled by a cooldown that never patched anything.
            release_wake_claim(namespace, name, claimed_at)
            return {
                "status": "ready",
                "message": f"{name} is ready! Refreshing...",
            }
        # Already scaling up: record the wake so concurrent requests short
        # circuit here and do not keep hitting the Kubernetes API.
        record_wake_start(namespace, name, claimed_at)
        return {
            "status": "waking",
            "message": f"{name} is starting up, please wait...",
        }

    # Scale up: patch replicas to 1 and set timestamp annotation for kube-downscaler grace period
    timestamp = claimed_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    patch = {
        "spec": {"replicas": 1},
        "metadata": {
            "annotations": {
                "downscaler/last-wakeup": timestamp,
            }
        },
    }

    try:
        api.patch_namespaced_deployment(name, namespace, patch)
    except client.ApiException as e:
        release_wake_claim(namespace, name, claimed_at)
        log.error("Failed to patch deployment %s/%s: %s", namespace, name, e)
        return {
            "status": "error",
            "message": f"Failed to wake {name}: {e.reason}",
        }
    except BaseException:
        # Never leave a claim behind when the patch did not happen; otherwise
        # the next request is silently throttled into a "waking" page.
        release_wake_claim(namespace, name, claimed_at)
        raise

    record_wake_start(namespace, name, claimed_at)
    log.info("Scaled up %s/%s to 1 replica (timestamp: %s)", namespace, name, timestamp)
    return {
        "status": "waking",
        "message": f"Waking up {name}...",
    }


def check_deployment_status(name: str, namespace: str) -> dict:
    """Check whether a deployment is ready.  Records wake duration when complete.

    Completion runs as a single atomic state transaction, so concurrent
    pollers record the duration exactly once; later pollers receive the last
    recorded duration instead of appending another history entry.
    """

    api = get_apps_v1()

    try:
        deployment = api.read_namespaced_deployment(name, namespace)
    except client.ApiException as e:
        if e.status == 404:
            return {"status": "error", "message": f"Deployment {name} not found"}
        raise

    replicas = deployment.spec.replicas or 0
    ready = (deployment.status.ready_replicas or 0) > 0

    start, eta = get_status_snapshot(namespace, name)
    elapsed = None
    if start is not None:
        elapsed = round((datetime.now(timezone.utc) - start).total_seconds(), 1)

    if ready and replicas > 0:
        stats = complete_wake(namespace, name)
        duration = stats["duration"]
        return {
            "status": "ready",
            "elapsed": duration,
            "duration": duration,
            "eta": stats["eta"],
            "service": name,
        }

    remaining = None
    if eta is not None and elapsed is not None:
        remaining = max(0, round(eta - elapsed, 1))

    return {
        "status": "waking",
        "elapsed": elapsed,
        "eta": eta,
        "remaining": remaining,
        "service": name,
    }
