# -*- coding: utf-8 -*-
"""浅色置顶回复助手：回复建议和独立设置页。发送始终由用户确认。"""
import os
import threading
import html as html_lib
from datetime import datetime
from math import isfinite
from types import SimpleNamespace

from PySide6.QtCore import QDate, QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QListWidgetItem, QPushButton, QSizeGrip, QSizePolicy,
    QProgressBar, QSpinBox, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CardWidget, CheckBox, ComboBox, EditableComboBox, FluentIcon as FIF,
    HyperlinkButton, IndeterminateProgressBar, LineEdit, ListWidget, PasswordLineEdit, PlainTextEdit,
    ScrollArea, SearchLineEdit, SwitchButton,
    TransparentToolButton, setCustomStyleSheet, setFont,
)

from app import activity, i18n, provider_state, settings, ui_theme as ui
from app.chatapps import ARCHIVED_GROUP_CHAT, is_archived_chat, is_archived_group, is_wechat_archived
from app.qq_group import QQGroupPane
from app.version import VERSION
from core import llm, personas, providers
from core.questions import CHOICE_LABELS
from app.i18n import LANGUAGES, T, bind

_LOG_LINES = 500
_MUTED = ui.MUTED
_GREEN = ui.RED
_RELATIONSHIPS = [
    ("恋人", "romantic partners"), ("朋友", "friends"), ("同事", "colleagues"),
    ("家人", "family"), ("自定义", None),
]


def _choice(answers, name):
    return T(CHOICE_LABELS[name].get((answers.get(name) or {}).get("choice"), "暂未判断"))


