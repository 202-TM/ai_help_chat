# -*- coding: utf-8 -*-
"""手机归档页与电脑端共用的助手状态（只读）。

手机在「助手」页保存的 Key、会话范围、人格和关系写在归档服务的
``data/assistant.json``。电脑端启动归档面板时会解析同一个目录，因此这里
只负责定位和读取，不写文件，也不把 Key 回传界面。

查找顺序：显式环境变量 > 归档服务配置所在目录 > 源码内置目录 > 默认安装目录。
找不到或文件损坏时一律返回空，绝不让共享状态把本机配置打挂。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from core import dpapi


STATE_NAME = "assistant.json"
DEFAULT_BASE_URL = "https://api.deepseek.com"
MIN_KEY_LENGTH = 8
_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}


def _normalize_base(value: str | None) -> str:
    return str(value or "").strip().rstrip("/")


def state_paths() -> list[Path]:
    """按优先级列出候选的 assistant.json；只返回文件路径，不创建目录。"""
    explicit = os.environ.get("AI_HELP_CHAT_SHARED_STATE", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        return [path if path.suffix else path / "data" / STATE_NAME]

    roots: list[Path] = []
    archive_config = os.environ.get("AI_HELP_CHAT_QQ_ARCHIVE_CONFIG", "").strip()
    if archive_config:
        roots.append(Path(archive_config).expanduser().resolve().parent)
    roots.append(Path(__file__).resolve().parents[1] / "services" / "qq_chat_archive")
    roots.append(Path.home() / "Apps" / "QQ-Chat-Archive")
    if getattr(sys, "frozen", False):
        exe_root = Path(sys.executable).resolve().parent
        roots.extend((exe_root / "services" / "qq_chat_archive", exe_root))

    paths: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        path = root / "data" / STATE_NAME
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            paths.append(path)
    return paths


def load() -> dict:
    """读取第一份可解析的状态；文件缺失、损坏或结构不对都返回空字典。"""
    for path in state_paths():
        try:
            stat = path.stat()
        except OSError:
            continue
        fingerprint = (stat.st_mtime_ns, stat.st_size)
        key = str(path).lower()
        cached = _CACHE.get(key)
        if cached and cached[0] == fingerprint:
            return cached[1]
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            value = {}
        state = dict(value) if isinstance(value, dict) else {}
        enc = state.pop("key_dpapi", None)
        if enc and not state.get("key"):
            try:
                state["key"] = dpapi.unprotect_secret(str(enc))
            except Exception:
                state["key"] = ""
        _CACHE[key] = (fingerprint, state)
        return state
    return {}


def key_for_provider(provider: str, base_url: str | None = None) -> str:
    """只把共享 Key 交给同一个 DeepSeek 默认端点。

    归档页的助手固定按 OpenAI 兼容协议请求 DeepSeek；如果用户把手机端
    Base URL 改成了别的地址，就不能拿这把 Key 打电脑端的其它来源。
    """
    if provider != "deepseek":
        return ""
    state = load()
    key = str(state.get("key") or "").strip()
    if len(key) < MIN_KEY_LENGTH:
        return ""
    shared_base = _normalize_base(state.get("base_url") or DEFAULT_BASE_URL)
    requested = _normalize_base(base_url or DEFAULT_BASE_URL)
    return key if shared_base == requested else ""


def scope() -> dict:
    value = load().get("scope")
    return value if isinstance(value, dict) else {}


def scope_for_profile(profile_key: str | None) -> dict:
    """按 ``平台:账号:类型:对象`` 匹配手机端保存的会话范围。"""
    pkey = str(profile_key or "").strip()
    shared = scope()
    kind = str(shared.get("kind") or "").strip().lower()
    peer = str(shared.get("peer") or "").strip()
    if not pkey or not kind or not peer:
        return {}
    parts = pkey.split(":", 3)
    platform = str(shared.get("platform") or "").strip()
    account = str(shared.get("account") or "").strip()
    if platform and account and parts == [platform, account, kind, peer]:
        return shared
    return {}
