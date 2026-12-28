"""Real offscreen widgets, isolated settings and no model calls."""
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from app import onboarding, settings, ui_theme as ui
from app.overlay import Overlay
from app.spotlight_tour import SpotlightTourOverlay, TourStep


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def overlay(app, monkeypatch):
    # Keep theme subscribers scoped to the lifetime of this test's Qt window.
    monkeypatch.setattr(ui, "_THEME_BUS", None)
    monkeypatch.setattr(ui, "_reduced_motion", lambda: True)
    monkeypatch.setattr(settings, "has_key", lambda: False)
    calls = []
    monkeypatch.setattr(onboarding, "is_seen", lambda: bool(calls))
    monkeypatch.setattr(onboarding, "mark_seen", lambda: calls.append(True))
    owner = Overlay(on_fill=lambda _: None)
    app.processEvents()
    try:
        yield owner, calls
    finally:
        owner.shutdown()
        owner.win.close()
        owner.win.deleteLater()
        app.processEvents()


def test_cutout_pixels_union_and_reposition(app):
    host = QWidget()
    host.resize(440, 560)
    host.setStyleSheet("QWidget {background:white}")
    panel = QWidget(host)
    panel.setGeometry(20, 30, 380, 440)
    a, b, hidden = [QWidget(panel) for _ in range(3)]
    a.setGeometry(20, 20, 40, 32)
    b.setGeometry(100, 26, 90, 25)
    hidden.hide()
    tour = SpotlightTourOverlay(host, lambda: [
        TourStep("union", "联合高亮", "两个可见目标", lambda: [a, b, hidden]),
        TourStep("empty", "收尾", "没有目标", lambda: []),
    ])
    try:
        host.show()
        tour.start()
        app.processEvents()
        hole = tour.current_target_rect()
        assert hole == QRect(34, 44, 182, 44)
        assert tour._card.y() > hole.bottom()
        shot = host.grab().toImage()
        scale = shot.devicePixelRatio()
        assert shot.pixelColor(hole.center() * scale).lightness() > 230
        assert shot.pixelColor(QPoint(15, 15) * scale).lightness() < 130
        panel.move(-20, 450)
        QTest.qWait(20)
        assert tour.current_target_rect().left() == 0
        assert tour._card.geometry().bottom() < tour.current_target_rect().top()
        tour.next_step()
        assert tour.current_target_rect().isNull()
        assert (tour._card.geometry().center() - host.rect().center()).manhattanLength() <= 2
    finally:
        host.close()
        host.deleteLater()


def test_first_launch_navigation_and_reopen(overlay, app, monkeypatch):
    owner, calls = overlay
    monkeypatch.setattr(settings, "has_key", lambda: True)
    tour = owner._spotlightTour
    assert owner.maybe_show_onboarding()
    assert not owner.maybe_show_onboarding()
    QTest.qWait(100)
    assert tour.isVisible() and tour.parentWidget() == owner.win
    assert tour._prev.isHidden()
    for key, index in [(Qt.Key_Right, 1), (Qt.Key_Left, 0), (Qt.Key_Return, 1)]:
        QTest.keyClick(app.focusWidget(), key)
        assert tour._index == index
    tour._prev.click()
    assert tour._index == 0
    for _ in range(3):
        tour._next.click()
    assert tour._badgeLabel.isVisible()
    assert tour._badgeLabel.text() == "✓ 模型密钥已就绪，无需重复填写"
    assert tour._action.isHidden()
    tour.next_step()
    assert tour._next.text() == "开始使用"
    tour._next.click()
    assert calls == [True] and tour.isHidden()
    assert not owner.maybe_show_onboarding()
    owner._enter_settings()
    owner.guideButton.click()
    QTest.qWait(90)
    assert owner.pages.currentWidget() == owner.home
    assert tour.isVisible() and tour._index == 0
    QTest.keyClick(app.focusWidget(), Qt.Key_Tab)
    assert app.focusWidget() == tour._skip
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    tour.finish()
    assert tour.isHidden() and calls == [True, True]


def test_missing_key_action_skip_and_shutdown(overlay, app):
    owner, calls = overlay
    tour = owner._spotlightTour
    owner.open_onboarding()
    tour._skip.click()
    assert calls == [True]
    tour.start(3)
    assert tour._action.isVisible()
    assert "尚缺" in tour._badgeLabel.text()
    tour._action.click()
    app.processEvents()
    assert owner.pages.currentWidget() == owner.settingsPage
    assert owner.draft.keyEdit.hasFocus()
    assert tour.isHidden() and calls == [True, True]
    owner.open_onboarding()
    owner.shutdown()
    QTest.qWait(80)
    assert tour.isHidden() and calls == [True, True]


def test_home_live_target_geometry(overlay, app):
    owner, _ = overlay
    tour = owner._spotlightTour
    owner.open_onboarding()
    for w, h in [(448, 780), (320, 360), (640, 540)]:
        owner.win.resize(w, h)
        for i in range(5):
            tour.start(i)
            app.processEvents()
            QTest.qWait(25)
            app.processEvents()
            assert tour.geometry() == owner.win.rect()
            hole = tour.current_target_rect()
            card = tour._card.geometry()
            assert tour.rect().contains(card)
            assert not card.intersects(hole)
            assert hole.isEmpty() == (i == 4)
            for target in tour._targets():
                rect = QRect(target.mapTo(owner.win, QPoint()), target.size())
                assert hole.contains(rect)
                assert not target.visibleRegion().isEmpty()
            for child in (tour._body, tour._title, tour._badgeLabel, *tour._buttons):
                if child.isVisible():
                    assert tour._card.rect().contains(child.geometry())
                    assert child.heightForWidth(child.width()) <= child.height()
            assert isinstance(owner.win.childAt(tour._next.mapTo(owner.win, QPoint(10, 10))), QPushButton)
