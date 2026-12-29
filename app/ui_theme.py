# -*- coding: utf-8 -*-
"""AI Help Chat (efHelpme) 抽象漫画分镜（Folded Directional Manga Zine）纯 PySide6 视觉系统。

遵循个人前端规范（personal-frontend v2.2 + frontend-core）：
- 造型语言：折角指向气泡、不规则折面卡片、阶梯折带标题、斜切平行四边形与冲刺箭头按钮、
  硬偏移墨影、漫画网点与斜切几何色块背景；拒绝呆板圆角盒子、毛玻璃与荧光辉光。
- 业务配色：与造型解耦，提供 4 套按场景配色（纸上阅读默认 / 效率工具 / 暗色创作 / 创意漫志），
  不锁死单一色盘，不默认黑红 Neon。
- 交互门禁：16×10 像素网格切屏（跟随当前场景底色与墨线接缝）、五类语义按钮、
  CARD_HOVER 轻触声（悬停 90ms 节流 + 点击 + 键盘激活）。
- 许可合规：100% 纯 PySide6（LGPL-3.0 动态链接）自研控件与矢量图标，零 GPL 依赖。
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QUrl,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

# --- 4 套业务场景配色（与 tokens-pop-zine.css 严格同源） ---------------------
SCENES: tuple[tuple[str, str, str], ...] = (
    ("reading", "纸上阅读", "#C6B698"),
    ("workspace", "效率工具", "#679BFF"),
    ("studio", "暗色创作", "#8564C9"),
    ("showcase", "创意漫志", "#F8E15C"),
)

PALETTES: dict[str, dict[str, str]] = {
    "reading": {
        "BG": "#F7F4ED",
        "SURFACE": "#FFFDF9",
        "SURFACE_RAISED": "#FFFFFF",
        "SURFACE_HOVER": "#EFE9DC",
        "SURFACE_ACCENT": "#EAF2EF",
        "SURFACE_WARM": "#FDF6E3",
        "LINE": "#26231F",
        "RULE": "#DCD4C6",
        "LINE_STRONG": "#26231F",
        "LINE_ACCENT": "#26231F",
        "TEXT": "#1D1B18",
        "TEXT_SOFT": "#443F38",
        "MUTED": "#6B645A",
        "ACCENT": "#1D645E",
        "ACCENT_HOVER": "#16504B",
        "ACCENT_PRESSED": "#103D39",
        "ACCENT_SOFT": "#1D645E",
        "ACCENT_TINT": "#EAF2EF",
        "ACCENT_TEXT": "#FFFFFF",
        "GOLD": "#92400E",
        "GOLD_BG": "#FEF5DB",
        "OK": "#166534",
        "WARN": "#92400E",
        "ERR": "#B91C1C",
        "DANGER_BG": "#B91C1C",
        "DANGER_TEXT": "#FFFFFF",
        "DANGER_LINE": "#26231F",
        "CANVAS_BG": "#EDE7DA",
        "BADGE_BG": "#26231F",
        "BADGE_TEXT": "#FFFDF9",
        "DOT": "#26231F",
        "FOCUS": "#1D645E",
    },
    "workspace": {
        "BG": "#F3F5F8",
        "SURFACE": "#FFFFFF",
        "SURFACE_RAISED": "#FFFFFF",
        "SURFACE_HOVER": "#E9F0FB",
        "SURFACE_ACCENT": "#E8F4FD",
        "SURFACE_WARM": "#FEF6DC",
        "LINE": "#222938",
        "RULE": "#D7DEE8",
        "LINE_STRONG": "#222938",
        "LINE_ACCENT": "#222938",
        "TEXT": "#161B26",
        "TEXT_SOFT": "#3A4456",
        "MUTED": "#5C677A",
        "ACCENT": "#2563EB",
        "ACCENT_HOVER": "#1D4ED8",
        "ACCENT_PRESSED": "#1E40AF",
        "ACCENT_SOFT": "#0F766E",
        "ACCENT_TINT": "#E9F0FB",
        "ACCENT_TEXT": "#FFFFFF",
        "GOLD": "#92400E",
        "GOLD_BG": "#FEF6DC",
        "OK": "#166534",
        "WARN": "#92400E",
        "ERR": "#B91C1C",
        "DANGER_BG": "#B91C1C",
        "DANGER_TEXT": "#FFFFFF",
        "DANGER_LINE": "#222938",
        "CANVAS_BG": "#E7ECF3",
        "BADGE_BG": "#222938",
        "BADGE_TEXT": "#FFFFFF",
        "DOT": "#222938",
        "FOCUS": "#2563EB",
    },
    "studio": {
        "BG": "#191C21",
        "SURFACE": "#22262E",
        "SURFACE_RAISED": "#2A303A",
        "SURFACE_HOVER": "#313A49",
        "SURFACE_ACCENT": "#273244",
        "SURFACE_WARM": "#2F281A",
        "LINE": "#CBD4E1",
        "RULE": "#38404E",
        "LINE_STRONG": "#CBD4E1",
        "LINE_ACCENT": "#CBD4E1",
        "TEXT": "#F1F5F9",
        "TEXT_SOFT": "#D5DCE6",
        "MUTED": "#98A4B6",
        "ACCENT": "#38BDF8",
        "ACCENT_HOVER": "#7DD3FC",
        "ACCENT_PRESSED": "#0EA5E9",
        "ACCENT_SOFT": "#7DD3FC",
        "ACCENT_TINT": "#273244",
        "ACCENT_TEXT": "#0F172A",
        "GOLD": "#FBBF24",
        "GOLD_BG": "#2F281A",
        "OK": "#4ADE80",
        "WARN": "#FBBF24",
        "ERR": "#F87171",
        "DANGER_BG": "#DC2626",
        "DANGER_TEXT": "#FFFFFF",
        "DANGER_LINE": "#CBD4E1",
        "CANVAS_BG": "#13161A",
        "BADGE_BG": "#CBD4E1",
        "BADGE_TEXT": "#191C21",
        "DOT": "#CBD4E1",
        "FOCUS": "#38BDF8",
    },
    "showcase": {
        "BG": "#F8E572",
        "SURFACE": "#FEF8F2",
        "SURFACE_RAISED": "#FFFFFF",
        "SURFACE_HOVER": "#E4F4FA",
        "SURFACE_ACCENT": "#E2F4FA",
        "SURFACE_WARM": "#FFF9E0",
        "LINE": "#1A1816",
        "RULE": "#E4D7C9",
        "LINE_STRONG": "#1A1816",
        "LINE_ACCENT": "#1A1816",
        "TEXT": "#1A1816",
        "TEXT_SOFT": "#38342F",
        "MUTED": "#5F5950",
        "ACCENT": "#C93826",
        "ACCENT_HOVER": "#B12F1E",
        "ACCENT_PRESSED": "#942416",
        "ACCENT_SOFT": "#0E7490",
        "ACCENT_TINT": "#E4F4FA",
        "ACCENT_TEXT": "#FFFFFF",
        "GOLD": "#92400E",
        "GOLD_BG": "#FEF5DB",
        "OK": "#166534",
        "WARN": "#92400E",
        "ERR": "#B91C1C",
        "DANGER_BG": "#B91C1C",
        "DANGER_TEXT": "#FFFFFF",
        "DANGER_LINE": "#1A1816",
        "CANVAS_BG": "#EED85B",
        "BADGE_BG": "#1A1816",
        "BADGE_TEXT": "#FEF8F2",
        "DOT": "#1A1816",
        "FOCUS": "#E04A38",
    },
}

_ALIASES = {"light": "reading", "dark": "studio"}
_THEME_MODE = "reading"

# 模块级语义颜色令牌（切换场景时同步刷新）
BG = PALETTES["reading"]["BG"]
SURFACE = PALETTES["reading"]["SURFACE"]
SURFACE_RAISED = PALETTES["reading"]["SURFACE_RAISED"]
SURFACE_HOVER = PALETTES["reading"]["SURFACE_HOVER"]
SURFACE_ACCENT = PALETTES["reading"]["SURFACE_ACCENT"]
SURFACE_WARM = PALETTES["reading"]["SURFACE_WARM"]
LINE = PALETTES["reading"]["LINE"]
RULE = PALETTES["reading"]["RULE"]
LINE_STRONG = PALETTES["reading"]["LINE_STRONG"]
LINE_ACCENT = PALETTES["reading"]["LINE_ACCENT"]
TEXT = PALETTES["reading"]["TEXT"]
TEXT_SOFT = PALETTES["reading"]["TEXT_SOFT"]
MUTED = PALETTES["reading"]["MUTED"]
ACCENT = PALETTES["reading"]["ACCENT"]
ACCENT_HOVER = PALETTES["reading"]["ACCENT_HOVER"]
ACCENT_PRESSED = PALETTES["reading"]["ACCENT_PRESSED"]
ACCENT_SOFT = PALETTES["reading"]["ACCENT_SOFT"]
ACCENT_TINT = PALETTES["reading"]["ACCENT_TINT"]
ACCENT_TEXT = PALETTES["reading"]["ACCENT_TEXT"]
GOLD = PALETTES["reading"]["GOLD"]
GOLD_BG = PALETTES["reading"]["GOLD_BG"]
OK = PALETTES["reading"]["OK"]
WARN = PALETTES["reading"]["WARN"]
ERR = PALETTES["reading"]["ERR"]
DANGER_BG = PALETTES["reading"]["DANGER_BG"]
DANGER_TEXT = PALETTES["reading"]["DANGER_TEXT"]
DANGER_LINE = PALETTES["reading"]["DANGER_LINE"]
CANVAS_BG = PALETTES["reading"]["CANVAS_BG"]
BADGE_BG = PALETTES["reading"]["BADGE_BG"]
BADGE_TEXT = PALETTES["reading"]["BADGE_TEXT"]
DOT = PALETTES["reading"]["DOT"]
FOCUS = PALETTES["reading"]["FOCUS"]

# 兼容别名
RED = ACCENT
RED_SOFT = ACCENT_SOFT
RED_DEEP = ACCENT_TINT

BUTTON_VARIANTS = ("primary", "secondary", "ghost", "danger", "icon")
ASSETS = (Path(__file__).resolve().parent / "assets").as_posix()


class _ThemeBus(QObject):
    changed = Signal(str)


_THEME_BUS: _ThemeBus | None = None


def theme_bus() -> _ThemeBus:
    global _THEME_BUS
    if _THEME_BUS is None:
        _THEME_BUS = _ThemeBus()
    return _THEME_BUS


def normalize_scene(mode: str | None) -> str:
    raw = str(mode or "").strip().lower()
    raw = _ALIASES.get(raw, raw)
    return raw if raw in PALETTES else "reading"


def current_theme() -> str:
    return _THEME_MODE


def scene_label(mode: str | None = None) -> str:
    key = normalize_scene(mode or _THEME_MODE)
    return dict((k, lbl) for k, lbl, _ in SCENES).get(key, "纸上阅读")


def is_dark() -> bool:
    return _THEME_MODE == "studio"


def _sync_tokens(mode: str) -> None:
    global _THEME_MODE, BG, SURFACE, SURFACE_RAISED, SURFACE_HOVER, SURFACE_ACCENT
    global SURFACE_WARM, LINE, RULE, LINE_STRONG, LINE_ACCENT, TEXT, TEXT_SOFT, MUTED
    global ACCENT, ACCENT_HOVER, ACCENT_PRESSED, ACCENT_SOFT, ACCENT_TINT, ACCENT_TEXT
    global GOLD, GOLD_BG, OK, WARN, ERR, DANGER_BG, DANGER_TEXT, DANGER_LINE
    global CANVAS_BG, BADGE_BG, BADGE_TEXT, DOT, FOCUS, RED, RED_SOFT, RED_DEEP

    mode = normalize_scene(mode)
    _THEME_MODE = mode
    p = PALETTES[mode]
    BG = p["BG"]
    SURFACE = p["SURFACE"]
    SURFACE_RAISED = p["SURFACE_RAISED"]
    SURFACE_HOVER = p["SURFACE_HOVER"]
    SURFACE_ACCENT = p["SURFACE_ACCENT"]
    SURFACE_WARM = p["SURFACE_WARM"]
    LINE = p["LINE"]
    RULE = p["RULE"]
    LINE_STRONG = p["LINE_STRONG"]
    LINE_ACCENT = p["LINE_ACCENT"]
    TEXT = p["TEXT"]
    TEXT_SOFT = p["TEXT_SOFT"]
    MUTED = p["MUTED"]
    ACCENT = p["ACCENT"]
    ACCENT_HOVER = p["ACCENT_HOVER"]
    ACCENT_PRESSED = p["ACCENT_PRESSED"]
    ACCENT_SOFT = p["ACCENT_SOFT"]
    ACCENT_TINT = p["ACCENT_TINT"]
    ACCENT_TEXT = p["ACCENT_TEXT"]
    GOLD = p["GOLD"]
    GOLD_BG = p["GOLD_BG"]
    OK = p["OK"]
    WARN = p["WARN"]
    ERR = p["ERR"]
    DANGER_BG = p["DANGER_BG"]
    DANGER_TEXT = p["DANGER_TEXT"]
    DANGER_LINE = p["DANGER_LINE"]
    CANVAS_BG = p["CANVAS_BG"]
    BADGE_BG = p["BADGE_BG"]
    BADGE_TEXT = p["BADGE_TEXT"]
    DOT = p["DOT"]
    FOCUS = p["FOCUS"]
    RED = ACCENT
    RED_SOFT = ACCENT_SOFT
    RED_DEEP = ACCENT_TINT


def build_global_qss(mode: str | None = None) -> str:
    key = normalize_scene(mode or _THEME_MODE)
    p = PALETTES[key]
    disabled_text = "#969087" if key != "studio" else "#6C7686"
    return f"""
