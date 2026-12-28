"""Recipient-scoped UIA editor access, isolated from Qt and bounded by a timeout.

Only editor drafts and conversation headings are read. No message history is read,
no control is invoked, and no Enter/Send action is exposed by this adapter.
"""
import ctypes
import multiprocessing
import re
import time


EDITOR_CLASSES = ('qq-msg-editor', 'mmui::ChatInputField',
                  'ChatInputField', 'RichEditComponent', 'ProseMirror', 'ExEditor')
EDITOR_NAMES = {'输入', '输入消息', '输入消息...', '输入消息…', '消息输入框',
                '聊天输入', '聊天输入框', 'Type a message', 'Message'}


def chat_name(value):
    return re.sub(r'\s*[（(]\d+(?:人)?[）)]\s*$', '', value or '').strip()


def draft_text(value):
    """QQ NT ProseMirror empty composers report a lone newline or single placeholder space."""
    if value in ('\n', '\r\n', ' ', '\xa0', '\u200b', '\ufeff'):
        return ''
    return value


def choose_editor(candidates, app_key, expected_chat):
    """Prefer explicit composer semantics; never choose a generic search Edit."""
    matches = []
    for item in candidates:
        if not item['enabled'] or item['password']:
            continue
        # QQ NT exposes its composer as a Pane whose class list contains
        # "ExEditor-qq-msg-editor"; WeChat uses comparable custom class names.
        # Match class-name markers as substrings so dynamic suffixes still work.
        classes = item['class'].lower()
        known = any(name.lower() in classes for name in EDITOR_CLASSES)
        rect = item.get('rect') or ()
        boxed = len(rect) == 4 and rect[2] > rect[0] and rect[3] > rect[1]
        # QQ NT's ProseMirror composer reports IsOffscreen=True even though its
        # live rectangle is valid and clickable. Only that Chromium editor family
        # gets this exemption; other offscreen controls stay rejected.
        chromium_editor = 'prosemirror' in classes or 'exeditor' in classes
        if item['offscreen'] and not (chromium_editor and boxed):
            continue
        labelled = item['type'] == 50004 and (item['name'] in EDITOR_NAMES or
                   (expected_chat and chat_name(item['name']) == chat_name(expected_chat)))
        # Generic editors are allowed only by synthetic tests, never a chat profile.
        # Internal editor decorations (e.g. ProseMirror-trailingBreak) also carry
        # the class marker, but have no clickable rectangle. Only the real
        # composer has geometry; a marker without a box is never an input target.
        if (known and boxed) or labelled or (app_key == 'synthetic' and item['type'] == 50004):
            score = 3 if (known and boxed and item['type'] == 50004) else (2 if known else 1)
            matches.append((score, item))
    if not matches:
        raise RuntimeError('未找到可识别的聊天输入控件；请打开目标对话并露出输入框，当前版本未开放控件时可手动粘贴')
    best = max(score for score, _ in matches)
    matches = [item for score, item in matches if score == best]
    if len(matches) != 1:
        raise RuntimeError('检测到多个聊天输入控件，已停止填入；请只保留当前目标对话')
    return matches[0]


