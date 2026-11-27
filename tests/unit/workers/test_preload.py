"""
Unit tests for workers/preload.py: the worker loads NumPy, SciPy and the
image modules in its main thread before its first task, so the task
threads never race to load them; a module that cannot be loaded is
logged, not fatal.
"""
import subprocess
import sys
from pathlib import Path

import pytest

from workers.preload import MODULES, preload

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]


def test_preload_leaves_nothing_for_the_task_threads_to_load():
    script = """
import sys
from workers.preload import MODULES, preload
before = [m for m in MODULES if m in sys.modules]
failed = preload()
print(len(before), failed, all(m in sys.modules for m in MODULES))
"""
    out = subprocess.run([sys.executable, "-c", script], cwd=REPO, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["0", "[]", "True"]


def test_the_fingerprint_and_the_floorplan_libraries_are_among_them():
    assert {"scipy.fftpack", "scipy.ndimage", "numpy.dtypes", "utils.photo_fingerprint"} <= set(MODULES)


def test_a_module_that_cannot_be_loaded_is_logged_and_skipped(caplog):
    assert preload(["json", "no_such_module_here"]) == ["no_such_module_here"]
    assert any(r.getMessage() == "Could not preload a library; the tasks that need it load it themselves"
               for r in caplog.records)


def test_the_worker_preloads_before_it_starts():
    source = (REPO / "run_postgres_worker.py").read_text()
    assert source.index("preload()") < source.index("PostgresWorker(")
