# -*- coding: utf-8 -*-
"""设置持久化。key 硬约束（docs/KICKOFF.md #6）：只进环境变量，绝不落文件；其余设置落 config.json。

key 的持久化走 Windows 用户环境变量（注册表 HKCU\\Environment，跟 setx 写的是同一个地方）。
判断 JEV_API_KEY 可选；起草 LLM_API_KEY 必填，所有 OpenAI/Anthropic 兼容来源共用这一把。
读的时候先看进程环境，没有就直接读注册表——IDE 启动时把环境快照拿走了，之后再 Run 继承的还是旧环境，
只靠 os.environ 会「保存了下次打开还是没有」。"""
from __future__ import annotations

import ctypes
import functools
import hashlib
import json
import os
import sys  # 只为下面这一处：打包后 __file__ 指向临时解包目录，config.json 得放在 exe 旁边才存得住
import threading

from core.providers import CUSTOM, DRAFT_PROVIDERS, JEV_ENV, JEV_PROVIDERS, LEGACY, LLM_ENV
from app import chatapps

_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CONFIG = os.path.join(_ROOT, "config.json")
_DEFAULT_RELATIONSHIP = "friends"
_DEFAULT_CONTEXT = 10
_DEFAULT_JEV = "typesafe"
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


def _locked(fn):
    """同一进程里的保存与快照互斥，避免读到半提交的来源/key 组合。"""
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

def language() -> str:
    """配置中选择的界面语言；启动环境变量的覆盖由 i18n 处理。"""
    return str(_read("lang") or "zh").strip().lower()

def jev_provider() -> str:
    """判断模型走哪家：目前只有 typesafe（可选增强）。"""
    v = _read("jev_provider")
    return v if v in JEV_PROVIDERS else _DEFAULT_JEV

def jev_model() -> str:
    """判断模型 id；空 = 用该来源的默认模型。"""
    return str(_read("jev_model") or "") or JEV_PROVIDERS[jev_provider()].default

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


def profile_of(title: str) -> dict:
    """按会话独立保存的关系设定与平时口吻（不含聊天记录原文）。"""
    data = _read("app_profiles", {})
    row = None
    if isinstance(data, dict) and title:
        scoped = data.get("archived" if chatapps.is_archived_chat(title) else "ocr", {})
        if isinstance(scoped, dict):
            row = scoped.get(title)
    if not isinstance(row, dict):
        row = {}
    return {
        "relation": str(row.get("relation") or ""),
        "background": str(row.get("background") or ""),
        "my_tone": str(row.get("my_tone") or ""),
        "stats_note": str(row.get("stats_note") or ""),
    }


