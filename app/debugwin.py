# -*- coding: utf-8 -*-
"""识别调试窗：把子进程送来的帧和每个 OCR 框按分类画出来，看识别到底哪儿错了。
帧只在内存里画（QImage 拿 bytes 建），不存图、不进日志。"""
from datetime import datetime

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from app.i18n import T
from app import ui_theme as ui

# (kind, 画框的色, 色的中文, 这类是什么)：跟设置页那条提示一个口径
_KINDS = (("me", "#0F766E", "绿", "我"), ("her", "#2563EB", "蓝", "对方"),
          ("gray", "#78716C", "灰", "过滤掉的灰字"), ("name", "#D97706", "橙", "当成发言人名"),
          ("image", "#DC2626", "红", "当成图片丢掉"), ("tiny", "#CA8A04", "黄", "小字丢掉"))
_COLOR = {k: c for k, c, _, _ in _KINDS}
_NAME = {k: n for k, _, _, n in _KINDS}
_AREA = "#2563EB"  # 消息区
_HEAD = "#7C3AED"  # 头部（会话名那条）


class _Canvas(QWidget):
    """左边那块画布：整帧等比缩放铺满，再按同一个倍率把各种框套上去。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.img = None
        self.pkt = None
        self.setMinimumSize(320, 240)
        ui.theme_bus().changed.connect(self.update)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(ui.CANVAS_BG))
        if self.img is None:
            p.setPen(QColor(ui.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter,
                       T("等待画面…") + "\n" + T("开着采集，聊天窗口有动静就会有帧"))
            return
        s = min(self.width() / self.img.width(), self.height() / self.img.height())
        w, h = self.img.width() * s, self.img.height() * s
        ox, oy = (self.width() - w) / 2, (self.height() - h) / 2
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(ox, oy, w, h), self.img)
        k = self.pkt.get("scale", 1) or 1
        f = lambda x, y: (ox + x * s / k, oy + y * s / k)
        area = self.pkt.get("area")
        if not area:
            p.setPen(QColor(ui.ERR))
            p.drawText(QRectF(ox, oy, w, 30), Qt.AlignCenter, T("认不出消息区"))
            return
        x0, y0, x1, y1 = area
        p.setPen(QPen(QColor(_HEAD), 1))
        p.drawRect(QRectF(*f(x0, self.pkt.get("pane_top", 0)),
                          (x1 - x0) * s / k, (y0 - self.pkt.get("pane_top", 0)) * s / k))
        p.setPen(QPen(QColor(_AREA), 2))
        p.drawRect(QRectF(*f(x0, y0), (x1 - x0) * s / k, (y1 - y0) * s / k))
        tag = QFont(self.font())
        tag.setPointSizeF(7.5)
        p.setFont(tag)
        fm = QFontMetricsF(tag)
        for bx0, by0, bx1, by1, kind, _text in self.pkt.get("boxes", ()):
            color = QColor(_COLOR.get(kind, "#ffffff"))
            p.setPen(QPen(color, 2))
            left, top = f(x0 + bx0, y0 + by0)
            p.drawRect(QRectF(left, top, (bx1 - bx0) * s / k, (by1 - by0) * s / k))
            label = QRectF(left, top - 12, fm.horizontalAdvance(kind) + 6, 12)
            p.fillRect(label, color)
            p.setPen(QColor("#ffffff"))
            p.drawText(label, Qt.AlignCenter, kind)


class DebugWindow(QWidget):
    """独立小窗，Qt.Tool 不占任务栏。show_packet() 喂一帧就重画一次；关窗回调把设置里的开关拨回去。"""

    def __init__(self, on_close=None):
        super().__init__()
        self.on_close = on_close
        self.setWindowFlags(Qt.Tool)
        self.resize(900, 650)
        self.setObjectName("debugWindow")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 10)
        outer.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.canvas = _Canvas(self)
        row.addWidget(self.canvas, 1)
        self.info = QPlainTextEdit(self)
        self.info.setReadOnly(True)
        self.info.setFixedWidth(300)
        row.addWidget(self.info)
        outer.addLayout(row)
        self.status = QLabel(self)
        outer.addWidget(self.status)
        self._apply_theme_styles()
        ui.theme_bus().changed.connect(self._apply_theme_styles)
        self.retranslate()

    def _apply_theme_styles(self, *_args):
        self.setStyleSheet(f"QWidget#debugWindow {{ background: {ui.BG}; }}")
        self.info.setStyleSheet(
            f"QPlainTextEdit {{ background: {ui.SURFACE}; color: {ui.TEXT};"
            f" border: 2px solid {ui.LINE}; border-radius: 0px; padding: 8px; }}"
        )
        self.status.setStyleSheet(f"color: {ui.MUTED}; font-size: 12px;")

    def show_packet(self, pkt):
        self.canvas.img = QImage(pkt["rgb"], pkt["w"], pkt["h"], pkt["w"] * 3,
                                 QImage.Format_RGB888).copy()
        self.canvas.pkt = pkt
        self.canvas.update()
        self._show_packet_text(pkt)

    def retranslate(self):
        self.setWindowTitle(T("识别调试"))
        vertical = self.info.verticalScrollBar().value()
        horizontal = self.info.horizontalScrollBar().value()
        if self.canvas.pkt is None:
            self.info.setPlainText(_legend())
            self.status.setText(T("最近一帧 —— · 等待中…"))
        else:
            self._show_packet_text(self.canvas.pkt)
        self.info.verticalScrollBar().setValue(vertical)
        self.info.horizontalScrollBar().setValue(horizontal)
        self.canvas.update()

    def _show_packet_text(self, pkt):
        area = pkt.get("area")
        counts = {}
        for b in pkt.get("boxes", ()):
            counts[b[4]] = counts.get(b[4], 0) + 1
        text = [
            T("会话：{title}").format(title=pkt.get("title") or T("（未识别）")),
            T("消息区：{area}").format(
                area=f"x {area[0]}–{area[2]} · y {area[1]}–{area[3]}" if area else T("认不出消息区")),
            T("头部顶：y {top}").format(top=pkt.get("pane_top", 0)),
            T("OCR 耗时：{elapsed} ms").format(elapsed=pkt.get("ocr_ms", 0)),
            T("帧：{width}×{height}（原帧缩了 1/{scale} 再过队列）").format(
                width=pkt["w"], height=pkt["h"], scale=pkt.get("scale", 1)),
            T("框：{counts}").format(
                counts="、".join(f"{T(_NAME.get(k, k))} {v}" for k, v in counts.items()) or T("无")),
            "",
            T("本帧 {count} 行").format(count=len(pkt.get("lines", ()))),
        ]
        for who, name, line in pkt.get("lines", ()):
            text.append(f"{who}({name})：{line}" if name else f"{who}：{line}")
        text += ["", _legend()]
        self.info.setPlainText("\n".join(text))
        stamp = datetime.fromtimestamp(pkt.get("ts") or 0).strftime("%H:%M:%S")
        self.status.setText(T("最近一帧 {stamp} · 共 {count} 个框").format(
            stamp=stamp, count=len(pkt.get("boxes", ()))))

    def closeEvent(self, event):
        if self.on_close:
            self.on_close()
        super().closeEvent(event)


def _legend():
    return (T("图例（蓝粗框 = 消息区，紫细框 = 头部会话名）") + "\n"
            + "\n".join(f"  {T(word)} = {T(what)}（{k}）" for k, _, word, what in _KINDS))
