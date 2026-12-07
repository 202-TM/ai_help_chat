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


def test_discovery_completion_runs_on_gui_thread(monkeypatch):
    from PySide6.QtCore import QThread, QThreadPool, Slot

    application = QApplication.instance() or QApplication([])
    threads = []

    class Dialog(onboarding.OnboardingDialog):
        @Slot(object)
        def _on_wechat_discovery(self, result):
            threads.append(QThread.currentThread())
            super()._on_wechat_discovery(result)

    monkeypatch.setattr(onboarding, "discover_wechat_keys", lambda: KeyDiscoveryResult(reason="test failure"))
    dialog = Dialog()
    dialog._check_wechat_connected()
    assert QThreadPool.globalInstance().waitForDone(3000)
    application.processEvents()
    assert threads == [application.thread()]
    assert dialog.wechatCheckButton.isEnabled()
    dialog.deleteLater()


def test_discovery_save_failure_restores_retry(monkeypatch, tmp_path):
    from pathlib import Path

    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    dialog = onboarding.OnboardingDialog()
    dialog.wechatCheckButton.setEnabled(False)

    def denied(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "mkdir", denied)
    dialog._on_wechat_discovery(KeyDiscoveryResult(keys={"key": "test"}, db_storage=tmp_path, account="acct"))
    assert dialog.wechatCheckButton.isEnabled()
    assert "失败" in dialog.wechatStatus.text()
    dialog.deleteLater()


def _setup_dialog(monkeypatch, tmp_path, *, connected=True):
    from PySide6.QtCore import QSettings
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(onboarding.settings, "_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(onboarding.settings, "has_key", lambda: True)
    monkeypatch.setattr(onboarding, "QSettings", lambda *args: QSettings(str(tmp_path / "guide.ini"), QSettings.IniFormat))
    applied, completed = [], []
    row = {"title": "Synthetic friend · QQ 私聊", "profile_key": "qq:test:private:friend"}
    def apply(payload):
        applied.append(payload)
        return True
    monkeypatch.setattr(onboarding, "mark_seen", lambda: completed.append(True))
    dialog = onboarding.OnboardingDialog(has_key=True, list_conversations=lambda p, q: [row],
        source_status=lambda: {"qq": True, "qq_live": connected}, apply_session=apply)
    return application, dialog, applied, completed


def test_setup_completion_applies_the_selected_session_without_another_settings_visit(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path)
    dialog.scopePeer.setCurrentIndex(1)
    dialog.sessionAuto.setChecked(True)
    dialog.sessionBackground.setText("project friend")
    dialog._finish()
    assert len(applied) == 1
    assert applied[0]["profile_key"] == "qq:test:private:friend"
    assert applied[0]["auto"] and applied[0]["listen"] and applied[0]["restore"]
    assert applied[0]["background"] == "project friend"
    assert completed == [True]
    dialog.deleteLater()


def test_setup_does_not_claim_completion_without_an_object_or_live_source(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path, connected=False)
    dialog._finish()
    assert applied == [] and completed == []
    assert "选择" in dialog.finishStatus.text()
    dialog.scopePeer.setCurrentIndex(1)
    dialog._finish()
    assert "实时源未连接" in dialog.finishStatus.text()
    assert applied == [] and completed == []
    dialog.sessionListen.setChecked(False)
    dialog._finish()
    assert len(applied) == 1
    dialog.deleteLater()


def test_setup_blocks_invalid_dates_and_keeps_input_on_apply_failure(monkeypatch, tmp_path):
    from PySide6.QtCore import QDate
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path)
    dialog.scopePeer.setCurrentIndex(1)
    dialog.scopeFrom.setDate(QDate(2026, 12, 8))
    dialog.scopeTo.setDate(QDate(2026, 12, 1))
    dialog._finish()
    assert applied == [] and completed == []
    dialog.scopeTo.setDate(QDate(2026, 12, 9))
    dialog.sessionBackground.setText("keep this input")
    dialog._apply_session = lambda p: (_ for _ in ()).throw(OSError("failure"))
    dialog._finish()
    assert dialog.sessionBackground.text() == "keep this input"
    assert "保存失败" in dialog.finishStatus.text()
    assert completed == []
    assert dialog.nextButton.isEnabled()
    dialog.deleteLater()


def test_preferences_save_when_advancing_and_showing_is_not_completion(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path)
    dialog.transition.play = lambda swap: swap()
    dialog.show()
    application.processEvents()
    assert completed == []
    dialog._index = 3
    dialog.styleEdit.setText("short answers")
    dialog.contextSpin.setValue(12)
    dialog.rangeSpin.setValue(7)
    dialog._step(1)
    data = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert data["context"] == 12 and data["range_days"] == 7
    assert data["style"] == "short answers"
    assert dialog._index == 4
    dialog.hide()
    dialog.deleteLater()