@_locked
def save_profile(
    title: str,
    background: str = "",
    *,
    relation: str | None = None,
    my_tone: str | None = None,
    stats_note: str | None = None,
) -> None:
    if not title or len(title) > 200 or len(background) > 350:
        raise ValueError("请确认会话名；设定说明最多 350 字")
    try:
        with open(_CONFIG, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    app_profiles = data.get("app_profiles", {})
    if not isinstance(app_profiles, dict):
        app_profiles = {}
    scope = "archived" if chatapps.is_archived_chat(title) else "ocr"
    scoped = app_profiles.get(scope, {})
    if not isinstance(scoped, dict):
        scoped = {}
    prev = scoped.get(title) if isinstance(scoped.get(title), dict) else {}
    scoped[title] = {
        "relation": prev.get("relation", "") if relation is None else str(relation).strip()[:80],
        "background": str(background).strip()[:350],
        "my_tone": prev.get("my_tone", "") if my_tone is None else str(my_tone).strip()[:150],
        "stats_note": prev.get("stats_note", "") if stats_note is None else str(stats_note).strip()[:150],
    }
    app_profiles[scope] = scoped
    data["app_profiles"] = app_profiles
    _write_config(data)


@_locked
def clear_profile(title: str) -> None:
    if not title:
        return
    try:
        with open(_CONFIG, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    app_profiles = data.get("app_profiles")
    if not isinstance(app_profiles, dict):
        return
    changed = False
    for scope in ("archived", "ocr"):
        scoped = app_profiles.get(scope)
        if isinstance(scoped, dict) and title in scoped:
            scoped.pop(title, None)
            changed = True
    if changed:
        _write_config(data)


def profile_context(title: str) -> str:
    row = profile_of(title)
    rel = row["relation"].strip()
    bg = row["background"].strip()
    tone = row["my_tone"].strip()

    if chatapps.is_archived_group(title):
        if title == chatapps.ARCHIVED_GROUP_CHAT:
            base = "QQ 归档置顶群聊"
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
            return base + "，群友日常交流，请按发言人名字、引用链和图片内容自然口语接话，绝不套用恋爱攻略话术。"
        return "；".join(parts) + "（群聊场景，绝不套用恋爱攻略话术）"

    if chatapps.is_archived_chat(title):
        if rel in ROMANTIC_RELATIONS:
            parts = [f"双方关系：{rel}"]
            if bg:
                parts.append(f"关系背景：{bg}")
            if tone:
                parts.append(f"我对TA平时说话口吻：{tone}")
            return "；".join(parts)
        if (rel and rel != "默认日常（普通朋友/熟人）") or bg or tone:
            parts = [f"双方真实关系：{rel or '日常朋友/熟人'}"]
            if bg:
                parts.append(f"相处背景与互动特点：{bg}")
            if tone:
                parts.append(f"我对TA平时的说话口吻：{tone}")
            return "；".join(parts) + "（非恋爱攻略场景，请严格贴合该身份分寸与平时语气自然回复）"
        return "日常一对一私聊（普通朋友/同学/熟人，请根据对话里的实际称呼、话题和熟稔度自然回复，不要默认当成情侣或恋爱攻略对象）"

    if (rel and rel != "默认日常（普通朋友/熟人）") or bg or tone:
        parts = [f"双方关系：{rel or relationship()}"]
        if bg:
            parts.append(f"相处背景：{bg}")
        if tone:
            parts.append(f"平时口吻：{tone}")
        return "；".join(parts)
    return relationship()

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
    v = os.environ.get(env_name, "").strip()
    if not v:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                v = str(winreg.QueryValueEx(k, env_name)[0]).strip()
        except Exception:  # 非 Windows / 没这个值
            v = ""
        if v:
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


def jev_key() -> str:
    """判断那把 key，两家来源共用。"""
    return _read_env(JEV_ENV)

def has_jev_key() -> bool:
    return bool(jev_key())

def llm_key() -> str:
    """当前起草来源真正可用的 key；别的来源留下的 key 不算。"""
    return llm_key_for(draft_provider())

def has_llm_key() -> bool:
    return bool(llm_key())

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
    if key_owner() != provider:
        return ""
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

def has_llm_key_for(provider: str) -> bool:
    return bool(llm_key_for(provider))

def has_key() -> bool:
    """界面上的「配没配好」以当前起草来源为准；JEV 是可选项。"""
    return has_llm_key_for(draft_provider())


def analysis_snapshot(title: str | None = None) -> dict:
    """一次取齐本次分析要用的配置和 key，后台线程不再分多次读。"""
    with _LOCK:
        provider = draft_provider()
        base = draft_base_url()
        rel_ctx = profile_context(title) if title else relationship()
        return {
            "relationship": rel_ctx,
            "context": context(),
            "style": style(),
            "provider": provider,
            "provider_name": DRAFT_PROVIDERS[provider].name,
            "model": draft_model(),
            "base_url": base,
            "api_key": llm_key_for(provider, base),
            "thinking": thinking(),
            "redact_sensitive": redact_sensitive(),
            "jev_provider": jev_provider(),
            "jev_model": jev_model(),
        }


def _write_config(data: dict) -> None:
    """原子替换 config.json，避免写到一半崩溃留下空文件/半文件。"""
    tmp = _CONFIG + ".tmp"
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
         jev_provider_text: str | None = None, jev_key_text: str | None = None,
         jev_model_text: str | None = None, draft_provider_text: str | None = None,
         llm_key_text: str | None = None, draft_model_text: str | None = None,
         draft_base_url_text: str | None = None, reply_target_on: bool | None = None,
         auto_analyze_on: bool | None = None, redact_sensitive_on: bool | None = None,
         style_text: str | None = None, thinking_on: bool | None = None,
         check_update_on: bool | None = None, debug_view_on: bool | None = None,
         lang_text: str | None = None, key_owner_text: str | None = None) -> None:
    """每个参数为空/None = 保留当前值。两把 key 写进程环境 + HKCU\\Environment，不写任何文件。"""
    jev = jev_provider_text if jev_provider_text in JEV_PROVIDERS else jev_provider()
    draft = draft_provider_text if draft_provider_text in DRAFT_PROVIDERS else draft_provider()
    owner = key_owner_text if key_owner_text is not None else key_owner()
    if llm_key_text:
        owner = draft
    key_base = ""
    if llm_key_text and draft in CUSTOM:
        saved_base = draft_base_url_text if draft_base_url_text is not None else _read("draft_base_url")
        key_base = _base_scope(saved_base)
    n = context() if context_n is None else max(3, min(30, int(context_n)))
    # 空串 = 清掉，None = 原样留着（读原始字段，别读补过默认值的那个）
    keep = lambda new, name: str(_read(name) or "") if new is None else str(new).strip()
    flag = lambda new, now: now() if new is None else bool(new)
    # 整个 dict 必须在 open(..., "w") **之前**拼好：open 一上来就把文件截断，
    # 之后再 _read() 读到的是空文件，None 那几项就不是「保留」而是被清空了。
    data = {
        # 关系为空 = 只改别的开关（调试视图那种单项保存），别把它写没了
        "relationship": relationship_text or relationship(), "context": n,
        "style": keep(style_text, "style"),
        "jev_provider": jev, "jev_model": keep(jev_model_text, "jev_model"),
        "draft_provider": draft, "draft_model": keep(draft_model_text, "draft_model"),
        "draft_base_url": keep(draft_base_url_text, "draft_base_url"),
        "key_owner": owner,
        "key_base_url": key_base if llm_key_text else key_base_url(),
        "key_fingerprint": (key_fingerprint(llm_key_text) if llm_key_text
                            else str(_read("key_fingerprint") or "").strip()),
        "reply_target": flag(reply_target_on, reply_target),
        "auto_analyze": flag(auto_analyze_on, auto_analyze),
        "redact_sensitive": flag(redact_sensitive_on, redact_sensitive),
        "thinking": flag(thinking_on, thinking),
        "check_update": flag(check_update_on, check_update),
        "debug_view": flag(debug_view_on, debug_view),
        "app_profiles": _read("app_profiles", {}) if isinstance(_read("app_profiles", {}), dict) else {},
    }
    lang = _read("lang") if lang_text is None else lang_text.strip().lower()
    if lang is not None:
        data["lang"] = lang
    _write_config(data)
    # config 先落盘 + key_fingerprint 绑定实际环境变量：两步之间崩溃或注册表写失败时，
    # 旧 key 的指纹对不上新记录，只会被判定为“需要重填”，不会串到新来源。
    wrote_key = False
    for env, typed in ((JEV_ENV, jev_key_text), (LLM_ENV, llm_key_text)):
        if typed:
            _set_key(env, typed)
            wrote_key = True
    if wrote_key:
        _notify_env()
