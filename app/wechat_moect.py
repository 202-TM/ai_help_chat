# -*- coding: utf-8 -*-
"""Read WeChat 4.x conversations and messages via local Moect keys & snapshots.

Supports both:
1. Live incremental decryption of WeChat 4.x SQLCipher4 `.db` + `.db-wal` files using
   keys cached by Moect (`%LOCALAPPDATA%/Moect/archives/*/keys.json`), without locking WeChat.
2. Offline fallback to Moect's decrypted `snapshot_*` SQLite files.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import xml.etree.ElementTree as ET

_PAGE_SIZE = 4096
_RESERVE = 80
_SQLITE_MAGIC = b"SQLite format 3\x00"
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_MEM_TIER_MAX_BYTES = 32 * 1024 * 1024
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
_WXID_PREFIX_RE = re.compile(r"^[A-Za-z0-9_@.\-]{3,64}$")


def _wal_checksum(buf: bytes | memoryview, endian: str, s0: int = 0, s1: int = 0) -> tuple[int, int]:
    words = struct.unpack(f"{endian}{len(buf) // 4}I", buf)
    for i in range(0, len(words), 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def decrypt_sqlcipher_page(page: bytes, pgno: int, raw_key: bytes, aes_algo=None) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    if len(page) != _PAGE_SIZE:
        return page
    algo = aes_algo if aes_algo is not None else algorithms.AES(raw_key)
    iv = page[_PAGE_SIZE - _RESERVE : _PAGE_SIZE - _RESERVE + 16]
    if pgno == 1:
        ct = page[16 : _PAGE_SIZE - _RESERVE]
        dec = bytearray(Cipher(algo, modes.CBC(iv)).decryptor().update(ct))
        out = bytearray(_SQLITE_MAGIC) + dec + bytearray(_RESERVE)
        # Switch WAL header bytes (18, 19) to rollback (1, 1) so read-only SQLite opens cleanly without -wal/-shm
        out[18] = 1
        out[19] = 1
        return bytes(out)
    ct = page[: _PAGE_SIZE - _RESERVE]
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
    prev_state: tuple[int, int, int, int, int, int, int | None] | None = None,
) -> tuple[tuple[int, int, int, int, int, int, int | None] | None, dict[int, bytes], int | None, bool]:
    """Incrementally parse committed SQLite WAL frames.

    `prev_state` is `(ckseq, ws1, ws2, committed_offset, s0, s1, final_pages)`.
    Returns `(new_state, delta_committed_pages, final_pages, was_reset)`.
    """
    hdr = _parse_wal_header(wal_bytes[:32])
    if hdr is None:
        return None, {}, None, bool(prev_state is not None)
    endian, ckseq, ws1, ws2, hs0, hs1 = hdr
    frame_size = 24 + _PAGE_SIZE

    if (
        prev_state is not None
        and prev_state[:3] == (ckseq, ws1, ws2)
        and 32 <= prev_state[3] <= len(wal_bytes)
    ):
        off, s0, s1, final_pages = prev_state[3], prev_state[4], prev_state[5], prev_state[6]
        was_reset = False
    else:
        off, s0, s1, final_pages = 32, hs0, hs1, None
        was_reset = prev_state is not None

    committed: dict[int, bytes] = {}
    staged: dict[int, bytes] = {}
    committed_off, committed_s0, committed_s1 = off, s0, s1
    mv = memoryview(wal_bytes)
    limit = len(wal_bytes)

    while off + frame_size <= limit:
        pgno, dbsz, fs1, fs2, fck1, fck2 = struct.unpack(">IIIIII", mv[off : off + 24])
        if (fs1, fs2) != (ws1, ws2) or pgno == 0:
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

    new_state = (ckseq, ws1, ws2, committed_off, committed_s0, committed_s1, final_pages)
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
    if not xml_text or len(xml_text) > 256 * 1024 or "<!ENTITY" in xml_text.upper():
        return None
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        return None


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


def parse_wechat_content(local_type: int, raw_text: str, is_group: bool) -> tuple[str | None, str]:
    """Return (inline_sender_wxid, formatted_text) from a raw decoded WeChat 4.x message."""
    base_type = local_type & 0xFFFFFFFF
    sub_type = local_type >> 32
    sender_wxid = None
    body = raw_text or ""

    if is_group and ":\n" in body[:96] and not body.lstrip().startswith("<"):
        prefix, rest = body.split(":\n", 1)
        cand = prefix.strip()
        if cand and _WXID_PREFIX_RE.fullmatch(cand):
            sender_wxid, body = cand, rest

    if base_type == 1:
        return sender_wxid, body.strip()
    if base_type == 3:
        return sender_wxid, "[图片]"
    if base_type == 34:
        return sender_wxid, "[语音]"
    if base_type == 43:
        return sender_wxid, "[视频]"
    if base_type == 47:
        return sender_wxid, "[表情包]"
    if base_type in (10000, 10002):
        if "撤回了一条消息" in body:
            return sender_wxid, "[已撤回]"
        cleaned = _clean_xml_notice(body)
        return sender_wxid, f"[系统消息: {cleaned}]" if cleaned else "[系统消息]"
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
                    ref_name = (ref.findtext("displayname") or ref.findtext("chatusr") or "对方").strip()
                    ref_type = (ref.findtext("type") or "1").strip()
                    ref_snippet = _summarize_refer_content(ref_type, ref.findtext("content") or "")
                    return sender_wxid, f"[回复 {ref_name}「{ref_snippet}」] {title}".strip()
            if eff_sub == 19:
                return sender_wxid, f"[合并转发: {title}]" if title else "[合并转发]"
            if eff_sub == 6:
                return sender_wxid, f"[文件: {title}]" if title else "[文件]"
            if title:
                return sender_wxid, f"[分享: {title}]" if eff_sub in (4, 5, 33, 36, 51) else title
        return sender_wxid, "[卡片消息]"
    return sender_wxid, body.strip() or "[消息]"


class MoectReader:
    """Thread-safe local WeChat 4.x reader backed by Moect's key cache & snapshots."""

    def __init__(self, moect_data_root: Path | None = None):
        default_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Moect"
        self.root = Path(moect_data_root or default_root)
        self.archive_dir: Path | None = None
        self.snapshot_dir: Path | None = None
        self.cache_dir: Path | None = None
        self.keys: dict = {}
        self.db_storage: Path | None = None
        self.account_prefix: str = ""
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

    def _discover(self):
        archives = self.root / "archives"
        try:
            if not archives.is_dir():
                return
            candidates = []
            for p in archives.glob("*/keys.json"):
                try:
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
        self.cache_dir = self.root / "jev-live-cache" / self.archive_dir.name
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            for tmp_file in self.cache_dir.rglob("*.tmp"):
                with contextlib.suppress(OSError):
                    tmp_file.unlink()
        except OSError:
            pass

    def close(self):
        """Clean up temporary files and transient cache on application shutdown."""
        self._mem_dbs.clear()
        if not self.cache_dir:
            return
        try:
            if not self.cache_dir.is_dir():
                return
            for tmp_file in self.cache_dir.rglob("*.tmp"):
                with contextlib.suppress(OSError):
                    tmp_file.unlink()
            if self.snapshot_dir is None:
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
                    import zstandard
                    self._zstd = zstandard.ZstdDecompressor()
                raw = self._zstd.decompress(raw, max_output_size=2 * 1024 * 1024)
            except Exception:
                return "[压缩消息解析失败]"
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
        """Tier 1 (<=32MB, e.g. session.db & contact.db): pure in-memory incremental decryption."""
        from cryptography.hazmat.primitives.ciphers import algorithms

        entry = self._mem_dbs.get(rel_backslash)
        for _attempt in range(3):
            try:
                st1 = enc_file.stat()
                wh1 = self._read_wal_header_fast(wal_file)
                wst1 = wal_file.stat() if wal_file.is_file() else None
                need_base = (
                    entry is None
                    or entry["enc_sig"] != (st1.st_size, st1.st_mtime_ns)
                )
                enc_bytes = enc_file.read_bytes() if need_base else None
                wal_bytes = wal_file.read_bytes() if (wst1 and wst1.st_size > 32) else b""
                st2 = enc_file.stat()
                wh2 = self._read_wal_header_fast(wal_file)
            except OSError:
                return (bytes(entry["work_buf"]), entry["stamp"]) if entry else None

            if (st1.st_size, st1.st_mtime_ns) == (st2.st_size, st2.st_mtime_ns) and wh1 == wh2:
                break
        else:
            return (bytes(entry["work_buf"]), entry["stamp"]) if entry else None

        aes_algo = algorithms.AES(raw_key)
        if need_base:
            if not enc_bytes or len(enc_bytes) < _PAGE_SIZE or enc_bytes[:16].hex() != expected_salt:
                return None
            base_pages = len(enc_bytes) // _PAGE_SIZE
            base_buf = bytearray(base_pages * _PAGE_SIZE)
            for pgno in range(1, base_pages + 1):
                off = (pgno - 1) * _PAGE_SIZE
                base_buf[off : off + _PAGE_SIZE] = decrypt_sqlcipher_page(
                    enc_bytes[off : off + _PAGE_SIZE], pgno, raw_key, aes_algo
                )
            entry = {
                "enc_sig": (st2.st_size, st2.st_mtime_ns),
                "base_buf": base_buf,
                "work_buf": bytearray(base_buf),
                "wal_state": None,
                "wal_sig": None,
                "stamp": None,
            }
            self._mem_dbs[rel_backslash] = entry

        wal_digest = hashlib.blake2b(wal_bytes, digest_size=16).digest() if wal_bytes else b""
        wal_sig = (len(wal_bytes), wal_digest, wh2)
        if entry["wal_sig"] == wal_sig and entry["stamp"] is not None:
            return bytes(entry["work_buf"]), entry["stamp"]

        if not wal_bytes:
            if entry["wal_state"] is not None:
                entry["work_buf"] = bytearray(entry["base_buf"])
                entry["wal_state"] = None
        else:
            new_state, delta_pages, final_pages, was_reset = parse_wal_incremental(wal_bytes, entry["wal_state"])
            if was_reset or new_state is None:
                entry["work_buf"] = bytearray(entry["base_buf"])
                if new_state is not None:
                    new_state, delta_pages, final_pages, _ = parse_wal_incremental(wal_bytes, None)
            work = entry["work_buf"]
            for pgno, enc_page in delta_pages.items():
                target_end = pgno * _PAGE_SIZE
                if target_end > len(work):
                    work.extend(b"\x00" * (target_end - len(work)))
                work[target_end - _PAGE_SIZE : target_end] = decrypt_sqlcipher_page(enc_page, pgno, raw_key, aes_algo)
            if final_pages is not None:
                desired_len = final_pages * _PAGE_SIZE
                if desired_len < len(work):
                    del work[desired_len:]
                elif desired_len > len(work):
                    work.extend(b"\x00" * (desired_len - len(work)))
            entry["wal_state"] = new_state

        entry["wal_sig"] = wal_sig
        entry["stamp"] = (rel_backslash, entry["enc_sig"], wal_sig)
        return bytes(entry["work_buf"]), entry["stamp"]

    def _prepare_disk_db(self, rel_backslash: str, rel_posix: str, enc_file: Path, wal_file: Path, raw_key: bytes, expected_salt: str) -> Path | None:
        """Tier 2 (>32MB message_*.db, up to multi-GB): 4MB streaming chunk decrypt + in-place WAL page patch."""
        from cryptography.hazmat.primitives.ciphers import algorithms

        if not self.cache_dir:
            return None
        out_path = self.cache_dir / rel_posix
        entry = self._disk_dbs.get(rel_backslash)

        for _attempt in range(3):
            try:
                st1 = enc_file.stat()
                wh1 = self._read_wal_header_fast(wal_file)
                wst1 = wal_file.stat() if wal_file.is_file() else None
                wal_bytes = wal_file.read_bytes() if (wst1 and wst1.st_size > 32) else b""
                st2 = enc_file.stat()
                wh2 = self._read_wal_header_fast(wal_file)
            except OSError:
                return out_path if out_path.is_file() else None
            if (st1.st_size, st1.st_mtime_ns) == (st2.st_size, st2.st_mtime_ns) and wh1 == wh2:
                break
        else:
            return out_path if out_path.is_file() else None

        enc_sig = (st2.st_size, st2.st_mtime_ns)
        wal_digest = hashlib.blake2b(wal_bytes, digest_size=16).digest() if wal_bytes else b""
        wal_sig = (len(wal_bytes), wal_digest, wh2)
        if entry and entry["enc_sig"] == enc_sig and entry["wal_sig"] == wal_sig and out_path.is_file():
            return out_path

        aes_algo = algorithms.AES(raw_key)
        chunk_bytes = _STREAM_CHUNK_PAGES * _PAGE_SIZE

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if entry is None or not out_path.is_file():
                # Cold build: stream encrypted DB in 4 MiB chunks (low peak RAM even on 1.5 GB shards)
                tmp = out_path.with_suffix(".tmp")
                chunk_digests: list[bytes] = []
                page_ivs = bytearray()
                pgno = 0
                with enc_file.open("rb") as src, tmp.open("wb") as dst:
                    first_hdr = src.read(16)
                    if len(first_hdr) < 16 or first_hdr.hex() != expected_salt:
                        return None
                    src.seek(0)
                    while True:
                        buf = src.read(chunk_bytes)
                        if not buf:
                            break
                        usable = (len(buf) // _PAGE_SIZE) * _PAGE_SIZE
                        if usable == 0:
                            break
                        mv = memoryview(buf)[:usable]
                        chunk_digests.append(hashlib.blake2b(mv, digest_size=16).digest())
                        out_chunk = bytearray(usable)
                        for off in range(0, usable, _PAGE_SIZE):
                            pgno += 1
                            page = bytes(mv[off : off + _PAGE_SIZE])
                            page_ivs.extend(page[_PAGE_SIZE - _RESERVE : _PAGE_SIZE - _RESERVE + 16])
                            out_chunk[off : off + _PAGE_SIZE] = decrypt_sqlcipher_page(page, pgno, raw_key, aes_algo)
                        dst.write(out_chunk)
                os.replace(tmp, out_path)
                entry = {
                    "enc_sig": enc_sig,
                    "base_pages": pgno,
                    "chunk_digests": chunk_digests,
                    "page_ivs": page_ivs,
                    "dirty_pgnos": set(),
                    "wal_state": None,
                    "wal_sig": None,
                }
                self._disk_dbs[rel_backslash] = entry

            elif entry["enc_sig"] != enc_sig:
                # Checkpoint or main DB growth: restore WAL-dirty pages & patch only changed chunks/pages
                dirty: set[int] = set(entry["dirty_pgnos"])
                new_digests: list[bytes] = []
                new_ivs = bytearray()
                pgno = 0
                with enc_file.open("rb") as src, out_path.open("r+b") as dst:
                    chunk_idx = 0
                    while True:
                        buf = src.read(chunk_bytes)
                        if not buf:
                            break
                        usable = (len(buf) // _PAGE_SIZE) * _PAGE_SIZE
                        if usable == 0:
                            break
                        mv = memoryview(buf)[:usable]
                        dg = hashlib.blake2b(mv, digest_size=16).digest()
                        new_digests.append(dg)
                        old_dg = entry["chunk_digests"][chunk_idx] if chunk_idx < len(entry["chunk_digests"]) else None
                        chunk_changed = dg != old_dg
                        for off in range(0, usable, _PAGE_SIZE):
                            pgno += 1
                            iv = bytes(mv[off + _PAGE_SIZE - _RESERVE : off + _PAGE_SIZE - _RESERVE + 16])
                            new_ivs.extend(iv)
                            iv_off = (pgno - 1) * 16
                            old_iv = (
                                bytes(entry["page_ivs"][iv_off : iv_off + 16])
                                if iv_off + 16 <= len(entry["page_ivs"])
                                else None
                            )
                            if pgno in dirty or (chunk_changed and iv != old_iv):
                                page = bytes(mv[off : off + _PAGE_SIZE])
                                dst.seek((pgno - 1) * _PAGE_SIZE)
                                dst.write(decrypt_sqlcipher_page(page, pgno, raw_key, aes_algo))
                        chunk_idx += 1
                    dst.truncate(pgno * _PAGE_SIZE)
                entry["enc_sig"] = enc_sig
                entry["base_pages"] = pgno
                entry["chunk_digests"] = new_digests
                entry["page_ivs"] = new_ivs
                entry["dirty_pgnos"].clear()
                entry["wal_state"] = None

            # Apply live WAL frames incrementally in place
            if not wal_bytes:
                if entry["dirty_pgnos"]:
                    with enc_file.open("rb") as src, out_path.open("r+b") as dst:
                        for pgno in sorted(entry["dirty_pgnos"]):
                            if pgno <= entry["base_pages"]:
                                src.seek((pgno - 1) * _PAGE_SIZE)
                                page = src.read(_PAGE_SIZE)
                                if len(page) == _PAGE_SIZE:
                                    dst.seek((pgno - 1) * _PAGE_SIZE)
                                    dst.write(decrypt_sqlcipher_page(page, pgno, raw_key, aes_algo))
                        dst.truncate(entry["base_pages"] * _PAGE_SIZE)
                    entry["dirty_pgnos"].clear()
                entry["wal_state"] = None
            else:
                new_state, delta_pages, final_pages, was_reset = parse_wal_incremental(wal_bytes, entry["wal_state"])
                with out_path.open("r+b") as dst:
                    if was_reset and entry["dirty_pgnos"]:
                        with enc_file.open("rb") as src:
                            for pgno in sorted(entry["dirty_pgnos"]):
                                if pgno <= entry["base_pages"]:
                                    src.seek((pgno - 1) * _PAGE_SIZE)
                                    page = src.read(_PAGE_SIZE)
                                    if len(page) == _PAGE_SIZE:
                                        dst.seek((pgno - 1) * _PAGE_SIZE)
                                        dst.write(decrypt_sqlcipher_page(page, pgno, raw_key, aes_algo))
                        entry["dirty_pgnos"].clear()
                        if new_state is not None:
                            new_state, delta_pages, final_pages, _ = parse_wal_incremental(wal_bytes, None)
                    for pgno, enc_page in delta_pages.items():
                        dst.seek((pgno - 1) * _PAGE_SIZE)
                        dst.write(decrypt_sqlcipher_page(enc_page, pgno, raw_key, aes_algo))
                        entry["dirty_pgnos"].add(pgno)
                    if final_pages is not None:
                        dst.truncate(final_pages * _PAGE_SIZE)
                entry["wal_state"] = new_state

            entry["wal_sig"] = wal_sig
            return out_path
        except OSError:
            return out_path if out_path.is_file() else None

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
    ) -> list[dict]:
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
                rows = db.execute(
                    f"""SELECT username, unread_count, summary, last_timestamp,
                               last_msg_locald_id, last_msg_sender, last_sender_display_name
                        FROM SessionTable
                        {where_sql}
                        ORDER BY last_timestamp DESC LIMIT ?""",
                    (max(limit * 2, 100),),
                ).fetchall()
        except (OSError, sqlite3.Error):
            return []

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

        cache_key = (sess_stamp, self._contacts_stamp, limit, include_hidden, include_snapshot_tables)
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
        """Fast table routing hint from snapshot schema to avoid cold-decrypting unreferenced 1.5GB shards."""
        if shard_key in self._shard_meta:
            return table_name in self._shard_meta[shard_key][1]
        if shard_key == newest_shard or not self.snapshot_dir:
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

    def read_messages(self, username: str, limit: int = 45, *, raise_on_error: bool = False) -> list[dict]:
        if not self.configured or not username:
            return []
        contacts = self._load_contacts()
        is_group = username.endswith("@chatroom")
        table_name = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
        collected = []
        shards = self._message_shard_keys()
        newest_shard = shards[0] if shards else ""
        known_shards = self._table_to_shards.get(table_name)
        had_error = False
        opened_any = False

        for shard_key in shards:
            if known_shards and shard_key not in known_shards and shard_key != newest_shard:
                continue
            if not self._snapshot_has_table(shard_key, table_name, newest_shard):
                continue
            try:
                with self._open_db(shard_key) as (db, stamp):
                    opened_any = True
                    tables, id_map, owner_ids = self._get_shard_meta(shard_key, db, stamp)
                    if table_name not in tables:
                        continue
                    db.text_factory = bytes
                    rows = db.execute(
                        f"""SELECT local_id, local_type, sort_seq, real_sender_id, create_time,
                                   status, WCDB_CT_message_content, message_content
                            FROM "{table_name}"
                            ORDER BY sort_seq DESC LIMIT ?""",
                        (limit,),
                    ).fetchall()
                    valid_senders = set(id_map.values())
                    for lid, ltype, sseq, rsid, ctime, status, ct_flag, mc_raw in rows:
                        decoded = self._decompress(int(ct_flag or 0), mc_raw)
                        mine = (rsid in owner_ids) if owner_ids else (int(status or 0) == 2)
                        inline_wxid, formatted = parse_wechat_content(int(ltype or 0), decoded, is_group)
                        if inline_wxid and valid_senders and inline_wxid not in valid_senders and not inline_wxid.startswith("wxid_"):
                            # Guard against stripping legitimate user text containing ':\n'
                            _, formatted = parse_wechat_content(int(ltype or 0), decoded, False)
                            inline_wxid = None
                        sender_wxid = id_map.get(rsid) or inline_wxid or ""
                        if mine:
                            sender_name = "我"
                        elif is_group:
                            sender_name = contacts.get(sender_wxid) or sender_wxid or "群友"
                        else:
                            sender_name = contacts.get(username) or contacts.get(sender_wxid) or username
                        collected.append({
                            "id": f"{shard_key}:{lid}",
                            "sort_key": (int(ctime or 0), int(sseq or 0), int(lid or 0)),
                            "ts": int(ctime or 0),
                            "mine": mine,
                            "sender": sender_name,
                            "text": formatted,
                            "rich_text": formatted,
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

    def build_relationship_dossier(self, username: str, *, title: str = "", meta: dict | None = None) -> dict:
        from datetime import datetime as _dt

        meta = meta or {}
        if not self.configured or not username:
            return {"title": title, "is_group": username.endswith("@chatroom"), "samples": [], "stats_note": ""}
        contacts = self._load_contacts()
        cmeta = self._contact_meta.get(username) or {}
        is_group = username.endswith("@chatroom")
        table_name = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
        shards = self._message_shard_keys()
        newest_shard = shards[0] if shards else ""
        known_shards = self._table_to_shards.get(table_name)

        total_msgs = 0
        my_msgs = 0
        min_ts = 0
        max_ts = 0
        raw_pool = []

        def decode_rows(rows_in, id_map, owner_ids):
            valid_senders = set(id_map.values())
            out_items = []
            for lid, ltype, sseq, rsid, ctime, status, ct_flag, mc_raw in rows_in:
                decoded = self._decompress(int(ct_flag or 0), mc_raw)
                mine = (rsid in owner_ids) if owner_ids else (int(status or 0) == 2)
                inline_wxid, formatted = parse_wechat_content(int(ltype or 0), decoded, is_group)
                if inline_wxid and valid_senders and inline_wxid not in valid_senders and not inline_wxid.startswith("wxid_"):
                    _, formatted = parse_wechat_content(int(ltype or 0), decoded, False)
                    inline_wxid = None
                text = " ".join((formatted or "").splitlines()).strip()
                if not text or text in ("[图片]", "[表情]", "[表情包]", "[语音]", "[视频]"):
                    continue
                sender_wxid = id_map.get(rsid) or inline_wxid or ""
                if mine:
                    speaker = "me"
                elif is_group:
                    speaker = contacts.get(sender_wxid) or sender_wxid or "群友"
                else:
                    speaker = "对方"
                ts_val = int(ctime or 0)
                out_items.append(((ts_val, int(sseq or 0), int(lid or 0)), ts_val, speaker, text[:220]))
            return out_items

        for shard_key in shards:
            if known_shards and shard_key not in known_shards and shard_key != newest_shard:
                continue
            if not self._snapshot_has_table(shard_key, table_name, newest_shard):
                continue
            try:
                with self._open_fast_history_db(shard_key, newest_shard) as (db, stamp):
                    tables, id_map, owner_ids = self._get_shard_meta(shard_key, db, stamp)
                    if table_name not in tables:
                        continue
                    db.text_factory = bytes
                    stat_row = db.execute(
                        f'SELECT count(*), min(create_time), max(create_time) FROM "{table_name}" WHERE create_time > 0'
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
                            f'SELECT count(*) FROM "{table_name}" WHERE real_sender_id IN ({marks})',
                            tuple(owner_ids),
                        ).fetchone()[0]
                    else:
                        my_cnt = db.execute(f'SELECT count(*) FROM "{table_name}" WHERE status=2').fetchone()[0]
                    my_msgs += int(my_cnt or 0)

                    cols = "local_id, local_type, sort_seq, real_sender_id, create_time, status, WCDB_CT_message_content, message_content"
                    recent_r = db.execute(f'SELECT {cols} FROM "{table_name}" ORDER BY sort_seq DESC LIMIT 55').fetchall()
                    early_r = db.execute(f'SELECT {cols} FROM "{table_name}" ORDER BY sort_seq ASC LIMIT 25').fetchall()
                    mid_r = []
                    if shard_cnt > 90:
                        mid_off = shard_cnt // 2
                        mid_r = db.execute(
                            f'SELECT {cols} FROM "{table_name}" ORDER BY sort_seq ASC LIMIT 25 OFFSET ?',
                            (mid_off,),
                        ).fetchall()
                    raw_pool.extend(decode_rows(early_r + mid_r + recent_r, id_map, owner_ids))
            except (OSError, sqlite3.Error):
                continue

        dedup = {}
        for skey, ts_val, speaker, text in raw_pool:
            dedup[skey] = (ts_val, speaker, text)
        ordered = [dedup[k] for k in sorted(dedup)]
        if len(ordered) > 80:
            picked = ordered[:15] + ordered[len(ordered) // 2 - 10 : len(ordered) // 2 + 10] + ordered[-45:]
        else:
            picked = ordered

        samples = [
            f"[{_dt.fromtimestamp(ts).strftime('%Y-%m-%d') if ts > 0 else ''}] {spk}: {txt}"
            for ts, spk, txt in picked
        ]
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
        }
