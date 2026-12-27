"""Regression coverage for scoped window capture and relationship controls."""
import json
import queue
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import main
from app import capture, chatapps, ocr, settings, ui_theme
from app.overlay import Overlay
from core import draft, fast_strategy


def test_snapshot_merge():
    a, b, c = [(side, body, None) for side, body in
               [("her", "a"), ("me", "b"), ("her", "c")]]
    merge = main.merge_snapshot_rows
    assert merge([], [a, b]) == ([a, b], [a, b])
    assert merge([a, b], [b, c]) == ([a, b, c], [c])
    assert merge([a, b, c], [a, b]) == ([a, b, c], [])
    assert merge([a, b], [("her", "a", "name"), b]) == ([a, b], [])
    assert merge([a] * 60, [a, b]) == ([a] * 59 + [b], [b])


def test_platform_and_pursuit_persistence():
    assert (settings.capture_platform(), settings.catalog_filter()) == ("auto", "all")
    settings.save(capture_platform_text="qq", catalog_filter_text="wechat")
    settings.save_profile("friend", background="", relation="同学 / 普通朋友", pursuit_level=3)
    settings.save_profile("friend", background="更新")
    settings.save(style_text="短句")
    assert (settings.capture_platform(), settings.catalog_filter()) == ("qq", "wechat")
    assert settings.profile_of("friend")["pursuit_level"] == 3
    assert "攻略强度：最高" in settings.profile_context("friend")
    assert "攻略强度" not in settings.profile_context("friend", is_group=True)
    group = "team" + chatapps.WECHAT_GROUP_SUFFIX
    settings.save_profile(group, background="", pursuit_level=3)
    assert "攻略强度" not in settings.profile_context(group)
    settings.save(capture_platform_text="bad", catalog_filter_text="bad")
    assert (settings.capture_platform(), settings.catalog_filter()) == ("auto", "all")


def test_capture_selection_uses_z_order_and_platform(monkeypatch):
    apps = {1: chatapps.WECHAT, 2: chatapps.QQ, 3: chatapps.WECHAT}

    def enum(cb, arg):
        for hwnd in apps:
            if not cb(hwnd, arg):
                break

    monkeypatch.setattr(capture, "u32", SimpleNamespace(
        GetForegroundWindow=lambda: 1, EnumWindows=enum, IsIconic=lambda hwnd: False))
    monkeypatch.setattr(capture, "_chat_app_for_hwnd", lambda hwnd: (apps.get(hwnd), "room"))
    find = capture.find_active_chat_hwnd
    assert find(3, exclude_hwnd=1) == (2, chatapps.QQ)
    assert find(3, want=chatapps.QQ) == (2, chatapps.QQ)
    assert find(2, exclude_hwnd=1, want=chatapps.WECHAT) == (3, chatapps.WECHAT)
    for want, other in ((chatapps.QQ, chatapps.WECHAT), (chatapps.WECHAT, chatapps.QQ)):
        apps.clear()
        apps[4] = other
        fallback = Mock(side_effect=RuntimeError("no target"))
        monkeypatch.setattr(capture, "find_chat_hwnd", fallback)
        with pytest.raises(RuntimeError):
            find(4, want=want)
        fallback.assert_called_once_with(want=want)


def test_visual_bubbles_are_not_text_anchors(monkeypatch):
    pane = np.full((280, 500, 3), 240, np.uint8)
    pane[10:50, 8:48] = 40
    pane[90:130, 210:290] = 100
    assert not ocr._detect_visual_bubbles(pane, 240)
    pane[150:230, 65:160] = 50
    assert not ocr._detect_visual_bubbles(pane, 240, exclude_boxes=[(75, 170, 120, 200)])
    monkeypatch.setattr(ocr, "_engine", lambda app: lambda *a, **k: ([], None))
    reader = ocr.Reader()
    image = reader.read(pane, 240)
    assert reader.new_lines(image) == [("her", None, "[发了表情/图片]")]
    assert reader.new_lines([("her", None, "new", 80)] + image) == [("her", None, "new")]
    pane[150:230, 65:160] = 80
    assert len(reader.new_lines(reader.read(pane, 240))) == 1
    assert reader.new_lines(reader.read(pane, 240)) == []


