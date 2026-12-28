# -*- coding: utf-8 -*-
"""设置持久化。key 硬约束（docs/KICKOFF.md #6）：只进环境变量，绝不落文件；其余设置落 config.json。

key 的持久化走 Windows 用户环境变量（注册表 HKCU\\Environment，跟 setx 写的是同一个地方）。
起草 LLM_API_KEY 必填，所有 OpenAI/Anthropic 兼容来源共用这一把。
读的时候先看进程环境，没有就直接读注册表——IDE 启动时把环境快照拿走了，之后再 Run 继承的还是旧环境，
只靠 os.environ 会「保存了下次打开还是没有」。"""
from __future__ import annotations

import contextlib
import ctypes
import functools
import hashlib
import json
import os
import sys  # 只为下面这一处：打包后 __file__ 指向临时解包目录，config.json 得放在 exe 旁边才存得住
import threading

from core import personas
from core.providers import CUSTOM, DRAFT_PROVIDERS, LEGACY, LLM_ENV
from app import chatapps, shared_state

_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CONFIG = os.path.join(_ROOT, "config.json")
_DEFAULT_RELATIONSHIP = "friends"
_DEFAULT_CONTEXT = 10
_DEFAULT_RANGE_DAYS = 30
_DEFAULT_DRAFT = "deepseek"
_LOCK = threading.RLock()
RELATION_TYPES = (
    "默认日常（普通朋友/熟人）",
    "铁哥们 / 闺蜜 / 室友",
    "同学 / 普通朋友",
    "老师 / 导师 / 上级前辈",
    "同事 / 项目合作",
    "家人 / 亲戚",
    "暧昧 / 追求对象（攻略模式）",
    "恋人 / 伴侣",
    "群聊：熟人/死党吹水群",
    "群聊：课程/工作/通知群",
    "自定义设定",
)
ROMANTIC_RELATIONS = frozenset(("暧昧 / 追求对象（攻略模式）", "恋人 / 伴侣"))
PURSUIT_LEVELS = (
    "关闭（纯日常）",
    "轻度（自然拉近）",
    "中度（积极升温）",
    "拉满（最高攻略）",
)
PURSUIT_HINTS = (
    "",
    "攻略强度：轻度（保持当前身份自然拉近距离，适度关心和留轻钩子，不突兀）",
    "攻略强度：中度（在当前关系基础上积极升温，主动抛接情绪、制造轻松暧昧与共同话题）",
    "攻略强度：最高（攻略模式拉满！在当前关系基础上高频捕捉情绪与切入点，主动拉近距离、自然暧昧升温、顺势制造互动钩子与约见契机，绝不油腻套路、保持真人口语）",
)


@contextlib.contextmanager
def _file_lock():
    """跨进程文件锁（可用时启用；目录异常或只读测试路径下优雅退化给目标写操作自己报错）。"""
    lock_path = _CONFIG + ".lock"
    fh = None
    locked = False
    try:
        fh = open(lock_path, "a+b")
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            locked = True
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            locked = True
    except OSError:
        pass
    try:
        yield
    finally:
        if fh is not None:
            if locked:
                with contextlib.suppress(OSError):
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                fh.close()


