"""Explicit transfer of the selected conversation; never starts a receiver implicitly."""
import ipaddress
import json
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QDialog, QLabel, QLineEdit, QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget

from app import ui_theme as ui
from app.lan_exchange import Exchange
from core.session_transfer import normalize_packet


class SessionShareDialog(QDialog):
    def __init__(self, pane):
        super().__init__(pane)
        self.pane, self.exchange, self.pending = pane, None, None
        self.keep = None
        self.target = pane.profile_key_for(pane._active_title)
        self.setWindowTitle('共享会话与配置')
        self.resize(560, 720)
        layout = QVBoxLayout(self)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        body = QVBoxLayout(content)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        title = QLabel('只共享当前选中的一段会话')
        title.setWordWrap(True)
        body.addWidget(title)
        note = QLabel('传输日期、人格、关系、风格和最多 500 条已读取文字；不包含密钥、图片或其他会话。接收端确认后应用，并暂停监听与自动生成。')
        note.setWordWrap(True)
        body.addWidget(note)
        bridge_note = QLabel('手机粘贴配对链接后，可按当前联系人在电脑已拉取过的历史中补齐上下文。只传该会话，不覆盖手机的监听与自动生成设置。')
        bridge_note.setWordWrap(True)
        body.addWidget(bridge_note)
        self.ip = QComboBox()
        self.ip.setAccessibleName('电脑局域网地址')
        entries = []
        for interface in QNetworkInterface.allInterfaces():
            if not interface.flags() & QNetworkInterface.InterfaceFlag.IsUp:
                continue
            label = interface.humanReadableName()
            virtual = any(word in label.lower() for word in ('virtual', 'vethernet', 'vmware', 'vpn', 'tailscale', 'wireguard', 'loopback'))
            for entry in interface.addressEntries():
                address = entry.ip().toString()
                try:
                    ip = ipaddress.IPv4Address(address)
                    if any(ip in ipaddress.IPv4Network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
                        entries.append((virtual, label, address))
                except ipaddress.AddressValueError:
                    pass
        for _, label, address in sorted(entries):
            self.ip.addItem(f'{label} · {address}', address)
        body.addWidget(self.ip)
        self.start = ui.make_button('primary', '启用局域网共享与历史同步')
        self.start.clicked.connect(self.enable)
        body.addWidget(self.start)
        self.link = QLineEdit()
        self.link.setReadOnly(True)
        self.link.setAccessibleName('手机配对链接')
        self.link.setPlaceholderText('启用后生成；首次连接需在 1 小时内完成')
        body.addWidget(self.link)
        self.keep = QCheckBox('关闭本窗口后继续允许手机按联系人同步历史（退出电脑端即停止）')
        self.keep.setChecked(True)
        body.addWidget(self.keep)
        existing = getattr(self.pane, '_history_exchange', None)
        if existing is not None and time.monotonic() <= existing.expires:
            self.exchange = existing
            if self.ip.count():
                self.link.setText(existing.link(self.ip.currentData()))
        copy_link = ui.make_button('secondary', '复制链接，粘贴到手机「接入与设置」')
        copy_link.clicked.connect(lambda: self.link.text() and QApplication.clipboard().setText(self.link.text()))
        body.addWidget(copy_link)
        disconnect = ui.make_button('danger', '断开并使当前链接失效')
        disconnect.clicked.connect(self.disconnect)
        body.addWidget(disconnect)
        self.status = QLabel('尚未共享。请确保两端连接同一局域网；若系统询问，请只允许专用网络。')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self.status)
        if self.exchange:
            self.status.setText('持续同步仍在运行；手机可按当前联系人拉取电脑已保存的历史。点“断开并使当前链接失效”才会停止。')
        self.text = QPlainTextEdit()
        self.text.setAccessibleName('导入导出的会话 JSON')
        self.text.setPlaceholderText('也可粘贴另一端导出的会话 JSON，无需局域网连接。')
        self.text.setMinimumHeight(140)
        body.addWidget(self.text)
        export = ui.make_button('secondary', '导出当前会话到下方文本框')
        export.clicked.connect(self.export)
        body.addWidget(export)
        preview = ui.make_button('secondary', '预览粘贴的会话')
        preview.clicked.connect(self.preview)
        body.addWidget(preview)
        self.summary = QLabel('等待接收内容')
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self.summary)
        self.confirm = QCheckBox('已核对来源与接收对象，允许应用并暂停其监听')
        body.addWidget(self.confirm)
        self.apply = ui.make_button('primary', '确认应用到当前选中的会话')
        self.apply.clicked.connect(self.accept_packet)
        self.apply.setEnabled(False)
        body.addWidget(self.apply)
        close = ui.make_button('ghost', '关闭')
        close.clicked.connect(self.reject)
        layout.addWidget(close)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.poll)
        self.timer.start()

    def current(self):
        if not self.target or self.target != self.pane.profile_key_for(self.pane._active_title):
            raise ValueError('接收对象已变化，请关闭后重新打开共享窗口')

    def enable(self):
        try:
            self.current()
            if not self.ip.currentText():
                raise ValueError('未找到局域网地址，请先连接 Wi-Fi 或有线局域网')
            packet = self.pane.transfer_packet()
            self.disconnect()
            self.exchange = Exchange(packet, provider=self.pane.history_packet,
                                     catalog=self.pane.history_catalog, pair_ttl=3600, session_ttl=86400)
            self.pane._history_exchange = self.exchange
            self.link.setText(self.exchange.link(self.ip.currentData()))
            self.status.setText('已开启持续同步；手机可获取所选会话快照，也可按联系人拉取电脑已保存的历史。首次配对需在 1 小时内完成；连接后最多保留 24 小时。')
        except Exception as error:
            self.status.setText(str(error) if isinstance(error, ValueError) else '无法开启共享，请检查本机网络或稍后重试')

    def disconnect(self):
        existing = getattr(self.pane, '_history_exchange', None)
        exchange = self.exchange
        self.exchange = None
        if exchange:
            exchange.close()
        if existing is not None and (exchange is None or existing is exchange):
            self.pane._history_exchange = None
        self.link.clear()
        self.status.setText('已断开；原配对链接已失效。')

    def export(self):
        try:
            self.current()
            self.text.setPlainText(json.dumps(self.pane.transfer_packet(), ensure_ascii=False, indent=2))
            self.status.setText('已导出当前会话；下方文本包含聊天隐私，请谨慎保存或分享。')
        except Exception as error:
            self.status.setText(str(error) if isinstance(error, ValueError) else '导出失败，请先确认已选中会话及范围')

    def set_preview(self, packet):
        self.current()
        self.pending = normalize_packet(packet)
        source = self.pending['session']
        target = self.pane.display_name_for(self.pane._active_title)
        self.summary.setText(f"来源：{source['platform']} · {source['name']}\n{source['date_from']} 至 {source['date_to']}，{len(self.pending['messages'])} 条\n接收对象：{target}\n不会自动发送或生成；请核对是否同一个人或群。")
        self.confirm.setChecked(False)
        self.apply.setEnabled(True)

    def preview(self):
        try:
            raw = self.text.toPlainText()
            if len(raw.encode()) > 1024*1024:
                raise ValueError('单次文件最大 1 MB')
            self.set_preview(json.loads(raw))
        except (ValueError, TypeError, KeyError):
            self.pending = None
            self.apply.setEnabled(False)
            self.status.setText('无法预览，请检查会话格式、日期和消息内容')

    def accept_packet(self):
        try:
            self.current()
            if not self.confirm.isChecked() or self.pending is None:
                raise ValueError('请先预览并勾选确认接收对象')
            self.pane.apply_transfer(self.pending, self.target)
            self.pending = None
            self.apply.setEnabled(False)
            self.confirm.setChecked(False)
            self.status.setText('已应用；监听与自动生成已暂停。关闭本窗口后检查范围，再按需开启。')
        except Exception as error:
            self.status.setText(str(error) if isinstance(error, ValueError) else '导入未完成，请检查本地存储后重试')

    def poll(self):
        if not self.exchange:
            return
        if time.monotonic() > self.exchange.expires:
            self.disconnect()
            self.status.setText('共享已过期；需要继续时请重新启用')
            return
        with self.exchange.lock:
            pending = self.exchange.pending
            if pending and self.pending is None:
                self.exchange.pending = None
            else:
                pending = None
        if pending:
            try:
                self.set_preview(pending)
                self.status.setText('手机发来一份会话，核对下方预览后确认。尚未应用。')
            except ValueError as error:
                self.status.setText(str(error))

    def done(self, result):
        self.timer.stop()
        if not (self.exchange and self.keep is not None and self.keep.isChecked()):
            self.disconnect()
        super().done(result)
