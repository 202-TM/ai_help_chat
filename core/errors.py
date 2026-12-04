# -*- coding: utf-8 -*-
"""模型调用与响应解析的统一异常。"""
from __future__ import annotations

import os
from typing import NoReturn

try:
    from .providers import ENV_VARS
except ImportError:
    from providers import ENV_VARS


class ModelError(Exception):
    """A user-facing model call or parsing failure."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def redact_secrets(text: str, *, extra=()) -> str:
    """Strip every live key from any string before display or logging."""
    if not isinstance(text, str):
        text = str(text)
    for env in ENV_VARS:
        key = os.environ.get(env) or ""
        if key:
            text = text.replace(key, "[REDACTED]")
    for key in extra:
        if key:
            text = text.replace(key, "[REDACTED]")
    return text


def _status_of(exc: Exception) -> int | None:
    for name in ("status_code", "code", "status"):
        value = getattr(exc, name, None)
        if isinstance(value, int):
            return value
    return None


def _fail(exc: Exception, what: str, *, api_key: str | None = None) -> NoReturn:
    """Convert SDK exceptions into a safe, user-facing ModelError."""
    if isinstance(exc, ModelError):
        raise exc
    status = _status_of(exc)
    hint = {
        401: "密钥被拒",
        403: "没有权限",
        404: "模型或地址不对",
        422: "请求被拒",
        429: "被限流",
        529: "服务过载",
    }.get(status, "")
    detail = redact_secrets(str(exc), extra=(api_key,)).strip()[:300]
    head = f"{what} HTTP {status}" if status else f"{what}失败"
    raise ModelError(f"{head}: {hint or detail or type(exc).__name__}", status) from None


def _api_key(env: str) -> str:
    key = (os.environ.get(env) or "").strip()
    if not key:
        raise ModelError(
            f"{env} is not set. Export it in the environment; do not put the key in a file."
        )
    return key
