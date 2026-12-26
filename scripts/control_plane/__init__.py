"""Control-plane EC2 process entry points (todo 5093)."""

import importlib.util
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def load_worker_handler():
    """Load the root worker Lambda handler module by path.

    The installed ``worker`` package is the worker library under
    ``worker/src/worker``; the Lambda handler itself lives at ``worker/handler.py``.
    """
    path = ROOT / "worker" / "handler.py"
    spec = importlib.util.spec_from_file_location("control_plane_worker_handler", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load worker handler from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
