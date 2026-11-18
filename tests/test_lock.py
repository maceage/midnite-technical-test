import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from alerting.config import Settings
from alerting.lock import LockFileError, ProcessLock
from alerting.main import create_app

HOLD_LOCK = """
import sys, time
from pathlib import Path
from alerting.lock import ProcessLock
lock = ProcessLock(Path(sys.argv[1]))
print(lock.acquire(), flush=True)
time.sleep(30)
"""


@pytest.fixture
def other_process_holding(tmp_path):
    """A separate process holding the lock, as a second worker would."""
    path = tmp_path / "alerting.lock"
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(path)],
        stdout=subprocess.PIPE, text=True,
    )
    assert proc.stdout.readline().strip() == "True"
    yield path
    proc.kill()
    proc.wait()


class TestProcessLock:

    def test_acquire_and_release(self, tmp_path):
        lock = ProcessLock(tmp_path / "a.lock")
        assert lock.acquire()
        lock.release()
        assert lock.acquire()
        lock.release()

    def test_unopenable_path_raises_a_clear_error(self, tmp_path):
        missing = tmp_path / "no-such-folder" / "a.lock"
        with pytest.raises(LockFileError, match="ALERTING_LOCK_FILE"):
            ProcessLock(missing).acquire()

    def test_second_holder_is_refused(self, other_process_holding):
        assert not ProcessLock(other_process_holding).acquire()

    def test_released_when_holder_dies(self, tmp_path):
        path = tmp_path / "a.lock"
        proc = subprocess.Popen([sys.executable, "-c", HOLD_LOCK, str(path)],
                                stdout=subprocess.PIPE, text=True)
        assert proc.stdout.readline().strip() == "True"
        proc.kill()
        proc.wait()
        lock = ProcessLock(path)
        # Windows frees a dead process's lock shortly after it exits.
        assert lock.acquire(wait=5)
        lock.release()

    def test_waits_for_a_holder_that_releases(self, tmp_path):
        path = tmp_path / "a.lock"
        script = HOLD_LOCK.replace("time.sleep(30)", "time.sleep(0.5)")
        proc = subprocess.Popen([sys.executable, "-c", script, str(path)],
                                stdout=subprocess.PIPE, text=True)
        assert proc.stdout.readline().strip() == "True"
        lock = ProcessLock(path)
        assert lock.acquire(wait=10)
        lock.release()
        proc.wait()

    def test_gives_up_after_the_wait(self, other_process_holding):
        start = time.monotonic()
        assert not ProcessLock(other_process_holding).acquire(wait=0.3)
        assert 0.3 <= time.monotonic() - start < 3


class TestSingleWorkerStartup:

    def test_app_refuses_to_start_when_lock_is_held(
        self, other_process_holding, monkeypatch
    ):
        monkeypatch.setattr("alerting.main.STARTUP_WAIT_SECONDS", 0.1)
        app = create_app(Settings(lock_file=other_process_holding))
        with pytest.raises(RuntimeError, match="single worker"), TestClient(app):
            pass

    def test_app_startup_reports_unopenable_lock_file(self, tmp_path):
        settings = Settings(lock_file=tmp_path / "no-such-folder" / "a.lock")
        with (
            pytest.raises(LockFileError, match="cannot open lock file"),
            TestClient(create_app(settings)),
        ):
            pass

    def test_lock_is_released_on_shutdown(self, tmp_path):
        settings = Settings(lock_file=tmp_path / "a.lock")
        with TestClient(create_app(settings)):
            pass
        with TestClient(create_app(settings)):   # would fail if still held
            pass
