# -*- coding: utf-8 -*-
"""回归测试：Windows UIA 单窗口直读（会话标题、左右头像槽归属判定、worker 集成）。"""
from __future__ import annotations

import queue
from types import SimpleNamespace

import numpy as np

from app import chatapps, uia_chat_reader as ucr, worker


def test_read_window_title_fast_handles_detached_and_main_windows():
    assert ucr.read_window_title_fast(0, chatapps.WECHAT, window_title="付豪") == "付豪"
    assert ucr.read_window_title_fast(0, chatapps.WECHAT, window_title="周末吃火锅 (12)") == "周末吃火锅"
    assert ucr.read_window_title_fast(0, chatapps.WECHAT, window_title="测试群（8人）") == "测试群"
    assert ucr.read_window_title_fast(0, chatapps.WECHAT, window_title="微信") == ""
    assert ucr.read_window_title_fast(0, chatapps.WECHAT, window_title="WeChat") == ""
    assert ucr.read_window_title_fast(0, chatapps.QQ, window_title="QQ") == ""
    assert ucr.read_window_title_fast(0, chatapps.QQ, window_title="小陈") == "小陈"


def _make_wechat_frame(bg=(245, 245, 245), width=750, height=800):
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[:, :] = bg
    return frame


def test_classify_message_side_handles_green_left_avatar_and_file_card():
    """复现真实场景：对方左侧是绿色图标头像 + 白色文件卡片，不能误判为 me。"""
    frame = _make_wechat_frame(bg=(245, 245, 245))
    win_rect = (100, 200, 850, 1000)
    list_rect = (100, 260, 850, 820)

    # her: 左侧绿色 Excel 风格头像 (x=15..55, y=100..140) + 白色文件卡片 (x=70..320, y=100..210)
    frame[100:140, 15:55] = (33, 165, 92)
    frame[100:210, 70:320] = (255, 255, 255)
    # me: 右侧深色猫头像 (x=695..735, y=260..300) + 绿色气泡 (x=590..680, y=260..300)
    frame[260:300, 695:735] = (55, 45, 40)
    frame[260:300, 590:680] = (149, 236, 105)
    # 居中时间戳（左右头像槽均为空）
    frame[225:245, 340:410] = (190, 190, 190)

    bg = ucr.estimate_pane_bg(frame, (0, 60, 750, 620))
    assert ucr.classify_message_side(
        frame, win_rect, list_rect, (100, 295, 850, 420), pane_bg=bg
    ) == "her"
    assert ucr.classify_message_side(
        frame, win_rect, list_rect, (100, 455, 850, 515), pane_bg=bg
    ) == "me"
    assert ucr.classify_message_side(
        frame, win_rect, list_rect, (100, 420, 850, 450), pane_bg=bg
    ) is None
    # 滚出视口上方的虚拟项返回 None
    assert ucr.classify_message_side(
        frame, win_rect, list_rect, (100, 120, 850, 240), pane_bg=bg
    ) is None


def test_classify_message_side_works_in_dark_mode_and_scrolled_tall_bubble():
    frame = _make_wechat_frame(bg=(25, 25, 25))
    win_rect = (0, 0, 750, 800)
    list_rect = (0, 60, 750, 620)
    # 暗黑模式下对方消息
    frame[100:140, 18:56] = (210, 180, 150)
    frame[100:150, 72:260] = (44, 44, 44)
    # 超长我方消息：顶部头像已滚到 list_rect 上方（y=10..50），视口内仅露出右侧绿泡
    frame[60:220, 420:670] = (62, 181, 117)

    bg = ucr.estimate_pane_bg(frame, (0, 60, 750, 620))
    assert ucr.classify_message_side(
        frame, win_rect, list_rect, (0, 95, 750, 160), pane_bg=bg
    ) == "her"
    assert ucr.classify_message_side(
        frame, win_rect, list_rect, (0, 10, 750, 230), pane_bg=bg
    ) == "me"


