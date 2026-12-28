# -*- coding: utf-8 -*-
"""消息区截图 → 谁说了什么。RapidOCR 吃 numpy，不落盘。"""
import difflib
import hashlib
import re
import time

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from app.chatapps import DEFAULT, ChatApp

_ENGINES: dict = {}   # backend name -> engine, shared per process
_FELL_BACK = set()    # backends that failed once; don't retry every frame


def _engine(app: ChatApp = DEFAULT):
    """OCR 引擎全进程共用：一个实例 ~40MB，每个会话一个 Reader，不能各带一个。
    det_limit_type 默认 'min' 会把小图放大到短边 736，裁小反而更慢；必须 'max'。

    RapidOCR 的内置模型只有中英文，韩日文全是乱码，所以这类界面走 Windows 自带 OCR
    （离线、随系统语言包装好，见 app/ocr_windows.py）；没有对应识别器就退回 RapidOCR。"""
    want = app.ocr if app.ocr not in _FELL_BACK else "rapidocr"
    if want not in _ENGINES:
        if want == "windows":
            try:
                from app.ocr_windows import WindowsOcr
                _ENGINES[want] = WindowsOcr()
            except Exception:
                _FELL_BACK.add("windows")
                return _engine(app)
        else:
            _ENGINES[want] = RapidOCR(intra_op_num_threads=4, det_limit_type="max",
                                      det_limit_side_len=4000)
    return _ENGINES[want]


_CAPTION_ICON_GLYPHS = frozenset({
    "口", "□", "▢", "■", "×", "✕", "✖", "x", "X",
    "-", "—", "–", "_", "一", "·", "...", "…", "|", "○", "o", "O",
})


def read_title(header, app: ChatApp = DEFAULT):
    """面板头部那一条截图 → 会话名（numpy RGB）。
    排除右侧窗口控制按钮（最小化 —、最大化 □ 易被 OCR 误识成「口」、关闭 ×）与右侧工具图标，
    在左侧标题区取最靠上的一行、同一行里最左的文本；群聊成员数「(422)」去掉。
    认不出返回 ""。一次约 60ms，所以调用方只在头部像素变了时才问。"""
    res, _ = _engine(app)(header, use_cls=False)
    if not res:
        return ""
    H, W = header.shape[:2]
    candidates = []
    for item in res:
        box, raw_text = item[0], item[1]
        cleaned = (raw_text or "").strip()
        if not cleaned:
            continue
        x0 = min(p[0] for p in box)
        x1 = max(p[0] for p in box)
        y0 = min(p[1] for p in box)
        y1 = max(p[1] for p in box)
        # 右侧 40% 属于窗口控制按钮（— □ ×）与通话/更多图标，绝不是会话名
        if W > 0 and x0 >= 0.60 * W:
            continue
        # 顶栏上沿（y1 <= 0.42*H）且偏中右位置的单字符几何噪声也排除
        if H > 0 and W > 0 and x0 >= 0.42 * W and y1 <= 0.45 * H:
            continue
        # 偶发把极顶部的控制按钮/分割符误识为单字符噪声（如「口」「一」「×」）
        if H > 0 and cleaned in _CAPTION_ICON_GLYPHS and y0 < 0.25 * H and (x1 - x0) <= max(28, 0.08 * W):
            continue
        candidates.append(item)
    if not candidates:
        return ""
    first = min(candidates, key=lambda r: min(p[1] for p in r[0]))
    top_y = min(p[1] for p in first[0])
    bot_y = max(p[1] for p in first[0])
    row = top_y + max(1.0, bot_y - top_y)  # 框底：顶在这之上的算同一行
    same_row = [r for r in candidates if min(p[1] for p in r[0]) < row]
    text = min(same_row, key=lambda r: min(p[0] for p in r[0]))[1]
    return re.sub(r"\s*[（(]\d+[)）]\s*$", "", text.strip())


