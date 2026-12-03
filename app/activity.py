# -*- coding: utf-8 -*-
"""运行过程可视化：内存中的步骤流，不落盘、不记录正文和密钥。

界面用同一个事件流展示“程序现在实际在做什么”：读取目录、按范围拉取、
请求模型、失败原因等。桌面端和手机归档页都可以从这里取快照。
"""
from __future__ import annotations

import re
import threading
import time

from PySide6.QtCore import QObject, Signal

MAX_ENTRIES = 300
_SECRET_PATTERNS = (
    re.compile(r"(?i)\bauthorization\s*[=:]\s*(?:bearer\s+)?\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{4,}"),
    re.compile(r"(?i)\b(token|key|secret)\s*[=:]\s*[^\s,&]+"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}"),
)


def redact(text: str) -> str:
    """去掉可能混进错误信息里的令牌，保留可读原因。"""
    out = str(text or "")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub(lambda m: m.group(1) + "=***" if m.groups() else "***", out)
    return out[:400]


class ActivityBus(QObject):
    entry_added = Signal(object)
    cleared = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._entries: list[dict] = []
        self._seq = 0

    def log(self, stage: str, text: str, *, level: str = "info", detail: str = "") -> dict:
        with self._lock:
            self._seq += 1
            entry = {
                "id": self._seq,
                "ts": time.time(),
                "clock": time.strftime("%H:%M:%S"),
                "stage": str(stage or "运行")[:8],
                "text": redact(text),
                "detail": redact(detail),
                "level": level if level in ("info", "busy", "success", "warning", "error") else "info",
            }
            self._entries.append(entry)
            del self._entries[:-MAX_ENTRIES]
        self.entry_added.emit(entry)
        return entry

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._entries]

    def latest(self) -> dict | None:
        with self._lock:
            return dict(self._entries[-1]) if self._entries else None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
        self.cleared.emit()


_BUS: ActivityBus | None = None


def bus() -> ActivityBus:
    global _BUS
    if _BUS is None:
        _BUS = ActivityBus()
    return _BUS


def log(stage: str, text: str, **kwargs) -> dict:
    return bus().log(stage, text, **kwargs)
