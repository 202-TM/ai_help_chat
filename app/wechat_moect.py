# -*- coding: utf-8 -*-
"""Read WeChat 4.x conversations and messages via local Moect keys & snapshots.

Supports both:
1. Live incremental decryption of WeChat 4.x SQLCipher4 `.db` + `.db-wal` files using
   keys cached by Moect (`%LOCALAPPDATA%/Moect/archives/*/keys.json`), without locking WeChat.
2. Offline fallback to Moect's decrypted `snapshot_*` SQLite files.
"""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import threading
import xml.etree.ElementTree as ET

_PAGE_SIZE = 4096
_RESERVE = 80
_MAC_SIZE = 64
_IV_OFFSET = _PAGE_SIZE - _RESERVE          # 4016
_MAC_OFFSET = _PAGE_SIZE - _MAC_SIZE        # 4032
_SQLITE_MAGIC = b"SQLite format 3\x00"
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_MEM_TIER_MAX_BYTES = 32 * 1024 * 1024
_MAX_LIVE_WAL_BYTES = 64 * 1024 * 1024
_MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024
_STREAM_CHUNK_PAGES = 1024  # 4 MiB per streaming chunk (1024 * 4096)

_SKIP_PREFIXES = (
    "gh_", "brandsession", "brandservice", "@placeholder", "weixin",
    "notifymessage", "fmessage", "floatbottle", "medianote", "qqmail",
    "qmessage", "tmessage", "newsapp", "feedsapp", "mphelper", "lbsapp",
    "voipapp", "voiceinputapp", "linkedinplugin", "cardpackage",
    "MassSendApp", "ReaderApp", "blogapp", "sport_", "service_",
    "wxid_logged_msg_",
)
_XML_TAG_RE = re.compile(r"<[^>]+>")
_XML_DECL_RE = re.compile(r"<\?xml[^?>]*\?>", re.IGNORECASE)
_XML_BAD_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_WXID_PREFIX_RE = re.compile(r"^[A-Za-z0-9_@.\-]{3,64}$")
_DECOMPRESS_ERR = "[压缩消息解析失败]"
_ZSTD_MISSING_ERR = "[压缩消息解析失败: 当前 Python 缺少 zstandard 库，请使用项目 .venv 解释器]"


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259  # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wal_checksum(buf: bytes | memoryview, endian: str, s0: int = 0, s1: int = 0) -> tuple[int, int]:
    words = struct.unpack(f"{endian}{len(buf) // 4}I", buf)
    for i in range(0, len(words), 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def derive_sqlcipher_mac_key(raw_key: bytes, salt: bytes) -> bytes:
    """Derive SQLCipher 4 HMAC-SHA512 key from 32B raw AES key and 16B DB header salt."""
    if len(salt) != 16:
        raise ValueError("SQLCipher salt must be 16 bytes")
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", raw_key, mac_salt, 2, dklen=32)


_ZERO_PAGE = b"\x00" * _PAGE_SIZE


def compute_sqlcipher_page_mac(page_without_mac: bytes | memoryview, pgno: int, mac_key: bytes) -> bytes:
    """Compute 64B HMAC-SHA512 over ciphertext + 16B IV + little-endian 1-based page number."""
    start = 16 if pgno == 1 else 0
    h = hmac.new(mac_key, page_without_mac[start:_MAC_OFFSET], hashlib.sha512)
    h.update(struct.pack("<I", pgno))
    return h.digest()


def decrypt_sqlcipher_page(
    page: bytes | memoryview,
    pgno: int,
    raw_key: bytes,
    aes_algo=None,
    *,
    mac_key: bytes | None = None,
) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    if len(page) != _PAGE_SIZE:
        raise ValueError(f"Incomplete SQLCipher page {pgno}: {len(page)} bytes")
    if pgno > 1 and page == _ZERO_PAGE:
        # Uninitialized preallocated tail pages in large WCDB/SQLCipher shards (e.g. >1GB message_*.db)
        return _ZERO_PAGE
    if mac_key is not None:
        expected_mac = compute_sqlcipher_page_mac(page, pgno, mac_key)
        if not hmac.compare_digest(expected_mac, page[_MAC_OFFSET:_PAGE_SIZE]):
            raise ValueError(f"SQLCipher HMAC verification failed on page {pgno}")
    algo = aes_algo if aes_algo is not None else algorithms.AES(raw_key)
    iv = bytes(page[_IV_OFFSET : _IV_OFFSET + 16])
    if pgno == 1:
        ct = page[16:_IV_OFFSET]
        dec = bytearray(Cipher(algo, modes.CBC(iv)).decryptor().update(ct))
        out = bytearray(_SQLITE_MAGIC) + dec + bytearray(_RESERVE)
        # Switch WAL header bytes (18, 19) to rollback (1, 1) so read-only SQLite opens cleanly without -wal/-shm
        out[18] = 1
        out[19] = 1
        return bytes(out)
    ct = page[:_IV_OFFSET]
    dec = Cipher(algo, modes.CBC(iv)).decryptor().update(ct)
    return dec + b"\x00" * _RESERVE


def _parse_wal_header(wal_head: bytes) -> tuple[str, int, int, int, int, int] | None:
    """Validate 32B SQLite WAL header and return (endian, ckpt_seq, ws1, ws2, s0, s1)."""
    if len(wal_head) < 32:
        return None
    magic, _fmt, pgsz, ckseq, ws1, ws2, hck1, hck2 = struct.unpack(">IIIIIIII", wal_head[:32])
    if magic not in (0x377F0682, 0x377F0683) or pgsz != _PAGE_SIZE:
        return None
    endian = "<" if magic == 0x377F0682 else ">"
    s0, s1 = _wal_checksum(wal_head[:24], endian, 0, 0)
    if (s0, s1) != (hck1, hck2):
        return None
    return endian, ckseq, ws1, ws2, s0, s1


def parse_wal_incremental(
    wal_bytes: bytes,
    prev_state: tuple | None = None,
) -> tuple[tuple | None, dict[int, bytes], int | None, bool]:
    """Incrementally parse committed SQLite WAL frames with prefix digest anchor.

    `prev_state` is `(ckseq, ws1, ws2, committed_offset, s0, s1, final_pages, prefix_digest)`.
    Returns `(new_state, delta_committed_pages, final_pages, was_reset)`.
    """
    hdr = _parse_wal_header(wal_bytes[:32])
    if hdr is None:
        return None, {}, None, bool(prev_state is not None)
    endian, ckseq, ws1, ws2, hs0, hs1 = hdr
    frame_size = 24 + _PAGE_SIZE
    mv = memoryview(wal_bytes)
    limit = len(wal_bytes)

    can_resume = False
    if (
        prev_state is not None
        and len(prev_state) >= 8
        and prev_state[:3] == (ckseq, ws1, ws2)
        and 32 <= prev_state[3] <= limit
    ):
        prev_off = prev_state[3]
        if hashlib.blake2b(mv[:prev_off], digest_size=16).digest() == prev_state[7]:
            can_resume = True

    if can_resume:
        off, s0, s1, final_pages = prev_state[3], prev_state[4], prev_state[5], prev_state[6]
        was_reset = False
    else:
        off, s0, s1, final_pages = 32, hs0, hs1, None
        was_reset = prev_state is not None

    committed: dict[int, bytes] = {}
    staged: dict[int, bytes] = {}
    committed_off, committed_s0, committed_s1 = off, s0, s1

    while off + frame_size <= limit:
        pgno, dbsz, fs1, fs2, fck1, fck2 = struct.unpack(">IIIIII", mv[off : off + 24])
        if (fs1, fs2) != (ws1, ws2) or pgno == 0 or pgno > 4_000_000:
            break
        s0, s1 = _wal_checksum(mv[off : off + 8], endian, s0, s1)
        page_mv = mv[off + 24 : off + frame_size]
        s0, s1 = _wal_checksum(page_mv, endian, s0, s1)
        if (s0, s1) != (fck1, fck2):
            break
        staged[pgno] = bytes(page_mv)
        off += frame_size
        if dbsz > 0:
            committed.update(staged)
            staged.clear()
            final_pages = dbsz
            committed_off, committed_s0, committed_s1 = off, s0, s1

    prefix_digest = hashlib.blake2b(mv[:committed_off], digest_size=16).digest()
    new_state = (ckseq, ws1, ws2, committed_off, committed_s0, committed_s1, final_pages, prefix_digest)
    return new_state, committed, final_pages, was_reset


def extract_committed_wal_pages(wal_bytes: bytes) -> tuple[dict[int, bytes], int | None]:
    """Parse valid committed SQLite WAL frames, stopping at first salt or checksum mismatch."""
    if len(wal_bytes) < 32 + 24 + _PAGE_SIZE:
        return {}, None
    _state, committed, final_pages, _reset = parse_wal_incremental(wal_bytes, None)
    return committed, final_pages


def _clean_xml_notice(raw: str) -> str:
    txt = _XML_TAG_RE.sub("", raw or "").strip()
    return " ".join(txt.split())[:120]


def _safe_parse_xml(xml_text: str) -> ET.Element | None:
    if not xml_text or len(xml_text) > _MAX_DECOMPRESSED_BYTES or "<!ENTITY" in xml_text.upper():
        return None
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        cleaned = _XML_BAD_CTRL_RE.sub("", _XML_DECL_RE.sub("", xml_text)).strip()
        if not cleaned:
            return None
        try:
            return ET.fromstring(cleaned)
        except ET.ParseError:
            return None


def _extract_record_items(record_xml: str, depth: int = 0) -> list[str]:
    if not record_xml or depth > 2:
        return []
    rec_root = _safe_parse_xml(record_xml.strip())
    if rec_root is None:
        return []
    datalist = rec_root.find("datalist")
    items = datalist.findall("dataitem") if datalist is not None else rec_root.findall(".//dataitem")
    lines: list[str] = []
    total_chars = 0
    for item in items[:20]:
        src = " ".join(((item.findtext("sourcename") or "").strip()).split())
        nested_rec = (item.findtext("recorditem") or "").strip()
        if nested_rec and depth < 2:
            sub_lines = _extract_record_items(nested_rec, depth + 1)
            if sub_lines:
                joined = " / ".join(sub_lines[:6])
                entry = f"{src}: [{joined}]" if src else f"[{joined}]"
                lines.append(entry)
                total_chars += len(entry)
                if total_chars >= 900:
                    break
                continue
        desc = " ".join(((item.findtext("datadesc") or item.findtext("datatitle") or "").strip()).split())
        dtype = (item.findtext("datatype") or "").strip()
        if not desc:
            desc = {"2": "[图片]", "3": "[语音]", "4": "[视频]", "8": "[文件]"}.get(dtype, "")
        if desc:
            entry = f"{src}: {desc[:140]}" if src else desc[:140]
            lines.append(entry)
            total_chars += len(entry)
            if total_chars >= 900:
                break
    return lines


def _summarize_refer_content(ref_type: str, ref_content: str) -> str:
    ref_content = (ref_content or "").strip()
    if ref_type == "1":
        return " ".join(ref_content.split())[:42]
    if ref_type == "3":
        return "[图片]"
    if ref_type == "34":
        return "[语音]"
    if ref_type == "43":
        return "[视频]"
    if ref_type == "47":
        return "[表情包]"
    if ref_type == "49" or ref_content.startswith("<"):
        xml_text = ref_content.split(":\n", 1)[1] if ":\n<" in ref_content[:80] else ref_content
        root = _safe_parse_xml(xml_text.strip())
        if root is not None:
            title = (root.findtext(".//appmsg/title") or root.findtext(".//title") or "").strip()
            if title:
                return " ".join(title.split())[:42]
        return "[卡片/引用]"
    return " ".join(ref_content.split())[:36] or "[消息]"


def parse_wechat_content(
    local_type: int,
    raw_text: str,
    is_group: bool,
    contacts: dict[str, str] | None = None,
    *,
    return_names: bool = False,
):
    """Return `(inline_sender_wxid, formatted_text)` (or 3-tuple with `extra_names` if `return_names=True`)."""
    base_type = local_type & 0xFFFFFFFF
    sub_type = local_type >> 32
    sender_wxid = None
    body = raw_text or ""
    extra_names: list[str] = []

    def _ret(wxid: str | None, txt: str):
        return (wxid, txt, extra_names) if return_names else (wxid, txt)

    if is_group and ":\n" in body[:96] and not body.lstrip().startswith("<"):
        prefix, rest = body.split(":\n", 1)
        cand = prefix.strip()
        if cand and _WXID_PREFIX_RE.fullmatch(cand):
            sender_wxid, body = cand, rest

    if body.startswith(_DECOMPRESS_ERR[:-1]):
        return _ret(sender_wxid, body)

    if base_type == 1:
        return _ret(sender_wxid, body.strip())
    if base_type == 3:
        return _ret(sender_wxid, "[图片]")
    if base_type == 34:
        return _ret(sender_wxid, "[语音]")
    if base_type == 43:
        return _ret(sender_wxid, "[视频]")
    if base_type == 47:
        return _ret(sender_wxid, "[表情包]")
    if base_type in (10000, 10002):
        if "撤回了一条消息" in body:
            return _ret(sender_wxid, "[已撤回]")
        cleaned = _clean_xml_notice(body)
        return _ret(sender_wxid, f"[系统消息: {cleaned}]" if cleaned else "[系统消息]")
    if base_type == 49:
        xml_body = body.split(":\n", 1)[1] if (":\n<" in body[:96]) else body
        root = _safe_parse_xml(xml_body.strip())
        if root is not None:
            appmsg = root.find("appmsg")
            title = (appmsg.findtext("title") if appmsg is not None else "") or ""
            title = title.strip()
            eff_sub = sub_type
            if not eff_sub and appmsg is not None:
                try:
                    eff_sub = int((appmsg.findtext("type") or "0").strip())
                except ValueError:
                    eff_sub = 0
            if eff_sub == 57 and appmsg is not None:
                ref = appmsg.find("refermsg")
                if ref is not None:
                    raw_disp = (ref.findtext("displayname") or "").strip()
                    raw_usr = (ref.findtext("chatusr") or "").strip()
                    resolved_ref = (
                        (contacts.get(raw_usr) if contacts and raw_usr else None)
                        or raw_disp
                        or raw_usr
                        or "对方"
                    )
                    for nm in (resolved_ref, raw_disp, raw_usr):
                        if nm and nm != "对方" and nm not in extra_names:
                            extra_names.append(nm)
                    ref_type = (ref.findtext("type") or "1").strip()
                    ref_snippet = _summarize_refer_content(ref_type, ref.findtext("content") or "")
                    return _ret(sender_wxid, f"[回复 {resolved_ref}「{ref_snippet}」] {title}".strip())
            if eff_sub == 19:
                hdr = f"[合并转发: {title}]" if title else "[合并转发]"
                rec_lines = _extract_record_items((appmsg.findtext("recorditem") or "") if appmsg is not None else "")
                if not rec_lines and appmsg is not None:
                    raw_des = (appmsg.findtext("des") or "").strip()
                    rec_lines = [" ".join(ln.split()) for ln in raw_des.splitlines() if ln.strip()][:10]
                return _ret(sender_wxid, f"{hdr} {' | '.join(rec_lines)}" if rec_lines else hdr)
            if eff_sub == 6:
                return _ret(sender_wxid, f"[文件: {title}]" if title else "[文件]")
            if eff_sub == 51 and appmsg is not None:
                finder = appmsg.find("finderFeed")
                if finder is not None:
                    fnick = " ".join(((finder.findtext("nickname") or "").strip()).split())
                    fdesc = " ".join(((finder.findtext("desc") or "").strip()).split())
                    if fnick or fdesc:
                        label = f"@{fnick}: {fdesc[:120]}" if (fnick and fdesc) else (fdesc[:120] or f"@{fnick}")
                        return _ret(sender_wxid, f"[视频号: {label}]")
            des = " ".join(((appmsg.findtext("des") or "") if appmsg is not None else "").split())
            src_disp = " ".join(((appmsg.findtext("sourcedisplayname") or "") if appmsg is not None else "").split())
            unsupported_placeholder = "当前版本不支持展示该内容"
            clean_title = "" if unsupported_placeholder in title else title
            if clean_title:
                if eff_sub in (4, 5, 33, 36, 51):
                    tag = f"分享·{src_disp}" if src_disp else "分享"
                    tail = f" — {des[:90]}" if (des and des != clean_title and unsupported_placeholder not in des) else ""
                    return _ret(sender_wxid, f"[{tag}: {clean_title}{tail}]")
                return _ret(sender_wxid, clean_title)
            if des and unsupported_placeholder not in des:
                return _ret(sender_wxid, f"[卡片: {des[:120]}]")
            if title:
                return _ret(sender_wxid, f"[分享: {title}]" if eff_sub in (4, 5, 33, 36, 51) else title)
        return _ret(sender_wxid, "[卡片消息]")
    return _ret(sender_wxid, body.strip() or "[消息]")


class MoectReader:
    """Thread-safe local WeChat 4.x reader backed by Moect's key cache & snapshots."""

    def __init__(self, moect_data_root: Path | None = None, *, account_hint: str = ""):
        env_root = os.environ.get("AI_HELP_CHAT_MOECT_ROOT")
        default_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Moect"
        self.root = Path(moect_data_root) if moect_data_root is not None else (Path(env_root) if env_root else default_root)
        self._account_hint = str(account_hint or os.environ.get("AI_HELP_CHAT_WECHAT_ACCOUNT", "")).strip()
        self._lock = threading.RLock()
        self.archive_dir: Path | None = None
        self.snapshot_dir: Path | None = None
        self.cache_dir: Path | None = None
        self.keys: dict = {}
        self.db_storage: Path | None = None
        self.account_prefix: str = ""
        self._mac_keys: dict[tuple[bytes, str], bytes] = {}
        self._mem_dbs: dict[str, dict] = {}
        self._disk_dbs: dict[str, dict] = {}
        self._shard_meta: dict[str, tuple] = {}  # rel_key -> (stamp, tables_set, id_map, owner_ids)
        self._snap_table_hints: dict[str, set[str]] = {}
        self._table_to_shards: dict[str, set[str]] = {}
        self._contacts: dict[str, str] = {}
        self._contact_meta: dict[str, dict[str, str]] = {}
        self._contacts_stamp: tuple | None = None
        self._sessions_cache: tuple[tuple, list[dict]] | None = None
        self._snapshot_peers: list[str] | None = None
        self._zstd = None
        self._discover()
        atexit.register(self.close)

    def _get_mac_key(self, raw_key: bytes, expected_salt: str) -> bytes | None:
        if len(expected_salt) != 32:
            return None
        cache_key = (raw_key, expected_salt)
        cached = self._mac_keys.get(cache_key)
        if cached is not None:
            return cached
        try:
            salt_bytes = bytes.fromhex(expected_salt)
        except ValueError:
            return None
        mk = derive_sqlcipher_mac_key(raw_key, salt_bytes)
        self._mac_keys[cache_key] = mk
        return mk

    def _sweep_stale_cache_dirs(self, cache_parent: Path):
        try:
            if not cache_parent.is_dir():
                return
            for child in cache_parent.iterdir():
                if not child.is_dir():
                    continue
                if "_pid" in child.name:
                    tail = child.name.rsplit("_pid", 1)[-1]
                    if tail.isdigit() and not _pid_exists(int(tail)):
                        shutil.rmtree(child, ignore_errors=True)
                elif self.archive_dir and child.name == self.archive_dir.name:
                    # Clean legacy un-suffixed plaintext cache dir from older builds
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass

    def _discover(self):
        archives = self.root / "archives"
        try:
            if not archives.is_dir():
                return
            candidates = []
            for p in archives.glob("*/keys.json"):
                try:
                    if self._account_hint and p.parent.name != self._account_hint:
                        continue
                    candidates.append((p.stat().st_mtime_ns, p))
                except OSError:
                    continue
            if not candidates:
                return
            candidates.sort(key=lambda item: item[0], reverse=True)
            key_file = candidates[0][1]
            data = json.loads(key_file.read_text("utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self.archive_dir = key_file.parent
        self.keys = data
        storage_str = str(data.get("_db_storage") or "")
        if storage_str:
            storage_path = Path(storage_str)
            self.account_prefix = storage_path.parent.name
            try:
                if storage_path.is_dir():
                    self.db_storage = storage_path
            except OSError:
                pass
        if not self.account_prefix:
            self.account_prefix = self.archive_dir.name
        try:
            snaps = []
            for p in self.archive_dir.glob("snapshot_*"):
                try:
                    if p.is_dir():
                        snaps.append((p.stat().st_mtime_ns, p))
                except OSError:
                    continue
            snaps.sort(key=lambda item: item[0], reverse=True)
            if snaps:
                self.snapshot_dir = snaps[0][1]
        except OSError:
            pass
        cache_parent = self.root / "live-cache"
        self._sweep_stale_cache_dirs(cache_parent)
        self.cache_dir = cache_parent / f"{self.archive_dir.name}_pid{os.getpid()}"
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def close(self):
        """Clean up all transient in-memory and on-disk decrypted shards on shutdown."""
        with self._lock:
            self._mem_dbs.clear()
            self._disk_dbs.clear()
            if not self.cache_dir:
                return
            try:
                if self.cache_dir.is_dir():
                    shutil.rmtree(self.cache_dir, ignore_errors=True)
            except OSError:
                pass

    @property
    def configured(self) -> bool:
        return bool(self.archive_dir and (self.db_storage or self.snapshot_dir))

    def _decompress(self, ct_flag: int, raw: bytes | str | None) -> str:
        if raw is None:
            return ""
        if isinstance(raw, str):
            return raw
        if ct_flag == 4 or raw.startswith(_ZSTD_MAGIC):
            try:
                if self._zstd is None:
                    try:
                        import zstandard
                    except ImportError:
                        return _ZSTD_MISSING_ERR
                    self._zstd = zstandard.ZstdDecompressor(max_window_size=8 * 1024 * 1024)
                with self._zstd.stream_reader(io.BytesIO(raw)) as reader:
                    out = reader.read(_MAX_DECOMPRESSED_BYTES + 1)
                if len(out) > _MAX_DECOMPRESSED_BYTES:
                    return _DECOMPRESS_ERR
                raw = out
            except Exception:
                return _DECOMPRESS_ERR
        return raw.decode("utf-8", "replace")

    @staticmethod
    def _read_wal_header_fast(wal_file: Path) -> tuple[int, int, int] | None:
        try:
            if not wal_file.is_file():
                return (0, 0, 0)
            with wal_file.open("rb") as fh:
                head = fh.read(32)
            parsed = _parse_wal_header(head)
            return (parsed[1], parsed[2], parsed[3]) if parsed else (0, 0, 0)
        except OSError:
            return None

    def _prepare_mem_db(self, rel_backslash: str, enc_file: Path, wal_file: Path, raw_key: bytes, expected_salt: str) -> tuple[bytes, tuple] | None:
        """Tier 1 (<=32MB, e.g. session.db & contact.db): pure in-memory authenticated incremental decryption."""
        from cryptography.hazmat.primitives.ciphers import algorithms

        mac_key = self._get_mac_key(raw_key, expected_salt)
        entry = self._mem_dbs.get(rel_backslash)
        for _attempt in range(3):
            try:
                st1 = enc_file.stat()
                wh1 = self._read_wal_header_fast(wal_file)
                wst1 = wal_file.stat() if wal_file.is_file() else None
                need_base = (
                    entry is None
                    or entry["enc_sig"] != (st1.st_size, st1.st_mtime_ns)
                    or (entry.get("wal_hdr") not in (None, (0, 0, 0), wh1))
                )
                enc_bytes = enc_file.read_bytes() if need_base else None
                if wst1 and 32 < wst1.st_size <= _MAX_LIVE_WAL_BYTES:
                    wal_bytes = wal_file.read_bytes()
                else:
                    wal_bytes = b""
                st2 = enc_file.stat()
                wh2 = self._read_wal_header_fast(wal_file)
            except OSError:
                return (bytes(entry["work_buf"]), entry["stamp"]) if entry and entry.get("stamp") else None

            if (st1.st_size, st1.st_mtime_ns) == (st2.st_size, st2.st_mtime_ns) and wh1 == wh2:
                break
        else:
            return (bytes(entry["work_buf"]), entry["stamp"]) if entry and entry.get("stamp") else None

        aes_algo = algorithms.AES(raw_key)
        try:
            if need_base:
                if (
                    not enc_bytes
                    or len(enc_bytes) < _PAGE_SIZE
                    or len(enc_bytes) % _PAGE_SIZE != 0
                    or enc_bytes[:16].hex() != expected_salt
                ):
                    return (bytes(entry["work_buf"]), entry["stamp"]) if entry and entry.get("stamp") else None
                base_pages = len(enc_bytes) // _PAGE_SIZE
                base_buf = bytearray(base_pages * _PAGE_SIZE)
                for pgno in range(1, base_pages + 1):
                    off = (pgno - 1) * _PAGE_SIZE
                    base_buf[off : off + _PAGE_SIZE] = decrypt_sqlcipher_page(
                        enc_bytes[off : off + _PAGE_SIZE], pgno, raw_key, aes_algo, mac_key=mac_key
                    )
                entry = {
                    "enc_sig": (st2.st_size, st2.st_mtime_ns),
                    "wal_hdr": wh2,
                    "base_buf": base_buf,
                    "work_buf": bytearray(base_buf),
                    "wal_state": None,
                    "wal_sig": None,
                    "stamp": None,
                }

            wal_digest = hashlib.blake2b(wal_bytes, digest_size=16).digest() if wal_bytes else b""
            wal_sig = (len(wal_bytes), wal_digest, wh2)
            if not need_base and entry["wal_sig"] == wal_sig and entry["stamp"] is not None:
                return bytes(entry["work_buf"]), entry["stamp"]

            next_work = bytearray(entry["work_buf"])
            next_state = entry["wal_state"]
            if not wal_bytes:
                if next_state is not None:
                    next_work = bytearray(entry["base_buf"])
                    next_state = None
            else:
                new_state, delta_pages, final_pages, was_reset = parse_wal_incremental(wal_bytes, next_state)
                if was_reset or new_state is None:
                    next_work = bytearray(entry["base_buf"])
                    if new_state is not None:
                        new_state, delta_pages, final_pages, _ = parse_wal_incremental(wal_bytes, None)
                for pgno, enc_page in delta_pages.items():
                    dec_page = decrypt_sqlcipher_page(enc_page, pgno, raw_key, aes_algo, mac_key=mac_key)
                    target_end = pgno * _PAGE_SIZE
                    if target_end > len(next_work):
                        next_work.extend(b"\x00" * (target_end - len(next_work)))
                    next_work[target_end - _PAGE_SIZE : target_end] = dec_page
                if final_pages is not None:
                    desired_len = final_pages * _PAGE_SIZE
                    if desired_len < len(next_work):
                        del next_work[desired_len:]
                    elif desired_len > len(next_work):
                        next_work.extend(b"\x00" * (desired_len - len(next_work)))
                next_state = new_state

            entry["work_buf"] = next_work
            entry["wal_state"] = next_state
            entry["wal_hdr"] = wh2
            entry["wal_sig"] = wal_sig
            entry["stamp"] = (rel_backslash, entry["enc_sig"], wal_sig)
            self._mem_dbs[rel_backslash] = entry
            return bytes(entry["work_buf"]), entry["stamp"]
        except ValueError:
            prev = self._mem_dbs.get(rel_backslash)
            return (bytes(prev["work_buf"]), prev["stamp"]) if prev and prev.get("stamp") else None

    def _prepare_disk_db(self, rel_backslash: str, rel_posix: str, enc_file: Path, wal_file: Path, raw_key: bytes, expected_salt: str) -> Path | None:
        """Tier 2 (>32MB message_*.db): authenticated 4MB streaming decrypt + verified post-read generation."""
        from cryptography.hazmat.primitives.ciphers import algorithms

        if not self.cache_dir:
            return None
        mac_key = self._get_mac_key(raw_key, expected_salt)
        out_path = self.cache_dir / rel_posix
        entry = self._disk_dbs.get(rel_backslash)
        aes_algo = algorithms.AES(raw_key)
        chunk_bytes = _STREAM_CHUNK_PAGES * _PAGE_SIZE

        for _attempt in range(3):
            try:
                st1 = enc_file.stat()
                wh1 = self._read_wal_header_fast(wal_file)
                wst1 = wal_file.stat() if wal_file.is_file() else None
                if wst1 and 32 < wst1.st_size <= _MAX_LIVE_WAL_BYTES:
                    wal_bytes = wal_file.read_bytes()
                else:
                    wal_bytes = b""
                st2 = enc_file.stat()
                wh2 = self._read_wal_header_fast(wal_file)
            except OSError:
                return out_path if (entry and out_path.is_file()) else None
            if (st1.st_size, st1.st_mtime_ns) != (st2.st_size, st2.st_mtime_ns) or wh1 != wh2:
                continue

            enc_sig = (st2.st_size, st2.st_mtime_ns)
            wal_digest = hashlib.blake2b(wal_bytes, digest_size=16).digest() if wal_bytes else b""
            wal_sig = (len(wal_bytes), wal_digest, wh2)
            if entry and entry["enc_sig"] == enc_sig and entry["wal_sig"] == wal_sig and out_path.is_file():
                return out_path

            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_suffix(".tmp")
            try:
                need_full_rebuild = (
                    entry is None
                    or not out_path.is_file()
                    or (entry.get("wal_hdr") not in (None, (0, 0, 0), wh2) and entry["enc_sig"] == enc_sig)
                )
                if need_full_rebuild:
                    chunk_digests: list[bytes] = []
                    page_ivs = bytearray()
                    pgno = 0
                    with enc_file.open("rb") as src, tmp.open("wb") as dst:
                        first_hdr = src.read(16)
                        if len(first_hdr) < 16 or first_hdr.hex() != expected_salt or st2.st_size % _PAGE_SIZE != 0:
                            tmp.unlink(missing_ok=True)
                            return out_path if (entry and out_path.is_file()) else None
                        src.seek(0)
                        while True:
                            buf = src.read(chunk_bytes)
                            if not buf:
                                break
                            if len(buf) % _PAGE_SIZE != 0:
                                raise ValueError("Torn SQLCipher main DB read")
                            mv = memoryview(buf)
                            chunk_digests.append(hashlib.blake2b(mv, digest_size=16).digest())
                            out_chunk = bytearray(len(buf))
                            for off in range(0, len(buf), _PAGE_SIZE):
                                pgno += 1
                                page_mv = mv[off : off + _PAGE_SIZE]
                                page_ivs.extend(page_mv[_IV_OFFSET : _IV_OFFSET + 16])
                                out_chunk[off : off + _PAGE_SIZE] = decrypt_sqlcipher_page(
                                    page_mv, pgno, raw_key, aes_algo, mac_key=mac_key
                                )
                            dst.write(out_chunk)
                    # Post-scan consistency verification: ensure WeChat did not checkpoint mid-stream
                    st3 = enc_file.stat()
                    wh3 = self._read_wal_header_fast(wal_file)
                    if (st3.st_size, st3.st_mtime_ns) != enc_sig or wh3 != wh2:
                        tmp.unlink(missing_ok=True)
                        continue
                    os.replace(tmp, out_path)
                    entry = {
                        "enc_sig": enc_sig,
                        "wal_hdr": wh2,
                        "base_pages": pgno,
                        "chunk_digests": chunk_digests,
                        "page_ivs": page_ivs,
                        "dirty_pgnos": set(),
                        "wal_state": None,
                        "wal_sig": None,
                    }
                    self._disk_dbs[rel_backslash] = entry

                elif entry["enc_sig"] != enc_sig:
                    dirty: set[int] = set(entry["dirty_pgnos"])
                    new_digests: list[bytes] = []
                    new_ivs = bytearray()
                    patched_pages: dict[int, bytes] = {}
                    pgno = 0
                    with enc_file.open("rb") as src:
                        first_hdr = src.read(16)
                        if len(first_hdr) < 16 or first_hdr.hex() != expected_salt or st2.st_size % _PAGE_SIZE != 0:
                            return out_path if out_path.is_file() else None
                        src.seek(0)
                        chunk_idx = 0
                        while True:
                            buf = src.read(chunk_bytes)
                            if not buf:
                                break
                            if len(buf) % _PAGE_SIZE != 0:
                                raise ValueError("Torn SQLCipher main DB update read")
                            mv = memoryview(buf)
                            dg = hashlib.blake2b(mv, digest_size=16).digest()
                            new_digests.append(dg)
                            old_dg = entry["chunk_digests"][chunk_idx] if chunk_idx < len(entry["chunk_digests"]) else None
                            chunk_changed = dg != old_dg
                            for off in range(0, len(buf), _PAGE_SIZE):
                                pgno += 1
                                iv = bytes(mv[off + _IV_OFFSET : off + _IV_OFFSET + 16])
                                new_ivs.extend(iv)
                                iv_off = (pgno - 1) * 16
                                old_iv = (
                                    bytes(entry["page_ivs"][iv_off : iv_off + 16])
                                    if iv_off + 16 <= len(entry["page_ivs"])
                                    else None
                                )
                                if pgno in dirty or (chunk_changed and iv != old_iv):
                                    page = bytes(mv[off : off + _PAGE_SIZE])
                                    patched_pages[pgno] = decrypt_sqlcipher_page(
                                        page, pgno, raw_key, aes_algo, mac_key=mac_key
                                    )
                            chunk_idx += 1
                    st3 = enc_file.stat()
                    wh3 = self._read_wal_header_fast(wal_file)
                    if (st3.st_size, st3.st_mtime_ns) != enc_sig or wh3 != wh2:
                        continue
                    with out_path.open("r+b") as dst:
                        for p_no, dec_page in patched_pages.items():
                            dst.seek((p_no - 1) * _PAGE_SIZE)
                            dst.write(dec_page)
                        dst.truncate(pgno * _PAGE_SIZE)
                    entry["enc_sig"] = enc_sig
                    entry["wal_hdr"] = wh2
                    entry["base_pages"] = pgno
                    entry["chunk_digests"] = new_digests
                    entry["page_ivs"] = new_ivs
                    entry["dirty_pgnos"].clear()
                    entry["wal_state"] = None

                # Pre-authenticate all WAL delta & base-restore pages BEFORE modifying out_path
                restored_pages: dict[int, bytes] = {}
                wal_dec_pages: dict[int, bytes] = {}
                next_state = entry["wal_state"]
                final_pages: int | None = None
                clear_dirty = False

                if not wal_bytes:
                    if entry["dirty_pgnos"]:
                        with enc_file.open("rb") as src:
                            for p_no in sorted(entry["dirty_pgnos"]):
                                if p_no <= entry["base_pages"]:
                                    src.seek((p_no - 1) * _PAGE_SIZE)
                                    page = src.read(_PAGE_SIZE)
                                    if len(page) != _PAGE_SIZE:
                                        raise ValueError("Torn base page restore")
                                    restored_pages[p_no] = decrypt_sqlcipher_page(
                                        page, p_no, raw_key, aes_algo, mac_key=mac_key
                                    )
                        clear_dirty = True
                    next_state = None
                else:
                    new_state, delta_pages, final_pages, was_reset = parse_wal_incremental(wal_bytes, next_state)
                    if was_reset and entry["dirty_pgnos"]:
                        with enc_file.open("rb") as src:
                            for p_no in sorted(entry["dirty_pgnos"]):
                                if p_no <= entry["base_pages"]:
                                    src.seek((p_no - 1) * _PAGE_SIZE)
                                    page = src.read(_PAGE_SIZE)
                                    if len(page) != _PAGE_SIZE:
                                        raise ValueError("Torn base page restore on WAL reset")
                                    restored_pages[p_no] = decrypt_sqlcipher_page(
                                        page, p_no, raw_key, aes_algo, mac_key=mac_key
                                    )
                        clear_dirty = True
                        if new_state is not None:
                            new_state, delta_pages, final_pages, _ = parse_wal_incremental(wal_bytes, None)
                    for p_no, enc_page in delta_pages.items():
                        wal_dec_pages[p_no] = decrypt_sqlcipher_page(
                            enc_page, p_no, raw_key, aes_algo, mac_key=mac_key
                        )
                    next_state = new_state

                if restored_pages or wal_dec_pages or final_pages is not None or clear_dirty:
                    with out_path.open("r+b") as dst:
                        for p_no, dec_page in restored_pages.items():
                            dst.seek((p_no - 1) * _PAGE_SIZE)
                            dst.write(dec_page)
                        if clear_dirty and not wal_bytes:
                            dst.truncate(entry["base_pages"] * _PAGE_SIZE)
                        if clear_dirty:
                            entry["dirty_pgnos"].clear()
                        for p_no, dec_page in wal_dec_pages.items():
                            dst.seek((p_no - 1) * _PAGE_SIZE)
                            dst.write(dec_page)
                            entry["dirty_pgnos"].add(p_no)
                        if final_pages is not None:
                            dst.truncate(final_pages * _PAGE_SIZE)

                entry["wal_state"] = next_state
                entry["wal_hdr"] = wh2
                entry["wal_sig"] = wal_sig
                return out_path
            except (OSError, ValueError):
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
                # Never expose a potentially partially patched file
                if entry is not None:
                    self._disk_dbs.pop(rel_backslash, None)
                    with contextlib.suppress(OSError):
                        out_path.unlink(missing_ok=True)
                return None
        return out_path if (entry and out_path.is_file()) else None

    @contextlib.contextmanager
    def _open_db(self, rel_backslash: str, *, if_changed_from: tuple | None = None):
        """Yield `(sqlite3.Connection | None, stamp)` using Tier 1 memory deserialize or Tier 2 incremental disk DB."""
        rel_posix = rel_backslash.replace("\\", "/")
        snap_file = (self.snapshot_dir / rel_posix) if self.snapshot_dir else None
        key_info = self.keys.get(rel_backslash)
        enc_file = (self.db_storage / rel_posix) if self.db_storage else None

        if enc_file and enc_file.is_file() and isinstance(key_info, dict) and key_info.get("enc_key"):
            try:
                enc_size = enc_file.stat().st_size
                raw_key = bytes.fromhex(key_info["enc_key"])
            except (OSError, ValueError):
                enc_size = -1
                raw_key = b""
            wal_file = Path(str(enc_file) + "-wal")
            expected_salt = str(key_info.get("salt") or "")

            if 0 < enc_size <= _MEM_TIER_MAX_BYTES and hasattr(sqlite3.Connection, "deserialize"):
                prepared = self._prepare_mem_db(rel_backslash, enc_file, wal_file, raw_key, expected_salt)
                if prepared is not None:
                    buf, stamp = prepared
                    if if_changed_from is not None and stamp == if_changed_from:
                        yield None, stamp
                        return
                    conn = sqlite3.connect(":memory:")
                    try:
                        conn.deserialize(buf)
                        yield conn, stamp
                        return
                    finally:
                        conn.close()

            if enc_size > _MEM_TIER_MAX_BYTES and snap_file and snap_file.is_file() and rel_backslash not in self._disk_dbs:
                try:
                    enc_st = enc_file.stat()
                    snap_st = snap_file.stat()
                    wal_st = wal_file.stat() if wal_file.is_file() else None
                    if (
                        enc_st.st_size == snap_st.st_size
                        and enc_st.st_mtime_ns <= snap_st.st_mtime_ns
                        and (wal_st is None or wal_st.st_size <= 32 or wal_st.st_mtime_ns <= snap_st.st_mtime_ns)
                    ):
                        stamp = (str(snap_file), snap_st.st_mtime_ns, snap_st.st_size)
                        if if_changed_from is not None and stamp == if_changed_from:
                            yield None, stamp
                            return
                        with contextlib.closing(sqlite3.connect(f"file:{snap_file.as_posix()}?mode=ro", uri=True, timeout=5)) as conn:
                            yield conn, stamp
                        return
                except OSError:
                    pass

            if enc_size > 0:
                disk_path = self._prepare_disk_db(rel_backslash, rel_posix, enc_file, wal_file, raw_key, expected_salt)
                if disk_path is not None and disk_path.is_file():
                    st = disk_path.stat()
                    stamp = (str(disk_path), st.st_mtime_ns, st.st_size)
                    if if_changed_from is not None and stamp == if_changed_from:
                        yield None, stamp
                        return
                    with contextlib.closing(sqlite3.connect(f"file:{disk_path.as_posix()}?mode=ro", uri=True, timeout=5)) as conn:
                        yield conn, stamp
                    return

        if snap_file and snap_file.is_file():
            st = snap_file.stat()
            stamp = (str(snap_file), st.st_mtime_ns, st.st_size)
            if if_changed_from is not None and stamp == if_changed_from:
                yield None, stamp
                return
            with contextlib.closing(sqlite3.connect(f"file:{snap_file.as_posix()}?mode=ro", uri=True, timeout=5)) as conn:
                yield conn, stamp
            return

        raise FileNotFoundError(rel_backslash)

    def _load_contacts(self) -> dict[str, str]:
        with self._lock:
            try:
                with self._open_db("contact\\contact.db", if_changed_from=self._contacts_stamp) as (db, stamp):
                    if db is None or (stamp == self._contacts_stamp and self._contacts):
                        return self._contacts
                    db.text_factory = lambda b: b.decode("utf-8", "replace")
                    mapping: dict[str, str] = {}
                    meta_map: dict[str, dict[str, str]] = {}
                    for table in ("stranger", "contact"):
                        try:
                            rows = db.execute(
                                f"""SELECT username, remark, nick_name, alias,
                                           remark_quan_pin, remark_pin_yin_initial,
                                           quan_pin, pin_yin_initial
                                    FROM {table}"""
                            ).fetchall()
                            full_cols = True
                        except sqlite3.Error:
                            try:
                                rows = db.execute(f"SELECT username, remark, nick_name FROM {table}").fetchall()
                                full_cols = False
                            except sqlite3.Error:
                                continue
                        for row in rows:
                            uname = (row[0] or "").strip()
                            if not uname:
                                continue
                            remark = (row[1] or "").strip()
                            nick = (row[2] or "").strip()
                            label = remark or nick
                            if label:
                                mapping[uname] = label
                            if full_cols:
                                alias = (row[3] or "").strip()
                                pinyin = " ".join(p.strip() for p in row[4:8] if p and p.strip())
                            else:
                                alias = ""
                                pinyin = ""
                            if remark or nick or alias or pinyin:
                                meta_map[uname] = {
                                    "remark": remark,
                                    "nickname": nick,
                                    "alias": alias,
                                    "pinyin": pinyin,
                                }
                    self._contacts = mapping
                    self._contact_meta = meta_map
                    self._contacts_stamp = stamp
            except (OSError, sqlite3.Error):
                return self._contacts
            return self._contacts

    def _discover_snapshot_peers(self) -> list[str]:
        if self._snapshot_peers is not None:
            return self._snapshot_peers
        peers: list[str] = []
        seen: set[str] = set()
        if self.snapshot_dir:
            try:
                for p in sorted((self.snapshot_dir / "message").glob("message_[0-9]*.db")):
                    try:
                        with contextlib.closing(sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=3)) as db:
                            db.text_factory = lambda b: b.decode("utf-8", "replace")
                            tables = {
                                str(r[0])
                                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")
                            }
                            self._snap_table_hints[f"message\\{p.name}"] = tables
                            for (u,) in db.execute("SELECT user_name FROM Name2Id"):
                                uname = (u or "").strip()
                                if not uname or uname in seen or uname.startswith(_SKIP_PREFIXES) or "@kefu.openim" in uname:
                                    continue
                                if ("Msg_" + hashlib.md5(uname.encode("utf-8")).hexdigest()) in tables:
                                    seen.add(uname)
                                    peers.append(uname)
                    except (OSError, sqlite3.Error):
                        continue
            except OSError:
                pass
        self._snapshot_peers = peers
        return peers

    def list_conversations(
        self,
        limit: int = 25,
        *,
        include_hidden: bool = True,
        include_snapshot_tables: bool = False,
        include_summaries: bool = True,
    ) -> list[dict]:
        with self._lock:
            if not self.configured:
                return []
            contacts = self._load_contacts()
            prev_key = self._sessions_cache[0] if self._sessions_cache else None
            prev_sess_stamp = prev_key[0] if (
                prev_key
                and prev_key[1] == self._contacts_stamp
                and prev_key[2] == limit
                and prev_key[3] == include_hidden
                and prev_key[4] == include_snapshot_tables
                and prev_key[5] == include_summaries
            ) else None

            out = []
            fallback_titles: dict[str, str] = {}
            try:
                with self._open_db("session\\session.db", if_changed_from=prev_sess_stamp) as (db, sess_stamp):
                    if db is None and self._sessions_cache is not None:
                        return [dict(item) for item in self._sessions_cache[1]]
                    db.text_factory = lambda b: b.decode("utf-8", "replace")
                    with contextlib.suppress(sqlite3.Error):
                        for u, stitle in db.execute("SELECT username, session_title FROM SessionNoContactInfoTable"):
                            if u and stitle and stitle.strip():
                                fallback_titles[u] = stitle.strip()
                    where_sql = "WHERE last_timestamp>0" if include_hidden else "WHERE is_hidden=0 AND last_timestamp>0"
                    summary_column = "summary" if include_summaries else "''"
                    rows = db.execute(
                        f"""SELECT username, unread_count, {summary_column}, last_timestamp,
                                   last_msg_locald_id, last_msg_sender, last_sender_display_name
                            FROM SessionTable
                            {where_sql}
                            ORDER BY last_timestamp DESC LIMIT ?""",
                        (max(limit * 2, 100),),
                    ).fetchall()
            except (OSError, sqlite3.Error):
                rows = []
                sess_stamp = None

            seen_peers: set[str] = set()
            for uname, unread, summary, ts, last_lid, last_sender, last_disp in rows:
                if not uname or uname in seen_peers or uname.startswith(_SKIP_PREFIXES) or "@kefu.openim" in uname:
                    continue
                seen_peers.add(uname)
                is_group = uname.endswith("@chatroom")
                is_from_me = bool(
                    last_sender and self.account_prefix
                    and (self.account_prefix == last_sender or self.account_prefix.startswith(last_sender + "_"))
                )
                peer_disp = last_disp if (not is_group and not is_from_me and last_disp) else ""
                display_name = contacts.get(uname) or fallback_titles.get(uname) or peer_disp or uname
                cmeta = self._contact_meta.get(uname) or {}
                out.append({
                    "account": self.account_prefix or "wechat",
                    "kind": "group" if is_group else "private",
                    "peer": uname,
                    "display_name": display_name,
                    "remark": cmeta.get("remark", ""),
                    "nickname": cmeta.get("nickname", ""),
                    "alias": cmeta.get("alias", ""),
                    "pinyin": cmeta.get("pinyin", ""),
                    "last_ts": int(ts or 0),
                    "last_message_id": f"{int(ts or 0)}:{int(last_lid or 0)}",
                    "from_other": not is_from_me,
                    "unread": int(unread or 0),
                    "summary": (summary or "").strip(),
                })
                if len(out) >= limit:
                    break

            if include_snapshot_tables and len(out) < limit:
                for uname in self._discover_snapshot_peers():
                    if uname in seen_peers:
                        continue
                    seen_peers.add(uname)
                    is_group = uname.endswith("@chatroom")
                    cmeta = self._contact_meta.get(uname) or {}
                    out.append({
                        "account": self.account_prefix or "wechat",
                        "kind": "group" if is_group else "private",
                        "peer": uname,
                        "display_name": contacts.get(uname) or fallback_titles.get(uname) or uname,
                        "remark": cmeta.get("remark", ""),
                        "nickname": cmeta.get("nickname", ""),
                        "alias": cmeta.get("alias", ""),
                        "pinyin": cmeta.get("pinyin", ""),
                        "last_ts": 0,
                        "last_message_id": "0:0",
                        "from_other": False,
                        "unread": 0,
                        "summary": "",
                    })
                    if len(out) >= limit:
                        break

            cache_key = (sess_stamp, self._contacts_stamp, limit, include_hidden, include_snapshot_tables, include_summaries)
            if sess_stamp is not None:
                self._sessions_cache = (cache_key, [dict(item) for item in out])
            return out

    def _message_shard_keys(self) -> list[str]:
        candidates = set()
        for k in self.keys:
            if re.fullmatch(r"message\\(?:biz_)?message_\d+\.db", k):
                candidates.add(k)
        if self.snapshot_dir:
            try:
                for p in (self.snapshot_dir / "message").glob("*message_[0-9]*.db"):
                    candidates.add(f"message\\{p.name}")
            except OSError:
                pass

        def sort_mtime(rel_backslash: str) -> int:
            rel_posix = rel_backslash.replace("\\", "/")
            best = 0
            for base in (self.db_storage, self.snapshot_dir):
                if base:
                    for suffix in ("", "-wal"):
                        fp = Path(str(base / rel_posix) + suffix)
                        try:
                            if fp.is_file():
                                best = max(best, fp.stat().st_mtime_ns)
                        except OSError:
                            continue
            return best

        return sorted(candidates, key=sort_mtime, reverse=True)

    def _snapshot_has_table(self, shard_key: str, table_name: str, newest_shard: str) -> bool:
        """Fast table routing hint from snapshot schema; newest live shard is ALWAYS rechecked via stamp."""
        if shard_key == newest_shard:
            return True
        if shard_key in self._shard_meta:
            return table_name in self._shard_meta[shard_key][1]
        if not self.snapshot_dir:
            return True
        if shard_key not in self._snap_table_hints:
            snap_file = self.snapshot_dir / shard_key.replace("\\", "/")
            if not snap_file.is_file():
                return True
            try:
                with contextlib.closing(sqlite3.connect(f"file:{snap_file.as_posix()}?mode=ro", uri=True, timeout=3)) as db:
                    db.text_factory = bytes
                    self._snap_table_hints[shard_key] = {
                        (r[0].decode("utf-8", "replace") if isinstance(r[0], bytes) else str(r[0]))
                        for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")
                    }
            except (OSError, sqlite3.Error):
                return True
        return table_name in self._snap_table_hints[shard_key]

    def _get_shard_meta(self, shard_key: str, db: sqlite3.Connection, stamp: tuple):
        cached = self._shard_meta.get(shard_key)
        if cached and cached[0] == stamp:
            return cached[1:]
        db.text_factory = bytes
        tables = {
            (r[0].decode("utf-8", "replace") if isinstance(r[0], bytes) else str(r[0]))
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")
        }
        for t in tables:
            self._table_to_shards.setdefault(t, set()).add(shard_key)
        id_map: dict[int, str] = {}
        owner_ids: set[int] = set()
        try:
            for rid, uname_b in db.execute("SELECT rowid, user_name FROM Name2Id"):
                u = uname_b.decode("utf-8", "replace") if isinstance(uname_b, bytes) else str(uname_b or "")
                id_map[rid] = u
                if self.account_prefix and (self.account_prefix == u or self.account_prefix.startswith(u + "_")):
                    owner_ids.add(rid)
        except sqlite3.Error:
            pass
        self._shard_meta[shard_key] = (stamp, tables, id_map, owner_ids)
        return tables, id_map, owner_ids

    def read_messages(self, username: str, limit: int = 45, *, raise_on_error: bool = False, after_ts=None, end_ts=None) -> list[dict]:
        with self._lock:
            if not self.configured or not username:
                return []
            contacts = self._load_contacts()
            is_group = username.endswith("@chatroom")
            table_name = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
            collected = []
            shards = self._message_shard_keys()
            newest_shard = shards[0] if shards else ""
            had_error = False
            opened_any = False

            for shard_key in shards:
                if not self._snapshot_has_table(shard_key, table_name, newest_shard):
                    continue
                try:
                    with self._open_db(shard_key) as (db, stamp):
                        opened_any = True
                        tables, id_map, owner_ids = self._get_shard_meta(shard_key, db, stamp)
                        if table_name not in tables:
                            continue
                        db.text_factory = bytes
                        conditions, arguments = [], []
                        if after_ts is not None:
                            conditions.append('create_time>=?')
                            arguments.append(int(after_ts))
                        if end_ts is not None:
                            conditions.append('create_time<?')
                            arguments.append(int(end_ts))
                        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
                        rows = db.execute(
                            f"""SELECT local_id, local_type, sort_seq, real_sender_id, create_time,
                                       status, WCDB_CT_message_content, message_content
                                FROM "{table_name}"{where}
                                ORDER BY sort_seq DESC LIMIT ?""",
                            [*arguments, limit],
                        ).fetchall()
                        valid_senders = set(id_map.values())
                        for lid, ltype, sseq, rsid, ctime, status, ct_flag, mc_raw in rows:
                            decoded = self._decompress(int(ct_flag or 0), mc_raw)
                            mine = (rsid in owner_ids) if owner_ids else (int(status or 0) == 2)
                            inline_wxid, formatted, ref_names = parse_wechat_content(
                                int(ltype or 0), decoded, is_group, contacts, return_names=True
                            )
                            if inline_wxid and valid_senders and inline_wxid not in valid_senders and not inline_wxid.startswith("wxid_"):
                                _, formatted, ref_names = parse_wechat_content(
                                    int(ltype or 0), decoded, False, contacts, return_names=True
                                )
                                inline_wxid = None
                            sender_wxid = id_map.get(rsid) or inline_wxid or ""
                            if mine:
                                sender_name = "我"
                            elif is_group:
                                sender_name = contacts.get(sender_wxid) or sender_wxid or "群友"
                            else:
                                sender_name = contacts.get(username) or contacts.get(sender_wxid) or username
                            known_names = []
                            if not mine and sender_name and sender_name not in ("我", "群友"):
                                known_names.append(sender_name)
                            for rn in ref_names:
                                if rn and rn not in known_names:
                                    known_names.append(rn)
                            collected.append({
                                "id": f"{shard_key}:{lid}",
                                "sort_key": (int(ctime or 0), int(sseq or 0), int(lid or 0)),
                                "ts": int(ctime or 0),
                                "mine": mine,
                                "sender": sender_name,
                                "text": formatted,
                                "rich_text": formatted,
                                "known_names": known_names,
                                "images": [],
                            })
                except (OSError, sqlite3.Error):
                    had_error = True
                    continue
                if len(collected) >= limit:
                    break

            if had_error and not collected and (raise_on_error or not opened_any):
                if raise_on_error:
                    raise RuntimeError(f"Failed to read WeChat messages for {username}")

            collected.sort(key=lambda item: item["sort_key"])
            for item in collected:
                item.pop("sort_key", None)
            return collected[-limit:]

    @contextlib.contextmanager
    def _open_fast_history_db(self, shard_key: str, newest_shard: str):
        """For older historical shards not yet decrypted to disk, prefer instant snapshot read (<5ms vs multi-second 1.5GB decrypt)."""
        if shard_key != newest_shard and shard_key not in self._disk_dbs and self.snapshot_dir:
            snap_file = self.snapshot_dir / shard_key.replace("\\", "/")
            if snap_file.is_file():
                st = snap_file.stat()
                stamp = (str(snap_file), st.st_mtime_ns, st.st_size)
                with contextlib.closing(sqlite3.connect(f"file:{snap_file.as_posix()}?mode=ro", uri=True, timeout=5)) as conn:
                    yield conn, stamp
                return
        with self._open_db(shard_key) as pair:
            yield pair

    def build_relationship_dossier(self, username: str, *, title: str = "", meta: dict | None = None, after_ts=None, end_ts=None) -> dict:
        from datetime import datetime as _dt

        with self._lock:
            meta = meta or {}
            if not self.configured or not username:
                return {
                    "title": title,
                    "is_group": username.endswith("@chatroom"),
                    "samples": [],
                    "sample_rows": [],
                    "known_names": [],
                    "stats_note": "",
                }
            contacts = self._load_contacts()
            cmeta = self._contact_meta.get(username) or {}
            is_group = username.endswith("@chatroom")
            table_name = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
            shards = self._message_shard_keys()
            newest_shard = shards[0] if shards else ""

            total_msgs = 0
            my_msgs = 0
            min_ts = 0
            max_ts = 0
            raw_pool = []
            dossier_names: list[str] = []

            def _track_name(nm: str):
                s = (nm or "").strip()
                if s and s not in ("me", "我", "对方", "群友") and s not in dossier_names:
                    dossier_names.append(s)

            for nm in (meta.get("display_name", ""), meta.get("remark", ""), meta.get("nickname", ""), cmeta.get("remark", ""), cmeta.get("nickname", ""), contacts.get(username, "")):
                _track_name(str(nm or ""))

            def decode_rows(rows_in, id_map, owner_ids):
                valid_senders = set(id_map.values())
                out_items = []
                for lid, ltype, sseq, rsid, ctime, status, ct_flag, mc_raw in rows_in:
                    decoded = self._decompress(int(ct_flag or 0), mc_raw)
                    if decoded == _DECOMPRESS_ERR:
                        continue
                    mine = (rsid in owner_ids) if owner_ids else (int(status or 0) == 2)
                    inline_wxid, formatted, ref_names = parse_wechat_content(
                        int(ltype or 0), decoded, is_group, contacts, return_names=True
                    )
                    if inline_wxid and valid_senders and inline_wxid not in valid_senders and not inline_wxid.startswith("wxid_"):
                        _, formatted, ref_names = parse_wechat_content(
                            int(ltype or 0), decoded, False, contacts, return_names=True
                        )
                        inline_wxid = None
                    text = " ".join((formatted or "").splitlines()).strip()
                    if not text or text in ("[图片]", "[表情]", "[表情包]", "[语音]", "[视频]", "[已撤回]"):
                        continue
                    for rn in ref_names:
                        _track_name(rn)
                    sender_wxid = id_map.get(rsid) or inline_wxid or ""
                    if mine:
                        speaker = "me"
                    elif is_group:
                        speaker = contacts.get(sender_wxid) or sender_wxid or "群友"
                        _track_name(speaker)
                    else:
                        speaker = "对方"
                    ts_val = int(ctime or 0)
                    out_items.append(((ts_val, int(sseq or 0), int(lid or 0)), ts_val, mine, speaker, text[:220]))
                return out_items

            # Enumerate ALL shards (never restrict to _table_to_shards visited by recent 45-message reads)
            for shard_key in shards:
                if not self._snapshot_has_table(shard_key, table_name, newest_shard):
                    continue
                try:
                    with self._open_fast_history_db(shard_key, newest_shard) as (db, stamp):
                        tables, id_map, owner_ids = self._get_shard_meta(shard_key, db, stamp)
                        if table_name not in tables:
                            continue
                        db.text_factory = bytes
                        range_sql = " WHERE create_time>0"
                        range_params = []
                        if after_ts is not None:
                            range_sql += " AND create_time>=?"
                            range_params.append(int(after_ts))
                        if end_ts is not None:
                            range_sql += " AND create_time<?"
                            range_params.append(int(end_ts))
                        stat_row = db.execute(
                            f'SELECT count(*), min(create_time), max(create_time) FROM "{table_name}"' + range_sql,
                            range_params,
                        ).fetchone()
                        shard_cnt = int(stat_row[0] or 0) if stat_row else 0
                        if shard_cnt <= 0:
                            continue
                        total_msgs += shard_cnt
                        s_min, s_max = int(stat_row[1] or 0), int(stat_row[2] or 0)
                        if s_min > 0 and (min_ts == 0 or s_min < min_ts):
                            min_ts = s_min
                        if s_max > max_ts:
                            max_ts = s_max
                        if owner_ids:
                            marks = ",".join("?" for _ in owner_ids)
                            my_cnt = db.execute(
                                f'SELECT count(*) FROM "{table_name}"' + range_sql + f' AND real_sender_id IN ({marks})',
                                [*range_params, *owner_ids],
                            ).fetchone()[0]
                        else:
                            my_cnt = db.execute(f'SELECT count(*) FROM "{table_name}"' + range_sql + ' AND status=2', range_params).fetchone()[0]
                        my_msgs += int(my_cnt or 0)

                        cols = "local_id, local_type, sort_seq, real_sender_id, create_time, status, WCDB_CT_message_content, message_content"
                        recent_r = db.execute(f'SELECT {cols} FROM "{table_name}"' + range_sql + ' ORDER BY sort_seq DESC LIMIT 55', range_params).fetchall()
                        early_r = db.execute(f'SELECT {cols} FROM "{table_name}"' + range_sql + ' ORDER BY sort_seq ASC LIMIT 25', range_params).fetchall()
                        mid_r = []
                        if shard_cnt > 90:
                            mid_off = shard_cnt // 2
                            mid_r = db.execute(
                                f'SELECT {cols} FROM "{table_name}"' + range_sql + ' ORDER BY sort_seq ASC LIMIT 25 OFFSET ?',
                                [*range_params, mid_off],
                            ).fetchall()
                        raw_pool.extend(decode_rows(early_r + mid_r + recent_r, id_map, owner_ids))
                except (OSError, sqlite3.Error):
                    continue

            dedup = {}
            for skey, ts_val, mine, speaker, text in raw_pool:
                dedup[skey] = (ts_val, mine, speaker, text)
            ordered = [dedup[k] for k in sorted(dedup)]
            if len(ordered) > 80:
                picked = ordered[:15] + ordered[len(ordered) // 2 - 10 : len(ordered) // 2 + 10] + ordered[-45:]
            else:
                picked = ordered

            samples = []
            sample_rows = []
            for ts, mine, spk, txt in picked:
                date_tag = f"[{_dt.fromtimestamp(ts).strftime('%Y-%m')}] " if ts > 0 else ""
                samples.append(f"{date_tag}{spk}: {txt}")
                sample_rows.append(("me" if mine else "her", f"{date_tag}{txt}", (None if mine or not is_group else spk)))

            stats_note = ""
            if total_msgs > 0:
                d1 = _dt.fromtimestamp(min_ts).strftime("%Y-%m-%d") if min_ts > 0 else "未知"
                d2 = _dt.fromtimestamp(max_ts).strftime("%Y-%m-%d") if max_ts > 0 else "未知"
                pct = round(my_msgs * 100 / total_msgs)
                stats_note = f"共 {total_msgs} 条历史消息（{d1} 至 {d2}），我发出 {my_msgs} 条（{pct}%）"

            return {
                "title": title,
                "display_name": str(meta.get("display_name") or contacts.get(username) or username),
                "remark": str(meta.get("remark") or cmeta.get("remark") or ""),
                "nickname": str(meta.get("nickname") or cmeta.get("nickname") or ""),
                "is_group": is_group,
                "total_messages": total_msgs,
                "my_messages": my_msgs,
                "stats_note": stats_note,
                "samples": samples,
                "sample_rows": sample_rows,
                "known_names": dossier_names,
            }