def who_said(chat, box, app: ChatApp = DEFAULT):
    """按 OCR 框里的颜色分类，不看 x 坐标。返回 (谁, 底色, 墨高)：
    先看底色平不平：框里众数颜色占比 <45% 就是图片（头像/照片/表情包）里的字 → None 丢掉。
    绿底 → me；非绿且文字对底色对比度 ≥150 → her；其余（引用块、群里的发言人名、时间戳、系统提示、
    链接卡片描述——都是灰字，对比度 80~95）→ "gray"。
    实测：气泡正文对比度 178~208，me 绿泡 142~150，灰字 ≤ 93。深浅主题都靠这套。
    哪种底色算 "me" 由 app.is_me 决定（微信绿 / KakaoTalk 黄 / QQ 蓝）。
    墨高 = 框里最长一段连续有字的行数（OCR 框对小字有固定 padding、还会蹭到上下行，不能拿框高比大小）。"""
    xs, ys = [p[0] for p in box], [p[1] for p in box]
    pad = app.probe_pad
    ymin, ymax = max(0, int(min(ys)) - pad), min(chat.shape[0], int(max(ys)) + pad)
    xmin, xmax = max(0, int(min(xs)) - pad), min(chat.shape[1], int(max(xs)) + pad)
    reg = chat[ymin:ymax, xmin:xmax].astype(int)
    if reg.size == 0:
        return None, None, 0
    vals, cnt = np.unique(reg.reshape(-1, 3), axis=0, return_counts=True)
    bg = vals[cnt.argmax()]
    if cnt.max() / reg.shape[0] / reg.shape[1] < 0.45:
        # 文字必须落在平底色上：WGC 帧是精确像素，气泡/面板里众数颜色占 0.56~0.82，
        # 头像/照片/表情包里只有 0.1~0.3——那是图片里的字，不是消息。
        # ponytail: 只对精确像素的帧成立；缩放/压缩过的截图（比如拿预览窗再截一次的图）底色会糊成几百种颜色，全会被当图片。
        return None, bg, 0
    diff = np.abs(reg @ [0.299, 0.587, 0.114] - bg @ [0.299, 0.587, 0.114])
    ink_h = best = 0
    for r in (diff > 60).any(axis=1):
        best = best + 1 if r else 0
        ink_h = max(ink_h, best)
    if app.is_me(bg):  # 自己的气泡：微信绿、KakaoTalk #FEE500、QQ #0099FF（见 app/chatapps.py）
        return "me", bg, ink_h
    return ("her" if diff.max() >= 150 else "gray"), bg, ink_h


def similar(a, b):
    """同一段像素挪个位置 OCR 会抖（「傻逼了」↔「傻逼」、「不好意思」↔「不好竟思」），按相似度判同一条。"""
    if a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75:
        return True
    return len(a) == len(b) >= 3 and sum(x != y for x, y in zip(a, b)) <= 1  # 短句错一个字


def qq_bubble_side(chat, box, background):
    """Resolve custom QQ skins by a flat bubble's side; ambiguous bubbles are ignored."""
    height, width = chat.shape[:2]
    left, right = int(min(p[0] for p in box)), int(max(p[0] for p in box))
    for y in (int(min(p[1] for p in box))-2, int(max(p[1] for p in box))+2):
        if not 0 <= y < height or not 0 <= left < right < width:
            continue
        mask = np.abs(chat[y].astype(int) - background).sum(axis=1) <= 6
        if not mask[left:right+1].all():
            continue
        a, b = left, right
        while a > 0 and mask[a-1]:
            a -= 1
        while b < width-1 and mask[b+1]:
            b += 1
        if a <= width*.25 and b < width*.85:
            return 'her'
        if a > width*.25 and b >= width*.75:
            return 'me'
    return None


