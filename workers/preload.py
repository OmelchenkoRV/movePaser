"""
The libraries the worker loads once, at start, in its main thread.

The worker runs the CPU work of the image and floorplan tasks in threads
(run_in_executor), several tasks at a time. NumPy 2 loads some of its
submodules on first use, through numpy.__getattr__, and SciPy's fftpack,
which imagehash.phash imports on its first call, touches them as it
loads. Two threads doing that for the first time at once can each meet
the other's half-loaded module, and numpy.__getattr__ then calls itself
until Python raises RecursionError. Seen on 27 November 2026 after a
restart: "Could not fingerprint image; it is left out of photo matching"
with a RecursionError in numpy/__init__.py, and the photo stored without
its fingerprint.

preload() imports them before the worker takes its first task, so no
thread has anything left to load. A module that cannot be imported is
logged and skipped: the tasks that need it fail as before, and the
others run.
"""
import importlib
import logging
import time
from typing import List, Sequence

logger = logging.getLogger(__name__)

# NumPy and SciPy first, then the project's modules that import them.
MODULES: Sequence[str] = (
    "numpy", "numpy.dtypes", "scipy.fftpack", "scipy.ndimage", "imagehash", "PIL.Image",
    "utils.photo_fingerprint", "utils.floorplan_walls", "utils.floorplan_area",
)


def preload(modules: Sequence[str] = MODULES) -> List[str]:
    """Import the modules in this thread. Returns those that could not be
    imported."""
    started = time.monotonic()
    failed = []
    for name in modules:
        try:
            importlib.import_module(name)
        except Exception as e:
            failed.append(name)
            logger.warning("Could not preload a library; the tasks that need it load it themselves",
                           extra={"library": name, "error": f"{type(e).__name__}: {e}"})
    logger.info("Image libraries preloaded",
                extra={"seconds": round(time.monotonic() - started, 2), "libraries": len(modules) - len(failed)})
    return failed