class _Composer:
    def __init__(self, hwnd, app_key, expected_chat):
        from uiautomation import uiautomation as auto
        from app.fill import window_identity
        self.auto = auto
        self.window_identity = window_identity
        self.hwnd, self.app_key, self.chat = hwnd, app_key, expected_chat
        self.identity = window_identity(hwnd)
        self.root = auto.ControlFromHandle(hwnd)
        self.client = auto._AutomationClient.instance().IUIAutomation
        self.editor = None

    def _find(self, property_id, value):
        condition = self.client.CreatePropertyCondition(property_id, value)
        elements = self.root.Element.FindAll(4, condition)  # Descendants, provider-filtered
        return [self.auto.Control.CreateControlFromElement(elements.GetElement(i))
                for i in range(elements.Length)]

    def _verify(self):
        if self.window_identity(self.hwnd) != self.identity:
            raise RuntimeError('聊天窗口身份已变化，已停止填入')
        if self.editor:
            top = self.editor.GetTopLevelControl()
            if (not top or top.NativeWindowHandle != self.hwnd or
                    not self.editor.IsEnabled or self.editor.IsPassword or
                    (self.editor.IsOffscreen and not self._valid_rect())):
                raise RuntimeError('聊天输入控件已变化或不可编辑，已停止填入')
        if self.app_key == 'synthetic':
            return
        expected = chat_name(self.chat)
        if not expected or expected in {'当前会话', 'QQ', '微信', 'WeChat', 'Weixin'}:
            raise RuntimeError('尚未确认目标联系人或群，已停止填入')
        headers = self._find(30012, 'chat-header__contact-name')
        if headers:
            if len(headers) != 1 or chat_name(headers[0].Name) != expected:
                raise RuntimeError('当前聊天标题与所选会话不一致，已停止填入')
            return
        if chat_name(self.identity[1]) == expected:
            return
        if self.editor and chat_name(self.editor.Name) == expected:
            return
        # Embedded layouts: exact title, above the composer in the same pane.
        # Query only that title, never enumerate/read message text or the roster.
        if self.editor:
            edit_rect = self.editor.BoundingRectangle
            titles = self._find(30005, self.chat)  # NameProperty
            if not titles and expected != self.chat:
                titles = self._find(30005, expected)
            titles = [c for c in titles if c.ControlType in (50000, 50020) and not c.IsOffscreen
                      and chat_name(c.Name) == expected
                      and c.BoundingRectangle.left >= edit_rect.left - 40
                      and c.BoundingRectangle.bottom <= edit_rect.top]
            if len(titles) == 1:
                return
        raise RuntimeError('无法核对输入控件对应的联系人或群，已停止自动填入')

    def _valid_rect(self):
        try:
            rect = self.editor.BoundingRectangle
            top = self.editor.GetTopLevelControl()
            frame = top.BoundingRectangle if top else None
        except Exception:
            return False
        if (rect.right <= rect.left or rect.bottom <= rect.top or
                not frame or frame.right <= frame.left or frame.bottom <= frame.top):
            return False
        return (rect.left >= frame.left - 4 and rect.right <= frame.right + 4 and
                rect.top >= frame.top - 4 and rect.bottom <= frame.bottom + 4)

    def _opaque(self):
        classes = (self.editor.ClassName or '').lower()
        # Chromium contenteditable exposes no reliable UIA keyboard-focus flag.
        return 'prosemirror' in classes or 'exeditor' in classes

    def _foreground(self):
        return ctypes.windll.user32.GetForegroundWindow() == self.hwnd

    def locate(self):
        auto = self.auto
        # Query candidate metadata, not Value/Text, until one composer is selected.
        # A custom composer (QQ NT's ProseMirror pane) is not exposed as Edit, and
        # Chromium lazily builds its UIA tree ~150-400ms after foreground activation.
        markers = tuple(name.lower() for name in EDITOR_CLASSES)
        candidates = []
        attempts = 5 if self.app_key == 'qq' else 2
        for attempt in range(attempts):
            elements = self.root.Element.FindAll(4, self.client.CreateTrueCondition())
            candidates = []
            for i in range(elements.Length):
                element = elements.GetElement(i)
                try:
                    control_type = element.CurrentControlType
                    class_name = element.CurrentClassName or ''
                except Exception:
                    continue
                if control_type != 50004 and not any(marker in class_name.lower() for marker in markers):
                    continue
                try:
                    control = auto.Control.CreateControlFromElement(element)
                    rect = control.BoundingRectangle
                    candidates.append(dict(control=control, type=control.ControlType, name=control.Name,
                                           **{'class': control.ClassName}, enabled=control.IsEnabled,
                                           password=control.IsPassword, offscreen=control.IsOffscreen,
                                           rect=(rect.left, rect.top, rect.right, rect.bottom)))
                except Exception:
                    # A virtualized list can replace elements while a chat updates.
                    continue
            if candidates or attempt == attempts - 1:
                break
            time.sleep(.16)
        self.editor = choose_editor(candidates, self.app_key, self.chat)['control']
        self.runtime_id = tuple(self.editor.GetRuntimeId())
        self._verify()
        self.value = self.editor.GetPattern(auto.PatternId.ValuePattern)
        if self.value and self.value.IsReadOnly:
            raise RuntimeError('聊天输入控件为只读，已停止填入')
        cls_name = self.editor.ClassName or ''
        # 微信 4.x (mmui::ChatInputField) 的 Qt ValuePattern.SetValue 可能不触发富文本发送态，
        # 走聚焦 + Ctrl+V 粘贴并用 ValuePattern/TextPattern 读回核验最稳妥。
        prefer_paste = 'mmui::chatinputfield' in cls_name.lower()
        return {'text': self.read(), 'writable': bool(self.value) and not prefer_paste,
                'class': cls_name}

    def read(self):
        self._verify()
        if self.value:
            return self.value.Value
        pattern = self.editor.GetPattern(self.auto.PatternId.TextPattern)
        if pattern:
            # Treat the empty-composer sentinel as empty so read-back compares
            # the pasted text rather than a synthetic leading newline.
            return draft_text(pattern.DocumentRange.GetText(-1))
        # Some Chromium contenteditable implementations expose only text children.
        # Reading is strictly scoped to the selected editor subtree.
        condition = self.client.CreatePropertyCondition(30003, 50020)
        children = self.editor.Element.FindAll(4, condition)
        if children.Length:
            raw = ''.join(children.GetElement(i).CurrentName for i in range(children.Length))
            return draft_text(raw)
        # No readable pattern/children is unknown, not proof of an empty draft.
        return None

    def write(self, before, expected):
        self._verify()
        if not self.value or self.value.IsReadOnly or self.read() != before:
            raise RuntimeError('输入框草稿或编辑能力已变化，已停止写入')
        if not self.value.SetValue(expected, waitTime=0):
            raise RuntimeError('直接写入未获确认，未自动重试；请检查输入框')

    def focused(self):
        self._verify()
        if self._opaque():
            # Chromium reports the focused control as the renderer/document,
            # not the ProseMirror node. The Win32 foreground check plus the
            # post-paste text read-back is the reliable signal here.
            return self._foreground()
        try:
            if self.editor.HasKeyboardFocus and self._foreground():
                return True
        except Exception:
            pass
        focused = self.auto.GetFocusedControl()
        return bool(focused and tuple(focused.GetRuntimeId()) == self.runtime_id)

    def focus(self):
        self._verify()
        # A Chromium contenteditable ignores UIA SetFocus for keyboard input;
        # fill_control will use the live control rectangle to click it instead.
        if self._opaque():
            return False
        self.editor.SetFocus()
        deadline = time.monotonic() + .25
        while True:
            if self.focused():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(.02)

    def point(self):
        self._verify()
        rect = self.editor.BoundingRectangle
        parent = self.editor
        for _ in range(3):
            if rect.right > rect.left and rect.bottom > rect.top:
                return round((rect.left + rect.right) / 2), round((rect.top + rect.bottom) / 2)
            parent = parent.GetParentControl()
            if not parent:
                break
            rect = parent.BoundingRectangle
        raise RuntimeError('聊天输入控件边界不可用')