class Reader:
    """一个会话一个 Reader：lh/seen 各自算各自的，切走再切回来不会把旧消息当新的重报一遍。"""

    def __init__(self, app: ChatApp = DEFAULT, *, geometry_side=False):
        self.app = app
        self.geometry_side = geometry_side
        self.ocr = None  # 惰性初始化：走 UIA 直读时不加载 OCR 引擎，节省启动时间与内存
        self.lh = None  # 正常气泡字高，头一帧定
        self.seen = []  # [(who, name, text)]，累计，封顶 500
        self.last_boxes = []  # 调试视图用：[(x0,y0,x1,y1,kind,text)]，消息区裁剪坐标
        self.last_ms = 0  # 上一帧 OCR 耗时

    def read(self, chat, pane_bg):
        """→ [(who, name, text, y)]，同一气泡的多行已合并。who ∈ me/her；name 群聊里是发言人，单聊 None。
        顺带把每个框的分类记进 self.last_boxes（调试视图画框用，几十个 tuple，不开也不亏）。"""
        if self.ocr is None:
            self.ocr = _engine(self.app)
        skip = self.app.trim_top(chat)   # 群聊置顶公告等：不是消息，整块跳过
        if skip:
            chat = chat[skip:]
        t0 = time.perf_counter()
        res, _ = self.ocr(chat, use_cls=False)
        self.last_ms = int((time.perf_counter() - t0) * 1000)
        self.last_boxes = []
        W = chat.shape[1]
        # 群聊：每条 her 气泡上方一行灰色发言人名（靠左、短、不带冒号、印在面板底色上），从上往下扫，名字带给后面的气泡。
        # 引用块/时间戳/公告带冒号，链接卡片灰字印在气泡底色上，都不会被当成名字。
        # ponytail: 名字行被 OCR 漏掉时会挂到上一个人头上。
        name, raw = None, []
        for box, text, _ in sorted(res or [], key=lambda r: r[0][0][1]):
            kind, bg, h = who_said(chat, box, self.app)
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            rect = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))
            # 印在面板底色上的字都不是消息：气泡自带底色。微信的发言人名是灰字，
            # KakaoTalk 的是深色（对比度跟正文一样），所以不能只看 kind == "gray"。
            on_pane = np.abs(bg - pane_bg).sum() <= 6
            if kind == "gray" or (on_pane and kind == "her"):
                taken = bool(on_pane and box[0][0] < 0.25 * W and len(text) <= 16
                             and not re.search("[:：]", text))
                if taken:
                    name = text
                self.last_boxes.append(rect + ("name" if taken else "gray", text))
                continue
            if kind is None or (self.lh and h < 0.6 * self.lh):
                # 字比正常气泡小得多 = 图片消息（截图/表情包）里的字，不是气泡
                self.last_boxes.append(rect + ("image" if kind is None else "tiny", text))
                continue
            if self.geometry_side and self.app.key == 'qq':
                kind = qq_bubble_side(chat, box, bg)
                if kind is None:
                    self.last_boxes.append(rect + ("uncertain", text))
                    continue
            self.last_boxes.append(rect + (kind, text))
            raw.append((kind, name if kind == "her" else None, text, box[0][1], box[2][1], h))
        if not self.lh and len(raw) >= 3:
            self.lh = float(np.median([r[5] for r in raw]))
        # 同一气泡的多行合并：同人、上一行底到这一行顶的间距不到半个字高（不同气泡之间至少隔一个字高）
        lines = []
        for who, nm, text, top, bottom, h in raw:
            if lines and lines[-1][0] == who and lines[-1][1] == nm and top - lines[-1][4] < 0.6 * (self.lh or h):
                lines[-1][2] += self.app.join + text
                lines[-1][4] = bottom
            else:
                lines.append([who, nm, text, top, bottom])
        out = [(w, n, t, y) for w, n, t, y, _ in lines]
        # 从全屏补齐文字之间的图片，排除文字所在的气泡及灰字行。
        excluded = [box[:4] for box in self.last_boxes if box[4] in ("me", "her", "name", "gray")]
        visual = _detect_visual_bubbles(chat, pane_bg, exclude_boxes=excluded)
        if visual:
            out.extend(visual)
            out.sort(key=lambda item: item[3])
        return out

    def new_lines(self, lines):
        """去重（滚动不重复）→ 这一帧里真正新出现的 [(who, name, text)]。
        本帧有已知行时只要已知行下方的：往上滚翻出来的旧消息在已知行上方，不算。
        本帧一行已知的都没有（大图把旧文字全顶出去了、切了聊天、滚远了）：全算，宁可多算不能漏。
        ponytail: 同一人连发两句一模一样的会吞一句——对触发分析无害。"""
        known_y = [y for w, n, t, y in lines if t != VISUAL_TEXT and self._seen(w, n, t)]
        floor = max(known_y) if known_y else -1
        new = [(w, n, t) for w, n, t, y in lines if y > floor and not self._seen(w, n, t)]
        self.seen.extend((w, n, t) for w, n, t, _ in lines if not self._seen(w, n, t))
        del self.seen[:-500]
        return new

    def _seen(self, who, name, text):
        if text == VISUAL_TEXT:
            return any(w == who and t == VISUAL_TEXT and
                       getattr(t, "fingerprint", None) == getattr(text, "fingerprint", None)
                       for w, _, t in self.seen)
        return any(w == who and t != VISUAL_TEXT and similar(t, text) for w, _, t in self.seen)


