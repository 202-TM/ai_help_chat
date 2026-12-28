# -*- coding: utf-8 -*-
"""回归测试：窗口维护设置、QQ 主窗捕获、关闭策略与切换提醒 UI。"""
import os

from app import chatapps, settings
from app.capture import _pick_chat_window


def test_window_maintenance_settings_roundtrip():
    assert settings.close_action() == "ask"
    assert settings.notify_on_switch() is True
    assert settings.qq_main_window() is True
    assert settings.global_hotkey() == "Alt+Q"

    settings.save(
        close_action_text="tray",
        notify_on_switch_on=False,
        qq_main_window_on=False,
        global_hotkey_text="Ctrl+Shift+R",
    )
    assert settings.close_action() == "tray"
    assert settings.notify_on_switch() is False
    assert settings.qq_main_window() is False
    assert settings.global_hotkey() == "Ctrl+Shift+R"

    settings.save(close_action_text="invalid", global_hotkey_text="")
    assert settings.close_action() == "ask"
    assert settings.global_hotkey() == ""


def test_qq_main_window_toggle_respects_popout_priority():
    main_win = (1, "QQ", 1200 * 800, chatapps.QQ)
    popout = (2, "测试好友", 600 * 500, chatapps.QQ)

    assert _pick_chat_window([main_win], allow_qq_main=False) is None
    assert _pick_chat_window([main_win], allow_qq_main=True) == (1, chatapps.QQ)
    assert _pick_chat_window([main_win, popout], allow_qq_main=True) == (2, chatapps.QQ)


def test_overlay_window_preferences_and_widgets_offscreen(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from app.overlay import Overlay, _CloseConfirmDialog, _SwitchToast

    app = QApplication.instance() or QApplication([])
    ov = Overlay(on_fill=lambda _text: None)
    try:
        ov._load_settings()
        assert ov.qqMainSwitch.isChecked() is True
        assert ov.switchNotifySwitch.isChecked() is True
        assert ov.closeActionBox.currentIndex() == 0
        assert ov.hotkeyBox.currentIndex() == 0

        ov._disable_switch_notify()
        assert settings.notify_on_switch() is False
        assert ov.switchNotifySwitch.isChecked() is False

        dlg = _CloseConfirmDialog(ov.win, icon_path=ov._brandIconPath, hotkey_label="Alt+Q")
        dlg.rememberCheck.setChecked(True)
        dlg._pick("tray")
        assert dlg.choice == "tray"
        assert dlg.remember() is True
        dlg.deleteLater()

        triggered = []
        toast = _SwitchToast(
            icon_path=ov._brandIconPath,
            on_generate=lambda: triggered.append("gen"),
            on_show=lambda: triggered.append("show"),
            on_disable=lambda: triggered.append("off"),
        )
        toast.popup("测试好友", "已切换监听窗口")
        toast._click_generate()
        assert triggered == ["gen"]
        toast.deleteLater()

        # Verify close-to-tray vs explicit-exit policy when tray is active
        class _FakeEvent:
            def __init__(self):
                self.accepted = None
            def accept(self):
                self.accepted = True
            def ignore(self):
                self.accepted = False

        monkeypatch.setattr(ov, "_tray_available", lambda: True)
        settings.save(close_action_text="tray")
        ev_tray = _FakeEvent()
        ov._handle_close_request(ev_tray)
        assert ev_tray.accepted is False

        settings.save(close_action_text="exit")
        ev_exit = _FakeEvent()
        ov._handle_close_request(ev_exit)
        assert ev_exit.accepted is True
    finally:
        ov.shutdown()
        ov.win.hide()
        app.processEvents()