def _serve(connection, hwnd, app_key, expected_chat):
    try:
        editor = _Composer(hwnd, app_key, expected_chat)
        while True:
            method, args = connection.recv()
            if method == 'close':
                return
            if method not in {'locate', 'read', 'write', 'focus', 'focused', 'point'}:
                return
            result = getattr(editor, method)(*args)
            connection.send((True, result))
    except (EOFError, BrokenPipeError):
        pass
    except Exception as error:
        # Provider exceptions can contain draft content. Never forward their text.
        reason = str(error) if type(error) is RuntimeError else '输入控件服务异常，请确认客户端版本与运行权限'
        try:
            connection.send((False, reason))
        except (EOFError, BrokenPipeError, OSError):
            pass
    finally:
        connection.close()


class UIAComposer:
    """Short-lived isolated COM provider. Hung calls cannot hang app shutdown."""
    def __init__(self, hwnd, app_key, expected_chat, timeout=2.5):
        self.timeout = timeout
        context = multiprocessing.get_context('spawn')
        self.connection, child = context.Pipe()
        self.process = context.Process(target=_serve, args=(child, hwnd, app_key, expected_chat), daemon=True)
        self.process.start()
        child.close()

    def call(self, method, *args):
        try:
            self.connection.send((method, args))
            if not self.connection.poll(self.timeout):
                raise RuntimeError('输入控件响应超时，已停止操作；请检查输入框，未自动重试')
            success, result = self.connection.recv()
        except (EOFError, BrokenPipeError, OSError):
            raise RuntimeError('输入控件连接中断，已停止操作；请检查输入框') from None
        if not success:
            raise RuntimeError(result)
        return result

    def locate(self): return self.call('locate')
    def read(self): return self.call('read')
    def write(self, before, expected): return self.call('write', before, expected)
    def focus(self): return self.call('focus')
    def focused(self): return self.call('focused')
    def point(self): return self.call('point')

    def __enter__(self): return self

    def __exit__(self, *_):
        try:
            if self.process.is_alive():
                self.connection.send(('close', ()))
                self.process.join(.15)
        except (BrokenPipeError, EOFError, OSError):
            pass
        finally:
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(.5)
            self.connection.close()
            self.process.close()
