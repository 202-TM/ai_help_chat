"""Never use the developer's desktop settings for a test session."""
import os
import sys
from pathlib import Path

import pytest

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolated_desktop_config(tmp_path, monkeypatch):
    from app import settings

    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "config.json"))
