# -*- coding: utf-8 -*-
"""父进程：管理界面、微信(Moect)/QQ(归档)本地数据库实时同步，以及可选屏幕 OCR 兜底。
默认关闭新消息自动调 API（零自动 API 消耗），按需点“立即生成建议”或显式开启自动分析。
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
import multiprocessing
import os
import queue
import threading
import time
import traceback

from app import activity, chatapps, settings, update, worker
from app.capture import (
    _chat_app_for_hwnd, chat_area, find_active_chat_hwnd, find_chat_hwnd_by_title, grab_window_frame,
)
from app.fill import fill, focus_window, window_identity
from app.i18n import T
from app.ocr import Reader, read_title
from app.overlay import Overlay
from app.uia_chat_reader import read_wechat_window_uia, read_window_title_fast
from app.version import VERSION
from core.copilot import copilot_turn
from core.engine import analyze
from core.fast_strategy import summarize_relationship

chats = {}
state = {
    "area": None, "geometry": None, "busy": False, "rerun": None, "hwnd": None,
    "chat": "", "app": None, "pending_quick_title": None,
    "worker_hwnd": None, "worker_app": None, "worker_gen": 0,
}
results = queue.Queue()
extras = queue.Queue()
update_result = queue.Queue()
pending_auto = {}
last_auto_at = {}
summarizing_persona = set()
_AUTO_COOLDOWN_SEC = 15.0
_last_fg_probe = 0.0
_last_fg_sig = None
_last_fg_chat_probe = 0.0
_last_active_archive_title = ""
_snapshot_busy = False
_snapshot_gen = 0
_snapshot_started_at = 0.0
q = queue.Queue()
child = None
_LLM_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="llm-worker")


def chat_of(title):
    return chats.setdefault(title, {
        "history": deque(maxlen=60), "result": None, "rev": 0,
        "target": None, "senders": [], "busy": False,
        "copilot_history": [], "extra_notes": [],
    })


def is_chat_busy(title):
    if _snapshot_busy and not chatapps.is_archived_chat(title):
        return True
    if not title:
        return False
    if state.get("pending_quick_title") == title:
        return True
    return bool(chat_of(title)["busy"]) if chatapps.is_archived_chat(title) else bool(state["busy"] and title == state["chat"])


def _sync_current_busy_ui():
    cur = ov.current_chat()
    ov.set_busy(is_chat_busy(cur))


def conversation_is_current(title):
    if not title:
        return False
    shown = ov.current_chat()
    if shown:
        return shown == title
    return title == state["chat"]


def can_auto_switch():
    current = ov.current_chat()
    if _snapshot_busy or (current and (is_chat_busy(current) or current in summarizing_persona)):
        return False
    return True


def on_follow_toggled(enabled):
    if not enabled or not can_auto_switch():
        return
    target = _last_active_archive_title or state["chat"]
    if target and target != ov.current_chat():
        ov.select_chat(target)


def target_of(title):
    chat = chat_of(title)
    if chat["target"] in chat["senders"]:
        return chat["target"]
    return chat["senders"][0] if chat["senders"] else None


def _resolve_live_title(hwnd, app, win_title=""):
    """快速解析单个实时聊天窗的会话名：优先原生标题（0.1ms），微信主窗走 UIA。"""
    direct = read_window_title_fast(hwnd, app, window_title=win_title)
    if direct:
        return direct
    if app.key == "wechat":
        uia = read_wechat_window_uia(hwnd)
        if uia and uia.get("title"):
            return uia["title"]
    return ""


def _archived_base_target(shown: str):
    """解析归档会话名对应的原始对象名与平台 key（用于匹配已打开的实时聊天窗口）。"""
    for suffix, app_key in (
        (chatapps.WECHAT_PRIVATE_SUFFIX, "wechat"),
        (chatapps.WECHAT_GROUP_SUFFIX, "wechat"),
        (chatapps.ARCHIVED_PRIVATE_SUFFIX, "qq"),
        (chatapps.ARCHIVED_GROUP_SUFFIX, "qq"),
    ):
        if shown.endswith(suffix):
            base = shown[:-len(suffix)].strip()
            if base:
                return base, app_key
    return None, None


def has_live_window_for(shown: str) -> bool:
    """判断归档会话是否已有精确同名的实时聊天窗口打开，仅核验通过时才允许触发自动填入。"""
    base_name, archived_app = _archived_base_target(shown)
    if not base_name:
        return False
    return find_chat_hwnd_by_title(base_name, want=chatapps.get(archived_app), exclude_hwnd=_overlay_hwnd()) is not None


def _sync_live_hwnd_for_fill(shown: str):
    """点击填入时按当前打开的匹配窗口做一次精确核验绑定（支持实时会话与归档会话同名实时窗）。"""
    base_name, archived_app = _archived_base_target(shown)
    if base_name:
        want = chatapps.get(archived_app)
        hit = find_chat_hwnd_by_title(base_name, want=want, exclude_hwnd=_overlay_hwnd())
        if not hit:
            return None, None, {}
        cand_hwnd, found_app, win_title = hit
        try:
            pid, raw_title = window_identity(cand_hwnd)
        except RuntimeError:
            return None, None, {}
        geometry = dict(chat=shown, ocr_title=base_name, pid=pid, window_title=raw_title)
        return cand_hwnd, found_app.key, geometry

    want = _wanted(settings.capture_platform())
    hwnd = state.get("hwnd")
    app_key = state.get("app")
    if hwnd and ctypes.windll.user32.IsWindow(hwnd) and state.get("chat") == shown:
        return hwnd, app_key, state.get("geometry") or {}
    # 优先精确按标题查找已打开的独立聊天窗（即使它暂时不在最前台）
    hit = find_chat_hwnd_by_title(shown, want=want, exclude_hwnd=_overlay_hwnd())
    if hit:
        cand_hwnd, found_app, _ = hit
        try:
            pid, win_title = window_identity(cand_hwnd)
        except RuntimeError:
            return None, None, {}
        raw = _resolve_live_title(cand_hwnd, found_app, win_title=win_title) or shown
        live_title = _live_title(raw, found_app.key)
        if live_title == shown:
            geometry = dict(chat=live_title, ocr_title=raw, pid=pid, window_title=win_title)
            state.update(hwnd=cand_hwnd, app=found_app.key, chat=live_title, geometry=geometry)
            return cand_hwnd, found_app.key, geometry
    try:
        cand_hwnd, found_app = find_active_chat_hwnd(
            hwnd, want=want, exclude_hwnd=_overlay_hwnd(),
        )
    except (RuntimeError, OSError):
        return None, None, {}
    try:
        pid, win_title = window_identity(cand_hwnd)
    except RuntimeError:
        return None, None, {}
    raw = _resolve_live_title(cand_hwnd, found_app, win_title=win_title)
    if not raw:
        return None, None, {}
    live_title = _live_title(raw, found_app.key)
    if live_title != shown:
        return None, None, {}
    geometry = dict(chat=live_title, ocr_title=raw, pid=pid, window_title=win_title)
    state.update(hwnd=cand_hwnd, app=found_app.key, chat=live_title, geometry=geometry)
    return cand_hwnd, found_app.key, geometry


def fill_reply(text):
    shown = ov.current_chat()
    revision = chat_of(shown)["rev"] if shown else None
    drain()  # Consume pending conversation updates before locating an editor.
    if shown != ov.current_chat() or (shown and revision != chat_of(shown)["rev"]):
        raise RuntimeError(T("会话或新消息刚刚更新，已仅复制，请确认后再填入"))
    if not shown:
        raise RuntimeError(T("尚未选择会话，已仅复制到剪贴板"))
    archived = chatapps.is_archived_chat(shown)
    hwnd, app_key, geometry = _sync_live_hwnd_for_fill(shown)
    if not hwnd or not ctypes.windll.user32.IsWindow(hwnd) or (not archived and shown != state["chat"]):
        raise RuntimeError(T("未检测到对应已打开的聊天窗口，已仅复制到剪贴板"))
    if geometry and geometry.get("chat") != shown:
        raise RuntimeError(T("正在更新会话，请等待识别完成后再填入"))
    if settings.reply_target() and ov.at_prefix_enabled():
        target = target_of(shown)
        if target and not text.startswith(f"@{target}"):
            text = f"@{target} " + text
    frame_size = geometry.get("frame_size")
    area = state.get("area") if (not archived and state.get("hwnd") == hwnd) else None
    if area is None:
        try:
            full = grab_window_frame(hwnd)
            if full is not None:
                found_app = chatapps.get(app_key or state.get("app"))
                ca = chat_area(full, layout=found_app.layout)
                if ca is not None:
                    area = tuple(int(v) for v in ca[:4])
                    frame_size = (full.shape[1], full.shape[0])
        except Exception:
            pass
    result = fill(hwnd, area, text, frame_size=frame_size, expected_pid=geometry.get("pid"),
                  expected_title=geometry.get("window_title"), app_key=app_key or state.get("app"),
                  expected_chat=geometry.get("ocr_title", shown),
                  guard=lambda: ov.current_chat() == shown and chat_of(shown)["rev"] == revision
                  and (archived or (state["chat"] == shown and state["hwnd"] == hwnd)))
    method = "直接写入" if result.method == "value" else "控件聚焦粘贴"
    activity.log("填入", f"「{shown}」{method}：" + ("已确认输入框内容（未发送）" if result.confirmed else "请确认输入框内容（未发送）"),
                 level="success" if result.confirmed else "info")
    return result


def focus_chat_window():
    """一键恢复并聚焦目标聊天窗口，同时同步当前会话名与 hwnd。"""
    want = _wanted(settings.capture_platform())
    preferred = state.get("hwnd")
    try:
        hwnd, found_app = find_active_chat_hwnd(
            preferred, want=want, exclude_hwnd=_overlay_hwnd(),
        )
    except (RuntimeError, OSError) as exc:
        ov.set_status(str(exc), "warning")
        return
    try:
        focus_window(hwnd)
        pid, win_title = window_identity(hwnd)
    except (RuntimeError, OSError) as exc:
        ov.set_status(str(exc), "warning")
        return
    raw = _resolve_live_title(hwnd, found_app, win_title=win_title)
    if raw:
        title = _live_title(raw, found_app.key)
        geometry = dict(chat=title, ocr_title=raw, pid=pid, window_title=win_title)
        state.update(hwnd=hwnd, app=found_app.key, chat=title, geometry=geometry)
        if hasattr(ov, "select_live_chat"):
            ov.select_live_chat(title)
        else:
            ov.set_chat(title)
        if capture_on.is_set() and (state["worker_hwnd"], state["worker_app"]) != (hwnd, found_app.key):
            _switch_capture_to_window(hwnd, found_app.key)
        ov.set_status(f"已聚焦聊天窗口「{title}」", "success")
        activity.log("窗口", f"已聚焦并同步「{title}」({found_app.label})", level="success")
    else:
        state.update(hwnd=hwnd, app=found_app.key)
        if capture_on.is_set() and (state["worker_hwnd"], state["worker_app"]) != (hwnd, found_app.key):
            _switch_capture_to_window(hwnd, found_app.key)
        ov.set_status(f"已聚焦 {found_app.label} 窗口，请在窗口中点开具体会话", "info")
        activity.log("窗口", f"已聚焦 {found_app.label} 主窗口", level="info")


def spawn_worker():
    global q
    # 被终止的子进程可能还在写入旧管道；每代只消费自己的队列。
    fresh = multiprocessing.Queue()
    p = multiprocessing.Process(
        target=worker.run,
        args=(fresh, state["hwnd"], capture_on, debug_on, state["app"]),
        daemon=True,
    )
    try:
        p.start()
    except Exception:
        fresh.close()
        raise
    q = fresh
    state.update(worker_hwnd=state["hwnd"], worker_app=state["app"],
                 worker_gen=state.get("worker_gen", 0) + 1)
    return p


def _stop_worker():
    global child, q
    old, child = child, None
    old_q, q = q, queue.Queue()
    state.update(worker_hwnd=None, worker_app=None, area=None, geometry=None, rerun=None)
    if old is not None:
        old.terminate()
        old.join(timeout=1.0)
    if hasattr(old_q, "close"):
        old_q.close()


def _cancel_snapshot():
    global _snapshot_busy, _snapshot_gen
    _snapshot_gen += 1
    _snapshot_busy = False
    _sync_current_busy_ui()


def set_debug(on):
    global dbg
    if not on:
        debug_on.clear()
        if dbg is not None:
            dbg.hide()
        return
    if dbg is None:
        from app.debugwin import DebugWindow
        dbg = DebugWindow(on_close=on_debug_closed)
    dbg.show()
    debug_on.set()


def on_debug_closed():
    debug_on.clear()
    ov.set_debug_switch(False)
    settings.save(debug_view_on=False)


def on_language_changed():
    if dbg is not None:
        dbg.retranslate()


def on_view_changed(title):
    if _snapshot_busy:
        _cancel_snapshot()
    if state.get("pending_quick_title") and state.get("pending_quick_title") != title:
        state["pending_quick_title"] = None
    if hasattr(ov, "set_persona_summarizing"):
        ov.set_persona_summarizing(title in summarizing_persona)


def _wanted(platform):
    return chatapps.get(platform) if platform in ("wechat", "qq") else None


def _overlay_hwnd():
    win = getattr(ov, "win", None)
    return int(win.winId()) if win is not None else None


def on_capture_platform_changed(plat):
    if _snapshot_busy:
        _cancel_snapshot()
    active = capture_on.is_set()
    _stop_worker()
    state.update(hwnd=None, app=None, chat="")
    if active:
        _bind_platform(plat)


def _bind_platform(plat):
    try:
        hwnd, found = find_active_chat_hwnd(state["worker_hwnd"], want=_wanted(plat),
                                            exclude_hwnd=_overlay_hwnd())
        _switch_capture_to_window(hwnd, found.key)
    except (RuntimeError, OSError) as exc:
        capture_on.clear()
        activity.log("采集", str(exc), level="warning")
        ov.set_capture(False, str(exc))
        ov.set_status(str(exc), "warning")


def on_toggle_capture(on):
    if not on:
        capture_on.clear()
        if _snapshot_busy:
            _cancel_snapshot()
        return
    _bind_platform(settings.capture_platform())


def initialize_capture():
    """Startup only exposes metadata; capture requires an explicit user action."""
    capture_on.clear()
    ov.set_capture(False, "会话列表与历史由本地数据读取；选定对象并确认范围后开始接收新消息"
                   if ov.qqGroup.configured else "请先配置消息来源并选择会话；需要屏幕识别时手动开启采集")


def analyze_bg(msgs, title, revision, reply_to, cfg, is_group, known_names, user_goal="", user_draft="", extra_notes=None):
    try:
        out = analyze(
            msgs, cfg["relationship"],
            context=cfg["context"],
            model=cfg["model"] or None,
            provider=cfg["provider"],
            base_url=cfg["base_url"] or None,
            api_key=cfg["api_key"],
            reply_to=reply_to,
            style=cfg["style"],
            redact_sensitive=cfg["redact_sensitive"],
            thinking=cfg["thinking"],
            is_group=is_group,
            known_names=known_names,
            user_goal=user_goal,
            user_draft=user_draft,
            extra_notes=extra_notes,
        )
        results.put(("ok", out, title, revision))
        activity.log(
            "模型",
            f"「{title}」生成完成 · {len(out.get('candidates') or [])} 条候选",
            level="success",
        )
    except Exception as e:
        status = getattr(e, "status", None)
        reason = f"HTTP {status}" if isinstance(status, int) else type(e).__name__
        activity.log("模型", f"「{title}」生成失败 · {reason}", level="error")
        results.put(("err", f"{T('分析失败: ')}{e}", title, revision))


def check_update_bg(manual: bool = False):
    try:
        info = update.check_release(VERSION)
        if info:
            update_result.put(("found", info))
        elif manual:
            update_result.put(("latest", VERSION))
    except Exception as e:
        if manual:
            update_result.put(("err", str(e)))


def start_manual_update_check():
    ov.set_update_status("正在检查 GitHub 最新版本…", busy=True)
    threading.Thread(target=check_update_bg, kwargs={"manual": True}, daemon=True).start()


def install_update_bg(info: dict):
    try:
        path = update.download_verified_installer(info)
        update_result.put(("downloaded", path))
    except Exception as e:
        update_result.put(("install_err", str(e)))


def start_update_install(info: dict):
    ov.set_update_status(f"正在下载并校验 v{info.get('version', '')} 安装包…", busy=True)
    ov.set_status("正在后台下载并校验新版安装包，完成后将拉起安装向导…", "busy")
    threading.Thread(target=install_update_bg, args=(dict(info),), daemon=True).start()


def copilot_bg(msgs, title, revision, user_text, copilot_hist, cur_cands, reply_to, cfg, is_group, known_names):
    try:
        out = copilot_turn(
            msgs,
            cfg["relationship"],
            user_text,
            copilot_history=copilot_hist,
            current_candidates=cur_cands,
            provider=cfg["provider"],
            model=cfg["model"] or None,
            base_url=cfg["base_url"] or None,
            api_key=cfg["api_key"],
            keep=cfg["context"],
            reply_to=reply_to,
            style=cfg["style"],
            thinking=cfg["thinking"],
            redact_sensitive=cfg["redact_sensitive"],
            is_group=is_group,
            known_names=known_names,
        )
        results.put(("copilot_ok", (out, user_text), title, revision))
        activity.log("参谋", f"「{title}」参谋对话已完成并更新建议", level="success")
    except Exception as e:
        status = getattr(e, "status", None)
        reason = f"HTTP {status}" if isinstance(status, int) else type(e).__name__
        activity.log("参谋", f"「{title}」参谋对话失败 · {reason}", level="error")
        results.put(("err", f"参谋对话失败: {e}", title, revision))


def send_copilot(title, text):
    text = str(text or "").strip()
    if not title or not text:
        return
    archived = chatapps.is_archived_chat(title)
    chat = chat_of(title)
    if (chat["busy"] if archived else state["busy"]) or _snapshot_busy:
        return
    is_group = chatapps.is_archived_group(title) if archived else bool(chat["senders"])
    pkey = ov.profile_key_of(title) if hasattr(ov, "profile_key_of") else None
    cfg = settings.analysis_snapshot(title, profile_key=pkey, is_group=is_group)
    if not cfg["api_key"]:
        if conversation_is_current(title):
            ov.set_status("请先在设置中配置模型密钥", "warning")
        return
    pending_auto.pop(title, None)
    if archived:
        chat["busy"] = True
    else:
        state["busy"] = True
    if conversation_is_current(title):
        ov.set_busy(True)
        ov.set_status("参谋正在结合你的补充信息调整回复…", "busy")
    reply_to = target_of(title) if settings.reply_target() else None
    known_names = list(ov.known_names_of(title)) if hasattr(ov, "known_names_of") else []
    cur_cands = list((chat.get("result") or {}).get("candidates") or [])
    try:
        _LLM_POOL.submit(
            copilot_bg,
            list(chat["history"]),
            title,
            chat["rev"],
            text,
            list(chat.get("copilot_history") or []),
            cur_cands,
            reply_to,
            cfg,
            is_group,
            known_names,
        )
    except Exception:
        if archived:
            chat["busy"] = False
        else:
            state["busy"] = False
        _sync_current_busy_ui()
        ov.set_status("参谋对话未能启动，请重试", "error")


def clear_copilot(title):
    if not title:
        return
    chat = chat_of(title)
    chat["copilot_history"] = []
    chat["extra_notes"] = []


def start_analyze(title, msgs, *, silent=False, coaching=None):
    if not title or not msgs:
        return
    archived = chatapps.is_archived_chat(title)
    if archived:
        selection = ov.qqGroup.selection_token()
        if not selection or selection[0] != title:
            return
    chat = chat_of(title)
    if chat["busy"] if archived else state["busy"]:
        return
    is_group = chatapps.is_archived_group(title) if archived else bool(chat["senders"])
    pkey = ov.profile_key_of(title) if hasattr(ov, "profile_key_of") else None
    cfg = settings.analysis_snapshot(title, profile_key=pkey, is_group=is_group)
    if not cfg["api_key"]:
        if not silent and conversation_is_current(title):
            ov.set_status(
                lambda name=cfg["provider_name"]: f"{T('起草来源 ')}{name}{T(' 没填密钥，去设置里补上')}",
                "warning",
            )
        return
    pending_auto.pop(title, None)
    if archived:
        chat["busy"] = True
    else:
        state["busy"] = True
    if conversation_is_current(title):
        ov.set_busy(True)
    reply_to = target_of(title) if settings.reply_target() else None
    known_names = list(ov.known_names_of(title)) if hasattr(ov, "known_names_of") else []
    user_goal, user_draft = coaching if coaching is not None else (
        ov.user_coaching_input(title) if hasattr(ov, "user_coaching_input") else ("", "")
    )
    activity.log(
        "模型",
        f"请求模型 · {cfg['provider_name']} / {cfg['model'] or '默认'} · 会话「{title}」",
        level="busy",
    )
    try:
        _LLM_POOL.submit(analyze_bg, list(msgs), title, chat["rev"], reply_to, cfg, is_group,
                         known_names, user_goal, user_draft, list(chat.get("extra_notes") or []))
    except Exception:
        if archived:
            chat["busy"] = False
        else:
            state["busy"] = False
        _sync_current_busy_ui()
        ov.set_status("生成任务未能启动，请重试", "error")


def merge_snapshot_rows(existing: list, rows: list) -> tuple[list, list]:
    """按可见消息顺序衔接两帧，群昵称滚出视口不影响判重。"""
    if not existing:
        return list(rows), list(rows)

    def keys(items):
        return [(who, text, getattr(text, "fingerprint", None)) for who, text, *_ in items]

    old, new = keys(existing), keys(rows)
    if not new or any(old[i:i + len(new)] == new for i in range(len(old) - len(new) + 1)):
        return list(existing), []
    overlap = min(len(old), len(new))
    while overlap and old[-overlap:] != new[:overlap]:
        overlap -= 1
    added = list(rows[overlap:])
    return (list(existing) + added)[-60:], added


def _snapshot_and_analyze_bg(req, preferred_hwnd, overlay_hwnd):
    """后台只读取窗口。UI 线程验证请求代次和当前选择后才可使用。"""
    def fail(reason):
        extras.put(("snapshot_err", reason, req["expected_shown"], None, req["gen"], req))

    try:
        hwnd, found_app = find_active_chat_hwnd(
            preferred_hwnd, want=_wanted(req["want_platform"]), exclude_hwnd=overlay_hwnd)
        pid, win_title = window_identity(hwnd)
        full = grab_window_frame(hwnd)
        if full is None:
            fail("暂时拿不到聊天窗口画面，请确认聊天窗口未最小化")
            return
        uia = read_wechat_window_uia(hwnd, frame=full) if found_app.key == "wechat" else None
        area = chat_area(full, layout=found_app.layout)
        if area is None and uia is None:
            fail("消息区认不出来，请把聊天窗口稍微拉宽一点再试")
            return
        if area is not None:
            x0, y0, x1, y1, bg, y_pane = area
            rect = (int(x0), int(y0), int(x1), int(y1))
        else:
            x0, y0, x1, y1 = uia["rect"]
            bg, y_pane = uia["pane_bg"], 0
            rect = (int(x0), int(y0), int(x1), int(y1))
        direct_title = read_window_title_fast(hwnd, found_app, window_title=win_title) or (
            uia["title"] if uia else ""
        )
        if direct_title:
            title = direct_title
        else:
            name = ""
            if area is not None:
                try:
                    name = read_title(full[y_pane:y0, x0:x1], found_app)
                except Exception:
                    name = ""
            title = (name or win_title).strip()
        if not title or title in ("微信", "WeChat", "QQ") or chatapps.is_archived_chat(title):
            fail("无法确认当前会话，请打开具体聊天窗口后重试")
            return
        if uia is not None:
            lines = uia["lines"]
        else:
            reader = Reader(found_app)
            lines = reader.read(full[y0:y1, x0:x1], bg)
        rows = [(who, text, sender) for who, sender, text, _y in lines if text]
        if window_identity(hwnd) != (pid, win_title):
            fail("窗口已经切换，请确认目标后重试")
            return
        geometry = dict(
            frame_size=(full.shape[1], full.shape[0]),
            chat=title,
            pid=pid,
            window_title=win_title,
        )
        extras.put(("snapshot_ok", {
            "hwnd": hwnd,
            "app": found_app.key,
            "rect": rect,
            "geometry": geometry,
            "rows": rows,
        }, title, None, req["gen"], req))
    except RuntimeError as exc:
        fail(str(exc))
    except Exception as exc:
        fail(f"读取聊天画面失败：{type(exc).__name__}")


def _switch_capture_to_window(hwnd, app_key):
    global child
    if (state["worker_hwnd"] == hwnd and state["worker_app"] == app_key
            and child is not None and child.is_alive()):
        capture_on.set()
        return
    _stop_worker()
    state.update(hwnd=hwnd, app=app_key, chat="")
    child = spawn_worker()
    capture_on.set()


def _record_live_rows(title, rows):
    chat = chat_of(title)
    merged, added = merge_snapshot_rows(list(chat["history"]), rows)
    if not added:
        return False
    chat["history"] = deque(merged, maxlen=60)
    chat["senders"] = list(dict.fromkeys(r[2] for r in reversed(merged)
                                         if r[0] == "her" and len(r) > 2 and r[2]))
    chat["rev"] += 1
    if chat["result"] is not None:
        chat["result"] = {**chat["result"], "stale": True}
    if ov.current_chat() == title:
        ov.invalidate_replies()
    for who, text, sender in added:
        ov.log_message(who, text, sender, chat=title)
    ov.set_targets(title, chat["senders"], target_of(title))
    return True


def _live_title(raw, app_key):
    register = getattr(ov, "register_live_chat", None)
    return register(raw, app_key) if register else raw


def _accept_snapshot(req, payload, title):
    cur = ov.current_chat() or ""
    expected = req["expected_shown"]
    want = req["want_platform"]
    if (cur != expected or chatapps.is_archived_chat(cur) or want != settings.capture_platform()
            or (want != "auto" and payload["app"] != want)):
        ov.set_status("会话或平台已变化，请重新生成", "warning")
        return
    raw = title
    title = _live_title(raw, payload["app"])
    coaching = (req["user_goal"], req["user_draft"])
    # 锁定时 set_chat 只登记候选。再次检查实际可见目标，不能把旧草稿带去新会话。
    if expected and expected != title and (any(coaching) or
                                           (not req["follow_enabled"] and ov.auto_follow_enabled())):
        ov.set_status("聊天窗口与当前会话不一致，请先确认切换目标", "warning")
        return
    ov.set_chat(title)
    if ov.current_chat() != title:
        ov.set_status("聊天窗口与当前会话不一致，请先确认切换目标", "warning")
        return
    if capture_on.is_set() and (state["worker_hwnd"], state["worker_app"]) != (payload["hwnd"], payload["app"]):
        _switch_capture_to_window(payload["hwnd"], payload["app"])
    geometry = dict(payload["geometry"], chat=title, ocr_title=raw)
    state.update(hwnd=payload["hwnd"], app=payload["app"], area=payload["rect"],
                 geometry=geometry, chat=title)
    rows = payload["rows"]
    _record_live_rows(title, rows)
    request_msgs = list(chat_of(title)["history"])
    if not rows:
        if not request_msgs and any(coaching):
            request_msgs = [("her", "（当前聊天窗暂无文字记录，准备主动开场或推进话题）", None)]
        else:
            ov.set_status("未在当前窗口读到消息，请确认会话并重试", "warning")
            return
    activity.log("读取", f"已即时读取「{title}」当前画面 {len(rows)} 条消息", level="success")
    start_analyze(title, request_msgs, silent=False, coaching=coaching)


def quick_analyze():
    global _snapshot_busy, _snapshot_gen, _snapshot_started_at
    title = ov.current_chat() or ""
    pending_auto.pop(title, None)
    archived = bool(title and chatapps.is_archived_chat(title))
    if archived:
        messages = list(chat_of(title)["history"]) if title else []
        if not messages:
            if getattr(ov, "is_chat_loading", lambda _t: False)(title) is True:
                pkey = ov.profile_key_of(title) if hasattr(ov, "profile_key_of") else None
                cfg = settings.analysis_snapshot(title, profile_key=pkey)
                if not cfg["api_key"]:
                    ov.set_status("请先在设置中配置模型密钥", "warning")
                    return
                state["pending_quick_title"] = title
                ov.set_busy(True)
                ov.set_status("正在读取该会话历史记录，读完立即生成建议…", "busy")
                return
            ov.set_status("当前会话暂无可分析的消息记录", "warning")
            return
        start_analyze(title, messages, silent=False)
        return

    # 桌面端实时聊天：直接按需抓取当前/新切过来的 QQ 或微信聊天窗已有记录，不等新消息！
    if _snapshot_busy or state["busy"]:
        return
    pkey = ov.profile_key_of(title) if (title and hasattr(ov, "profile_key_of")) else None
    cfg = settings.analysis_snapshot(title, profile_key=pkey)
    if not cfg["api_key"]:
        ov.set_status(
            lambda name=cfg["provider_name"]: f"{T('起草来源 ')}{name}{T(' 没填密钥，去设置里补上')}",
            "warning",
        )
        return
    goal, draft = ov.user_coaching_input(title) if hasattr(ov, "user_coaching_input") else ("", "")
    _snapshot_gen += 1
    req = dict(gen=_snapshot_gen, want_platform=settings.capture_platform(), expected_shown=title,
               follow_enabled=ov.auto_follow_enabled(), user_goal=goal, user_draft=draft)
    _snapshot_started_at = time.monotonic()
    _snapshot_busy = True
    state["rerun"] = None
    ov.set_busy(True)
    ov.set_status("正在读取当前聊天窗里的已有对话…", "busy")
    try:
        _LLM_POOL.submit(_snapshot_and_analyze_bg, req, state["hwnd"], _overlay_hwnd())
    except Exception:
        _cancel_snapshot()
        ov.set_status("无法启动读取任务，请重试", "error")


def _consume_pending_quick(title: str, rows: list, ok: bool) -> bool:
    if state.get("pending_quick_title") != title:
        return False
    state["pending_quick_title"] = None
    if not conversation_is_current(title):
        return True
    if ok and rows:
        start_analyze(title, rows, silent=False)
    else:
        _sync_current_busy_ui()
        if ok:
            ov.set_status("该会话暂无可分析的文字消息", "warning")
    return True


def auto_enabled(title):
    if chatapps.is_archived_chat(title):
        return settings.session_auto(ov.profile_key_of(title))
    return settings.auto_analyze()


def on_archive_synced(title, rows, incoming=False):
    global _last_active_archive_title
    chat = chat_of(title)
    old_rows = list(chat["history"])
    was_current = conversation_is_current(title)
    if old_rows != rows:
        chat["history"] = deque(rows, maxlen=60)
        chat["senders"] = list(dict.fromkeys(r[2] for r in reversed(rows) if r[0] == "her" and len(r) > 2 and r[2]))
        chat["rev"] += 1
        if chat["result"] is not None:
            chat["result"] = {**chat["result"], "stale": True}
            if was_current and not chat["busy"]:
                ov.invalidate_replies()
        ov.set_targets(title, chat["senders"], target_of(title))

    if _consume_pending_quick(title, rows, True):
        return

    if old_rows == rows and not incoming:
        return
    if old_rows == rows and incoming:
        chat["rev"] += 1
    has_her_tail = bool(rows and rows[-1][0] == "her")
    if incoming and has_her_tail:
        _last_active_archive_title = title
        if getattr(ov, "auto_follow_enabled", lambda: False)() is True and can_auto_switch():
            ov.select_chat(title)
        now_current = conversation_is_current(title)
        if auto_enabled(title) and now_current:
            earliest = last_auto_at.get(title, -999.0) + _AUTO_COOLDOWN_SEC
            pending_auto[title] = max(time.monotonic() + 2.5, earliest)
            ov.set_status("收到新消息，正在合并连续消息后自动生成…", "busy")
        elif now_current and not chat["busy"]:
            ov.set_status("收到新消息，需要时点“立即生成建议”即可")
    elif not has_her_tail:
        pending_auto.pop(title, None)
        if conversation_is_current(title) and incoming:
            ov.set_status("你已发言，等待新消息")
        elif conversation_is_current(title) and not chat["busy"] and chat["result"] is None:
            ov.set_status("已加载历史记录，点“立即生成建议”即可分析")
    elif conversation_is_current(title) and not incoming and not chat["busy"] and chat["result"] is None:
        ov.set_status("已加载历史记录，点“立即生成建议”即可分析")


def on_archive_fetch_done(title, rows, ok):
    _consume_pending_quick(title, rows, ok)


def on_archive_load_failed(title, reason=""):
    if state.get("pending_quick_title") == title:
        state["pending_quick_title"] = None
        if conversation_is_current(title):
            _sync_current_busy_ui()
            ov.set_status(reason or "读取会话历史记录失败，请稍后重试", "warning")


def on_persona_changed(title):
    pending_auto.pop(title, None)
    if not title:
        return
    chat = chat_of(title)
    chat["rev"] += 1
    if chat["result"] is not None:
        chat["result"] = {**chat["result"], "stale": True}
        if conversation_is_current(title) and not is_chat_busy(title):
            ov.invalidate_replies()


def _persona_bg(title, pkey, start_rev, dossier_snapshot, cfg, selection=None):
    try:
        if dossier_snapshot is None:
            dossier = ov.qqGroup.build_relationship_dossier(title)
        else:
            dossier = dossier_snapshot
        summary = summarize_relationship(
            dossier,
            relation_choices=settings.RELATION_TYPES,
            provider=cfg["provider"],
            model=cfg["model"] or None,
            key=cfg["api_key"],
            base_url=cfg["base_url"] or None,
            redact_sensitive=cfg["redact_sensitive"],
        )
        extras.put(("persona", summary, title, pkey, start_rev, selection))
    except Exception as exc:
        extras.put(("persona_error", str(exc)[:180], title, pkey, start_rev, selection))


def auto_summarize_persona(title=None):
    title = title or ov.current_chat() or state["chat"]
    if not title or title in summarizing_persona:
        return
    selection = ov.qqGroup.selection_token() if chatapps.is_archived_chat(title) else None
    if chatapps.is_archived_chat(title) and (not selection or selection[0] != title):
        ov.set_status("请先选择联系人/群、日期范围并拉取记录", "warning")
        return
    pkey = ov.profile_key_of(title) if hasattr(ov, "profile_key_of") else None
    cfg = settings.analysis_snapshot(title, profile_key=pkey)
    if not cfg["api_key"]:
        ov.set_status("请先在设置中配置模型密钥", "warning")
        return
    start_rev = settings.profile_rev(title, profile_key=pkey)
    dossier_snapshot = None
    if not (chatapps.is_archived_chat(title) and hasattr(ov, "qqGroup")):
        rows = list(chat_of(title)["history"])
        is_grp = bool(chat_of(title)["senders"])
        sample_rows = []
        samples = []
        knames = list(chat_of(title)["senders"])
        for r in rows[-60:]:
            w, t = r[0], r[1]
            n = r[2] if len(r) > 2 else None
            if not t:
                continue
            spk = "me" if w == "me" else (n or "对方")
            samples.append(f"{spk}: {t[:220]}")
            sample_rows.append((w, t[:220], n if (w != "me" and is_grp) else None))
        dossier_snapshot = {
            "title": title, "display_name": title, "remark": "", "nickname": "",
            "is_group": is_grp,
            "total_messages": len(rows),
            "my_messages": sum(1 for r in rows if r[0] == "me"),
            "stats_note": f"当前已读取 {len(rows)} 条消息" if rows else "",
            "samples": samples,
            "sample_rows": sample_rows,
            "known_names": knames,
        }
    summarizing_persona.add(title)
    ov.set_persona_summarizing(True)
    ov.set_status(f"正在从本地数据库抽样「{title}」的历史记录并概括双方关系…", "busy")
    _LLM_POOL.submit(_persona_bg, title, pkey, start_rev, dossier_snapshot, cfg, selection)


def on_target_change(title, name):
    chat = chat_of(title)
    prev = chat.get("target")
    chat["target"] = name
    if prev != name:
        chat["rev"] += 1
    if chat["result"] is not None and prev != name:
        chat["result"] = {**chat["result"], "stale": True}
        if conversation_is_current(title) and not is_chat_busy(title):
            ov.invalidate_replies()
    msgs = list(chat["history"])
    if not settings.auto_analyze():
        if conversation_is_current(title) and not is_chat_busy(title):
            ov.set_status(f"已选回复对象「{name}」，点“立即生成建议”生成")
        return
    if any(m[0] == "her" for m in msgs) and chat["result"] is not None:
        pending_auto[title] = time.monotonic() + 0.8


def _foreground_process_name(hwnd) -> str:
    try:
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value.rsplit("\\", 1)[-1].lower()
        finally:
            k32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def _probe_foreground_follow():
    global _last_fg_probe, _last_fg_sig
    now = time.monotonic()
    if now - _last_fg_probe < 1.0:
        return
    _last_fg_probe = now
    if getattr(ov, "auto_follow_enabled", lambda: False)() is not True or not can_auto_switch():
        return
    matcher = getattr(getattr(ov, "qqGroup", None), "match_window_title", None)
    if not callable(matcher):
        return
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return
        buf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, buf, 256)
        sig = (hwnd, buf.value)
        if sig == _last_fg_sig:
            return
        _last_fg_sig = sig
        matched = matcher(buf.value, _foreground_process_name(hwnd))
        if isinstance(matched, str) and matched:
            prev = ov.current_chat()
            ov.select_chat(matched)
            if matched != prev and hasattr(ov, "notify_session_switch"):
                ov.notify_session_switch(matched, "已自动跟随切换")
    except Exception:
        pass


def _process_pending_auto():
    if not pending_auto:
        return
    now = time.monotonic()
    ready = [title for title, due in list(pending_auto.items()) if now >= due]
    for title in ready:
        if not auto_enabled(title) or not conversation_is_current(title):
            pending_auto.pop(title, None)
            continue
        if is_chat_busy(title):
            continue
        earliest = last_auto_at.get(title, -999.0) + _AUTO_COOLDOWN_SEC
        if now < earliest:
            pending_auto[title] = earliest
            continue
        pending_auto.pop(title, None)
        msgs = list(chat_of(title)["history"])
        if msgs and msgs[-1][0] == "her":
            last_auto_at[title] = now
            start_analyze(title, msgs, silent=True)


def drain():
    global child
    while True:
        try:
            msg = q.get_nowait()
        except queue.Empty:
            return
        kind = msg[0]
        showing_archived = chatapps.is_archived_chat(ov.current_chat())
        if kind == "area":
            geometry = msg[2] if len(msg) > 2 else None
            if not geometry:
                state["area"] = state["geometry"] = None
            elif _live_title(geometry["chat"], state["worker_app"]) == state["chat"]:
                state["area"] = msg[1]
                state["geometry"] = dict(geometry, ocr_title=geometry["chat"], chat=state["chat"])
            continue
        if kind == "chat":
            prev_chat = state["chat"]
            state["chat"] = _live_title(msg[1], state["worker_app"])
            state["area"] = state["geometry"] = None
            ov.set_chat(state["chat"])
            if state["chat"] and state["chat"] != prev_chat and hasattr(ov, "notify_session_switch"):
                if prev_chat or not ov.win.isVisible():
                    ov.notify_session_switch(state["chat"], "已切换监听窗口")
            continue
        if kind == "debug":
            if dbg is not None:
                dbg.show_packet(msg[1])
            continue
        if kind == "status":
            if not showing_archived:
                ov.set_status(msg[1], "warning")
                ov.log(msg[1])
            continue
        if kind == "paused":
            state["area"] = state["geometry"] = None
            ov.set_capture(False)
            continue
        if kind == "resumed":
            ov.set_capture(True)
            continue
        if kind == "dead":
            state["area"] = None
            state["geometry"] = None
            state["busy"] = False
            activity.log("采集", f"采集进程已退出 · {msg[1]}", level="error")
            for t_key, c in chats.items():
                if not chatapps.is_archived_chat(t_key):
                    c["rev"] += 1
            state["rerun"] = None
            if not showing_archived:
                ov.invalidate_replies()
                _sync_current_busy_ui()
            ov.set_capture(False, msg[1])
            ov.log(msg[1])
            capture_on.clear()
            _stop_worker()
            return
        _, raw, new, area = msg
        title = _live_title(raw, state["worker_app"])
        if title != state["chat"] or not capture_on.is_set():
            continue
        state["area"] = area
        if not _record_live_rows(title, [(who, text, name) for who, name, text in new]):
            continue
        activity.log("识别", f"「{title}」识别到 {len(new)} 条新消息（仅计数）", level="success")
        if showing_archived or _snapshot_busy or title != ov.current_chat():
            continue
        chat = chat_of(title)
        if new[-1][0] == "her":
            msgs = list(chat["history"])
            if not settings.auto_analyze():
                ov.set_status("已读取新消息，点“立即生成建议”即可")
            elif state["busy"]:
                state["rerun"] = (title, msgs)
                if conversation_is_current(title):
                    ov.set_busy(True)
            else:
                start_analyze(title, msgs, silent=True)
        else:
            state["rerun"] = None
            _sync_current_busy_ui()
            if conversation_is_current(title):
                ov.set_status("你已回复，等待对方的新消息")


def _probe_foreground_chat_switch():
    """轻量跟踪当前前台的 QQ/微信聊天窗口：即使未开持续采集，也能实时记住目标窗口并支持跟切与一键填入。"""
    global _last_fg_chat_probe
    if state["busy"] or _snapshot_busy:
        return
    now = time.monotonic()
    if now - _last_fg_chat_probe < 1.0:
        return
    _last_fg_chat_probe = now
    want = _wanted(settings.capture_platform())
    if capture_on.is_set():
        try:
            hwnd, app = find_active_chat_hwnd(state["worker_hwnd"], want=want, exclude_hwnd=_overlay_hwnd())
            if hwnd and hwnd != state["worker_hwnd"] and (want is None or app is want):
                _switch_capture_to_window(hwnd, app.key)
                activity.log("采集", "检测到新的活动聊天窗，自动切换采集目标", level="info")
        except (RuntimeError, OSError):
            return
        return
    # 未开启持续截图采集时，仅做 0.1ms 前台窗口句柄检查（不截图、不 OCR、不扫库）
    try:
        fg = ctypes.windll.user32.GetForegroundWindow()
        if not fg or fg == _overlay_hwnd():
            return
        app, win_title = _chat_app_for_hwnd(fg)
        if app is None or (want is not None and app is not want):
            return
        direct = read_window_title_fast(fg, app, window_title=win_title)
        if not direct:
            return
        title = _live_title(direct, app.key)
        pid, raw_win_title = window_identity(fg)
        shown = ov.current_chat() or ""
        if shown == title:
            state.update(
                hwnd=int(fg),
                app=app.key,
                chat=title,
                geometry=dict(chat=title, ocr_title=direct, pid=pid, window_title=raw_win_title),
            )
        elif not shown or (ov.auto_follow_enabled() and can_auto_switch()):
            prev = shown
            state.update(
                hwnd=int(fg),
                app=app.key,
                chat=title,
                geometry=dict(chat=title, ocr_title=direct, pid=pid, window_title=raw_win_title),
            )
            ov.set_chat(title)
            if prev and title != prev and hasattr(ov, "notify_session_switch"):
                ov.notify_session_switch(title, "已自动同步当前聊天窗口")
    except (RuntimeError, OSError):
        return


def tick():
    try:
        if _snapshot_busy and time.monotonic() - _snapshot_started_at > 12.0:
            _cancel_snapshot()
            ov.set_status("读取聊天窗口超时，请确认窗口有响应后重试", "warning")
        drain()
        _probe_foreground_follow()
        _probe_foreground_chat_switch()
        _process_pending_auto()
        while not update_result.empty():
            kind, payload = update_result.get()
            if kind == "found":
                ov.set_update(payload["version"], payload["url"], info=payload)
            elif kind == "latest":
                ov.set_update_status(f"当前已是最新版本 v{payload}", busy=False)
            elif kind == "downloaded":
                try:
                    os.startfile(payload)
                except Exception as e:
                    ov.set_update_status(f"已下载至 {payload}，请手动运行（{e}）", busy=False)
                    ov.set_status("安装向导启动失败，请手动运行已下载的安装包", "error")
                else:
                    ov.set_update_status("安装包校验通过，已启动安装向导", busy=False)
                    ov.set_status("新版安装包 SHA-256 校验通过，已启动安装向导", "success")
            elif kind == "install_err":
                ov.set_update_status(f"下载或校验失败：{payload}", busy=False)
                ov.set_status(f"更新下载失败：{payload}", "error")
            elif kind == "err":
                ov.set_update_status(f"检查更新失败：{payload}", busy=False)
        while not extras.empty():
            kind, payload, title, pkey, start_rev, selection = extras.get()
            if kind in ("snapshot_ok", "snapshot_err"):
                if not _snapshot_busy or start_rev != _snapshot_gen or not isinstance(selection, dict):
                    continue
                if selection.get("gen") != _snapshot_gen:
                    continue
                _cancel_snapshot()
                if kind == "snapshot_err":
                    ov.set_status(str(payload), "warning")
                else:
                    try:
                        _accept_snapshot(selection, payload, title)
                    except (OSError, RuntimeError, ValueError) as exc:
                        _sync_current_busy_ui()
                        ov.set_status(f"读取会话失败，请重试（{exc}）", "warning")
                continue
            summarizing_persona.discard(title)
            if selection is not None and selection != ov.qqGroup.selection_token():
                if title == ov.current_chat():
                    ov.set_persona_summarizing(False)
                    ov.set_status("会话或日期范围已变更，已忽略上一次关系概括", "idle")
                continue
            if kind == "persona":
                rel_to_save = payload["relation"] if payload.get("relation_valid") else None
                saved = settings.save_profile(
                    title,
                    background=payload["background"],
                    relation=rel_to_save,
                    my_tone=payload["my_tone"],
                    stats_note=payload.get("stats_note", ""),
                    profile_key=pkey,
                    expected_rev=start_rev,
                )
                if saved:
                    on_persona_changed(title)
                    if title == ov.current_chat():
                        ov.set_persona_summarizing(False)
                        ov.apply_persona_summary(title)
                        label = rel_to_save or "已更新背景与口吻"
                        ov.set_status(f"已自动概括并保存关系：{label}", "success")
                elif title == ov.current_chat():
                    ov.set_persona_summarizing(False)
                    ov.set_status("概括期间你已手动修改过该会话设定，已保留你的最新设定", "idle")
            elif title == ov.current_chat():
                ov.set_persona_summarizing(False)
                ov.set_status("关系概括失败：" + str(payload), "warning")
        while not results.empty():
            kind, r, title, revision = results.get()
            if chatapps.is_archived_chat(title):
                chat = chat_of(title)
                chat["busy"] = False
                visible = conversation_is_current(title)
                if kind == "ok":
                    is_stale = revision != chat["rev"]
                    if is_stale:
                        if visible:
                            _sync_current_busy_ui()
                            ov.set_status("收到更新的消息，已丢弃旧请求的结果", "warning")
                        continue
                    stored = r
                    chat["result"] = stored
                    if visible:
                        ov.show(stored)
                elif kind == "copilot_ok":
                    if revision != chat["rev"]:
                        if visible:
                            _sync_current_busy_ui()
                            ov.set_status("收到更新的消息，已丢弃旧参谋结果", "warning")
                        continue
                    out, user_text = r
                    chat["result"] = out
                    chat.setdefault("copilot_history", []).extend([
                        {"role": "user", "content": user_text},
                        {"role": "assistant", "content": out.get("advisor_reply", "")},
                    ])
                    del chat["copilot_history"][:-16]
                    chat.setdefault("extra_notes", []).append(user_text[:300])
                    del chat["extra_notes"][:-8]
                    if visible:
                        ov.show(out)
                        ov.show_copilot_reply(title, user_text, out.get("advisor_reply", ""), out.get("memory_candidate", ""))
                    else:
                        ov.show_copilot_reply(title, user_text, out.get("advisor_reply", ""), out.get("memory_candidate", ""))
                elif visible:
                    _sync_current_busy_ui()
                    ov.set_status(str(r)[:180], "error")
                continue
            state["busy"] = False
            if state["rerun"]:
                (t, msgs), state["rerun"] = state["rerun"], None
                if t == ov.current_chat() and t == state["chat"]:
                    start_analyze(t, msgs, silent=True)
                else:
                    _sync_current_busy_ui()
                continue
            visible = (title == ov.current_chat())
            if revision != chat_of(title)["rev"]:
                if visible:
                    _sync_current_busy_ui()
                continue
            if kind == "ok":
                chat_of(title)["result"] = r
                if visible:
                    ov.show(r)
                else:
                    _sync_current_busy_ui()
            elif kind == "copilot_ok":
                chat = chat_of(title)
                out, user_text = r
                chat["result"] = out
                chat.setdefault("copilot_history", []).extend([
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": out.get("advisor_reply", "")},
                ])
                del chat["copilot_history"][:-16]
                chat.setdefault("extra_notes", []).append(user_text[:300])
                del chat["extra_notes"][:-8]
                ov.show_copilot_reply(title, user_text, out.get("advisor_reply", ""), out.get("memory_candidate", ""))
                if visible:
                    ov.show(out)
                else:
                    _sync_current_busy_ui()
            else:
                if visible:
                    _sync_current_busy_ui()
                    ov.set_status("生成失败，请检查网络和服务设置；新消息到来后会重试。", "error")
                ov.log(str(r))
    except Exception:
        traceback.print_exc()
    ov.after(50, tick)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    ctypes.windll.user32.SetProcessDPIAware()
    # 首次绑定采集窗口时创建专属进程队列。
    capture_on = multiprocessing.Event()
    debug_on = multiprocessing.Event()
    child = dbg = None
    ov = Overlay(
        on_fill=fill_reply,
        on_focus_window=focus_chat_window,
        has_live_window_for=has_live_window_for,
        on_toggle_capture=on_toggle_capture,
        on_target_change=on_target_change,
        on_capture_platform_changed=on_capture_platform_changed,
        on_toggle_debug=set_debug,
        on_language_changed=on_language_changed,
        on_quick_analyze=quick_analyze,
        on_archive_synced=on_archive_synced,
        on_archive_load_failed=on_archive_load_failed,
        on_archive_fetch_done=on_archive_fetch_done,
        on_view_changed=on_view_changed,
        is_busy_of=is_chat_busy,
        can_auto_switch=can_auto_switch,
        on_follow_toggled=on_follow_toggled,
        on_auto_persona=auto_summarize_persona,
        on_persona_changed=on_persona_changed,
        on_copilot_send=send_copilot,
        on_copilot_clear=clear_copilot,
        result_of=lambda t: chats.get(t, {}).get("result"),
    )
    ov.start_archive_sync()
    activity.log(
        "启动",
        f"AI Help Chat v{VERSION} 已启动 · "
        + ("微信 / QQ 本地数据源可用" if ov.qqGroup.configured else "等待配置微信或 QQ 数据源"),
        level="success" if ov.qqGroup.configured else "info",
    )
    guide_opened = ov.maybe_show_onboarding()
    initialize_capture()
    if settings.debug_view():
        set_debug(True)
    if not settings.has_key() and not guide_opened:
        ov.set_status("请先在设置中配置模型", "warning")
        ov.after(0, ov.open_settings)
    ov.on_check_update = start_manual_update_check
    ov.on_install_update = start_update_install
    if settings.check_update() and update.parse_version(VERSION):
        threading.Thread(target=check_update_bg, daemon=True).start()
    ov.after(50, tick)
    try:
        ov.run()
    finally:
        ov.shutdown()
        _LLM_POOL.shutdown(wait=False, cancel_futures=True)
        if child is not None:
            child.terminate()
