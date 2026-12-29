# -*- coding: utf-8 -*-
"""抽象漫画分镜风格置顶回复助手：回复建议、运行过程与独立设置页。发送始终由用户确认。"""
import os
import threading
import html as html_lib
from datetime import datetime
from math import isfinite
from types import SimpleNamespace

from PySide6.QtCore import QDate, QEvent, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidgetItem,
    QMenu, QPushButton, QSizeGrip, QSizePolicy, QProgressBar, QStackedWidget, QSystemTrayIcon,
    QTextBrowser, QVBoxLayout, QWidget,
)

from app import activity, i18n, provider_state, settings, ui_theme as ui
from app.hotkey import GlobalHotkey
from app.spotlight_tour import SpotlightTourOverlay, TourStep
from app.ui_theme import (
    CheckBox, ComboBox, EditableComboBox, HyperlinkButton, IndeterminateProgressBar,
    LineEdit, ListWidget, PasswordLineEdit, PlainTextEdit, ScrollArea, SearchLineEdit,
    SwitchButton,
)
from app.chatapps import ARCHIVED_GROUP_CHAT, is_archived_chat, is_archived_group, is_wechat_archived
from app.qq_group import QQGroupPane
from app.version import VERSION
from core import llm, personas, providers
from core.questions import CHOICE_LABELS
from app.i18n import LANGUAGES, T, bind

_LOG_LINES = 300
_RELATIONSHIPS = [
    ("恋人", "romantic partners"), ("朋友", "friends"), ("同事", "colleagues"),
    ("家人", "family"), ("自定义", None),
]


def _find_app_icon() -> str:
    import sys
    roots = [os.path.dirname(os.path.abspath(__file__))]
    if getattr(sys, "_MEIPASS", None):
        roots.insert(0, os.path.join(sys._MEIPASS, "app"))
    for base in roots:
        cand = os.path.join(base, "assets", "app-icon.png")
        if os.path.isfile(cand):
            return cand
    return ""


def _choice(answers, name):
    return T(CHOICE_LABELS[name].get((answers.get(name) or {}).get("choice"), "暂未判断"))


def _role_color(role: str | None) -> str:
    return {
        "text": ui.TEXT,
        "soft": ui.TEXT_SOFT,
        "muted": ui.MUTED,
        "accent": ui.ACCENT_SOFT,
        "badge_text": ui.BADGE_TEXT,
        "ok": ui.OK,
        "warn": ui.WARN,
        "err": ui.ERR,
        "gold": ui.GOLD,
    }.get(role or "text", role or ui.TEXT)


class _ThemedLabel(QLabel):
    """随日/夜主题自动刷新前景色与可选徽章底色的文本标签。"""

    def __init__(self, text="", size=14, role="text", bold=False, pill=False, parent=None):
        super().__init__(text, parent)
        self._role = role or "text"
        self._pill = pill
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(not pill)
        self.setMinimumWidth(0)
        self.setSizePolicy(
            QSizePolicy.Maximum if pill else QSizePolicy.Expanding,
            QSizePolicy.Preferred,
        )
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(size)
        font.setWeight(QFont.DemiBold if bold else QFont.Normal)
        self.setFont(font)
        self._apply_role()
        ui.theme_bus().changed.connect(self._apply_role)

    def set_role(self, role: str) -> None:
        self._role = role
        self._apply_role()

    def _apply_role(self, *_args) -> None:
        color = _role_color(self._role)
        if self._pill:
            if self._role == "accent":
                bg, fg = ui.BADGE_BG, ui.BADGE_TEXT
            elif self._role in ("warn", "gold"):
                bg, fg = ui.GOLD_BG, ui.WARN
            elif self._role == "ok":
                bg, fg = ui.ACCENT_TINT, ui.OK
            else:
                bg, fg = ui.SURFACE_RAISED, color
            self.setStyleSheet(
                f"QLabel {{ color: {fg}; background: {bg}; border: 1px solid {ui.RULE if self._role == 'muted' else ui.LINE}; "
                f"border-radius: 0px; padding: 2px 9px; }}"
            )
        else:
            self.setStyleSheet(f"QLabel {{ color: {color}; background: transparent; }}")


