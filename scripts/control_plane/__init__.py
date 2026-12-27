"""Control-plane EC2 process entry points (todo 5093, 5105)."""

import importlib.util
import os
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def runtime_dir(kind: str) -> Path:
    """Per-slot runtime marker directory (systemd RuntimeDirectory on the host)."""
    override = (os.environ.get(f"Y_AGENT_{kind.upper()}_RUN_DIR") or "").strip()
    if override:
        return Path(override)
    slot = (os.environ.get("Y_AGENT_SLOT") or "local").strip() or "local"
    return Path(f"/run/y-agent-{kind}-{slot}")


def write_runtime_marker(kind: str, name: str) -> Path:
    path = runtime_dir(kind) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(f"{os.getpid()}\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


@lru_cache(maxsize=1)
def load_worker_handler():
    """Load the root worker handler module by path.

    The installed ``worker`` package is the worker library under
    ``worker/src/worker``; the handler entry module lives at ``worker/handler.py``.
    """
    path = ROOT / "worker" / "handler.py"
    spec = importlib.util.spec_from_file_location("control_plane_worker_handler", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load worker handler from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
