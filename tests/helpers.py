"""Small helpers shared by the test modules."""

import importlib.util
import os
from types import SimpleNamespace


def make_deployment(replicas=0, ready_replicas=0):
    """Minimal stand-in for a kubernetes Deployment object.

    Plain namespaces are used instead of the generated model classes: the waker
    only reads ``spec.replicas`` and ``status.ready_replicas``, and the real
    model constructors require unrelated required fields.
    """

    return SimpleNamespace(
        spec=SimpleNamespace(replicas=replicas),
        status=SimpleNamespace(ready_replicas=ready_replicas),
    )


def fresh_state_module(state_file, data_dir, name):
    """Load ``app/state.py`` into an independent module namespace.

    Simulates a new gunicorn worker or a restarted pod that shares only the
    on-disk state with the original process.
    """

    source = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "state.py")
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.DATA_DIR = str(data_dir)
    module.STATE_FILE = str(state_file)
    return module
