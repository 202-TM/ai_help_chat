"""In-window coachmarks anchored to the live controls of the assistant."""
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygon
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLayout, QScrollArea, QVBoxLayout, QWidget,
)

from app import ui_theme as ui


@dataclass(frozen=True)
class TourStep:
    key: str
    title: str
    body: str
    targets: Callable[[], list[QWidget]]
    badge: str = ""
    action_label: str = ""
    on_action: Callable[[], None] | None = None


class SpotlightTourOverlay(QWidget):
    def __init__(self, host: QWidget, steps_provider: Callable[[], list[TourStep]],
                 *, on_finish: Callable[[], None] | None = None):
        super().__init__(host)
        self.hide()
        self.setAttribute(Qt.WA_NoMousePropagation)
        self._provider = steps_provider
        self._on_finish = on_finish
        self._steps = []
        self._index = 0
        self._watched = set()
        self._scroll_positions = {}
        self._sync = QTimer(self, singleShot=True)
        self._sync.timeout.connect(self.sync_geometry)
        host.installEventFilter(self)

        self._card = QWidget(self)
        self._card.installEventFilter(self)
        layout = QVBoxLayout(self._card)
        layout.setSizeConstraint(QLayout.SetNoConstraint)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(7)
        head = QHBoxLayout()
        head.setSpacing(6)
        self._counter = QLabel()
        self._title = QLabel()
        self._title.setWordWrap(True)
        self._skip = ui.make_button("ghost", "跳过")
        head.addWidget(self._counter)
        head.addWidget(self._title, 1)
        head.addWidget(self._skip)
        layout.addLayout(head)
        self._body = QLabel()
        self._badgeLabel = QLabel()
        for label in (self._body, self._badgeLabel):
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            layout.addWidget(label)
        actions = QHBoxLayout()
        actions.setSpacing(4)
        self._prev = ui.make_button("secondary", "上一步")
        self._action = ui.make_button("secondary")
        self._next = ui.make_button("primary", "下一步")
        actions.addWidget(self._prev)
        actions.addStretch()
        actions.addWidget(self._action)
        actions.addWidget(self._next)
        layout.addLayout(actions)
        self._buttons = (self._skip, self._prev, self._action, self._next)
        for button in self._buttons:
            button.installEventFilter(self)
        self._skip.clicked.connect(self.finish)
        self._prev.clicked.connect(self.prev_step)
        self._next.clicked.connect(self.next_step)
        self._action.clicked.connect(self._run_action)
        ui.theme_bus().changed.connect(self._theme)
        self._theme()

    def _theme(self):
        self._counter.setStyleSheet(f"background:{ui.GOLD_BG};color:{ui.TEXT};"
                                    "font-size:12px;font-weight:800;padding:3px 6px")
        self._title.setStyleSheet(f"color:{ui.TEXT};font-size:14px;font-weight:800")
        self._body.setStyleSheet(f"color:{ui.TEXT};font-size:13px")
        self._badgeLabel.setStyleSheet(f"color:{ui.TEXT};background:{ui.SURFACE_RAISED};"
                                       f"border-left:4px solid {ui.ACCENT};padding:4px;font-size:12px;"
                                       "font-family:'Segoe UI Symbol','Microsoft YaHei UI'")
        if self._steps:
            self._sync.start(0)

    def start(self, step_index: int = 0) -> None:
        self.finish(mark_complete=False)
        self._steps = self._provider()
        if not self._steps:
            return
        self._index = max(0, min(step_index, len(self._steps) - 1))
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self._render()

    def finish(self, *, mark_complete: bool = True) -> None:
        if not self._steps:
            return
        self._steps = []
        self._sync.stop()
        for widget in self._watched:
            widget.removeEventFilter(self)
        self._watched.clear()
        for bar, value in self._scroll_positions.items():
            bar.setValue(value)
        self._scroll_positions.clear()
        self.hide()
        if mark_complete and self._on_finish:
            self._on_finish()

    def _run_action(self):
        action = self._steps[self._index].on_action
        if action:
            self.finish()
            action()

    def next_step(self) -> None:
        if self._index + 1 >= len(self._steps):
            self.finish()
        else:
            self._index += 1
            self._render()

    def prev_step(self) -> None:
        if self._steps and self._index:
            self._index -= 1
            self._render()

    def _render(self):
        step = self._steps[self._index]
        self._counter.setText(f"{self._index + 1} / {len(self._steps)}")
        self._title.setText(step.title)
        self._body.setText(step.body)
        self._badgeLabel.setText(step.badge)
        self._badgeLabel.setVisible(bool(step.badge))
        self._prev.setVisible(self._index > 0)
        self._action.setText(step.action_label)
        self._action.setVisible(bool(step.action_label and step.on_action))
        self._next.setText("开始使用" if self._index == len(self._steps) - 1 else "下一步")
        self._next.setFocus(Qt.TabFocusReason)
        self.sync_geometry()

    def eventFilter(self, obj, event):
        if self._steps:
            if obj == self._card and event.type() == QEvent.LayoutRequest:
                self._place_card()
            elif obj in self._watched or obj == self.parentWidget():
                if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide):
                    # Keep the bubble and painted cutout on the same layout frame.
                    # Defer only the scroll adjustment until Qt finishes its layout.
                    self._place_card()
                    if not self._sync.isActive():
                        self._sync.start(0)
            elif obj in self._buttons and event.type() == QEvent.KeyPress:
                return self._key(event)
        return super().eventFilter(obj, event)

    def _key(self, event):
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Right):
            self.next_step()
        elif key == Qt.Key_Left:
            self.prev_step()
        elif key == Qt.Key_Escape:
            self.finish()
        elif key in (Qt.Key_Tab, Qt.Key_Backtab):
            buttons = [b for b in self._buttons if b.isVisible()]
            index = buttons.index(self.focusWidget()) if self.focusWidget() in buttons else 0
            back = key == Qt.Key_Backtab or event.modifiers() & Qt.ShiftModifier
            buttons[(index + (-1 if back else 1)) % len(buttons)].setFocus(Qt.TabFocusReason)
        else:
            return False
        return True

    def keyPressEvent(self, event):
        if not self._key(event):
            super().keyPressEvent(event)

    def _targets(self):
        if not self._steps:
            return []
        return [w for w in self._steps[self._index].targets() if w.isVisible()]

    @staticmethod
    def _bounds(widgets, host):
        rect = QRect()
        for widget in widgets:
            rect = rect.united(QRect(widget.mapTo(host, QPoint()), widget.size()))
        return rect.adjusted(-6, -6, 6, 6) if not rect.isEmpty() else QRect()

    def current_target_rect(self) -> QRect:
        return self._bounds(self._targets(), self.parentWidget()).intersected(self.rect())

    def sync_geometry(self) -> None:
        self.setGeometry(self.parentWidget().rect())
        if not self._steps:
            return
        targets = self._targets()
        # The home page scrolls independently of the window. Track its layout
        # even when a feed update moves the target without resizing the host.
        parents = set()
        for widget in self._steps[self._index].targets():
            while widget and widget != self.parentWidget():
                parents.add(widget)
                widget = widget.parentWidget()
        for widget in self._watched - parents:
            widget.removeEventFilter(self)
        for widget in parents - self._watched:
            widget.installEventFilter(self)
        self._watched = parents
        for area in parents:
            if isinstance(area, QScrollArea) and targets:
                rect = self._bounds(targets, area.widget())
                bar = area.verticalScrollBar()
                self._scroll_positions.setdefault(bar, bar.value())
                bar.setValue(rect.top() - 4)

        self._place_card()

    def _place_card(self):
        hole = self.current_target_rect()
        margin = 14
        w = min(340, max(1, self.width() - 32))
        layout = self._card.layout()
        spacing = 4 if self.height() < 400 else 7
        if layout.spacing() != spacing:
            layout.setSpacing(spacing)
        # A cached heightForWidth on the parent layout can still describe the
        # previous step when the title wraps or the badge changes visibility.
        # Measure the rows at the actual text width, including the button hints.
        padding = layout.contentsMargins()
        inner = w - padding.left() - padding.right()
        skip = self._skip.sizeHint()
        counter = self._counter.sizeHint()
        title_w = inner - skip.width() - counter.width() - 12
        rows = [max(skip.height(), counter.height(), self._title.heightForWidth(title_w)),
                self._body.heightForWidth(inner)]
        if not self._badgeLabel.isHidden():
            rows.append(self._badgeLabel.heightForWidth(inner))
        rows.append(max(b.sizeHint().height() for b in self._buttons[1:] if not b.isHidden()))
        needed = padding.top() + padding.bottom() + sum(rows) + (len(rows) - 1) * layout.spacing()
        h = min(max(1, self.height() - 2 * margin), needed)
        x, y = (self.width() - w) // 2, (self.height() - h) // 2
        if not hole.isEmpty():
            x = max(margin, min(hole.center().x() - w // 2, self.width() - w - margin))
            y = hole.bottom() + 12
            if y + h > self.height() - margin:
                y = hole.top() - h - 12
                if y < margin:
                    y = self.height() - h - margin if hole.center().y() < self.height() // 2 else margin
        if self._card.geometry() != QRect(x, y, w, h):
            self._card.setGeometry(x, y, w, h)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        hole = self.current_target_rect()
        mask = QPainterPath()
        mask.addRect(QRectF(self.rect()))
        if not hole.isEmpty():
            cut = QPainterPath()
            cut.addRect(QRectF(hole))
            mask = mask.subtracted(cut)
        painter.fillPath(mask, QColor(16, 15, 14, 178))
        if not hole.isEmpty():
            painter.setPen(QPen(QColor("#FAF2DD"), 3))
            painter.drawRect(QRectF(hole).adjusted(-2, -2, 2, 2))
            painter.setPen(QPen(QColor(ui.ACCENT), 2.5))
            painter.drawRect(QRectF(hole))
            for x in (hole.left(), hole.right()):
                for y in (hole.top(), hole.bottom()):
                    painter.fillRect(x - 3, y - 3, 6, 6, QColor(ui.ACCENT))

        r = self._card.geometry()
        l, t, b, end = r.left(), r.top(), r.bottom(), r.right()
        tip = max(l + 24, min(end - 24, hole.center().x()))
        points = [QPoint(l, t)]
        if not hole.isEmpty() and t > hole.bottom():
            points.extend([QPoint(tip - 13, t), QPoint(tip, t - 8), QPoint(tip + 5, t)])
        points.extend([QPoint(end - 11, t), QPoint(end, t + 11), QPoint(end, b)])
        if not hole.isEmpty() and b < hole.top():
            points.extend([QPoint(tip + 12, b), QPoint(tip, b + 8), QPoint(tip - 5, b)])
        frame = QPolygon(points + [QPoint(l + 10, b), QPoint(l, b - 10)])
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(ui.LINE), 2))
        painter.setBrush(QColor(ui.LINE))
        painter.drawPolygon(frame.translated(3, 3))
        painter.setBrush(QColor(ui.SURFACE))
        painter.drawPolygon(frame)
        painter.fillRect(l + 12, t - 2, 46, 4, QColor(ui.ACCENT))