def test_reopening_guide_reads_existing_session_generation_preferences(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path)
    onboarding.settings.save_session_reply("qq:test:private:friend", "auto", 20)
    dialog.scopePeer.setCurrentIndex(1)
    assert dialog.sessionAuto.isChecked()
    assert dialog.sessionContext.value() == 20
    dialog.deleteLater()


def test_scope_error_survives_catalog_refresh_and_focuses_the_missing_object(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path)
    dialog._index = 4
    dialog.pages.setCurrentIndex(4)
    dialog._sync_footer()
    dialog.show()
    application.processEvents()
    dialog.pages.currentWidget().verticalScrollBar().setValue(9999)
    dialog._step(1)
    before = dialog.validationNote.text()
    assert "还没有选择聊天对象" in before
    assert dialog.validationNote.isVisible()
    assert dialog.nextButton.text() == "选择一个聊天对象"
    assert dialog.scopePeer.hasFocus()
    dialog._load_scope_options()
    application.processEvents()
    assert dialog.validationNote.text() == before
    assert dialog.validationNote.isVisible()
    assert "已加载" in dialog.scopeStatus.text()
    dialog.hide()
    dialog.deleteLater()


def test_history_continue_is_explicit_and_keeps_the_selected_persona_and_dates(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path, connected=False)
    dialog.transition.play = lambda swap: swap()
    dialog._index = 4
    dialog.pages.setCurrentIndex(4)
    dialog._sync_footer()
    dialog.scopePeer.setCurrentIndex(1)
    dialog.sessionBackground.setText("keep my relationship")
    selected_date = dialog.scopeFrom.date()
    dialog.sessionAuto.setChecked(True)
    dialog._step(1)
    assert dialog._index == 4
    assert "实时源未连接" in dialog.validationNote.text()
    assert not dialog.historyContinueButton.isHidden()
    # A background list update must not erase the recovery action either.
    dialog._load_scope_options()
    assert not dialog.historyContinueButton.isHidden()
    dialog._continue_with_history()
    assert dialog._index == 5
    assert not dialog.sessionListen.isChecked()
    assert not dialog.sessionAuto.isChecked()
    assert dialog.sessionBackground.text() == "keep my relationship"
    assert dialog.scopeFrom.date() == selected_date
    dialog._finish()
    assert applied[0]["listen"] is False and applied[0]["auto"] is False
    dialog.deleteLater()


def test_source_page_gives_actual_window_steps_and_does_not_call_archive_live(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path, connected=False)
    assert "双击目标联系人或群" in dialog.sourceInstructions.text()
    assert "独立聊天窗口" in dialog.sourceInstructions.text()
    assert "输入框" in dialog.sourceInstructions.text()
    assert "新消息接收：未连接" in dialog.sourceStatus.text()
    assert "一键安装连接" in dialog.sourceNextAction.text()
    assert "不要在这里反复等待" in dialog.sourceNextAction.text()
    assert dialog.qqDownload.url == "https://im.qq.com/pcqq/"
    dialog.transition.play = lambda swap: swap()
    dialog._index = 1
    dialog._source_history_continue()
    assert dialog._index == 2
    assert not dialog.sessionListen.isChecked() and not dialog.sessionAuto.isChecked()
    dialog.deleteLater()


def test_source_recheck_updates_real_state_without_launching_or_reading_messages(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path, connected=False)
    state = {"qq": True, "qq_service": False, "qq_live": True, "qq_count": 2}
    dialog._source_status = lambda: state
    dialog._render_source_status()
    assert "新消息接收：未连接" in dialog.sourceStatus.text()
    def reconnect():
        state['qq_service'] = True
    dialog._recheck_sources = reconnect
    dialog._request_source_recheck()
    assert "通道已连接" in dialog.sourceStatus.text()
    assert "这一步已满足" in dialog.sourceNextAction.text()
    assert applied == []
    dialog.sourceBox.setCurrentIndex(1)
    assert "扫码登录" in dialog.sourceInstructions.text()
    assert "完成标准" in dialog.sourceStatus.text()
    assert dialog.wechatDownload.url == "https://pc.weixin.qq.com/"
    dialog.deleteLater()


def test_bundled_window_receiver_can_start_without_an_external_qq_source(monkeypatch, tmp_path):
    application, dialog, applied, completed = _setup_dialog(monkeypatch, tmp_path, connected=False)
    dialog._source_status = lambda: {"qq": True, "qq_service": True, "qq_window": True, "qq_live": False}
    dialog._render_source_status()
    assert '窗口接收已内置' in dialog.sourceNextAction.text()
    assert '只建立基线' in dialog.sourceNextAction.text()
    dialog.scopePeer.setCurrentIndex(1)
    payload = dialog._scope_payload()
    assert payload['listen'] is True
    dialog.deleteLater()
