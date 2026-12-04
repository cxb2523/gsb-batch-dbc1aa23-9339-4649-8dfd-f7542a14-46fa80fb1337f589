"""Real multi-process concurrency test.

The other tests exercise the lock from threads.  This one starts several *OS
processes* that import ``app.state`` independently and race for the same wake
claim, proving the file lock (not just the in-process threading lock) is
what serialises the transaction.

The test is skipped on platforms where spawning a Python child with a shared
start gate is unreliable; the thread-based tests still cover those paths.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD_SOURCE = textwrap.dedent(
    """
    import json
    import os
    import sys
    import time

    sys.path.insert(0, {repo!r})
    os.environ["DATA_DIR"] = {data_dir!r}

    from app import state

    gate = {gate!r}
    deadline = time.monotonic() + 60
    while not os.path.exists(gate):
        if time.monotonic() > deadline:
            sys.exit(3)
        time.sleep(0.005)

    claimed = state.try_claim_wake("ns", "app", cooldown_seconds=30)
    sys.stdout.write(json.dumps({{"won": claimed is not None}}))
    sys.stdout.flush()
    """
)


def _spawn_children(count, data_dir, gate):
    source = CHILD_SOURCE.format(
        repo=REPO_ROOT,
        data_dir=str(data_dir),
        gate=str(gate),
    )
    return [
        subprocess.Popen(
            [sys.executable, "-c", source],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=REPO_ROOT,
        )
        for _ in range(count)
    ]


@pytest.mark.skipif(
    not (sys.platform.startswith("linux") or sys.platform == "darwin" or sys.platform == "win32"),
    reason="requires a platform that can spawn a Python subprocess",
)
def test_only_one_process_wins_the_wake_claim(tmp_path):
    data_dir = tmp_path / "data"
    gate = tmp_path / "gate"

    children = _spawn_children(6, data_dir, gate)
    gate.touch()

    outputs = []
    for child in children:
        stdout, stderr = child.communicate(timeout=60)
        assert child.returncode == 0, stderr.decode(errors="replace")
        outputs.append(stdout.decode(errors="replace").strip())

    winners = [json.loads(output)["won"] for output in outputs]
    assert winners.count(True) == 1, winners

    history_path = data_dir / "wake-history.json"
    persisted = json.loads(history_path.read_text(encoding="utf-8"))
    assert "ns/app" in persisted["cooldown"]
