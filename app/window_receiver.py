"""A selected-window QQ receiver, isolated from Qt and terminated on scope change."""
from __future__ import annotations

import multiprocessing
import queue
import time

from PySide6.QtCore import QObject, QTimer, Signal


def qq_windows():
    """Inspect window identities only; no frame or message content is read here."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.IsIconic.argtypes = (wintypes.HWND,)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    rows = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    @callback_type
    def visit(hwnd, _):
        if not user.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return True
        try:
            path, count = ctypes.create_unicode_buffer(2048), wintypes.DWORD(2048)
            if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(count)):
                return True
            from pathlib import PureWindowsPath
            exe = PureWindowsPath(path.value).name.lower()
            if exe != 'qq.exe':
                return True
            title = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, title, 512)
            rows.append(dict(hwnd=int(hwnd), pid=pid.value, exe=exe, title=title.value,
                             minimized=bool(user.IsIconic(hwnd))))
        finally:
            kernel.CloseHandle(handle)
        return True
    user.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user.EnumWindows(visit, 0)
    return rows


def receive_selected(output, stopped, metadata, catalog):
    # Lazy imports keep OCR models and capture handles exclusively in the child.
    from app.capture import Capture, chat_area
    from app.chatapps import QQ
    from app.ocr import Reader
    from core.window_feed import VisibleMessageTracker, choose_qq_window, normalize_title
    from uuid import uuid4
    import ctypes
    from ctypes import wintypes
    user = ctypes.windll.user32
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsIconic.argtypes = (wintypes.HWND,)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    cap = reader = None
    binding = None
    tracker = VisibleMessageTracker()
    session, sequence = uuid4().hex, 0
    last_status = None
    def frame_allowed():
        if stopped.is_set() or binding is None:
            return False
        hwnd, pid, expected_title = binding
        actual_pid, title = wintypes.DWORD(), ctypes.create_unicode_buffer(512)
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(actual_pid))
        user.GetWindowTextW(hwnd, title, 512)
        return actual_pid.value == pid and normalize_title(title.value) == expected_title and not user.IsIconic(hwnd)
    def status(code, message):
        nonlocal last_status
        if (code, message) != last_status:
            last_status = (code, message)
            output.put(('status', code, message))
    try:
        while not stopped.is_set():
            try:
                target = choose_qq_window(metadata, catalog, qq_windows())
            except ValueError as exc:
                status('waiting', str(exc))
                target = None
            if not target or target.get('minimized'):
                if target:
                    status('paused', '目标 QQ 窗口已最小化，请恢复窗口；助手不会替你操作聊天软件。')
                if cap:
                    cap.stop()
                    cap = None
                binding = None
                tracker = VisibleMessageTracker()
                stopped.wait(1)
                continue
            signature = (target['hwnd'], target['pid'], normalize_title(target['title']))
            if signature != binding:
                if cap:
                    cap.stop()
                status('starting', '正在连接所选 QQ 窗口，首次画面只建立基线，不触发生成。')
                binding = signature
                cap = Capture(target['hwnd'], layout='qq', frame_guard=frame_allowed, keep_unrecognized=True)
                tracker = VisibleMessageTracker()
            if not cap.alive():
                status('waiting', 'QQ 窗口采集已停止，正在重新检查目标窗口。')
                cap.stop()
                cap, binding = None, None
                stopped.wait(1)
                continue
            full = cap.settled()
            if full is None:
                stopped.wait(.2)
                continue
            # Recheck the identity after acquisition and before OCR.
            try:
                current = choose_qq_window(metadata, catalog, qq_windows())
            except ValueError:
                continue
            if (current['hwnd'], current['pid'], normalize_title(current['title'])) != binding or current.get('minimized'):
                continue
            area = chat_area(full, layout='qq')
            if area is None:
                status('unsupported', '当前 QQ 窗口布局暂未识别。请保持独立对话窗口正常大小，识别失败不会调用模型。')
                continue
            if reader is None:
                reader = Reader(QQ, geometry_side=True)
            x0, y0, x1, y1, background, _ = area
            lines = reader.read(full[y0:y1, x0:x1], background)
            new, mode = tracker.update(lines)
            status('listening', '正在接收所选 QQ 窗口的新文字；初始画面、重复画面和无法确认的滚动不会自动生成。'
                   if mode != 'rebaseline' else '画面变化无法连续确认，已重建基线；等待下一条可确认的新消息。')
            rows = []
            for who, sender, text in new:
                sequence += 1
                rows.append(dict(id=f'window:{session}:{sequence}', ts=int(time.time()), mine=who == 'me',
                                 sender=sender or ('我' if who == 'me' else metadata.get('display_name', '对方')),
                                 text=text, source='qq_window', timestamp_kind='observed'))
            if rows:
                output.put(('messages', rows))
            stopped.wait(.3)
    except Exception as exc:
        status('error', f'QQ 窗口接收失败（{type(exc).__name__}）。可以暂停后重新拉取；不会自动发送消息。')
    finally:
        if cap:
            cap.stop()


class WindowReceiver(QObject):
    messages = Signal(str, int, list)
    status = Signal(str, int, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = self.output = self.stop_event = None
        self.title, self.revision = '', -1
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.drain)

    def start(self, title, revision, metadata, catalog):
        self.stop()
        self.title, self.revision = title, revision
        context = multiprocessing.get_context('spawn')
        self.output, self.stop_event = context.Queue(), context.Event()
        self.process = context.Process(target=receive_selected,
            args=(self.output, self.stop_event, dict(metadata), list(catalog)), daemon=True)
        self.process.start()
        self.timer.start()

    def drain(self):
        if self.output is None:
            return
        for _ in range(30):
            if self.output is None:
                break
            try:
                packet = self.output.get_nowait()
            except (queue.Empty, OSError, ValueError):
                break
            if packet[0] == 'messages':
                self.messages.emit(self.title, self.revision, packet[1])
            elif packet[0] == 'status':
                self.status.emit(self.title, self.revision, packet[1], packet[2])
        if self.process is not None and not self.process.is_alive():
            self.status.emit(self.title, self.revision, 'error', 'QQ 窗口接收进程已停止，请重新拉取以重试。')
            self.stop()

    def stop(self):
        self.timer.stop()
        if self.stop_event:
            self.stop_event.set()
        if self.process:
            self.process.join(timeout=.1)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=.1)
            self.process.close()
        if self.output:
            self.output.close()
            self.output.cancel_join_thread()
        self.process = self.output = self.stop_event = None
