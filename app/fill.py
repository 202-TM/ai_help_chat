# -*- coding: utf-8 -*-
"""Bounded, focus-checked chat paste. Never sends Enter or clicks Send."""
import ctypes
from ctypes import wintypes as w
import time
from core.fill_target import fill_control

u32=ctypes.WinDLL('user32',use_last_error=True)
k32=ctypes.WinDLL('kernel32',use_last_error=True)
dwm=ctypes.WinDLL('dwmapi',use_last_error=True)
ULONG_PTR=w.WPARAM


class MOUSEINPUT(ctypes.Structure):
    _fields_=[('dx',w.LONG),('dy',w.LONG),('mouseData',w.DWORD),('dwFlags',w.DWORD),('time',w.DWORD),('dwExtraInfo',ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_=[('wVk',w.WORD),('wScan',w.WORD),('dwFlags',w.DWORD),('time',w.DWORD),('dwExtraInfo',ULONG_PTR)]


class INPUTUNION(ctypes.Union):
    _fields_=[('mi',MOUSEINPUT),('ki',KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_=('event',)
    _fields_=[('type',w.DWORD),('event',INPUTUNION)]


class GUITHREADINFO(ctypes.Structure):
    _fields_=[('cbSize',w.DWORD),('flags',w.DWORD),
              *[(name,w.HWND) for name in ('hwndActive','hwndFocus','hwndCapture','hwndMenuOwner','hwndMoveSize','hwndCaret')],
              ('rcCaret',w.RECT)]


def _bind(dll,name,args,result):
    fn=getattr(dll,name);fn.argtypes=args;fn.restype=result;return fn


_bind(k32,'GetCurrentThreadId',[],w.DWORD)
_bind(k32,'GlobalAlloc',[w.UINT,ctypes.c_size_t],w.HGLOBAL)
_bind(k32,'GlobalLock',[w.HGLOBAL],ctypes.c_void_p)
_bind(k32,'GlobalUnlock',[w.HGLOBAL],w.BOOL)
_bind(k32,'GlobalFree',[w.HGLOBAL],w.HGLOBAL)
for name,args,result in [
    ('IsWindow',[w.HWND],w.BOOL),('IsIconic',[w.HWND],w.BOOL),('ShowWindow',[w.HWND,ctypes.c_int],w.BOOL),
    ('GetForegroundWindow',[],w.HWND),('SetForegroundWindow',[w.HWND],w.BOOL),
    ('BringWindowToTop',[w.HWND],w.BOOL),
    ('SetWindowPos',[w.HWND,w.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,w.UINT],w.BOOL),
    ('AllowSetForegroundWindow',[w.DWORD],w.BOOL),
    ('GetWindowThreadProcessId',[w.HWND,ctypes.POINTER(w.DWORD)],w.DWORD),
    ('GetWindowTextW',[w.HWND,w.LPWSTR,ctypes.c_int],ctypes.c_int),
    ('GetWindowRect',[w.HWND,ctypes.POINTER(w.RECT)],w.BOOL),
    ('AttachThreadInput',[w.DWORD,w.DWORD,w.BOOL],w.BOOL),
    ('GetGUIThreadInfo',[w.DWORD,ctypes.POINTER(GUITHREADINFO)],w.BOOL),
    ('GetAncestor',[w.HWND,w.UINT],w.HWND),('WindowFromPoint',[w.POINT],w.HWND),
    ('GetCursorPos',[ctypes.POINTER(w.POINT)],w.BOOL),('SetCursorPos',[ctypes.c_int,ctypes.c_int],w.BOOL),
    ('SendInput',[w.UINT,ctypes.POINTER(INPUT),ctypes.c_int],w.UINT),
    ('GetAsyncKeyState',[ctypes.c_int],w.SHORT),('OpenClipboard',[w.HWND],w.BOOL),
    ('EmptyClipboard',[],w.BOOL),('SetClipboardData',[w.UINT,w.HANDLE],w.HANDLE),('CloseClipboard',[],w.BOOL),
    ('GetClassNameW',[w.HWND,w.LPWSTR,ctypes.c_int],ctypes.c_int),
    ('GetWindowLongW',[w.HWND,ctypes.c_int],w.LONG),
    ('SendMessageTimeoutW',[w.HWND,w.UINT,w.WPARAM,w.LPARAM,w.UINT,w.UINT,ctypes.POINTER(ULONG_PTR)],w.LPARAM),
    ('PeekMessageW',[ctypes.POINTER(w.MSG),w.HWND,w.UINT,w.UINT,w.UINT],w.BOOL),
]:_bind(u32,name,args,result)
_bind(dwm,'DwmGetWindowAttribute',[w.HWND,w.DWORD,ctypes.c_void_p,w.DWORD],w.LONG)
if hasattr(u32,'GetDpiForWindow'):_bind(u32,'GetDpiForWindow',[w.HWND],w.UINT)
if hasattr(u32,'SetThreadDpiAwarenessContext'):_bind(u32,'SetThreadDpiAwarenessContext',[ctypes.c_void_p],ctypes.c_void_p)


def window_identity(hwnd):
    if not u32.IsWindow(hwnd):raise RuntimeError('聊天窗口已经关闭，请重新开启采集')
    pid=w.DWORD();u32.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
    title=ctypes.create_unicode_buffer(1024);u32.GetWindowTextW(hwnd,title,1024)
    return pid.value,title.value


def set_clipboard(text):
    data=text.encode('utf-16-le')+b'\0\0'
    for _ in range(10):
        if not u32.OpenClipboard(None):time.sleep(.03);continue
        handle=None;transferred=False
        try:
            if not u32.EmptyClipboard():raise RuntimeError('剪贴板暂不可写')
            handle=k32.GlobalAlloc(2,len(data))
            if not handle:raise RuntimeError('无法分配剪贴板内存')
            pointer=k32.GlobalLock(handle)
            if not pointer:raise RuntimeError('无法锁定剪贴板内存')
            ctypes.memmove(pointer,data,len(data));k32.GlobalUnlock(handle)
            if not u32.SetClipboardData(13,handle):raise RuntimeError('无法写入剪贴板')
            transferred=True;return
        finally:
            if handle and not transferred:k32.GlobalFree(handle)
            u32.CloseClipboard()
    raise RuntimeError('剪贴板被占用，请稍后重试')


def _key(vk,up=False):
    packet=INPUT();packet.type=1;packet.ki=KEYBDINPUT(vk,0,2 if up else 0,0,0);return packet


def _send(packets):
    array=(INPUT*len(packets))(*packets)
    return int(u32.SendInput(len(array),array,ctypes.sizeof(INPUT)))


class WindowsPaste:
    identity=staticmethod(window_identity)
    set_clipboard=staticmethod(set_clipboard)

    def restore(self,hwnd):
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd,9)
            deadline=time.monotonic()+.6
            while u32.IsIconic(hwnd) and time.monotonic()<deadline:time.sleep(.02)
        if u32.IsIconic(hwnd):raise RuntimeError('聊天窗口仍处于最小化状态')

    def activate(self,hwnd):
        current=k32.GetCurrentThreadId();attached=[]
        message=w.MSG();u32.PeekMessageW(ctypes.byref(message),None,0,0,0)
        # 突破 Windows 前台锁：先把目标窗口提到顶层 Z 序再立即取消置顶，不触发 Alt 菜单。
        swp_flags=0x0001|0x0002|0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
        try:
            u32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass
        try:
            for window in (u32.GetForegroundWindow(),hwnd):
                tid=u32.GetWindowThreadProcessId(window,None) if window else 0
                if tid and tid!=current and tid not in attached and u32.AttachThreadInput(current,tid,True):attached.append(tid)
            u32.SetWindowPos(hwnd,ctypes.c_void_p(-1),0,0,0,0,swp_flags)
            u32.SetWindowPos(hwnd,ctypes.c_void_p(-2),0,0,0,0,swp_flags)
            u32.BringWindowToTop(hwnd)
            deadline=time.monotonic()+.7
            while time.monotonic()<deadline:
                u32.SetForegroundWindow(hwnd)
                if u32.GetForegroundWindow()==hwnd:return
                u32.BringWindowToTop(hwnd)
                time.sleep(.025)
        finally:
            for tid in reversed(attached):u32.AttachThreadInput(current,tid,False)
        raise RuntimeError('无法激活聊天窗口，请先点击聊天软件，并确认两边运行权限一致')

    def bounds(self,hwnd):
        rect=w.RECT()
        if dwm.DwmGetWindowAttribute(hwnd,9,ctypes.byref(rect),ctypes.sizeof(rect))!=0:
            if not u32.GetWindowRect(hwnd,ctypes.byref(rect)):raise RuntimeError('无法取得聊天窗口坐标')
        return rect.left,rect.top,rect.right,rect.bottom

    def dpi(self,hwnd):return (u32.GetDpiForWindow(hwnd) if hasattr(u32,'GetDpiForWindow') else 96) or 96

    def cursor(self):
        point=w.POINT();u32.GetCursorPos(ctypes.byref(point));return point.x,point.y

    def wait_modifiers_released(self):
        deadline=time.monotonic()+.25
        while True:
            if not any(u32.GetAsyncKeyState(v)&0x8000 for v in (0x10,0x11,0x12,0x5B,0x5C)):return
            if time.monotonic()>=deadline:raise RuntimeError('请松开 Ctrl、Shift、Alt、Win 键后再填入')
            time.sleep(.02)

    def _focus(self,hwnd):
        info=GUITHREADINFO();info.cbSize=ctypes.sizeof(info)
        if not u32.GetGUIThreadInfo(0,ctypes.byref(info)):return None
        return info.hwndFocus if info.hwndFocus and u32.GetAncestor(info.hwndFocus,2)==hwnd else None

    def require_focus(self,hwnd):
        focus=self._focus(hwnd)
        if u32.GetForegroundWindow()!=hwnd or not focus:raise RuntimeError('聊天输入焦点已丢失，未继续粘贴')
        name=ctypes.create_unicode_buffer(128);u32.GetClassNameW(focus,name,128)
        if 'button' in name.value.lower():raise RuntimeError('焦点落在工具按钮，已停止填入')
        if 'edit' in name.value.lower() and u32.GetWindowLongW(focus,-16)&0x20:
            raise RuntimeError('焦点落在密码输入框，已停止填入')

    def click_composer(self,hwnd,point):
        for _ in range(2):
            owner=u32.WindowFromPoint(w.POINT(*point))
            if not owner or u32.GetAncestor(owner,2)!=hwnd:raise RuntimeError('输入区被其他窗口遮挡，请露出聊天输入区后重试')
            name=ctypes.create_unicode_buffer(128);u32.GetClassNameW(owner,name,128)
            native_editor='edit' in name.value.lower()
            if not u32.SetCursorPos(*point):raise RuntimeError('无法定位聊天输入区')
            down,up=INPUT(),INPUT();down.mi.dwFlags=2;up.mi.dwFlags=4
            count=_send([down,up])
            if count!=2:
                if count:_send([up])
                raise RuntimeError('输入点击被系统拦截，请检查聊天软件与助手的运行权限')
            earliest=time.monotonic()+.06
            deadline=time.monotonic()+.4
            while time.monotonic()<deadline:
                focus=self._focus(hwnd)
                if (time.monotonic()>=earliest and u32.GetForegroundWindow()==hwnd and focus
                        and (not native_editor or focus==owner)):
                    return
                time.sleep(.02)
        raise RuntimeError('未能取得聊天输入焦点，已仅复制回复')

    def edit_text(self,hwnd):
        focus=self._focus(hwnd)
        if not focus:return None
        name=ctypes.create_unicode_buffer(128);u32.GetClassNameW(focus,name,128)
        if 'edit' not in name.value.lower():return None
        result=ULONG_PTR()
        if not u32.SendMessageTimeoutW(focus,14,0,0,2,80,ctypes.byref(result)) or result.value>32768:return None
        buffer=ctypes.create_unicode_buffer(result.value+1)
        if not u32.SendMessageTimeoutW(focus,13,len(buffer),ctypes.cast(buffer,ctypes.c_void_p).value,2,80,ctypes.byref(result)):return None
        return buffer.value

    def paste_keys(self):
        packets=[_key(0x11),_key(0x23),_key(0x23,True),_key(0x11,True),
                 _key(0x11),_key(0x56),_key(0x56,True),_key(0x11,True)]
        count=_send(packets)
        if count!=len(packets):
            if count:_send([_key(0x11,True)])
            raise RuntimeError('系统未完整接受粘贴，已停止重试以防重复；请检查输入框或手动粘贴')
        # SendInput acknowledges queued input, not completion in the target GUI.
        # Keep the pointer stable until the click/key queue has had a turn.
        time.sleep(.08)

    def caret_end(self):
        packets=[_key(0x11),_key(0x23),_key(0x23,True),_key(0x11,True)]
        count=_send(packets)
        if count!=len(packets):
            if count:_send([_key(0x11,True)])
            raise RuntimeError('系统未完整接受光标移动，已停止填入以防草稿插到中间')
        time.sleep(.05)

    def restore_cursor(self,old,point):
        if self.cursor()==point:u32.SetCursorPos(*old)


def focus_window(hwnd):
    """恢复（若已最小化）并将指定聊天窗口置顶聚焦到前台。"""
    if not hwnd or not u32.IsWindow(hwnd):
        raise RuntimeError('聊天窗口已关闭，请先重新打开对应聊天窗口')
    native = WindowsPaste()
    native.restore(hwnd)
    native.activate(hwnd)


def fill(hwnd,area,text,*,frame_size=None,expected_pid=None,expected_title=None,guard=None,
         app_key=None,expected_chat=None):
    from app.uia_composer import UIAComposer
    from core.fill_target import paste_once
    context=u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4)) if hasattr(u32,'SetThreadDpiAwarenessContext') else None
    try:
        try:
            with UIAComposer(hwnd,app_key,expected_chat) as editor:
                return fill_control(WindowsPaste(),editor,hwnd,text,expected_pid=expected_pid,
                                    expected_title=expected_title,guard=guard)
        except RuntimeError as exc:
            # 若目标窗口已核验标题且未开放 UIA 输入控件（如部分客户端），允许在未写过的前提下退回坐标点击粘贴。
            if '未找到可识别的聊天输入控件' not in str(exc) or not area:
                raise
            return paste_once(WindowsPaste(),hwnd,area,text,frame_size=frame_size,
                              expected_pid=expected_pid,expected_title=expected_title,guard=guard)
    finally:
        if context:u32.SetThreadDpiAwarenessContext(context)
