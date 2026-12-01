"""Config loader. config.yaml (user) over config.example.yaml (defaults)."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
_cache: dict[str, Any] | None = None


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(reload: bool = False) -> dict[str, Any]:
    global _cache
    if _cache is not None and not reload:
        return _cache
    base = yaml.safe_load((BASE_DIR / "config.example.yaml").read_text(encoding="utf-8")) or {}
    user_path = Path(os.environ.get("AICA_CONFIG", BASE_DIR / "config.yaml"))
    if user_path.exists():
        base = _merge(base, yaml.safe_load(user_path.read_text(encoding="utf-8")) or {})
    _cache = base
    return _cache


def set_config(cfg: dict[str, Any]) -> None:
    """Tests ke liye config override."""
    global _cache
    _cache = cfg


def cfg(path: str, default: Any = None) -> Any:
    """cfg("app.port") style dotted lookup."""
    node: Any = load_config()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def data_dir() -> Path:
    d = Path(cfg("app.data_dir", "data"))
    if not d.is_absolute():
        d = BASE_DIR / d
    d.mkdir(parents=True, exist_ok=True)
    return d