def test_worker_uses_wechat_uia_without_calling_ocr(monkeypatch):
    output = queue.Queue()

    class FakeCapture:
        def __init__(self, *args, **kwargs):
            self.index = -1

        def alive(self):
            self.index += 1
            return self.index < 1

        def settled(self):
            return np.full((600, 750, 3), 245, dtype=np.uint8)

        def wait(self):
            pass

    ocr_called = {"read": False, "title": False}

    class FakeReader:
        def __init__(self, *args, **kwargs):
            self.last_ms = 0
            self.last_boxes = []
            self._seen = set()

        def read(self, *args, **kwargs):
            ocr_called["read"] = True
            return []

        def new_lines(self, lines):
            out = []
            for w, n, t, _ in lines:
                if (w, t) not in self._seen:
                    self._seen.add((w, t))
                    out.append((w, n, t))
            return out

    monkeypatch.setattr(worker, "Capture", FakeCapture)
    monkeypatch.setattr(worker, "Reader", FakeReader)
    monkeypatch.setattr(worker, "unminimize", lambda hwnd: None)
    monkeypatch.setattr(worker, "window_identity", lambda hwnd: (1234, "付豪"))
    monkeypatch.setattr(worker, "chat_area", lambda frame, **kwargs: (0, 60, 750, 480, np.array([245, 245, 245]), 0))
    monkeypatch.setattr(
        worker,
        "read_title",
        lambda *args, **kwargs: (ocr_called.__setitem__("title", True) or "口"),
    )
    monkeypatch.setattr(
        worker,
        "read_wechat_window_uia",
        lambda hwnd, frame=None: {
            "title": "付豪",
            "lines": [
                ("her", None, "2024年大物.pdf", 120.0),
                ("me", None, "你好", 260.0),
            ],
            "rect": (0, 60, 750, 480),
            "pane_bg": np.array([245, 245, 245], dtype=np.uint8),
            "elapsed_ms": 18,
        },
    )
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(worker.ctypes.windll.user32, "SetProcessDPIAware", lambda: 1)

    worker.run(
        output,
        999,
        SimpleNamespace(is_set=lambda: True),
        SimpleNamespace(is_set=lambda: False),
        "wechat",
    )

    msgs = list(output.queue)
    assert not ocr_called["read"]
    assert not ocr_called["title"]
    assert ("chat", "付豪") in msgs
    lines_msgs = [m for m in msgs if m[0] == "lines"]
    assert len(lines_msgs) == 1
    assert lines_msgs[0][1] == "付豪"
    assert lines_msgs[0][2] == [("her", None, "2024年大物.pdf"), ("me", None, "你好")]


def test_choose_editor_picks_wechat_42_input_field_over_sibling_containers():
    """复现微信 4.2 真实控件树：排除 ChatInputView/Toolbar 容器，精准选中 mmui::ChatInputField。"""
    from app.uia_composer import choose_editor

    candidates = [
        {"control": "view", "type": 50026, "name": "", "class": "mmui::ChatInputView",
         "enabled": True, "password": False, "offscreen": False, "rect": (997, 822, 1744, 997)},
        {"control": "field", "type": 50004, "name": "输入", "class": "mmui::ChatInputField",
         "enabled": True, "password": False, "offscreen": False, "rect": (1022, 833, 1724, 931)},
        {"control": "left_bar", "type": 50026, "name": "", "class": "mmui::ChatInputToolbarLeftView",
         "enabled": True, "password": False, "offscreen": False, "rect": (1017, 942, 1249, 977)},
        {"control": "right_bar", "type": 50026, "name": "", "class": "mmui::ChatInputToolbarRightView",
         "enabled": True, "password": False, "offscreen": False, "rect": (1612, 932, 1734, 987)},
    ]
    picked = choose_editor(candidates, "wechat", "付豪")
    assert picked["control"] == "field"


def test_fill_reply_works_without_capture_on_when_live_window_bound(monkeypatch):
    """未开启持续截图采集时，只要快照或前台已绑定当前聊天窗，点击填入应直接成功。"""
    import main
    from core.fill_target import FillResult

    called = {}
    monkeypatch.setattr(main, "chats", {})
    monkeypatch.setattr(main, "drain", lambda: None)
    monkeypatch.setattr(main, "capture_on", SimpleNamespace(is_set=lambda: False), raising=False)
    monkeypatch.setattr(main, "state", {
        **main.state,
        "hwnd": 4242,
        "app": "wechat",
        "chat": "付豪",
        "area": (0, 60, 750, 480),
        "geometry": {"chat": "付豪", "ocr_title": "付豪", "pid": 9001, "window_title": "付豪"},
    })
    monkeypatch.setattr(main, "ov", SimpleNamespace(
        current_chat=lambda: "付豪",
        at_prefix_enabled=lambda: False,
        win=None,
    ), raising=False)
    monkeypatch.setattr(main.ctypes.windll.user32, "IsWindow", lambda h: h == 4242)

    def fake_fill(hwnd, area, text, **kwargs):
        called["hwnd"] = hwnd
        called["text"] = text
        called["expected_chat"] = kwargs.get("expected_chat")
        assert kwargs["guard"]() is True
        return FillResult(confirmed=True, method="paste")

    monkeypatch.setattr(main, "fill", fake_fill)
    res = main.fill_reply("周末一起吃饭呀")
    assert res.confirmed is True
    assert called == {"hwnd": 4242, "text": "周末一起吃饭呀", "expected_chat": "付豪"}


