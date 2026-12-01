import copy
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config as config_mod  # noqa: E402
from core import db as db_mod  # noqa: E402


@pytest.fixture
def office(tmp_path, monkeypatch):
    """Fresh demo office: temp data dir + db, tally demo mode, no AI keys, owner 919999999999."""
    base = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    cfg = copy.deepcopy(base)
    cfg["app"]["data_dir"] = str(tmp_path / "data")
    cfg["tally"]["enabled"] = False
    cfg["whatsapp"]["owner_numbers"] = ["919999999999"]
    cfg["ai"]["ollama_url"] = "http://127.0.0.1:9"  # unreachable -> skipped fast
    config_mod.set_config(cfg)
    db_mod.set_db_path(tmp_path / "office.db")
    yield cfg
    db_mod.set_db_path(None)
    config_mod._cache = None
