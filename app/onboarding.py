# -*- coding: utf-8 -*-
"""首次启动操作指引。

引导内直接保存模型、偏好和会话设置；完成或明确稍后配置时写入本机 QSettings；
之后可从标题栏问号或设置页重新打开。
"""
from __future__ import annotations

import os

from PySide6.QtCore import QDate, QRectF, QTimer, QObject, QRunnable, QSettings, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QDateEdit, QScrollArea,
    QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)
from app import settings, ui_theme as ui
from app import activity, i18n
from app.i18n import LANGUAGES
from app.ui_theme import ComboBox, HyperlinkButton, LineEdit, SwitchButton
from core import personas
from core.providers import DRAFT_PROVIDERS, CUSTOM
from services.qq_chat_archive.scope import date_bounds
from app.wechat_key_extract import KeyDiscoveryResult, discover_wechat_keys


class _DiscoverySignals(QObject):
    finished = Signal(object)


class _DiscoveryRunnable(QRunnable):
    def __init__(self, signals):
        super().__init__()
        self.signals = signals

    def run(self):
        try:
            result = discover_wechat_keys()
        except Exception as exc:
            result = KeyDiscoveryResult(reason=f"密钥提取失败：{type(exc).__name__}")
        self.signals.finished.emit(result)

_STORE = ("ai_help_chat", "onboarding")
_SEEN_KEY = "guide_seen_v2"

_RELATIONS = (
    ("恋人", "romantic partners"),
    ("朋友", "friends"),
    ("同事", "colleagues"),
    ("家人", "family"),
    ("自定义", None),
)


def is_seen() -> bool:
    return bool(QSettings(*_STORE).value(_SEEN_KEY, False, type=bool))


def mark_seen() -> None:
    store = QSettings(*_STORE)
    store.setValue(_SEEN_KEY, True)
    store.sync()


MIN_KEY_LENGTH = 8


def save_api_key(text: str, **options) -> tuple[bool, str]:
    """Validate and persist one API key, same path as the settings dialog."""
    key = str(text or "").strip()
    if len(key) < MIN_KEY_LENGTH:
        return False, "Key 不完整，请粘贴完整的密钥后再保存。"
    try:
        settings.save(llm_key_text=key, **options)
    except Exception as exc:
        return False, f"保存失败：{type(exc).__name__}，请重试。"
    activity.log("配置", "模型 Key 已保存到本机环境变量（不显示内容）", level="success")
    return True, "已保存到本机环境变量，下一步可以直接生成回复。"


def _label(text: str, size: int = 14, color: str | None = None, bold: bool = False) -> QLabel:
    return ui.make_label(text, size=size, color=color or ui.TEXT, bold=bold)


def _card(parent: QWidget | None = None) -> QFrame:
    return ui.SurfaceCard(parent)


class _IntChoice(ComboBox):
    def __init__(self, values, parent=None):
        super().__init__(parent)
        self.addItems([str(value) for value in values])
    def setRange(self, low, high):
        pass
    def setSuffix(self, suffix):
        pass
    def setValue(self, value):
        value = str(value)
        if self.findText(value) < 0:
            self.addItem(value)
        self.setCurrentIndex(self.findText(value))
    def value(self):
        return int(self.currentText())


class _SetupIssue(ValueError):
    def __init__(self, message, field=None, *, history=False, source=False):
        super().__init__(message)
        self.field, self.history, self.source = field, history, source