def test_focus_chat_window_restores_and_syncs_live_chat(monkeypatch):
    import main

    events = []
    monkeypatch.setattr(main, "capture_on", SimpleNamespace(is_set=lambda: False), raising=False)
    monkeypatch.setattr(main, "state", {**main.state, "hwnd": None, "app": None, "chat": "", "geometry": None})
    monkeypatch.setattr(main, "find_active_chat_hwnd", lambda *a, **k: (7788, chatapps.WECHAT))
    monkeypatch.setattr(main, "focus_window", lambda h: events.append(("focus", h)))
    monkeypatch.setattr(main, "window_identity", lambda h: (555, "付豪"))
    monkeypatch.setattr(main, "ov", SimpleNamespace(
        win=None,
        register_live_chat=lambda raw, app: raw,
        select_live_chat=lambda t: events.append(("select", t)),
        set_status=lambda msg, kind="idle": events.append(("status", msg, kind)),
    ), raising=False)

    main.focus_chat_window()
    assert ("focus", 7788) in events
    assert ("select", "付豪") in events
    assert main.state["hwnd"] == 7788
    assert main.state["chat"] == "付豪"
    assert any(e[0] == "status" and "付豪" in e[1] and e[2] == "success" for e in events)


def test_qq_prosemirror_space_placeholder_and_readback():
    """复现 QQ 9.9 空输入框返回单个空格占位符的场景，确保能被归零且读回校验通过。"""
    from app.uia_composer import draft_text
    from core.fill_target import fill_control

    assert draft_text(" ") == ""
    assert draft_text("\n") == ""
    assert draft_text("\u200b") == ""
    assert draft_text("已有草稿") == "已有草稿"

    class Native:
        def identity(self, h): return (100, "17hwliao")
        def restore(self, h): pass
        def activate(self, h): pass
        def wait_modifiers_released(self): pass
        def require_focus(self, h): pass
        def set_clipboard(self, t): self.clip = t
        def paste_keys(self): editor.text = " " + self.clip

    class Editor:
        text = ""
        def locate(self): return {"text": self.text, "writable": False, "class": "ProseMirror"}
        def focus(self): return True
        def focused(self): return True
        def read(self): return self.text

    editor = Editor()
    res = fill_control(Native(), editor, 5442138, "晚上一起吃火锅")
    assert res.confirmed is True
    assert res.method == "paste"


def test_archived_chat_fill_reply_matches_open_live_window(monkeypatch):
    """归档会话（如「付豪 · 微信私聊」）只要对应实时聊天窗开着，也能一键自动填入。"""
    import main
    from core.fill_target import FillResult

    called = {}
    monkeypatch.setattr(main, "chats", {})
    monkeypatch.setattr(main, "drain", lambda: None)
    monkeypatch.setattr(main, "ov", SimpleNamespace(
        current_chat=lambda: "付豪 · 微信私聊",
        at_prefix_enabled=lambda: False,
        win=None,
    ), raising=False)
    monkeypatch.setattr(main, "find_chat_hwnd_by_title",
                        lambda title, want=None, exclude_hwnd=None: (3474544, chatapps.WECHAT, "付豪") if title == "付豪" else None)
    monkeypatch.setattr(main, "window_identity", lambda h: (11800, "付豪"))
    monkeypatch.setattr(main, "grab_window_frame", lambda h: None)
    monkeypatch.setattr(main.ctypes.windll.user32, "IsWindow", lambda h: h == 3474544)

    def fake_fill(hwnd, area, text, **kwargs):
        called.update(hwnd=hwnd, text=text, expected_chat=kwargs.get("expected_chat"), app_key=kwargs.get("app_key"))
        assert kwargs["guard"]() is True
        return FillResult(confirmed=True, method="paste")

    monkeypatch.setattr(main, "fill", fake_fill)
    res = main.fill_reply("好呀，几点？")
    assert res.confirmed is True
    assert called == {"hwnd": 3474544, "text": "好呀，几点？", "expected_chat": "付豪", "app_key": "wechat"}


