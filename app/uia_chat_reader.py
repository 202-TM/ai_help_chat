# -*- coding: utf-8 -*-
"""Windows UI Automation (UIA) 单窗口聊天读取器。

仅读取当前打开的单个聊天窗口（标题 + 当前视口可见消息列表），
绝不扫描磁盘大文件，绝不读取全量本地数据库，帧像素全程驻留内存。
优先用于微信 4.x（Weixin.exe / mmui::*）；若当前窗口不暴露 UIA 消息列表，
返回 None 交由既有 OCR 路径无缝兜底。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import time

import numpy as np


_U32 = ctypes.windll.user32

_GENERIC_TITLES = frozenset({"微信", "WeChat", "QQ", "카카오톡"})
_INPUT_PLACEHOLDERS = frozenset({
    "输入", "输入消息", "输入消息...", "输入消息…", "消息输入框",
    "聊天输入", "聊天输入框", "搜索", "Search", "Type a message", "Message",
})
_SKIP_ITEM_CLASSES = frozenset({"mmui::ChatItemView"})

# UIA constants (avoid importing comtypes/uiautomation at module import time)
_TREE_SCOPE_CHILDREN = 2
_TREE_SCOPE_DESCENDANTS = 4
_UIA_CONTROL_TYPE_PROP = 30003
_UIA_NAME_PROP = 30005
_UIA_CLASS_NAME_PROP = 30012
_UIA_LIST_CONTROL_TYPE = 50008


def strip_group_count(title: str | None) -> str:
    """去掉群聊标题末尾的人数后缀，如「周末吃火锅 (12)」→「周末吃火锅」。"""
    return re.sub(r"\s*[（(]\d+(?:人)?[）)]\s*$", "", (title or "").strip()).strip()


def _clean_message_text(text: str | None) -> str:
    if not text:
        return ""
    lines = [line.strip() for line in re.sub(r"\r\n?", "\n", text).split("\n")]
    lines = [line for line in lines if line]
    return "\n".join(lines).strip()


def read_window_title_fast(hwnd: int, app, *, window_title: str | None = None) -> str:
    """直接读取独立聊天窗的系统标题（0.1ms，无 OCR）。

    若窗口是主窗（如「微信」「QQ」）或跳过列表中的标题，返回空串，
    交由 UIA 内部控件或头部 OCR 继续解析当前会话名。
    """
    raw = window_title
    if raw is None:
        if not hwnd or not _U32.IsWindow(hwnd):
            return ""
        buf = ctypes.create_unicode_buffer(512)
        _U32.GetWindowTextW(hwnd, buf, 512)
        raw = buf.value
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    skip = set(_GENERIC_TITLES)
    if getattr(app, "main_title", ""):
        skip.add(app.main_title)
    skip.update(getattr(app, "skip_titles", ()) or ())
    if cleaned in skip:
        return ""
    return strip_group_count(cleaned)


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    if not _U32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return None
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _screen_to_frame_rect(
    target_rect: tuple[int, int, int, int],
    win_rect: tuple[int, int, int, int],
    frame_shape: tuple[int, ...],
) -> tuple[int, int, int, int] | None:
    wl, wt, wr, wb = win_rect
    win_w, win_h = wr - wl, wb - wt
    if win_w <= 0 or win_h <= 0:
        return None
    fh, fw = int(frame_shape[0]), int(frame_shape[1])
    if fh <= 0 or fw <= 0:
        return None
    sx, sy = fw / float(win_w), fh / float(win_h)
    tl, tt, tr, tb = target_rect
    x0 = max(0, min(fw, int(round((tl - wl) * sx))))
    y0 = max(0, min(fh, int(round((tt - wt) * sy))))
    x1 = max(0, min(fw, int(round((tr - wl) * sx))))
    y1 = max(0, min(fh, int(round((tb - wt) * sy))))
    if x1 - x0 < 20 or y1 - y0 < 10:
        return None
    return x0, y0, x1, y1


def estimate_pane_bg(frame: np.ndarray, pane_rect: tuple[int, int, int, int]) -> np.ndarray:
    """估算消息区面板底色 RGB（兼容浅色/深色主题，抗大图干扰）。"""
    x0, y0, x1, y1 = pane_rect
    pane = frame[y0:y1, x0:x1]
    if pane.size == 0:
        return np.array([245, 245, 245], dtype=np.uint8)
    sample = pane[::max(1, pane.shape[0] // 80), ::max(1, pane.shape[1] // 80)]
    flat = sample.reshape(-1, 3)
    # 按 4 像素桶量化找众数颜色，再取该桶均值
    quant = (flat // 4).astype(np.int32)
    keys = (quant[:, 0] << 16) | (quant[:, 1] << 8) | quant[:, 2]
    uniq, counts = np.unique(keys, return_counts=True)
    best_key = uniq[int(np.argmax(counts))]
    mask = keys == best_key
    return np.median(flat[mask], axis=0).astype(np.uint8)


def classify_message_side(
    frame: np.ndarray,
    win_rect: tuple[int, int, int, int],
    list_rect: tuple[int, int, int, int],
    item_rect: tuple[int, int, int, int],
    *,
    pane_bg: np.ndarray | None = None,
) -> str | None:
    """按左右头像槽非底色像素占比判断消息归属（'me' / 'her' / None）。

    优先对比消息行顶部左右头像槽：实测微信 4.x 中左侧头像槽与右侧头像槽互斥，
    即便是对方带有绿色图标的文件卡片或纯图消息也不会被误判为自己。
    """
    wl, wt, wr, wb = win_rect
    win_w, win_h = wr - wl, wb - wt
    if win_w <= 0 or win_h <= 0:
        return None
    fh, fw = int(frame.shape[0]), int(frame.shape[1])
    if fh <= 0 or fw <= 0:
        return None
    sx, sy = fw / float(win_w), fh / float(win_h)

    pane_px = _screen_to_frame_rect(list_rect, win_rect, frame.shape)
    if pane_px is None:
        return None
    lx0, ly0, lx1, ly1 = pane_px
    lw = lx1 - lx0
    if lw < 80:
        return None

    il, it, ir, ib = item_rect
    iy0 = int(round((it - wt) * sy))
    iy1 = int(round((ib - wt) * sy))
    vis_y0 = max(iy0, ly0)
    vis_y1 = min(iy1, ly1)
    if vis_y1 - vis_y0 < 10:
        return None

    bg = pane_bg if pane_bg is not None else estimate_pane_bg(frame, pane_px)
    bg_i = np.asarray(bg, dtype=np.int16)

    # 1. 顶部左右头像槽判定（当消息顶部未被滚出视口上方时最准）
    if iy0 >= ly0 - max(10, int(12 * sy)):
        av_y0 = vis_y0
        av_y1 = min(vis_y1, vis_y0 + max(36, int(55 * sy)))
        lx_a = lx0 + max(2, int(lw * 0.01))
        lx_b = lx0 + max(lx_a - lx0 + 12, int(lw * 0.11))
        rx_a = lx0 + min(lw - 14, int(lw * 0.89))
        rx_b = lx0 + min(lw, int(lw * 0.99))
        left_slot = frame[av_y0:av_y1, lx_a:lx_b]
        right_slot = frame[av_y0:av_y1, rx_a:rx_b]
        if left_slot.size > 0 and right_slot.size > 0:
            l_ratio = float((np.abs(left_slot.astype(np.int16) - bg_i).sum(axis=-1) > 18).mean())
            r_ratio = float((np.abs(right_slot.astype(np.int16) - bg_i).sum(axis=-1) > 18).mean())
            if r_ratio > l_ratio + 0.05 and r_ratio >= 0.06:
                return "me"
            if l_ratio > r_ratio + 0.05 and l_ratio >= 0.06:
                return "her"

    # 2. 兜底（如超长消息顶部头像已滚出视口）：看可见条带的非底色水平重心与微信绿泡
    strip = frame[vis_y0:vis_y1, lx0:lx1]
    if strip.size == 0:
        return None
    non_bg = np.abs(strip.astype(np.int16) - bg_i).sum(axis=-1) > 18
    total = int(non_bg.sum())
    if total < 80:
        return None

    # 右半区存在微信绿泡（仅在非左头像槽区域检查）
    body_l = int(lw * 0.14)
    body_r = int(lw * 0.86)
    if body_r > body_l + 20:
        right_half = strip[:, (lw // 2):body_r].astype(np.int16)
        green = (right_half[:, :, 1] > right_half[:, :, 0] + 35) & (
            right_half[:, :, 1] > right_half[:, :, 2] + 35
        )
        if int(green.sum()) >= max(60, int(total * 0.08)):
            return "me"

    x_weights = non_bg.sum(axis=0).astype(np.float64)
    cx_norm = float((np.arange(lw, dtype=np.float64) * x_weights).sum() / float(total)) / float(lw)
    if cx_norm < 0.44:
        return "her"
    if cx_norm > 0.56:
        return "me"
    return None


def _extract_rect_tuple(rect_obj) -> tuple[int, int, int, int] | None:
    if rect_obj is None:
        return None
    try:
        l, t, r, b = int(rect_obj.left), int(rect_obj.top), int(rect_obj.right), int(rect_obj.bottom)
        if r > l and b > t:
            return l, t, r, b
    except Exception:
        pass
    return None


def _find_wechat_main_title(root_elem, client) -> str:
    """在微信 4.x 主窗口中，直接从输入控件 mmui::ChatInputField 的 Name 读取当前会话名。"""
    try:
        cond = client.CreatePropertyCondition(_UIA_CLASS_NAME_PROP, "mmui::ChatInputField")
        elem = root_elem.FindFirst(_TREE_SCOPE_DESCENDANTS, cond)
        if elem is not None:
            name = (elem.CurrentName or "").strip()
            if name and name not in _GENERIC_TITLES and name not in _INPUT_PLACEHOLDERS:
                return strip_group_count(name)
    except Exception:
        pass
    return ""


def read_wechat_window_uia(hwnd: int, frame: np.ndarray | None = None) -> dict | None:
    """通过 Windows UIA 直接读取单个微信窗口的当前会话名与可见消息。

    返回:
        {
            "title": str,
            "lines": list[tuple[str, str | None, str, float]],  # (who, sender, text, y)
            "rect": tuple[int, int, int, int],                  # 消息列表在 frame 中的像素框
            "pane_bg": np.ndarray,
            "elapsed_ms": int,
        }
    若该窗口未暴露 UIA「消息」列表或抓取失败，返回 None（交由 OCR 兜底）。
    """
    if not hwnd or not _U32.IsWindow(hwnd):
        return None
    t0 = time.perf_counter()
    try:
        from uiautomation import uiautomation as auto
    except Exception:
        return None

    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return None
            client = auto._AutomationClient.instance().IUIAutomation
            root_elem = root.Element

            list_cond = client.CreatePropertyCondition(_UIA_CONTROL_TYPE_PROP, _UIA_LIST_CONTROL_TYPE)
            msg_list_elem = None
            for list_name in ("消息", "Messages"):
                name_cond = client.CreatePropertyCondition(_UIA_NAME_PROP, list_name)
                both = client.CreateAndCondition(list_cond, name_cond)
                msg_list_elem = root_elem.FindFirst(_TREE_SCOPE_DESCENDANTS, both)
                if msg_list_elem is not None:
                    break
            if msg_list_elem is None:
                return None

            win_rect = _window_rect(hwnd) or _extract_rect_tuple(root.BoundingRectangle)
            list_rect = _extract_rect_tuple(msg_list_elem.CurrentBoundingRectangle)
            if win_rect is None or list_rect is None:
                return None

            if frame is None:
                from app.capture import grab_window_frame
                frame = grab_window_frame(hwnd)
            if frame is None:
                return None

            pane_px = _screen_to_frame_rect(list_rect, win_rect, frame.shape)
            if pane_px is None:
                return None
            pane_bg = estimate_pane_bg(frame, pane_px)

            root_name = (root.Name or "").strip()
            if root_name and root_name not in _GENERIC_TITLES:
                title = strip_group_count(root_name)
            else:
                title = _find_wechat_main_title(root_elem, client)

            true_cond = client.CreateTrueCondition()
            children = msg_list_elem.FindAll(_TREE_SCOPE_CHILDREN, true_cond)
            wl, wt, wr, wb = win_rect
            sy = frame.shape[0] / float(wb - wt)
            ly0 = pane_px[1]

            lines = []
            count = children.Length if children is not None else 0
            for idx in range(count):
                elem = children.GetElement(idx)
                try:
                    cls = elem.CurrentClassName or ""
                    if cls in _SKIP_ITEM_CLASSES:
                        continue
                    text = _clean_message_text(elem.CurrentName)
                    if not text:
                        continue
                    irect = _extract_rect_tuple(elem.CurrentBoundingRectangle)
                    if irect is None:
                        continue
                except Exception:
                    continue
                who = classify_message_side(frame, win_rect, list_rect, irect, pane_bg=pane_bg)
                if who is None:
                    continue
                y_in_list = max(0.0, float((irect[1] - wt) * sy - ly0))
                lines.append((who, None, text, y_in_list))

            lines.sort(key=lambda item: item[3])
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "title": title,
                "lines": lines,
                "rect": pane_px,
                "pane_bg": pane_bg,
                "elapsed_ms": elapsed_ms,
            }
    except Exception:
        return None