class OnboardingDialog(QDialog):
    """六步操作指引；抽象漫画折角卡片 + 16×10 像素网格切屏。"""

    def __init__(self, parent=None, *, on_open_settings=None, has_key: bool = False,
                 on_preferences_saved=None, on_wechat_connected=None,
                 list_conversations=None, source_status=None, apply_session=None, recheck_sources=None):
        super().__init__(parent)
        self._on_open_settings = on_open_settings
        self._on_preferences_saved = on_preferences_saved
        self._on_wechat_connected = on_wechat_connected
        self._has_key = bool(has_key)
        self._list_conversations = list_conversations or (lambda platform, query: [])
        self._source_status = source_status or (lambda: {})
        self._recheck_sources = recheck_sources
        self._apply_session = apply_session
        self._session_saved = False
        self._scope_rows = []
        self._index = 0
        self._page_titles: list[QLabel] = []
        self.setObjectName("onboardingDialog")
        self.setWindowTitle("操作指引")
        self.setWindowModality(Qt.ApplicationModal)
        self.setModal(False)
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setStyleSheet("QDialog#onboardingDialog { background: transparent; }")
        self.setMinimumSize(560, 520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        mark = QLabel("ef")
        mark.setAlignment(Qt.AlignCenter)
        mark.setFixedSize(40, 40)
        icon_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "app-icon.png")
        if os.path.exists(icon_file):
            from PySide6.QtGui import QIcon, QPixmap
            pix = QPixmap(icon_file)
            if not pix.isNull():
                self.setWindowIcon(QIcon(pix))
                mark.setText("")
                mark.setPixmap(pix.scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                mark.setStyleSheet(
                    f"QLabel {{ background: #FAF2DD; border: 2px solid {ui.LINE}; border-radius: 0px; padding: 2px; }}"
                )
        if mark.text():
            mark.setStyleSheet(
                f"QLabel {{ background: {ui.ACCENT}; color: {ui.ACCENT_TEXT}; "
                f"border: 2px solid {ui.LINE}; border-radius: 0px; font-size: 16px; font-weight: 800; }}"
            )
        header.addWidget(mark)
        head_text = QVBoxLayout()
        head_text.setSpacing(2)
        head_text.addWidget(_label("首次使用指引", 19, ui.TEXT, True))
        head_text.addWidget(_label("在这里完成配置，保存后直接进入所选会话", 12, ui.MUTED))
        header.addLayout(head_text, 1)
        self.counter = _label("1 / 6", 12, ui.ACCENT_SOFT, True)
        self.counter.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.counter)
        close = ui.ThemeIconButton("close", self, size=34, icon_px=15)
        close.setToolTip("关闭操作指引")
        close.setAccessibleName("关闭操作指引")
        close.clicked.connect(self.close)
        header.addWidget(close)
        outer.addLayout(header)

        # 六段式硬边进度刻度条
        self._step_dots: list[QFrame] = []
        meter_row = QHBoxLayout()
        meter_row.setSpacing(6)
        for _ in range(6):
            seg = QFrame(self)
            seg.setFixedHeight(6)
            seg.setStyleSheet(f"QFrame {{ background: {ui.SURFACE}; border: 1.5px solid {ui.LINE}; }}")
            self._step_dots.append(seg)
            meter_row.addWidget(seg, 1)
        outer.addLayout(meter_row)

        self.pages = QStackedWidget(self)
        for builder in (self._build_overview, self._build_wechat, self._build_api_key,
                        self._build_preferences, self._build_scope, self._build_finish):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(builder())
            self.pages.addWidget(scroll)
        outer.addWidget(self.pages, 1)

        # Validation stays outside the scrolling form and catalog refreshes.
        self.validationNote = _label("", 13, ui.WARN, True)
        self.validationNote.setAccessibleName("当前步骤需要完成的操作")
        self.validationNote.hide()
        outer.addWidget(self.validationNote)
        self.recoveryRow = QWidget(self)
        recovery = QHBoxLayout(self.recoveryRow)
        recovery.setContentsMargins(0, 0, 0, 0)
        self.historyContinueButton = ui.make_button("secondary", "先用已选历史继续", self)
        self.historyContinueButton.clicked.connect(self._continue_with_history)
        recovery.addWidget(self.historyContinueButton)
        self.checkSourceButton = ui.make_button("ghost", "返回消息接入设置", self)
        self.checkSourceButton.clicked.connect(lambda: self._go_to_step(1))
        recovery.addWidget(self.checkSourceButton)
        recovery.addStretch(1)
        self.recoveryRow.hide()
        outer.addWidget(self.recoveryRow)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.skipButton = ui.make_button("ghost", "稍后配置", self)
        self.skipButton.clicked.connect(self.close)
        footer.addWidget(self.skipButton)
        self.progress = _label("", 11, ui.MUTED)
        self.progress.setAccessibleName("配置进度与错误")
        footer.addWidget(self.progress, 1)
        self.prevButton = ui.make_button("secondary", "上一步", self)
        self.prevButton.clicked.connect(lambda: self._step(-1))
        footer.addWidget(self.prevButton)
        self.nextButton = ui.make_button("primary", "下一步", self)
        self.nextButton.clicked.connect(lambda: self._step(1))
        footer.addWidget(self.nextButton)
        outer.addLayout(footer)

        self.transition = ui.PixelTransition(self)
        for control, signal in ((self.scopePeer, self.scopePeer.currentIndexChanged),
                                (self.scopeFrom, self.scopeFrom.dateChanged),
                                (self.scopeTo, self.scopeTo.dateChanged),
                                (self.sessionListen, self.sessionListen.checkedChanged),
                                (self.sessionAuto, self.sessionAuto.checkedChanged)):
            signal.connect(self._clear_validation)
        self.scopePeer.currentIndexChanged.connect(self._update_scope_action)
        self._sync_footer()
        self._fit_to_screen()

    def _fit_to_screen(self) -> None:
        screen = self.screen()
        if screen is None:
            self.resize(720, 620)
            return
        area = screen.availableGeometry()
        self.resize(min(760, max(560, area.width() - 48)), min(650, max(520, area.height() - 64)))

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(12)
        return page, layout

    def _title(self, kicker: str, title: str, intro: str) -> tuple[QWidget, QVBoxLayout]:
        page, layout = self._page()
        layout.addWidget(_label(kicker, 11, ui.ACCENT_SOFT, True))
        title_label = _label(title, 22, ui.TEXT, True)
        title_label.setFocusPolicy(Qt.StrongFocus)
        layout.addWidget(title_label)
        self._page_titles.append(title_label)
        layout.addWidget(_label(intro, 13, ui.TEXT_SOFT))
        return page, layout

    def _numbered(self, layout: QVBoxLayout, rows: list[tuple[str, str]]) -> None:
        for number, (head, body) in enumerate(rows, 1):
            card = _card()
            box = QHBoxLayout(card)
            box.setContentsMargins(14, 11, 14, 11)
            box.setSpacing(12)
            badge = QLabel(str(number))
            badge.setAlignment(Qt.AlignCenter)
            badge.setFixedSize(26, 26)
            badge.setStyleSheet(
                f"QLabel {{ background: {ui.BADGE_BG}; color: {ui.BADGE_TEXT}; "
                f"border: 2px solid {ui.LINE}; border-radius: 0px; font-weight: 800; font-size: 12px; }}"
            )
            box.addWidget(badge, 0, Qt.AlignTop)
            text = QVBoxLayout()
            text.setSpacing(3)
            text.addWidget(_label(head, 13, ui.TEXT, True))
            text.addWidget(_label(body, 12, ui.MUTED))
            box.addLayout(text, 1)
            layout.addWidget(card)

    def _build_overview(self) -> QWidget:
        page, layout = self._title(
            "AI HELP CHAT · 本地个人版",
            "把聊天变成一句合适的回复",
            "不需要自动发送。你配置模型、选择会话和日期，助手给出三条候选，最后由你检查并发送。",
        )
        flow = QHBoxLayout()
        flow.setSpacing(8)
        for text in ("配置 Key", "选会话与日期", "选对话人格", "生成并确认"):
            step = QLabel(text)
            step.setAlignment(Qt.AlignCenter)
            step.setWordWrap(True)
            step.setMinimumHeight(56)
            step.setStyleSheet(
                f"QLabel {{ background: {ui.SURFACE}; color: {ui.TEXT}; "
                f"border: 2px solid {ui.LINE}; border-radius: 0px; padding: 8px; font-weight: 700; }}"
            )
            flow.addWidget(step, 1)
        layout.addLayout(flow)
        self._numbered(layout, [
            ("Key 只进本机环境变量", "DeepSeek Key 不写进 config.json，也不会出现在聊天记录和日志里。"),
            ("严格按会话拉取", "只读取你选中的联系人或群，以及你设置的起止日期；不会把所有会话一起交给模型。"),
            ("每个会话独立人格", "关系、背景、口吻和人格按会话保存。切换会话不会串设定。"),
        ])
        layout.addStretch(1)
        return page

    def _build_wechat(self) -> QWidget:
        page, layout = self._title("第 1 步 · 打开聊天软件", "先打开你要辅助的对话",
                                  "按下面三步操作。页面会分别显示“列表可选”和“新消息可接收”，不用猜是否已经连好。")
        self.sourceBox = ComboBox(page)
        self.sourceBox.addItems(["QQ", "微信"])
        status = self._source_status()
        self.sourceBox.setCurrentIndex(1 if status.get("wechat") and not status.get("qq") else 0)
        self.sourceBox.setAccessibleName("引导消息来源")
        layout.addWidget(self.sourceBox)
        self.sourceInstructions = _label("", 14)
        layout.addWidget(self.sourceInstructions)
        row = QHBoxLayout()
        self.openClientButton = ui.make_button("secondary", "打开电脑 QQ", page)
        self.openClientButton.clicked.connect(self._open_chat_client)
        row.addWidget(self.openClientButton)
        self.qqDownload = HyperlinkButton("https://im.qq.com/pcqq/", "QQ 官网下载 ↗", page)
        self.wechatDownload = HyperlinkButton("https://pc.weixin.qq.com/", "微信官网下载 ↗", page)
        row.addWidget(self.qqDownload)
        row.addWidget(self.wechatDownload)
        row.addStretch(1)
        layout.addLayout(row)
        self.clientLaunchStatus = _label("", 12, ui.MUTED)
        layout.addWidget(self.clientLaunchStatus)
        self.wechatCheckButton = ui.make_button("primary", "已登录微信，连接会话列表", page)
        self.wechatCheckButton.clicked.connect(self._check_wechat_connected)
        layout.addWidget(self.wechatCheckButton)
        self.wechatStatus = _label("", 12, ui.MUTED)
        layout.addWidget(self.wechatStatus)
        self.sourceStatus = _label("", 13, ui.TEXT, True)
        layout.addWidget(self.sourceStatus)
        self.sourceNextAction = _label("", 13, ui.WARN)
        layout.addWidget(self.sourceNextAction)
        refresh = ui.make_button("primary", "我已打开，重新检测", page)
        refresh.clicked.connect(self._request_source_recheck)
        layout.addWidget(refresh)
        self.sourceHistoryButton = ui.make_button("secondary", "先配置已有聊天记录", page)
        self.sourceHistoryButton.clicked.connect(self._source_history_continue)
        layout.addWidget(self.sourceHistoryButton)
        layout.addStretch(1)
        self.sourceBox.currentIndexChanged.connect(self._refresh_sources)
        self.sourceTimer = QTimer(self)
        self.sourceTimer.setInterval(2000)
        self.sourceTimer.timeout.connect(lambda: self._render_source_status() if self.isVisible() and self._index == 1 else None)
        self.sourceTimer.start()
        return page

    def _refresh_sources(self, *_):
        wechat = self.sourceBox.currentIndex() == 1
        self.wechatCheckButton.setVisible(wechat)
        self.wechatStatus.setVisible(wechat)
        self.qqDownload.setVisible(not wechat)
        self.wechatDownload.setVisible(wechat)
        self.openClientButton.setText("打开电脑微信" if wechat else "打开电脑 QQ")
        self.sourceInstructions.setText(
            "1. 点“打开电脑微信”，完成扫码登录。\n2. 在微信列表双击你要回复的联系人或群，看到聊天记录与底部输入框；保持窗口打开，不要最小化。\n3. 回到助手，点“已登录微信，连接会话列表”，再检查下面两项。"
            if wechat else
            "1. 点“打开电脑 QQ”，完成登录；未安装就点旁边的官网下载。\n2. 在 QQ 列表双击目标联系人或群，打开独立聊天窗口，看到聊天记录与底部输入框；不要只停在 QQ 列表页。\n3. 回到助手点“我已打开，重新检测”，查看下面的结果。")
        self._load_scope_options()

    def _render_source_status(self):
        platform = ("qq", "wechat")[self.sourceBox.currentIndex()]
        statuses = self._source_status()
        rows = list(self._list_conversations(platform, ""))
        count = int(statuses.get(platform + "_count", len(rows)))
        configured = bool(statuses.get(platform))
        if platform == "qq":
            online = bool(statuses.get("qq_service", statuses.get("qq_live")))
            live = online and bool(statuses.get("qq_live"))
            window = bool(statuses.get("qq_window"))
            self.sourceStatus.setText(
                f"会话列表：{'已载入 ' + str(count) + ' 个，可在后续步骤选择对象' if count else '尚未载入，当前还没有可选择对象'}\n"
                f"本地读取服务：{'已连接' if online else '未连接；有本地归档时仍可读历史'}\n"
                f"新消息接收：{'后台消息通道已连接' if live else '将使用所选 QQ 独立窗口识别' if window else '未连接，暂时不能接收新消息或自动触发回复'}")
            self.sourceNextAction.setText(
                "这一步已满足：列表可选、新消息通道已连接。点下一步配置模型，再选择具体联系人和日期。" if live and count else
                "窗口接收已内置：下一步选好目标会话并开启持续接收，完成配置后自动绑定同名独立 QQ 窗口。初始画面只建立基线，之后新出现的文字进入上下文；无需另外安装消息组件。窗口需保持打开且未最小化，只能读取可见文字，不能接收其他未打开会话或补齐漏看的消息。" if window and count else
                "目前只可使用已有历史。打开 QQ 对话窗口不等于接通新消息；当前版本还需要单独的 QQ 消息接收组件，助手尚未提供一键安装连接。刷新只检查状态，不会安装它。可点下方“先配置已有聊天记录”，不要在这里反复等待。" if count else
                "先按上方步骤打开 QQ。检测后仍没有列表，说明 QQ 数据接入尚未完成；当前版本不能只靠打开窗口自动建立归档。可以切换到微信连接，或选择稍后配置；无需修改或重填模型密钥。")
        else:
            self.sourceStatus.setText(
                f"微信数据连接：{'密钥缓存已就绪' if configured else '未连接，请先登录后点击连接'}\n"
                f"会话列表：{'已载入 ' + str(count) + ' 个，可选择对象' if count else '尚未载入，等待连接后刷新'}\n"
                "完成标准：数据连接就绪，而且会话列表中能找到目标联系人或群。")
            self.sourceNextAction.setText(
                "可以继续：下一步配置模型，随后选择目标对象与日期。最后点“保存并开始使用”才开始读取该对象记录和监听新消息。" if configured and count else
                "请保持微信登录，点上方连接按钮。失败时按按钮下方的具体原因处理，再点重新检测；无需创建另一把模型密钥。")
        if hasattr(self, "sourceHistoryButton"):
            self.sourceHistoryButton.setVisible(platform == "qq" and configured and count > 0
                                                and not (statuses.get("qq_service", statuses.get("qq_live")) and statuses.get("qq_live")))

    def _request_source_recheck(self):
        try:
            if self._recheck_sources:
                self._recheck_sources()
            self.clientLaunchStatus.setText("已请求重新检测。结果会自动更新；检测不会读取未选中会话的正文。")
            self._refresh_sources()
        except Exception as exc:
            self.clientLaunchStatus.setText(f"检测未完成（{type(exc).__name__}），请稍后重试。")

    def _open_chat_client(self):
        from app.client_launch import launch_client
        _ok, message = launch_client(("qq", "wechat")[self.sourceBox.currentIndex()])
        self.clientLaunchStatus.setText(message)

    def _source_history_continue(self):
        self.sessionListen.setChecked(False)
        self.sessionAuto.setChecked(False)
        self._go_to_step(2)

    def _check_wechat_connected(self) -> None:
        self.wechatCheckButton.setEnabled(False)
        self.wechatStatus.setText("正在从微信进程提取并校验密钥…")
        self.wechatStatus.setStyleSheet(
            f"QLabel {{ color: {ui.TEXT_SOFT}; font-size: 12px; font-weight: 400; }}"
        )
        signals = _DiscoverySignals()
        self._wechat_discovery_signals = signals
        signals.finished.connect(self._on_wechat_discovery, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(_DiscoveryRunnable(signals))

    @Slot(object)
    def _on_wechat_discovery(self, result) -> None:
        if getattr(self, "_wechat_discovery_closed", False):
            return
        from pathlib import Path
        import json

        if not result.ok:
            reason = getattr(result, "reason", "") or "未提取到可用密钥"
            self.wechatCheckButton.setEnabled(True)
            self.wechatStatus.setText(reason)
            self.wechatStatus.setStyleSheet(
                f"QLabel {{ color: {ui.WARN}; font-size: 12px; font-weight: 400; }}"
            )
            return
        archive_root = Path(os.environ.get("LOCALAPPDATA", "")) / "Moect" / "archives" / result.account
        try:
            archive_root.mkdir(parents=True, exist_ok=True)
            keys_file = archive_root / "keys.json"
            temporary = archive_root / f"keys.{os.getpid()}.tmp"
            try:
                temporary.write_text(json.dumps(result.keys, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(temporary, keys_file)
            finally:
                temporary.unlink(missing_ok=True)
            connected = bool(self._on_wechat_connected()) if self._on_wechat_connected else False
        except Exception as exc:
            self.wechatCheckButton.setEnabled(True)
            self.wechatStatus.setText(f"微信接入失败：{type(exc).__name__}，请重试。")
            return
        self.wechatCheckButton.setEnabled(True)
        self.wechatStatus.setText(
            "微信密钥已保存，会话列表正在载入。" if connected
            else "微信密钥已保存，但会话列表刷新失败。"
        )
        self.wechatStatus.setStyleSheet(
            f"QLabel {{ color: {ui.OK if connected else ui.WARN}; font-size: 12px; font-weight: 400; }}"
        )
        activity.log("微信", "本机密钥提取成功并已缓存", level="success")
        self._refresh_sources()

    def _build_api_key(self) -> QWidget:
        page, layout = self._title("第 2 步 · 模型", "获取后，直接在这里填写密钥",
                                  "已有可用密钥会保留。新密钥保存后立即生效，关闭或重启都不需要重填。")
        layout.addWidget(_label("模型服务", 12))
        self.providerBox = ComboBox(page)
        self._provider_ids = list(DRAFT_PROVIDERS)
        self.providerBox.addItems([p.name for p in DRAFT_PROVIDERS.values()])
        self.providerBox.setCurrentIndex(self._provider_ids.index(settings.draft_provider()))
        self.providerBox.setAccessibleName("引导模型服务")
        layout.addWidget(self.providerBox)
        self.modelEdit = LineEdit(page)
        self.modelEdit.setText(settings.draft_model())
        self.modelEdit.setPlaceholderText("模型名称（预设来源可使用默认值）")
        self.modelEdit.setAccessibleName("引导模型名称")
        layout.addWidget(self.modelEdit)
        self.baseEdit = LineEdit(page)
        self.baseEdit.setText(settings.draft_base_url())
        self.baseEdit.setPlaceholderText("自定义来源的 HTTPS API 地址")
        self.baseEdit.setAccessibleName("引导模型 API 地址")
        layout.addWidget(self.baseEdit)
        def provider_changed(index):
            entry = DRAFT_PROVIDERS[self._provider_ids[index]]
            self.modelEdit.setText(entry.default)
            self.baseEdit.setText(entry.base)
        self.providerBox.currentIndexChanged.connect(provider_changed)
        link = HyperlinkButton("https://platform.deepseek.com/api_keys", "前往 DeepSeek 获取 API Key ↗", self)
        layout.addWidget(link, 0, Qt.AlignLeft)
        layout.addWidget(_label("返回此页粘贴 API Key", 12))
        self.keyEdit = LineEdit(page)
        self.keyEdit.setEchoMode(QLineEdit.Password)
        self.keyEdit.setPlaceholderText("粘贴完整 Key；已配置时可留空")
        self.keyEdit.setAccessibleName("DeepSeek API Key")
        layout.addWidget(self.keyEdit)
        self.keySaveButton = ui.make_button("primary", "保存模型配置", page)
        self.keySaveButton.clicked.connect(self._save_key)
        layout.addWidget(self.keySaveButton)
        self.keyStatus = _label("已配置可用密钥，无需再次填写。" if self._has_key else "密钥仅写入本机环境变量，不进入配置文件、聊天记录或日志。", 12, ui.MUTED)
        layout.addWidget(self.keyStatus)
        layout.addWidget(_label("Android 安装版在手机本机加密保存自己的密钥，可独立运行。", 12, ui.MUTED))
        layout.addStretch(1)
        return page

    def _save_key(self) -> None:
        provider = self._provider_ids[self.providerBox.currentIndex()]
        options = dict(draft_provider_text=provider, draft_model_text=self.modelEdit.text().strip(),
                       draft_base_url_text=self.baseEdit.text().strip())
        if provider in CUSTOM and not self.baseEdit.text().strip().startswith("https://"):
            self.keyStatus.setText("自定义来源请填写 HTTPS API 地址。")
            return False
        if self.keyEdit.text().strip():
            ok, message = save_api_key(self.keyEdit.text(), **options)
        else:
            try:
                settings.save(**options)
                ok = settings.has_key()
                message = "模型配置已保存，继续使用已有密钥。" if ok else "当前来源尚无可用密钥，请在本页填写。"
            except Exception as exc:
                ok, message = False, f"模型配置未保存（{type(exc).__name__}），请重试。"
        self._has_key = bool(ok and settings.has_key())
        self.keyStatus.setText(message)
        if self._has_key:
            self.keyEdit.clear()
        self._sync_footer()
        return self._has_key

    def _build_preferences(self) -> QWidget:
        page, layout = self._title(
            "第 3 步 · 偏好",
            "把默认习惯一次设好",
            "这些值会保存到本机 config.json；之后每个新会话都按它起步，随时可以在设置页修改。",
        )
        form = _card()
        box = QVBoxLayout(form)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(6)

        box.addWidget(_label("回复风格", 12, ui.TEXT, True))
        self.styleEdit = LineEdit(form)
        self.styleEdit.setPlaceholderText("例如：短句、少用表情、偶尔吐槽")
        self.styleEdit.setText(settings.style())
        self.styleEdit.setClearButtonEnabled(True)
        self.styleEdit.setAccessibleName("默认回复风格")
        box.addWidget(self.styleEdit)

        box.addWidget(_label("默认关系 / 背景", 12, ui.TEXT, True))
        self.relationBox = ComboBox(form)
        for name, _value in _RELATIONS:
            self.relationBox.addItem(name)
        self.relEdit = LineEdit(form)
        self.relEdit.setPlaceholderText("自定义关系或背景，例如：大学室友，最近在准备考研")
        saved_relation = settings.relationship()
        relation_index = next(
            (i for i, (_name, value) in enumerate(_RELATIONS) if value == saved_relation),
            len(_RELATIONS) - 1,
        )
        self.relationBox.setCurrentIndex(relation_index)
        if relation_index == len(_RELATIONS) - 1:
            self.relEdit.setText(saved_relation if saved_relation != "friends" else "")
        self.relationBox.currentIndexChanged.connect(
            lambda index: self.relEdit.setVisible(index == len(_RELATIONS) - 1)
        )
        self.relEdit.setVisible(relation_index == len(_RELATIONS) - 1)
        box.addWidget(self.relationBox)
        box.addWidget(self.relEdit)

        box.addWidget(_label("默认人格", 12, ui.TEXT, True))
        self.personaBox = ComboBox(form)
        for persona in personas.PERSONAS:
            self.personaBox.addItem(persona.label)
        persona_index = next(
            (i for i, persona in enumerate(personas.PERSONAS)
             if persona.id == settings.default_persona()),
            0,
        )
        self.personaBox.setCurrentIndex(persona_index)
        box.addWidget(self.personaBox)

        box.addWidget(_label("参考上下文条数（3–30）", 12, ui.TEXT, True))
        self.contextSpin = _IntChoice(range(3, 31), form)
        self.contextSpin.setRange(3, 30)
        self.contextSpin.setValue(settings.context())
        self.contextSpin.setSuffix(" 条")
        box.addWidget(self.contextSpin)

        box.addWidget(_label("默认拉取天数", 12, ui.TEXT, True))
        self.rangeSpin = _IntChoice((1, 3, 7, 14, 30, 60, 90, 180, 365, 3650), form)
        self.rangeSpin.setRange(1, 3650)
        self.rangeSpin.setValue(settings.range_days())
        self.rangeSpin.setSuffix(" 天")
        box.addWidget(self.rangeSpin)

        box.addWidget(_label("界面语言", 12, ui.TEXT, True))
        self.langBox = ComboBox(form)
        for name, _code in LANGUAGES:
            self.langBox.addItem(name)
        current_lang = settings.language()
        self.langBox.setCurrentIndex(
            next((i for i, (_name, code) in enumerate(LANGUAGES) if code == current_lang), 0)
        )
        box.addWidget(self.langBox)

        sound_row = QHBoxLayout()
        sound_row.addWidget(_label("界面音效", 12, ui.TEXT, True), 1)
        self.soundSwitch = SwitchButton(form)
        self.soundSwitch.setOnText("开启")
        self.soundSwitch.setOffText("关闭")
        self.soundSwitch.setChecked(
            not bool(QSettings("ai_help_chat", "ui").value("sound_muted", False, type=bool))
        )
        sound_row.addWidget(self.soundSwitch)
        box.addLayout(sound_row)

        self.prefsStatus = _label("", 12, ui.MUTED)
        box.addWidget(self.prefsStatus)
        save_button = ui.make_button("primary", "保存这些偏好", form)
        save_button.clicked.connect(self._save_preferences)
        box.addWidget(save_button, 0, Qt.AlignLeft)
        layout.addWidget(form)
        layout.addStretch(1)
        return page

    def _save_preferences(self) -> None:
        index = self.relationBox.currentIndex()
        relation = _RELATIONS[index][1]
        if relation is None:
            relation = self.relEdit.text().strip() or settings.relationship()
        lang_code = LANGUAGES[max(0, self.langBox.currentIndex())][1]
        persona_id = personas.PERSONAS[max(0, self.personaBox.currentIndex())].id
        try:
            settings.save(
                relation,
                self.contextSpin.value(),
                style_text=self.styleEdit.text().strip(),
                lang_text=lang_code,
                default_persona_text=persona_id,
                range_days_n=self.rangeSpin.value(),
            )
            muted = not self.soundSwitch.isChecked()
            store = QSettings("ai_help_chat", "ui")
            store.setValue("sound_muted", muted)
            store.sync()
        except Exception as exc:
            self.prefsStatus.setText(f"保存失败：{exc}")
            self.prefsStatus.setStyleSheet(
                f"QLabel {{ color: {ui.ERR}; font-size: 12px; font-weight: 400; }}"
            )
            return False
        self.prefsStatus.setText("已保存：风格、关系、默认人格、上下文、拉取天数、语言和音效。")
        self.prefsStatus.setStyleSheet(
            f"QLabel {{ color: {ui.OK}; font-size: 12px; font-weight: 400; }}"
        )
        activity.log(
            "配置",
            f"偏好已保存 · 默认人格 {persona_id} · 拉取 {self.rangeSpin.value()} 天",
            level="success",
        )
        i18n.reload(lang_code)
        if self._on_preferences_saved:
            self._on_preferences_saved(muted)
        return True

    def _build_scope(self) -> QWidget:
        page, layout = self._title(
            "第 4 步 · 会话与回复", "在引导中配置第一段对话",
            "历史起止日期只控制初始上下文。开始监听后的新消息继续加入同一段对话。")
        self.scopeSearch = LineEdit(page)
        self.scopeSearch.setPlaceholderText("搜索所选来源中的联系人或群（不读取正文）")
        self.scopeSearch.setAccessibleName("引导会话搜索")
        self.scopeSearch.textChanged.connect(lambda _: self._load_scope_options())
        layout.addWidget(self.scopeSearch)
        self.scopePeer = ComboBox(page)
        self.scopePeer.setAccessibleName("引导选择联系人或群")
        layout.addWidget(self.scopePeer)
        dates = QGridLayout()
        self.scopeFrom = QDateEdit(QDate.currentDate().addDays(-(settings.range_days() - 1)))
        self.scopeTo = QDateEdit(QDate.currentDate())
        for row, (editor, label) in enumerate(((self.scopeFrom, "开始日期"), (self.scopeTo, "结束日期（含当天）"))):
            editor.setDisplayFormat("yyyy-MM-dd")
            editor.setCalendarPopup(True)
            editor.setAccessibleName(label)
            dates.addWidget(_label(label, 12), row, 0)
            dates.addWidget(editor, row, 1)
        layout.addLayout(dates)
        layout.addWidget(_label("这个会话的人格", 12))
        self.sessionPersona = ComboBox(page)
        self.sessionPersona.addItems([p.label for p in personas.PERSONAS])
        self.sessionPersona.setAccessibleName("引导会话人格")
        layout.addWidget(self.sessionPersona)
        layout.addWidget(_label("这个会话每次参考的最近消息条数", 12))
        self.sessionContext = _IntChoice(range(3, 31), page)
        self.sessionContext.setValue(settings.context())
        self.sessionContext.setAccessibleName("引导会话上下文条数")
        layout.addWidget(self.sessionContext)
        self.sessionBackground = LineEdit(page)
        self.sessionBackground.setPlaceholderText("补充关系与场景，例如：项目同事，最近在协调交付")
        self.sessionBackground.setAccessibleName("引导会话关系与场景")
        layout.addWidget(self.sessionBackground)
        self.sessionListen = SwitchButton(page)
        self.sessionListen.setOnText("持续接收新消息")
        self.sessionListen.setOffText("只读取所选历史")
        self.sessionListen.setChecked(True)
        self.sessionListen.setAccessibleName("引导持续监听")
        layout.addWidget(self.sessionListen)
        self.sessionAuto = SwitchButton(page)
        self.sessionAuto.setOnText("收到对方消息后自动生成")
        self.sessionAuto.setOffText("我手动生成回复")
        self.sessionAuto.setChecked(False)
        self.sessionAuto.setAccessibleName("引导自动生成回复")
        layout.addWidget(self.sessionAuto)
        self.sessionRestore = SwitchButton(page)
        self.sessionRestore.setOnText("下次打开恢复这个会话与范围")
        self.sessionRestore.setOffText("下次打开由我重新选择")
        self.sessionRestore.setChecked(True)
        self.sessionRestore.setAccessibleName("启动时恢复配置的会话")
        layout.addWidget(self.sessionRestore)
        layout.addWidget(_label("自动生成会调用你的模型服务。候选需要自己确认发送；复制不算已经发言。", 12, ui.MUTED))
        self.scopeStatus = _label("先选择来源并载入列表，再选一个对象。", 12, ui.MUTED)
        layout.addWidget(self.scopeStatus)
        self.scopePeer.currentIndexChanged.connect(self._load_selected_persona)
        layout.addStretch(1)
        self._refresh_sources()
        return page

    def _load_scope_options(self):
        platform = ("qq", "wechat")[self.sourceBox.currentIndex()]
        self._render_source_status()
        if not hasattr(self, "scopeStatus"):
            return
        current = self.scopePeer.currentIndex() - 1
        previous = self._scope_rows[current].get("profile_key") if 0 <= current < len(self._scope_rows) else None
        self._scope_rows = list(self._list_conversations(platform, self.scopeSearch.text().strip()))
        self.scopePeer.blockSignals(True)
        self.scopePeer.clear()
        self.scopePeer.addItem("请选择一个联系人或群" if self._scope_rows else "还没有可用会话，请连接来源后刷新")
        for row in self._scope_rows:
            self.scopePeer.addItem(str(row.get("title") or row.get("display_name")))
        restored = next((i + 1 for i, row in enumerate(self._scope_rows) if row.get("profile_key") == previous and previous), 0)
        self.scopePeer.setCurrentIndex(restored)
        self.scopePeer.blockSignals(False)
        self.scopeStatus.setText(f"已加载 {len(self._scope_rows)} 个匹配会话（仅列表，请选择一个对象）。" if self._scope_rows else "尚未找到匹配会话，请返回消息接入步骤按操作提示检查。")
        if hasattr(self, "nextButton"):
            self._update_scope_action()

    def _load_selected_persona(self, index):
        if index <= 0 or index > len(self._scope_rows):
            return
        row = self._scope_rows[index - 1]
        profile = settings.profile_of(row["title"], profile_key=row.get("profile_key"))
        persona = profile.get("persona") or settings.default_persona()
        self.sessionPersona.setCurrentIndex(next((i for i, p in enumerate(personas.PERSONAS) if p.id == persona), 0))
        self.sessionBackground.setText(profile.get("background") or "")
        self.sessionContext.setValue(settings.session_context(row.get("profile_key")))
        self.sessionAuto.setChecked(settings.session_auto(row.get("profile_key")))

    def _scope_payload(self):
        index = self.scopePeer.currentIndex() - 1
        if not 0 <= index < len(self._scope_rows):
            raise _SetupIssue("还没有选择聊天对象。请在上方下拉框选择一个联系人或群，然后继续。", "scopePeer")
        start = self.scopeFrom.date().toString("yyyy-MM-dd")
        end = self.scopeTo.date().toString("yyyy-MM-dd")
        try:
            date_bounds(start, end)
        except ValueError:
            raise _SetupIssue("开始日期不能晚于结束日期，请调整日期后继续。", "scopeFrom") from None
        row = self._scope_rows[index]
        platform = ("qq", "wechat")[self.sourceBox.currentIndex()]
        status = self._source_status()
        if not status.get(platform):
            raise _SetupIssue("所选应用尚未连接。请返回接入设置检查；已保存的密钥和偏好会保留。", source=True)
        if self.sessionAuto.isChecked() and not self.sessionListen.isChecked():
            raise _SetupIssue("自动生成需要接收新消息。请开启持续接收，或选择先用历史手动生成。", "sessionListen", history=True)
        if platform == "qq" and self.sessionListen.isChecked() and not status.get("qq_live") and not status.get("qq_window"):
            raise _SetupIssue("QQ 实时源未连接，暂时接收不到新消息。可点“先用已选历史继续”，之后再开启实时接收。", "sessionListen", history=True, source=True)
        return dict(title=row["title"], profile_key=row.get("profile_key"), platform=platform,
                    date_from=start, date_to=end, listen=self.sessionListen.isChecked(),
                    restore=self.sessionRestore.isChecked(),
                    auto=self.sessionAuto.isChecked(), context=self.sessionContext.value(),
                    persona=personas.PERSONAS[self.sessionPersona.currentIndex()].id,
                    background=self.sessionBackground.text().strip())

    def _build_finish(self) -> QWidget:
        page, layout = self._title("第 5 步 · 检查与开始", "配置好，直接进入会话",
                                  "点击完成会保存真实配置、选中对象并按确认的范围开始拉取，无需再去设置页重填。")
        self.summary = _label("", 14)
        layout.addWidget(self.summary)
        self.finishStatus = _label("", 12, ui.WARN)
        layout.addWidget(self.finishStatus)
        layout.addWidget(_label("首次拉取显示真实进度；历史为空时等待新消息。生成的回复由你确认发送。Android 安装版在手机本机单独完成授权和配置，无需保持 PC 开启。", 12, ui.MUTED))
        layout.addStretch(1)
        return page

    def _sync_footer(self) -> None:
        self.counter.setText(f"{self._index + 1} / {len(self._page_titles)}")
        for idx, seg in enumerate(getattr(self, "_step_dots", ())):
            bg = ui.ACCENT if idx <= self._index else ui.SURFACE
            seg.setStyleSheet(f"QFrame {{ background: {bg}; border: 1.5px solid {ui.LINE}; }}")
        self.progress.setText("配置中 · 完成后可直接使用；也可稍后继续")
        self.prevButton.setVisible(self._index > 0)
        self.skipButton.setVisible(self._index < len(self._page_titles) - 1)
        self.nextButton.setText("保存并开始使用" if self._index == len(self._page_titles) - 1 else "保存并下一步")
        self._update_scope_action()
        if self._index == len(self._page_titles) - 1:
            index = self.scopePeer.currentIndex() - 1
            target = self._scope_rows[index]["title"] if 0 <= index < len(self._scope_rows) else "未选择"
            self.summary.setText(f"模型：{'已配置' if settings.has_key() else '待填写密钥'}\n会话：{target}\n历史：{self.scopeFrom.text()} 至 {self.scopeTo.text()}\n参考：最近 {self.sessionContext.value()} 条\n人格：{self.sessionPersona.currentText()}\n新消息：{'持续接收' if self.sessionListen.isChecked() else '不监听'}\n生成：{'自动' if self.sessionAuto.isChecked() else '手动'}")

    def _update_scope_action(self, *_):
        if self._index != 4:
            return
        selected = 0 < self.scopePeer.currentIndex() <= len(self._scope_rows)
        self.nextButton.setText("下一步：确认配置" if selected else "选择一个聊天对象")
        self.progress.setText("已选择对象，可确认配置" if selected else "还需选择一个联系人或群")

    def _clear_validation(self, *_):
        self.validationNote.clear()
        self.validationNote.hide()
        self.recoveryRow.hide()

    def _show_issue(self, issue):
        self.validationNote.setText(str(issue))
        self.validationNote.show()
        history = bool(getattr(issue, "history", False))
        source = bool(getattr(issue, "source", False))
        self.historyContinueButton.setVisible(history)
        self.checkSourceButton.setVisible(source)
        self.recoveryRow.setVisible(history or source)
        field = getattr(self, getattr(issue, "field", "") or "", None)
        if field is not None and self._index in (4, 5):
            if self._index != 4:
                self._go_to_step(4, issue=issue)
            else:
                self._focus_issue_field(field)

    def _focus_issue_field(self, field):
        scroll = self.pages.currentWidget()
        scroll.ensureWidgetVisible(field, 20, 24)
        field.setFocus(Qt.OtherFocusReason)

    def _continue_with_history(self):
        self.sessionListen.setChecked(False)
        self.sessionAuto.setChecked(False)
        if self._index == len(self._page_titles) - 1:
            self._finish()
        else:
            self._step(1)

    def _go_to_step(self, target, *, issue=None):
        def swap():
            self._clear_validation()
            self._index = target
            self.pages.setCurrentIndex(target)
            self._sync_footer()
            if issue is not None:
                self._show_issue(issue)
            else:
                self._page_titles[target].setFocus(Qt.OtherFocusReason)
        self.transition.play(swap)

    def _step(self, delta: int) -> None:
        if delta > 0:
            if self._index == 2:
                if not self._save_key():
                    self.progress.setText("请在本页保存可用密钥；也可以选择稍后配置。")
                    self.keyEdit.setFocus()
                    return
            if self._index == 3:
                if not self._save_preferences():
                    self.progress.setText("偏好尚未保存，请检查本页错误。")
                    return
                self.scopeFrom.setDate(QDate.currentDate().addDays(-(self.rangeSpin.value() - 1)))
            if self._index == 4:
                try:
                    self._scope_payload()
                except ValueError as exc:
                    self._show_issue(exc)
                    return
            if self._index >= len(self._page_titles) - 1:
                self._finish()
                return
        target = max(0, min(len(self._page_titles) - 1, self._index + delta))
        if target == self._index:
            return
        self._go_to_step(target)

    def _finish(self) -> None:
        self.nextButton.setEnabled(False)
        try:
            if not settings.has_key():
                raise ValueError("模型密钥尚未配置，请返回模型步骤保存。")
            payload = self._scope_payload()
            if self._apply_session is None:
                raise ValueError("会话接入尚未就绪，请从助手主界面重新打开引导。")
            if self._apply_session(payload) is not True:
                raise ValueError("配置尚未应用，请检查消息来源后重试。")
            self._session_saved = True
            self._wechat_discovery_closed = True
            mark_seen()
            self.accept()
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else f"保存失败（{type(exc).__name__}），输入已保留，请重试。"
            self.finishStatus.setText(message)
            self._show_issue(exc if isinstance(exc, _SetupIssue) else ValueError(message))
        finally:
            self.nextButton.setEnabled(True)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        ui.paint_manga_canvas(painter, QRectF(self.rect()), draw_border=True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.transition.setGeometry(self.rect())
        self._page_titles[self._index].setFocus(Qt.OtherFocusReason)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.transition.setGeometry(self.rect())

    def closeEvent(self, event) -> None:
        self._wechat_discovery_closed = True
        mark_seen()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.close()
            return
        if isinstance(self.focusWidget(), (QLineEdit, QDateEdit, ComboBox)):
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key_Right:
            self._step(1)
            return
        if event.key() == Qt.Key_Left:
            self._step(-1)
            return
        super().keyPressEvent(event)