class _FitCombo(ComboBox):
    """长名字不撑开窄布局；纯 QComboBox 原生省略并补充悬浮全文提示。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(0)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(6)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.currentTextChanged.connect(self._sync_tip)

    def _sync_tip(self, text):
        if text:
            self.setToolTip(text)


def _label(text="", size=14, color=None, bold=False, parent=None, pill=False):
    return _ThemedLabel(text, size=size, role=color or "text", bold=bold, pill=pill, parent=parent)


def _tlabel(source, *args, **kwargs):
    return bind(_label("", *args, **kwargs), source)


def _tool(icon_name, title, callback, parent=None, size=30):
    button = ui.ThemeIconButton(icon_name, parent, size=size, icon_px=15)
    bind(button, title, "setToolTip")
    bind(button, title, "setAccessibleName")
    button.clicked.connect(callback)
    return button


def _hairline(parent=None, strong=False) -> QFrame:
    line = QFrame(parent)
    line.setFixedHeight(2 if strong else 1)
    def _paint(*_args):
        c = ui.LINE if strong else ui.RULE
        line.setStyleSheet(f"QFrame {{ background: {c}; border: none; }}")
    _paint()
    ui.theme_bus().changed.connect(_paint)
    return line


def _ribbon_heading(source, size=17, parent=None) -> ui.SurfaceCard:
    """漫画阶梯折带区块标题（黑底反白折带，与 pop-zine.css .heading h2 同源）。"""
    wrap = ui.SurfaceCard(parent, accent=True, shape="ribbon", variant=0)
    wrap.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    wrap.setMinimumHeight(max(30, size + 16))
    lay = QHBoxLayout(wrap)
    lay.setContentsMargins(16, 5, 18, 7)
    lbl = _tlabel(source, size, "badge_text", True, parent=wrap)
    lbl.setWordWrap(False)
    lbl.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    lay.addWidget(lbl)
    return wrap


class _Surface(ui.SurfaceCard):
    """抽象漫画折角卡片 / 指向气泡 / 折带。"""
    pass


class _Fetched(QObject):
    """取模型列表的后台线程 → 主线程：控件组、请求凭据、模型 id、失败原因。"""
    done = Signal(object, object, list, str)


class _SearchKeyFilter(QObject):
    """搜索框支持 ↑/↓ 选会话、Enter 切换会话、Ctrl+Enter 切换并立即分析、Esc 收起。"""
    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Escape and self._owner.searchCard.isVisible():
                self._owner._close_search_results()
                return True
            if obj is self._owner.searchEdit and self._owner.searchCard.isVisible():
                count = self._owner.searchList.count()
                if key in (Qt.Key_Down, Qt.Key_Up) and count > 0:
                    cur = self._owner.searchList.currentRow()
                    step = 1 if key == Qt.Key_Down else -1
                    nxt = max(0, min(count - 1, (0 if cur < 0 else cur + step)))
                    self._owner.searchList.setCurrentRow(nxt)
                    return True
            if key in (Qt.Key_Return, Qt.Key_Enter) and self._owner.searchCard.isVisible():
                analyze_now = bool(event.modifiers() & Qt.ControlModifier)
                if self._owner._activate_selected_search_item(analyze_now=analyze_now):
                    return True
        return super().eventFilter(obj, event)


class _TitleBar(QWidget):
    """只有标题栏可拖动，选择正文或按按钮不会意外移动窗口。"""
    def __init__(self, parent):
        super().__init__(parent)
        self._drag = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.window().pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag is not None and event.buttons() & Qt.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        super().mouseReleaseEvent(event)


class _ActivityStrip(QPushButton):
    """标题栏下方的实时状态胶囊：一条克制清晰的“程序现在在做什么”。"""

    def __init__(self, on_open, parent=None):
        super().__init__(parent)
        self._full = ""
        self._entry = None
        self.setProperty("pfVariant", "ghost")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(0)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setIconSize(QSize(13, 13))
        self.setAccessibleName("运行过程 · 当前步骤")
        self.clicked.connect(on_open)
        ui.theme_bus().changed.connect(self._restyle)
        self.set_entry(None)

    def minimumSizeHint(self):
        return QSize(72, 28)

    def set_entry(self, entry: dict | None):
        self._entry = entry
        if entry is None:
            self._full = "运行过程 · 等待程序执行步骤"
            tip = "点击查看程序运行过程"
        else:
            clock = str(entry.get("clock", ""))
            stage = str(entry.get("stage", ""))
            text = str(entry.get("text", ""))
            self._full = f"{clock} · {stage} · {text}"
            tip = f"{self._full}\n点击查看完整运行过程"
        self.setToolTip(tip)
        self.setAccessibleDescription(tip)
        self._restyle()
        self._refresh_text()

    def _restyle(self, *_args):
        level = self._entry.get("level") if self._entry else None
        color = {"busy": ui.ACCENT_SOFT, "success": ui.OK, "warning": ui.WARN,
                 "error": ui.ERR}.get(level, ui.MUTED if self._entry is None else ui.TEXT_SOFT)
        self.setIcon(ui.make_icon("history", color, 13))
        self.setStyleSheet(
            f"QPushButton {{ background: {ui.SURFACE}; border: 2px solid {ui.LINE}; "
            f"border-radius: 0px; color: {color}; text-align: left; padding: 0 10px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {ui.SURFACE_HOVER}; }}"
            f"QPushButton:pressed {{ background: {ui.SURFACE_ACCENT}; }}"
            f"QPushButton:focus {{ border: 2px solid {ui.ACCENT}; }}"
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_text()

    def _refresh_text(self):
        width = max(40, self.width() - 44)
        self.setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, width))


class _MainWindow(QWidget):
    """抽象漫画网点+斜切几何画布主窗；尺寸跨断点时触发 _relayout，关闭时可由托盘策略接管。"""
    def __init__(self, relayout, on_close_request=None):
        super().__init__()
        self._relayout = relayout
        self._on_close_request = on_close_request
        ui.theme_bus().changed.connect(self.update)

    def paintEvent(self, event):
        painter = QPainter(self)
        ui.paint_manga_canvas(painter, QRectF(self.rect()), draw_border=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout(event.size().width(), event.size().height())

    def closeEvent(self, event):
        if callable(self._on_close_request):
            self._on_close_request(event)
        if event.isAccepted():
            super().closeEvent(event)


class _CloseConfirmDialog(QDialog):
    """关闭主窗口时的漫画分镜确认框：隐藏到托盘后台维护 vs 彻底退出，支持记住选择。"""

    def __init__(self, parent=None, icon_path="", hotkey_label="Alt+Q"):
        super().__init__(parent)
        self.choice = "cancel"
        self.setWindowTitle("关闭主窗口")
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setModal(True)
        self.setFixedWidth(360)
        ui.theme_bus().changed.connect(self.update)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        if icon_path and os.path.isfile(icon_path):
            badge = QLabel(self)
            badge.setFixedSize(32, 32)
            badge.setAlignment(Qt.AlignCenter)
            pix = QPixmap(icon_path)
            if not pix.isNull():
                badge.setPixmap(pix.scaled(26, 26, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                badge.setStyleSheet(f"QLabel {{ background: #FAF2DD; border: 2px solid {ui.LINE}; padding: 1px; }}")
                head.addWidget(badge)
        head.addWidget(_ribbon_heading("关闭主窗口", 15), 0, Qt.AlignLeft)
        head.addStretch(1)
        lay.addLayout(head)

        hk_tip = f"按 {hotkey_label} 或" if hotkey_label else ""
        desc = _tlabel(
            f"隐藏到系统托盘后，助手会继续在后台待命；{hk_tip}点击右下角托盘图标可随时呼出。",
            12.5, "soft", parent=self,
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)

        self.rememberCheck = CheckBox("记住我的选择（之后可在「配置」修改）", self)
        self.rememberCheck.setChecked(False)
        lay.addWidget(self.rememberCheck)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        tray_btn = ui.make_button("primary", "隐藏到托盘", self)
        tray_btn.clicked.connect(lambda: self._pick("tray"))
        exit_btn = ui.make_button("danger", "彻底退出", self)
        exit_btn.clicked.connect(lambda: self._pick("exit"))
        cancel_btn = ui.make_button("secondary", "取消", self)
        cancel_btn.clicked.connect(lambda: self._pick("cancel"))
        btns.addWidget(tray_btn, 1)
        btns.addWidget(exit_btn)
        btns.addWidget(cancel_btn)
        lay.addLayout(btns)

    def _pick(self, choice: str):
        self.choice = choice
        self.accept() if choice != "cancel" else self.reject()

    def remember(self) -> bool:
        return bool(self.rememberCheck.isChecked())

    def paintEvent(self, event):
        painter = QPainter(self)
        ui.paint_manga_canvas(painter, QRectF(self.rect()), draw_border=True)


class _SwitchToast(QWidget):
    """不抢焦点的轻量会话切换提醒条：提示当前维护对象并提供一键生成/显示/关闭提醒。"""

    def __init__(self, *, icon_path="", on_generate=None, on_show=None, on_disable=None):
        super().__init__(None)
        self._on_generate = on_generate
        self._on_show = on_show
        self._on_disable = on_disable
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFixedWidth(332)
        ui.theme_bus().changed.connect(self.update)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        if icon_path and os.path.isfile(icon_path):
            ico = QLabel(self)
            ico.setFixedSize(26, 26)
            ico.setAlignment(Qt.AlignCenter)
            pix = QPixmap(icon_path)
            if not pix.isNull():
                ico.setPixmap(pix.scaled(22, 22, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                ico.setStyleSheet(f"QLabel {{ background: #FAF2DD; border: 2px solid {ui.LINE}; }}")
                top.addWidget(ico)
        self._badge = _tlabel("已切换聊天对象", 11, "accent", True, pill=True, parent=self)
        top.addWidget(self._badge, 0, Qt.AlignLeft)
        top.addStretch(1)
        close_btn = _tool("close", "关闭提醒", self.hide, self, size=24)
        top.addWidget(close_btn)
        lay.addLayout(top)

        self._titleLabel = _tlabel("", 13.5, "text", True, parent=self)
        self._titleLabel.setWordWrap(True)
        lay.addWidget(self._titleLabel)

        row = QHBoxLayout()
        row.setSpacing(6)
        gen_btn = ui.make_button("primary", "⚡ 立即生成", self)
        gen_btn.setFixedHeight(30)
        gen_btn.clicked.connect(self._click_generate)
        show_btn = ui.make_button("secondary", "打开窗口", self)
        show_btn.setFixedHeight(30)
        show_btn.clicked.connect(self._click_show)
        off_btn = ui.make_button("ghost", "不再提醒", self)
        off_btn.setFixedHeight(30)
        off_btn.clicked.connect(self._click_disable)
        row.addWidget(gen_btn)
        row.addWidget(show_btn)
        row.addWidget(off_btn)
        lay.addLayout(row)

    def popup(self, title: str, subtitle: str = ""):
        self._badge.setText(subtitle or "已切换聊天对象")
        self._titleLabel.setText(title)
        self.adjustSize()
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.right() - self.width() - 18
            y = geo.bottom() - self.height() - 18
            self.move(max(geo.left() + 8, x), max(geo.top() + 8, y))
        self.show()
        self._timer.start(5500)

    def enterEvent(self, event):
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._timer.start(2500)
        super().leaveEvent(event)

    def _click_generate(self):
        self.hide()
        if callable(self._on_generate):
            self._on_generate()

    def _click_show(self):
        self.hide()
        if callable(self._on_show):
            self._on_show()

    def _click_disable(self):
        self.hide()
        if callable(self._on_disable):
            self._on_disable()

    def paintEvent(self, event):
        painter = QPainter(self)
        ui.paint_manga_canvas(painter, QRectF(self.rect()), draw_border=True)


class _ReplyCard(_Surface):
    """指向右侧的折角漫画回复气泡（24px 固定尖尾 + 安全盒，绝不压正文）。"""

    def __init__(self, owner, index, recommended=False, number=1, score=None):
        super().__init__(
            accent=recommended,
            shape="bubble-right",
            variant=0 if recommended else (number % 3),
        )
        box = QVBoxLayout(self)
        self.box = box
        box.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        title = lambda: ("★ " + T("推荐回复")) if recommended else f"{T('备选')} {number}"
        badge = _tlabel(
            lambda: title() + (f" · {round(score * 100)}%" if score is not None else ""),
            11, "accent" if recommended else "muted", True, pill=True,
        )
        top.addWidget(badge, 0, Qt.AlignLeft)
        top.addStretch(1)
        box.addLayout(top)
        self.text = _label(owner.cands[index], 14, "text")
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.text)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.copyButton = bind(ui.make_button("primary" if recommended else "secondary", "", self),
                               lambda: T("复制回复"))
        bind(self.copyButton, lambda: T("复制回复") + " " + title(), "setAccessibleName")
        self.copyButton.clicked.connect(lambda: owner._copy(index))
        bottom.addWidget(self.copyButton)
        box.addLayout(bottom)
        self.set_compact(owner._compact)

    def set_available(self, enabled):
        self.copyButton.setEnabled(enabled)

    def set_compact(self, compact):
        # 严格遵守 bubble-right 安全盒：右侧为 24px 尖尾留足 38px 边距
        self.box.setContentsMargins(16, 14, 38, 14) if compact else self.box.setContentsMargins(20, 16, 40, 16)
        self.copyButton.setMinimumWidth(88 if compact else 106)


class Overlay:
    def __init__(self, on_fill, on_toggle_capture=None, on_target_change=None, result_of=None,
                 on_toggle_debug=None, on_language_changed=None, on_quick_analyze=None,
                 on_archive_synced=None, on_archive_load_failed=None, on_archive_fetch_done=None,
                 on_view_changed=None, is_busy_of=None, can_auto_switch=None, on_follow_toggled=None,
                 on_auto_persona=None, on_persona_changed=None,
                 archive_config=None, moect_root=None, on_capture_platform_changed=None,
                 on_focus_window=None, has_live_window_for=None,
                 on_copilot_send=None, on_copilot_clear=None):
        """result_of(会话名) → 那个会话上次的结果或 None；切着看别的会话时用它把旧结果放回来。
        on_target_change(会话名, 人名) → 用户在群里挑了回复对象。
        on_toggle_debug(开不开) → 开关调试视图那个独立窗口。"""
        self.app = QApplication.instance() or QApplication([])
        ui.apply_theme(self.app)
        self.sound = ui.ClickSound(self.app)
        self.on_fill = on_fill
        self.on_focus_window = on_focus_window
        self.has_live_window_for = has_live_window_for
        self.on_toggle_capture = on_toggle_capture
        self.on_capture_platform_changed = on_capture_platform_changed
        self._chat_platforms = {}
        self._live_titles = {}
        self._live_profile_keys = {}
        self.on_target_change = on_target_change
        self.on_toggle_debug = on_toggle_debug
        self.on_language_changed = on_language_changed
        self.on_quick_analyze = on_quick_analyze
        self.on_archive_synced = on_archive_synced
        self.on_archive_load_failed = on_archive_load_failed
        self.on_archive_fetch_done = on_archive_fetch_done
        self._archive_config = archive_config
        self._moect_root = moect_root
        self.on_view_changed = on_view_changed
        self.is_busy_of = is_busy_of
        self.can_auto_switch = can_auto_switch
        self.on_follow_toggled = on_follow_toggled
        self.on_auto_persona = on_auto_persona
        self.on_persona_changed = on_persona_changed
        self.on_copilot_send = on_copilot_send
        self.on_copilot_clear = on_copilot_clear
        self._copilot_logs = {}
        self._pending_memories = {}
        self.result_of = result_of
        self._ocr_history_open = False
        self.cands = []
        self.cards = []
        self._busy = False
        self._current = False
        self._compact = None  # 断点模式：None 保证 _relayout 第一次调用必定生效
        self._pageLayouts = []
        self._hintLabels = []
        self.feeds = {}  # {会话名: [(who, name, text, timestamp)]}，换语言只重画说话人标签
        self._feed_entries = []
        self.counts = {}  # {会话名: 消息条数}
        self.hers = {}  # {会话名: 对方最近一句}
        self.targets = {}  # {会话名: ([发言人], 当前回复对象)}
        self._chat = ""  # 微信当前开着的会话
        self._shown = ""  # 界面上正在看的会话（浏览时和上面不一样）
        self._coaching_inputs: dict[str, tuple[str, str]] = {}
        self._update_info: dict | None = None
        self.on_check_update = None
        self.on_install_update = None
        self._force_quit = False
        self._tray = None
        self._trayHintShown = False
        self._trayNotifyAction = None
        self._switchToast = None
        self._lastSwitchNotice = ("", 0.0)
        self._hotkey = GlobalHotkey(self.app, self._on_hotkey_triggered)
        self.win = _MainWindow(self._relayout, on_close_request=self._handle_close_request)
        self.win.setObjectName("assistantWindow")
        self.win.setWindowTitle("AI Help Chat")
        self.win.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.win.setMinimumWidth(320)
        self.win.setMaximumWidth(640)
        outer = QVBoxLayout(self.win)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        header = _TitleBar(self.win)
        title = QHBoxLayout(header)
        title.setContentsMargins(12, 10, 10, 10)
        title.setSpacing(6)
        self._brandMark = QLabel("ef", header)
        self._brandMark.setAlignment(Qt.AlignCenter)
        self._brandMark.setFixedSize(28, 28)
        self._brandMark.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._brandIconPath = _find_app_icon()
        if self._brandIconPath:
            _ico_pix = QPixmap(self._brandIconPath)
            if not _ico_pix.isNull():
                self.win.setWindowIcon(QIcon(_ico_pix))
                self._brandMark.setText("")
                self._brandMark.setPixmap(
                    _ico_pix.scaled(22, 22, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
        title.addWidget(self._brandMark)
        self._brandName = _label("efHelpme", 15, "text", True, parent=header)
        self._brandName.setWordWrap(False)
        self._brandName.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self._brandName.setToolTip("AI Help Chat (efHelpme)")
        self._brandName.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(self._brandName)
        self.subtitle = _label("聊天养成助手", 11, "muted", parent=header)
        self.subtitle.setWordWrap(False)
        self.subtitle.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(self.subtitle)
        title.addStretch(1)
        self._configPill = QPushButton("", header)
        self._configPill.setCursor(Qt.PointingHandCursor)
        self._configPill.setFocusPolicy(Qt.TabFocus)
        self._configPill.setFixedHeight(24)
        self._configPill.clicked.connect(self.open_settings)
        title.addWidget(self._configPill)
        self.settingsButton = bind(ui.make_button("secondary", "配置", header), "配置")
        self.settingsButton.setFocusPolicy(Qt.TabFocus)
        self.settingsButton.setFixedHeight(28)
        self.settingsButton.setIcon(ui.make_icon("settings", ui.TEXT, 14))
        bind(self.settingsButton, "一键配置模型、养成偏好、外观与工具", "setToolTip")
        bind(self.settingsButton, "配置中心", "setAccessibleName")
        self.settingsButton.clicked.connect(self.open_settings)
        title.addWidget(self.settingsButton)
        min_btn = _tool("minimize", "最小化", self.win.showMinimized, header, size=28)
        min_btn.setFocusPolicy(Qt.TabFocus)
        title.addWidget(min_btn)
        close_btn = _tool("close", "关闭助手", self.win.close, header, size=28)
        close_btn.setFocusPolicy(Qt.TabFocus)
        title.addWidget(close_btn)
        outer.addWidget(header)
        outer.addWidget(_hairline(self.win, strong=True))
        self.updateBar = QWidget(self.win)
        self.updateBar.setObjectName("updateBar")
        update_row = QHBoxLayout(self.updateBar)
        update_row.setContentsMargins(16, 4, 10, 4)
        update_row.setSpacing(8)
        self.updateLabel = _label("", 12, "accent", True)
        update_row.addWidget(self.updateLabel, 1)
        self.updateInstallBtn = bind(ui.make_button("primary"), "下载安装")
        self.updateInstallBtn.setFixedHeight(24)
        self.updateInstallBtn.clicked.connect(lambda: self._update_info and self.on_install_update and self.on_install_update(self._update_info))
        self.updateInstallBtn.hide()
        update_row.addWidget(self.updateInstallBtn)
        self.updateLink = bind(HyperlinkButton("", "", self.updateBar), "去下载")
        self.updateLink.setFixedHeight(24)
        update_row.addWidget(self.updateLink)
        closeUpdate = _tool("close", "关闭更新提示", lambda: self.updateBar.hide(), self.updateBar, size=28)
        update_row.addWidget(closeUpdate)
        self.updateBar.setFixedHeight(34)
        self.updateBar.hide()
        outer.addWidget(self.updateBar)
        self.activityWrap = QWidget(self.win)
        act_row = QHBoxLayout(self.activityWrap)
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(0)
        self.activityStrip = _ActivityStrip(self.open_activity, self.activityWrap)
        act_row.addWidget(self.activityStrip)
        self.activityWrap.hide()
        self.pages = QStackedWidget(self.win)
        outer.addWidget(self.pages, 1)
        self.transition = ui.PixelTransition(self.win)
        self._build_home()
        self._build_settings()
        self._build_activity()
        from app import onboarding
        self._spotlightTour = SpotlightTourOverlay(
            self.win, self._tour_steps, on_finish=lambda: onboarding.mark_seen())
        self._tourTimer = QTimer(self.win, singleShot=True)
        self._tourTimer.timeout.connect(self.open_onboarding)
        self._setup_tray()
        self._apply_global_hotkey(settings.global_hotkey(), quiet=True)
        activity.bus().entry_added.connect(self._on_activity_entry)
        activity.bus().cleared.connect(self._on_activity_cleared)
        outer.addWidget(_hairline(self.win, strong=True))
        footer = QHBoxLayout()
        footer.setContentsMargins(18, 8, 8, 8)
        footer.addWidget(_tlabel(lambda: f"{T('仅生成与复制建议 · 发送由你确认')} · v{VERSION}", 11, "muted"), 1)
        grip = QSizeGrip(self.win)
        grip.setFixedSize(16, 16)
        footer.addWidget(grip, 0, Qt.AlignBottom)
        outer.addLayout(footer)
        self._refresh_chrome_styles()
        ui.theme_bus().changed.connect(self._on_theme_changed)
        screen = self.app.primaryScreen().availableGeometry()
        self.win.setMinimumHeight(min(360, screen.height() - 32))
        self.win.resize(min(448, screen.width() - 32), min(830, screen.height() - 48))
        self.win.move(screen.right() - self.win.width() - 20, screen.top() + 24)
        self._relayout(self.win.width(), self.win.height())
        self._sync_sound_icon()
        self.set_status("等待新消息" if settings.has_key() else "需要配置模型",
                        "idle" if settings.has_key() else "warning")
        self.win.show()

    def _scroll_page(self):
        scroll = ScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        content = QWidget()
        content.setObjectName("pageContent")
        content.setStyleSheet("QWidget#pageContent { background: transparent; }")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 8, 20, 12)
        layout.setSpacing(14)
        scroll.setWidget(content)
        self.pages.addWidget(scroll)
        self._pageLayouts.append(layout)
        return scroll, layout

    def _relayout(self, w, h):
        """宽度跨过断点才重新摆布局（省事）；高度每次都重算，反正只是设个定高。"""
        compact = w < 400
        if compact != self._compact:
            self._compact = compact
            self._apply_compact(compact)
        if getattr(self, "_brandName", None) is not None:
            self._brandName.setText("AI Help Chat" if w >= 520 else "efHelpme")
        self.subtitle.setVisible(w >= 580)
        self.feed.setFixedHeight(max(100, min(240, int(h * 0.25))))
        if getattr(self, "transition", None) is not None:
            self.transition.setGeometry(self.win.rect())
        if getattr(self, "_spotlightTour", None) is not None:
            self._spotlightTour.sync_geometry()

    def _toggle_theme(self):
        mode = ui.cycle_scene(self.app)
        self.set_status(f"已切换场景配色：{ui.scene_label(mode)}", kind="idle")

    def _select_scene(self, scene_key: str):
        mode = ui.apply_theme(self.app, scene_key)
        self.set_status(f"已切换场景配色：{ui.scene_label(mode)}", kind="idle")

    def _refresh_config_pill(self):
        pill = getattr(self, "_configPill", None)
        if pill is None:
            return
        if not settings.has_key():
            pill.setText(T("待配置"))
            pill.setToolTip(T("点击进入配置中心，填入 API Key 即可开始聊天养成"))
            pill.setStyleSheet(
                f"QPushButton {{ background: {ui.GOLD_BG}; color: {ui.WARN}; "
                f"border: 1.5px solid {ui.LINE}; border-radius: 0px; padding: 0 8px; "
                f"font-size: 11px; font-weight: 700; }}"
            )
            pill.show()
        elif getattr(self, "captureSwitch", None) is not None and not self.captureSwitch.isChecked():
            pill.setText(T("已暂停"))
            pill.setToolTip(T("采集已暂停，点击进入配置中心可重新开启"))
            pill.setStyleSheet(
                f"QPushButton {{ background: {ui.SURFACE_RAISED}; color: {ui.MUTED}; "
                f"border: 1.5px solid {ui.RULE}; border-radius: 0px; padding: 0 8px; "
                f"font-size: 11px; font-weight: 700; }}"
            )
            pill.show()
        else:
            pill.hide()

    def _refresh_chrome_styles(self):
        if getattr(self, "_brandIconPath", "") and not self._brandMark.pixmap().isNull():
            self._brandMark.setStyleSheet(
                f"QLabel {{ background: #FAF2DD; border: 1.5px solid {ui.LINE}; border-radius: 0px; padding: 1px; }}"
            )
        else:
            self._brandMark.setStyleSheet(
                f"QLabel {{ background: {ui.ACCENT}; color: {ui.ACCENT_TEXT}; "
                f"border: 1.5px solid {ui.LINE}; border-radius: 0px; font-size: 12px; font-weight: 900; }}"
            )
        self.settingsButton.setIcon(ui.make_icon("settings", ui.TEXT, 14))
        self._refresh_config_pill()
        self.updateBar.setStyleSheet(
            f"QWidget#updateBar {{ background: {ui.SURFACE_ACCENT}; border-bottom: 1.5px solid {ui.LINE}; }}"
        )
        if getattr(self, "themeButton", None) is not None:
            self.themeButton.set_icon_name("palette")
            self.themeButton.setToolTip(f"切换场景配色（当前：{ui.scene_label()}）")
        for key, btn in getattr(self, "_sceneButtons", {}).items():
            btn.blockSignals(True)
            btn.setChecked(key == ui.current_theme())
            btn.blockSignals(False)
            btn.update()
        if getattr(self, "emptyEmblem", None) is not None:
            self.emptyEmblem.setStyleSheet(
                f"QLabel {{ background: {ui.SURFACE_ACCENT}; border: 1.5px solid {ui.LINE}; "
                f"border-radius: 0px; }}"
            )
            self.emptyEmblem.setPixmap(ui.make_icon("bolt", ui.LINE, 22).pixmap(22, 22))
        if getattr(self, "context", None) is not None:
            self.context.update()
        if getattr(self, "activityView", None) is not None:
            self.activityView.setStyleSheet(
                f"QTextBrowser {{ background: {ui.SURFACE}; border: 1.5px solid {ui.RULE}; "
                f"border-radius: 0px; padding: 10px; color: {ui.TEXT_SOFT}; }}"
            )
        if getattr(self, "historyButton", None) is not None:
            self.historyButton.setIcon(ui.make_icon("history", ui.TEXT, 14))
        if getattr(self, "searchToggleBtn", None) is not None:
            self.searchToggleBtn.set_icon_name("search")

    def _on_theme_changed(self, _mode):
        self._refresh_chrome_styles()
        self._render_activity_snapshot()

    def _toggle_sound(self):
        muted = self.sound.toggle()
        if getattr(self, "soundSwitch", None) is not None:
            self.soundSwitch.blockSignals(True)
            self.soundSwitch.setChecked(not muted)
            self.soundSwitch.blockSignals(False)
        self._sync_sound_icon()
        self.set_status("界面音效已关闭" if muted else "界面音效已开启", kind="idle")

    def _sound_switch_changed(self, on):
        self.sound.set_muted(not bool(on))
        self._sync_sound_icon()

    def _sync_sound_icon(self):
        if getattr(self, "muteButton", None) is not None:
            self.muteButton.set_icon_name("mute" if self.sound.muted else "speaker")
            self.muteButton.setToolTip(T("界面音效：关" if self.sound.muted else "界面音效：开"))

    def _apply_compact(self, compact):
        """紧凑/常规两套间距和可见性；断点没变时不会被调用。"""
        self.subtitle.setVisible(not compact and self.win.width() >= 580)
        if getattr(self, "activityCopyIcon", None) is not None:
            self.activityCopyBtn.setVisible(not compact)
            self.activityClearBtn.setVisible(not compact)
            self.activityCopyIcon.setVisible(compact)
            self.activityClearIcon.setVisible(compact)
        for label in self._hintLabels:
            label.setVisible(not compact)
        self.referenceNote.setVisible(bool(self.cands) and not compact)
        self._sync_model_fields()
        margins = (6, 8, 6, 12) if compact else (18, 10, 18, 12)
        inset = 9 if compact else 16
        self._nurtureLayout.setContentsMargins(inset, 14, inset, 14)
        self._personaLayout.setContentsMargins(inset, 12, inset, 12)
        self._nurtureActions.setHorizontalSpacing(4 if compact else 8)
        self._nurtureActions.removeWidget(self.coachToggleBtn)
        self._nurtureActions.removeWidget(self.copilotToggleBtn)
        if compact:
            self._nurtureActions.addWidget(self.coachToggleBtn, 1, 0)
            self._nurtureActions.addWidget(self.copilotToggleBtn, 1, 1)
        else:
            self._nurtureActions.addWidget(self.coachToggleBtn, 0, 2)
            self._nurtureActions.addWidget(self.copilotToggleBtn, 0, 3)
        for layout in self._pageLayouts:
            layout.setContentsMargins(*margins)
        for card in self.cards:
            card.set_compact(compact)

    def _toggle_search_drawer(self):
        opening = not self.searchDrawer.isVisible()
        self.searchDrawer.setVisible(opening)
        if opening:
            self.searchEdit.setFocus()
            self.searchEdit.selectAll()
        else:
            self._close_search_results()

    def _toggle_advanced_settings(self):
        opening = not self.advancedBox.isVisible()
        self.advancedBox.setVisible(opening)
        bind(
            self.advancedToggleBtn,
            "收起高级选项与工具 ▲" if opening else "高级选项、外观与工具 ▾",
        )

    def _platform_box(self):
        box = ComboBox()
        box.addItems(["自动", "微信", "QQ"])
        box.setCurrentIndex(settings.CAPTURE_PLATFORMS.index(settings.capture_platform()))
        box.setAccessibleName("实时识别平台")
        box.setToolTip("自动跟随最近使用的聊天窗口，或只识别指定平台")
        box.currentIndexChanged.connect(self._capture_platform_changed)
        return box

    def _build_home(self):
        self.home, body = self._scroll_page()

        # 顶部精简 1 行：当前聊天对象 + 一键搜/换人按钮（默认零配置表单噪音）
        chat_row = QHBoxLayout()
        chat_row.setSpacing(4)
        self.capturePlatformBox = self._platform_box()
        self.capturePlatformBox.setFixedWidth(86)
        chat_row.addWidget(self.capturePlatformBox)
        self.chatBox = _FitCombo()
        self.chatBox.setMinimumContentsLength(1)
        self.chatBox.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        bind(self.chatBox, "选择或搜索正在聊天的对象…", "setPlaceholderText")
        bind(self.chatBox, "当前会话", "setAccessibleName")
        bind(self.chatBox, "切换当前养成的聊天对象", "setToolTip")
        self.chatBox.currentIndexChanged.connect(self._on_chat_selected)
        chat_row.addWidget(self.chatBox, 1)
        self.focusWindowBtn = _tool(
            "target",
            "聚焦并锁定当前聊天窗口（切回微信/QQ并同步聊天对象）",
            self._focus_chat_window,
            self.home,
            size=32,
        )
        chat_row.addWidget(self.focusWindowBtn)
        self.searchToggleBtn = _tool("search", "搜索 / 切换 QQ 或微信会话", self._toggle_search_drawer, self.home, size=32)
        chat_row.addWidget(self.searchToggleBtn)
        body.addLayout(chat_row)

        # 按需展开的会话检索抽屉（默认收起，不挤占首屏聊天养成空间）
        self.searchDrawer = _Surface(shape="panel", variant=1)
        sd = QVBoxLayout(self.searchDrawer)
        sd.setContentsMargins(14, 12, 14, 12)
        sd.setSpacing(8)
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.platformFilter = ComboBox()
        self.platformFilter.addItems(["全部", "QQ", "微信"])
        self.platformFilter.setCurrentIndex(settings.CATALOG_FILTERS.index(settings.catalog_filter()))
        self.platformFilter.setFixedWidth(84)
        bind(self.platformFilter, "会话来源", "setAccessibleName")
        self.platformFilter.setToolTip("只搜索所选来源的缓存会话列表；切换后重新搜索，不会读取消息正文")
        self.platformFilter.currentIndexChanged.connect(self._platform_filter_changed)
        search_row.addWidget(self.platformFilter)
        self.searchEdit = SearchLineEdit()
        self.searchEdit.setClearButtonEnabled(True)
        bind(self.searchEdit, "搜索备注 / 昵称 / 拼音 / 群号", "setPlaceholderText")
        bind(self.searchEdit, "搜索缓存会话", "setAccessibleName")
        self.searchEdit.setToolTip("输入备注、昵称、群名、拼音首字母或 QQ 号；回车切换，Ctrl+回车直接生成")
        self.searchEdit.textChanged.connect(self._update_search_results)
        self.searchEdit.searchSignal.connect(self._update_search_results)
        self.searchEdit.clearSignal.connect(self._close_search_results)
        search_row.addWidget(self.searchEdit, 1)
        self.refreshCatalogBtn = _tool("sync", "刷新微信与 QQ 会话列表", self._refresh_catalog, self.searchDrawer, size=30)
        search_row.addWidget(self.refreshCatalogBtn)
        sd.addLayout(search_row)

        follow_row = QHBoxLayout()
        follow_row.setSpacing(8)
        self.followCheck = bind(CheckBox(""), "自动跟随新消息/前台窗口")
        self.followCheck.setChecked(False)
        self.followCheck.setToolTip("开启：自动切到刚收到新消息的会话或当前前台窗口；关闭：固定停留在你手选的会话")
        self.followCheck.stateChanged.connect(self._on_follow_changed)
        follow_row.addWidget(self.followCheck)
        follow_row.addStretch(1)
        close_drawer = _tool("close", "收起会话检索", self._toggle_search_drawer, self.searchDrawer, size=24)
        follow_row.addWidget(close_drawer)
        self.chatFollow = _label("", 11, "muted")
        self.chatFollow.hide()
        sd.addLayout(follow_row)

        self.catalogProgressBar = QProgressBar()
        self.catalogProgressBar.setRange(0, 0)
        self.catalogProgressBar.setFixedHeight(3)
        self.catalogProgressBar.setTextVisible(False)
        self.catalogProgressBar.hide()
        sd.addWidget(self.catalogProgressBar)

        self.searchCard = _Surface()
        search_card_box = QVBoxLayout(self.searchCard)
        search_card_box.setContentsMargins(10, 8, 10, 8)
        search_card_box.setSpacing(6)
        search_top = QHBoxLayout()
        search_top.setSpacing(6)
        self.searchHint = _tlabel("匹配会话（点击或回车切换 · Ctrl+回车直接分析）", 11, "muted")
        search_top.addWidget(self.searchHint, 1)
        self.searchAnalyzeBtn = bind(ui.make_button("primary"), "选定并分析")
        self.searchAnalyzeBtn.setFixedHeight(26)
        self.searchAnalyzeBtn.clicked.connect(lambda: self._activate_selected_search_item(analyze_now=True))
        search_top.addWidget(self.searchAnalyzeBtn)
        close_search = _tool("close", "收起搜索结果", self._close_search_results, self.searchCard, size=24)
        search_top.addWidget(close_search)
        search_card_box.addLayout(search_top)
        self.searchList = ListWidget(self.searchCard)
        bind(self.searchList, "搜索缓存会话", "setAccessibleName")
        self.searchList.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.searchList.itemClicked.connect(lambda item: self._on_search_item_activated(item, analyze_now=False))
        search_card_box.addWidget(self.searchList)
        self.searchCard.hide()
        sd.addWidget(self.searchCard)
        self.searchDrawer.hide()
        body.addWidget(self.searchDrawer)
        self._searchFilter = _SearchKeyFilter(self, self.win)
        self.searchEdit.installEventFilter(self._searchFilter)
        self.searchList.installEventFilter(self._searchFilter)

        self.targetRow = QWidget()
        target_row = QHBoxLayout(self.targetRow)
        target_row.setContentsMargins(2, 0, 2, 0)
        target_row.setSpacing(8)
        target_prefix = _tlabel("回复给", 12, "muted")
        target_prefix.setFixedWidth(44)
        target_row.addWidget(target_prefix)
        self.targetBox = _FitCombo()
        bind(self.targetBox, "回复对象", "setAccessibleName")
        bind(self.targetBox, "三条候选都按这个人来写；不选就跟着最近说话的那位", "setToolTip")
        self.targetBox.currentIndexChanged.connect(self._on_target_selected)
        target_row.addWidget(self.targetBox, 1)
        self.atCheck = bind(CheckBox(""), "带 @")
        self.atCheck.setChecked(True)
        bind(self.atCheck, "复制时在开头加「@名字 」。只是普通文字，不会变成真正的 @", "setToolTip")
        target_row.addWidget(self.atCheck)
        self.targetRow.hide()
        body.addWidget(self.targetRow)

        # 核心主角①：关系养成 + 本轮对话目标主卡（聊天养成一眼即达）
        nurture_card = _Surface(shape="panel", variant=0)
        self._nurtureLayout = nc = QVBoxLayout(nurture_card)
        nc.setContentsMargins(16, 14, 16, 14)
        nc.setSpacing(10)

        nurture_top = QHBoxLayout()
        nurture_top.setSpacing(8)
        nurture_top.addWidget(_ribbon_heading("关系养成", 14), 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.personaBadge = _tlabel("日常交流（非攻略）", 12, "text", True)
        nurture_top.addWidget(self.personaBadge, 1)
        self.updated = _label("", 11, "muted")
        self.updated.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        nurture_top.addWidget(self.updated)
        nc.addLayout(nurture_top)

        self._nurtureActions = nurture_actions = QGridLayout()
        nurture_actions.setSpacing(8)
        self.autoPersonaBtn = bind(ui.make_button("secondary"), "AI 读懂关系")
        self.autoPersonaBtn.setFixedHeight(28)
        self.autoPersonaBtn.setToolTip(
            "分析早/中/近期最多 80 条本地聊天记录（默认脱敏），自动沉淀你们的真实关系与平时口吻"
        )
        self.autoPersonaBtn.clicked.connect(self._trigger_auto_persona)
        nurture_actions.addWidget(self.autoPersonaBtn, 0, 0)
        self.togglePersonaBtn = bind(ui.make_button("ghost"), "调教画像")
        self.togglePersonaBtn.setFixedHeight(28)
        self.togglePersonaBtn.clicked.connect(self._toggle_persona_card)
        nurture_actions.addWidget(self.togglePersonaBtn, 0, 1)
        self.coachToggleBtn = bind(ui.make_button("ghost"), "+ 改草稿")
        self.coachToggleBtn.setFixedHeight(28)
        self.coachToggleBtn.setToolTip("展开话术草稿润色区，贴一句你想发的话让 AI 帮你改得更自然")
        self.coachToggleBtn.clicked.connect(self._toggle_coach_editor)
        nurture_actions.addWidget(self.coachToggleBtn, 0, 2)
        self.copilotToggleBtn = bind(ui.make_button("ghost"), "参谋对话")
        self.copilotToggleBtn.setFixedHeight(28)
        self.copilotToggleBtn.setToolTip("展开多轮参谋对话：用自然语言补充线下背景、追问局势或微调候选回复")
        self.copilotToggleBtn.clicked.connect(self._toggle_copilot_card)
        nurture_actions.addWidget(self.copilotToggleBtn, 0, 3)
        nc.addLayout(nurture_actions)

        nc.addWidget(_hairline(nurture_card))

        goal_inline = QHBoxLayout()
        goal_inline.setSpacing(6)
        self.goalEdit = LineEdit()
        self.goalEdit.setMaxLength(300)
        self.goalEdit.setPlaceholderText("本轮想怎么推进？（如：约周末见面 / 缓和气氛 / 委婉拒绝）")
        self.goalEdit.textChanged.connect(self._store_coaching_input)
        self.goalEdit.returnPressed.connect(self._apply_coaching_and_analyze)
        goal_inline.addWidget(self.goalEdit, 1)
        nc.addLayout(goal_inline)

        self.coachSummary = _label("未设置 · 纯 AI 辅助对话", 11, "muted")
        self.coachSummary.hide()

        # 状态提示 + 视觉主角冲刺生成按钮
        analyze_row = QHBoxLayout()
        analyze_row.setSpacing(10)
        self.status = _label("", 12, "muted")
        analyze_row.addWidget(self.status, 1)
        self.quickButton = bind(ui.make_button("primary"), "立即生成回复")
        self.quickButton.setFixedHeight(36)
        bind(self.quickButton, "结合关系画像与本轮目的，极速生成 3 条贴合口吻的候选回复", "setToolTip")
        self.quickButton.clicked.connect(lambda: self.on_quick_analyze and self.on_quick_analyze())
        analyze_row.addWidget(self.quickButton, 0, Qt.AlignVCenter)
        nc.addLayout(analyze_row)

        body.addWidget(nurture_card)

        self.personaCard = _Surface()
        self._personaLayout = pbox = QVBoxLayout(self.personaCard)
        pbox.setContentsMargins(14, 12, 14, 12)
        pbox.setSpacing(8)
        ptop = QHBoxLayout()
        self.personaCardTitle = _tlabel("调教这段关系与表达", 13, "text", True)
        ptop.addWidget(self.personaCardTitle, 1)
        close_persona = _tool("close", "收起画像面板", lambda: self.personaCard.hide(), self.personaCard, size=24)
        ptop.addWidget(close_persona)
        pbox.addLayout(ptop)
        self.personaStatsLabel = _label("", 11, "muted")
        self.personaStatsLabel.hide()
        pbox.addWidget(self.personaStatsLabel)

        persona_pick = QHBoxLayout()
        persona_pick.setSpacing(8)
        persona_lbl = _tlabel("对话人格", 12, "muted")
        persona_lbl.setFixedWidth(54)
        persona_pick.addWidget(persona_lbl)
        self.inlinePersonaBox = _FitCombo()
        self.inlinePersonaBox.setMinimumWidth(0)
        self.inlinePersonaBox.addItems([p.label for p in personas.PERSONAS])
        self.inlinePersonaBox.currentIndexChanged.connect(self._persona_choice_changed)
        persona_pick.addWidget(self.inlinePersonaBox, 1)
        pbox.addLayout(persona_pick)
        self.inlinePersonaHint = _label("", 11, "muted")
        pbox.addWidget(self.inlinePersonaHint)

        rel_row = QHBoxLayout()
        rel_row.setSpacing(8)
        rel_lbl = _tlabel("双方关系", 12, "muted")
        rel_lbl.setFixedWidth(54)
        rel_row.addWidget(rel_lbl)
        self.inlineRelationBox = _FitCombo()
        self.inlineRelationBox.setMinimumWidth(0)
        self.inlineRelationBox.addItems(list(settings.RELATION_TYPES))
        rel_row.addWidget(self.inlineRelationBox, 1)
        pbox.addLayout(rel_row)

        pursuit_row = QHBoxLayout()
        pursuit_row.setSpacing(8)
        pursuit_lbl = _tlabel("攻略强度", 12, "muted")
        pursuit_lbl.setFixedWidth(54)
        pursuit_row.addWidget(pursuit_lbl)
        self.inlinePursuitBox = _FitCombo()
        self.inlinePursuitBox.setMinimumWidth(0)
        self.inlinePursuitBox.addItems(list(settings.PURSUIT_LEVELS))
        bind(self.inlinePursuitBox, "攻略强度", "setAccessibleName")
        pursuit_row.addWidget(self.inlinePursuitBox, 1)
        pbox.addLayout(pursuit_row)
        self.inlineBackgroundEdit = PlainTextEdit()
        self.inlineBackgroundEdit.setPlaceholderText(
            "TA 的身份、熟悉程度或常聊话题（如：同门师兄，主要聊实验；也可点“AI 读懂关系”自动生成）"
        )
        self.inlineBackgroundEdit.setFixedHeight(64)
        pbox.addWidget(self.inlineBackgroundEdit)
        self.inlineToneEdit = LineEdit()
        self.inlineToneEdit.setPlaceholderText("我对 TA 平时的口吻（如：不加标点随意互怼 / 礼貌简明）")
        pbox.addWidget(self.inlineToneEdit)
        self.inlineMemoriesEdit = PlainTextEdit()
        self.inlineMemoriesEdit.setPlaceholderText(
            "长期补充记忆（可选，每行一条；在「参谋对话」里确认「存入记忆」也会自动写入这里）"
        )
        self.inlineMemoriesEdit.setFixedHeight(56)
        pbox.addWidget(self.inlineMemoriesEdit)
        pbtns = QHBoxLayout()
        pbtns.setSpacing(8)
        self.savePersonaBtn = bind(ui.make_button("primary"), "保存画像")
        self.savePersonaBtn.setFixedHeight(30)
        self.savePersonaBtn.clicked.connect(self._save_inline_persona)
        pbtns.addWidget(self.savePersonaBtn, 1)
        self.resetPersonaBtn = bind(ui.make_button("danger"), "恢复默认")
        self.resetPersonaBtn.setFixedHeight(30)
        self.resetPersonaBtn.clicked.connect(self._reset_inline_persona)
        pbtns.addWidget(self.resetPersonaBtn)
        pbox.addLayout(pbtns)
        self.personaCard.hide()
        body.addWidget(self.personaCard)

        self.coachCard = _Surface(warm=True)
        cbox = QVBoxLayout(self.coachCard)
        cbox.setContentsMargins(14, 12, 14, 12)
        cbox.setSpacing(8)
        draft_row = QHBoxLayout()
        draft_row.setSpacing(8)
        draft_lbl = _tlabel("原话草稿", 12, "muted")
        draft_lbl.setFixedWidth(52)
        draft_row.addWidget(draft_lbl)
        self.draftEdit = LineEdit()
        self.draftEdit.setMaxLength(400)
        self.draftEdit.setPlaceholderText("贴一句你想发的话，AI 帮你润色改写并给出引导建议")
        self.draftEdit.textChanged.connect(self._store_coaching_input)
        self.draftEdit.returnPressed.connect(self._apply_coaching_and_analyze)
        draft_row.addWidget(self.draftEdit, 1)
        cbox.addLayout(draft_row)
        cbtns = QHBoxLayout()
        cbtns.setSpacing(8)
        self.applyCoachBtn = bind(ui.make_button("primary"), "润色并生成")
        self.applyCoachBtn.setFixedHeight(28)
        self.applyCoachBtn.clicked.connect(self._apply_coaching_and_analyze)
        cbtns.addWidget(self.applyCoachBtn, 1)
        self.clearCoachBtn = bind(ui.make_button("ghost"), "清空")
        self.clearCoachBtn.setFixedHeight(28)
        self.clearCoachBtn.clicked.connect(self._clear_coaching_input)
        cbtns.addWidget(self.clearCoachBtn)
        cbox.addLayout(cbtns)
        self.coachCard.hide()
        body.addWidget(self.coachCard)

        self.copilotCard = _Surface()
        cpbox = QVBoxLayout(self.copilotCard)
        cpbox.setContentsMargins(14, 12, 14, 12)
        cpbox.setSpacing(8)
        cptop = QHBoxLayout()
        self.copilotTitle = _tlabel("参谋对话 · 补充背景与调优", 13, "text", True)
        cptop.addWidget(self.copilotTitle, 1)
        self.clearCopilotBtn = bind(ui.make_button("ghost"), "清空")
        self.clearCopilotBtn.setFixedHeight(24)
        self.clearCopilotBtn.clicked.connect(self._clear_copilot_chat)
        cptop.addWidget(self.clearCopilotBtn)
        close_copilot = _tool("close", "收起参谋对话", lambda: self.copilotCard.hide(), self.copilotCard, size=24)
        cptop.addWidget(close_copilot)
        cpbox.addLayout(cptop)

        self.copilotView = PlainTextEdit()
        self.copilotView.setReadOnly(True)
        self.copilotView.setFixedHeight(104)
        self.copilotView.setPlaceholderText("告诉参谋线下背景或调整方向，例如：「刚约好周六看展，想语气再自然一点」")
        cpbox.addWidget(self.copilotView)

        self.memoryBanner = _Surface(warm=True)
        mbox = QHBoxLayout(self.memoryBanner)
        mbox.setContentsMargins(10, 8, 10, 8)
        mbox.setSpacing(8)
        self.memoryHintLabel = _label("", 12, "text")
        mbox.addWidget(self.memoryHintLabel, 1)
        self.saveMemoryBtn = bind(ui.make_button("primary"), "存入记忆")
        self.saveMemoryBtn.setFixedHeight(26)
        self.saveMemoryBtn.clicked.connect(self._confirm_pending_memory)
        mbox.addWidget(self.saveMemoryBtn)
        self.dismissMemoryBtn = _tool("close", "忽略这条记忆建议", self._dismiss_pending_memory, self.memoryBanner, size=22)
        mbox.addWidget(self.dismissMemoryBtn)
        self.memoryBanner.hide()
        cpbox.addWidget(self.memoryBanner)

        cpinput_row = QHBoxLayout()
        cpinput_row.setSpacing(6)
        self.copilotInput = LineEdit()
        self.copilotInput.setMaxLength(500)
        self.copilotInput.setPlaceholderText("补充背景、问局势或微调候选（回车发送）")
        self.copilotInput.returnPressed.connect(self._submit_copilot_message)
        cpinput_row.addWidget(self.copilotInput, 1)
        self.copilotSendBtn = bind(ui.make_button("primary"), "发送")
        self.copilotSendBtn.setFixedHeight(30)
        self.copilotSendBtn.clicked.connect(self._submit_copilot_message)
        cpinput_row.addWidget(self.copilotSendBtn)
        cpbox.addLayout(cpinput_row)
        self.copilotCard.hide()
        body.addWidget(self.copilotCard)

        self.progress = IndeterminateProgressBar()
        self.progress.setFixedHeight(3)
        self.progress.hide()
        body.addWidget(self.progress)
        self.qqGroup = QQGroupPane(archive_config=self._archive_config, moect_root=self._moect_root)
        self.qqGroup.hide()
        self.qqGroup.conversations_listed.connect(self._on_archive_conversations)
        self.qqGroup.catalog_updated.connect(self._on_catalog_updated)
        self.qqGroup.conversation_synced.connect(self._on_archive_synced)
        self.qqGroup.reply_settings_changed.connect(lambda title: self.on_persona_changed and self.on_persona_changed(title))
        self.qqGroup.fetch_finished.connect(self._on_archive_fetch_finished)
        self.qqGroup.load_failed.connect(self._on_archive_load_failed)
        body.addWidget(self.qqGroup)

        # 核心主角②：对话养成舞台（对方发言气泡 → 关系洞察 → 3 条候选回复气泡）
        self.context = _Surface(shape="bubble-left", variant=0)
        context_box = QVBoxLayout(self.context)
        context_box.setContentsMargins(38, 14, 18, 15)
        context_box.setSpacing(4)
        context_box.addWidget(_tlabel("对方最近说", 11, "accent", True))
        self.latest = _label("", 14, "text")
        self.latest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        context_box.addWidget(self.latest)
        self.context.hide()
        body.addWidget(self.context)

        self.insight = _Surface(warm=True, shape="panel", variant=1)
        insight_box = QVBoxLayout(self.insight)
        insight_box.setContentsMargins(18, 15, 18, 16)
        insight_box.setSpacing(7)
        row = QHBoxLayout()
        self.insightTitle = _tlabel("关系洞察", 12, "muted", True)
        row.addWidget(self.insightTitle, 1)
        self.tension = _label("", 11, "muted", True, pill=True)
        row.addWidget(self.tension, 0, Qt.AlignRight | Qt.AlignVCenter)
        insight_box.addLayout(row)
        self.summary = _label("", 14, "text", True)
        insight_box.addWidget(self.summary)
        self.intent = _label("", 12, "soft")
        insight_box.addWidget(self.intent)
        bind(self.insight, "根据当前聊天片段推测，可能理解有偏差。紧张度为 0–9 的参考评分。", "setToolTip")
        self.insight.hide()
        body.addWidget(self.insight)

        self.empty = _Surface()
        empty_box = QVBoxLayout(self.empty)
        empty_box.setContentsMargins(24, 28, 24, 28)
        empty_box.setSpacing(10)
        self.emptyEmblem = QLabel()
        self.emptyEmblem.setAlignment(Qt.AlignCenter)
        self.emptyEmblem.setFixedSize(44, 44)
        empty_box.addWidget(self.emptyEmblem, 0, Qt.AlignHCenter)
        self.emptyTitle = _tlabel("等待对方的新消息", 16, "text", True)
        self.emptyTitle.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptyTitle)
        self.emptyHint = _tlabel("保持聊天窗口打开。\n收到新消息后，关系洞察与回复建议会直接呈现在这里。", 13, "muted")
        self.emptyHint.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptyHint)
        self.setupButton = bind(ui.make_button("primary"), "一键快速配置")
        self.setupButton.clicked.connect(self.open_settings)
        self.setupButton.setVisible(not settings.has_key())
        empty_box.addWidget(self.setupButton, 0, Qt.AlignHCenter)
        if not settings.has_key():
            bind(self.emptyTitle, "先设置，再开始", "setText")
            bind(self.emptyHint, "只需 1 步填入模型 Key，\n即可开启聊天关系养成与高情商回复。", "setText")
        body.addWidget(self.empty)
        self.replyBox = QVBoxLayout()
        self.replyBox.setSpacing(10)
        body.addLayout(self.replyBox)
        self.referenceNote = _tlabel("AI 建议仅供参考，按你的语气微调后再发送。", 11, "muted")
        self.referenceNote.hide()
        body.addWidget(self.referenceNote)

        self.historyButton = bind(ui.make_button("ghost"), "聊天记录")
        self.historyButton.setIcon(ui.make_icon("history", ui.TEXT_SOFT, 14))
        self.historyButton.clicked.connect(self._toggle_history)
        bind(self.historyButton, "展开或收起聊天记录", "setAccessibleName")
        body.addWidget(self.historyButton)
        self.feed = PlainTextEdit()
        self.feed.setReadOnly(True)
        bind(self.feed, "识别到的聊天内容会显示在这里", "setPlaceholderText")
        self.feed.setMaximumBlockCount(_LOG_LINES)
        self.feed.setFixedHeight(160)
        self.feed.hide()
        body.addWidget(self.feed)
        self._history_title()
        body.addStretch(1)

    def _build_settings(self):
        self.settingsPage, body = self._scroll_page()
        heading = QHBoxLayout()
        heading.addWidget(_tool("return", "返回聊天养成", self._back_home))
        heading.addWidget(_ribbon_heading("极简配置", 16), 0, Qt.AlignLeft)
        heading.addStretch(1)
        body.addLayout(heading)

        # 第 1 块（核心必配，置顶直达）：选服务商 + 填 Key + 选模型
        models = _Surface(shape="panel", variant=0)
        box = QVBoxLayout(models)
        box.setContentsMargins(16, 14, 16, 15)
        box.setSpacing(8)
        self._fetched = _Fetched()
        self._fetched.done.connect(self._models_fetched)
        self.draft = self._model_group(box, "1 · 快速接入模型", "draft", providers.DRAFT_PROVIDERS)
        self.baseEdit.textChanged.connect(self._base_edited)
        body.addWidget(models)

        # 第 2 块（关系养成默认底色 + 核心 3 开关，无冗长说明）
        preference = _Surface(shape="panel", variant=1)
        box = QVBoxLayout(preference)
        box.setContentsMargins(16, 15, 16, 16)
        box.setSpacing(10)
        box.addWidget(_tlabel("2 · 养成默认偏好", 15, "text", True))
        relation_label = _tlabel("默认关系定位", 13)
        box.addWidget(relation_label)
        self.relationshipBox = ComboBox()
        self.relationshipBox.setMinimumWidth(0)
        self.relationshipBox.addItems([T(name) for name, value in _RELATIONSHIPS])
        bind(self.relationshipBox, "你们的关系", "setAccessibleName")
        relation_label.setBuddy(self.relationshipBox)
        box.addWidget(self.relationshipBox)
        self.relEdit = LineEdit()
        bind(self.relEdit, "例如：刚认识的朋友，正在慢慢熟悉", "setPlaceholderText")
        bind(self.relEdit, "自定义关系背景", "setAccessibleName")
        box.addWidget(self.relEdit)
        self.relationshipBox.currentIndexChanged.connect(
            lambda index: self.relEdit.setVisible(_RELATIONSHIPS[index][1] is None)
        )
        style_label = _tlabel("我的说话口吻（可选）", 13)
        box.addWidget(style_label)
        self.styleEdit = LineEdit()
        bind(self.styleEdit, "例如：话少、不用标点、偶尔用 doge、不说客套话", "setPlaceholderText")
        bind(self.styleEdit, "说话风格", "setAccessibleName")
        style_label.setBuddy(self.styleEdit)
        box.addWidget(self.styleEdit)
        box.addWidget(_hairline(preference))
        platform_row = QHBoxLayout()
        platform_row.addWidget(_tlabel("实时识别平台", 13), 1)
        self.settingsPlatformBox = self._platform_box()
        platform_row.addWidget(self.settingsPlatformBox)
        box.addLayout(platform_row)
        capture_row = QHBoxLayout()
        capture_row.addWidget(_tlabel("实时采集聊天窗口", 13), 1)
        self.captureSwitch = SwitchButton(preference)
        bind(self.captureSwitch, "开", "setOnText")
        bind(self.captureSwitch, "关", "setOffText")
        bind(self.captureSwitch, "开启或暂停采集", "setToolTip")
        bind(self.captureSwitch, "开启或暂停采集", "setAccessibleName")
        self.captureSwitch.setChecked(True)
        self.captureSwitch.checkedChanged.connect(self._capture_toggled)
        capture_row.addWidget(self.captureSwitch)
        box.addLayout(capture_row)
        auto_row = QHBoxLayout()
        auto_row.addWidget(_tlabel("新消息自动生成回复", 13), 1)
        self.autoSwitch = SwitchButton()
        bind(self.autoSwitch, "开", "setOnText")
        bind(self.autoSwitch, "关", "setOffText")
        auto_row.addWidget(self.autoSwitch)
        box.addLayout(auto_row)
        redact_row = QHBoxLayout()
        redact_row.addWidget(_tlabel("发送前本地脱敏", 13), 1)
        self.redactSwitch = SwitchButton()
        bind(self.redactSwitch, "开", "setOnText")
        bind(self.redactSwitch, "关", "setOffText")
        bind(self.redactSwitch, "发送前脱敏", "setAccessibleName")
        redact_row.addWidget(self.redactSwitch)
        box.addLayout(redact_row)
        body.addWidget(preference)

        # 第 2.5 块：窗口维护、关闭行为、切换提醒与全局快捷键（均可在设置自由开关）
        window_card = _Surface(shape="panel", variant=0)
        wbox = QVBoxLayout(window_card)
        wbox.setContentsMargins(16, 15, 16, 16)
        wbox.setSpacing(10)
        wbox.addWidget(_tlabel("3 · 窗口维护、关闭与提醒", 15, "text", True))
        qq_main_row = QHBoxLayout()
        qq_main_row.addWidget(_tlabel("直接识别 QQ 主窗口（无需弹小窗）", 13), 1)
        self.qqMainSwitch = SwitchButton(window_card)
        bind(self.qqMainSwitch, "开", "setOnText")
        bind(self.qqMainSwitch, "关", "setOffText")
        bind(self.qqMainSwitch, "允许直接读取新版 QQ NT 主窗口中的聊天区", "setToolTip")
        bind(self.qqMainSwitch, "允许直接识别 QQ 主窗口", "setAccessibleName")
        qq_main_row.addWidget(self.qqMainSwitch)
        wbox.addLayout(qq_main_row)

        close_row = QHBoxLayout()
        close_label = _tlabel("点击关闭按钮时", 13)
        close_row.addWidget(close_label, 1)
        self.closeActionBox = ComboBox()
        self.closeActionBox.addItems(["每次询问（推荐）", "隐藏到托盘后台维护", "直接退出程序"])
        self.closeActionBox.setMinimumWidth(150)
        bind(self.closeActionBox, "关闭窗口行为", "setAccessibleName")
        close_label.setBuddy(self.closeActionBox)
        close_row.addWidget(self.closeActionBox)
        wbox.addLayout(close_row)

        notify_row = QHBoxLayout()
        notify_row.addWidget(_tlabel("切换聊天窗口时弹出提醒", 13), 1)
        self.switchNotifySwitch = SwitchButton(window_card)
        bind(self.switchNotifySwitch, "开", "setOnText")
        bind(self.switchNotifySwitch, "关", "setOffText")
        bind(self.switchNotifySwitch, "后台维护或自动切窗时弹出轻量提醒条（不抢焦点）", "setToolTip")
        bind(self.switchNotifySwitch, "切换窗口时弹出提醒", "setAccessibleName")
        notify_row.addWidget(self.switchNotifySwitch)
        wbox.addLayout(notify_row)

        hotkey_row = QHBoxLayout()
        hotkey_label = _tlabel("全局一键召唤快捷键", 13)
        hotkey_row.addWidget(hotkey_label, 1)
        self.hotkeyBox = ComboBox()
        self.hotkeyBox.addItems(["Alt+Q（推荐）", "Ctrl+Shift+R", "Ctrl+Alt+A", "关闭快捷键"])
        self.hotkeyBox.setMinimumWidth(150)
        bind(self.hotkeyBox, "全局一键召唤快捷键", "setAccessibleName")
        hotkey_label.setBuddy(self.hotkeyBox)
        hotkey_row.addWidget(self.hotkeyBox)
        wbox.addLayout(hotkey_row)
        wbox.addWidget(_tlabel("按快捷键可从托盘直接呼出并抓取当前聊天生成回复。", 11, "muted"))
        body.addWidget(window_card)

        self.settingsFeedback = _label("", 13, "ok")
        self.settingsFeedback.hide()
        body.addWidget(self.settingsFeedback)
        actions = QHBoxLayout()
        back = bind(ui.make_button("ghost"), "返回聊天")
        back.clicked.connect(self._back_home)
        actions.addWidget(back)
        actions.addStretch(1)
        self.saveButton = bind(ui.make_button("primary"), "保存配置")
        self.saveButton.clicked.connect(self._save)
        actions.addWidget(self.saveButton)
        body.addLayout(actions)

        # 第 3 块（默认折叠）：所有非核心的外观、高级参数、运行日志、指引、调试、更新全部收纳于此
        self.advancedToggleBtn = bind(ui.make_button("ghost"), "高级选项、外观与工具 ▾")
        self.advancedToggleBtn.clicked.connect(self._toggle_advanced_settings)
        body.addWidget(self.advancedToggleBtn)

        self.advancedBox = QWidget()
        adv_layout = QVBoxLayout(self.advancedBox)
        adv_layout.setContentsMargins(0, 0, 0, 0)
        adv_layout.setSpacing(12)

        # 外观、音效与语言
        language = _Surface(shape="panel", variant=0)
        lbox = QVBoxLayout(language)
        lbox.setContentsMargins(16, 14, 16, 16)
        lbox.setSpacing(10)
        scene_head = QHBoxLayout()
        language_label = _tlabel("外观配色、音效与语言", 14, "text", True)
        scene_head.addWidget(language_label, 1)
        self.themeButton = ui.ThemeIconButton("palette", language, size=26, icon_px=13)
        self.themeButton.setAccessibleName("切换场景配色")
        self.themeButton.clicked.connect(self._toggle_theme)
        scene_head.addWidget(self.themeButton)
        self.muteButton = ui.ThemeIconButton("speaker", language, size=26, icon_px=13)
        bind(self.muteButton, "界面音效：开/关", "setToolTip")
        bind(self.muteButton, "界面音效开关", "setAccessibleName")
        self.muteButton.clicked.connect(self._toggle_sound)
        scene_head.addWidget(self.muteButton)
        lbox.addLayout(scene_head)
        scene_grid = QGridLayout()
        scene_grid.setSpacing(8)
        self._sceneButtons = {}
        for idx, (key, label, swatch) in enumerate(ui.SCENES):
            btn = ui.MangaButton("secondary", label, language, swatch=swatch)
            btn.setCheckable(True)
            btn.setChecked(key == ui.current_theme())
            btn.setAccessibleName(f"场景配色：{label}")
            btn.clicked.connect(lambda _checked, k=key: self._select_scene(k))
            self._sceneButtons[key] = btn
            scene_grid.addWidget(btn, idx // 2, idx % 2)
        lbox.addLayout(scene_grid)
        sound_row = QHBoxLayout()
        sound_row.addWidget(_tlabel("界面轻触音效", 13), 1)
        self.soundSwitch = SwitchButton()
        bind(self.soundSwitch, "开", "setOnText")
        bind(self.soundSwitch, "关", "setOffText")
        bind(self.soundSwitch, "按钮轻触音效", "setAccessibleName")
        self.soundSwitch.setChecked(not self.sound.muted)
        self.soundSwitch.checkedChanged.connect(self._sound_switch_changed)
        sound_row.addWidget(self.soundSwitch)
        lbox.addLayout(sound_row)
        self.languageBox = ComboBox()
        self.languageBox.setMinimumWidth(0)
        self.languageBox.addItems([name for name, code in LANGUAGES])
        bind(self.languageBox, "界面语言 / Language", "setAccessibleName")
        language_label.setBuddy(self.languageBox)
        self.languageBox.currentIndexChanged.connect(self._language_changed)
        lbox.addWidget(self.languageBox)
        self.languageHint = _label("", 11, "muted")
        lbox.addWidget(self.languageHint)
        self.languageOverrideHint = _tlabel("本次选择立即生效；下次启动仍优先使用 AI_HELP_CHAT_LANG 指定的语言。", 11, "muted")
        lbox.addWidget(self.languageOverrideHint)
        adv_layout.addWidget(language)

        # 进阶模型与上下文参数
        advanced_params = _Surface(shape="panel", variant=1)
        ap = QVBoxLayout(advanced_params)
        ap.setContentsMargins(16, 14, 16, 16)
        ap.setSpacing(10)
        ap.addWidget(_tlabel("进阶生成参数", 14, "text", True))
        context_row = QHBoxLayout()
        context_label = _tlabel("参考最近消息条数", 13)
        context_row.addWidget(context_label, 1)
        self.contextBox = ComboBox()
        self.contextBox.addItems([str(value) for value in range(3, 31)])
        self.contextBox.setFixedWidth(84)
        self.contextBox.setFixedHeight(32)
        bind(self.contextBox, "参考的最近消息条数", "setAccessibleName")
        context_label.setBuddy(self.contextBox)
        context_row.addWidget(self.contextBox)
        ap.addLayout(context_row)
        target_row = QHBoxLayout()
        target_row.addWidget(_tlabel("群聊指定回复对象", 13), 1)
        self.targetSwitch = SwitchButton()
        bind(self.targetSwitch, "开", "setOnText")
        bind(self.targetSwitch, "关", "setOffText")
        bind(self.targetSwitch, "群聊指定回复对象", "setAccessibleName")
        target_row.addWidget(self.targetSwitch)
        ap.addLayout(target_row)
        think_row = QHBoxLayout()
        think_row.addWidget(_tlabel("起草时开启思考模式", 13), 1)
        self.thinkingSwitch = SwitchButton()
        bind(self.thinkingSwitch, "开", "setOnText")
        bind(self.thinkingSwitch, "关", "setOffText")
        bind(self.thinkingSwitch, "起草时开启思考模式", "setAccessibleName")
        think_row.addWidget(self.thinkingSwitch)
        ap.addLayout(think_row)
        adv_layout.addWidget(advanced_params)

        # 诊断工具、引导与更新
        tools_card = _Surface(shape="panel", variant=0)
        tc = QVBoxLayout(tools_card)
        tc.setContentsMargins(16, 14, 16, 16)
        tc.setSpacing(10)
        tc.addWidget(_tlabel("工具、引导与诊断", 14, "text", True))
        tc.addWidget(self.activityWrap)
        self.activityWrap.show()
        tool_btns = QHBoxLayout()
        tool_btns.setSpacing(8)
        self.activityButton = bind(ui.make_button("secondary"), "运行过程日志")
        self.activityButton.setFixedHeight(30)
        self.activityButton.clicked.connect(self.open_activity)
        tool_btns.addWidget(self.activityButton, 1)
        self.guideButton = bind(ui.make_button("secondary"), "新手操作指引")
        self.guideButton.setFixedHeight(30)
        self.guideButton.clicked.connect(self.open_onboarding)
        tool_btns.addWidget(self.guideButton, 1)
        tc.addLayout(tool_btns)
        debug_row = QHBoxLayout()
        debug_row.addWidget(_tlabel("OCR 识别调试视图", 13), 1)
        self.debugSwitch = SwitchButton()
        bind(self.debugSwitch, "开", "setOnText")
        bind(self.debugSwitch, "关", "setOffText")
        bind(self.debugSwitch, "调试视图", "setAccessibleName")
        self.debugSwitch.checkedChanged.connect(self._debug_toggled)
        debug_row.addWidget(self.debugSwitch)
        tc.addLayout(debug_row)
        update_row = QHBoxLayout()
        update_row.addWidget(_tlabel("启动时检查更新", 13), 1)
        self.updateSwitch = SwitchButton()
        bind(self.updateSwitch, "开", "setOnText")
        bind(self.updateSwitch, "关", "setOffText")
        bind(self.updateSwitch, "启动时检查更新", "setAccessibleName")
        update_row.addWidget(self.updateSwitch)
        tc.addLayout(update_row)
        check_now_row = QHBoxLayout()
        check_now_row.setSpacing(8)
        self.updateStatusLabel = _label(f"当前版本 v{VERSION}", 12, "muted")
        check_now_row.addWidget(self.updateStatusLabel, 1)
        self.checkUpdateBtn = bind(ui.make_button("secondary"), "检查更新")
        self.checkUpdateBtn.setFixedHeight(28)
        self.checkUpdateBtn.clicked.connect(lambda: self.on_check_update and self.on_check_update())
        check_now_row.addWidget(self.checkUpdateBtn)
        tc.addLayout(check_now_row)
        adv_layout.addWidget(tools_card)

        self.advancedBox.hide()
        body.addWidget(self.advancedBox)
        body.addStretch(1)
        self._load_settings()

    def _build_activity(self):
        self.activityPage = QWidget()
        layout = QVBoxLayout(self.activityPage)
        layout.setContentsMargins(20, 8, 20, 12)
        layout.setSpacing(10)

        heading = QHBoxLayout()
        heading.addWidget(_tool("return", "返回回复建议", self._back_home, self.activityPage))
        heading.addWidget(_ribbon_heading("运行过程", 17, self.activityPage), 0, Qt.AlignLeft)
        heading.addStretch(1)
        self.activityCopyBtn = ui.make_button("secondary", "复制诊断")
        self.activityCopyBtn.clicked.connect(self._copy_activity)
        heading.addWidget(self.activityCopyBtn)
        self.activityClearBtn = ui.make_button("ghost", "清空")
        self.activityClearBtn.clicked.connect(self._clear_activity)
        heading.addWidget(self.activityClearBtn)
        self.activityCopyIcon = _tool("copy", "复制诊断", self._copy_activity, self.activityPage)
        self.activityCopyIcon.hide()
        heading.addWidget(self.activityCopyIcon)
        self.activityClearIcon = _tool("delete", "清空运行记录", self._clear_activity, self.activityPage)
        self.activityClearIcon.hide()
        heading.addWidget(self.activityClearIcon)
        layout.addLayout(heading)

        card = _Surface()
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(4)
        self.activityNowLabel = _label("尚未记录运行步骤", 13, "text", True)
        self.activityNowLabel.setMinimumHeight(34)
        box.addWidget(self.activityNowLabel)
        box.addWidget(_label(
            "显示程序真实执行的步骤：读取会话列表、按范围拉取、请求模型、归档服务状态和失败原因。"
            "不记录消息正文、图片内容、令牌或 API Key。",
            12, "muted",
        ))
        layout.addWidget(card)

        self.activityView = QTextBrowser()
        self.activityView.setAccessibleName("运行过程记录")
        self.activityView.setOpenLinks(False)
        self.activityView.setFrameShape(QFrame.NoFrame)
        layout.addWidget(self.activityView, 1)
        self.pages.addWidget(self.activityPage)

    @staticmethod
    def _activity_color(level: str) -> str:
        return {"busy": ui.ACCENT_SOFT, "success": ui.OK, "warning": ui.WARN,
                "error": ui.ERR}.get(level, ui.TEXT_SOFT)

    def _activity_html(self, entry: dict) -> str:
        color = self._activity_color(entry.get("level"))
        clock = html_lib.escape(str(entry.get("clock", "")))
        stage = html_lib.escape(str(entry.get("stage", "")))
        text = html_lib.escape(str(entry.get("text", "")))
        return (
            "<div style='margin:0 0 8px 0;'>"
            f"<span style='color:{ui.MUTED};'>{clock}</span> "
            f"<span style='color:{color}; font-weight:600;'>{stage}</span><br>"
            f"<span style='color:{ui.TEXT_SOFT};'>{text}</span></div>"
        )

    def _set_activity_now(self, entry: dict | None):
        self.activityStrip.set_entry(entry)
        if entry is None:
            self.activityNowLabel.setText("尚未记录运行步骤")
            self.activityNowLabel.set_role("text")
            self.activityNowLabel.setToolTip("")
            return
        self.activityNowLabel.setText(
            f"{entry.get('clock', '')} · {entry.get('stage', '')} · {entry.get('text', '')}"
        )
        self.activityNowLabel.setToolTip(entry.get("detail") or entry.get("text") or "")
        role = {"busy": "accent", "success": "ok", "warning": "warn",
                "error": "err"}.get(entry.get("level"), "text")
        self.activityNowLabel.set_role(role)

    def _on_activity_entry(self, entry: dict):
        self._render_activity_snapshot()
        self._set_activity_now(entry)

    def _on_activity_cleared(self):
        self.activityView.clear()
        self._set_activity_now(None)

    def _clear_activity(self):
        activity.bus().clear()

    def _render_activity_snapshot(self):
        entries = activity.bus().snapshot()
        bar = self.activityView.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 8
        position = bar.value()
        self.activityView.setHtml("".join(self._activity_html(entry) for entry in entries))
        if follow:
            QTimer.singleShot(40, self._scroll_activity_bottom)
        else:
            QTimer.singleShot(
                0, lambda: self.activityView.verticalScrollBar().setValue(
                    min(position, self.activityView.verticalScrollBar().maximum())
                )
            )
        self._set_activity_now(entries[-1] if entries else None)

    def _scroll_activity_bottom(self):
        bar = self.activityView.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _copy_activity(self):
        lines = [
            f"{entry.get('clock', '')}  {entry.get('stage', '')}  {entry.get('text', '')}"
            for entry in activity.bus().snapshot()
        ]
        self.app.clipboard().setText("\n".join(lines) or "暂无运行记录")
        self.set_status("运行过程已复制到剪贴板（不含正文与密钥）", "success")

    def open_activity(self):
        if self.pages.currentWidget() == self.activityPage:
            return
        self.transition.play(self._enter_activity)

    def _enter_activity(self):
        self.pages.setCurrentWidget(self.activityPage)
        self._render_activity_snapshot()
        QTimer.singleShot(40, self._scroll_activity_bottom)
        self.settingsButton.setEnabled(True)
        self.activityButton.setEnabled(True)

    def _hint(self, text):
        """设置页字段下面的灰字说明：记下来，紧凑模式一起隐藏。"""
        label = _tlabel(text, 12, "muted")
        self._hintLabels.append(label)
        return label

    def _model_group(self, box, title, kind, table):
        """一组「来源 / 密钥 / 模型」控件，判断和起草各一份。table 是 core/providers.py 里那张表。"""
        group = SimpleNamespace(kind=kind, table=table, ids=list(table),
                                keyTitle="起草",
                                fetchTicket=None, fetchSerial=0)
        heading = QHBoxLayout()
        heading.addWidget(_tlabel(title, 14, "text", True), 1)
        group.keyState = _label("", 11, "ok", True, pill=True)
        heading.addWidget(group.keyState, 0, Qt.AlignRight | Qt.AlignVCenter)
        box.addLayout(heading)
        source_label = _tlabel("来源", 13)
        box.addWidget(source_label)
        group.providerBox = _FitCombo()
        group.providerBox.addItems([table[i].name for i in group.ids])
        bind(group.providerBox, lambda: f"{T(title)} · {T('来源')}", "setAccessibleName")
        source_label.setBuddy(group.providerBox)
        box.addWidget(group.providerBox)
        if kind == "draft":
            self.baseLabel = _label("Base URL", 13)
            box.addWidget(self.baseLabel)
            self.baseEdit = LineEdit()
            bind(self.baseEdit, "https://你的服务/v1", "setPlaceholderText")
            bind(self.baseEdit, "自定义来源 Base URL", "setAccessibleName")
            self.baseLabel.setBuddy(self.baseEdit)
            box.addWidget(self.baseEdit)
        key_label = _tlabel("密钥", 13)
        box.addWidget(key_label)
        group.keyEdit = PasswordLineEdit()
        bind(group.keyEdit, lambda: f"{T(title)} · {T('密钥')}", "setAccessibleName")
        key_label.setBuddy(group.keyEdit)
        group.keyEdit.returnPressed.connect(self._save)
        group.keyEdit.textChanged.connect(lambda: self._invalidate_fetch(group))
        group.keyEdit.setToolTip(
            "填写所选服务商的 API Key；未单独配置时会自动复用手机端已同步的 Key"
        )
        box.addWidget(group.keyEdit)
        model_label = _tlabel("模型", 13)
        box.addWidget(model_label)
        row = QHBoxLayout()
        row.setSpacing(8)
        group.modelBox = EditableComboBox()
        group.modelBox.setMinimumWidth(0)
        bind(group.modelBox, lambda: f"{T(title)} · {T('模型')}", "setAccessibleName")
        model_label.setBuddy(group.modelBox)
        row.addWidget(group.modelBox, 1)
        group.fetchButton = bind(ui.make_button("secondary"), "获取模型")
        bind(group.fetchButton, lambda: f"{T(title)} · {T('获取模型')}", "setAccessibleName")
        group.fetchButton.clicked.connect(lambda: self._fetch_models(group))
        row.addWidget(group.fetchButton)
        box.addLayout(row)
        group.status = _label("", 12, "muted")
        box.addWidget(group.status)
        group.stored_key = lambda: settings.llm_key_for(
            self._provider_of(group), self.baseEdit.text().strip())
        group.providerBox.currentIndexChanged.connect(lambda _: self._provider_changed(group))
        return group

    @staticmethod
    def _provider_of(group):
        return group.ids[max(0, group.providerBox.currentIndex())]

    def _provider_changed(self, group):
        """换来源：模型框回到这家该有的值（存的就是这家才用存的，否则用它的默认），状态清掉。"""
        provider = self._provider_of(group)
        saved = settings.draft_provider()
        stored = settings.draft_model()
        base = settings.draft_base_url()
        state = provider_state.switch_state(
            group.kind, provider, saved, stored, base, group.table,
        )
        group.modelBox.clear()
        group.modelBox.setText(state["model"])
        if state["clear_key"]:
            group.keyEdit.clear()
        self.baseEdit.setText(state["base"])
        group.fetchTicket = None
        group.fetchButton.setEnabled(True)
        bind(group.status, "", "setText")
        self._sync_model_fields()

    @staticmethod
    def _invalidate_fetch(group):
        """来源、密钥或地址一变，旧线程的模型回包就不能再写入这组控件。"""
        group.fetchTicket = None
        group.fetchButton.setEnabled(True)

    def _base_edited(self):
        self._invalidate_fetch(self.draft)
        self._sync_model_fields()

    def _sync_model_fields(self):
        """两组共用：密钥已配置/未配置、占位文案、自定义 Base URL 行的显隐，
        外加紧凑模式下把来源按钮上的文字省略——ComboBox 是 QPushButton，
        minimumSizeHint 按整段文字算，不会自动换行/省略，长名字会把设置页撑宽。"""
        for group in (self.draft,):
            provider = self._provider_of(group)
            name = group.table[provider].name
            owner = settings.key_owner()
            raw_key = group.stored_key()
            any_key = settings.key_present()
            state = provider_state.key_state(provider, owner, bool(raw_key), any_key)
            configured, mismatch = state["configured"], state["mismatch"]
            state_text = "需重填" if mismatch else ("已配置" if configured else "未配置")
            if configured and group.kind == "draft" and settings.key_source() == "shared":
                state_text = "已配置 · 手机同步"
            bind(group.keyState, state_text)
            group.keyState.setToolTip(
                "来自手机归档页保存的 Key，电脑本机配置后会优先使用本机 Key。"
                if state_text.endswith("手机同步") else "")
            if mismatch:
                bind(group.keyEdit, "换来源或地址后请重新填写密钥", "setPlaceholderText")
            elif configured:
                bind(group.keyEdit, "已配置，留空保留", "setPlaceholderText")
            else:
                bind(group.keyEdit,
                     lambda name=name: T("输入 {name} API 密钥").format(name=name),
                     "setPlaceholderText")
            group.keyState.set_role("warn" if mismatch else ("ok" if configured else "muted"))
        custom = providers.is_custom(self._provider_of(self.draft))
        self.baseLabel.setVisible(custom)
        self.baseEdit.setVisible(custom)
        if custom:
            bind(self.baseEdit,
                 "https://你的服务" if self._provider_of(self.draft) == "custom_anthropic"
                 else "https://你的服务/v1",
                 "setPlaceholderText")

    def _fetch_models(self, group):
        """「获取模型」：拿填的 key（没填就拿存的）去问接口，网络调用丢后台线程。"""
        provider = self._provider_of(group)
        custom = group.kind == "draft" and providers.is_custom(provider)
        base = self.baseEdit.text().strip() if custom else None
        key = group.keyEdit.text().strip() or group.stored_key()
        if not key:
            bind(group.status, "先填密钥", "setText")
            return
        if custom and not base:
            bind(group.status, "先填 Base URL", "setText")
            return
        group.fetchSerial += 1
        scope = (base or "").strip().rstrip("/")
        ticket = (provider, scope, group.fetchSerial)
        group.fetchTicket = ticket
        bind(group.status, "获取中…", "setText")
        group.fetchButton.setEnabled(False)
        threading.Thread(target=lambda: self._list_models(group, provider, key, base, ticket),
                         daemon=True).start()

    def _list_models(self, group, provider, key, base, ticket):
        """后台线程：按协议走 llm；失败把原因一起送回主线程。"""
        try:
            spec = providers.get_draft(provider)
            models = llm.list_models(spec.api_type, base or spec.base, key,
                                     headers=spec.headers)
            if spec.keep:
                models = [m for m in models if spec.keep(m)]
            reason = "" if models else "这个来源没返回任何模型"
        except Exception as exc:  # 线程里漏异常会静默吞掉，按钮就永远停在禁用态
            models, reason = [], str(exc)[:120]
        self._fetched.done.emit(group, ticket, models, reason)

    def _models_fetched(self, group, ticket, models, reason):
        """回到主线程：填进下拉框，原来选中的还在列表里就留着。"""
        if not provider_state.fetch_is_current(ticket, group.fetchTicket):
            return
        group.fetchTicket = None
        group.fetchButton.setEnabled(True)
        if not models:
            bind(group.status, reason or "获取失败，检查密钥、网络或 Base URL")
            return
        current = group.modelBox.text().strip()
        group.modelBox.clear()
        group.modelBox.addItems(models)
        if current in models:
            group.modelBox.setCurrentIndex(models.index(current))
        elif not current:
            group.modelBox.setCurrentIndex(0)  # 新来源没有默认模型时，先选列表第一个
        else:
            group.modelBox.setText(current)  # 手打的没在列表里也不清掉
        bind(group.status, lambda: T("共 {count} 个").format(count=len(models)))

    def _set_group(self, group, provider, model):
        """把存下来的来源和模型放回一组控件里；填充不算用户操作，别触发换来源的重置。"""
        group.providerBox.blockSignals(True)
        group.providerBox.setCurrentIndex(group.ids.index(provider))
        group.providerBox.blockSignals(False)
        group.keyEdit.clear()
        group.modelBox.clear()
        group.modelBox.setText(model)
        group.fetchTicket = None
        group.fetchButton.setEnabled(True)
        bind(group.status, "", "setText")

    def _load_language(self):
        lang = i18n.language()
        index = next((i for i, (_, code) in enumerate(LANGUAGES) if code == lang), 0)
        self.languageBox.blockSignals(True)
        self.languageBox.setCurrentIndex(index)
        self.languageBox.blockSignals(False)
        bind(self.languageHint, "选择后立即生效，并自动保存。", "setText")
        self.languageOverrideHint.setVisible(bool(os.environ.get("AI_HELP_CHAT_LANG", "").strip()))

    def _language_changed(self, index):
        if not 0 <= index < len(LANGUAGES):
            return
        try:
            settings.save(lang_text=LANGUAGES[index][1])
        except Exception:
            self._load_language()
            bind(self.languageHint, "语言保存失败，请检查配置文件是否可写后重试。", "setText")
            return
        i18n.reload(LANGUAGES[index][1])
        self._retranslate()
        bind(self.languageHint, "语言已切换并保存。", "setText")
        if self.on_language_changed:
            self.on_language_changed()

    def _retranslate(self):
        """只重画文字，保留输入、控件状态和进行中的模型请求。"""
        i18n.retranslate(self.win)
        blocked = self.relationshipBox.blockSignals(True)
        for index, (name, _) in enumerate(_RELATIONSHIPS):
            self.relationshipBox.setItemText(index, T(name))
        self.relationshipBox.blockSignals(blocked)
        self._refresh_history_text()

    def _load_settings(self):
        self._load_language()
        relationship = settings.relationship()
        index = next((i for i, (_, value) in enumerate(_RELATIONSHIPS) if value == relationship),
                     len(_RELATIONSHIPS) - 1)
        self.relationshipBox.setCurrentIndex(index)
        self.relEdit.setText(relationship if _RELATIONSHIPS[index][1] is None else "")
        self.relEdit.setVisible(_RELATIONSHIPS[index][1] is None)
        self.styleEdit.setText(settings.style())
        self.contextBox.setCurrentIndex(max(0, min(27, settings.context() - 3)))
        self.targetSwitch.setChecked(settings.reply_target())
        self.autoSwitch.setChecked(settings.auto_analyze())
        self.redactSwitch.setChecked(settings.redact_sensitive())
        self.qqMainSwitch.setChecked(settings.qq_main_window())
        self.closeActionBox.setCurrentIndex(settings.CLOSE_ACTIONS.index(settings.close_action()))
        self.switchNotifySwitch.setChecked(settings.notify_on_switch())
        self.hotkeyBox.setCurrentIndex(settings.HOTKEY_PRESETS.index(settings.global_hotkey()))
        self._sync_tray_menu()
        self._set_group(self.draft, settings.draft_provider(), settings.draft_model())
        self.baseEdit.setText(settings.draft_base_url())
        self.thinkingSwitch.setChecked(settings.thinking())
        self.updateSwitch.setChecked(settings.check_update())
        self.set_debug_switch(settings.debug_view())  # 屏蔽信号地拨，别在加载时开关一遍窗口
        self._sync_model_fields()  # 上面屏蔽了信号，这里补一次
        self.settingsFeedback.hide()

    def _save(self):
        relationship = _RELATIONSHIPS[self.relationshipBox.currentIndex()][1]
        relationship = relationship or self.relEdit.text().strip()
        draft_provider = self._provider_of(self.draft)
        base = self.baseEdit.text().strip()
        if not relationship:
            self._settings_feedback("请填写关系背景，或选择一个已有选项。", error=True)
            self.relEdit.setFocus()
            return
        if providers.is_custom(draft_provider) and not base:
            self._settings_feedback("自定义来源要填 Base URL。", error=True)
            self.baseEdit.setFocus()
            return
        for group, provider in ((self.draft, draft_provider),):
            name = group.table[provider].name
            has_key = bool(group.keyEdit.text().strip() or group.stored_key())
            if not has_key:
                self._settings_feedback(lambda group=group:
                                        T("请先填写 {name} 的 API 密钥。").format(name=T(group.keyTitle)), error=True)
                group.keyEdit.setFocus()
                return
            if not group.modelBox.text().strip():
                self._settings_feedback(lambda: T("{name} 请先获取并选择一个模型。").format(name=name), error=True)
                group.modelBox.setFocus()
                return
        try:
            close_choice = settings.CLOSE_ACTIONS[max(0, self.closeActionBox.currentIndex())]
            hotkey_choice = settings.HOTKEY_PRESETS[max(0, self.hotkeyBox.currentIndex())]
            settings.save(relationship, self.contextBox.currentIndex() + 3,
                          draft_provider_text=draft_provider,
                          llm_key_text=self.draft.keyEdit.text().strip() or None,
                          draft_model_text=self.draft.modelBox.text().strip(),
                          draft_base_url_text=base if providers.is_custom(draft_provider) else "",
                          reply_target_on=self.targetSwitch.isChecked(),
                          auto_analyze_on=self.autoSwitch.isChecked(),
                          redact_sensitive_on=self.redactSwitch.isChecked(),
                          style_text=self.styleEdit.text().strip(),
                          thinking_on=self.thinkingSwitch.isChecked(),
                          check_update_on=self.updateSwitch.isChecked(),
                          close_action_text=close_choice,
                          notify_on_switch_on=self.switchNotifySwitch.isChecked(),
                          qq_main_window_on=self.qqMainSwitch.isChecked(),
                          global_hotkey_text=hotkey_choice)
        except Exception:
            self._settings_feedback("保存失败，请检查配置文件是否可写后重试。", error=True)
            return
        self._load_settings()
        ok_hk, hk_err = self._apply_global_hotkey(settings.global_hotkey(), quiet=False)
        self._render_targets()  # 开关刚改过，回到首页时这一行该显该藏得重算一次
        if ok_hk:
            self._settings_feedback("设置已保存，将用于下一次回复。")
        else:
            self._settings_feedback(f"设置已保存，但{hk_err}", error=True)
        activity.log(
            "设置",
            f"模型设置已保存 · {self.draft.table[draft_provider].name} / "
            f"{self.draft.modelBox.text().strip()} · 上下文 {self.contextBox.currentIndex() + 3} 条",
            level="success",
        )
        self.setupButton.hide()
        self._refresh_config_pill()
        if not self.cands and not self._busy:
            self._empty_text()
            self.set_status("配置已就绪，选择对象即可开始养成", "idle")

    def _debug_toggled(self, on):
        """调试视图独立于「保存设置」：拨一下就开窗/收窗，顺手落盘，重启还在。"""
        settings.save(debug_view_on=on)
        if self.on_toggle_debug:
            self.on_toggle_debug(on)

    def set_debug_switch(self, on):
        """调试窗被用户直接关掉时把开关拨回去；屏蔽信号，免得又回调一圈。"""
        self.debugSwitch.blockSignals(True)
        self.debugSwitch.setChecked(on)
        self.debugSwitch.blockSignals(False)

    def _settings_feedback(self, text, error=False):
        self.settingsFeedback.set_role("err" if error else "ok")
        bind(self.settingsFeedback, text)
        self.settingsFeedback.show()

    def open_settings(self):
        if self.pages.currentWidget() == self.settingsPage:
            return
        self.transition.play(self._enter_settings)

    def _tour_steps(self):
        ready = settings.has_key()
        return [
            TourStep("source", "选平台，开窗即录入",
                     "先选「自动 / 微信 / QQ」。在微信或新版 QQ NT 主窗口点进好友即可读取对话。"
                     "想看多天历史，点右侧放大镜搜索本地记录。",
                     lambda: [self.capturePlatformBox, self.chatBox, self.searchToggleBtn]),
            TourStep("goal", "调教关系与本轮目标",
                     "点「调教画像」设定关系和 4 档攻略强度。把想法写进「本轮想怎么推进」，"
                     "或点「+ 改草稿」把话说得更自然。",
                     lambda: [self.autoPersonaBtn, self.togglePersonaBtn, self.coachToggleBtn, self.goalEdit]),
            TourStep("generate", "一键读取并生成回复",
                     "打开好友聊天窗后点这里，或在托盘中按默认快捷键 Alt+Q，"
                     "读取当前屏幕对话，生成 3 条候选。挑一句改好，自己发出去。",
                     lambda: [self.quickButton]),
            TourStep("settings", "配置中心与窗口维护",
                     "随时点「配置」调整 QQ 主窗识别、关窗隐藏到托盘、切窗提醒条和全局快捷键。"
                     if ready else "点「配置」填入模型 API Key（默认 DeepSeek）即可开聊，"
                     "也可以调整托盘、切窗提醒和快捷键。",
                     lambda: [self.settingsButton, self._configPill],
                     badge="✓ 模型密钥已就绪，无需重复填写" if ready else "尚缺模型 API Key",
                     action_label="" if ready else "去填 Key",
                     on_action=None if ready else self._tour_open_key),
            TourStep("finish", "准备开聊，真诚最打动人",
                     "AI 帮你看懂潜台词、稳住节奏，绝不替你自动发送。点「开始使用」，"
                     "现在就去和 TA 好好聊聊吧！", lambda: []),
        ]

    def _tour_open_key(self):
        def show_key():
            self._enter_settings()
            self.settingsPage.ensureWidgetVisible(self.draft.keyEdit)
            self.draft.keyEdit.setFocus()

        self.transition.play(show_key)

    def open_onboarding(self):
        self._tourTimer.stop()
        if self._force_quit:
            return
        if self.transition.running:
            self._tourTimer.start(60)
        elif self.pages.currentWidget() != self.home:
            self.transition.play(self._enter_home)
            self._tourTimer.start(60)
        else:
            self.home.widget().layout().activate()
            self._spotlightTour.start(0)

    def _onboarding_source_status(self):
        counts = {platform: sum(1 for row in self.qqGroup._meta_by_title.values()
                               if row.get("platform", "qq") == platform)
                  for platform in ("qq", "wechat")}
        return {"wechat": self.qqGroup.moect.configured,
                "qq": bool(self.qqGroup.archive_base or (self.qqGroup.account and self.qqGroup.archive_db_path.is_file())),
                "qq_live": self.qqGroup.archive_source_online,
                "qq_window": os.name == 'nt',
                "qq_service": self.qqGroup.archive_online,
                "qq_count": counts["qq"], "wechat_count": counts["wechat"]}

    def _onboarding_recheck_sources(self):
        self.qqGroup.force_refresh_catalog()
        if self.qqGroup.archive_base:
            self.qqGroup._http(self.qqGroup.archive_base + "/health", self.qqGroup.archive_token,
                               self.qqGroup._on_archive_health)

    def _apply_onboarding_session(self, payload, *, persist=True):
        title = payload.get("title")
        was_current = getattr(self, "_shown", None) == title
        key = self.qqGroup.profile_key_for(title)
        if not key or key != payload.get("profile_key"):
            raise ValueError("所选会话已变化，请刷新列表后重新确认。")
        from services.qq_chat_archive.scope import date_bounds
        date_bounds(payload.get("date_from"), payload.get("date_to"))
        if persist:
            settings.save_profile(title, payload.get("background", ""), persona=payload.get("persona"), profile_key=key)
            settings.save_session_reply(key, "auto" if payload.get("auto") else "manual", payload.get("context", settings.context()))
            settings.save_startup_session(payload)
            changed = getattr(self, "on_persona_changed", None)
            if callable(changed):
                changed(title)
        self._back_home()
        if persist:
            self.platformFilter.setCurrentIndex(1 if key.startswith("qq:") else 2)
        self.select_manual_chat(title)
        if was_current:
            self.qqGroup.set_active_chat(title)
            self._refresh_persona_ui()
        self.qqGroup.listenCheck.setChecked(bool(payload.get("listen")))
        self.qqGroup.dateFrom.setDate(QDate.fromString(payload["date_from"], "yyyy-MM-dd"))
        self.qqGroup.dateTo.setDate(QDate.fromString(payload["date_to"], "yyyy-MM-dd"))
        if not persist:
            self.qqGroup.align_restored_range(title)
        self.qqGroup.pull_selected()
        self._setup_restore_done = True
        self.set_status("配置已应用，正在按确认范围载入会话；新消息与读取进度会显示在这里。", "busy")
        return True

    def _restore_onboarding_session(self):
        if getattr(self, "_setup_restore_done", False) or self._shown:
            return
        saved = settings.startup_session()
        if not saved.get("restore") or not saved.get("profile_key"):
            return
        for title in self.qqGroup._meta_by_title:
            if self.qqGroup.profile_key_for(title) == saved["profile_key"]:
                if not self._chat_matches_platform(title):
                    self._setup_restore_done = True
                    return
                try:
                    self._apply_onboarding_session({**saved, "title": title}, persist=False)
                except (ValueError, OSError):
                    self._setup_restore_done = True
                    self.set_status("上次会话配置暂不可恢复，可在操作指引中重新确认。", "warning")
                return

    def _rescan_wechat_after_connect(self):
        if self.qqGroup.rescan_wechat_source():
            self.catalogProgressBar.show()
            self.set_status("已检测到 Moect 微信密钥，正在重新载入会话列表", "success")
            return True
        else:
            self.set_status("尚未检测到 Moect 微信密钥，请确认微信登录后点击“连接微信”", "warning")
            return False

    def maybe_show_onboarding(self) -> bool:
        """首次启动自动打开一次，返回是否打开了指引。"""
        from app.onboarding import is_seen

        if is_seen() or self._tourTimer.isActive() or self._spotlightTour.isVisible():
            return False
        self._tourTimer.start(60)
        return True

    def _on_onboarding_preferences(self, muted: bool):
        """引导页保存后立即把主界面、语言和音效同步到新值。"""
        i18n.reload()
        self._retranslate()
        self._load_settings()
        self.sound.set_muted(bool(muted))
        if getattr(self, "soundSwitch", None) is not None:
            self.soundSwitch.blockSignals(True)
            self.soundSwitch.setChecked(not muted)
            self.soundSwitch.blockSignals(False)
        self._sync_sound_icon()

    def _enter_settings(self):
        self._load_settings()
        self.pages.setCurrentWidget(self.settingsPage)
        self.settingsButton.setEnabled(False)
        if not settings.has_key():
            self.draft.keyEdit.setFocus()
        self.settingsPage.verticalScrollBar().setValue(0)

    def _back_home(self):
        if self.pages.currentWidget() == self.home:
            return
        self.transition.play(self._enter_home)

    def _enter_home(self):
        self.draft.keyEdit.clear()
        self.pages.setCurrentWidget(self.home)
        self.settingsButton.setEnabled(True)
        self._refresh_config_pill()

    def start_archive_sync(self):
        self.qqGroup.start_background_sync()

    def _tray_available(self) -> bool:
        if (self.app.platformName() or "").lower() == "offscreen":
            return False
        return bool(self._tray is not None and QSystemTrayIcon.isSystemTrayAvailable())

    def _setup_tray(self):
        if (self.app.platformName() or "").lower() == "offscreen":
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = self.win.windowIcon()
        if icon.isNull():
            icon = ui.make_icon("bolt", ui.ACCENT, 24)
        tray = QSystemTrayIcon(icon, self.win)
        tray.setToolTip("AI Help Chat · efHelpme")
        menu = QMenu()
        act_show = QAction("打开主界面", menu)
        act_show.triggered.connect(self.show_and_raise)
        act_gen = QAction("⚡ 读取当前聊天并生成", menu)
        act_gen.triggered.connect(self._summon_and_generate)
        act_notify = QAction("切换聊天时弹出提醒", menu)
        act_notify.setCheckable(True)
        act_notify.setChecked(settings.notify_on_switch())
        act_notify.toggled.connect(self._toggle_switch_notify_from_tray)
        act_cfg = QAction("配置中心", menu)
        act_cfg.triggered.connect(self._open_settings_from_tray)
        act_quit = QAction("彻底退出", menu)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_show)
        menu.addAction(act_gen)
        menu.addSeparator()
        menu.addAction(act_notify)
        menu.addAction(act_cfg)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.app.setQuitOnLastWindowClosed(False)
        self._tray = tray
        self._trayMenu = menu
        self._trayNotifyAction = act_notify

    def _sync_tray_menu(self):
        if self._trayNotifyAction is not None:
            prev = self._trayNotifyAction.blockSignals(True)
            self._trayNotifyAction.setChecked(settings.notify_on_switch())
            self._trayNotifyAction.blockSignals(prev)

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_and_raise()

    def _toggle_switch_notify_from_tray(self, checked: bool):
        try:
            settings.save(notify_on_switch_on=bool(checked))
        except Exception:
            pass
        self.switchNotifySwitch.blockSignals(True)
        self.switchNotifySwitch.setChecked(bool(checked))
        self.switchNotifySwitch.blockSignals(False)

    def _open_settings_from_tray(self):
        self.show_and_raise()
        self.open_settings()

    def _apply_global_hotkey(self, combo: str, *, quiet: bool = False) -> tuple[bool, str]:
        ok, err = self._hotkey.register(combo)
        if not ok and not quiet:
            activity.log("快捷键", err, level="warning")
        return ok, err

    def _on_hotkey_triggered(self):
        self._summon_and_generate()

    def _summon_and_generate(self):
        self.show_and_raise()
        if self.pages.currentWidget() != self.home:
            self._back_home()
        if self.on_quick_analyze:
            self.on_quick_analyze()

    def show_and_raise(self):
        if not self.win.isVisible():
            self.win.show()
        if self.win.isMinimized():
            self.win.showNormal()
        self.win.raise_()
        self.win.activateWindow()

    def _hide_to_tray(self):
        self.win.hide()
        if self._tray is not None and not self._trayHintShown:
            self._trayHintShown = True
            hk = settings.global_hotkey()
            tip = f"已隐藏到系统托盘继续待命；按 {hk} 或点击托盘图标可随时呼出。" if hk else "已隐藏到系统托盘继续待命；点击托盘图标可随时呼出。"
            try:
                self._tray.showMessage("AI Help Chat · efHelpme", tip, QSystemTrayIcon.Information, 3200)
            except Exception:
                pass

    def _finish_exit(self, event):
        self._force_quit = True
        self._tourTimer.stop()
        self._spotlightTour.finish(mark_complete=False)
        if self._switchToast is not None:
            self._switchToast.hide()
        if self._tray is not None:
            self._tray.hide()
        event.accept()
        if not self.app.quitOnLastWindowClosed():
            QTimer.singleShot(0, self.app.quit)

    def _handle_close_request(self, event):
        if self._force_quit or not self._tray_available():
            self._finish_exit(event)
            return
        action = settings.close_action()
        if action == "exit":
            self._finish_exit(event)
            return
        if action == "tray":
            event.ignore()
            self._hide_to_tray()
            return
        dlg = _CloseConfirmDialog(
            self.win,
            icon_path=getattr(self, "_brandIconPath", ""),
            hotkey_label=settings.global_hotkey(),
        )
        dlg.exec()
        if dlg.choice == "tray":
            if dlg.remember():
                try:
                    settings.save(close_action_text="tray")
                    self.closeActionBox.setCurrentIndex(settings.CLOSE_ACTIONS.index("tray"))
                except Exception:
                    pass
            event.ignore()
            self._hide_to_tray()
        elif dlg.choice == "exit":
            if dlg.remember():
                try:
                    settings.save(close_action_text="exit")
                    self.closeActionBox.setCurrentIndex(settings.CLOSE_ACTIONS.index("exit"))
                except Exception:
                    pass
            self._finish_exit(event)
        else:
            event.ignore()

    def quit_app(self):
        self._force_quit = True
        if self._switchToast is not None:
            self._switchToast.hide()
        self.win.close()
        self.app.quit()

    def notify_session_switch(self, title: str, subtitle: str = "已切换聊天对象"):
        """后台维护或自动跟随时弹出不抢焦点的轻量切换提醒条（可在设置关闭）。"""
        import time as _time
        clean = str(title or "").strip()
        if not clean or not settings.notify_on_switch():
            return
        now = _time.monotonic()
        if self._lastSwitchNotice[0] == clean and now - self._lastSwitchNotice[1] < 4.0:
            return
        self._lastSwitchNotice = (clean, now)
        if (self.app.platformName() or "").lower() == "offscreen":
            return
        if self._switchToast is None:
            self._switchToast = _SwitchToast(
                icon_path=getattr(self, "_brandIconPath", ""),
                on_generate=self._summon_and_generate,
                on_show=self.show_and_raise,
                on_disable=self._disable_switch_notify,
            )
        self._switchToast.popup(clean, subtitle)

    def _disable_switch_notify(self):
        try:
            settings.save(notify_on_switch_on=False)
        except Exception:
            pass
        self.switchNotifySwitch.blockSignals(True)
        self.switchNotifySwitch.setChecked(False)
        self.switchNotifySwitch.blockSignals(False)
        self._sync_tray_menu()
        self.set_status("已关闭切换窗口提醒（可随时在「配置」重新开启）", "idle")

    def shutdown(self):
        self._force_quit = True
        self._tourTimer.stop()
        self._spotlightTour.finish(mark_complete=False)
        self._hotkey.unregister()
        if self._switchToast is not None:
            self._switchToast.hide()
        if self._tray is not None:
            self._tray.hide()
        self.qqGroup.shutdown()

    def auto_follow_enabled(self) -> bool:
        return self.followCheck.isChecked()

    def profile_key_of(self, title: str | None = None) -> str | None:
        t = title if title is not None else self._shown
        if t and is_archived_chat(t):
            return self.qqGroup.profile_key_for(t)
        return self._live_profile_keys.get(t)

    def known_names_of(self, title: str | None = None) -> list[str]:
        t = title if title is not None else self._shown
        if t and is_archived_chat(t):
            return self.qqGroup.known_names_for(t)
        return []

    def is_chat_loading(self, title: str) -> bool:
        return bool(is_archived_chat(title) and self.qqGroup.is_loading(title))

    def _on_archive_conversations(self, titles: list):
        for title in titles:
            self._add_chat(title)
        if not self._shown and titles and self.followCheck.isChecked():
            self.select_chat(titles[0])
        elif not self._shown:
            self._capture_text(self.captureSwitch.isChecked())

    def _on_archive_synced(self, title: str, rows: list, incoming: bool):
        if self._shown == title:
            self.quickButton.setEnabled(bool(rows))
        if rows:
            last_her = next((r[1] for r in reversed(rows) if r[0] == "her"), None)
            if last_her:
                self.hers[title] = last_her
                if self._shown == title:
                    self._show_latest(last_her)
        if self.on_archive_synced:
            self.on_archive_synced(title, rows, incoming)

    def _on_archive_fetch_finished(self, title: str, rows: list, ok: bool):
        if self._shown == title:
            self.catalogProgressBar.hide()
        if self._shown == title:
            self.quickButton.setEnabled(bool(rows))
        if self.on_archive_fetch_done:
            self.on_archive_fetch_done(title, rows, ok)

    def _on_archive_load_failed(self, title: str, reason: str):
        if self._shown == title:
            self.catalogProgressBar.hide()
        if self._shown == title:
            self.quickButton.setEnabled(bool(self.qqGroup.transcript_for(title)))
        if self.on_archive_load_failed:
            self.on_archive_load_failed(title, reason)

    def _on_catalog_updated(self, total: int):
        self._restore_onboarding_session()
        self.catalogProgressBar.hide()
        if total > 0 and T("搜索缓存会话") == "搜索缓存会话":
            self.searchEdit.setPlaceholderText(f"搜索已缓存的 {total} 个微信/QQ会话（备注/昵称/拼音/群号）")
        if self.searchCard.isVisible() and self.searchEdit.text().strip():
            self._update_search_results(self.searchEdit.text(), preserve_selection=True)

    @staticmethod
    def _sync_index(box, index):
        previous = box.blockSignals(True)
        try:
            box.setCurrentIndex(index)
        finally:
            box.blockSignals(previous)

    def _capture_platform_changed(self, index):
        if index < 0:
            return
        platform = settings.CAPTURE_PLATFORMS[index]
        catalog = "all" if platform == "auto" else platform
        try:
            settings.save(capture_platform_text=platform, catalog_filter_text=catalog)
        except (OSError, ValueError):
            for box in (self.capturePlatformBox, self.settingsPlatformBox):
                self._sync_index(box, settings.CAPTURE_PLATFORMS.index(settings.capture_platform()))
            self.set_status("平台选择保存失败，请检查配置文件", "error")
            return
        for box in (self.capturePlatformBox, self.settingsPlatformBox):
            self._sync_index(box, index)
        self._sync_index(self.platformFilter, settings.CATALOG_FILTERS.index(catalog))
        self._refresh_filter()
        if self.on_capture_platform_changed:
            self.on_capture_platform_changed(platform)

    def _platform_filter_changed(self, index: int):
        if index < 0:
            return
        try:
            settings.save(catalog_filter_text=self._selected_platform())
        except (OSError, ValueError):
            self._sync_index(self.platformFilter, settings.CATALOG_FILTERS.index(settings.catalog_filter()))
            self.set_status("会话来源保存失败，请检查配置文件", "error")
            return
        self._refresh_filter()

    def _refresh_filter(self):
        self._rebuild_chat_filter()
        if self.searchEdit.text().strip():
            self._update_search_results(self.searchEdit.text())

    def _rebuild_chat_filter(self):
        """Rebuild the current-session dropdown so source filters apply before selection."""
        shown = self._shown
        keep_hidden = shown and not self._chat_matches_platform(shown)
        self.chatBox.blockSignals(True)
        self.chatBox.clear()
        for match in self.qqGroup.search_conversations("", limit=1000,
                                                       platform=self._selected_platform()):
            self._add_chat(match["title"])
        for live_title in self._chat_platforms:
            self._add_chat(live_title)
        if shown:
            index = self.chatBox.findText(shown)
            if index >= 0:
                self.chatBox.setCurrentIndex(index)
            else:
                self.chatBox.setCurrentIndex(-1)
        else:
            self.chatBox.setCurrentIndex(-1)
        self.chatBox.blockSignals(False)
        if keep_hidden and self.chatBox.currentIndex() < 0:
            self._chat = ""
            self._switch_to("")
            self.set_status(f"已切换到「{self.platformFilter.currentText()}」，请重新选择会话", "warning")

    def _selected_platform(self) -> str:
        return settings.CATALOG_FILTERS[self.platformFilter.currentIndex()]

    def _chat_matches_platform(self, title: str) -> bool:
        platform = self._selected_platform()
        if platform == "all":
            return True
        if not is_archived_chat(title):
            return self._chat_platforms.get(title) == platform
        meta = self.qqGroup._meta_by_title.get(title, {})
        return (meta.get("platform") or ("wechat" if is_wechat_archived(title) else "qq")) == platform

    def register_live_chat(self, title, platform):
        """同名跨平台窗口分开显示与存储，填入校验仍使用原始 OCR 标题。"""
        identity = (platform, title)
        if identity not in self._live_titles:
            label = title
            if label in self._chat_platforms or is_archived_chat(label):
                app_name = {"qq": "QQ", "wechat": "微信"}.get(platform, platform)
                label = f"{title} · {app_name}窗口"
                while label in self._chat_platforms:
                    label += " ·"
            self._live_titles[identity] = label
            self._chat_platforms[label] = platform
            self._live_profile_keys[label] = f"ocr:{platform}:{title}"
            self._add_chat(label)
        return self._live_titles[identity]

    def _refresh_catalog(self):
        self.qqGroup.force_refresh_catalog()
        self.catalogProgressBar.show()
        if not self._busy:
            self.set_status("正在刷新微信与 QQ 全量会话缓存列表…")

    @staticmethod
    def _format_search_time(ts: int) -> str:
        if not ts or ts <= 0:
            return "历史快照"
        try:
            dt = datetime.fromtimestamp(ts)
            now = datetime.now()
            if dt.date() == now.date():
                return dt.strftime("%H:%M")
            if dt.year == now.year:
                return dt.strftime("%m-%d")
            return dt.strftime("%Y-%m")
        except (OSError, ValueError, OverflowError):
            return ""

    def _update_search_results(self, text: str = "", *, preserve_selection: bool = False):
        raw = text if isinstance(text, str) else self.searchEdit.text()
        query = (raw or "").strip()
        if not query:
            self.searchCard.hide()
            self.searchList.clear()
            return
        if getattr(self, "searchDrawer", None) is not None and not self.searchDrawer.isVisible():
            self.searchDrawer.show()

        prev_row = self.searchList.currentRow()
        prev_item = self.searchList.currentItem()
        prev_stable_key = prev_item.data(Qt.UserRole + 1) if (preserve_selection and prev_item is not None) else None

        matches = self.qqGroup.search_conversations(query, limit=30,
                                                    platform=self._selected_platform())
        q_tokens = query.lower().split()
        seen_titles = {m["title"] for m in matches}
        for ocr_title in self.feeds:
            if ocr_title not in seen_titles and not is_archived_chat(ocr_title):
                low = ocr_title.lower()
                if all(tok in low for tok in q_tokens):
                    matches.append({
                        "title": ocr_title,
                        "profile_key": f"ocr::{ocr_title}",
                        "display_name": ocr_title,
                        "platform": "ocr",
                        "kind": "chat",
                        "peer_uin": "",
                        "last_ts": 0,
                        "summary": self.hers.get(ocr_title, ""),
                    })

        self.searchList.clear()
        if not matches:
            empty_item = QListWidgetItem("未找到匹配的缓存会话")
            empty_item.setFlags(Qt.NoItemFlags)
            self.searchList.addItem(empty_item)
            self.searchAnalyzeBtn.setEnabled(False)
            self.searchHint.setText("未匹配到会话，可点右侧刷新按钮重扫目录")
            self.searchList.setFixedHeight(46)
            self.searchCard.show()
            return

        restored_row = -1
        for idx, entry in enumerate(matches[:30]):
            title = entry["title"]
            stable_key = entry.get("profile_key") or title
            t_str = self._format_search_time(entry.get("last_ts", 0))
            snip = " ".join(str(entry.get("summary") or "").split())
            if len(snip) > 18:
                snip = snip[:18] + "…"
            line = title + (f"  ·  {t_str}" if t_str else "") + (f"  ·  {snip}" if snip else "")
            item = QListWidgetItem(line)
            item.setData(Qt.UserRole, title)
            item.setData(Qt.UserRole + 1, stable_key)
            tips = [title]
            if entry.get("peer_uin"):
                tips.append(f"标识：{entry['peer_uin']}")
            if entry.get("summary"):
                tips.append(f"最近：{entry['summary'][:120]}")
            item.setToolTip("\n".join(tips))
            self.searchList.addItem(item)
            if prev_stable_key and stable_key == prev_stable_key:
                restored_row = idx

        if preserve_selection and prev_stable_key:
            if restored_row >= 0:
                self.searchList.setCurrentRow(restored_row)
                self.searchAnalyzeBtn.setEnabled(True)
            elif prev_row > 0:
                # User had navigated to a specific non-zero item that vanished; do not silently arm row 0
                self.searchList.setCurrentRow(-1)
                self.searchAnalyzeBtn.setEnabled(False)
            else:
                self.searchList.setCurrentRow(0)
                self.searchAnalyzeBtn.setEnabled(True)
        else:
            self.searchList.setCurrentRow(0)
            self.searchAnalyzeBtn.setEnabled(True)
        total_cached = self.qqGroup.catalog_count()
        self.searchHint.setText(f"找到 {len(matches)} 个会话（共缓存 {total_cached} 个 · 回车切换 · Ctrl+回车分析）")
        self.searchList.setFixedHeight(min(196, max(44, len(matches[:30]) * 36 + 8)))
        self.searchCard.show()

    def _close_search_results(self):
        self.searchCard.hide()
        self.searchList.clear()
        if self.searchEdit.text():
            self.searchEdit.blockSignals(True)
            self.searchEdit.clear()
            self.searchEdit.blockSignals(False)

    def _activate_selected_search_item(self, analyze_now: bool = False) -> bool:
        item = self.searchList.currentItem()
        if item is None:
            return False
        return self._on_search_item_activated(item, analyze_now=analyze_now)

    def _on_search_item_activated(self, item, analyze_now: bool = False) -> bool:
        title = item.data(Qt.UserRole) if item is not None else None
        if not title:
            return False
        self.select_manual_chat(str(title), analyze_now=analyze_now)
        return True

    def _focus_chat_window(self):
        if self.on_focus_window:
            self.on_focus_window()

    def select_live_chat(self, title: str):
        """用户主动聚焦聊天窗口时强制切到对应实时会话，并保持状态同步。"""
        if not title:
            return
        self._chat = title
        self._add_chat(title)
        index = self.chatBox.findText(title)
        if index >= 0:
            self.chatBox.blockSignals(True)
            self.chatBox.setCurrentIndex(index)
            self.chatBox.blockSignals(False)
        if title != self._shown:
            self._switch_to(title)
        else:
            self._follow_text()

    def select_chat(self, title: str):
        if not title:
            return
        self._add_chat(title)
        if self._shown and self.can_auto_switch is not None and not self.can_auto_switch():
            return
        index = self.chatBox.findText(title)
        if index >= 0 and title != self._shown:
            self.chatBox.blockSignals(True)
            self.chatBox.setCurrentIndex(index)
            self.chatBox.blockSignals(False)
            self._switch_to(title)

    def select_manual_chat(self, title: str, *, analyze_now: bool = False):
        if not title:
            return
        self._close_search_results()
        self._add_chat(title)
        if self.followCheck.isChecked():
            self.followCheck.blockSignals(True)
            self.followCheck.setChecked(False)
            self.followCheck.blockSignals(False)
        index = self.chatBox.findText(title)
        if index >= 0:
            self.chatBox.blockSignals(True)
            self.chatBox.setCurrentIndex(index)
            self.chatBox.blockSignals(False)
        if title != self._shown:
            self._switch_to(title)
        if analyze_now and self.on_quick_analyze:
            self.on_quick_analyze()
        elif not self._busy:
            if self.is_chat_loading(title):
                self.set_status(f"已锁定「{title}」，正在读取记录（可直接点“立即生成建议”排队分析）")
            else:
                self.set_status(f"已定位并锁定「{title}」，点“立即生成建议”即可分析")

    def _on_follow_changed(self, _state):
        checked = self.followCheck.isChecked()
        self._follow_text()
        if checked and self.on_follow_toggled:
            self.on_follow_toggled(True)

    def _group_chat(self, title):
        return is_archived_group(title) or bool(self.targets.get(title, ([], None))[0])

    def _refresh_persona_ui(self):
        title = self._shown
        has_chat = bool(title)
        self.autoPersonaBtn.setEnabled(has_chat)
        self.togglePersonaBtn.setEnabled(has_chat)
        if not has_chat:
            bind(self.personaBadge, "请先选择或搜索一个会话")
            self.personaBadge.setToolTip("")
            self.inlinePersonaBox.setEnabled(False)
            self.inlinePersonaHint.setText("选择会话后可设置该会话专属人格")
            self.personaCard.hide()
            return
        self.inlinePersonaBox.setEnabled(True)
        pkey = self.profile_key_of(title)
        prof = settings.profile_of(title, profile_key=pkey)
        rel = str(prof.get("relation") or "").strip()
        bg = str(prof.get("background") or "").strip()
        tone = str(prof.get("my_tone") or "").strip()
        stats = str(prof.get("stats_note") or "").strip()
        persona = personas.get(prof.get("persona"))
        group = self._group_chat(title)
        self.inlinePursuitBox.setEnabled(not group)
        self.inlinePursuitBox.setToolTip("群聊不支持攻略模式" if group else "只影响当前私聊")
        pursuit = 0 if group else max(0, min(len(settings.PURSUIT_LEVELS) - 1, int(prof.get("pursuit_level") or 0)))

        self.personaCardTitle.setText(f"{T('当前会话专属设定')} · {title[:22]}")
        self.inlinePersonaBox.blockSignals(True)
        self.inlinePersonaBox.setCurrentIndex(personas.PERSONAS.index(persona))
        self.inlinePersonaBox.blockSignals(False)
        self._persona_choice_changed(personas.PERSONAS.index(persona))
        rel_idx = settings.RELATION_TYPES.index(rel) if rel in settings.RELATION_TYPES else (
            len(settings.RELATION_TYPES) - 1 if rel else 0
        )
        self.inlineRelationBox.blockSignals(True)
        self.inlineRelationBox.setCurrentIndex(rel_idx)
        self.inlineRelationBox.blockSignals(False)
        self.inlinePursuitBox.blockSignals(True)
        self.inlinePursuitBox.setCurrentIndex(pursuit)
        self.inlinePursuitBox.blockSignals(False)
        self.inlineBackgroundEdit.setPlainText(bg)
        self.inlineToneEdit.setText(tone)
        mems = list(prof.get("memories") or [])
        self.inlineMemoriesEdit.setPlainText("\n".join(mems))
        self.personaStatsLabel.setText(stats)
        self.personaStatsLabel.setVisible(bool(stats))

        pursuit_tag = ("", "轻度攻略", "中度攻略", "攻略拉满")[pursuit]
        if (rel and rel != "默认日常（普通朋友/熟人）") or bg or tone or pursuit > 0:
            head = rel or ("日常群聊" if group else "朋友")
            parts = [persona.label, head]
            if pursuit_tag and not group:
                parts.append(pursuit_tag)
            snip = bg or tone
            if snip and not pursuit_tag:
                parts.append(snip[:16] + "…" if len(snip) > 16 else snip)
            badge = " · ".join(parts)
            self.personaBadge.setText(badge)
        else:
            default_key = "日常群聊互动（非攻略）" if group else "日常朋友/熟人（非攻略）"
            badge = f"{persona.label} · {T(default_key)}"
            self.personaBadge.setText(badge)
        tips = [
            f"会话：{title}",
            f"人格：{persona.label}（{persona.description}）",
            f"关系：{rel or badge}",
            "群聊不支持攻略模式" if group else f"攻略强度：{settings.PURSUIT_LEVELS[pursuit]}",
        ]
        if bg:
            tips.append(f"背景：{bg}")
        if tone:
            tips.append(f"平时口吻：{tone}")
        if stats:
            tips.append(f"记录统计：{stats}")
        self.personaBadge.setToolTip("\n".join(tips))

    def _persona_choice_changed(self, index: int):
        if not 0 <= index < len(personas.PERSONAS):
            return
        persona = personas.PERSONAS[index]
        self.inlinePersonaHint.setText(
            f"{persona.description}  适用：{' / '.join(persona.scenes)}"
        )

    def _toggle_persona_card(self):
        if not self._shown:
            self.set_status("请先选择或搜索一个会话", "warning")
            return
        opening = self.personaCard.isHidden()
        if opening:
            self._refresh_persona_ui()
        self.personaCard.setVisible(opening)

    def _save_inline_persona(self):
        title = self._shown
        if not title:
            return
        pkey = self.profile_key_of(title)
        rel = settings.RELATION_TYPES[max(0, self.inlineRelationBox.currentIndex())]
        bg = self.inlineBackgroundEdit.toPlainText().strip()
        tone = self.inlineToneEdit.text().strip()
        mems = [ln.strip() for ln in self.inlineMemoriesEdit.toPlainText().splitlines() if ln.strip()]
        persona = personas.PERSONAS[max(0, self.inlinePersonaBox.currentIndex())].id
        pursuit = None if self._group_chat(title) else max(0, self.inlinePursuitBox.currentIndex())
        try:
            settings.save_profile(
                title, background=bg, relation=rel, my_tone=tone, memories=mems,
                persona=persona, pursuit_level=pursuit, profile_key=pkey,
            )
        except ValueError as exc:
            self.set_status(str(exc), "warning")
            return
        self._refresh_persona_ui()
        self.personaCard.hide()
        activity.log("人格", f"「{title}」会话人格与关系设定已保存", level="success")
        if self.on_persona_changed:
            self.on_persona_changed(title)
        if not self._busy:
            self.set_status(f"已保存「{title}」的关系设定，下次生成立即生效", "success")

    def _reset_inline_persona(self):
        title = self._shown
        if not title:
            return
        pkey = self.profile_key_of(title)
        settings.clear_profile(title, profile_key=pkey)
        self._refresh_persona_ui()
        activity.log("人格", f"「{title}」已恢复默认日常设定")
        if self.on_persona_changed:
            self.on_persona_changed(title)
        if not self._busy:
            self.set_status(f"已恢复「{title}」为默认日常交流设定", "success")

    def _trigger_auto_persona(self):
        if not self._shown:
            self.set_status("请先选择或搜索一个会话", "warning")
            return
        if self.on_auto_persona:
            self.on_auto_persona(self._shown)

    def set_persona_summarizing(self, running: bool):
        self.autoPersonaBtn.setEnabled(not running and bool(self._shown))
        bind(self.autoPersonaBtn, "概括中…" if running else "AI 读懂关系")

    def apply_persona_summary(self, title: str):
        if title == self._shown:
            self._refresh_persona_ui()
            self.personaCard.show()

    def _toggle_copilot_card(self):
        if not self._shown:
            self.set_status("请先选择或搜索一个会话", "warning")
            return
        opening = self.copilotCard.isHidden()
        self.copilotCard.setVisible(opening)
        if opening:
            self._sync_copilot_ui(self._shown)
            self.copilotInput.setFocus()

    def _sync_copilot_ui(self, title: str):
        entries = self._copilot_logs.get(title or "", [])
        lines = []
        for role, content in entries[-20:]:
            prefix = "我" if role == "user" else "参谋"
            lines.append(f"{prefix}：{content}")
        self.copilotView.setPlainText("\n\n".join(lines))
        bar = self.copilotView.verticalScrollBar()
        bar.setValue(bar.maximum())
        pending = self._pending_memories.get(title or "", "")
        if pending:
            self.memoryHintLabel.setText(f"建议长期记住：{pending}")
            self.memoryBanner.show()
        else:
            self.memoryBanner.hide()

    def _submit_copilot_message(self):
        title = self._shown
        text = self.copilotInput.text().strip()
        if not title:
            self.set_status("请先选择一个会话", "warning")
            return
        if not text:
            return
        if self._busy:
            self.set_status("正在生成中，请稍后再发送", "idle")
            return
        self.copilotInput.clear()
        if self.on_copilot_send:
            self.on_copilot_send(title, text)

    def _clear_copilot_chat(self):
        title = self._shown
        if not title:
            return
        self._copilot_logs.pop(title, None)
        self._pending_memories.pop(title, None)
        self._sync_copilot_ui(title)
        if self.on_copilot_clear:
            self.on_copilot_clear(title)

    def show_copilot_reply(self, title: str, user_text: str, advisor_reply: str, memory_candidate: str = ""):
        entries = self._copilot_logs.setdefault(title, [])
        if user_text:
            entries.append(("user", user_text))
        if advisor_reply:
            entries.append(("assistant", advisor_reply))
        del entries[:-30]
        if memory_candidate:
            self._pending_memories[title] = memory_candidate
        if title == self._shown:
            self.copilotCard.show()
            self._sync_copilot_ui(title)

    def _confirm_pending_memory(self):
        title = self._shown
        mem = self._pending_memories.pop(title or "", "")
        if not title or not mem:
            self.memoryBanner.hide()
            return
        pkey = self.profile_key_of(title)
        added = settings.add_profile_memory(title, mem, profile_key=pkey)
        self.memoryBanner.hide()
        self._refresh_persona_ui()
        if added and self.on_persona_changed:
            self.on_persona_changed(title)
        self.set_status(
            f"已将长期记忆存入「{title}」档案" if added else "该条记忆已在档案中",
            "success" if added else "idle",
        )

    def _dismiss_pending_memory(self):
        if self._shown:
            self._pending_memories.pop(self._shown, None)
        self.memoryBanner.hide()

    def _fill(self, index):
        import time
        if self._busy or getattr(self, "_filling", False) or not self._current or not 0 <= index < len(self.cands):
            return
        candidate = self.cands[index]
        shown = self._shown
        if is_archived_chat(shown):
            if is_archived_group(shown) and settings.reply_target() and self.atCheck.isChecked():
                _, target = self.targets.get(shown, ([], None))
                if target and not candidate.startswith(f"@{target}"):
                    candidate = f"@{target} " + candidate
            has_live = getattr(self, "has_live_window_for", None)
            if not (callable(has_live) and has_live(shown)):
                self.app.clipboard().setText(candidate)
                app_label = "微信" if is_wechat_archived(shown) else "QQ"
                self.set_status(f"已复制回复，请在{app_label}确认联系人后粘贴，发送由你确认。", "success")
                return
        previous = getattr(self, "_last_fill", None)
        if previous and previous[:2] == (shown, candidate) and time.monotonic()-previous[2] < 1.2:
            self.set_status("刚刚已处理这条回复，请检查聊天输入框；未重复填入。", "idle")
            return
        self.app.clipboard().setText(candidate)
        self._filling = True
        visible = self.win.isVisible()
        try:
            self.set_status("正在定位聊天输入区并确认焦点…", "busy")
            # A topmost assistant can otherwise intercept its own target click.
            if visible:
                self.win.hide()
                self.app.processEvents()
            if self._shown != shown or self._busy or not self._current or index >= len(self.cands) or self.cands[index] != candidate:
                raise RuntimeError("当前会话或候选刚刚更新，已停止填入")
            result = self.on_fill(candidate)
            self._last_fill = (shown, candidate, time.monotonic())
        except Exception as error:
            reason = str(error) if isinstance(error, RuntimeError) else "填入过程出现异常"
            self.set_status(reason + "；回复已复制，可确认后 Ctrl+V 粘贴。", "warning")
            self.log(f"[填入失败] {type(error).__name__}: {reason}")
            return
        finally:
            if visible:
                old = self.win.testAttribute(Qt.WA_ShowWithoutActivating)
                self.win.setAttribute(Qt.WA_ShowWithoutActivating, True)
                self.win.show()
                self.win.setAttribute(Qt.WA_ShowWithoutActivating, old)
            self._filling = False
        if getattr(result, "already_present", False):
            self.set_status("输入框末尾已有这条回复，未重复追加。", "success")
        elif getattr(result, "confirmed", False):
            self.set_status("已确认填入输入框，发送仍由你确认。", "success")
        else:
            self.set_status("已向聊天输入区发出粘贴请求，请确认输入框内容后手动发送。", "idle")

    def _copy(self, index):
        if self._busy or not self._current or index >= len(self.cands):
            return
        candidate = self.cands[index]
        shown = self._shown
        if settings.reply_target() and self.atCheck.isChecked():
            _, target = self.targets.get(shown, ([], None))
            if target and not candidate.startswith(f"@{target}"):
                candidate = f"@{target} " + candidate
        self.app.clipboard().setText(candidate)
        self.set_status("回复已复制，请确认联系人后粘贴发送。", "success")

    def _capture_toggled(self, on):
        """用户自己拨的开关：界面先改，再通知父进程去开/停采集。"""
        self._capture_text(on)
        self._refresh_config_pill()
        activity.log("采集", "屏幕采集已暂停" if not on else "屏幕采集已开启",
                     level="warning" if not on else "success")
        if self.on_toggle_capture:
            self.on_toggle_capture(on)

    def set_update(self, latest, url, info=None):
        """main.py 后台线程查到比当前新的版本时调用；有 setup_url 时展示校验下载安装按钮。"""
        self._update_info = dict(info) if isinstance(info, dict) else {"version": latest, "url": url}
        bind(self.updateLabel, lambda v=latest: T("有新版本 v{version}").format(version=v))
        self.updateLink.setUrl(url)
        has_setup = bool(self._update_info.get("setup_url"))
        self.updateInstallBtn.setVisible(has_setup)
        self.updateInstallBtn.setEnabled(True)
        bind(self.updateLink, "查看说明" if has_setup else "去下载")
        self.updateStatusLabel.setText(f"发现新版本 v{latest}（当前 v{VERSION}）")
        self.checkUpdateBtn.setEnabled(True)
        self.updateBar.show()

    def set_update_status(self, text: str, *, busy: bool = False):
        self.updateStatusLabel.setText(text)
        self.checkUpdateBtn.setEnabled(not busy)
        if self.updateInstallBtn.isVisible():
            self.updateInstallBtn.setEnabled(not busy)

    def set_capture(self, on, reason=""):
        """父进程回报的状态：只改界面，不回调（不然和父进程来回打架）。reason 为空用默认说明。"""
        self.captureSwitch.blockSignals(True)
        self.captureSwitch.setChecked(on)
        self.captureSwitch.blockSignals(False)
        self._refresh_config_pill()
        if not is_archived_chat(self._shown):
            self._capture_text(on, reason)

    def _capture_text(self, on, reason=""):
        """开关状态对应的状态行和空态文案。已有的候选不受影响，暂停了照样能填入/复制。"""
        configured = settings.has_key()
        if not self._shown and getattr(self.qqGroup, "configured", False):
            if self._busy or self.cands:
                return
            if configured:
                self.set_status("请先选择一个会话", "idle")
                bind(self.emptyTitle, "先选择一个会话", "setText")
                bind(self.emptyHint, "在上方搜索或下拉选择联系人/群，\n再设置起止日期并拉取；不会预读其他会话正文。", "setText")
                self.setupButton.hide()
            else:
                self.set_status("请先在设置中配置模型", "warning")
                bind(self.emptyTitle, "先设置，再开始", "setText")
                bind(self.emptyHint, "配置模型和关系背景，\n让建议更贴近你们的对话。", "setText")
                self.setupButton.show()
            return
        if not on:
            self.set_status(reason or "采集已暂停，聊天内容不再读取", "warning")
        elif configured:
            self.set_status("等待新消息", "idle")
        else:
            self.set_status("请先在设置中配置模型", "warning")
        if self._busy or self.cands:  # 正在生成或已有候选时，空态卡片本来就看不见
            return
        if not on:
            bind(self.emptyTitle, "采集已暂停", "setText")
            bind(self.emptyHint, "聊天内容暂时不再读取。\n点右上角「配置」打开实时采集开关，即可继续接收新消息。", "setText")
            self.setupButton.setVisible(not configured)
        else:
            self._empty_text()

    def set_busy(self, busy):
        self._busy = busy
        self.progress.setVisible(busy)
        if busy:
            self.invalidate_replies()
            self.progress.start()
            self.set_status("正在根据新消息整理回复…", "busy")
            if not self.cands:
                bind(self.emptyTitle, "正在想一句合适的回复", "setText")
                bind(self.emptyHint, "正在结合上下文生成建议，稍等一下。", "setText")
                self.setupButton.hide()
        else:
            self.progress.stop()
            if not self.cands:
                self._empty_text()
        for card in self.cards:
            card.set_available(self._current and not busy)

    def _empty_text(self):
        """空态卡片的默认文案，配好没配好两套说法。"""
        configured = settings.has_key()
        bind(self.emptyTitle, "等待对方的新消息" if configured else "先设置，再开始")
        bind(self.emptyHint, "保持聊天窗口打开。\n收到新消息后，回复建议会出现在这里。"
                            if configured else "配置模型和关系背景，\n让建议更贴近你们的对话。")
        self.setupButton.setVisible(not configured)

    def invalidate_replies(self):
        self._current = False
        if self.cands:
            bind(self.updated, "上次建议", "setText")
        for card in self.cards:
            card.set_available(False)

    def set_status(self, text, kind="idle"):
        roles = {"idle": "muted", "busy": "accent", "success": "ok",
                 "warning": "warn", "error": "err"}
        markers = {"idle": "●", "busy": "●", "success": "●", "warning": "!", "error": "!"}
        self.status.set_role(roles.get(kind, "muted"))
        bind(self.status, lambda: f"{markers.get(kind, '●')}  {text() if callable(text) else T(text)}")
        if kind == "error" and self._busy:
            self.set_busy(False)
        if kind == "error" and not self.cands:
            bind(self.emptyTitle, "暂时没有可用的回复", "setText")
            bind(self.emptyHint, "请按上方提示处理。收到新的对方消息后会再次尝试。", "setText")
            self.setupButton.setVisible(not settings.has_key())

    def _toggle_history(self):
        self._ocr_history_open = self.feed.isHidden()
        self.feed.setVisible(self._ocr_history_open)
        self._history_title()

    def _history_title(self):
        action = "展开聊天记录" if self.feed.isHidden() else "收起聊天记录"
        count = self.counts.get(self._shown, 0)
        bind(self.historyButton, lambda: T(action) + (f" · {count}" if count else ""))

    @staticmethod
    def _log_text(entry):
        if isinstance(entry, str):  # 诊断信息保持原文
            return entry
        who, name, text, timestamp = entry
        speaker = (name or T("对方")) if who == "her" else T("我")
        return f"{timestamp}  {speaker}\n{text}\n"

    def _refresh_history_text(self):
        bar = self.feed.verticalScrollBar()
        position = bar.value()
        follow = position >= bar.maximum() - 4
        self.feed.setPlainText("\n".join(self._log_text(entry) for entry in self._feed_entries))
        bar.setValue(bar.maximum() if follow else position)

    def log(self, line):
        """采集状态行：只进正在看的那个会话，不按会话存。"""
        bar = self.feed.verticalScrollBar()
        follow = self.feed.isHidden() or bar.value() >= bar.maximum() - 4
        self._feed_entries.append(line)
        del self._feed_entries[:-_LOG_LINES]
        self.feed.appendPlainText(self._log_text(line))
        if follow:
            bar.setValue(bar.maximum())

    def log_message(self, who, text, name="", timestamp=None, chat=None):
        """按会话存一份；只有正在看的那个会往显示区里写。"""
        chat = chat or self._shown
        timestamp = timestamp or datetime.now().strftime("%H:%M")
        self.counts[chat] = self.counts.get(chat, 0) + 1
        lines = self.feeds.setdefault(chat, [])
        lines.append((who, name, text, timestamp))
        del lines[:-_LOG_LINES]
        if who == "her":
            self.hers[chat] = text
        self._add_chat(chat)
        if chat != self._shown:
            return
        self.log(lines[-1])
        if who == "her":
            self._show_latest(text)
        self._history_title()

    def _show_latest(self, text):
        self.latest.setText(text if len(text) <= 120 else text[:120] + "…")
        self.latest.setToolTip(text)
        self.context.show()

    def current_chat(self):
        """界面上正在看的会话（不一定是微信当前开着的那个）。"""
        return self._shown

    def set_chat(self, title):
        """微信切到了哪个会话：开启自动跟随时自动跟过去，关闭时仅登记进下拉框。"""
        if not title or not self._chat_matches_platform(title):
            return
        browsing = self._shown != self._chat
        self._chat = title
        self._add_chat(title)
        if (not self.followCheck.isChecked() and self._shown) or (
            self._shown and self.can_auto_switch is not None and not self.can_auto_switch()
        ):
            self._follow_text()
            return
        if is_archived_chat(self._shown) and not is_archived_chat(title):
            return
        if title != self._shown or browsing:
            self.chatBox.blockSignals(True)
            self.chatBox.setCurrentIndex(self.chatBox.findText(title))
            self.chatBox.blockSignals(False)
            self._switch_to(title)
        self._follow_text()

    def _add_chat(self, title):
        """新会话自动进下拉框；addItem 添第一条时会自己选中，别让它触发切换。"""
        if not title or self.chatBox.findText(title) >= 0:
            return
        if not self._chat_matches_platform(title):
            return
        no_explicit_selection = not self._shown and self.chatBox.currentIndex() < 0
        previous = self.chatBox.blockSignals(True)
        self.chatBox.addItem(title)
        if no_explicit_selection:
            self.chatBox.setCurrentIndex(-1)
        self.chatBox.blockSignals(previous)

    def _on_chat_selected(self, index):
        """用户自己挑了一个会话：自动取消「自动跟随」锁定到该会话。"""
        title = self.chatBox.itemText(index)
        if title and title != self._shown:
            was_following = self.followCheck.isChecked()
            if was_following:
                self.followCheck.blockSignals(True)
                self.followCheck.setChecked(False)
                self.followCheck.blockSignals(False)
            self._switch_to(title)
            if was_following and not self._busy:
                self.set_status(f"已手动锁定「{title}」，勾选右侧“自动跟随”可恢复追踪")

    def _toggle_coach_editor(self):
        opening = not self.coachCard.isVisible()
        self.coachCard.setVisible(opening)
        bind(self.coachToggleBtn, "收起草稿" if opening else "+ 改草稿")
        if opening:
            self.draftEdit.setFocus()

    def _apply_coaching_and_analyze(self):
        self._store_coaching_input()
        self.coachCard.hide()
        bind(self.coachToggleBtn, "+ 改草稿")
        if self.on_quick_analyze:
            self.on_quick_analyze()

    def _refresh_coaching_summary(self):
        goal = self.goalEdit.text().strip()
        draft = self.draftEdit.text().strip()
        parts = []
        if goal:
            parts.append("目的：" + (goal[:14] + "…" if len(goal) > 14 else goal))
        if draft:
            parts.append("含原话草稿")
        text = " · ".join(parts) if parts else "未设置 · 纯 AI 辅助对话"
        self.coachSummary.setText(text)
        self.coachSummary.set_role("accent" if parts else "muted")

    def _store_coaching_input(self, *_args):
        key = self._shown or self._chat or ""
        goal = self.goalEdit.text().strip()
        draft = self.draftEdit.text().strip()
        if key:
            if goal or draft:
                self._coaching_inputs[key] = (goal, draft)
            else:
                self._coaching_inputs.pop(key, None)
        self._refresh_coaching_summary()

    def _clear_coaching_input(self):
        self.goalEdit.clear()
        self.draftEdit.clear()
        key = self._shown or self._chat or ""
        if key:
            self._coaching_inputs.pop(key, None)
        self._refresh_coaching_summary()

    def _sync_coaching_input_ui(self, title: str):
        goal, draft = self._coaching_inputs.get(title or "", ("", ""))
        self.goalEdit.blockSignals(True)
        self.draftEdit.blockSignals(True)
        self.goalEdit.setText(goal)
        self.draftEdit.setText(draft)
        self.goalEdit.blockSignals(False)
        self.draftEdit.blockSignals(False)
        self._refresh_coaching_summary()

    def user_coaching_input(self, title: str | None = None) -> tuple[str, str]:
        target = title if title is not None else (self._shown or self._chat or "")
        if target and target == (self._shown or self._chat or ""):
            return self.goalEdit.text().strip(), self.draftEdit.text().strip()
        return self._coaching_inputs.get(target or "", ("", ""))

    def _switch_to(self, title):
        """换正在看的会话：记录、对方最近说、条数、人设、上次的建议一起换过去。"""
        self._shown = title
        self._sync_coaching_input_ui(title)
        self._sync_copilot_ui(title)
        archived = is_archived_chat(title)
        # Keep captureSwitch accessible even when viewing archived chats so OCR windows (e.g. KakaoTalk) remain discoverable
        self.captureSwitch.setVisible(True)
        self.qqGroup.setVisible(archived)
        if archived:
            self.qqGroup.set_active_chat(title)
        else:
            self.qqGroup.set_active_chat("")
        self.historyButton.setVisible(not archived)
        self.feed.setVisible(not archived and self._ocr_history_open)
        loading = archived and self.qqGroup.is_loading(title)
        has_rows = (not archived) or bool(self.qqGroup.transcript_for(title))
        self.quickButton.setEnabled(has_rows or loading)
        self._feed_entries = list(self.feeds.get(title, []))
        self._refresh_history_text()
        self.feed.verticalScrollBar().setValue(self.feed.verticalScrollBar().maximum())
        her = self.hers.get(title)
        if her:
            self._show_latest(her)
        else:
            self.context.hide()
        self._history_title()
        self._follow_text()
        self._render_targets()
        self._refresh_persona_ui()
        cached_res = self.result_of(title) if self.result_of else None
        chat_busy = bool(self.is_busy_of(title)) if self.is_busy_of else False
        self.show_cached(cached_res)
        if cached_res and cached_res.get("stale"):
            self.invalidate_replies()
        if chat_busy:
            self.set_busy(True)
        elif self._busy:
            self.set_busy(False)
        if self.on_view_changed:
            self.on_view_changed(title)

    def set_targets(self, chat, senders, current):
        """某个会话的发言人名单（最近的在前）和当前回复对象；正看着它才重画。"""
        was_group = self._group_chat(chat)
        self.targets[chat] = (list(senders), current)
        if chat == self._shown:
            self._render_targets()
            if was_group != self._group_chat(chat):
                self._refresh_persona_ui()

    def _render_targets(self):
        senders, current = self.targets.get(self._shown, ([], None))
        visible = bool(senders) and settings.reply_target()
        self.targetRow.setVisible(visible)
        if not visible:
            return
        self.targetBox.blockSignals(True)
        self.targetBox.clear()
        self.targetBox.addItems(senders)
        self.targetBox.setCurrentIndex(senders.index(current) if current in senders else 0)
        self.targetBox.blockSignals(False)

    def _on_target_selected(self, index):
        name = self.targetBox.itemText(index)
        if not name:
            return
        senders, prev = self.targets.get(self._shown, ([], None))
        if name == prev:
            return
        self.targets[self._shown] = (senders, name)
        if self.on_target_change:
            self.on_target_change(self._shown, name)

    def at_prefix_enabled(self):
        return self.atCheck.isChecked()

    def _follow_text(self):
        if is_archived_chat(self._shown):
            bind(self.chatFollow, "本地归档")
        else:
            bind(self.chatFollow, ("跟随" if self._shown == self._chat else "浏览中") if self._chat else "")

    def show_cached(self, result):
        archived = is_archived_chat(self._shown)
        if result:
            self.show(result)
        else:
            self.cands = []
            self._clear_cards()
            self.insight.hide()
            self.referenceNote.hide()
            self.empty.setVisible(not archived)
            bind(self.updated, "", "setText")
            self._empty_text()
        if archived:
            if not result:
                self.set_status("聊天记录实时同步中（零 API 消耗），需要回复时点“立即生成建议”")
        elif self._shown != self._chat and self._shown:
            self.invalidate_replies()
            self.set_status(lambda: T("正在浏览「{name}」，只看不填；切回这个会话才能用。").format(name=self._shown))

    def show(self, result):
        """按推荐顺序展示，按钮始终绑定 candidates 的原始索引。"""
        self.cands = result["candidates"]
        self.set_busy(False)
        self._current = bool(self.cands)
        self._clear_cards()
        best = result.get("best_index", 0)
        if best not in range(len(self.cands)):
            best = 0
        raw_scores = result.get("scores") or []
        scores = [raw_scores[i] if i < len(raw_scores) else None for i in range(len(self.cands))]
        if not any(scores):
            scores = [None] * len(self.cands)
        order = sorted(range(len(self.cands)), key=lambda i: (i != best, -(scores[i] or 0), i))
        for position, index in enumerate(order):
            card = _ReplyCard(self, index, recommended=index == best, number=position, score=scores[index])
            self.replyBox.addWidget(card)
            self.cards.append(card)
        reply_to = result.get("reply_to")
        is_group = bool(result.get("is_group") or is_archived_group(self._shown))
        bind(self.insightTitle, lambda: T("对话参考 · 回复给 {name}").format(name=reply_to)
             if reply_to else T("对话参考"))
        answers = result.get("answers") or {}
        reading = result.get("goutou") or {}
        coaching = result.get("coaching") or {}
        coaching_lines = []
        if coaching.get("goal"):
            coaching_lines.append("本轮目的 · " + str(coaching["goal"]))
        if coaching.get("rewrite_tip"):
            coaching_lines.append("话术改进 · " + str(coaching["rewrite_tip"]))
        if coaching.get("dialogue_guide"):
            coaching_lines.append("对话引导 · " + str(coaching["dialogue_guide"]))
        coaching_suffix = ("\n" + "\n".join(coaching_lines)) if coaching_lines else ""
        if reading:
            action_line = reading.get("action") or _choice(answers, "best_action")
            intent_prefix = "当前语境 · " if is_group else "当前意思 · "
            intent_body = intent_prefix + (reading.get("intent") or _choice(answers, "true_intent"))
            facts = reading.get("facts") or []
            if facts:
                intent_body += "\n要点 · " + "；".join(facts[:3])
            intent_body += coaching_suffix
            bind(self.summary, lambda line=action_line: line)
            bind(self.intent, lambda body=intent_body: body)
            conf = (result.get("strategy_decision") or {}).get("confidence")
            has_conf = isinstance(conf, (int, float))
            bind(self.tension, lambda c=conf: f"把握 {c:.0%}" if isinstance(c, (int, float)) else "")
            self.tension.setVisible(has_conf)
        else:
            bind(self.summary, lambda: T("建议：") + _choice(answers, "best_action"))
            bind(self.intent, lambda suffix=coaching_suffix: T("可能意图 · ") + _choice(answers, "true_intent") +
                                     "\n" + T("可能需要 · ") + _choice(answers, "she_needs") + suffix)
            score = (answers.get("danger_level") or {}).get("score")
            valid_score = isinstance(score, (int, float)) and isfinite(score) and 0 <= score <= 9
            bind(self.tension, lambda: f"{T('紧张度')} {score:.0f}/9" if valid_score else "")
            role = "err" if (valid_score and score >= 6) else ("warn" if (valid_score and score >= 3) else "muted")
            self.tension.set_role(role)
            self.tension.setVisible(valid_score)
        self.empty.setVisible(not self.cands and not is_archived_chat(self._shown))
        self.insight.setVisible(bool(self.cands) or bool(reading) or bool(coaching_lines))
        self.referenceNote.setVisible(bool(self.cands) and not self._compact)
        updated_at = datetime.now().strftime("%H:%M")
        bind(self.updated, lambda: updated_at + " " + T("更新"))
        if self.cands:
            self.set_status("建议已更新，选一句适合你的回复", "success")
        else:
            self.set_status("未生成可用回复，请等待下一条新消息。", "warning" if reading else "error")

    def _clear_cards(self):
        for card in self.cards:
            self.replyBox.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []

    def after(self, ms, fn):
        QTimer.singleShot(ms, fn)

    def run(self):
        self.app.exec()