class _FitCombo(ComboBox):
    """长名字不撑开窄布局。按钮上按当前宽度省略；条目仍是全文，findText 靠它。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def setText(self, text):
        self._full = text or ""
        QPushButton.setText(self, self._elide(self._full))
        if self._full and self.text() != self._full:
            self.setToolTip(self._full)

    def setPlaceholderText(self, text):
        index = self.currentIndex()
        super().setPlaceholderText(text)
        # Fluent ComboBox 会连第 0 项一起覆盖；重译占位文案时保留当前会话。
        if index >= 0:
            self.setCurrentIndex(index)
            self.setText(self.itemText(index))

    def minimumSizeHint(self):
        hint = QPushButton.minimumSizeHint(self)
        return QSize(48, hint.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        shown = self._elide(self._full)
        if shown != self.text():
            QPushButton.setText(self, shown)
        if self._full and shown != self._full:
            self.setToolTip(self._full)

    def _elide(self, text):
        # 右侧箭头大约 28px。还没排上版时先按一个窄宽度省略，避免最小宽度被整句名字撑开。
        avail = self.width() - 36 if self.width() > 64 else 120
        return self.fontMetrics().elidedText(text, Qt.ElideRight, max(24, avail))


def _label(text="", size=14, color=None, bold=False, parent=None):
    label = BodyLabel(text, parent)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    setFont(label, size, QFont.DemiBold if bold else QFont.Normal)
    if color:
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(label, qss, qss)
    return label


def _tlabel(source, *args, **kwargs):
    return bind(_label("", *args, **kwargs), source)


def _tool(icon, title, callback, parent=None):
    button = ui.make_icon_button(icon, parent)
    button.setFixedSize(32, 32)
    bind(button, title, "setToolTip")
    bind(button, title, "setAccessibleName")
    button.clicked.connect(callback)
    return button


class _Surface(CardWidget):
    """黑红 Neon 面板：暗色表面 + 细红/细灰轮廓。"""

    def __init__(self, parent=None, accent=False):
        self.accent = accent
        super().__init__(parent)
        self.setBorderRadius(12)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def _normalBackgroundColor(self):
        return QColor(ui.SURFACE_ACCENT if self.accent else ui.SURFACE)

    def _hoverBackgroundColor(self):
        return self._normalBackgroundColor()

    def _pressedBackgroundColor(self):
        return self._normalBackgroundColor()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor(ui.RED if self.accent else ui.LINE)
        color.setAlpha(210 if self.accent else 170)
        painter.setPen(QPen(color, 1))
        radius = int(self.borderRadius)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), radius, radius)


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
    """标题栏下方的实时步骤条：一条可见的“程序现在在做什么”。"""

    def __init__(self, on_open, parent=None):
        super().__init__(parent)
        self._full = ""
        self.setProperty("pfVariant", "ghost")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(0)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setIcon(FIF.HISTORY.icon())
        self.setIconSize(QSize(14, 14))
        self.setAccessibleName("运行过程 · 当前步骤")
        self.clicked.connect(on_open)
        self.set_entry(None)

    def minimumSizeHint(self):
        return QSize(72, 30)

    def set_entry(self, entry: dict | None):
        if entry is None:
            self._full = "运行过程 · 等待程序执行步骤"
            color = _MUTED
            tip = "点击查看程序运行过程"
        else:
            clock = str(entry.get("clock", ""))
            stage = str(entry.get("stage", ""))
            text = str(entry.get("text", ""))
            self._full = f"{clock} · {stage} · {text}"
            color = {"busy": ui.RED_SOFT, "success": ui.OK, "warning": ui.WARN,
                     "error": ui.ERR}.get(entry.get("level"), ui.TEXT_SOFT)
            tip = f"{self._full}\n点击查看完整运行过程"
        self.setToolTip(tip)
        self.setAccessibleDescription(tip)
        self.setStyleSheet(
            f"QPushButton {{ background: {ui.SURFACE}; border: none; "
            f"border-top: 1px solid {ui.LINE}; border-bottom: 1px solid {ui.LINE}; "
            f"color: {color}; text-align: left; padding: 0 14px; font-size: 12px; }}"
            f"QPushButton:hover {{ background: {ui.SURFACE_RAISED}; }}"
            f"QPushButton:pressed {{ background: {ui.SURFACE_ACCENT}; }}"
            f"QPushButton:focus {{ border: 1px solid {ui.RED}; }}"
        )
        self._refresh_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_text()

    def _refresh_text(self):
        width = max(40, self.width() - 52)
        self.setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, width))


class _MainWindow(QWidget):
    """窗口大小变了就叫 Overlay 重新排布；断点没跨过时 _relayout 自己不做事，这里不用防抖。"""
    def __init__(self, relayout):
        super().__init__()
        self._relayout = relayout

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout(event.size().width(), event.size().height())


class _ReplyCard(_Surface):
    def __init__(self, owner, index, recommended=False, number=1, score=None):
        super().__init__(accent=recommended)
        box = QVBoxLayout(self)
        self.box = box
        box.setSpacing(10)
        top = QHBoxLayout()
        title = lambda: T("推荐回复") if recommended else f"{T('备选')} {number}"
        top.addWidget(_tlabel(lambda: title() + (f" · {round(score * 100)}%" if score is not None else ""),
                             12, _GREEN if recommended else _MUTED, True))
        self.copyButton = _tool(FIF.COPY, "复制这条回复", lambda: owner._copy(index), self)
        self.copyButton.setFixedSize(24, 24)
        top.addWidget(self.copyButton)
        box.addLayout(top)
        self.text = _label(owner.cands[index], 15)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.text)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.fillButton = bind(ui.make_button("primary" if recommended else "secondary", "", self),
                               lambda: T("复制") if is_archived_chat(owner._shown) else T("填入"))
        bind(self.fillButton, lambda: (T("复制") if is_archived_chat(owner._shown) else T("填入")) + " " + title(), "setAccessibleName")
        self.fillButton.clicked.connect(lambda: owner._fill(index))
        bottom.addWidget(self.fillButton)
        box.addLayout(bottom)
        self.set_compact(owner._compact)

    def set_available(self, enabled):
        self.fillButton.setEnabled(enabled)
        self.copyButton.setEnabled(enabled)

    def set_compact(self, compact):
        self.box.setContentsMargins(12, 8, 12, 8) if compact else self.box.setContentsMargins(16, 12, 16, 12)
        self.fillButton.setMinimumWidth(80 if compact else 100)


class Overlay:
    def __init__(self, on_fill, on_toggle_capture=None, on_target_change=None, result_of=None,
                 on_toggle_debug=None, on_language_changed=None, on_quick_analyze=None,
                 on_archive_synced=None, on_archive_load_failed=None, on_archive_fetch_done=None,
                 on_view_changed=None, is_busy_of=None, can_auto_switch=None, on_follow_toggled=None,
                 on_auto_persona=None, on_persona_changed=None,
                 on_copilot_send=None, on_context_changed=None,
                 archive_config=None, moect_root=None):
        """result_of(会话名) → 那个会话上次的结果或 None；切着看别的会话时用它把旧结果放回来。
        on_target_change(会话名, 人名) → 用户在群里挑了回复对象。
        on_toggle_debug(开不开) → 开关调试视图那个独立窗口。"""
        self.app = QApplication.instance() or QApplication([])
        ui.apply_theme(self.app)
        self.sound = ui.ClickSound(self.app)
        self.on_fill = on_fill
        self.on_toggle_capture = on_toggle_capture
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
        self.on_context_changed = on_context_changed
        self._copilot_logs = {}
        self._pending_memories = {}
        self.result_of = result_of
        self._onboarding_dialog = None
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
        self.win = _MainWindow(self._relayout)
        self.win.setObjectName("assistantWindow")
        self.win.setWindowTitle("ai_help_chat")
        self.win.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.win.setMinimumWidth(320)
        self.win.setMaximumWidth(640)
        outer = QVBoxLayout(self.win)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        header = _TitleBar(self.win)
        title = QHBoxLayout(header)
        title.setContentsMargins(18, 12, 10, 10)
        title.setSpacing(8)
        name = _label("AI", 20, ui.TEXT, True)
        name.setFixedWidth(40)
        name.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(name)
        self.subtitle = _label("本地回复助手", 12, _MUTED)
        self.subtitle.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(self.subtitle, 1)
        self.captureSwitch = SwitchButton(header)
        bind(self.captureSwitch, "采集中", "setOnText")
        bind(self.captureSwitch, "已暂停", "setOffText")
        bind(self.captureSwitch, "开启或暂停采集", "setToolTip")
        bind(self.captureSwitch, "开启或暂停采集", "setAccessibleName")
        self.captureSwitch.setChecked(True)
        self.captureSwitch.checkedChanged.connect(self._capture_toggled)
        title.addWidget(self.captureSwitch)
        self.muteButton = ui.make_icon_button(FIF.SPEAKERS, header)
        bind(self.muteButton, "界面音效：开/关", "setToolTip")
        bind(self.muteButton, "界面音效开关", "setAccessibleName")
        self.muteButton.clicked.connect(self._toggle_sound)
        title.addWidget(self.muteButton)
        self.guideButton = _tool(FIF.HELP, "操作指引", self.open_onboarding, header)
        title.addWidget(self.guideButton)
        self.activityButton = _tool(FIF.HISTORY, "运行过程", self.open_activity, header)
        title.addWidget(self.activityButton)
        self.settingsButton = _tool(FIF.SETTING, "设置", self.open_settings, header)
        title.addWidget(self.settingsButton)
        title.addWidget(_tool(FIF.REMOVE, "最小化", self.win.showMinimized, header))
        title.addWidget(_tool(FIF.CLOSE, "关闭助手", self.win.close, header))
        outer.addWidget(header)
        self.updateBar = QWidget(self.win)
        update_row = QHBoxLayout(self.updateBar)
        update_row.setContentsMargins(18, 4, 8, 4)
        update_row.setSpacing(8)
        self.updateLabel = _label("", 12, _GREEN, True)
        update_row.addWidget(self.updateLabel, 1)
        self.updateInstallBtn = bind(ui.make_button("primary"), "下载安装")
        self.updateInstallBtn.setFixedHeight(24)
        self.updateInstallBtn.clicked.connect(lambda: self._update_info and self.on_install_update and self.on_install_update(self._update_info))
        self.updateInstallBtn.hide()
        update_row.addWidget(self.updateInstallBtn)
        self.updateLink = bind(HyperlinkButton("", "", self.updateBar), "去下载")
        self.updateLink.setFixedHeight(24)
        update_row.addWidget(self.updateLink)
        closeUpdate = TransparentToolButton(FIF.CLOSE, self.updateBar)
        closeUpdate.setFixedSize(20, 20)
        bind(closeUpdate, "关闭更新提示", "setToolTip")
        bind(closeUpdate, "关闭更新提示", "setAccessibleName")
        closeUpdate.clicked.connect(lambda: self.updateBar.hide())
        update_row.addWidget(closeUpdate)
        self.updateBar.setFixedHeight(32)
        self.updateBar.hide()
        outer.addWidget(self.updateBar)
        self.activityStrip = _ActivityStrip(self.open_activity, self.win)
        outer.addWidget(self.activityStrip)
        self.pages = QStackedWidget(self.win)
        outer.addWidget(self.pages, 1)
        self.transition = ui.PixelTransition(self.win)
        self._build_home()
        self._build_settings()
        self._build_activity()
        activity.bus().entry_added.connect(self._on_activity_entry)
        activity.bus().cleared.connect(self._on_activity_cleared)
        footer = QHBoxLayout()
        footer.setContentsMargins(20, 9, 8, 8)
        footer.addWidget(_tlabel(lambda: f"{T('仅填入输入框 · 发送由你确认')} · v{VERSION}", 11, _MUTED), 1)
        grip = QSizeGrip(self.win)
        grip.setFixedSize(16, 16)
        footer.addWidget(grip, 0, Qt.AlignBottom)
        outer.addLayout(footer)
        screen = self.app.primaryScreen().availableGeometry()
        self.win.setMinimumHeight(min(360, screen.height() - 32))
        self.win.resize(min(440, screen.width() - 32), min(820, screen.height() - 48))
        self.win.move(screen.right() - self.win.width() - 20, screen.top() + 24)
        self._relayout(self.win.width(), self.win.height())  # resizeEvent 补不到构造时这一次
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
        self.subtitle.setVisible(w >= 500)
        self.feed.setFixedHeight(max(100, min(240, int(h * 0.25))))
        if getattr(self, "transition", None) is not None:
            self.transition.setGeometry(self.win.rect())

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
        self.muteButton.setIcon((FIF.MUTE if self.sound.muted else FIF.SPEAKERS).icon())
        self.muteButton.setToolTip(T("界面音效：关" if self.sound.muted else "界面音效：开"))

    def _apply_compact(self, compact):
        """紧凑/常规两套间距和可见性；断点没变时不会被调用。"""
        self.subtitle.setVisible(not compact)
        bind(self.captureSwitch, lambda: "" if self._compact else T("采集中"), "setOnText")
        bind(self.captureSwitch, lambda: "" if self._compact else T("已暂停"), "setOffText")
        if getattr(self, "activityCopyIcon", None) is not None:
            self.activityCopyBtn.setVisible(not compact)
            self.activityClearBtn.setVisible(not compact)
            self.activityCopyIcon.setVisible(compact)
            self.activityClearIcon.setVisible(compact)
        for label in self._hintLabels:
            label.setVisible(not compact)
        self.referenceNote.setVisible(bool(self.cands) and not compact)
        self._sync_model_fields()
        margins = (12, 8, 12, 12) if compact else (20, 8, 20, 12)
        for layout in self._pageLayouts:
            layout.setContentsMargins(*margins)
        for card in self.cards:
            card.set_compact(compact)

    def _build_home(self):
        self.home, body = self._scroll_page()
        heading = QHBoxLayout()
        heading.addWidget(_tlabel("回复建议", 23, ui.TEXT, True), 1)
        self.updated = _label("", 11, _MUTED)
        self.updated.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        heading.addWidget(self.updated)
        body.addLayout(heading)
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.platformFilter = ComboBox()
        self.platformFilter.addItems(["全部", "QQ", "微信"])
        bind(self.platformFilter, "会话来源", "setAccessibleName")
        self.platformFilter.setToolTip("只搜索所选来源的缓存会话列表；切换后重新搜索，不会读取消息正文")
        self.platformFilter.currentIndexChanged.connect(self._platform_filter_changed)
        search_row.addWidget(self.platformFilter)
        self.catalogProgressBar = QProgressBar()
        self.catalogProgressBar.setRange(0, 0)
        self.catalogProgressBar.setFixedHeight(4)
        self.catalogProgressBar.setTextVisible(False)
        self.catalogProgressBar.hide()
        body.addWidget(self.catalogProgressBar)
        self.searchEdit = SearchLineEdit()
        self.searchEdit.setClearButtonEnabled(True)
        bind(self.searchEdit, "搜索缓存会话（备注 / 昵称 / 群名 / 拼音 / 群号）", "setPlaceholderText")
        bind(self.searchEdit, "搜索缓存会话", "setAccessibleName")
        self.searchEdit.setToolTip("输入备注、昵称、群名、拼音首字母、QQ号或「微信 关键词」直接检索全部后端会话；回车切换，Ctrl+回车直接生成建议")
        self.searchEdit.textChanged.connect(self._update_search_results)
        self.searchEdit.searchSignal.connect(self._update_search_results)
        self.searchEdit.clearSignal.connect(self._close_search_results)
        search_row.addWidget(self.searchEdit, 1)
        self.refreshCatalogBtn = _tool(FIF.SYNC, "刷新微信与 QQ 会话缓存列表", self._refresh_catalog, self.home)
        search_row.addWidget(self.refreshCatalogBtn)
        body.addLayout(search_row)

        self.searchCard = _Surface()
        search_card_box = QVBoxLayout(self.searchCard)
        search_card_box.setContentsMargins(10, 8, 10, 8)
        search_card_box.setSpacing(6)
        search_top = QHBoxLayout()
        search_top.setSpacing(6)
        self.searchHint = _tlabel("匹配会话（点击或回车切换 · Ctrl+回车直接分析）", 11, _MUTED)
        search_top.addWidget(self.searchHint, 1)
        self.searchAnalyzeBtn = bind(ui.make_button("primary"), "选定并分析")
        self.searchAnalyzeBtn.setFixedHeight(26)
        self.searchAnalyzeBtn.clicked.connect(lambda: self._activate_selected_search_item(analyze_now=True))
        search_top.addWidget(self.searchAnalyzeBtn)
        close_search = _tool(FIF.CLOSE, "收起搜索结果", self._close_search_results, self.searchCard)
        close_search.setFixedSize(24, 24)
        search_top.addWidget(close_search)
        search_card_box.addLayout(search_top)
        self.searchList = ListWidget(self.searchCard)
        bind(self.searchList, "搜索缓存会话", "setAccessibleName")
        self.searchList.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.searchList.itemClicked.connect(lambda item: self._on_search_item_activated(item, analyze_now=False))
        search_card_box.addWidget(self.searchList)
        self.searchCard.hide()
        body.addWidget(self.searchCard)
        self._searchFilter = _SearchKeyFilter(self, self.win)
        self.searchEdit.installEventFilter(self._searchFilter)
        self.searchList.installEventFilter(self._searchFilter)

        chat_row = QHBoxLayout()
        chat_row.setSpacing(8)
        prefix = _tlabel("当前会话", 12, _MUTED)
        prefix.setFixedWidth(56)
        chat_row.addWidget(prefix)
        self.chatBox = _FitCombo()
        bind(self.chatBox, "尚未识别到会话", "setPlaceholderText")
        bind(self.chatBox, "当前会话", "setAccessibleName")
        bind(self.chatBox, "选择会话；手动切换后自动取消“自动跟随”锁定查看，重勾即可恢复追踪", "setToolTip")
        self.chatBox.currentIndexChanged.connect(self._on_chat_selected)
        chat_row.addWidget(self.chatBox, 1)
        self.followCheck = bind(CheckBox(""), "自动跟随")
        self.followCheck.setChecked(False)
        self.followCheck.setToolTip("开启：自动切到刚收到新消息的会话或当前前台窗口；关闭：固定停留在你手选的会话")
        self.followCheck.stateChanged.connect(self._on_follow_changed)
        chat_row.addWidget(self.followCheck)
        self.chatFollow = _label("", 11, _MUTED)
        self.chatFollow.hide()
        body.addLayout(chat_row)
        self.targetRow = QWidget()  # 只有开了「群聊指定回复对象」且这个会话是群聊才露出来
        target_row = QHBoxLayout(self.targetRow)
        target_row.setContentsMargins(0, 0, 0, 0)
        target_row.setSpacing(8)
        target_prefix = _tlabel("回复对象", 12, _MUTED)
        target_prefix.setFixedWidth(56)
        target_row.addWidget(target_prefix)
        self.targetBox = _FitCombo()
        bind(self.targetBox, "回复对象", "setAccessibleName")
        bind(self.targetBox, "三条候选都按这个人来写；不选就跟着最近说话的那位", "setToolTip")
        self.targetBox.currentIndexChanged.connect(self._on_target_selected)
        target_row.addWidget(self.targetBox, 1)
        self.atCheck = bind(CheckBox(""), "填入时带 @")
        self.atCheck.setChecked(True)
        bind(self.atCheck, "填入时在开头加「@名字 」。只是普通文字，不会变成真正的 @", "setToolTip")
        target_row.addWidget(self.atCheck)
        self.targetRow.hide()
        body.addWidget(self.targetRow)

        persona_row = QHBoxLayout()
        persona_row.setSpacing(6)
        persona_prefix = _tlabel("对象设定", 12, _MUTED)
        persona_prefix.setFixedWidth(56)
        persona_row.addWidget(persona_prefix)
        self.personaBadge = _tlabel("日常交流（非攻略）", 12, ui.TEXT)
        persona_row.addWidget(self.personaBadge, 1)
        self.autoPersonaBtn = bind(ui.make_button("secondary"), "AI 概括关系")
        self.autoPersonaBtn.setFixedHeight(28)
        self.autoPersonaBtn.setToolTip(
            "调取本地数据库早/中/近期最多 80 条记录与统计（受“发送前脱敏”开关保护），自动分析并保存真实关系与平时口吻"
        )
        self.autoPersonaBtn.clicked.connect(self._trigger_auto_persona)
        persona_row.addWidget(self.autoPersonaBtn)
        self.togglePersonaBtn = bind(ui.make_button("ghost"), "编辑设定")
        self.togglePersonaBtn.setFixedHeight(28)
        self.togglePersonaBtn.clicked.connect(self._toggle_persona_card)
        persona_row.addWidget(self.togglePersonaBtn)
        body.addLayout(persona_row)

        self.personaCard = _Surface()
        pbox = QVBoxLayout(self.personaCard)
        pbox.setContentsMargins(12, 10, 12, 10)
        pbox.setSpacing(8)
        ptop = QHBoxLayout()
        self.personaCardTitle = _tlabel("当前会话专属设定", 13, ui.TEXT, True)
        ptop.addWidget(self.personaCardTitle, 1)
        close_persona = _tool(FIF.CLOSE, "收起人设面板", lambda: self.personaCard.hide(), self.personaCard)
        close_persona.setFixedSize(24, 24)
        ptop.addWidget(close_persona)
        pbox.addLayout(ptop)
        self.personaStatsLabel = _label("", 11, _MUTED)
        self.personaStatsLabel.hide()
        pbox.addWidget(self.personaStatsLabel)

        persona_pick = QHBoxLayout()
        persona_pick.setSpacing(8)
        persona_lbl = _tlabel("对话人格", 12, _MUTED)
        persona_lbl.setFixedWidth(56)
        persona_pick.addWidget(persona_lbl)
        self.inlinePersonaBox = ComboBox()
        self.inlinePersonaBox.setMinimumWidth(0)
        self.inlinePersonaBox.addItems([p.label for p in personas.PERSONAS])
        self.inlinePersonaBox.currentIndexChanged.connect(self._persona_choice_changed)
        persona_pick.addWidget(self.inlinePersonaBox, 1)
        pbox.addLayout(persona_pick)
        self.inlinePersonaHint = _label("", 11, _MUTED)
        pbox.addWidget(self.inlinePersonaHint)

        rel_row = QHBoxLayout()
        rel_row.setSpacing(8)
        rel_lbl = _tlabel("双方关系", 12, _MUTED)
        rel_lbl.setFixedWidth(56)
        rel_row.addWidget(rel_lbl)
        self.inlineRelationBox = ComboBox()
        self.inlineRelationBox.setMinimumWidth(0)
        self.inlineRelationBox.addItems(list(settings.RELATION_TYPES))
        rel_row.addWidget(self.inlineRelationBox, 1)
        pbox.addLayout(rel_row)
        self.inlineBackgroundEdit = PlainTextEdit()
        self.inlineBackgroundEdit.setPlaceholderText(
            "填写对方身份、熟悉程度或常聊话题（如：同门师兄，主要聊实验和代码；也可点“AI 概括关系”自动生成后微调）"
        )
        self.inlineBackgroundEdit.setFixedHeight(68)
        pbox.addWidget(self.inlineBackgroundEdit)
        self.inlineToneEdit = LineEdit()
        self.inlineToneEdit.setPlaceholderText("我对 TA 平时的口吻（可选，如：不加标点随意互怼 / 称呼老师礼貌简明）")
        pbox.addWidget(self.inlineToneEdit)
        self.inlineMemoriesEdit = PlainTextEdit()
        self.inlineMemoriesEdit.setPlaceholderText(
            "长期补充记忆（可选，每行一条；在下方“参谋对话”里点“存入记忆”也会自动写入这里）"
        )
        self.inlineMemoriesEdit.setFixedHeight(58)
        pbox.addWidget(self.inlineMemoriesEdit)
        pbtns = QHBoxLayout()
        pbtns.setSpacing(8)
        self.savePersonaBtn = bind(ui.make_button("primary"), "保存设定")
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

        coach_bar = QHBoxLayout()
        coach_bar.setSpacing(6)
        coach_bar.addWidget(_tlabel("目的引导", 11, _MUTED))
        self.coachSummary = _label("未设置 · 纯 AI 辅助对话", 12, ui.TEXT_SOFT)
        coach_bar.addWidget(self.coachSummary, 1)
        self.coachToggleBtn = bind(ui.make_button("ghost"), "设置目的/改写")
        self.coachToggleBtn.setFixedHeight(26)
        self.coachToggleBtn.clicked.connect(self._toggle_coach_editor)
        coach_bar.addWidget(self.coachToggleBtn)
        body.addLayout(coach_bar)

        self.coachCard = _Surface()
        cbox = QVBoxLayout(self.coachCard)
        cbox.setContentsMargins(12, 10, 12, 10)
        cbox.setSpacing(6)
        goal_row = QHBoxLayout()
        goal_row.setSpacing(6)
        goal_row.addWidget(_tlabel("目的", 11, _MUTED))
        self.goalEdit = LineEdit()
        self.goalEdit.setMaxLength(300)
        self.goalEdit.setPlaceholderText("本轮想达成的意图（如：委婉拒绝加班 / 约周末吃饭）")
        self.goalEdit.textChanged.connect(self._store_coaching_input)
        self.goalEdit.returnPressed.connect(self._apply_coaching_and_analyze)
        goal_row.addWidget(self.goalEdit, 1)
        cbox.addLayout(goal_row)
        draft_row = QHBoxLayout()
        draft_row.setSpacing(6)
        draft_row.addWidget(_tlabel("草稿", 11, _MUTED))
        self.draftEdit = LineEdit()
        self.draftEdit.setMaxLength(400)
        self.draftEdit.setPlaceholderText("想发的话术原稿（可选，帮你润色改写并给引导）")
        self.draftEdit.textChanged.connect(self._store_coaching_input)
        self.draftEdit.returnPressed.connect(self._apply_coaching_and_analyze)
        draft_row.addWidget(self.draftEdit, 1)
        cbox.addLayout(draft_row)
        cbtns = QHBoxLayout()
        cbtns.setSpacing(8)
        self.applyCoachBtn = bind(ui.make_button("primary"), "按此目的生成")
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

        self.status = _label("", 12, _MUTED)
        body.addWidget(self.status)
        analyze_row = QHBoxLayout()
        analyze_row.setSpacing(6)
        self.inlineContextBox = EditableComboBox()
        self.inlineContextBox.addItems([f"上下文 {v} 条" for v in settings.CONTEXT_PRESETS])
        self.inlineContextBox.setText(f"上下文 {settings.context()} 条")
        self.inlineContextBox.setFixedWidth(124)
        self.inlineContextBox.setFixedHeight(32)
        self.inlineContextBox.setAccessibleName("当前会话上下文消息条数")
        self.inlineContextBox.setToolTip("选择或直接输入 3～500 条消息上限，回车立即生效")
        self.inlineContextBox.currentIndexChanged.connect(lambda _: self._apply_inline_context())
        self.inlineContextBox.returnPressed.connect(self._apply_inline_context)
        analyze_row.addWidget(self.inlineContextBox)
        self.copilotToggleBtn = bind(ui.make_button("secondary"), "参谋对话")
        self.copilotToggleBtn.setToolTip("展开参谋对话框：用自然语言补充线下背景、询问历史分析或微调候选回复")
        self.copilotToggleBtn.clicked.connect(self._toggle_copilot_card)
        analyze_row.addWidget(self.copilotToggleBtn)
        analyze_row.addStretch(1)
        self.quickButton = bind(ui.make_button("primary"), "立即生成建议")
        bind(self.quickButton, "直接用当前会话最新上下文极速生成 3 条候选回复", "setToolTip")
        self.quickButton.clicked.connect(lambda: self.on_quick_analyze and self.on_quick_analyze())
        analyze_row.addWidget(self.quickButton)
        body.addLayout(analyze_row)

        self.copilotCard = _Surface()
        cbox = QVBoxLayout(self.copilotCard)
        cbox.setContentsMargins(12, 10, 12, 10)
        cbox.setSpacing(7)
        ctop = QHBoxLayout()
        self.copilotTitle = _tlabel("参谋对话 · 补充背景与调优", 13, ui.TEXT, True)
        ctop.addWidget(self.copilotTitle, 1)
        self.clearCopilotBtn = bind(ui.make_button("ghost"), "清空对话")
        self.clearCopilotBtn.setFixedHeight(24)
        self.clearCopilotBtn.clicked.connect(self._clear_copilot_chat)
        ctop.addWidget(self.clearCopilotBtn)
        close_copilot = _tool(FIF.CLOSE, "收起参谋对话", lambda: self.copilotCard.hide(), self.copilotCard)
        close_copilot.setFixedSize(24, 24)
        ctop.addWidget(close_copilot)
        cbox.addLayout(ctop)
        self.copilotView = PlainTextEdit()
        self.copilotView.setReadOnly(True)
        self.copilotView.setFixedHeight(120)
        self.copilotView.setPlaceholderText(
            "通过对话告诉军师额外背景、潜台词或改写要求（例如：“其实昨天线下已经把初稿给他了，帮我顺着问下进度”）。\n"
            "军师会直接回复你的分析，并同步重出下方 3 条候选回复；长期有效的背景还可一键存入该联系人档案。"
        )
        self.recallCheck = CheckBox("索引本会话，起草时引用相关历史")
        self.recallCheck.setToolTip(
            "在本机保存当前会话的消息索引。生成回复时，模型可收到同一会话中当前日期范围以外的相关片段。"
            "关闭后停止自动索引和引用，已有索引保留。"
        )
        self.recallCheck.clicked.connect(self._set_history_recall)
        cbox.addWidget(self.recallCheck)
        cbox.addWidget(self.copilotView)
        self.memoryBanner = QWidget()
        mrow = QHBoxLayout(self.memoryBanner)
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(6)
        self.memoryBannerLabel = _label("", 11, ui.OK)
        mrow.addWidget(self.memoryBannerLabel, 1)
        self.acceptMemoryBtn = bind(ui.make_button("secondary"), "存入长期记忆")
        self.acceptMemoryBtn.setFixedHeight(26)
        self.acceptMemoryBtn.clicked.connect(self._accept_pending_memory)
        mrow.addWidget(self.acceptMemoryBtn)
        self.memoryBanner.hide()
        cbox.addWidget(self.memoryBanner)
        crow = QHBoxLayout()
        crow.setSpacing(6)
        self.copilotInput = LineEdit()
        self.copilotInput.setPlaceholderText("补充隐情、追问局势或提出修改意见（回车发送）…")
        self.copilotInput.returnPressed.connect(self._send_copilot)
        crow.addWidget(self.copilotInput, 1)
        self.copilotSendBtn = bind(ui.make_button("primary"), "发送")
        self.copilotSendBtn.setFixedHeight(32)
        self.copilotSendBtn.clicked.connect(self._send_copilot)
        crow.addWidget(self.copilotSendBtn)
        self.copilotSaveFactBtn = bind(ui.make_button("secondary"), "记入档案")
        self.copilotSaveFactBtn.setFixedHeight(32)
        self.copilotSaveFactBtn.setToolTip("将输入框里的事实直接永久存入该联系人的长期记忆档案")
        self.copilotSaveFactBtn.clicked.connect(self._save_typed_memory_directly)
        crow.addWidget(self.copilotSaveFactBtn)
        cbox.addLayout(crow)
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
        self.context = QWidget()
        context_box = QVBoxLayout(self.context)
        context_box.setContentsMargins(0, 0, 0, 0)
        context_box.setSpacing(5)
        context_box.addWidget(_tlabel("对方最近说", 11, _MUTED))
        self.latest = _label("", 14, ui.TEXT_SOFT)
        self.latest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        context_box.addWidget(self.latest)
        self.context.hide()
        body.addWidget(self.context)

        self.insight = _Surface()
        insight_box = QVBoxLayout(self.insight)
        insight_box.setContentsMargins(14, 12, 14, 12)
        insight_box.setSpacing(7)
        row = QHBoxLayout()
        self.insightTitle = _tlabel("对话参考", 12, _MUTED)
        row.addWidget(self.insightTitle, 1)
        self.tension = _label("", 11)
        self.tension.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.tension)
        insight_box.addLayout(row)
        self.summary = _label("", 14, ui.TEXT, True)
        insight_box.addWidget(self.summary)
        self.intent = _label("", 12, _MUTED)
        insight_box.addWidget(self.intent)
        bind(self.insight, "根据当前聊天片段推测，可能理解有偏差。紧张度为 0–9 的参考评分。", "setToolTip")
        self.insight.hide()
        body.addWidget(self.insight)

        self.empty = _Surface()
        empty_box = QVBoxLayout(self.empty)
        empty_box.setContentsMargins(24, 36, 24, 36)
        empty_box.setSpacing(14)
        symbol = _label("…", 30, _GREEN, True)
        symbol.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(symbol)
        self.emptyTitle = _tlabel("等待对方的新消息", 17, ui.TEXT, True)
        self.emptyTitle.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptyTitle)
        self.emptyHint = _tlabel("保持聊天窗口打开。\n收到新消息后，回复建议会出现在这里。", 13, _MUTED)
        self.emptyHint.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptyHint)
        self.setupButton = bind(ui.make_button("primary"), "前往设置")
        self.setupButton.clicked.connect(self.open_settings)
        self.setupButton.setVisible(not settings.has_key())
        empty_box.addWidget(self.setupButton, 0, Qt.AlignHCenter)
        if not settings.has_key():
            bind(self.emptyTitle, "先设置，再开始", "setText")
            bind(self.emptyHint, "配置模型和关系背景，\n让建议更贴近你们的对话。", "setText")
        body.addWidget(self.empty)
        self.replyBox = QVBoxLayout()
        self.replyBox.setSpacing(10)
        body.addLayout(self.replyBox)
        self.referenceNote = _tlabel("AI 建议仅供参考，按你的语气调整后再发送。", 11, _MUTED)
        self.referenceNote.hide()
        body.addWidget(self.referenceNote)

        self.historyButton = bind(ui.make_button("ghost"), "聊天记录")
        self.historyButton.setIcon(FIF.HISTORY.icon())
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
        heading.addWidget(_tool(FIF.RETURN, "返回回复建议", self._back_home))
        heading.addWidget(_tlabel("设置", 23, ui.TEXT, True), 1)
        body.addLayout(heading)

        language = _Surface()
        box = QVBoxLayout(language)
        box.setContentsMargins(16, 16, 16, 18)
        box.setSpacing(12)
        language_label = _tlabel("界面语言 / Language", 16, ui.TEXT, True)
        box.addWidget(language_label)
        self.languageBox = ComboBox()
        self.languageBox.setMinimumWidth(0)
        self.languageBox.addItems([name for name, code in LANGUAGES])
        bind(self.languageBox, "界面语言 / Language", "setAccessibleName")
        language_label.setBuddy(self.languageBox)
        self.languageBox.currentIndexChanged.connect(self._language_changed)
        box.addWidget(self.languageBox)
        self.languageHint = _label("", 12, _MUTED)
        box.addWidget(self.languageHint)
        self.languageOverrideHint = _tlabel("本次选择立即生效；下次启动仍优先使用 AI_HELP_CHAT_LANG 指定的语言。", 12, _MUTED)
        box.addWidget(self.languageOverrideHint)
        body.addWidget(language)

        guide = _Surface()
        guide_box = QVBoxLayout(guide)
        guide_box.setContentsMargins(16, 16, 16, 18)
        guide_box.setSpacing(10)
        guide_box.addWidget(_tlabel("操作指引", 16, ui.TEXT, True))
        guide_box.addWidget(_label(
            "首次启动会自动显示一次，覆盖 API Key、会话与日期、人格和生成流程。"
            "以后需要复习时可以从这里重新打开。",
            12, _MUTED,
        ))
        guide_button = bind(ui.make_button("secondary"), "重新查看操作指南")
        guide_button.clicked.connect(self.open_onboarding)
        guide_box.addWidget(guide_button, 0, Qt.AlignLeft)
        body.addWidget(guide)

        body.addWidget(_tlabel("调整关系背景，配置起草模型（判断与起草共用同一来源）。", 13, _MUTED))
        preference = _Surface()
        box = QVBoxLayout(preference)
        box.setContentsMargins(16, 16, 16, 18)
        box.setSpacing(12)
        box.addWidget(_tlabel("回复偏好", 16, ui.TEXT, True))
        relation_label = _tlabel("你们的关系", 13)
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
        box.addWidget(self._hint("帮助助手把握称呼、语气和回应分寸。"))
        style_label = _tlabel("说话风格（可选）", 13)
        box.addWidget(style_label)
        self.styleEdit = LineEdit()
        bind(self.styleEdit, "例如：话少、不用标点、偶尔用 doge、不说客套话", "setPlaceholderText")
        bind(self.styleEdit, "说话风格", "setAccessibleName")
        style_label.setBuddy(self.styleEdit)
        box.addWidget(self.styleEdit)
        box.addWidget(self._hint("候选本来就照着你最近发的消息模仿；这里可以再补一句你自己的口吻。"))
        context_label = _tlabel("参考上下文", 13)
        box.addWidget(context_label)
        self.contextBox = EditableComboBox()
        self.contextBox.addItems([str(value) for value in settings.CONTEXT_PRESETS])
        self.contextBox.setFixedHeight(34)
        bind(self.contextBox, "参考的最近消息条数", "setAccessibleName")
        context_label.setBuddy(self.contextBox)
        box.addWidget(self.contextBox)
        box.addWidget(self._hint(
            "生成和判断时默认看最近这么多条消息（支持输入 3–500 任意整数，也可在首页按会话单独调整）。"
        ))
        target_row = QHBoxLayout()
        target_row.addWidget(_tlabel("群聊指定回复对象", 13), 1)
        self.targetSwitch = SwitchButton()
        bind(self.targetSwitch, "开", "setOnText")
        bind(self.targetSwitch, "关", "setOffText")
        bind(self.targetSwitch, "群聊指定回复对象", "setAccessibleName")
        target_row.addWidget(self.targetSwitch)
        box.addLayout(target_row)
        box.addWidget(self._hint(
            "开了以后群聊里可以选回复给谁，候选会针对 TA 写，填入时可带 @。关了就正常回复。"
        ))
        auto_row = QHBoxLayout()
        auto_row.addWidget(_tlabel("收到新消息时自动请求 AI 生成", 13), 1)
        self.autoSwitch = SwitchButton()
        bind(self.autoSwitch, "开", "setOnText")
        bind(self.autoSwitch, "关", "setOffText")
        auto_row.addWidget(self.autoSwitch)
        box.addLayout(auto_row)
        box.addWidget(self._hint(
            "默认关闭以保护 API 额度（聊天记录仍实时零成本同步，需要时点“立即生成建议”即可）。"
        ))
        redact_row = QHBoxLayout()
        redact_row.addWidget(_tlabel("发送前脱敏", 13), 1)
        self.redactSwitch = SwitchButton()
        bind(self.redactSwitch, "开", "setOnText")
        bind(self.redactSwitch, "关", "setOffText")
        bind(self.redactSwitch, "发送前脱敏", "setAccessibleName")
        redact_row.addWidget(self.redactSwitch)
        box.addLayout(redact_row)
        box.addWidget(self._hint(
            "默认开启：发往模型前把手机号、邮箱、身份证、银行卡和群昵称换成占位符；本地显示不变。"
        ))
        update_row = QHBoxLayout()
        update_row.addWidget(_tlabel("启动时检查更新", 13), 1)
        self.updateSwitch = SwitchButton()
        bind(self.updateSwitch, "开", "setOnText")
        bind(self.updateSwitch, "关", "setOffText")
        bind(self.updateSwitch, "启动时检查更新", "setAccessibleName")
        update_row.addWidget(self.updateSwitch)
        box.addLayout(update_row)
        check_now_row = QHBoxLayout()
        check_now_row.setSpacing(8)
        self.updateStatusLabel = _label(f"当前版本 v{VERSION}", 12, _MUTED)
        check_now_row.addWidget(self.updateStatusLabel, 1)
        self.checkUpdateBtn = bind(ui.make_button("secondary"), "立即检查更新")
        self.checkUpdateBtn.setFixedHeight(28)
        self.checkUpdateBtn.clicked.connect(lambda: self.on_check_update and self.on_check_update())
        check_now_row.addWidget(self.checkUpdateBtn)
        box.addLayout(check_now_row)
        box.addWidget(self._hint(
            "向 GitHub 查询最新正式版；发现新版本支持 SHA-256 校验后下载并拉起安装向导，不发送聊天数据。"
        ))
        debug_row = QHBoxLayout()
        debug_row.addWidget(_tlabel("调试视图", 13), 1)
        self.debugSwitch = SwitchButton()
        bind(self.debugSwitch, "开", "setOnText")
        bind(self.debugSwitch, "关", "setOffText")
        bind(self.debugSwitch, "调试视图", "setAccessibleName")
        self.debugSwitch.checkedChanged.connect(self._debug_toggled)  # 这个开关立刻生效，不等「保存设置」
        debug_row.addWidget(self.debugSwitch)
        box.addLayout(debug_row)
        box.addWidget(self._hint(
            "另开一个窗口实时显示截到的画面和识别框：绿 = 我、蓝 = 对方、灰 = 过滤掉的灰字、"
            "红 = 当成图片丢掉、黄 = 小字丢掉。只在内存里画，不存图。"
        ))
        sound_row = QHBoxLayout()
        sound_row.addWidget(_tlabel("界面音效", 13), 1)
        self.soundSwitch = SwitchButton()
        bind(self.soundSwitch, "开", "setOnText")
        bind(self.soundSwitch, "关", "setOffText")
        bind(self.soundSwitch, "按钮轻触音效", "setAccessibleName")
        self.soundSwitch.setChecked(not self.sound.muted)
        self.soundSwitch.checkedChanged.connect(self._sound_switch_changed)
        sound_row.addWidget(self.soundSwitch)
        box.addLayout(sound_row)
        box.addWidget(self._hint("按钮悬停和点击时的轻触声；关掉后不影响任何按钮功能。"))
        body.addWidget(preference)

        models = _Surface()
        box = QVBoxLayout(models)
        box.setContentsMargins(16, 16, 16, 18)
        box.setSpacing(12)
        box.addWidget(_tlabel("模型", 16, ui.TEXT, True))
        self._fetched = _Fetched()
        self._fetched.done.connect(self._models_fetched)
        self.draft = self._model_group(box, "起草 · 语言模型", "draft", providers.DRAFT_PROVIDERS)
        self.baseEdit.textChanged.connect(self._base_edited)
        box.addWidget(self._hint(
            "写那三条候选。OpenAI / Anthropic 两种接口都走各自官方 SDK。"
            "默认 DeepSeek 官网直连，国内最快。"
        ))
        think_row = QHBoxLayout()
        think_row.addWidget(_tlabel("起草时开启思考模式", 13), 1)
        self.thinkingSwitch = SwitchButton()
        bind(self.thinkingSwitch, "开", "setOnText")
        bind(self.thinkingSwitch, "关", "setOffText")
        bind(self.thinkingSwitch, "起草时开启思考模式", "setAccessibleName")
        think_row.addWidget(self.thinkingSwitch)
        box.addLayout(think_row)
        box.addWidget(self._hint(
            lambda: T("关：秒回，够用。开：模型先想再写，更斟酌但慢好几倍、贵一些。只有 {providers} 认这个开关。")
            .format(providers=" / ".join(providers.THINKING))
        ))
        body.addWidget(models)
        self.settingsFeedback = _label("", 13, ui.OK)
        self.settingsFeedback.hide()
        body.addWidget(self.settingsFeedback)
        actions = QHBoxLayout()
        back = bind(ui.make_button("ghost"), "返回")
        back.clicked.connect(self._back_home)
        actions.addWidget(back)
        actions.addStretch(1)
        self.saveButton = bind(ui.make_button("primary"), "保存设置")
        self.saveButton.clicked.connect(self._save)
        actions.addWidget(self.saveButton)
        body.addLayout(actions)
        body.addWidget(self._hint("保存后用于下一次生成的回复。"))
        body.addStretch(1)
        self._load_settings()

    def _build_activity(self):
        self.activityPage = QWidget()
        layout = QVBoxLayout(self.activityPage)
        layout.setContentsMargins(20, 8, 20, 12)
        layout.setSpacing(10)

        heading = QHBoxLayout()
        heading.addWidget(_tool(FIF.RETURN, "返回回复建议", self._back_home, self.activityPage))
        heading.addWidget(_tlabel("运行过程", 23, ui.TEXT, True), 1)
        self.activityCopyBtn = ui.make_button("secondary", "复制诊断")
        self.activityCopyBtn.clicked.connect(self._copy_activity)
        heading.addWidget(self.activityCopyBtn)
        self.activityClearBtn = ui.make_button("ghost", "清空")
        self.activityClearBtn.clicked.connect(self._clear_activity)
        heading.addWidget(self.activityClearBtn)
        self.activityCopyIcon = _tool(FIF.COPY, "复制诊断", self._copy_activity, self.activityPage)
        self.activityCopyIcon.hide()
        heading.addWidget(self.activityCopyIcon)
        self.activityClearIcon = _tool(FIF.DELETE, "清空运行记录", self._clear_activity, self.activityPage)
        self.activityClearIcon.hide()
        heading.addWidget(self.activityClearIcon)
        layout.addLayout(heading)

        card = _Surface()
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(4)
        self.activityNowLabel = _label("尚未记录运行步骤", 13, ui.TEXT, True)
        self.activityNowLabel.setMinimumHeight(38)
        box.addWidget(self.activityNowLabel)
        box.addWidget(_label(
            "显示程序真实执行的步骤：读取会话列表、按范围拉取、请求模型、归档服务状态和失败原因。"
            "不记录消息正文、图片内容、令牌或 API Key。",
            12, _MUTED,
        ))
        layout.addWidget(card)

        self.activityView = QTextBrowser()
        self.activityView.setAccessibleName("运行过程记录")
        self.activityView.setOpenLinks(False)
        self.activityView.setFrameShape(QFrame.NoFrame)
        self.activityView.setStyleSheet(
            f"QTextBrowser {{ background: {ui.SURFACE}; border: 1px solid {ui.LINE}; "
            f"border-radius: 10px; padding: 8px; color: {ui.TEXT_SOFT}; }}"
        )
        layout.addWidget(self.activityView, 1)
        self.pages.addWidget(self.activityPage)

    @staticmethod
    def _activity_color(level: str) -> str:
        return {"busy": ui.RED_SOFT, "success": ui.OK, "warning": ui.WARN,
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
            self.activityNowLabel.setStyleSheet(
                f"QLabel {{ color: {ui.TEXT}; font-size: 13px; font-weight: 600; }}"
            )
            self.activityNowLabel.setToolTip("")
            return
        self.activityNowLabel.setText(
            f"{entry.get('clock', '')} · {entry.get('stage', '')} · {entry.get('text', '')}"
        )
        self.activityNowLabel.setToolTip(entry.get("detail") or entry.get("text") or "")
        color = self._activity_color(entry.get("level"))
        self.activityNowLabel.setStyleSheet(
            f"QLabel {{ color: {color}; font-size: 13px; font-weight: 600; }}"
        )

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
        self.activityStrip.hide()
        self._render_activity_snapshot()
        QTimer.singleShot(40, self._scroll_activity_bottom)
        self.settingsButton.setEnabled(True)
        self.activityButton.setEnabled(True)

    def _hint(self, text):
        """设置页字段下面的灰字说明：记下来，紧凑模式一起隐藏。"""
        label = _tlabel(text, 12, _MUTED)
        self._hintLabels.append(label)
        return label

    def _model_group(self, box, title, kind, table):
        """一组「来源 / 密钥 / 模型」控件，判断和起草各一份。table 是 core/providers.py 里那张表。"""
        group = SimpleNamespace(kind=kind, table=table, ids=list(table),
                                keyTitle="起草",
                                fetchTicket=None, fetchSerial=0)
        heading = QHBoxLayout()
        heading.addWidget(_tlabel(title, 14, ui.TEXT, True), 1)
        group.keyState = _label("", 12, ui.OK)
        group.keyState.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        heading.addWidget(group.keyState)
        box.addLayout(heading)
        source_label = _tlabel("来源", 13)
        box.addWidget(source_label)
        group.providerBox = ComboBox()
        group.providerBox.setMinimumWidth(0)  # 选项文字长短不一，别让它撑开设置页
        group.providerBox.addItems([table[i].name for i in group.ids])
        bind(group.providerBox, lambda: f"{T(title)} · {T('来源')}", "setAccessibleName")
        source_label.setBuddy(group.providerBox)
        box.addWidget(group.providerBox)
        if kind == "draft":  # 只有两个「自定义」来源要自己填地址，别的来源这一行藏着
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
        box.addWidget(group.keyEdit)
        box.addWidget(self._hint(
            "上面选哪家就填哪家的 key；换来源或改 Base URL 后需要重新填写。"))
        if kind == "draft":
            box.addWidget(self._hint(
                "电脑没有单独配置时，会自动复用手机归档页保存的 Key（同一份 assistant.json）。"))
        model_label = _tlabel("模型", 13)
        box.addWidget(model_label)
        row = QHBoxLayout()
        row.setSpacing(8)
        group.modelBox = EditableComboBox()  # 能选也能手打，接口新出的模型不用等我改代码
        group.modelBox.setMinimumWidth(0)
        bind(group.modelBox, lambda: f"{T(title)} · {T('模型')}", "setAccessibleName")
        model_label.setBuddy(group.modelBox)
        row.addWidget(group.modelBox, 1)
        group.fetchButton = bind(ui.make_button("secondary"), "获取模型")
        bind(group.fetchButton, lambda: f"{T(title)} · {T('获取模型')}", "setAccessibleName")
        group.fetchButton.clicked.connect(lambda: self._fetch_models(group))
        row.addWidget(group.fetchButton)
        box.addLayout(row)
        group.status = _label("", 12, _MUTED)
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
            if self._compact:
                name = group.providerBox.fontMetrics().elidedText(name, Qt.ElideRight, 180)
            group.providerBox.setText(name)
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
        self.contextBox.setText(str(settings.context()))
        self.targetSwitch.setChecked(settings.reply_target())
        self.autoSwitch.setChecked(settings.auto_analyze())
        self.redactSwitch.setChecked(settings.redact_sensitive())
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
        parsed_ctx = self._parse_context_value(self.contextBox.text(), settings.context())
        try:
            settings.save(relationship, parsed_ctx,
                          draft_provider_text=draft_provider,
                          llm_key_text=self.draft.keyEdit.text().strip() or None,
                          draft_model_text=self.draft.modelBox.text().strip(),
                          draft_base_url_text=base if providers.is_custom(draft_provider) else "",
                          reply_target_on=self.targetSwitch.isChecked(),
                          auto_analyze_on=self.autoSwitch.isChecked(),
                          redact_sensitive_on=self.redactSwitch.isChecked(),
                          style_text=self.styleEdit.text().strip(),
                          thinking_on=self.thinkingSwitch.isChecked(),
                          check_update_on=self.updateSwitch.isChecked())
        except Exception:
            self._settings_feedback("保存失败，请检查配置文件是否可写后重试。", error=True)
            return
        self._load_settings()
        self._render_targets()  # 开关刚改过，回到首页时这一行该显该藏得重算一次
        self._settings_feedback("设置已保存，将用于下一次回复。")
        activity.log(
            "设置",
            f"模型设置已保存 · {self.draft.table[draft_provider].name} / "
            f"{self.draft.modelBox.text().strip()} · 上下文 {parsed_ctx} 条",
            level="success",
        )
        self.setupButton.hide()
        if not self.cands and not self._busy:
            self._empty_text()
            self.set_status("设置已就绪，等待新消息", "idle")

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
        color = ui.ERR if error else ui.OK
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(self.settingsFeedback, qss, qss)
        bind(self.settingsFeedback, text)
        self.settingsFeedback.show()

    def open_settings(self):
        if self.pages.currentWidget() == self.settingsPage:
            return
        self.transition.play(self._enter_settings)

    def open_onboarding(self):
        from app.onboarding import OnboardingDialog

        if self._onboarding_dialog is not None and self._onboarding_dialog.isVisible():
            self._onboarding_dialog.raise_()
            self._onboarding_dialog.activateWindow()
            return
        dialog = OnboardingDialog(
            self.win,
            on_open_settings=self.open_settings,
            has_key=settings.has_key(),
            on_preferences_saved=self._on_onboarding_preferences,
            on_wechat_connected=self._rescan_wechat_after_connect,
            list_conversations=lambda platform, query: self.qqGroup.search_conversations(query, limit=80, platform=platform),
            source_status=self._onboarding_source_status,
            recheck_sources=self._onboarding_recheck_sources,
            apply_session=self._apply_onboarding_session,
        )
        dialog.setAttribute(Qt.WA_DeleteOnClose, True)
        dialog.finished.connect(lambda _code: setattr(self, "_onboarding_dialog", None))
        self._onboarding_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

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

        if is_seen():
            return False
        self.open_onboarding()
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
        self.activityStrip.show()
        self.settingsButton.setEnabled(False)
        self.languageBox.setFocus()
        self.settingsPage.verticalScrollBar().setValue(0)

    def _back_home(self):
        if self.pages.currentWidget() == self.home:
            return
        self.transition.play(self._enter_home)

    def _enter_home(self):
        self.draft.keyEdit.clear()
        self.pages.setCurrentWidget(self.home)
        self.activityStrip.show()
        self.settingsButton.setEnabled(True)

    def start_archive_sync(self):
        self.qqGroup.start_background_sync()

    def shutdown(self):
        try:
            activity.bus().entry_added.disconnect(self._on_activity_entry)
            activity.bus().cleared.disconnect(self._on_activity_cleared)
        except (RuntimeError, TypeError):
            pass
        self.qqGroup.shutdown()

    def auto_follow_enabled(self) -> bool:
        return self.followCheck.isChecked()

    def profile_key_of(self, title: str | None = None) -> str | None:
        t = title if title is not None else self._shown
        if t and is_archived_chat(t):
            return self.qqGroup.profile_key_for(t)
        return None

    def known_names_of(self, title: str | None = None) -> list[str]:
        t = title if title is not None else self._shown
        if t and is_archived_chat(t):
            return self.qqGroup.known_names_for(t)
        if t:
            senders = list(self.targets.get(t, ([], None))[0])
            return [t] if not senders else senders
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
        if self._onboarding_dialog is not None and self._onboarding_dialog.isVisible():
            self._onboarding_dialog._load_scope_options()
        self.catalogProgressBar.hide()
        if total > 0 and T("搜索缓存会话") == "搜索缓存会话":
            self.searchEdit.setPlaceholderText(f"搜索已缓存的 {total} 个微信/QQ会话（备注/昵称/拼音/群号）")
        if self.searchCard.isVisible() and self.searchEdit.text().strip():
            self._update_search_results(self.searchEdit.text(), preserve_selection=True)

    def _platform_filter_changed(self, _index: int):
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
            self.set_status(f"当前会话不属于「{self.platformFilter.currentText()}」来源", "warning")

    def _selected_platform(self) -> str:
        return ["all", "qq", "wechat"][self.platformFilter.currentIndex()]

    def _chat_matches_platform(self, title: str) -> bool:
        platform = self._selected_platform()
        if platform == "all":
            return True
        meta = self.qqGroup._meta_by_title.get(title, {})
        return str(meta.get("platform") or "qq") == platform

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
        self.inlineBackgroundEdit.setPlainText(bg)
        self.inlineToneEdit.setText(tone)
        memories = list(prof.get("memories") or [])
        self.inlineMemoriesEdit.setPlainText("\n".join(memories))
        self.personaStatsLabel.setText(stats)
        self.personaStatsLabel.setVisible(bool(stats))

        if (rel and rel != "默认日常（普通朋友/熟人）") or bg or tone or memories:
            head = rel or ("日常群聊" if is_archived_group(title) else "自定义设定")
            snip = bg or tone or (f"记忆{len(memories)}条" if memories else "")
            detail = f"{head} · {snip[:18] + '…' if len(snip) > 18 else snip}" if snip else head
            badge = f"{persona.label} · {detail}"
            self.personaBadge.setText(badge)
        else:
            default_key = "日常群聊互动（非攻略）" if is_archived_group(title) else "日常朋友/熟人（非攻略）"
            badge = f"{persona.label} · {T(default_key)}"
            self.personaBadge.setText(badge)
        tips = [
            f"会话：{title}",
            f"人格：{persona.label}（{persona.description}）",
            f"关系：{rel or badge}",
        ]
        if bg:
            tips.append(f"背景：{bg}")
        if tone:
            tips.append(f"平时口吻：{tone}")
        if memories:
            tips.append("长期记忆：" + "；".join(memories[:6]))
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
        existing_rel = str(settings.profile_of(title, profile_key=pkey).get("relation") or "").strip()
        if rel == "自定义设定" and existing_rel and existing_rel not in settings.RELATION_TYPES:
            rel = existing_rel
        bg = self.inlineBackgroundEdit.toPlainText().strip()
        tone = self.inlineToneEdit.text().strip()
        memories = [line.strip() for line in self.inlineMemoriesEdit.toPlainText().splitlines() if line.strip()]
        persona = personas.PERSONAS[max(0, self.inlinePersonaBox.currentIndex())].id
        try:
            settings.save_profile(
                title, background=bg, relation=rel, my_tone=tone,
                memories=memories, persona=persona, profile_key=pkey,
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

    @staticmethod
    def _parse_context_value(raw_text: str, fallback: int = 10) -> int:
        import re
        m = re.search(r"\d+", str(raw_text or ""))
        if not m:
            return fallback
        return max(settings.MIN_CONTEXT, min(settings.MAX_CONTEXT, int(m.group(0))))

    def _sync_inline_context_ui(self):
        pkey = self.profile_key_of(self._shown) if self._shown else None
        cur = settings.session_context(pkey) if pkey else settings.context()
        self.inlineContextBox.blockSignals(True)
        self.inlineContextBox.setText(f"上下文 {cur} 条")
        self.inlineContextBox.blockSignals(False)

    def _apply_inline_context(self):
        pkey = self.profile_key_of(self._shown) if self._shown else None
        fallback = settings.session_context(pkey) if pkey else settings.context()
        n = self._parse_context_value(self.inlineContextBox.text(), fallback)
        self.inlineContextBox.blockSignals(True)
        self.inlineContextBox.setText(f"上下文 {n} 条")
        self.inlineContextBox.blockSignals(False)
        if pkey and is_archived_chat(self._shown):
            self.qqGroup.set_session_context_count(n)
        else:
            settings.save(context_n=n)
            self.contextBox.setText(str(n))
        if self.on_context_changed and self._shown:
            self.on_context_changed(self._shown, n)
        if not self._busy:
            self.set_status(f"已将上下文窗口调整为最近 {n} 条消息", "success")

    def _toggle_copilot_card(self):
        if not self._shown:
            self.set_status("请先选择或搜索一个会话", "warning")
            return
        opening = self.copilotCard.isHidden()
        if opening:
            self._render_copilot_view()
        self.copilotCard.setVisible(opening)
        if opening:
            self.copilotInput.setFocus()

    def _set_history_recall(self, enabled):
        key = self.profile_key_of(self._shown)
        if key:
            settings.save_session_reply(key, history_recall=enabled)
            if enabled:
                self.qqGroup.index_current_history(self._shown)

    def _render_copilot_view(self):
        key = self.profile_key_of(self._shown) if self._shown else None
        self.recallCheck.setVisible(bool(key))
        self.recallCheck.setChecked(settings.history_recall_enabled(key))
        title = self._shown
        entries = self._copilot_logs.get(title, []) if title else []
        lines = []
        for role, text in entries:
            prefix = "【我】" if role == "user" else "【军师】"
            lines.append(f"{prefix}{text}")
        self.copilotView.setPlainText("\n\n".join(lines))
        bar = self.copilotView.verticalScrollBar()
        bar.setValue(bar.maximum())
        pending_mem = self._pending_memories.get(title, "") if title else ""
        if pending_mem:
            self.memoryBannerLabel.setText(f"可记入长期档案：{pending_mem}")
            self.memoryBanner.show()
        else:
            self.memoryBanner.hide()

    def _clear_copilot_chat(self):
        if self._busy:
            self.set_status("请等本轮生成结束后再清空对话", "warning")
            return
        if not self._shown:
            return
        self._copilot_logs.pop(self._shown, None)
        self._pending_memories.pop(self._shown, None)
        self._render_copilot_view()
        if self.on_copilot_send:
            self.on_copilot_send(self._shown, None)
        self.set_status("已清空当前会话的参谋对话上下文", "idle")

    def _send_copilot(self):
        if not self._shown:
            self.set_status("请先选择一个会话", "warning")
            return
        if self._busy:
            self.set_status("正在生成中，请稍候…", "warning")
            return
        text = self.copilotInput.text().strip()
        if not text:
            return
        self.copilotInput.clear()
        self._copilot_logs.setdefault(self._shown, []).append(("user", text))
        self._render_copilot_view()
        if self.on_copilot_send:
            self.on_copilot_send(self._shown, text)

    def append_copilot_reply(self, title: str, reply_text: str, memory_candidate: str = ""):
        if not title:
            return
        self._copilot_logs.setdefault(title, []).append(("assistant", reply_text))
        if memory_candidate:
            self._pending_memories[title] = memory_candidate
        if title == self._shown:
            self.copilotCard.show()
            self._render_copilot_view()

    def _accept_pending_memory(self):
        title = self._shown
        if not title:
            return
        fact = self._pending_memories.pop(title, "").strip()
        if not fact:
            return
        pkey = self.profile_key_of(title)
        settings.append_profile_memory(title, fact, profile_key=pkey)
        self._refresh_persona_ui()
        self._render_copilot_view()
        if self.on_persona_changed:
            self.on_persona_changed(title)
        self.set_status(f"已存入「{title}」的长期记忆：{fact}", "success")

    def _save_typed_memory_directly(self):
        title = self._shown
        if not title:
            self.set_status("请先选择一个会话", "warning")
            return
        fact = self.copilotInput.text().strip() or self._pending_memories.pop(title, "").strip()
        if not fact:
            self.set_status("请先在参谋输入框填写要长期记住的事实", "warning")
            return
        self.copilotInput.clear()
        pkey = self.profile_key_of(title)
        settings.append_profile_memory(title, fact, profile_key=pkey)
        self._copilot_logs.setdefault(title, []).append(("assistant", f"已永久记入该会话长期档案：「{fact}」"))
        self._refresh_persona_ui()
        self._render_copilot_view()
        if self.on_persona_changed:
            self.on_persona_changed(title)
        self.set_status(f"已记入长期档案：{fact}", "success")

    def set_persona_summarizing(self, running: bool):
        self.autoPersonaBtn.setEnabled(not running and bool(self._shown))
        bind(self.autoPersonaBtn, "概括中…" if running else "AI 概括关系")

    def apply_persona_summary(self, title: str):
        if title == self._shown:
            self._refresh_persona_ui()
            self.personaCard.show()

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
        self.app.clipboard().setText(self.cands[index])
        self.set_status("回复已复制，可粘贴并修改。", "success")

    def _capture_toggled(self, on):
        """用户自己拨的开关：界面先改，再通知父进程去开/停采集。"""
        self._capture_text(on)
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
            bind(self.emptyHint, "聊天内容暂时不再读取。\n打开标题栏的开关，继续接收新消息。", "setText")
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
        colors = {"idle": _MUTED, "busy": ui.RED_SOFT, "success": ui.OK,
                  "warning": ui.WARN, "error": ui.ERR}
        markers = {"idle": "●", "busy": "●", "success": "√", "warning": "!", "error": "!"}
        qss = f"BodyLabel {{ color: {colors.get(kind, _MUTED)}; background: transparent; }}"
        setCustomStyleSheet(self.status, qss, qss)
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
        if not title:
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
        self.chatBox.blockSignals(True)
        self.chatBox.addItem(title)
        if no_explicit_selection:
            # QComboBox 添加第一项会自动选中；未明确选择会话时保持空选中，
            # 让会话列表和日期范围控件等到用户真正选中后再出现。
            self.chatBox.setCurrentIndex(-1)
        self.chatBox.blockSignals(False)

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
        bind(self.coachToggleBtn, "收起" if opening else "设置目的/改写")
        if opening:
            self.goalEdit.setFocus()

    def _apply_coaching_and_analyze(self):
        self._store_coaching_input()
        self.coachCard.hide()
        bind(self.coachToggleBtn, "设置目的/改写")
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
        color = ui.TEXT if parts else _MUTED
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(self.coachSummary, qss, qss)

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
        self._sync_inline_context_ui()
        self._render_copilot_view()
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
        self.targets[chat] = (list(senders), current)
        if chat == self._shown:
            self._render_targets()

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
            conf = reading.get("intent_confidence")
            if conf is None:
                conf = (result.get("strategy_decision") or {}).get("confidence")
            bind(self.tension, lambda c=conf: f"把握 {c:.0%}" if isinstance(c, (int, float)) else "")
        else:
            bind(self.summary, lambda: T("建议：") + _choice(answers, "best_action"))
            bind(self.intent, lambda suffix=coaching_suffix: T("可能意图 · ") + _choice(answers, "true_intent") +
                                     "\n" + T("可能需要 · ") + _choice(answers, "she_needs") + suffix)
            score = (answers.get("danger_level") or {}).get("score")
            valid_score = isinstance(score, (int, float)) and isfinite(score) and 0 <= score <= 9
            bind(self.tension, lambda: f"{T('紧张度')} {score:.0f}/9" if valid_score else "")
            color = ui.WARN if valid_score and score >= 3 else _MUTED
            if valid_score and score >= 6:
                color = ui.ERR
            qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
            setCustomStyleSheet(self.tension, qss, qss)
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
        self.win.showNormal()
        if os.name == "nt" and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            try:
                import ctypes
                hwnd = int(self.win.winId())
                ctypes.windll.user32.ShowWindow(hwnd, 5)  # SW_SHOW: override inherited SW_HIDE from background shells
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        self.win.raise_()
        self.win.activateWindow()
        self.app.exec()
