# -*- coding: utf-8 -*-
"""个人界面的视觉层：黑红 Neon tokens、五类按钮、轻触音效与像素网格切屏。

视觉方向来自本地 personal-frontend skill；这里只做视觉与表现，不改变业务状态。
所有颜色、间距和动效都应有语义名，页面里不要再散落品牌红。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QRectF, QSettings, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QPushButton, QWidget

from qfluentwidgets import (
    Theme,
    setTheme,
    setThemeColor,
)

# --- tokens ---------------------------------------------------------------
BG = "#03050a"
SURFACE = "#080d17"
SURFACE_RAISED = "#0d1422"
SURFACE_ACCENT = "#140a0f"
LINE = "#1c2536"
LINE_ACCENT = "#3d1620"
TEXT = "#e9f2ff"
TEXT_SOFT = "#c7d3e6"
MUTED = "#8ea0bd"
RED = "#e63946"
RED_SOFT = "#ff6b76"
RED_DEEP = "#2a0c12"
OK = "#3ddc97"
WARN = "#f5a524"
ERR = "#ff5d5d"

BUTTON_VARIANTS = ("primary", "secondary", "ghost", "danger", "icon")
ASSETS = (Path(__file__).resolve().parent / "assets").as_posix()

GLOBAL_QSS = f"""
QWidget {{
    color: {TEXT};
    selection-background-color: {RED};
    selection-color: #ffffff;
}}
QWidget#assistantWindow {{
    background: {BG};
    border: 1px solid {LINE};
    border-radius: 14px;
}}
QWidget#pageContent {{ background: transparent; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QLabel {{ background: transparent; }}
QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QComboBox, QDateEdit, QSpinBox {{
    background: {SURFACE_RAISED};
    border: 1px solid {LINE};
    border-radius: 6px;
    padding: 6px 8px;
    color: {TEXT};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QTextBrowser:focus,
QComboBox:focus, QDateEdit:focus, QSpinBox:focus {{
    border: 1px solid {RED};
}}
QDialog, QMessageBox {{ background: #0b1220; }}
QMessageBox QLabel {{ color: {TEXT}; }}
QCalendarWidget QWidget {{ background: #0b1220; color: {TEXT}; }}
QComboBox QAbstractItemView {{
    background: {SURFACE_RAISED};
    border: 1px solid {LINE};
    color: {TEXT};
    selection-background-color: {RED_DEEP};
    selection-color: {TEXT};
}}
QDateEdit {{ padding: 2px 24px 2px 6px; min-height: 20px; }}
QDateEdit::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 18px;
    border-left: 1px solid {LINE};
    background: transparent;
}}
QDateEdit::down-arrow {{
    image: url("{ASSETS}/chevron-down.png");
    width: 9px; height: 9px;
}}
QSpinBox {{ padding: 0px 8px; min-height: 32px; }}
QProgressBar {{
    background: {SURFACE_RAISED};
    border: 1px solid {LINE};
    border-radius: 2px;
}}
QProgressBar::chunk {{
    background: {RED};
    border-radius: 2px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    width: 18px;
    background: transparent;
    border-left: 1px solid {LINE};
}}
QSpinBox::up-arrow {{
    image: url("{ASSETS}/chevron-up.png");
    width: 9px; height: 9px;
}}
QSpinBox::down-arrow {{
    image: url("{ASSETS}/chevron-down.png");
    width: 9px; height: 9px;
}}
QListWidget {{
    background: {SURFACE};
    border: 1px solid {LINE};
    border-radius: 6px;
    color: {TEXT};
}}
QListWidget::item {{ padding: 6px 4px; border-radius: 4px; }}
QListWidget::item:hover {{ background: {SURFACE_RAISED}; }}
QListWidget::item:selected {{ background: {RED_DEEP}; color: {TEXT}; }}
QToolTip {{
    background: {SURFACE_RAISED};
    color: {TEXT};
    border: 1px solid {LINE};
    padding: 5px 7px;
}}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 4px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: {RED_DEEP}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ height: 0; }}
QPushButton[pfVariant="secondary"] {{
    background: {SURFACE_RAISED};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 5px 14px;
    min-height: 20px;
}}
QPushButton[pfVariant="secondary"]:hover {{ border: 1px solid {LINE_ACCENT}; background: #111a2a; }}
QPushButton[pfVariant="secondary"]:pressed {{ background: {RED_DEEP}; }}
QPushButton[pfVariant="secondary"]:focus {{ border: 1px solid {RED}; }}
QPushButton[pfVariant="secondary"]:disabled {{ color: #6c7a90; border-color: #141b28; background: {SURFACE}; }}

QPushButton[pfVariant="primary"] {{
    background: {RED};
    color: #ffffff;
    border: 1px solid {RED_SOFT};
    border-radius: 4px;
    padding: 5px 14px;
    min-height: 20px;
    font-weight: 600;
}}
QPushButton[pfVariant="primary"]:hover {{ background: #f04552; }}
QPushButton[pfVariant="primary"]:pressed {{ background: #bf2430; }}
QPushButton[pfVariant="primary"]:focus {{ border: 1px solid #ffd0d5; }}
QPushButton[pfVariant="primary"]:disabled {{ background: #3a1a1f; color: #9a7a80; border-color: #3a1a1f; }}

QPushButton[pfVariant="ghost"] {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 5px 14px;
    min-height: 20px;
    color: {TEXT_SOFT};
}}
QPushButton[pfVariant="ghost"]:hover {{ background: {SURFACE_RAISED}; border-color: {LINE}; color: {TEXT}; }}
QPushButton[pfVariant="ghost"]:pressed {{ background: {RED_DEEP}; }}
QPushButton[pfVariant="ghost"]:focus {{ border: 1px solid {RED}; }}
QPushButton[pfVariant="ghost"]:disabled {{ color: #4a5668; background: transparent; }}

QPushButton[pfVariant="danger"] {{
    background: {SURFACE_ACCENT};
    color: {RED_SOFT};
    border: 1px solid {LINE_ACCENT};
    border-radius: 4px;
    padding: 5px 14px;
    min-height: 20px;
}}
QPushButton[pfVariant="danger"]:hover {{ border-color: {RED}; color: #ffd0d5; }}
QPushButton[pfVariant="danger"]:pressed {{ background: {RED_DEEP}; }}
QPushButton[pfVariant="danger"]:focus {{ border: 1px solid {RED_SOFT}; }}
QPushButton[pfVariant="danger"]:disabled {{ color: #7d5a60; border-color: #2a171c; background: {SURFACE}; }}

QPushButton[pfVariant="icon"] {{
    background: transparent;
    border: 1px solid transparent;
    padding: 0;
    border-radius: 4px;
}}
QPushButton[pfVariant="icon"]:hover {{ background: {SURFACE_RAISED}; border-color: {LINE}; }}
QPushButton[pfVariant="icon"]:pressed {{ background: {RED_DEEP}; }}
QPushButton[pfVariant="icon"]:focus {{ border: 1px solid {RED}; }}
QPushButton[pfVariant="icon"]:disabled {{ background: transparent; }}

QMessageBox QPushButton, QDialog QPushButton {{
    background: {SURFACE_RAISED};
    color: {TEXT};
    border: 1px solid {LINE};
    border-radius: 4px;
    padding: 5px 14px;
    min-width: 72px;
}}
QMessageBox QPushButton:hover, QDialog QPushButton:hover {{ border-color: {RED}; }}
"""


def apply_theme(app: QApplication) -> None:
    """把 Fluent 主题和全局 QSS 统一到黑红 Neon。"""
    setTheme(Theme.DARK)
    setThemeColor(RED, save=False)
    if not QFontDatabase.families():
        # 无桌面字体缓存的渲染环境（如 offscreen 预览）补一份系统中文字体。
        for candidate in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc"):
            if Path(candidate).exists() and QFontDatabase.addApplicationFont(candidate) >= 0:
                break
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(GLOBAL_QSS)


def make_button(kind: str, text: str = "", parent: QWidget | None = None):
    """五类语义按钮：primary / secondary / ghost / danger / icon。"""
    kind = kind if kind in BUTTON_VARIANTS else "secondary"
    button = QPushButton(text, parent)
    button.setProperty("pfVariant", kind)
    button.setCursor(Qt.PointingHandCursor)
    return button


def make_icon_button(icon, parent: QWidget | None = None):
    button = QPushButton(parent)
    button.setProperty("pfVariant", "icon")
    button.setFixedSize(32, 32)
    button.setCursor(Qt.PointingHandCursor)
    if icon is not None:
        button.setIcon(icon.icon() if hasattr(icon, "icon") else icon)
    button.setIconSize(button.size() * 0.5)
    return button


def _reduced_motion() -> bool:
    """Windows 的“减少动画效果”开关；读不到就按正常动效处理。"""
    try:
        import ctypes

        enabled = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
        return not bool(enabled.value)
    except Exception:
        return False


class ClickSound(QObject):
    """按钮悬停/点击的 CARD_HOVER 轻触声，全局静音与 90ms 节流。"""

    MIN_GAP = 0.09

    def __init__(self, app: QApplication):
        super().__init__(app)
        self._store = QSettings("ai_help_chat", "ui")
        self._muted = bool(self._store.value("sound_muted", False, type=bool))
        self._last = 0.0
        self._path = Path(__file__).resolve().parent / "assets" / "blog-button-tick.wav"
        app.installEventFilter(self)

    @property
    def muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._store.setValue("sound_muted", self._muted)

    def toggle(self) -> bool:
        self.set_muted(not self._muted)
        return self._muted

    def eventFilter(self, obj, event):
        if isinstance(obj, QAbstractButton) and obj.isEnabled() and obj.isVisible():
            kind = event.type()
            if kind in (QEvent.Enter, QEvent.MouseButtonPress):
                self.play()
            elif kind == QEvent.KeyPress and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
                self.play()
        return False

    def play(self) -> None:
        if self._muted or not self._path.exists():
            return
        now = time.monotonic()
        if now - self._last < self.MIN_GAP:
            return
        self._last = now
        try:
            import winsound

            winsound.PlaySound(
                str(self._path),
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
        except Exception:
            pass


class PixelTransition(QWidget):
    """覆盖 → 交换 → 揭示 的像素网格切屏，约 420ms。"""

    COLS = 16
    ROWS = 10
    COVER_MS = 200
    REVEAL_MS = 220

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.hide()
        self._progress = 0.0
        self._phase = "cover"
        self._swap = None
        self._running = False
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._on_value)
        self._anim.finished.connect(self._advance)

    @property
    def running(self) -> bool:
        return self._running

    def play(self, swap) -> bool:
        """遮罩闭合后执行 swap；并发调用直接拒绝，不叠加遮罩。"""
        if self._running:
            return False
        if _reduced_motion():
            swap()
            return True
        self._running = True
        self._swap = swap
        self._phase = "cover"
        self._progress = 0.0
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        try:
            self.grabKeyboard()
        except Exception:
            pass
        self.setCursor(Qt.ArrowCursor)
        self._anim.stop()
        self._anim.setDuration(self.COVER_MS)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()
        return True

    def _on_value(self, value) -> None:
        self._progress = float(value)
        self.update()

    def _advance(self) -> None:
        if self._phase == "cover":
            swap = self._swap
            self._swap = None
            try:
                if swap is not None:
                    swap()
            finally:
                self._phase = "reveal"
                self._anim.stop()
                self._anim.setDuration(self.REVEAL_MS)
                self._anim.setStartValue(1.0)
                self._anim.setEndValue(0.0)
                self._anim.start()
        else:
            self._running = False
            self._phase = "cover"
            self._progress = 0.0
            try:
                self.releaseKeyboard()
            except Exception:
                pass
            self.hide()

    def paintEvent(self, event) -> None:
        amount = self._progress
        if amount <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)
        cell_w = self.width() / self.COLS
        cell_h = self.height() / self.ROWS
        total = self.COLS * self.ROWS
        for row in range(self.ROWS):
            for col in range(self.COLS):
                delay = ((col * 7 + row * 3) % total) / total * 0.55
                local = max(0.0, min(1.0, (amount - delay) / 0.45))
                if local <= 0:
                    continue
                rect = QRectF(col * cell_w, row * cell_h, cell_w, cell_h)
                painter.fillRect(rect, QColor(5, 7, 12, int(255 * local)))
                pen = QPen(QColor(230, 57, 70, int(110 * local)))
                pen.setWidthF(1)
                painter.setPen(pen)
                painter.drawRect(rect.adjusted(0, 0, -1, -1))

