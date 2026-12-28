# -*- coding: utf-8 -*-
"""回归测试：read_title 过滤微信/QQ 顶栏右上角最大化按钮「□→口」等窗口控制图标误识别。"""
import numpy as np

from app import ocr


def _box(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def test_read_title_ignores_top_right_maximize_square_ocr_as_kou(monkeypatch):
    header = np.full((80, 720, 3), 245, dtype=np.uint8)
    fake_results = [
        (_box(640, 6, 656, 22), "口", 0.91),      # 右上角最大化方框 □ 被 RapidOCR 误识成「口」
        (_box(682, 6, 698, 22), "×", 0.88),      # 右上角关闭按钮
        (_box(22, 38, 86, 62), "付豪", 0.98),    # 左侧真实会话标题
        (_box(22, 68, 220, 79), "群公告：今晚开会", 0.95),
    ]
    monkeypatch.setattr(ocr, "_engine", lambda app=None: (lambda img, use_cls=False: (fake_results, None)))
    assert ocr.read_title(header) == "付豪"


def test_read_title_strips_group_member_count_and_ignores_right_toolbar(monkeypatch):
    header = np.full((80, 720, 3), 245, dtype=np.uint8)
    fake_results = [
        (_box(610, 10, 626, 24), "一", 0.85),
        (_box(650, 10, 666, 24), "口", 0.92),
        (_box(24, 34, 190, 58), "周末吃火锅 (18)", 0.97),
    ]
    monkeypatch.setattr(ocr, "_engine", lambda app=None: (lambda img, use_cls=False: (fake_results, None)))
    assert ocr.read_title(header) == "周末吃火锅"


def test_read_title_returns_empty_when_only_caption_icons_detected(monkeypatch):
    header = np.full((80, 720, 3), 245, dtype=np.uint8)
    fake_results = [
        (_box(640, 6, 656, 22), "口", 0.91),
        (_box(682, 6, 698, 22), "x", 0.88),
    ]
    monkeypatch.setattr(ocr, "_engine", lambda app=None: (lambda img, use_cls=False: (fake_results, None)))
    assert ocr.read_title(header) == ""


def test_read_title_keeps_single_char_friend_name_on_left(monkeypatch):
    header = np.full((80, 720, 3), 245, dtype=np.uint8)
    fake_results = [
        (_box(640, 6, 656, 22), "口", 0.91),
        (_box(24, 36, 48, 60), "一", 0.99),  # 真实好友昵称就叫「一」
    ]
    monkeypatch.setattr(ocr, "_engine", lambda app=None: (lambda img, use_cls=False: (fake_results, None)))
    assert ocr.read_title(header) == "一"
