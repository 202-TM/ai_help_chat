"""Zero-install WeChat 4.x key discovery.

Replaces the manual Moect step for users who never installed it. WeChat keeps
per-database SQLCipher-4 keys in the main ``Weixin.exe`` process memory as
page-key strings of the form ``x'<64 hex key><32 hex salt>'``. We scan for
that pattern, then *prove* each candidate with the SQLCipher HMAC check
against the real on-disk database before anything reaches ``MoectReader``.

Read-only: the process is opened with ``PROCESS_QUERY_INFORMATION | PROCESS_VM_READ``
only. Nothing is written to the WeChat process or its files.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import os
from pathlib import Path
import re
import subprocess
import time

from app.wechat_moect import _MAC_OFFSET, _PAGE_SIZE, compute_sqlcipher_page_mac, derive_sqlcipher_mac_key

_PBKDF2_ITERATIONS = 256_000
# 4.0.x keeps the raw key as an ASCII ``x'<key><salt>'`` string.
_KEY_ROW_RE = re.compile(rb"x'[0-9a-fA-F]{64}[0-9a-fA-F]{32}'")
# 4.1.x+ (incl. 4.2) stores the key XOR-masked; the only stable landmark is the
# WCDB config object name. We search for the name, then follow pointers to the blob.
_WCDB_CIPHER_NAME = b"com.Tencent.WCDB.Config.Cipher"

_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_VM_READ = 0x0010
_MEM_COMMIT = 0x1000
_PAGE_GUARD = 0x100
_PAGE_NOACCESS = 0x01
_MAX_REGION_BYTES = 64 * 1024 * 1024
_SCAN_CHUNK_BYTES = _PAGE_SIZE * 1024


class _MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", ctypes.c_ulong),
        ("RegionSize", ctypes.c_size_t),
        ("State", ctypes.c_ulong),
        ("Protect", ctypes.c_ulong),
        ("Type", ctypes.c_ulong),
    ]


class KeyDiscoveryResult:
    """Outcome of one discovery pass; ``keys`` is Moect-compatible ``keys.json`` content."""

    def __init__(self, *, keys: dict | None = None, db_storage: Path | None = None, reason: str = "", account: str = ""):
        self.keys = keys or {}
        self.db_storage = db_storage
        self.reason = reason
        self.account = account

    @property
    def ok(self) -> bool:
        return bool(self.keys and self.db_storage)


def _weixin_pids() -> list[int]:
    """PIDs of live ``Weixin.exe`` processes (WeChat 4.x main process name)."""
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10, creationflags=0x08000000,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    pids: list[int] = []
    for line in proc.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0].lower() == "weixin.exe":
            try:
                pids.append(int(parts[1]))
            except ValueError:
                continue
    return pids


def find_storage_root(account_hint: str = "") -> Path | None:
    """Locate ``<home>/xwechat_files/<account>`` holding ``db_storage``; newest wins unless hinted."""
    roots = [
        Path(os.environ.get("USERPROFILE", str(Path.home()))) / "xwechat_files",
        Path(os.environ.get("DOCUMENTS") or str(Path.home() / "Documents")) / "xwechat_files",
    ]
    candidates: list[tuple[int, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for acct in root.iterdir():
            storage = acct / "db_storage"
            if not acct.is_dir() or not storage.is_dir():
                continue
            if account_hint and acct.name != account_hint:
                continue
            try:
                candidates.append((int(storage.stat().st_mtime), acct))
            except OSError:
                continue
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def _verify_raw_key(raw_key: bytes, db_path: Path) -> bool:
    """Prove a 32-byte raw key by HMAC-checking pages 1-2 of ``db_path``."""
    try:
        size = db_path.stat().st_size
        if size < _PAGE_SIZE:
            return False
        with db_path.open("rb") as fh:
            head = fh.read(_PAGE_SIZE * 2)
    except OSError:
        return False
    salt = head[:16]
    mac_key = derive_sqlcipher_mac_key(raw_key, salt)
    for pgno in range(1, min(2, len(head) // _PAGE_SIZE) + 1):
        page = head[(pgno - 1) * _PAGE_SIZE : pgno * _PAGE_SIZE]
        expected = compute_sqlcipher_page_mac(page, pgno, mac_key)
        if not hmac.compare_digest(expected, page[_MAC_OFFSET:_PAGE_SIZE]):
            return False
    return True


def _scan_memory(pid: int, *, on_progress=None) -> list[bytes]:
    """Collect key candidates (``x'<key><salt>'`` rows or raw 32B blobs) from ``pid``."""
    if os.name != "nt":
        return []
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.VirtualQueryEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_MEMORY_BASIC_INFORMATION), ctypes.c_size_t]
    k32.ReadProcessMemory.restype = ctypes.c_int
    k32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    handle = k32.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, 0, pid)
    if not handle:
        return []
    found: list[bytes] = []
    found_native: list[bytes] = []
    buf = ctypes.create_string_buffer(_SCAN_CHUNK_BYTES)
    try:
        regions: list[tuple[int, int]] = []
        mbi = _MEMORY_BASIC_INFORMATION()
        addr = 0
        while addr < 0x7FFFFFFFFFFF:
            if not k32.VirtualQueryEx(handle, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
                break
            base, region = mbi.BaseAddress or 0, mbi.RegionSize
            if region == 0:
                break
            if mbi.State == _MEM_COMMIT and not (mbi.Protect & (_PAGE_GUARD | _PAGE_NOACCESS)):
                regions.append((base, min(region, _MAX_REGION_BYTES), base, mbi.Type, mbi.Protect))
            addr = base + region
        total = sum(r[1] for r in regions) or 1
        done = 0
        needle_hits: list[int] = []
        for base, size, _ab, _typ, _prot in regions:
            offset = 0
            while offset < size:
                chunk = min(_SCAN_CHUNK_BYTES, size - offset)
                got = ctypes.c_size_t(0)
                if k32.ReadProcessMemory(handle, ctypes.c_void_p(base + offset), buf, chunk, ctypes.byref(got)) and got.value:
                    data = buf.raw[: got.value]
                    found.extend(m.group(0) for m in _KEY_ROW_RE.finditer(data))
                    start = 0
                    while True:
                        idx = data.find(_WCDB_CIPHER_NAME, start)
                        if idx < 0:
                            break
                        needle_hits.append(base + offset + idx)
                        start = idx + 1
                offset += chunk
            done += size
            if on_progress:
                on_progress(done, total)
        # Pass 2: follow pointers from each hit of the config name to the key blob.
        for hit in needle_hits:
            found_native.extend(_follow_cipher_config(k32, handle, hit, regions))
    finally:
        k32.CloseHandle(handle)
    return found + [f for f in found_native if f not in found]


def _read(k32, handle, addr: int, size: int) -> bytes | None:
    if addr <= 0 or size <= 0 or size > 4096:
        return None
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    if not k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)) or got.value != size:
        return None
    return buf.raw


def _follow_cipher_config(k32, handle, name_addr: int, regions) -> list[bytes]:
    """Given an address of the static ``Config.Cipher`` name, locate the key blob.

    Layout (4.1+, reverse-engineered by the community, verified by HMAC):
    the config object holds a ``std::string``-like node whose ``+0x10`` points back to
    the name and ``+0x18 == 31`` (len). ``node+0x28`` -> config; ``config+0x88`` -> ``{data_ptr, data_len}``.
    We do a *bounded* pointer scan around the hit instead of assuming a fixed chain,
    so minor version drift still works as long as the blob is within reach.
    """
    del regions
    out: list[bytes] = []
    # Read the whole image around the name to find any 8-byte pointer equal to name_addr.
    for delta in (-0x2000, 0, 0x2000):
        chunk = _read(k32, handle, name_addr + delta, 0x4000)
        if not chunk:
            continue
        for off in range(0, len(chunk) - 8, 8):
            ptr = int.from_bytes(chunk[off : off + 8], "little")
            if ptr != name_addr:
                continue
            node = name_addr + delta + off - 0x10
            node_bytes = _read(k32, handle, node, 0xA0)
            if not node_bytes:
                continue
            for cfg_off in (0x28, 0x20, 0x30):
                cfg = int.from_bytes(node_bytes[cfg_off : cfg_off + 8], "little")
                if cfg <= 0 or cfg > 0x7FFFFFFFFFFF:
                    continue
                cfg_bytes = _read(k32, handle, cfg, 0x100)
                if not cfg_bytes:
                    continue
                for data_off in (0x88, 0x80, 0x90, 0x78):
                    data_ptr = int.from_bytes(cfg_bytes[data_off : data_off + 8], "little")
                    data_len = int.from_bytes(cfg_bytes[data_off + 8 : data_off + 16], "little")
                    if data_ptr <= 0 or data_ptr > 0x7FFFFFFFFFFF or not (1 <= data_len <= 256):
                        continue
                    blob = _read(k32, handle, data_ptr, 32)
                    if blob and len(blob) == 32 and blob not in out:
                        out.append(blob)
    return out


def discover_wechat_keys(*, account_hint: str = "", on_progress=None) -> KeyDiscoveryResult:
    """Full zero-install discovery: find Weixin.exe, scan memory, verify against on-disk DBs."""
    if os.name != "nt":
        return KeyDiscoveryResult(reason="仅支持 Windows。")
    pids = _weixin_pids()
    if not pids:
        return KeyDiscoveryResult(reason="未检测到微信 4.x 主进程（Weixin.exe），请先登录微信。")
    account_dir = find_storage_root(account_hint)
    if account_dir is None:
        return KeyDiscoveryResult(reason="未找到微信数据库目录（xwechat_files/<账号>/db_storage）。")
    db_storage = account_dir / "db_storage"

    candidates: dict[bytes, str] = {}  # raw 32B key -> source label
    for pid in pids:
        for cand in _scan_memory(pid, on_progress=on_progress):
            if cand.startswith(b"x'"):
                candidates[bytes.fromhex(cand[2:66].decode("ascii"))] = "x'..' row"
            else:
                candidates[cand] = "native blob"
    if not candidates:
        return KeyDiscoveryResult(reason="未在微信进程中找到密钥，微信版本可能不受支持。")

    verified: dict[str, dict] = {}
    db_files = sorted(p for p in db_storage.rglob("*.db") if p.is_file())
    for db in db_files:
        try:
            salt = db.read_bytes()[:16]
        except OSError:
            continue
        for raw_key in candidates:
            if _verify_raw_key(raw_key, db):
                verified[str(db.relative_to(db_storage))] = {"enc_key": raw_key.hex(), "salt": salt.hex()}
                break
    if not verified:
        return KeyDiscoveryResult(
            db_storage=db_storage, account=account_dir.name,
            reason=f"找到 {len(candidates)} 个候选密钥但均未通过校验，微信版本可能不受支持。",
        )
    return KeyDiscoveryResult(
        keys={"_db_storage": str(db_storage), **verified},
        db_storage=db_storage, account=account_dir.name,
    )
