"""Incremental visible-message policy. Opening/scrolling a window is not a new reply."""
from __future__ import annotations

import re
from difflib import SequenceMatcher


_BADGE_SUFFIX_RE = re.compile(r'\s*[（(]\d+[)）]\s*$')


def normalize_title(value):
    collapsed = ' '.join(str(value or '').split())
    return _BADGE_SUFFIX_RE.sub('', collapsed).strip()


def choose_qq_window(metadata, catalog, windows):
    """Bind only an unambiguous exact title; never fall back to the QQ roster."""
    names = {normalize_title(metadata.get(key)) for key in ('display_name', 'remark', 'nickname')}
    names -= {'', 'QQ', '腾讯QQ'}
    identity = tuple(str(metadata.get(key, '')) for key in ('account', 'kind', 'peer'))
    for candidate in catalog:
        if candidate.get('platform', 'qq') != 'qq':
            continue
        other = tuple(str(candidate.get(key, '')) for key in ('account', 'kind', 'peer'))
        if other == identity:
            continue
        aliases = {normalize_title(candidate.get(key)) for key in ('display_name', 'remark', 'nickname')}
        if names & aliases:
            raise ValueError('列表中有同名 QQ 会话，无法安全绑定。请在 QQ 设置不同备注，再刷新列表。')
    matches = [window for window in windows if window['exe'].lower() == 'qq.exe'
               and normalize_title(window['title']) in names]
    if len(matches) != 1:
        if matches:
            raise ValueError('存在多个同名 QQ 对话窗口，请保留一个目标窗口后重试。')
        raise ValueError('请在 QQ 双击所选联系人或群，打开对应的独立聊天窗口；保持窗口未最小化。')
    return matches[0]


def _same(left, right):
    if left[0] != right[0]:
        return False
    first, second = re.sub(r'\s+', '', left[2]), re.sub(r'\s+', '', right[2])
    return first == second or (min(len(first), len(second)) >= 8
                               and SequenceMatcher(None, first, second).ratio() >= .94)


class VisibleMessageTracker:
    """Anchor to the previous visible tail. If it disappears, rebaseline conservatively."""
    def __init__(self):
        self.previous = None
        self.known = []

    def _remember(self, current):
        seen = []
        counts = []
        for row in current:
            index = next((i for i, item in enumerate(seen) if _same(item, row)), None)
            if index is None:
                seen.append(row)
                counts.append(1)
            else:
                counts[index] += 1
        for row, count in zip(seen, counts):
            match = next((item for item in self.known if _same(item[0], row)), None)
            if match is None:
                self.known.append([row, count])
            else:
                match[1] = max(match[1], count)
        self.known = self.known[-1000:]

    def update(self, lines):
        current = [tuple(row[:3]) for row in lines if len(row) >= 3 and str(row[2]).strip()]
        if not current:
            return [], 'empty'
        if self.previous is None:
            self.previous = current[-60:]
            self._remember(current)
            return [], 'baseline'
        old = self.previous
        # Prefer the longest overlap. New text above the old tail is a history scroll.
        best = None
        for length in range(min(len(old), len(current)), 0, -1):
            for start in range(len(current) - length + 1):
                if all(_same(a, b) for a, b in zip(old[-length:], current[start:start+length])):
                    best = start + length
                    break
            if best is not None:
                break
        self.previous = current[-60:]
        if best is None:
            self._remember(current)
            return [], 'rebaseline'
        new = []
        for index, row in enumerate(current):
            count = sum(_same(row, item) for item in current[:index+1])
            remembered = next((item[1] for item in self.known if _same(row, item[0])), 0)
            if index >= best and count > remembered:
                new.append(row)
        self._remember(current)
        return new, 'incremental'