VISUAL_TEXT = "[发了表情/图片]"


class _VisualText(str):
    """保留 str 对外契约；仅本地 Reader 判重使用指纹。"""
    def __new__(cls, text=VISUAL_TEXT):
        return super().__new__(cls, text)


def _detect_visual_bubbles(chat, pane_bg, *, start_y: int = 0, exclude_boxes=()):
    """检测纯图片/表情包消息块（无文字时或最新文字下方），按左右位置归为对方(her)或我(me)。"""
    H, W = chat.shape[:2]
    if H < 60 or W < 120 or start_y >= H - 24:
        return []
    sub = chat[start_y:]
    non_bg = np.abs(sub.astype(int) - np.asarray(pane_bg, dtype=int)).sum(axis=-1) > 18
    row_counts = non_bg.sum(axis=1)
    active = row_counts >= max(16, int(W * 0.04))
    bands = []
    i, n = 0, len(active)
    while i < n:
        if not active[i]:
            i += 1
            continue
        j = i
        while j < n and active[j]:
            j += 1
        # 合并间隔 <= 10px 的同一表情/头像块
        if bands and i - bands[-1][1] <= 10:
            bands[-1] = (bands[-1][0], j)
        else:
            bands.append((i, j))
        i = j
    results = []
    for y0, y1 in bands:
        bh = y1 - y0
        if bh < 26 or any(box[1] < start_y + y1 and box[3] > start_y + y0
                          for box in exclude_boxes):
            continue
        band_mask = non_bg[y0:y1]
        xs = np.flatnonzero(band_mask.any(axis=0))
        if xs.size < 24:
            continue
        bw = int(xs[-1] - xs[0])
        if bw < 26 or (bw < 56 and (xs[-1] < W * 0.16 or xs[0] > W * 0.84)):
            continue
        # 计算非底色像素的水平重心，左右明显偏向才算对话气泡/表情包（排除居中时间戳/系统提示）
        x_weights = band_mask.sum(axis=0)
        total = float(x_weights.sum())
        if total < 480:
            continue
        cx = float((np.arange(W) * x_weights).sum() / total)
        patch = sub[y0:y1, xs[0]:xs[-1] + 1]
        sample = patch[::max(1, bh // 24), ::max(1, bw // 24)]
        label = _VisualText()
        label.fingerprint = hashlib.blake2s(sample.tobytes(), digest_size=8).digest()
        if cx < W * 0.44 and xs[0] < W * 0.28:
            results.append(("her", None, label, float(start_y + y0)))
        elif cx > W * 0.56 and xs[-1] > W * 0.72:
            results.append(("me", None, label, float(start_y + y0)))
    return results
