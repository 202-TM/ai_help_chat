"""Geometry and bounded paste policy. Never retries a dispatched paste."""
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class FillResult:
    confirmed: bool = False
    already_present: bool = False
    method: str = ''


def _normalise_newlines(value):
    return value.replace('\r\n', '\n').replace('\r', '\n')


def fill_control(native, editor, hwnd, text, *, expected_pid=None,
                 expected_title=None, guard=None):
    """Fill one identified editor. Never fall back after a possible write."""
    if not isinstance(text, str) or not text:
        raise RuntimeError('没有可填入的回复')
    identity = native.identity(hwnd)
    if expected_pid is not None and identity[0] != expected_pid:
        raise RuntimeError('聊天窗口进程已变化，已停止填入')
    if expected_title is not None and identity[1] != expected_title:
        raise RuntimeError('聊天窗口已切换，已停止填入')

    def current():
        if (guard and not guard()) or native.identity(hwnd) != identity:
            raise RuntimeError('所选会话已变化，已停止填入')

    current()
    native.restore(hwnd)
    # Foregrounding also lets Chromium build its accessibility tree.
    native.activate(hwnd)
    info = editor.locate()
    current()
    before = info['text']
    if before is None:
        raise RuntimeError('已找到输入控件，但不能读取草稿，已停止自动填入以免覆盖或重复')
    before_text = _normalise_newlines(before).rstrip('\n')
    wanted_text = _normalise_newlines(text).rstrip('\n')
    if wanted_text and before_text.endswith(wanted_text):
        return FillResult(True, True, 'control')
    expected = before + text
    if info['writable']:
        current()
        # The adapter rechecks the draft and recipient immediately before SetValue.
        # An error/timeout after this call must NOT dispatch a second write.
        editor.write(before, expected)
        method = 'value'
    else:
        current()
        native.wait_modifiers_released()
        if not editor.focus():
            # Use a fresh rectangle from this exact control, never OCR geometry.
            point = editor.point()
            old_cursor = native.cursor()
            try:
                current()
                native.click_composer(hwnd, point)
            finally:
                native.restore_cursor(old_cursor, point)
        if not editor.focused():
            raise RuntimeError('聊天输入控件没有取得焦点，已停止粘贴')
        native.require_focus(hwnd)
        if editor.read() != before:
            raise RuntimeError('输入框草稿刚刚变化，已停止填入，请确认后重试')
        if before_text:
            move_caret = getattr(native, 'caret_end', None)
            if move_caret:
                move_caret()
                current()
                if editor.read() != before:
                    raise RuntimeError('移动光标时草稿发生变化，已停止填入')
        native.set_clipboard(text)
        native.wait_modifiers_released()
        current()
        if not editor.focused():
            raise RuntimeError('聊天输入控件焦点已丢失，已停止粘贴')
        native.require_focus(hwnd)
        native.paste_keys()
        method = 'paste'
    deadline = time.monotonic() + .65
    while True:
        current()
        after = editor.read()
        if after is not None:
            norm_after = _normalise_newlines(after)
            if norm_after == _normalise_newlines(expected):
                return FillResult(True, False, method)
            if not before_text and norm_after.strip() == wanted_text.strip():
                return FillResult(True, False, method)
        if time.monotonic() >= deadline:
            raise RuntimeError('已执行一次填入，但读回未匹配；未重试，请检查输入框以免重复')
        time.sleep(.04)


def composer_point(area, frame_size, bounds, dpi=96):
    left, top, right, bottom = bounds
    width, height = right-left, bottom-top
    fw, fh = frame_size or (width, height)
    if min(width, height, fw, fh) <= 0:
        raise RuntimeError('聊天窗口尺寸不可用，请恢复窗口后重试')
    if abs(width-fw) > max(16, fw*.04) or abs(height-fh) > max(16, fh*.04):
        raise RuntimeError('聊天窗口尺寸刚发生变化，请等待识别更新后再填入')
    x0, y0, x1, y1 = map(float, area)
    if not 0 <= x0 < x1 <= fw+2 or not 0 <= y0 < y1 < fh:
        raise RuntimeError('输入区域定位已失效，请等待识别更新')
    scale = max(.75, min(4, dpi/96))
    sx, sy = width/fw, height/fh
    edit_top = top+y1*sy+44*scale
    edit_bottom = bottom-62*scale
    if edit_bottom-edit_top < 14*scale:
        raise RuntimeError('聊天输入区域太矮，请拉高聊天窗口或扩大输入区')
    x = left + x0*sx + min(max(28*scale, (x1-x0)*sx*.22), (x1-x0)*sx*.6)
    return round(x), round((edit_top+edit_bottom)/2)


def paste_once(native, hwnd, area, text, *, frame_size=None, expected_pid=None,
               expected_title=None, guard=None):
    if not isinstance(text, str) or not text:
        raise RuntimeError('没有可填入的回复')
    pid, title = native.identity(hwnd)
    if expected_pid is not None and pid != expected_pid:
        raise RuntimeError('聊天窗口进程已变化，已停止填入')
    if expected_title is not None and title != expected_title:
        raise RuntimeError('聊天窗口已切换，请等待识别更新后重试')
    def current():
        if guard and not guard():
            raise RuntimeError('所选会话已变化，已停止填入')
        if native.identity(hwnd) != (pid, title):
            raise RuntimeError('聊天窗口已变化，已停止填入')
    current()
    native.restore(hwnd)
    native.activate(hwnd)
    native.wait_modifiers_released()
    point = composer_point(area, frame_size, native.bounds(hwnd), native.dpi(hwnd))
    old_cursor = native.cursor()
    try:
        current()
        native.click_composer(hwnd, point)
        native.require_focus(hwnd)
        before = native.edit_text(hwnd)
        if before is not None and before.endswith(text):
            return FillResult(confirmed=True, already_present=True)
        current()
        if composer_point(area, frame_size, native.bounds(hwnd), native.dpi(hwnd)) != point:
            raise RuntimeError('窗口位置或尺寸正在变化，已停止填入，请稳定后重试')
        native.require_focus(hwnd)
        native.wait_modifiers_released()
        native.set_clipboard(text)
        current()
        native.require_focus(hwnd)
        native.paste_keys()
        if before is not None:
            deadline=time.monotonic()+.5
            while time.monotonic()<deadline:
                after=native.edit_text(hwnd)
                if after is not None and after.replace('\r\n','\n') == (before+text).replace('\r\n','\n'):
                    return FillResult(confirmed=True)
                time.sleep(.025)
        return FillResult()
    finally:
        native.restore_cursor(old_cursor, point)
