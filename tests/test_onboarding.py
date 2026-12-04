import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import json

from app import onboarding
from app.wechat_key_extract import KeyDiscoveryResult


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


def test_connect_wechat_writes_keys_and_rescans(monkeypatch, tmp_path):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    archive_root = tmp_path / "Moect" / "archives" / "acct"
    result = KeyDiscoveryResult(
        keys={"_db_storage": "D:/storage", "message_0.db": {"enc_key": "0" * 64, "salt": "0" * 32}},
        db_storage="D:/storage",
        account="acct",
    )
    monkeypatch.setattr(onboarding, "discover_wechat_keys", lambda: result)
    dialog = onboarding.OnboardingDialog()
    monkeypatch.setattr(dialog, "_on_wechat_connected", lambda: True)
    dialog._on_wechat_discovery(result)
    keys_file = archive_root / "keys.json"
    assert keys_file.is_file()
    assert json.loads(keys_file.read_text(encoding="utf-8"))["_db_storage"] == "D:/storage"
    assert dialog.wechatStatus.text() == "微信密钥已保存，会话列表正在载入。"
    dialog.deleteLater()


def test_connect_wechat_reports_failure_reason(monkeypatch):
    application = QApplication.instance() or QApplication([])
    result = KeyDiscoveryResult(reason="未检测到微信 4.x 主进程")
    monkeypatch.setattr(onboarding, "discover_wechat_keys", lambda: result)
    dialog = onboarding.OnboardingDialog()
    dialog.wechatCheckButton.setEnabled(False)
    dialog._on_wechat_discovery(result)
    assert dialog.wechatStatus.text() == "未检测到微信 4.x 主进程"
    assert dialog.wechatCheckButton.isEnabled()
    dialog.deleteLater()