@pytest.mark.parametrize("group", [False, True])
def test_pursuit_routes(monkeypatch, group):
    for level in range(4):
        assert fast_strategy.is_romantic_context("普通朋友；" + settings.PURSUIT_HINTS[level]) == bool(level)
    relationship = "普通朋友；" + settings.PURSUIT_HINTS[3]
    messages = [("her", "周末有空吗")]
    replies = ["周末可以呀", "周日下午有空", "要不要去公园"]
    normal = Mock(return_value=json.dumps(replies))
    fast = Mock(return_value=json.dumps({"strategy": "回应", "candidates": [
        {"text": text, "score": 85} for text in replies]}))
    monkeypatch.setattr(draft, "chat", normal)
    monkeypatch.setattr(fast_strategy, "llm_chat", fast)
    draft.draft_candidates(messages, relationship, api_key="test", is_group=group)
    fast_strategy.fast_analyze(messages, relationship, api_key="test", is_group=group)
    for call in (normal, fast):
        prompt = call.call_args.args[4] + call.call_args.args[5][0]
        assert ("高频捕捉情绪切入点" in prompt) == (not group)
        assert ("攻略强度：最高" in prompt) == (not group)


@pytest.fixture
def runtime(monkeypatch):
    ov = Mock()
    ov.current_chat.return_value = "A"
    ov.auto_follow_enabled.return_value = False
    ov.register_live_chat.side_effect = lambda title, app: title
    ov.user_coaching_input.return_value = ("", "")
    for key, value in dict(ov=ov, chats={}, state=main.state.copy(), pending_auto={},
                           q=queue.Queue(), extras=queue.Queue(), results=queue.Queue(),
                           update_result=queue.Queue(), capture_on=SimpleNamespace(is_set=lambda: False),
                           start_analyze=Mock(), _snapshot_gen=5, _snapshot_busy=True,
                           _snapshot_started_at=main.time.monotonic()).items():
        monkeypatch.setattr(main, key, value, raising=False)
    return ov


def deliver(title="A", gen=5, goal="", rows=None, follow=False):
    req = dict(gen=gen, want_platform="auto", expected_shown="A", follow_enabled=follow,
               user_goal=goal, user_draft="")
    payload = dict(hwnd=17, app="wechat", rect=None, geometry={}, rows=rows or [])
    main.extras.put(("snapshot_ok", payload, title, None, gen, req))
    main.tick()


@pytest.mark.parametrize("follow", [True, False])
def test_snapshot_rejects_stale_or_unconfirmed_target(runtime, follow):
    deliver(gen=4)
    assert main.is_chat_busy("A")
    deliver(title="B", rows=[("her", "private", None)], follow=follow)
    runtime.set_chat.assert_called_once_with("B")
    main.start_analyze.assert_not_called()
    assert not main._snapshot_busy and "B" not in main.chats


def test_archive_selection_cancels_snapshot(runtime):
    runtime.current_chat.return_value = "new" + chatapps.ARCHIVED_PRIVATE_SUFFIX
    deliver(rows=[("her", "private", None)])
    main.start_analyze.assert_not_called()
    assert not main._snapshot_busy


def test_opening_prompt_is_transient(runtime):
    deliver(goal="开场")
    main.start_analyze.assert_called_once()
    assert main.start_analyze.call_args.kwargs["coaching"] == ("开场", "")
    assert not main.chat_of("A")["history"]
    runtime.log_message.assert_not_called()


def test_history_logs_only_delta(runtime):
    rows = [("her", "hi", None), ("me", "hello", None)]
    chat = main.chat_of("A")
    chat["history"].append(rows[0])
    chat["result"] = {"candidates": ["old"]}
    deliver(rows=rows)
    assert list(chat["history"]) == rows and chat["rev"] == 1 and chat["result"]["stale"]
    runtime.log_message.assert_called_once_with("me", "hello", None, chat="A")


def test_snapshot_timeout_submission_failure_and_install(runtime, monkeypatch):
    main._snapshot_started_at -= 13
    main.tick()
    assert not main._snapshot_busy and main._snapshot_gen > 5
    monkeypatch.setattr(settings, "analysis_snapshot", lambda *a, **kw: {"api_key": "test"})
    monkeypatch.setattr(main, "_LLM_POOL", SimpleNamespace(submit=Mock(side_effect=RuntimeError)))
    main.quick_analyze()
    assert not main._snapshot_busy
    launch = Mock(side_effect=OSError("denied"))
    monkeypatch.setattr(main.os, "startfile", launch, raising=False)
    main.update_result.put(("downloaded", "fake"))
    main.tick()
    launch.assert_called_once_with("fake")
    assert runtime.set_status.call_args.args[1] == "error"


