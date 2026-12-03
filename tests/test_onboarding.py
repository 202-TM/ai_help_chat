from app import onboarding


def test_save_api_key_rejects_short_key(monkeypatch):
    calls = []
    monkeypatch.setattr(onboarding.settings, "save", lambda **kwargs: calls.append(kwargs))
    ok, message = onboarding.save_api_key("   ")
    assert not ok
    assert "不完整" in message
    assert calls == []


def test_save_api_key_persists_trimmed_value(monkeypatch):
    calls = []
    monkeypatch.setattr(onboarding.settings, "save", lambda **kwargs: calls.append(kwargs))
    ok, message = onboarding.save_api_key("  sk-test-123456789  ")
    assert ok
    assert "已保存" in message
    assert calls == [{"llm_key_text": "sk-test-123456789"}]


def test_save_api_key_reports_failure(monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(onboarding.settings, "save", boom)
    ok, message = onboarding.save_api_key("sk-test-123456789")
    assert not ok
    assert "保存失败" in message
