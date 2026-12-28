# -*- coding: utf-8 -*-
"""Windows 全局快捷键监听（纯 ctypes RegisterHotKey + Qt NativeEventFilter，零第三方依赖）。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os

from PySide6.QtCore import QAbstractNativeEventFilter

_WM_HOTKEY = 0x0312
_HOTKEY_ID = 0x4546  # "EF"

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_NOREPEAT = 0x4000

_PRESET_SPECS = {
    "Alt+Q": (_MOD_ALT | _MOD_NOREPEAT, ord("Q")),
    "Ctrl+Shift+R": (_MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, ord("R")),
    "Ctrl+Alt+A": (_MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT, ord("A")),
}


class GlobalHotkey(QAbstractNativeEventFilter):
    """为指定热键注册系统级 WM_HOTKEY，触发时回调 on_trigger()。"""

    def __init__(self, app, on_trigger):
        super().__init__()
        self._app = app
        self._on_trigger = on_trigger
        self._registered = False
        self._combo = ""
        self._installed = False

    def register(self, combo: str) -> tuple[bool, str]:
        self.unregister()
        combo = str(combo or "").strip()
        if not combo:
            self._combo = ""
            return True, ""
        spec = _PRESET_SPECS.get(combo)
        if spec is None:
            return False, f"不支持的快捷键：{combo}"
        if os.name != "nt":
            return False, "当前系统不支持 Windows 全局快捷键"
        # 无头/离屏测试环境不占用全局热键
        if (self._app.platformName() or "").lower() == "offscreen":
            self._combo = combo
            return True, ""
        mods, vk = spec
        try:
            ok = bool(ctypes.windll.user32.RegisterHotKey(None, _HOTKEY_ID, mods, vk))
        except Exception as exc:
            return False, f"快捷键注册失败：{exc}"
        if not ok:
            return False, f"快捷键 {combo} 已被其他软件占用，请在配置中更换"
        if not self._installed:
            self._app.installNativeEventFilter(self)
            self._installed = True
        self._registered = True
        self._combo = combo
        return True, ""

    def unregister(self) -> None:
        if self._registered and os.name == "nt":
            try:
                ctypes.windll.user32.UnregisterHotKey(None, _HOTKEY_ID)
            except Exception:
                pass
        self._registered = False
        if self._installed:
            try:
                self._app.removeNativeEventFilter(self)
            except Exception:
                pass
            self._installed = False

    def nativeEventFilter(self, event_type, message):
        if not self._registered:
            return False, 0
        try:
            if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == _WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                    if callable(self._on_trigger):
                        self._on_trigger()
                    return True, 0
        except Exception:
            pass
        return False, 0
