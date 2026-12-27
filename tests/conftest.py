"""Never use the developer's desktop settings for a test session."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolated_desktop_config(tmp_path, monkeypatch):
    from app import settings

    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "config.json"))