def _locked(fn):
    """同一进程与多实例间的保存与快照互斥，避免读到半提交的来源/key 组合或互丢档案。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _read(name: str, default=None):
    """读 config.json 里的一个字段；每次都重新读文件，改设置不用重启进程。"""
    try:
        with open(_CONFIG, encoding="utf-8") as f:
            value = json.load(f).get(name)
    except (OSError, ValueError):
        return default
    return default if value is None else value


def _read_config_strict() -> dict:
    """写前读取完整配置：仅文件不存在时初始化为空字典，损坏或被锁定时抛错保护原文件。"""
    try:
        with open(_CONFIG, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("配置文件顶层结构不是 JSON 对象")
    return data


CAPTURE_PLATFORMS = ("auto", "wechat", "qq")
CATALOG_FILTERS = ("all", "qq", "wechat")


def capture_platform() -> str:
    value = _read("capture_platform")
    return value if value in CAPTURE_PLATFORMS else "auto"


def catalog_filter() -> str:
    value = _read("catalog_filter")
    return value if value in CATALOG_FILTERS else "all"


def relationship() -> str:
    return str(_read("relationship") or _DEFAULT_RELATIONSHIP)

def context() -> int:
    """参考上下文条数：起草和判断各看最近多少条消息。3~30，缺失/脏数据一律退默认值。"""
    try:
        n = int(_read("context", _DEFAULT_CONTEXT))
    except (TypeError, ValueError):
        return _DEFAULT_CONTEXT
    return max(3, min(30, n))

def style() -> str:
    """用户自己描述的说话风格（可选，自由文本），只喂给起草模型。默认空 = 只照着最近的消息模仿。"""
    return str(_read("style") or "")

def default_persona() -> str:
    """新会话未单独设定人格时使用的默认人格（白名单 ID）。"""
    return personas.normalize(_read("default_persona"))

def range_days() -> int:
    """默认拉取天数：新会话打开时自动回填的日期跨度。1~3650，脏数据退默认 30 天。"""
    try:
        n = int(_read("range_days", _DEFAULT_RANGE_DAYS))
    except (TypeError, ValueError):
        return _DEFAULT_RANGE_DAYS
    return max(1, min(3650, n))

def language() -> str:
    """配置中选择的界面语言；启动环境变量的覆盖由 i18n 处理。"""
    return str(_read("lang") or "zh").strip().lower()

def draft_provider() -> str:
    """起草走哪家（见 core/providers.DRAFT_PROVIDERS）。未知值退回默认 DeepSeek。"""
    v = _read("draft_provider")
    return v if v in DRAFT_PROVIDERS else _DEFAULT_DRAFT

def draft_provider_name() -> str:
    return DRAFT_PROVIDERS[draft_provider()].name

def draft_model() -> str:
    """起草模型 id；空 = 用该来源的默认模型（有的来源没有默认，那就得自己选）。"""
    return str(_read("draft_model") or "") or DRAFT_PROVIDERS[draft_provider()].default

def draft_base_url() -> str:
    """自定义来源的 Base URL；其余来源用表里的，这里返回空。"""
    return str(_read("draft_base_url") or "") if draft_provider() in CUSTOM else ""

def reply_target() -> bool:
    """群聊指定回复对象：开了才在界面上选回复给谁、才把对象喂给模型。默认关。"""
    return bool(_read("reply_target", False))

def auto_analyze() -> bool:
    """收到新消息是否自动发起 API 分析；默认关（零自动 API 消耗，按需点按钮生成）。"""
    return bool(_read("auto_analyze", False))


CLOSE_ACTIONS = ("ask", "tray", "exit")
HOTKEY_PRESETS = ("Alt+Q", "Ctrl+Shift+R", "Ctrl+Alt+A", "")


def close_action() -> str:
    """点击关闭主窗时的行为：ask=弹窗询问 / tray=最小化到托盘后台维护 / exit=直接退出。"""
    v = str(_read("close_action") or "ask").strip().lower()
    return v if v in CLOSE_ACTIONS else "ask"


def notify_on_switch() -> bool:
    """后台维护窗口或自动跟随切换到新会话时，是否弹出轻量切换提醒条（默认开）。"""
    return bool(_read("notify_on_switch", True))


def qq_main_window() -> bool:
    """是否允许直接识别新版 QQ NT 主窗口里的聊天区（默认开，无需单独弹出好友小窗）。"""
    return bool(_read("qq_main_window", True))


def global_hotkey() -> str:
    """全局一键召唤快捷键；空字符串表示关闭。"""
    v = _read("global_hotkey", "Alt+Q")
    if v is None:
        return "Alt+Q"
    s = str(v).strip()
    return s if s in HOTKEY_PRESETS else "Alt+Q"


def session_auto(profile_key: str | None) -> bool:
    row = (_read("session_reply", {}) or {}).get(profile_key or "", {})
    mode = row.get("mode", "inherit")
    return auto_analyze() if mode == "inherit" else mode == "auto"


def session_reply_mode(profile_key: str | None) -> str:
    return (_read("session_reply", {}) or {}).get(profile_key or "", {}).get("mode", "inherit")


def startup_session() -> dict:
    value = _read("startup_session", {})
    return value if isinstance(value, dict) else {}


@_locked
def save_startup_session(value: dict) -> None:
    from services.qq_chat_archive.scope import date_bounds
    date_bounds(value.get("date_from"), value.get("date_to"))
    if not value.get("profile_key"):
        raise ValueError("请选择一个会话")
    with _file_lock():
        data = _read_config_strict()
        data["startup_session"] = {key: value[key] for key in
                                   ("profile_key", "date_from", "date_to", "listen", "restore")}
        _write_config(data)


def session_context(profile_key: str | None) -> int:
    row = (_read("session_reply", {}) or {}).get(profile_key or "", {})
    return max(3, min(30, int(row.get("context", context()))))


@_locked
def save_session_reply(profile_key: str, mode: str, context_n: int | None = None) -> None:
    if not profile_key or mode not in ("inherit", "manual", "auto"):
        raise ValueError("请选择会话和生成方式")
    with _file_lock():
        data = _read_config_strict()
        row = data.setdefault("session_reply", {}).setdefault(profile_key, {})
        row["mode"] = mode
        if context_n is not None:
            row["context"] = max(3, min(30, int(context_n)))
        _write_config(data)


def _legacy_scope(title: str) -> str:
    return "archived" if chatapps.is_archived_chat(title) else "ocr"


def profile_of(title: str, *, profile_key: str | None = None) -> dict:
    """按稳定身份主键 `(platform:account:kind:peer)`（或 OCR 会话名）读取关系设定与修订号。"""
    data = _read("app_profiles", {})
    row = None
    pkey = (profile_key or "").strip()
    if isinstance(data, dict) and (pkey or title):
        if pkey:
            by_id = data.get("by_id")
            if isinstance(by_id, dict) and isinstance(by_id.get(pkey), dict):
                row = by_id[pkey]
            elif title:
                scoped = data.get(_legacy_scope(title), {})
                cand = scoped.get(title) if isinstance(scoped, dict) else None
                if isinstance(cand, dict) and cand.get("_claimed_by") in (None, pkey):
                    row = cand
        else:
            scoped = data.get(_legacy_scope(title), {})
            if isinstance(scoped, dict):
                row = scoped.get(title)
    if not isinstance(row, dict):
        row = {}
    if not row:
        # 手机端只保存了一个「当前会话」的设定；电脑端没有单独配置时沿用它，
        # 一旦本机保存过（或清空过）就完全以本机为准。
        shared = shared_state.scope_for_profile(pkey)
        if shared:
            shared_rel = str(shared.get("relation") or "").strip()
            known_rel = shared_rel if shared_rel in RELATION_TYPES else ""
            return {
                "relation": known_rel,
                "background": "" if known_rel else shared_rel,
                "my_tone": "",
                "stats_note": "",
                "memories": [],
                "persona": personas.normalize(shared.get("persona") or default_persona()),
                "pursuit_level": 0,
                "rev": 0,
                "_shared": True,
            }
    rev = int(row.get("rev") or 0) if isinstance(row.get("rev"), int) else 0
    if row.get("_deleted"):
        return {
            "relation": "", "background": "", "my_tone": "", "stats_note": "",
            "memories": [],
            "persona": default_persona(), "pursuit_level": 0, "rev": rev,
        }
    try:
        pursuit_level = max(0, min(len(PURSUIT_LEVELS) - 1, int(row.get("pursuit_level") or 0)))
    except (TypeError, ValueError):
        pursuit_level = 0
    return {
        "relation": str(row.get("relation") or ""),
        "background": str(row.get("background") or ""),
        "my_tone": str(row.get("my_tone") or ""),
        "stats_note": str(row.get("stats_note") or ""),
        "memories": _normalize_memories(row.get("memories")),
        "persona": personas.normalize(row.get("persona") or default_persona()),
        "pursuit_level": pursuit_level,
        "rev": rev,
    }


def _normalize_memories(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = " ".join(str(item or "").split()).strip()[:160]
        if text and text not in out:
            out.append(text)
        if len(out) >= 12:
            break
    return out


def profile_rev(title: str, *, profile_key: str | None = None) -> int:
    return int(profile_of(title, profile_key=profile_key).get("rev") or 0)


@_locked
def save_profile(
    title: str,
    background: str = "",
    *,
    relation: str | None = None,
    my_tone: str | None = None,
    stats_note: str | None = None,
    memories: list[str] | None = None,
    persona: str | None = None,
    pursuit_level: int | None = None,
    profile_key: str | None = None,
    expected_rev: int | None = None,
) -> bool:
    pkey = (profile_key or "").strip()
    if (not title and not pkey) or len(str(title or "")) > 200 or len(background) > 350:
        raise ValueError("请确认会话名；设定说明最多 350 字")
    with _file_lock():
        data = _read_config_strict()
        app_profiles = data.get("app_profiles", {})
        if not isinstance(app_profiles, dict):
            app_profiles = {}
        scope = _legacy_scope(title)
        scoped = app_profiles.get(scope, {})
        if not isinstance(scoped, dict):
            scoped = {}
        by_id = app_profiles.get("by_id", {})
        if not isinstance(by_id, dict):
            by_id = {}

        if pkey:
            prev = by_id.get(pkey)
            if not isinstance(prev, dict) and title:
                cand = scoped.get(title) if isinstance(scoped.get(title), dict) else {}
                prev = cand if cand.get("_claimed_by") in (None, pkey) else {}
        else:
            prev = scoped.get(title) if isinstance(scoped.get(title), dict) else {}

        cur_rev = int(prev.get("rev") or 0) if isinstance(prev, dict) and isinstance(prev.get("rev"), int) else 0
        if expected_rev is not None and cur_rev != int(expected_rev):
            # User manually edited or reset the persona while background summary was in flight
            return False
        was_deleted = bool(prev.get("_deleted")) if isinstance(prev, dict) else False
        kept_persona = personas.normalize(prev.get("persona")) if not was_deleted else personas.DEFAULT_PERSONA
        try:
            kept_pursuit = max(0, min(len(PURSUIT_LEVELS) - 1, int(prev.get("pursuit_level") or 0))) if not was_deleted else 0
        except (TypeError, ValueError):
            kept_pursuit = 0
        next_pursuit = kept_pursuit if pursuit_level is None else max(0, min(len(PURSUIT_LEVELS) - 1, int(pursuit_level)))
        kept_memories = [] if was_deleted else _normalize_memories(prev.get("memories") if isinstance(prev, dict) else [])
        entry = {
            "relation": ("" if was_deleted else prev.get("relation", "")) if relation is None else str(relation).strip()[:400],
            "background": str(background).strip()[:350],
            "my_tone": ("" if was_deleted else prev.get("my_tone", "")) if my_tone is None else str(my_tone).strip()[:200],
            "stats_note": ("" if was_deleted else prev.get("stats_note", "")) if stats_note is None else str(stats_note).strip()[:150],
            "memories": kept_memories if memories is None else _normalize_memories(memories),
            "persona": kept_persona if persona is None else personas.normalize(persona),
            "pursuit_level": next_pursuit,
            "rev": cur_rev + 1,
        }
        if pkey:
            by_id[pkey] = entry
            app_profiles["by_id"] = by_id
            if title:
                legacy_row = scoped.get(title)
                if not isinstance(legacy_row, dict) or legacy_row.get("_claimed_by") in (None, pkey):
                    scoped[title] = {**entry, "_claimed_by": pkey}
        elif title:
            claimed = prev.get("_claimed_by") if isinstance(prev, dict) else None
            scoped[title] = {**entry, "_claimed_by": claimed} if claimed else entry
            if claimed:
                by_id[claimed] = entry
                app_profiles["by_id"] = by_id
        app_profiles[scope] = scoped
        data["app_profiles"] = app_profiles
        _write_config(data)
        return True


@_locked
def clear_profile(title: str, *, profile_key: str | None = None) -> None:
    pkey = (profile_key or "").strip()
    if not title and not pkey:
        return
    with _file_lock():
        try:
            data = _read_config_strict()
        except FileNotFoundError:
            return
        app_profiles = data.get("app_profiles")
        if not isinstance(app_profiles, dict):
            return
        changed = False
        if pkey:
            by_id = app_profiles.get("by_id")
            if not isinstance(by_id, dict):
                by_id = {}
            prev = by_id.get(pkey) if isinstance(by_id.get(pkey), dict) else {}
            cur_rev = int(prev.get("rev") or 0) if isinstance(prev.get("rev"), int) else 0
            by_id[pkey] = {"_deleted": True, "rev": cur_rev + 1}
            app_profiles["by_id"] = by_id
            changed = True
        if title:
            for scope in ("archived", "ocr"):
                scoped = app_profiles.get(scope)
                if isinstance(scoped, dict) and title in scoped:
                    prev_s = scoped.get(title)
                    if not pkey or (isinstance(prev_s, dict) and prev_s.get("_claimed_by") in (None, pkey)):
                        next_rev = (int(prev_s.get("rev") or 0) + 1) if isinstance(prev_s, dict) else 1
                        scoped[title] = {"_deleted": True, "rev": next_rev, **({"_claimed_by": pkey} if pkey else {})}
                        changed = True
        if changed:
            data["app_profiles"] = app_profiles
            _write_config(data)


@_locked
def add_profile_memory(title: str, memory: str, *, profile_key: str | None = None) -> bool:
    """将用户确认的长期信息追加到当前联系人档案中（去重、最多保留 12 条）。"""
    clean = " ".join(str(memory or "").split()).strip()[:160]
    if not clean or (not title and not (profile_key or "").strip()):
        return False
    cur = profile_of(title, profile_key=profile_key)
    existing = list(cur.get("memories") or [])
    if clean in existing:
        return False
    existing.append(clean)
    return save_profile(
        title,
        background=cur.get("background", ""),
        memories=existing[-12:],
        profile_key=profile_key,
    )


def profile_context(title: str, *, profile_key: str | None = None, redact_title: bool | None = None,
                    is_group: bool = False) -> str:
    row = profile_of(title, profile_key=profile_key)
    rel = row["relation"].strip()
    bg = row["background"].strip()
    tone = row["my_tone"].strip()
    mems = list(row.get("memories") or [])
    pursuit = max(0, min(len(PURSUIT_HINTS) - 1, int(row.get("pursuit_level") or 0)))
    pursuit_note = PURSUIT_HINTS[pursuit]
    persona_note = personas.context(row.get("persona"))
    hide_name = redact_sensitive() if redact_title is None else bool(redact_title)

    def with_persona(text: str) -> str:
        if mems:
            text = f"{text}；长期记忆要点：{' / '.join(mems[:8])}"
        if pursuit_note and not is_group and not chatapps.is_archived_group(title):
            text = f"{text}；{pursuit_note}"
        return f"{text}；{persona_note}" if persona_note else text

    if is_group or chatapps.is_archived_group(title):
        if not chatapps.is_archived_group(title):
            base = "实时群聊"
        elif title == chatapps.ARCHIVED_GROUP_CHAT:
            base = "QQ 归档置顶群聊"
        elif hide_name:
            base = "微信群聊" if chatapps.is_wechat_archived(title) else "QQ 群聊"
        elif chatapps.is_wechat_archived(title):
            base = f"微信群聊「{title.removesuffix(chatapps.WECHAT_GROUP_SUFFIX)}」"
        else:
            base = f"QQ 群聊「{title.removesuffix(chatapps.ARCHIVED_GROUP_SUFFIX)}」"
        parts = [base]
        if rel and rel != "默认日常（普通朋友/熟人）":
            parts.append(f"群定位：{rel}")
        if bg:
            parts.append(f"群背景与相处特点：{bg}")
        if tone:
            parts.append(f"我在该群平时说话风格：{tone}")
        if len(parts) == 1:
            return with_persona(
                base + "，群友日常交流，请按发言人名字、引用链和图片内容自然口语接话，绝不套用恋爱攻略话术。"
            )
        return with_persona("；".join(parts) + "（群聊场景，绝不套用恋爱攻略话术）")

    if chatapps.is_archived_chat(title):
        if rel in ROMANTIC_RELATIONS or pursuit > 0:
            parts = [f"双方关系：{rel or '朋友'}"]
            if bg:
                parts.append(f"关系背景：{bg}")
            if tone:
                parts.append(f"我对TA平时说话口吻：{tone}")
            return with_persona("；".join(parts))
        if (rel and rel != "默认日常（普通朋友/熟人）") or bg or tone:
            parts = [f"双方真实关系：{rel or '日常朋友/熟人'}"]
            if bg:
                parts.append(f"相处背景与互动特点：{bg}")
            if tone:
                parts.append(f"我对TA平时的说话口吻：{tone}")
            return with_persona(
                "；".join(parts) + "（非恋爱攻略场景，请严格贴合该身份分寸与平时语气自然回复）"
            )
        return with_persona(
            "日常一对一私聊（普通朋友/同学/熟人，请根据对话里的实际称呼、话题和熟稔度自然回复，不要默认当成情侣或恋爱攻略对象）"
        )

    if (rel and rel != "默认日常（普通朋友/熟人）") or bg or tone:
        parts = [f"双方关系：{rel or relationship()}"]
        if bg:
            parts.append(f"相处背景：{bg}")
        if tone:
            parts.append(f"平时口吻：{tone}")
        return with_persona("；".join(parts))
    return with_persona(relationship())

def redact_sensitive() -> bool:
    """发送给模型前是否替换常见敏感信息；默认开。"""
    return bool(_read("redact_sensitive", True))

def thinking() -> bool:
    """起草时是否开思考模式：慢且贵，默认关。只有 DeepSeek / Anthropic 吃它。"""
    return bool(_read("thinking", False))

def check_update() -> bool:
    """启动时要不要去 GitHub 查一次最新版本号：默认开，只出这一次网，设置里能关。"""
    return bool(_read("check_update", True))

def debug_view() -> bool:
    """调试视图：另开一个窗口实时画识别框。默认关，开了子进程才往队列里送帧。"""
    return bool(_read("debug_view", False))

def _read_env(env_name: str) -> str:
    """进程环境优先；没有就读注册表并带进进程环境，之后 core/ 里按 os.environ 读就有了。"""
    registry_value = ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            registry_value = str(winreg.QueryValueEx(k, env_name)[0]).strip()
    except Exception:
        registry_value = ""
    v = registry_value or os.environ.get(env_name, "").strip()
    if not v:
        return ""
    os.environ[env_name] = v
    return v

def _set_key(env_name: str, value: str) -> None:
    """只写进程环境 + HKCU\\Environment，不写任何文件。

    注册表写失败时不能留下“config 已换来源、进程却还是旧 key”的假成功；
    先写注册表，成功后再更新进程环境，异常交给设置页显示。
    """
    try:
        import winreg
    except ImportError:  # 非 Windows 开发环境
        os.environ[env_name] = value
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, env_name, 0, winreg.REG_SZ, value)
    os.environ[env_name] = value


def _notify_env() -> None:
    """告诉别的进程环境变量变了。不能用 SendMessageTimeout 对 HWND_BROADCAST：
    它会逐个窗口等回复，超时 5 秒还按窗口数累加，保存按钮在界面线程上就卡死。
    SendNotifyMessage 把消息交出去就返回。"""
    try:
        fn = ctypes.windll.user32.SendNotifyMessageW
        fn.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p)
        fn.restype = ctypes.c_int
        fn(0xFFFF, 0x001A, 0, "Environment")  # HWND_BROADCAST, WM_SETTINGCHANGE
    except Exception:
        pass


def _base_scope(value: str | None) -> str:
    """Base URL 的密钥归属口径；末尾斜杠不影响是不是同一个端点。"""
    return str(value or "").strip().rstrip("/")


def llm_key() -> str:
    """当前起草来源真正可用的 key；别的来源留下的 key 不算。"""
    return llm_key_for(draft_provider())

def has_llm_key() -> bool:
    return bool(llm_key())

def key_present() -> bool:
    """环境/注册表里是否有 LLM key；只用于提示重填，不代表它已绑定当前来源。"""
    return bool(_read_env(LLM_ENV))

def key_owner() -> str:
    """当前 key 属于哪个来源。

    新版本必须写 ``key_owner``。只有旧版 ``DEEPSEEK_API_KEY`` 且没有
    ``LLM_API_KEY`` 时，才把它唯一可能对应的 DeepSeek 作为归属；无法确认来源的
    新 key 一律返回空，不能猜测给任意来源使用。
    """
    owner = str(_read("key_owner") or "").strip()
    if owner:
        return owner
    if _read_env(LLM_ENV):
        return ""
    legacy = LEGACY.get(LLM_ENV, "")
    return _DEFAULT_DRAFT if legacy and _read_env(legacy) else ""


def key_base_url() -> str:
    """当前 LLM key 绑定的自定义 Base URL；预置来源为空。"""
    return _base_scope(_read("key_base_url"))


def key_fingerprint(value: str) -> str:
    """密钥指纹：只用于确认注册表里的 key 与 config 记录的是同一把，不可反推原文。"""
    value = str(value or "").strip()
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def llm_key_for(provider: str, base_url: str | None = None) -> str:
    """只有 key 明确属于该来源时才返回，绝不拿旧来源的 key 打新来源。"""
    owner = key_owner()
    if owner != provider:
        # 电脑端没有单独配来源时，复用手机归档页保存的 DeepSeek Key；
        # 本机显式配过其它来源就不跨来源借用。
        if owner:
            return ""
        return shared_state.key_for_provider(provider, base_url)
    if provider in CUSTOM:
        current = (base_url if base_url is not None
                   else (draft_base_url() if draft_provider() == provider else ""))
        current = _base_scope(current)
        if not current or key_base_url() != current:
            return ""
    value = _read_env(LLM_ENV)
    if value:
        expected = str(_read("key_fingerprint") or "").strip()
        if not expected or key_fingerprint(value) != expected:
            return ""
        return value
    legacy = LEGACY.get(LLM_ENV, "")
    if legacy and provider == _DEFAULT_DRAFT:
        return _read_env(legacy)
    return ""

def key_source() -> str:
    """当前可用 key 来自本机还是手机归档页；界面只显示来源，不显示密钥。"""
    provider = draft_provider()
    if not llm_key_for(provider, draft_base_url()):
        return ""
    return "pc" if key_owner() == provider else "shared"

def has_llm_key_for(provider: str) -> bool:
    return bool(llm_key_for(provider))

def has_key() -> bool:
    """界面上的「配没配好」以当前起草来源为准。"""
    return has_llm_key_for(draft_provider())


def analysis_snapshot(title: str | None = None, *, profile_key: str | None = None,
                      is_group: bool = False) -> dict:
    """一次取齐本次分析要用的配置和 key，后台线程不再分多次读。"""
    with _LOCK:
        provider = draft_provider()
        base = draft_base_url()
        redact_on = redact_sensitive()
        rel_ctx = profile_context(title, profile_key=profile_key, redact_title=redact_on, is_group=is_group) if title else relationship()
        return {
            "relationship": rel_ctx,
            "context": session_context(profile_key),
            "style": style(),
            "provider": provider,
            "provider_name": DRAFT_PROVIDERS[provider].name,
            "model": draft_model(),
            "base_url": base,
            "api_key": llm_key_for(provider, base),
            "thinking": thinking(),
            "redact_sensitive": redact_on,
        }


def _write_config(data: dict) -> None:
    """使用进程+线程独占临时文件原子替换 config.json，避免并发或崩溃损坏。"""
    tmp = f"{_CONFIG}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _CONFIG)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


@_locked
def save(relationship_text: str | None = None, context_n: int | None = None, *,
         capture_platform_text: str | None = None, catalog_filter_text: str | None = None,
         draft_provider_text: str | None = None,
         llm_key_text: str | None = None, draft_model_text: str | None = None,
         draft_base_url_text: str | None = None, reply_target_on: bool | None = None,
         auto_analyze_on: bool | None = None, redact_sensitive_on: bool | None = None,
         style_text: str | None = None, thinking_on: bool | None = None,
         check_update_on: bool | None = None, debug_view_on: bool | None = None,
         lang_text: str | None = None, key_owner_text: str | None = None,
         default_persona_text: str | None = None, range_days_n: int | None = None,
         close_action_text: str | None = None, notify_on_switch_on: bool | None = None,
         qq_main_window_on: bool | None = None, global_hotkey_text: str | None = None) -> None:
    """每个参数为空/None = 保留当前值。key 写进程环境 + HKCU\\Environment，不写任何文件。"""
    with _file_lock():
        draft = draft_provider_text if draft_provider_text in DRAFT_PROVIDERS else draft_provider()
        owner = key_owner_text if key_owner_text is not None else key_owner()
        if llm_key_text:
            owner = draft
        key_base = ""
        if llm_key_text and draft in CUSTOM:
            saved_base = draft_base_url_text if draft_base_url_text is not None else _read("draft_base_url")
            key_base = _base_scope(saved_base)
        n = context() if context_n is None else max(3, min(30, int(context_n)))
        keep = lambda new, name: str(_read(name) or "") if new is None else str(new).strip()
        flag = lambda new, now: now() if new is None else bool(new)
        existing_profiles = _read("app_profiles", {})
        data = {
            **_read_config_strict(),
            "capture_platform": (capture_platform_text if capture_platform_text in CAPTURE_PLATFORMS
                                 else capture_platform() if capture_platform_text is None else "auto"),
            "catalog_filter": (catalog_filter_text if catalog_filter_text in CATALOG_FILTERS
                               else catalog_filter() if catalog_filter_text is None else "all"),
            "relationship": relationship_text or relationship(),
            "context": n,
            "style": keep(style_text, "style"),
            "draft_provider": draft,
            "draft_model": keep(draft_model_text, "draft_model"),
            "draft_base_url": keep(draft_base_url_text, "draft_base_url"),
            "key_owner": owner,
            "key_base_url": key_base if llm_key_text else key_base_url(),
            "key_fingerprint": (key_fingerprint(llm_key_text) if llm_key_text
                                else str(_read("key_fingerprint") or "").strip()),
            "reply_target": flag(reply_target_on, reply_target),
            "auto_analyze": flag(auto_analyze_on, auto_analyze),
            "session_reply": _read("session_reply", {}),
            "startup_session": startup_session(),
            "redact_sensitive": flag(redact_sensitive_on, redact_sensitive),
            "thinking": flag(thinking_on, thinking),
            "check_update": flag(check_update_on, check_update),
            "debug_view": flag(debug_view_on, debug_view),
            "default_persona": (default_persona() if default_persona_text is None
                                else personas.normalize(default_persona_text)),
            "range_days": (range_days() if range_days_n is None
                           else max(1, min(3650, int(range_days_n)))),
            "close_action": (close_action_text if close_action_text in CLOSE_ACTIONS
                             else close_action() if close_action_text is None else "ask"),
            "notify_on_switch": flag(notify_on_switch_on, notify_on_switch),
            "qq_main_window": flag(qq_main_window_on, qq_main_window),
            "global_hotkey": (global_hotkey_text if global_hotkey_text in HOTKEY_PRESETS
                              else global_hotkey() if global_hotkey_text is None else "Alt+Q"),
            "app_profiles": existing_profiles if isinstance(existing_profiles, dict) else {},
        }
        lang = _read("lang") if lang_text is None else lang_text.strip().lower()
        if lang is not None:
            data["lang"] = lang
        _write_config(data)
        wrote_key = False
        for env, typed in ((LLM_ENV, llm_key_text),):
            if typed:
                _set_key(env, typed)
                wrote_key = True
        if wrote_key:
            _notify_env()