def test_platform_change_rebinds_and_cancels_snapshot(runtime, monkeypatch):
    active = Mock()
    active.is_set.return_value = True
    monkeypatch.setattr(main, "capture_on", active)
    monkeypatch.setattr(main, "child", None)
    monkeypatch.setattr(main, "_overlay_hwnd", lambda: 77)
    locate = Mock(return_value=(42, chatapps.QQ))
    bind = Mock()
    monkeypatch.setattr(main, "find_active_chat_hwnd", locate)
    monkeypatch.setattr(main, "_switch_capture_to_window", bind)
    main.state.update(area=(0, 1, 2, 3), geometry={"chat": "A"}, rerun=("A", []))
    main.on_capture_platform_changed("qq")
    assert not main._snapshot_busy
    assert all(main.state[key] is None for key in ("geometry", "area", "rerun"))
    locate.assert_called_once_with(None, want=chatapps.QQ, exclude_hwnd=77)
    bind.assert_called_once_with(42, "qq")
    locate.side_effect = RuntimeError("未检测到微信窗口")
    main.on_capture_platform_changed("wechat")
    active.clear.assert_called_once()
    runtime.set_status.assert_called_with("未检测到微信窗口", "warning")


def test_worker_generation_replaces_queue(runtime, monkeypatch):
    monkeypatch.setattr(main, "debug_on", Mock(), raising=False)
    monkeypatch.setattr(main.multiprocessing, "Queue", queue.Queue)
    monkeypatch.setattr(main.multiprocessing, "Process", Mock())
    monkeypatch.setattr(main, "child", None)
    main.state.update(hwnd=10, app="wechat")
    main.child = main.spawn_worker()
    old = main.q
    old.put(("dead", "old"))
    main.state.update(hwnd=20, app="qq")
    main.child = main.spawn_worker()
    main.drain()
    assert old is not main.q and main.state["worker_gen"] == 2
    assert main.state["worker_hwnd"] == 20 and main.state["worker_app"] == "qq"
    main.child.terminate.assert_not_called()


def test_compact_controls_and_filters(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(ui_theme.ClickSound, "play", lambda self: None)
    monkeypatch.setattr(settings, "has_key", lambda: False)
    settings.save(capture_platform_text="wechat", catalog_filter_text="all")
    events = []
    ov = Overlay(on_fill=lambda text: None, archive_config=tmp_path / "archive.json",
                 moect_root=tmp_path / "empty", on_capture_platform_changed=events.append)
    try:
        assert ov.capturePlatformBox.currentIndex() == ov.settingsPlatformBox.currentIndex() == 1
        assert ov.platformFilter.currentIndex() == 0
        ov.capturePlatformBox.setCurrentIndex(2)
        assert ov.settingsPlatformBox.currentIndex() == 2 and settings.catalog_filter() == "qq"
        ov.settingsPlatformBox.setCurrentIndex(1)
        assert events == ["qq", "wechat"] and settings.capture_platform() == "wechat"
        wx = ov.register_live_chat("同名", "wechat")
        qq = ov.register_live_chat("同名", "qq")
        assert wx != qq and ov.profile_key_of(wx) != ov.profile_key_of(qq)
        ov.set_chat(wx)
        ov.platformFilter.setCurrentIndex(0)
        assert ov.chatBox.findText(qq) >= 0
        ov.platformFilter.setCurrentIndex(2)
        assert settings.catalog_filter() == "wechat"
        assert ov.chatBox.findText(wx) >= 0 and ov.chatBox.findText(qq) == -1
        ov.win.resize(320, 700)
        ov.win.show()
        for expanded in (False, True):
            if expanded:
                ov.togglePersonaBtn.click()
                assert ov.personaCard.isVisible()
            QTest.qWait(75)
            viewport = ov.home.viewport()
            controls = [ov.capturePlatformBox, ov.chatBox, ov.searchToggleBtn,
                        ov.autoPersonaBtn, ov.togglePersonaBtn, ov.coachToggleBtn, ov.quickButton]
            if expanded:
                controls += [ov.personaCard, ov.inlinePursuitBox, ov.resetPersonaBtn]
            for widget in controls:
                x = widget.mapTo(viewport, QPoint()).x()
                assert 0 <= x < x + widget.width() <= viewport.width(), (
                    widget.accessibleName(), x, widget.width(), viewport.width())
        ov.set_targets(wx, ["alice"], "alice")
        assert not ov.inlinePursuitBox.isEnabled()
        ov.set_targets(wx, [], None)
        assert ov.inlinePursuitBox.isEnabled()
        ov.platformFilter.setCurrentIndex(1)
        assert ov.current_chat() != wx
    finally:
        ov.shutdown()
        ov.win.hide()
        app.processEvents()