QWidget {{
    color: {p["TEXT"]};
    selection-background-color: {p["ACCENT"]};
    selection-color: {p["ACCENT_TEXT"]};
    font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif;
}}
QWidget#assistantWindow {{
    background: transparent;
}}
QWidget#pageContent {{
    background: transparent;
}}
QScrollArea, QScrollArea > QWidget > QWidget {{
    background: transparent;
    border: none;
}}
QLabel {{
    background: transparent;
}}
QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QDateEdit, QSpinBox {{
    background: {p["SURFACE_RAISED"]};
    border: 1.5px solid {p["RULE"]};
    border-radius: 0px;
    padding: 7px 11px;
    color: {p["TEXT"]};
}}
QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover, QTextBrowser:hover,
QDateEdit:hover, QSpinBox:hover {{
    border: 1.5px solid {p["LINE"]};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QTextBrowser:focus,
QDateEdit:focus, QSpinBox:focus {{
    border: 1.5px solid {p["ACCENT"]};
    background: {p["SURFACE"]};
}}
QLineEdit:disabled, QPlainTextEdit:disabled {{
    background: {p["BG"]};
    color: {disabled_text};
}}
QComboBox {{
    background: {p["SURFACE_RAISED"]};
    border: 1.5px solid {p["RULE"]};
    border-radius: 0px;
    padding: 5px 24px 5px 10px;
    min-height: 22px;
    color: {p["TEXT"]};
}}
QComboBox:hover {{
    background: {p["SURFACE_HOVER"]};
    border: 1.5px solid {p["LINE"]};
}}
QComboBox:focus, QComboBox:on {{
    border: 1.5px solid {p["ACCENT"]};
}}
QComboBox:disabled {{
    background: {p["BG"]};
    color: {disabled_text};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
}}
QComboBox QAbstractItemView {{
    background: {p["SURFACE"]};
    border: 1.5px solid {p["LINE"]};
    border-radius: 0px;
    padding: 4px;
    color: {p["TEXT"]};
    outline: 0;
    selection-background-color: {p["BADGE_BG"]};
    selection-color: {p["BADGE_TEXT"]};
}}
QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    min-height: 22px;
}}
QComboBox QAbstractItemView::item:hover {{
    background: {p["SURFACE_HOVER"]};
    color: {p["TEXT"]};
}}
QComboBox QAbstractItemView::item:selected {{
    background: {p["BADGE_BG"]};
    color: {p["BADGE_TEXT"]};
}}
QDateEdit {{
    padding: 4px 26px 4px 10px;
    min-height: 22px;
}}
QDateEdit::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1.5px solid {p["RULE"]};
    background: transparent;
}}
QSpinBox {{
    padding: 2px 8px;
    min-height: 30px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    width: 18px;
    background: transparent;
    border-left: 1.5px solid {p["RULE"]};
}}
QDialog, QMessageBox {{
    background: {p["BG"]};
}}
QMessageBox QLabel {{
    color: {p["TEXT"]};
}}
QCalendarWidget QWidget {{
    background: {p["SURFACE"]};
    color: {p["TEXT"]};
}}
QCalendarWidget QToolButton {{
    color: {p["TEXT"]};
    background: transparent;
    padding: 4px 8px;
}}
QCalendarWidget QToolButton:hover {{
    background: {p["SURFACE_HOVER"]};
}}
QCalendarWidget QAbstractItemView:enabled {{
    background: {p["SURFACE"]};
    color: {p["TEXT"]};
    selection-background-color: {p["ACCENT"]};
    selection-color: {p["ACCENT_TEXT"]};
}}
QProgressBar {{
    background: {p["SURFACE"]};
    border: 1.5px solid {p["LINE"]};
    border-radius: 0px;
}}
QProgressBar::chunk {{
    background: {p["ACCENT"]};
    border-radius: 0px;
}}
QCheckBox {{
    spacing: 8px;
    color: {p["TEXT"]};
    background: transparent;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 0px;
    border: 1.5px solid {p["LINE"]};
    background: {p["SURFACE_RAISED"]};
}}
QCheckBox::indicator:hover {{
    border-color: {p["ACCENT"]};
}}
QCheckBox::indicator:checked {{
    background: {p["ACCENT"]};
    border-color: {p["ACCENT"]};
}}
QCheckBox:disabled {{
    color: {disabled_text};
}}
QListWidget {{
    background: {p["SURFACE_RAISED"]};
    border: 1.5px solid {p["RULE"]};
    border-radius: 0px;
    padding: 4px;
    color: {p["TEXT"]};
    outline: 0;
}}
QListWidget::item {{
    padding: 7px 9px;
    margin: 1px 0;
}}
QListWidget::item:hover {{
    background: {p["SURFACE_HOVER"]};
}}
QListWidget::item:selected {{
    background: {p["BADGE_BG"]};
    color: {p["BADGE_TEXT"]};
}}
QToolTip {{
    background: {p["SURFACE"]};
    color: {p["TEXT"]};
    border: 1.5px solid {p["LINE"]};
    border-radius: 0px;
    padding: 6px 9px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 2px 1px;
}}
QScrollBar::handle:vertical {{
    background: {p["RULE"]};
    border-radius: 0px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: {p["ACCENT"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    height: 0;
}}
QPushButton[pfVariant="link"] {{
    background: transparent;
    border: none;
    padding: 3px 6px;
    color: {p["ACCENT_SOFT"]};
    font-weight: 700;
    text-align: left;
}}
QPushButton[pfVariant="link"]:hover {{
    background: {p["SURFACE_HOVER"]};
    text-decoration: underline;
}}
QPushButton[pfVariant="link"]:focus {{
    border: 2px solid {p["FOCUS"]};
}}
QMessageBox QPushButton, QDialog QPushButton {{
    min-width: 68px;
}}
QMessageBox QPushButton[pfVariant="icon"], QDialog QPushButton[pfVariant="icon"] {{
    min-width: 0px;
}}
"""


GLOBAL_QSS = build_global_qss("reading")


def apply_theme(app: QApplication, mode: str | None = None) -> str:
    """应用当前场景配色；未显式传入时读取本机记忆（默认 reading 纸上阅读）。"""
    global GLOBAL_QSS
    if mode is None:
        saved = str(QSettings("ai_help_chat", "ui").value("theme_scene", "") or "").strip()
        if not saved:
            saved = str(QSettings("ai_help_chat", "ui").value("theme_mode", "reading") or "reading").strip()
        mode = normalize_scene(saved)
    else:
        mode = normalize_scene(mode)
        store = QSettings("ai_help_chat", "ui")
        store.setValue("theme_scene", mode)
        store.setValue("theme_mode", "dark" if mode == "studio" else "light")
        store.sync()
    _sync_tokens(mode)
    GLOBAL_QSS = build_global_qss(mode)
    if not QFontDatabase.families():
        for candidate in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc"):
            if Path(candidate).exists() and QFontDatabase.addApplicationFont(candidate) >= 0:
                break
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(GLOBAL_QSS)
    theme_bus().changed.emit(mode)
    return mode


def cycle_scene(app: QApplication) -> str:
    keys = [k for k, _, _ in SCENES]
    idx = keys.index(_THEME_MODE) if _THEME_MODE in keys else 0
    return apply_theme(app, keys[(idx + 1) % len(keys)])


def toggle_theme(app: QApplication) -> str:
    return cycle_scene(app)


# --- 抽象漫画背景绘制辅助（网点 + 斜切几何色块） ------------------------------
def paint_manga_canvas(painter: QPainter, rect: QRectF, *, draw_border: bool = True) -> None:
    """绘制低干扰漫画网点与斜切折面几何背景（替代呆板纯色底或模糊光斑）。"""
    painter.save()
    painter.fillRect(rect, QColor(BG))

    # 斜切折线几何色块（与 pop-zine.css body::before 同源）
    w, h = rect.width(), rect.height()
    if w > 40 and h > 40:
        slash = QPolygonF([
            QPointF(0.0, h * 0.72),
            QPointF(w * 0.66, h * 0.16),
            QPointF(w * 0.52, h * 0.42),
            QPointF(w, h * 0.22),
            QPointF(w, h * 0.49),
            QPointF(w * 0.26, h * 0.96),
            QPointF(w * 0.47, h * 0.67),
            QPointF(0.0, h),
        ])
        overlay = QColor(SURFACE)
        overlay.setAlpha(78 if _THEME_MODE != "studio" else 28)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(overlay)
        painter.drawPolygon(slash)

        # 简约低干扰漫画网点（16px 疏网点，保留漫画纸感而不喧宾夺主）
        dot_color = QColor(DOT)
        dot_color.setAlpha(14 if _THEME_MODE != "studio" else 16)
        painter.setBrush(dot_color)
        step = 16
        for y in range(6, int(h), step):
            for x in range(6, int(w), step):
                painter.drawRect(x, y, 1, 1)

    if draw_border:
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setBrush(Qt.NoBrush)
        frame_c = QColor(LINE)
        frame_c.setAlpha(165 if _THEME_MODE != "studio" else 130)
        painter.setPen(QPen(frame_c, 1.5))
        painter.drawRect(rect.adjusted(0.75, 0.75, -0.75, -0.75))
    painter.restore()


# --- 与 folded-frame.js 完全一致的像素级折角多边形生成器 ----------------------
def folded_polygon(w: float, h: float, shape: str = "panel", variant: int = 0) -> QPolygonF:
    """按容器实测像素 (w, h) 生成折角/指向尖尾轮廓，尖尾固定 24px 绝不拉伸变形。"""
    v = variant if variant in (0, 1, 2) else 0
    ridge = w * (0.44, 0.62, 0.51)[v]
    if shape == "ribbon":
        pts = [
            (2, 4), (ridge, 2), (w - 2, 4), (w - 10, h / 2.0), (w - 3, h - 3),
            (ridge, h - 5), (ridge - 6, h - 2), (2, h - 4), (9, h / 2.0),
        ]
    elif shape == "panel":
        pts = [
            (2, 6), (ridge, 2), (w - 3, 5), (w - 5, h * 0.42), (w - 2, h - 5),
            (ridge, h - 2), (6, h - 6), (2, h * 0.64), (5, h * 0.39),
        ]
    else:
        # bubble-left / bubble-right：固定 24px 阶梯折线尖尾，严格落在文字安全盒外
        y = min(20.0, max(8.0, h * 0.22))
        span = max(12.0, min(30.0, h - y - 10.0))
        tails = (
            [(26, y + span), (2, y + span * 0.75), (14, y + span * 0.50), (4, y + span * 0.25), (26, y)],
            [(26, y + span * 0.94), (2, y + span * 0.50), (26, y + span * 0.10)],
            [(26, y + span), (7, y + span * 0.84), (15, y + span * 0.56), (2, y + span * 0.31), (26, y)],
        )
        pts = [
            (26, 3 if v == 1 else 7),
            (ridge, 6 if v == 1 else 2),
            (w - 2, 2 if v == 1 else 5),
            (w - 6, h * 0.52),
            (w - 2, h - 4),
            (w - ridge, h - 2),
            (27, h - 7),
            *tails[v],
        ]
        if shape == "bubble-right":
            pts = [(w - px, py) for px, py in pts]
    return QPolygonF([QPointF(px, py) for px, py in pts])


# --- 矢量图标绘制（零外部字体 / 零 GPL 图标包） ------------------------------
def make_icon(name: str, color: str | None = None, size: int = 18) -> QIcon:
    """用 QPainter 绘制高 DPI 抗锯齿墨线几何图标。"""
    dpr = 2
    px = QPixmap(size * dpr, size * dpr)
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    stroke = QColor(color or TEXT)
    pen = QPen(stroke, 1.85, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    s = float(size)
    c = s / 2.0

    if name == "palette":
        # 四象限分镜场景色盘图标
        p.drawRect(QRectF(s * 0.16, s * 0.16, s * 0.30, s * 0.30))
        p.drawRect(QRectF(s * 0.54, s * 0.16, s * 0.30, s * 0.30))
        p.drawRect(QRectF(s * 0.16, s * 0.54, s * 0.30, s * 0.30))
        p.setBrush(QColor(ACCENT))
        p.drawRect(QRectF(s * 0.54, s * 0.54, s * 0.30, s * 0.30))
    elif name == "sun":
        r = s * 0.21
        p.drawEllipse(QPointF(c, c), r, r)
        for idx in range(8):
            ang = idx * math.pi / 4.0
            p.drawLine(
                QPointF(c + math.cos(ang) * (s * 0.31), c + math.sin(ang) * (s * 0.31)),
                QPointF(c + math.cos(ang) * (s * 0.42), c + math.sin(ang) * (s * 0.42)),
            )
    elif name == "moon":
        path = QPainterPath()
        path.moveTo(s * 0.62, s * 0.20)
        path.cubicTo(s * 0.36, s * 0.22, s * 0.22, s * 0.45, s * 0.30, s * 0.67)
        path.cubicTo(s * 0.38, s * 0.86, s * 0.64, s * 0.88, s * 0.78, s * 0.72)
        path.cubicTo(s * 0.58, s * 0.75, s * 0.45, s * 0.56, s * 0.52, s * 0.36)
        path.cubicTo(s * 0.54, s * 0.29, s * 0.58, s * 0.24, s * 0.62, s * 0.20)
        p.drawPath(path)
    elif name == "speaker":
        poly = QPainterPath()
        poly.moveTo(s * 0.16, s * 0.40)
        poly.lineTo(s * 0.34, s * 0.40)
        poly.lineTo(s * 0.52, s * 0.23)
        poly.lineTo(s * 0.52, s * 0.77)
        poly.lineTo(s * 0.34, s * 0.60)
        poly.lineTo(s * 0.16, s * 0.60)
        poly.closeSubpath()
        p.drawPath(poly)
        p.drawArc(QRectF(s * 0.54, s * 0.34, s * 0.22, s * 0.32), -50 * 16, 100 * 16)
        p.drawArc(QRectF(s * 0.58, s * 0.22, s * 0.30, s * 0.56), -52 * 16, 104 * 16)
    elif name == "mute":
        poly = QPainterPath()
        poly.moveTo(s * 0.16, s * 0.40)
        poly.lineTo(s * 0.34, s * 0.40)
        poly.lineTo(s * 0.52, s * 0.23)
        poly.lineTo(s * 0.52, s * 0.77)
        poly.lineTo(s * 0.34, s * 0.60)
        poly.lineTo(s * 0.16, s * 0.60)
        poly.closeSubpath()
        p.drawPath(poly)
        p.drawLine(QPointF(s * 0.65, s * 0.38), QPointF(s * 0.85, s * 0.62))
        p.drawLine(QPointF(s * 0.85, s * 0.38), QPointF(s * 0.65, s * 0.62))
    elif name == "help":
        p.drawEllipse(QRectF(s * 0.15, s * 0.15, s * 0.70, s * 0.70))
        arc = QPainterPath()
        arc.moveTo(s * 0.38, s * 0.39)
        arc.cubicTo(s * 0.39, s * 0.28, s * 0.61, s * 0.28, s * 0.61, s * 0.40)
        arc.cubicTo(s * 0.61, s * 0.48, s * 0.50, s * 0.49, s * 0.50, s * 0.57)
        p.drawPath(arc)
        p.setBrush(stroke)
        p.drawEllipse(QPointF(s * 0.50, s * 0.69), 1.0, 1.0)
    elif name == "history":
        p.drawArc(QRectF(s * 0.16, s * 0.16, s * 0.68, s * 0.68), 35 * 16, 295 * 16)
        p.drawLine(QPointF(s * 0.50, s * 0.30), QPointF(s * 0.50, s * 0.52))
        p.drawLine(QPointF(s * 0.50, s * 0.52), QPointF(s * 0.66, s * 0.60))
        p.drawLine(QPointF(s * 0.17, s * 0.24), QPointF(s * 0.17, s * 0.39))
        p.drawLine(QPointF(s * 0.17, s * 0.39), QPointF(s * 0.32, s * 0.39))
    elif name == "settings":
        p.drawEllipse(QPointF(c, c), s * 0.15, s * 0.15)
        for idx in range(8):
            ang = idx * math.pi / 4.0
            p.drawLine(
                QPointF(c + math.cos(ang) * (s * 0.27), c + math.sin(ang) * (s * 0.27)),
                QPointF(c + math.cos(ang) * (s * 0.38), c + math.sin(ang) * (s * 0.38)),
            )
        p.drawEllipse(QPointF(c, c), s * 0.27, s * 0.27)
    elif name == "minimize":
        p.drawLine(QPointF(s * 0.22, s * 0.52), QPointF(s * 0.78, s * 0.52))
    elif name == "close":
        p.drawLine(QPointF(s * 0.24, s * 0.24), QPointF(s * 0.76, s * 0.76))
        p.drawLine(QPointF(s * 0.76, s * 0.24), QPointF(s * 0.24, s * 0.76))
    elif name == "return":
        p.drawLine(QPointF(s * 0.76, s * 0.50), QPointF(s * 0.24, s * 0.50))
        p.drawLine(QPointF(s * 0.46, s * 0.26), QPointF(s * 0.24, s * 0.50))
        p.drawLine(QPointF(s * 0.46, s * 0.74), QPointF(s * 0.24, s * 0.50))
    elif name == "sync":
        p.drawArc(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64), 25 * 16, 135 * 16)
        p.drawArc(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64), 205 * 16, 135 * 16)
        p.drawLine(QPointF(s * 0.66, s * 0.20), QPointF(s * 0.79, s * 0.32))
        p.drawLine(QPointF(s * 0.79, s * 0.32), QPointF(s * 0.64, s * 0.36))
        p.drawLine(QPointF(s * 0.34, s * 0.80), QPointF(s * 0.21, s * 0.68))
        p.drawLine(QPointF(s * 0.21, s * 0.68), QPointF(s * 0.36, s * 0.64))
    elif name == "copy":
        p.drawRect(QRectF(s * 0.36, s * 0.32, s * 0.44, s * 0.48))
        path = QPainterPath()
        path.moveTo(s * 0.64, s * 0.32)
        path.lineTo(s * 0.64, s * 0.22)
        path.lineTo(s * 0.24, s * 0.22)
        path.lineTo(s * 0.24, s * 0.66)
        path.lineTo(s * 0.36, s * 0.66)
        p.drawPath(path)
    elif name == "delete":
        p.drawLine(QPointF(s * 0.22, s * 0.30), QPointF(s * 0.78, s * 0.30))
        p.drawLine(QPointF(s * 0.38, s * 0.20), QPointF(s * 0.62, s * 0.20))
        p.drawRect(QRectF(s * 0.28, s * 0.30, s * 0.44, s * 0.50))
        p.drawLine(QPointF(s * 0.43, s * 0.44), QPointF(s * 0.43, s * 0.68))
        p.drawLine(QPointF(s * 0.57, s * 0.44), QPointF(s * 0.57, s * 0.68))
    elif name == "search":
        p.drawEllipse(QPointF(s * 0.44, s * 0.44), s * 0.24, s * 0.24)
        p.drawLine(QPointF(s * 0.62, s * 0.62), QPointF(s * 0.82, s * 0.82))
    elif name == "target":
        p.drawEllipse(QPointF(c, c), s * 0.28, s * 0.28)
        p.drawEllipse(QPointF(c, c), s * 0.08, s * 0.08)
        p.drawLine(QPointF(c, s * 0.08), QPointF(c, s * 0.22))
        p.drawLine(QPointF(c, s * 0.78), QPointF(c, s * 0.92))
        p.drawLine(QPointF(s * 0.08, c), QPointF(s * 0.22, c))
        p.drawLine(QPointF(s * 0.78, c), QPointF(s * 0.92, c))
    elif name == "bolt":
        bolt = QPolygonF([
            QPointF(s * 0.42, s * 0.08),
            QPointF(s * 0.86, s * 0.08),
            QPointF(s * 0.54, s * 0.42),
            QPointF(s * 0.84, s * 0.42),
            QPointF(s * 0.20, s * 0.94),
            QPointF(s * 0.40, s * 0.54),
            QPointF(s * 0.14, s * 0.54),
        ])
        p.setBrush(QColor(ACCENT))
        p.drawPolygon(bolt)
    elif name == "sparkle":
        star = QPainterPath()
        star.moveTo(c, s * 0.12)
        star.lineTo(c + s * 0.12, c - s * 0.12)
        star.lineTo(s * 0.88, c)
        star.lineTo(c + s * 0.12, c + s * 0.12)
        star.lineTo(c, s * 0.88)
        star.lineTo(c - s * 0.12, c + s * 0.12)
        star.lineTo(s * 0.12, c)
        star.lineTo(c - s * 0.12, c - s * 0.12)
        star.closeSubpath()
        p.setBrush(QColor(ACCENT))
        p.drawPath(star)
    elif name == "eye":
        path = QPainterPath()
        path.moveTo(s * 0.14, c)
        path.quadTo(c, s * 0.20, s * 0.86, c)
        path.quadTo(c, s * 0.80, s * 0.14, c)
        p.drawPath(path)
        p.drawEllipse(QPointF(c, c), s * 0.12, s * 0.12)
    elif name == "eye_off":
        path = QPainterPath()
        path.moveTo(s * 0.14, c)
        path.quadTo(c, s * 0.20, s * 0.86, c)
        path.quadTo(c, s * 0.80, s * 0.14, c)
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.22, s * 0.78), QPointF(s * 0.78, s * 0.22))
    else:
        p.drawEllipse(QPointF(c, c), s * 0.22, s * 0.22)

    p.end()
    return QIcon(px)


# --- 五类斜切 / 冲刺箭头语义按钮（外层矩形焦点环 + 内层折角剪裁） ------------
class MangaButton(QPushButton):
    """抽象漫画五类按钮：primary(冲刺箭头) / secondary / ghost / danger / icon。

    遵循 ui-shaped-focus-and-safe-box：外层矩形保留完整命中区与可见焦点框，
    内层自绘斜切/箭头轮廓与硬偏移墨影，文字始终端正不倾斜。
    """

    def __init__(self, kind: str = "secondary", text: str = "", parent: QWidget | None = None,
                 swatch: str | None = None):
        super().__init__(text, parent)
        self._kind = kind if kind in BUTTON_VARIANTS else "secondary"
        self._swatch = swatch
        self._hovered = False
        self._kbd_focus = False
        self.setProperty("pfVariant", self._kind)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setFocusPolicy(Qt.TabFocus)
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(13 if self._kind != "primary" else 13)
        f.setWeight(QFont.Bold if self._kind in ("primary", "danger") else QFont.DemiBold)
        self.setFont(f)
        self.setStyleSheet("QPushButton { background: transparent; border: none; outline: none; }")
        theme_bus().changed.connect(self.update)

    def focusInEvent(self, event) -> None:
        self._kbd_focus = event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._kbd_focus = False
        self.update()
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:
        self._kbd_focus = False
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        tw = fm.horizontalAdvance(self.text())
        icon_w = (self.iconSize().width() + 6) if not self.icon().isNull() else 0
        extra_x = 34 if self._kind == "primary" else 28
        return QSize(max(64, tw + icon_w + extra_x), max(34, fm.height() + 14))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _shape_poly(self, rect: QRectF) -> QPolygonF:
        x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
        ym = (y0 + y1) / 2.0
        skew = min(6.0, max(2.0, rect.width() * 0.16))
        if self._kind == "primary":
            tip = min(11.0, max(6.0, rect.width() * 0.16))
            return QPolygonF([
                QPointF(x0 + skew, y0),
                QPointF(x1 - tip, y0),
                QPointF(x1, ym),
                QPointF(x1 - tip, y1),
                QPointF(x0, y1),
            ])
        return QPolygonF([
            QPointF(x0 + skew, y0),
            QPointF(x1, y0),
            QPointF(x1 - skew, y1),
            QPointF(x0, y1),
        ])

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        enabled = self.isEnabled()
        pressed = self.isDown() and enabled
        hovered = self._hovered and enabled and not pressed
        checked = self.isCheckable() and self.isChecked()

        # 留出硬偏移阴影空间与焦点外框空间
        pad_x, pad_y = 3.0, 3.0
        shift_x = 2.0 if pressed else (0.0 if not hovered else -1.0)
        shift_y = 2.0 if pressed else (0.0 if not hovered else -1.0)
        body = QRectF(pad_x + shift_x, pad_y + shift_y,
                      max(10.0, self.width() - pad_x * 2 - 2.0),
                      max(10.0, self.height() - pad_y * 2 - 2.0))

        draw_chrome = (self._kind != "ghost") or hovered or pressed or checked
        if checked:
            fill = QColor(BADGE_BG)
            fg = QColor(BADGE_TEXT)
        elif self._kind == "primary":
            fill = QColor(ACCENT_PRESSED if pressed else (ACCENT_HOVER if hovered else ACCENT))
            fg = QColor(ACCENT_TEXT)
        elif self._kind == "danger":
            fill = QColor(DANGER_BG)
            fg = QColor(DANGER_TEXT)
        elif self._kind == "secondary":
            fill = QColor(SURFACE_HOVER if hovered else SURFACE_RAISED)
            fg = QColor(TEXT)
        else:
            fill = QColor(SURFACE_HOVER if hovered else SURFACE)
            fg = QColor(TEXT if hovered else TEXT_SOFT)

        border = QColor(LINE)
        if self._kind == "icon" and not hovered and not pressed and not checked:
            border = QColor(RULE)
        if not enabled:
            fill.setAlpha(120)
            fg.setAlpha(135)
            border.setAlpha(120)

        poly = self._shape_poly(body)
        if draw_chrome:
            # 简约漫画硬偏移墨影（主按钮/悬停给清晰硬影，次要按钮微轻硬影，图标常态零负担）
            if not pressed and enabled:
                if self._kind in ("primary", "danger") or checked:
                    sh_dx, sh_dy = (3.0, 3.0) if hovered else (2.2, 2.2)
                    sh_col = QColor(LINE)
                    sh_col.setAlpha(185 if _THEME_MODE != "studio" else 135)
                elif hovered:
                    sh_dx, sh_dy = (2.2, 2.2)
                    sh_col = QColor(LINE)
                    sh_col.setAlpha(135 if _THEME_MODE != "studio" else 110)
                elif self._kind == "secondary":
                    sh_dx, sh_dy = (1.6, 1.6)
                    sh_col = QColor(LINE)
                    sh_col.setAlpha(46 if _THEME_MODE != "studio" else 70)
                else:
                    sh_dx, sh_dy, sh_col = 0.0, 0.0, None
                if sh_col is not None:
                    shadow_poly = poly.translated(sh_dx, sh_dy)
                    p.setPen(Qt.NoPen)
                    p.setBrush(sh_col)
                    p.drawPolygon(shadow_poly)

            stroke_w = 1.6 if self._kind in ("primary", "danger") or hovered or checked else 1.35
            p.setPen(QPen(border, stroke_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(fill)
            p.drawPolygon(poly)

            if self._swatch:
                # 场景色块斜条（与 pop-zine.css [data-scene]::after 同源）
                p.save()
                clip = QPainterPath()
                clip.addPolygon(poly)
                p.setClipPath(clip)
                sw = QPolygonF([
                    QPointF(body.left(), body.top()),
                    QPointF(body.left() + 14.0, body.top()),
                    QPointF(body.left() + 8.0, body.bottom()),
                    QPointF(body.left() - 2.0, body.bottom()),
                ])
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(self._swatch))
                p.drawPolygon(sw)
                p.restore()

        # 居中绘制正向图标与文字（严禁倾斜文字）
        text_rect = body.adjusted(
            14.0 if self._swatch else 8.0, 0.0,
            -12.0 if self._kind == "primary" else -8.0, 0.0,
        )
        p.setPen(fg)
        p.setFont(self.font())
        if not self.icon().isNull() and self.text():
            iw = self.iconSize().width()
            ih = self.iconSize().height()
            tw = self.fontMetrics().horizontalAdvance(self.text())
            total = iw + 6 + tw
            sx = text_rect.center().x() - total / 2.0
            iy = text_rect.center().y() - ih / 2.0
            self.icon().paint(p, int(sx), int(iy), iw, ih)
            p.drawText(QRectF(sx + iw + 6, text_rect.top(), tw + 4, text_rect.height()),
                       Qt.AlignVCenter | Qt.AlignLeft, self.text())
        elif not self.icon().isNull():
            iw, ih = self.iconSize().width(), self.iconSize().height()
            self.icon().paint(p, int(body.center().x() - iw / 2.0), int(body.center().y() - ih / 2.0), iw, ih)
        else:
            p.drawText(text_rect, Qt.AlignCenter, self.text())

        # 仅键盘 Tab 导航时显示轻量化沿形描边，鼠标点击绝不弹出外层矩形辅助框
        if self._kbd_focus and self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(ACCENT), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolygon(poly)


def make_button(kind: str, text: str = "", parent: QWidget | None = None) -> QPushButton:
    return MangaButton(kind, text, parent)


class ThemeIconButton(MangaButton):
    """斜切墨线矢量图标按钮，主题切换时自动刷新图标颜色。"""

    def __init__(self, icon_name: str, parent: QWidget | None = None, size: int = 32, icon_px: int = 16):
        self._icon_name = icon_name
        self._icon_px = icon_px
        super().__init__("icon", "", parent)
        self.setFixedSize(size, size)
        self.setIconSize(QSize(icon_px, icon_px))
        self._refresh_icon()
        theme_bus().changed.connect(self._refresh_icon)

    def sizeHint(self) -> QSize:
        return self.size()

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name
        self._refresh_icon()

    def _refresh_icon(self, *_args) -> None:
        self.setIcon(make_icon(self._icon_name, TEXT, self._icon_px))


def make_icon_button(icon, parent: QWidget | None = None) -> QPushButton:
    if isinstance(icon, str):
        return ThemeIconButton(icon, parent)
    button = MangaButton("icon", "", parent)
    button.setFixedSize(32, 32)
    if icon is not None:
        button.setIcon(icon.icon() if hasattr(icon, "icon") else icon)
    button.setIconSize(QSize(16, 16))
    return button


class SurfaceCard(QFrame):
    """抽象漫画折角卡片 / 指向气泡 / 折带（按实测像素动态绘制，无圆角，硬偏移墨影）。"""

    def __init__(self, parent: QWidget | None = None, accent: bool = False,
                 warm: bool = False, shape: str = "panel", variant: int = 0):
        super().__init__(parent)
        self.accent = accent
        self.warm = warm
        self.shape = shape
        self.variant = variant % 3
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        theme_bus().changed.connect(self.update)

    def setBorderRadius(self, _radius: int) -> None:
        self.update()

    def paintEvent(self, event) -> None:
        w = float(self.width())
        h = float(self.height())
        if w < 16 or h < 16:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # 简约漫画硬偏移墨影（保留平涂零模糊漫画感，减轻大面积黑影压迫）
        is_bubble = self.shape in ("bubble-left", "bubble-right")
        is_ribbon = self.shape == "ribbon"
        sh = 2.6 if (is_bubble or self.accent or is_ribbon) else 2.2
        shadow_x = -sh if self.shape == "bubble-right" else sh
        shadow_y = sh
        draw_w = w - 5.0
        draw_h = h - 5.0
        offset_x = 3.5 if self.shape == "bubble-right" else 1.0
        offset_y = 1.0

        poly = folded_polygon(draw_w, draw_h, self.shape, self.variant).translated(offset_x, offset_y)
        border = QColor(LINE)
        if is_ribbon and self.accent:
            fill = QColor(BADGE_BG)
        else:
            fill = QColor(SURFACE_ACCENT if self.accent else (SURFACE_WARM if self.warm else SURFACE))

        # 轻盈实色硬偏移墨影（零模糊：普通卡片轻柔印影，气泡/折带清晰硬影）
        shadow_color = QColor(LINE)
        if is_ribbon:
            shadow_color.setAlpha(150 if _THEME_MODE != "studio" else 110)
        elif is_bubble or self.accent:
            shadow_color.setAlpha(88 if _THEME_MODE != "studio" else 96)
        else:
            shadow_color.setAlpha(44 if _THEME_MODE != "studio" else 72)
        p.setPen(Qt.NoPen)
        p.setBrush(shadow_color)
        p.drawPolygon(poly.translated(shadow_x, shadow_y))

        # 折面主体 + 1.5px 细腻钢笔墨线（气泡/折带 1.7px）
        stroke_w = 1.7 if (is_bubble or is_ribbon or self.accent) else 1.45
        p.setPen(QPen(border, stroke_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(fill)
        p.drawPolygon(poly)

        # 推荐气泡/折面顶部左侧点缀短青条（在安全盒边缘，不侵占正文）
        if self.accent and self.shape == "panel":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ACCENT))
            p.drawRect(QRectF(offset_x + 7.0, offset_y + 10.0, 3.0, max(14.0, draw_h - 22.0)))


class PillSwitch(QAbstractButton):
    """抽象漫画硬边墨线开关（替代圆润胶囊，保留 checkedChanged 兼容信号）。"""

    checkedChanged = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self._kbd_focus = False
        self._on_text = ""
        self._off_text = ""
        self._pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(120)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_pos)
        self.toggled.connect(self._on_toggled)
        theme_bus().changed.connect(self.update)
        self._update_size()

    def _set_pos(self, val) -> None:
        self._pos = float(val)
        self.update()

    def _on_toggled(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if _reduced_motion():
            self._pos = target
            self.update()
        else:
            self._anim.stop()
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(target)
            self._anim.start()
        self.checkedChanged.emit(checked)

    def setChecked(self, checked: bool) -> None:
        self._anim.stop()
        was = self.isChecked()
        super().setChecked(bool(checked))
        if bool(checked) == was or self.signalsBlocked():
            self._pos = 1.0 if checked else 0.0
            self.update()

    def setOnText(self, text: str) -> None:
        self._on_text = text or ""
        self._update_size()

    def setOffText(self, text: str) -> None:
        self._off_text = text or ""
        self._update_size()

    def _active_text(self) -> str:
        return self._on_text if self.isChecked() else self._off_text

    def _update_size(self) -> None:
        fm = self.fontMetrics()
        tw = max(fm.horizontalAdvance(self._on_text), fm.horizontalAdvance(self._off_text))
        w = 44 + (tw + 8 if tw > 0 else 0)
        self.setFixedSize(w, 26)
        self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        tw = max(fm.horizontalAdvance(self._on_text), fm.horizontalAdvance(self._off_text))
        return QSize(44 + (tw + 8 if tw > 0 else 0), 26)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        track_w, track_h = 38.0, 20.0
        y0 = (self.height() - track_h) / 2.0
        track = QRectF(2.0, y0, track_w, track_h)
        skew = 4.0
        poly = QPolygonF([
            QPointF(track.left() + skew, track.top()),
            QPointF(track.right(), track.top()),
            QPointF(track.right() - skew, track.bottom()),
            QPointF(track.left(), track.bottom()),
        ])

        border = QColor(LINE)
        sh = QColor(LINE)
        sh.setAlpha(60 if _THEME_MODE != "studio" else 80)
        p.setPen(Qt.NoPen)
        p.setBrush(sh)
        p.drawPolygon(poly.translated(1.5, 1.5))

        fill = QColor(ACCENT if self._pos > 0.5 else SURFACE_RAISED)
        if not self.isEnabled():
            fill.setAlpha(120)
        p.setPen(QPen(border, 1.5))
        p.setBrush(fill)
        p.drawPolygon(poly)

        knob_w, knob_h = 13.0, 12.0
        kx = track.left() + 5.0 + (track_w - knob_w - 10.0) * self._pos
        ky = y0 + (track_h - knob_h) / 2.0
        knob_poly = QPolygonF([
            QPointF(kx + 2.0, ky),
            QPointF(kx + knob_w, ky),
            QPointF(kx + knob_w - 2.0, ky + knob_h),
            QPointF(kx, ky + knob_h),
        ])
        p.setPen(QPen(border, 1.5))
        p.setBrush(QColor(ACCENT_TEXT if self._pos > 0.5 else BADGE_BG))
        p.drawPolygon(knob_poly)

        txt = self._active_text()
        if txt:
            p.setPen(QColor(TEXT if self.isEnabled() else MUTED))
            text_rect = QRectF(track.right() + 7.0, 0, self.width() - track.right() - 7.0, self.height())
            p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, txt)

        if self._kbd_focus and self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(ACCENT), 2.0))
            p.drawPolygon(poly)

    def focusInEvent(self, event) -> None:
        self._kbd_focus = event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._kbd_focus = False
        self.update()
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:
        self._kbd_focus = False
        super().mousePressEvent(event)


class StudioComboBox(QComboBox):
    """硬边墨线下拉框：自绘清晰折线箭头，兼容 setText 接口。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self._display_override: str | None = None
        theme_bus().changed.connect(self.update)

    def setText(self, text: str) -> None:
        idx = self.findText(text)
        if idx >= 0:
            self._display_override = None
            self.setCurrentIndex(idx)
        else:
            self._display_override = text
            self.update()

    def setCurrentIndex(self, index: int) -> None:
        self._display_override = None
        super().setCurrentIndex(index)

    def wheelEvent(self, event) -> None:
        # 防止在滚动设置/主界面时误触滚轮意外切换语言、模型或关系下拉项
        event.ignore()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(MUTED if not self.isEnabled() else TEXT), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 13.0
        cy = self.height() / 2.0
        p.drawLine(QPointF(cx - 4.0, cy - 2.0), QPointF(cx, cy + 2.4))
        p.drawLine(QPointF(cx, cy + 2.4), QPointF(cx + 4.0, cy - 2.0))


class StudioEditableComboBox(StudioComboBox):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setEditable(True)
        if self.lineEdit() is not None:
            self.lineEdit().setFrame(False)

    def text(self) -> str:
        return self.currentText()

    def setText(self, text: str) -> None:
        self.setEditText(text or "")


class StudioSearchEdit(QLineEdit):
    """带内置搜索图标与清除信号的硬边搜索框。"""

    searchSignal = Signal(str)
    clearSignal = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._search_action = QAction(make_icon("search", MUTED, 15), "", self)
        self.addAction(self._search_action, QLineEdit.LeadingPosition)
        self.setClearButtonEnabled(True)
        self.returnPressed.connect(lambda: self.searchSignal.emit(self.text()))
        self.textChanged.connect(self._on_text_changed)
        theme_bus().changed.connect(self._refresh_icon)

    def _refresh_icon(self, *_args) -> None:
        self._search_action.setIcon(make_icon("search", MUTED, 15))

    def _on_text_changed(self, text: str) -> None:
        if not text:
            self.clearSignal.emit()


class StudioPasswordEdit(QLineEdit):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._shown = False
        self.setEchoMode(QLineEdit.Password)
        self._toggle_action = QAction(make_icon("eye", MUTED, 15), "", self)
        self._toggle_action.triggered.connect(self._toggle_echo)
        self.addAction(self._toggle_action, QLineEdit.TrailingPosition)
        theme_bus().changed.connect(self._refresh_icon)

    def _toggle_echo(self) -> None:
        self._shown = not self._shown
        self.setEchoMode(QLineEdit.Normal if self._shown else QLineEdit.Password)
        self._refresh_icon()

    def _refresh_icon(self, *_args) -> None:
        self._toggle_action.setIcon(make_icon("eye_off" if self._shown else "eye", MUTED, 15))


class StudioHyperlinkButton(QPushButton):
    def __init__(self, url: str = "", text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._url = str(url or "")
        self.setProperty("pfVariant", "link")
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._open)

    @property
    def url(self) -> str:
        return self._url

    def setUrl(self, url: str) -> None:
        self._url = str(url or "")

    def _open(self) -> None:
        if self._url:
            QDesktopServices.openUrl(QUrl(self._url))


class StudioProgressBar(QWidget):
    """硬边墨线斜纹滑块进度条（替代柔和圆角条）。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self._offset = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(1100)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setLoopCount(-1)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._on_tick)
        theme_bus().changed.connect(self.update)

    def _on_tick(self, value) -> None:
        self._offset = float(value)
        self.update()

    def start(self) -> None:
        if _reduced_motion():
            self._offset = 0.35
            self.update()
            return
        if self._anim.state() != QVariantAnimation.Running:
            self._anim.start()

    def stop(self) -> None:
        self._anim.stop()
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(SURFACE))
        seg_w = max(56.0, self.width() * 0.32)
        x = -seg_w + (self.width() + seg_w) * self._offset
        p.fillRect(QRectF(x, 1.0, seg_w, self.height() - 2.0), QColor(ACCENT))
        p.setPen(QPen(QColor(LINE), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0))


class StudioCheckBox(QCheckBox):
    """硬边墨线方框复选框，选中绘制高对比对勾。"""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        theme_bus().changed.connect(self.update)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self.isChecked():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box_y = (self.height() - 17.0) / 2.0
        pen = QPen(QColor(ACCENT_TEXT), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(4.2, box_y + 8.8), QPointF(7.4, box_y + 12.0))
        p.drawLine(QPointF(7.4, box_y + 12.0), QPointF(13.2, box_y + 5.4))


def make_label(text: str = "", size: int = 14, color: str | None = None,
               bold: bool = False, parent: QWidget | None = None) -> QLabel:
    label = QLabel(text, parent)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(size)
    font.setWeight(QFont.Bold if bold else QFont.Normal)
    label.setFont(font)
    if color:
        label.setStyleSheet(f"QLabel {{ color: {color}; background: transparent; }}")
    return label


def set_label_color(label: QLabel, color: str) -> None:
    label.setStyleSheet(f"QLabel {{ color: {color}; background: transparent; }}")


# --- 动效与 CARD_HOVER 轻触声（严格遵循 personal-frontend 交付门禁） ----------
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
    """CARD_HOVER 轻触声：悬停（90ms 节流）、点击与键盘激活，支持静音与禁用/隐藏守卫。"""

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
    """16×10 像素网格切屏（覆盖 → 交换 → 揭示），跟随当前场景底色与墨线接缝。

    严格遵循 personal-frontend transitions.md：不添加黑红 Neon 辉光，
    使用当前场景 `--pf-ground`（BG）和 `--pf-border`（LINE）接缝；减少动态效果时跳过。
    """

    COLS = 16
    ROWS = 10
    COVER_MS = 210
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
        if amount <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)
        cell_w = self.width() / self.COLS
        cell_h = self.height() / self.ROWS
        max_dist = (self.COLS - 1) + (self.ROWS - 1) * 1.35
        ground = QColor(BG)
        seam = QColor(LINE)
        for row in range(self.ROWS):
            for col in range(self.COLS):
                dist = (col + row * 1.35) if self._phase == "cover" else (
                    (self.COLS - 1 - col) + (self.ROWS - 1 - row) * 1.35
                )
                delay = (dist / max_dist) * 0.45
                local = max(0.0, min(1.0, (amount - delay) / 0.55))
                if local <= 0.0:
                    continue
                rect = QRectF(col * cell_w, row * cell_h, cell_w + 0.5, cell_h + 0.5)
                fill = QColor(ground)
                fill.setAlpha(int(255 * local))
                painter.fillRect(rect, fill)
                pen_c = QColor(seam)
                pen_c.setAlpha(int(72 * local))
                painter.setPen(QPen(pen_c, 1))
                painter.drawRect(rect.adjusted(0, 0, -1, -1))


# 兼容别名
SmoothTransition = PixelTransition
CheckBox = StudioCheckBox
ComboBox = StudioComboBox
EditableComboBox = StudioEditableComboBox
HyperlinkButton = StudioHyperlinkButton
IndeterminateProgressBar = StudioProgressBar
LineEdit = QLineEdit
ListWidget = QListWidget
PasswordLineEdit = StudioPasswordEdit
PlainTextEdit = QPlainTextEdit
ScrollArea = QScrollArea
SearchLineEdit = StudioSearchEdit
SwitchButton = PillSwitch
