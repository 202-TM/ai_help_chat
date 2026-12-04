# -*- coding: utf-8 -*-
"""首次启动操作指引。

只负责解释真实功能，不代替配置或生成。首次显示后写入本机 QSettings；
之后可从标题栏问号或设置页重新打开。
"""
from __future__ import annotations

import os

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)
from qfluentwidgets import ComboBox, HyperlinkButton, LineEdit, SwitchButton

from app import settings, ui_theme as ui
from app import activity, i18n
from app.i18n import LANGUAGES
from core import personas
from app.wechat_key_extract import discover_wechat_keys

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


def save_api_key(text: str) -> tuple[bool, str]:
    """Validate and persist one API key, same path as the settings dialog."""
    key = str(text or "").strip()
    if len(key) < MIN_KEY_LENGTH:
        return False, "Key 不完整，请粘贴完整的密钥后再保存。"
    try:
        settings.save(llm_key_text=key)
    except Exception as exc:
        return False, f"保存失败：{exc}"
    activity.log("配置", "模型 Key 已保存到本机环境变量（不显示内容）", level="success")
    return True, "已保存到本机环境变量，下一步可以直接生成回复。"


def _label(text: str, size: int = 14, color: str = ui.TEXT, bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    weight = "600" if bold else "400"
    label.setStyleSheet(f"QLabel {{ color: {color}; font-size: {size}px; font-weight: {weight}; }}")
    return label


def _card(parent: QWidget | None = None) -> QFrame:
    card = QFrame(parent)
    card.setObjectName("guideCard")
    card.setStyleSheet(
        f"QFrame#guideCard {{ background: {ui.SURFACE}; border: 1px solid {ui.LINE}; "
        f"border-radius: 10px; }}"
    )
    return card


class OnboardingDialog(QDialog):
    """六步操作指引；步骤切换沿用覆盖→交换→揭示的像素网格。"""

    def __init__(self, parent=None, *, on_open_settings=None, has_key: bool = False,
                 on_preferences_saved=None, on_wechat_connected=None):
        super().__init__(parent)
        self._on_open_settings = on_open_settings
        self._on_preferences_saved = on_preferences_saved
        self._on_wechat_connected = on_wechat_connected
        self._has_key = bool(has_key)
        self._index = 0
        self._page_titles: list[QLabel] = []
        self.setObjectName("onboardingDialog")
        self.setWindowTitle("操作指引")
        self.setWindowModality(Qt.ApplicationModal)
        self.setModal(False)
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setStyleSheet(
            f"QDialog#onboardingDialog {{ background: {ui.BG}; border: 1px solid {ui.LINE}; "
            f"border-radius: 14px; }}"
        )
        self.setMinimumSize(560, 520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        mark = QLabel("AI")
        mark.setAlignment(Qt.AlignCenter)
        mark.setFixedSize(38, 38)
        mark.setStyleSheet(
            f"QLabel {{ background: {ui.SURFACE_ACCENT}; color: {ui.RED_SOFT}; "
            f"border: 1px solid {ui.LINE_ACCENT}; border-radius: 8px; font-weight: 700; }}"
        )
        header.addWidget(mark)
        head_text = QVBoxLayout()
        head_text.setSpacing(1)
        head_text.addWidget(_label("操作指引", 20, ui.TEXT, True))
        head_text.addWidget(_label("第一次使用，按这六步就能跑通", 12, ui.MUTED))
        header.addLayout(head_text, 1)
        self.counter = _label("1 / 6", 12, ui.RED_SOFT, True)
        self.counter.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.counter)
        close = ui.make_button("icon", "×", self)
        close.setFixedSize(38, 38)
        close.setToolTip("关闭操作指引")
        close.setAccessibleName("关闭操作指引")
        close.clicked.connect(self.close)
        header.addWidget(close)
        outer.addLayout(header)

        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"QFrame {{ background: {ui.LINE}; border: none; }}")
        outer.addWidget(rule)

        self.pages = QStackedWidget(self)
        self.pages.addWidget(self._build_overview())
        self.pages.addWidget(self._build_wechat())
        self.pages.addWidget(self._build_api_key())
        self.pages.addWidget(self._build_preferences())
        self.pages.addWidget(self._build_scope())
        self.pages.addWidget(self._build_personas())
        self.pages.addWidget(self._build_finish())
        outer.addWidget(self.pages, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.skipButton = ui.make_button("ghost", "跳过", self)
        self.skipButton.clicked.connect(self.close)
        footer.addWidget(self.skipButton)
        self.progress = _label("", 11, ui.MUTED)
        footer.addWidget(self.progress, 1)
        self.prevButton = ui.make_button("secondary", "上一步", self)
        self.prevButton.clicked.connect(lambda: self._step(-1))
        footer.addWidget(self.prevButton)
        self.nextButton = ui.make_button("primary", "下一步", self)
        self.nextButton.clicked.connect(lambda: self._step(1))
        footer.addWidget(self.nextButton)
        outer.addLayout(footer)

        self.transition = ui.PixelTransition(self)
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
        layout.addWidget(_label(kicker, 11, ui.RED_SOFT, True))
        title_label = _label(title, 24, ui.TEXT, True)
        title_label.setFocusPolicy(Qt.StrongFocus)
        layout.addWidget(title_label)
        self._page_titles.append(title_label)
        layout.addWidget(_label(intro, 13, ui.TEXT_SOFT))
        return page, layout

    def _numbered(self, layout: QVBoxLayout, rows: list[tuple[str, str]]) -> None:
        for number, (head, body) in enumerate(rows, 1):
            card = _card()
            box = QHBoxLayout(card)
            box.setContentsMargins(12, 10, 12, 10)
            box.setSpacing(10)
            badge = QLabel(str(number))
            badge.setAlignment(Qt.AlignCenter)
            badge.setFixedSize(24, 24)
            badge.setStyleSheet(
                f"QLabel {{ background: {ui.RED_DEEP}; color: {ui.RED_SOFT}; "
                f"border: 1px solid {ui.LINE_ACCENT}; border-radius: 12px; font-weight: 600; }}"
            )
            box.addWidget(badge, 0, Qt.AlignTop)
            text = QVBoxLayout()
            text.setSpacing(2)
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
            step.setMinimumHeight(58)
            step.setStyleSheet(
                f"QLabel {{ background: {ui.SURFACE_RAISED}; color: {ui.TEXT_SOFT}; "
                f"border: 1px solid {ui.LINE}; border-radius: 8px; padding: 8px; }}"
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
        page, layout = self._title(
            "第 1 步 · 微信",
            "一键接入微信会话",
            "首次使用保持微信登录，点击一次“连接微信”即可自动提取本机密钥，无需安装 Moect。",
        )
        self._numbered(layout, [
            ("保持电脑微信登录", "请先登录 Windows 微信 4.x，再继续下一步。"),
            ("点击“连接微信”", "程序只读扫描微信进程并校验密钥，不写微信进程、不发送数据。"),
            ("等待列表刷新", "密钥会缓存到本机，微信会话列表随后自动载入。"),
        ])
        row = QHBoxLayout()
        row.setSpacing(8)
        self.wechatCheckButton = ui.make_button("primary", "连接微信", self)
        self.wechatCheckButton.clicked.connect(self._check_wechat_connected)
        row.addWidget(self.wechatCheckButton)
        layout.addLayout(row)
        self.wechatStatus = _label("点击“连接微信”自动完成本机密钥提取。", 12, ui.MUTED)
        layout.addWidget(self.wechatStatus)
        layout.addStretch(1)
        return page

    def _check_wechat_connected(self) -> None:
        self.wechatCheckButton.setEnabled(False)
        self.wechatStatus.setText("正在从微信进程提取并校验密钥…")
        self.wechatStatus.setStyleSheet(
            f"QLabel {{ color: {ui.TEXT_SOFT}; font-size: 12px; font-weight: 400; }}"
        )
        from PySide6.QtCore import QThreadPool, QRunnable

        dialog = self

        class _DiscoveryRunnable(QRunnable):
            def run(self):
                try:
                    result = discover_wechat_keys()
                except Exception as exc:
                    class _Failed:
                        ok = False
                        reason = f"密钥提取失败：{exc}"
                        keys = None
                        account = ""
                    result = _Failed()
                dialog._on_wechat_discovery(result)

        QThreadPool.globalInstance().start(_DiscoveryRunnable())

    def _on_wechat_discovery(self, result) -> None:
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
        archive_root.mkdir(parents=True, exist_ok=True)
        (archive_root / "keys.json").write_text(
            json.dumps(result.keys, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        connected = bool(self._on_wechat_connected()) if self._on_wechat_connected else False
        self.wechatCheckButton.setEnabled(True)
        self.wechatStatus.setText(
            "微信密钥已保存，会话列表正在载入。" if connected
            else "微信密钥已保存，但会话列表刷新失败。"
        )
        self.wechatStatus.setStyleSheet(
            f"QLabel {{ color: {ui.OK if connected else ui.WARN}; font-size: 12px; font-weight: 400; }}"
        )
        activity.log("微信", "本机密钥提取成功并已缓存", level="success")

    def _build_api_key(self) -> QWidget:
        page, layout = self._title(
            "第 2 步 · 模型",
            "配置 DeepSeek API Key",
            "只需要一把起草 Key；程序用它同时完成判断和起草。",
        )
        layout.setSpacing(8)
        self._numbered(layout, [
            ("打开 DeepSeek 控制台", "登录后创建 API Key，复制以 sk- 开头的密钥。"),
            ("粘贴到本页输入框", "直接填在下面的输入框，点“保存 Key”立即生效，不用再进设置页。"),
            ("只需要这一把 Key", "判断和起草共用同一来源，不需要再配置第二个服务。"),
        ])
        link = HyperlinkButton("打开 DeepSeek API Keys", "https://platform.deepseek.com/api_keys", self)
        layout.addWidget(link, 0, Qt.AlignLeft)

        form = _card()
        box = QVBoxLayout(form)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        box.addWidget(_label("把 Key 粘贴到这里，保存后立即生效", 13, ui.TEXT, True))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.keyEdit = LineEdit(form)
        self.keyEdit.setEchoMode(QLineEdit.Password)
        self.keyEdit.setPlaceholderText("sk-...")
        self.keyEdit.setClearButtonEnabled(True)
        self.keyEdit.setAccessibleName("DeepSeek API Key")
        row.addWidget(self.keyEdit, 1)
        self.keySaveButton = ui.make_button("primary", "保存 Key", form)
        self.keySaveButton.clicked.connect(self._save_key)
        row.addWidget(self.keySaveButton)
        box.addLayout(row)
        self.keyStatus = _label(
            "当前已配置 Key，粘贴新的可覆盖。" if self._has_key
            else "Key 只写入本机环境变量，不进入 config.json、聊天记录或日志。",
            12, ui.MUTED,
        )
        box.addWidget(self.keyStatus)
        layout.addWidget(form)

        note = _label(
            "如果使用其他 OpenAI / Anthropic 兼容服务，在设置里选“自定义来源”，填写 Base URL、模型 id 和对应 Key。",
            12, ui.MUTED,
        )
        layout.addWidget(note)
        layout.addWidget(_label(
            "也可以先在手机归档页保存 Key，电脑会自动复用。",
            12, ui.MUTED,
        ))
        layout.addStretch(1)
        return page

    def _save_key(self) -> None:
        ok, message = save_api_key(self.keyEdit.text())
        self.keyStatus.setText(message)
        self.keyStatus.setStyleSheet(
            f"QLabel {{ color: {ui.OK if ok else ui.ERR}; font-size: 12px; font-weight: 400; }}"
        )
        if ok:
            self._has_key = settings.has_key()
            self.keyEdit.clear()
            self._sync_footer()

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
            self.personaBox.addItem(f"{persona.label} · {persona.description}")
        persona_index = next(
            (i for i, persona in enumerate(personas.PERSONAS)
             if persona.id == settings.default_persona()),
            0,
        )
        self.personaBox.setCurrentIndex(persona_index)
        box.addWidget(self.personaBox)

        box.addWidget(_label("参考上下文条数（3–30）", 12, ui.TEXT, True))
        self.contextSpin = QSpinBox(form)
        self.contextSpin.setRange(3, 30)
        self.contextSpin.setValue(settings.context())
        self.contextSpin.setSuffix(" 条")
        box.addWidget(self.contextSpin)

        box.addWidget(_label("默认拉取天数", 12, ui.TEXT, True))
        self.rangeSpin = QSpinBox(form)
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
            return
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

    def _build_scope(self) -> QWidget:
        page, layout = self._title(
            "第 4 步 · 范围",
            "只拉取你选中的会话",
            "微信和 QQ 归档默认不会预读其他会话正文。",
        )
        self._numbered(layout, [
            ("找到联系人或群", "在首页搜索框输入备注、昵称、拼音、QQ 号或群名。"),
            ("设置起止日期", "日期按北京时间自然日计算，结束日期包含当天；开始日期不能晚于结束日期。"),
            ("点击“拉取所选会话”", "只读取该会话在范围内的记录，并清空上一位联系人的缓存。"),
            ("再生成回复", "候选只使用当前会话的最近上下文，不会把其他聊天混进来。"),
        ])
        callout = _card()
        box = QVBoxLayout(callout)
        box.setContentsMargins(14, 12, 14, 12)
        box.addWidget(_label("为什么只显示 45 条？", 13, ui.TEXT, True))
        box.addWidget(_label(
            "单次拉取最多展示 45 条，日常生成只使用“参考上下文”设定的 3–30 条。"
            "这是为了控制界面延迟和模型费用，不代表数据库只有这些记录。",
            12, ui.MUTED,
        ))
        layout.addWidget(callout)
        layout.addStretch(1)
        return page

    def _build_personas(self) -> QWidget:
        page, layout = self._title(
            "第 5 步 · 人格",
            "为每个会话选择说话方式",
            "人格只改变语气和表达，不改变事实、安全边界、候选数量或输出结构。",
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for index, persona in enumerate(personas.PERSONAS):
            card = _card()
            card.setToolTip("、".join(persona.scenes))
            box = QVBoxLayout(card)
            box.setContentsMargins(10, 8, 10, 8)
            box.setSpacing(3)
            box.addWidget(_label(persona.label, 13, ui.RED_SOFT if index == 0 else ui.TEXT, True))
            box.addWidget(_label(persona.description, 11, ui.MUTED))
            grid.addWidget(card, index // 2, index % 2)
        layout.addLayout(grid)
        note = _label(
            "首页“对象设定 > 编辑设定”里可切换人格，并填写关系、背景和口吻。"
            "“恋爱暧昧”只用于明确的恋爱或暧昧关系；其他场景请保持自然本音或正式得体。",
            12, ui.MUTED,
        )
        layout.addWidget(note)
        layout.addStretch(1)
        return page

    def _build_finish(self) -> QWidget:
        page, layout = self._title(
            "第 6 步 · 生成",
            "生成候选，确认后再发送",
            "助手不会按回车、不会点发送，也不会碰转账或红包。",
        )
        self._numbered(layout, [
            ("点“立即生成建议”", "根据当前会话最近上下文和人格，生成 3 条不同长短的候选。"),
            ("选一条填入", "点“填入”只写入聊天输入框或复制到剪贴板，发送前请自己检查。"),
            ("手机端也能直接生成", "手机和电脑连同一个局域网后，手机归档页同样可以保存 Key、选择范围和人格并生成候选。"),
            ("需要时随时重开", "以后点标题栏问号，或在设置页点“重新查看操作指南”。"),
        ])
        callout = _card()
        box = QVBoxLayout(callout)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(4)
        box.addWidget(_label("手机访问提示", 13, ui.TEXT, True))
        box.addWidget(_label(
            "在归档服务的 config.json 中设置 lan_access=true，重启服务后，"
            "让手机和电脑连同一个 Wi-Fi。\n"
            "打开 http://电脑局域网IP:6296/?token=页面令牌\n"
            "手机保存的 Key、范围和人格会与电脑共用；电脑本机单独配置 Key 时以电脑为准。"
            "只在可信网络临时开启。",
            12, ui.MUTED,
        ))
        layout.addWidget(callout)
        layout.addStretch(1)
        return page

    def _sync_footer(self) -> None:
        self.counter.setText(f"{self._index + 1} / {len(self._page_titles)}")
        self.progress.setText("首次启动只自动显示一次，可在标题栏问号重新打开")
        self.prevButton.setVisible(self._index > 0)
        self.skipButton.setVisible(self._index < len(self._page_titles) - 1)
        if self._index == len(self._page_titles) - 1:
            self.nextButton.setText("完成" if self._has_key else "去配置 API Key")
        else:
            self.nextButton.setText("下一步")

    def _step(self, delta: int) -> None:
        if delta > 0 and self._index >= len(self._page_titles) - 1:
            self._finish()
            return
        target = max(0, min(len(self._page_titles) - 1, self._index + delta))
        if target == self._index:
            return

        def swap() -> None:
            self._index = target
            self.pages.setCurrentIndex(target)
            self._sync_footer()
            self._page_titles[target].setFocus(Qt.OtherFocusReason)

        self.transition.play(swap)

    def _finish(self) -> None:
        mark_seen()
        self.accept()
        if not self._has_key and self._on_open_settings:
            self._on_open_settings()

    def showEvent(self, event) -> None:
        mark_seen()
        super().showEvent(event)
        self.transition.setGeometry(self.rect())
        self._page_titles[self._index].setFocus(Qt.OtherFocusReason)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.transition.setGeometry(self.rect())

    def closeEvent(self, event) -> None:
        mark_seen()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.close()
            return
        if event.key() == Qt.Key_Right:
            self._step(1)
            return
        if event.key() == Qt.Key_Left:
            self._step(-1)
            return
        super().keyPressEvent(event)
