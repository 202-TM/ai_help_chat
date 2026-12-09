# -*- coding: utf-8 -*-
"""GitHub Release 更新检查与 SHA-256 校验安装器下载。

默认查询官方仓库的 ``/releases/latest`` 接口（仅在设置开启「启动时检查更新」或用户手动点击检查时触发）；
也可通过环境变量 ``AI_HELP_CHAT_UPDATE_API`` 覆盖地址，设为 ``off`` / ``none`` 时强制离线跳过。
离线/限流/异常时检查函数返回 None，不阻塞主流程。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import urllib.parse
import urllib.request

UPDATE_ENV = "AI_HELP_CHAT_UPDATE_API"
DEFAULT_UPDATE_API = "https://api.github.com/repos/202-TM/ai_help_chat/releases/latest"
ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
})
MAX_INSTALLER_BYTES = 350 * 1024 * 1024


def _api_url(override: str | None = None) -> str:
    if override is not None:
        return override.strip()
    env = os.environ.get(UPDATE_ENV)
    if env is None:
        return DEFAULT_UPDATE_API
    val = env.strip()
    if val.lower() in ("", "0", "off", "none", "false"):
        return ""
    return val


def is_trusted_download_url(url: str, *, allow_host: str | None = None) -> bool:
    """Only allow HTTPS downloads from official GitHub release hosts (or explicit test host)."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except Exception:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if allow_host and host == allow_host.lower():
        return True
    return host in ALLOWED_DOWNLOAD_HOSTS


def parse_version(v: str) -> tuple[int, ...] | None:
    """"1.2.3" → (1, 2, 3)。哪一段不是纯数字（比如 "0.0.0-dev" 的 "0-dev"）就判不出来，返回 None——
    current 和 latest 标签统一走这条：不是正经版本号就别比了。"""
    s = (v or "").strip()
    if s.startswith("v"):
        s = s[1:]
    segs = s.split(".")
    if not segs or any(not seg.isdigit() for seg in segs):
        return None
    return tuple(int(seg) for seg in segs)


def parse_sha256_sums(text: str, filename: str) -> str | None:
    """Extract expected lowercase 64-hex SHA-256 for *filename* from SHA256SUMS.txt."""
    target = os.path.basename(filename or "").strip()
    if not target:
        return None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].strip().lower(), parts[1].strip().lstrip("*")
        if os.path.basename(name) == target and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
            return digest
    return None


def check_release(current: str, timeout: float = 8, *, api_url: str | None = None) -> dict | None:
    """查询最新正式 Release。latest > current 时返回结构化更新信息，否则返回 None。"""
    cur = parse_version(current)
    if cur is None:
        return None
    api = _api_url(api_url)
    if not api:
        return None
    try:
        req = urllib.request.Request(api, headers={
            "User-Agent": f"ai_help_chat/{current}",
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        if not isinstance(data, dict):
            return None
        tag = str(data.get("tag_name") or "").strip()
        ver = tag[1:] if tag.startswith("v") else tag
        url = str(data.get("html_url") or "").strip()
        latest = parse_version(ver)
        if latest is None or not url or latest <= cur:
            return None

        api_host = urllib.parse.urlparse(api).hostname
        setup_url = ""
        setup_name = ""
        sha256_url = ""
        for asset in data.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip()
            dl = str(asset.get("browser_download_url") or "").strip()
            if not name or not is_trusted_download_url(dl, allow_host=api_host):
                continue
            low = name.lower()
            if low.endswith("-setup.exe") and not setup_url:
                setup_url = dl
                setup_name = os.path.basename(name)
            elif low == "sha256sums.txt" and not sha256_url:
                sha256_url = dl

        return {
            "version": ver,
            "url": url,
            "setup_url": setup_url,
            "setup_name": setup_name,
            "sha256_url": sha256_url,
            "notes": str(data.get("body") or "").strip()[:400],
        }
    except Exception:
        return None


def check_latest(current: str, timeout: float = 6) -> tuple[str, str] | None:
    """兼容旧接口：latest 比 current 严格新才返回 (最新版本号, Release 页链接)；否则/任何异常都是 None。"""
    info = check_release(current, timeout=timeout)
    if not info:
        return None
    return info["version"], info["url"]


def download_verified_installer(info: dict, dest_dir: str | None = None, timeout: float = 60,
                                *, allow_host: str | None = None) -> str:
    """下载 Windows 安装器并在存在 SHA256SUMS.txt 时强制校验 SHA-256。"""
    setup_url = str((info or {}).get("setup_url") or "").strip()
    setup_name = os.path.basename(str((info or {}).get("setup_name") or "")).strip()
    sha256_url = str((info or {}).get("sha256_url") or "").strip()
    if not setup_url or not setup_name.lower().endswith(".exe"):
        raise RuntimeError("该版本未提供可直接下载的 Windows 安装程序，请前往 Release 页下载")
    if not is_trusted_download_url(setup_url, allow_host=allow_host):
        raise RuntimeError("安装包下载地址不在受信任的 GitHub 域名白名单内，已拒绝下载")

    expected_sha = None
    if sha256_url:
        if not is_trusted_download_url(sha256_url, allow_host=allow_host):
            raise RuntimeError("校验文件地址不受信任，已拒绝下载")
        req = urllib.request.Request(sha256_url, headers={"User-Agent": "ai_help_chat/updater"})
        with urllib.request.urlopen(req, timeout=min(timeout, 15)) as resp:
            sums_text = resp.read(65536).decode("utf-8", errors="replace")
        expected_sha = parse_sha256_sums(sums_text, setup_name)
        if not expected_sha:
            raise RuntimeError("SHA256SUMS.txt 中未找到对应安装包的校验和，已取消安装")

    target_dir = dest_dir or os.path.join(tempfile.gettempdir(), "ai_help_chat_updates")
    os.makedirs(target_dir, exist_ok=True)
    target_path = os.path.join(target_dir, setup_name)
    tmp_path = target_path + ".part"

    hasher = hashlib.sha256()
    total = 0
    try:
        req = urllib.request.Request(setup_url, headers={"User-Agent": "ai_help_chat/updater"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_INSTALLER_BYTES:
                    raise RuntimeError("安装包体积超过安全上限，已取消下载")
                hasher.update(chunk)
                out.write(chunk)
        if total == 0:
            raise RuntimeError("下载的安装包为空，请重试")
        if expected_sha and hasher.hexdigest().lower() != expected_sha:
            raise RuntimeError("安装包 SHA-256 校验失败，已删除临时文件")
        os.replace(tmp_path, target_path)
        return target_path
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
