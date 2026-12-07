# -*- coding: utf-8 -*-
from app import settings


def test_defaults_without_config(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "config.json"))
    assert settings.default_persona() == "natural"
    assert settings.range_days() == 30


def test_onboarding_preferences_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "config.json"))
    settings.save(
        "家人", 12,
        style_text="短句，少用表情",
        lang_text="zh",
        default_persona_text="warm",
        range_days_n=45,
    )
    assert settings.relationship() == "家人"
    assert settings.context() == 12
    assert settings.style() == "短句，少用表情"
    assert settings.default_persona() == "warm"
    assert settings.range_days() == 45
    assert settings.profile_of("任意会话")["persona"] == "warm"


def test_range_days_is_clamped(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "config.json"))
    settings.save(range_days_n=0)
    assert settings.range_days() == 1
    settings.save(range_days_n=99999)
    assert settings.range_days() == 3650
