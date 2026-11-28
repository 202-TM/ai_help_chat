"""QQ & WeChat conversations backed by QQ-Chat-Archive and Moect local databases."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from PySide6.QtCore import QByteArray, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QMessageBox, QScrollArea, QTextBrowser, QVBoxLayout, QWidget,
)
from qfluentwidgets import PlainTextEdit, PrimaryPushButton

from app.chatapps import (
    ARCHIVED_GROUP_CHAT, ARCHIVED_GROUP_SUFFIX, ARCHIVED_PRIVATE_SUFFIX,
    WECHAT_GROUP_SUFFIX, WECHAT_PRIVATE_SUFFIX,
)
from app.wechat_moect import MoectReader

_IMAGE_TAG_RE = re.compile(r"\[图片#(\d+)\]")
_RECENT_DROPDOWN_LIMIT = 40
_CATALOG_LIMIT = 2000


class _OcrBridge(QObject):
    finished = Signal(str)


class _MoectBridge(QObject):
    convs_ready = Signal(list)
    msgs_ready = Signal(str, object, bool)


class _QQLocalBridge(QObject):
    convs_ready = Signal(list, bool)
    msgs_ready = Signal(str, object, bool)


def _populate_search_index(title: str, meta: dict) -> dict:
    platform = str(meta.get("platform") or "qq")
    kind = str(meta.get("kind") or "private")
    dn = str(meta.get("display_name") or "").strip()
    remark = str(meta.get("remark") or "").strip()
    nickname = str(meta.get("nickname") or "").strip()
    alias = str(meta.get("alias") or "").strip()
    pinyin = str(meta.get("pinyin") or "").strip()
    peer_uin = str(meta.get("peer_uin") or "").strip()
    peer = str(meta.get("peer") or "").strip()
    summary = str(meta.get("summary") or "").strip()

    plat_tags = "微信 wx wechat" if platform == "wechat" else "qq 腾讯"
    kind_tags = "群聊 群 group" if kind == "group" else "私聊 单聊 好友 private"
    primary_keys = tuple(
        s.lower()
        for s in dict.fromkeys((dn, remark, nickname, alias, peer_uin))
        if s
    )
    pinyin_tokens = tuple(t.lower() for t in pinyin.split() if t)
    blob_parts = (
        title, dn, remark, nickname, alias, pinyin,
        peer_uin, peer, plat_tags, kind_tags, summary,
    )
    meta["primary_keys"] = primary_keys
    meta["pinyin_tokens"] = pinyin_tokens
    meta["search_blob"] = " ".join(p for p in blob_parts if p).lower()
    return meta


class QQGroupPane(QWidget):
    snapshot_changed = Signal()
    conversation_synced = Signal(str, list, bool)  # (title, rows, has_new_incoming)
    conversations_listed = Signal(list)  # [recent_title, ...] (capped for fast ComboBox)
    catalog_updated = Signal(int)  # total cached conversation count across platforms
    load_failed = Signal(str, str)  # (title, reason)

    def __init__(self, parent=None, archive_config=None):
        super().__init__(parent)
        if archive_config:
            archive_config = Path(archive_config)
        elif os.environ.get("AI_HELP_CHAT_QQ_ARCHIVE_CONFIG"):
            archive_config = Path(os.environ["AI_HELP_CHAT_QQ_ARCHIVE_CONFIG"])
        else:
            bundled = Path(__file__).resolve().parents[1] / "services" / "qq_chat_archive" / "config.json"
            archive_config = bundled if bundled.is_file() else (Path.home() / "Apps" / "QQ-Chat-Archive" / "config.json")
        self.archive_root = archive_config.parent
        self.archive_db_path = self.archive_root / "data" / "archive.sqlite3"

        self.network = QNetworkAccessManager(self)
        self.network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.refresh)

        self.polling = False
        self.sending = False
        self.online = False
        self.archive_online = False
        self.archive_source_online = False
        self._last_autostart_at = -999.0
        self.messages = None
        self.settings = None  # jev_group send settings (optional)
        self.archive_base = None
        self.archive_token = None
        self.account = ""
        self.preview = None

        self._active_title = ARCHIVED_GROUP_CHAT
        self._meta_by_title = {}  # title -> metadata + search index
        self._title_by_scope = {}  # (platform, kind, peer) -> title
        self._cached_msgs = {}  # title -> raw messages list
        self._known_last_id = {}  # title -> last_message_id seen
        self._known_sync_token = {}  # title -> state token (includes recalls & saved images)
        self._fetching_titles = set()
        self._bootstrapped = False
        self._stopping = False
        self._qq_catalog_polling = False
        self._qq_catalog_ticks = 0
        self._qq_local_polling = False
        self._qq_local_stamp = None
        self._qq_store_cls = None
        self._qq_store_checked = False

        self._ocr_cache = {}  # attachment_id -> str
        self._ocr_pending = set()
        self._ocr_engine = None
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq-img-ocr")
        self._ocr_signal = _OcrBridge(self)
        self._ocr_signal.finished.connect(self._on_ocr_done)

        self._qq_local_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq-local-ro")
        self._qq_local_signal = _QQLocalBridge(self)
        self._qq_local_signal.convs_ready.connect(self._on_qq_local_conversations)
        self._qq_local_signal.msgs_ready.connect(self._on_qq_local_messages)

        self.moect = MoectReader()
        self._moect_polling = False
        self._moect_bootstrapped = False
        self._moect_catalog_loaded = False
        self._moect_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wx-moect")
        self._moect_signal = _MoectBridge(self)
        self._moect_signal.convs_ready.connect(self._on_moect_conversations)
        self._moect_signal.msgs_ready.connect(self._on_moect_messages)

        self.status = QLabel("正在连接 QQ 归档…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.history = QTextBrowser()
        self.history.setAccessibleName("QQ 归档聊天记录")
        self.history.setMinimumHeight(210)
        self.history.setOpenLinks(False)
        self.history.anchorClicked.connect(self.open_image)

        self.send_box = QWidget()
        send_layout = QVBoxLayout(self.send_box)
        send_layout.setContentsMargins(0, 0, 0, 0)
        send_layout.setSpacing(6)
        self.editor = PlainTextEdit()
        self.editor.setAccessibleName("群消息正文")
        self.editor.setPlaceholderText("输入要发到群里的文字")
        self.editor.setMinimumHeight(64)
        self.editor.setMaximumHeight(100)
        self.editor.textChanged.connect(self.update_send_button)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.send_button = PrimaryPushButton("发送到群")
        self.send_button.clicked.connect(self.confirm_send)
        self.send_button.setEnabled(False)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.send_button)
        send_layout.addWidget(self.editor)
        send_layout.addWidget(self.feedback)
        send_layout.addLayout(actions)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.status)
        layout.addWidget(self.history, 1)
        layout.addWidget(self.send_box)

        try:
            config = json.loads(archive_config.read_text(encoding="utf-8-sig"))
            self.account = str(config.get("account") or "")
            arch_port = int(config.get("port") or 0)
            ui_token = str(config.get("ui_token") or "")
            if 1 <= arch_port <= 65535 and ui_token:
                self.archive_base = f"http://127.0.0.1:{arch_port}"
                self.archive_token = ui_token
            group = config.get("jev_group")
            if isinstance(group, dict):
                port = int(group.get("port") or 0)
                if 1 <= port <= 65535 and group.get("token") and str(group.get("id", "")).isdigit():
                    self.settings = group
                    self.base = f"http://127.0.0.1:{port}/api/jev-group"
                    scope = ("qq", "group", str(group["id"]))
                    self._title_by_scope[scope] = ARCHIVED_GROUP_CHAT
                    self._meta_by_title[ARCHIVED_GROUP_CHAT] = _populate_search_index(ARCHIVED_GROUP_CHAT, {
                        "platform": "qq", "kind": "group", "peer": str(group["id"]),
                        "peer_uin": str(group["id"]), "display_name": str(group.get("name") or "置顶群聊"),
                        "can_send": True,
                    })
        except (OSError, ValueError, TypeError, KeyError):
            pass

        if not self.configured:
            self.status.setText("尚未检测到 QQ 归档或 Moect 微信数据。")

    @property
    def configured(self) -> bool:
        return bool(self.archive_base or self.settings or self.archive_db_path.is_file() or self.moect.configured)

    def is_loading(self, title: str) -> bool:
        return bool(title and title in self._fetching_titles)

    def catalog_count(self) -> int:
        return len(self._meta_by_title)

    def force_refresh_catalog(self):
        self._qq_catalog_ticks = 0
        self._qq_local_stamp = None
        self._moect_catalog_loaded = False
        self.moect._sessions_cache = None
        self.refresh()
        active_meta = self._meta_by_title.get(self._active_title, {})
        if active_meta.get("platform") == "qq" and self.archive_online:
            self._fetch_conversation_messages(self._active_title, sync_live=True)

    def build_relationship_dossier(self, title: str) -> dict:
        """Read multi-epoch historical messages & statistics from local WeChat/QQ DB for AI relationship summary."""
        meta = dict(self._meta_by_title.get(title) or {})
        platform = meta.get("platform")
        is_group = (meta.get("kind") == "group")
        if platform == "wechat":
            return self.moect.build_relationship_dossier(str(meta.get("peer") or ""), title=title, meta=meta)

        total_msgs = 0
        my_msgs = 0
        min_ts = 0
        max_ts = 0
        samples = []
        kind = str(meta.get("kind") or "private")
        peer = str(meta.get("peer") or "")
        acct = self.account or None

        if peer and self.archive_db_path.is_file():
            try:
                with contextlib.closing(sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=5)) as db:
                    db.row_factory = sqlite3.Row
                    where = "kind=? AND peer=? AND revoked=0"
                    params = [kind, peer]
                    if acct:
                        where = "account=? AND " + where
                        params = [acct, kind, peer]
                    stat_row = db.execute(
                        f"SELECT count(*), min(ts), max(ts) FROM messages WHERE {where}",
                        params,
                    ).fetchone()
                    total_msgs = int(stat_row[0] or 0) if stat_row else 0
                    min_ts = int(stat_row[1] or 0) if stat_row else 0
                    max_ts = int(stat_row[2] or 0) if stat_row else 0
                    if total_msgs > 0 and self.account:
                        my_msgs = int(db.execute(
                            f"SELECT count(*) FROM messages WHERE {where} AND sender_uin=?",
                            [*params, self.account],
                        ).fetchone()[0] or 0)

                    base_sql = f"""SELECT m.id, m.ts, m.sender_uin, m.text,
                                   coalesce(nullif(m.sender_name,''), nullif(p.remark,''), p.nickname, m.sender_uin) display_sender
                                   FROM messages m LEFT JOIN contacts p ON p.uid=m.sender
                                   WHERE {where} AND trim(m.text) != ''"""
                    early_r = db.execute(f"{base_sql} ORDER BY m.ts ASC, m.id ASC LIMIT 22", params).fetchall()
                    recent_r = db.execute(f"{base_sql} ORDER BY m.ts DESC, m.id DESC LIMIT 55", params).fetchall()
                    mid_r = []
                    if total_msgs > 90:
                        mid_r = db.execute(
                            f"{base_sql} ORDER BY m.ts ASC, m.id ASC LIMIT 25 OFFSET ?",
                            [*params, total_msgs // 2],
                        ).fetchall()
                    dedup = {}
                    for r in early_r + mid_r + list(reversed(recent_r)):
                        txt = " ".join(str(r["text"] or "").splitlines()).strip()
                        if not txt or txt in ("[图片]", "[表情]", "[动画表情]", "[语音]"):
                            continue
                        mine = bool(self.account and str(r["sender_uin"] or "") == self.account)
                        spk = "me" if mine else (str(r["display_sender"] or "群友") if is_group else "对方")
                        ts_val = int(r["ts"] or 0)
                        dedup[int(r["id"])] = (ts_val, spk, txt[:220])
                    ordered = [dedup[k] for k in sorted(dedup, key=lambda k: (dedup[k][0], k))]
                    if len(ordered) > 80:
                        picked = ordered[:15] + ordered[len(ordered) // 2 - 10 : len(ordered) // 2 + 10] + ordered[-45:]
                    else:
                        picked = ordered
                    samples = [
                        f"[{datetime.fromtimestamp(ts).strftime('%Y-%m-%d') if ts > 0 else ''}] {spk}: {txt}"
                        for ts, spk, txt in picked
                    ]
            except (OSError, sqlite3.Error):
                pass

        if not samples:
            cached = self._cached_msgs.get(title) or []
            total_msgs = max(total_msgs, len(cached))
            my_msgs = max(my_msgs, sum(1 for m in cached if m.get("mine")))
            for m in cached[-60:]:
                txt = self._format_row_text(m)
                if not txt:
                    continue
                spk = "me" if m.get("mine") else (str(m.get("sender") or "群友") if is_group else "对方")
                ts_val = int(m.get("ts") or 0)
                if ts_val > 0:
                    min_ts = ts_val if min_ts == 0 else min(min_ts, ts_val)
                    max_ts = max(max_ts, ts_val)
                samples.append(f"[{datetime.fromtimestamp(ts_val).strftime('%Y-%m-%d') if ts_val > 0 else ''}] {spk}: {txt[:220]}")

        stats_note = ""
        if total_msgs > 0:
            d1 = datetime.fromtimestamp(min_ts).strftime("%Y-%m-%d") if min_ts > 0 else "未知"
            d2 = datetime.fromtimestamp(max_ts).strftime("%Y-%m-%d") if max_ts > 0 else "未知"
            pct = round(my_msgs * 100 / total_msgs)
            stats_note = f"共 {total_msgs} 条历史消息（{d1} 至 {d2}），我发出 {my_msgs} 条（{pct}%）"

        return {
            "title": title,
            "display_name": str(meta.get("display_name") or title),
            "remark": str(meta.get("remark") or ""),
            "nickname": str(meta.get("nickname") or ""),
            "is_group": is_group,
            "total_messages": total_msgs,
            "my_messages": my_msgs,
            "stats_note": stats_note,
            "samples": samples,
        }

    def search_conversations(self, query: str = "", limit: int = 30) -> list[dict]:
        """Search all cached QQ + WeChat conversations in memory with multi-keyword & pinyin ranking."""
        q = " ".join((query or "").strip().lower().split())
        tokens = q.split() if q else []
        scored = []
        for title, meta in self._meta_by_title.items():
            if "search_blob" not in meta:
                _populate_search_index(title, meta)
            last_ts = int(meta.get("last_ts") or 0)
            dn = str(meta.get("display_name") or title)
            if not tokens:
                scored.append((0, -last_ts, len(dn), title, meta))
                continue
            blob = meta["search_blob"]
            if not all(tok in blob for tok in tokens):
                continue
            first = tokens[0]
            pkeys = meta.get("primary_keys") or ()
            ptoks = meta.get("pinyin_tokens") or ()
            if q in pkeys or q in ptoks:
                tier = 0
            elif any(k.startswith(first) for k in pkeys) or any(p.startswith(first) for p in ptoks):
                tier = 1
            elif any(first in k for k in pkeys) or first in title.lower():
                tier = 2
            else:
                tier = 3
            scored.append((tier, -last_ts, len(dn), title, meta))

        scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        out = []
        for _, _, _, title, meta in scored[: max(1, limit)]:
            out.append({
                "title": title,
                "display_name": str(meta.get("display_name") or title),
                "platform": str(meta.get("platform") or "qq"),
                "kind": str(meta.get("kind") or "private"),
                "peer_uin": str(meta.get("peer_uin") or meta.get("peer") or ""),
                "last_ts": int(meta.get("last_ts") or 0),
                "summary": str(meta.get("summary") or ""),
            })
        return out

    def start_background_sync(self):
        if self.configured and not self.timer.isActive():
            self.refresh()
            self.timer.start()

    def set_active_chat(self, title: str):
        if not title or title not in self._meta_by_title:
            return
        self._active_title = title
        meta = self._meta_by_title[title]
        self.send_box.setVisible(bool(meta.get("can_send") and self.settings))
        cached = self._cached_msgs.get(title)
        if cached is not None:
            self.render_messages(cached, meta)
            if meta.get("platform") == "qq" and self.archive_online:
                self._fetch_conversation_messages(title, sync_live=True)
        else:
            self.messages = None
            self.history.clear()
            self.status.setText(f"正在读取「{meta['display_name']}」的消息…")
            self._fetch_conversation_messages(title, sync_live=True)

    def match_window_title(self, win_title: str, proc_name: str = "") -> str | None:
        """Match a foreground QQ/WeChat window title against known archived conversations."""
        clean = re.sub(r"\s*[（(]\d+[)）]\s*$", "", (win_title or "").strip())
        if not clean or clean in ("QQ", "腾讯QQ", "微信", "WeChat", "图片查看器"):
            return None
        proc = (proc_name or "").strip().lower()
        target_platform = None
        if proc:
            if proc == "qq.exe":
                target_platform = "qq"
            elif proc in ("weixin.exe", "wechat.exe", "wechatappex.exe"):
                target_platform = "wechat"
            else:
                return None

        best_score = (0, 0, -1)
        best_title = None
        for title, meta in self._meta_by_title.items():
            if target_platform and meta.get("platform") != target_platform:
                continue
            dn = (meta.get("display_name") or "").strip()
            if not dn:
                continue
            ts = int(meta.get("last_ts") or 0)
            if dn == clean:
                score = (2, len(dn), ts)
            elif len(dn) >= 2 and (
                clean.startswith(dn + " ")
                or clean.startswith(dn + "（")
                or clean.startswith(dn + "(")
                or clean.startswith(dn + " -")
            ):
                score = (1, len(dn), ts)
            else:
                continue
            if score > best_score:
                best_score = score
                best_title = title
        return best_title

    def shutdown(self):
        """Stop timers, cancel background pools, and clean up Moect cache."""
        if self._stopping:
            return
        self._stopping = True
        self.timer.stop()
        self._ocr_pool.shutdown(wait=False, cancel_futures=True)
        self._moect_pool.shutdown(wait=False, cancel_futures=True)
        self._qq_local_pool.shutdown(wait=False, cancel_futures=True)
        self.moect.close()

    def showEvent(self, event):
        super().showEvent(event)
        self.start_background_sync()

    def hideEvent(self, event):
        if self.preview is not None:
            self.preview.hide()
        super().hideEvent(event)

    def _http(self, url: str, token: str, callback, payload=None):
        request = QNetworkRequest(QUrl(url))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setRawHeader(b"Authorization", b"Bearer " + token.encode("ascii"))
        if payload is None:
            request.setTransferTimeout(5000)
            reply = self.network.get(request)
        else:
            request.setTransferTimeout(40000)
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            reply = self.network.post(request, QByteArray(json.dumps(payload).encode("utf-8")))

        def finished():
            code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            data = reply.readAll()
            reply.deleteLater()
            callback(code, data)

        reply.finished.connect(finished)

    def request(self, path, callback, payload=None):
        if not self.settings:
            callback(503, QByteArray())
            return
        self._http(self.base + path, self.settings["token"], callback, payload)

    def refresh(self):
        if not self.configured or self._stopping:
            return
        if self.moect.configured and not self._moect_polling:
            self._moect_polling = True
            need_snap = not self._moect_catalog_loaded
            self._moect_pool.submit(self._poll_moect_worker, need_snap)
        if self.polling:
            return
        if self.archive_base:
            self.polling = True
            self._http(
                f"{self.archive_base}/api/conversations?limit=30&account_only=1&with_latest=1",
                self.archive_token,
                self._on_conversations_polled,
            )
            if not self._qq_catalog_polling and self._qq_catalog_ticks <= 0:
                self._qq_catalog_polling = True
                self._qq_catalog_ticks = 40
                self._http(
                    f"{self.archive_base}/api/conversations?limit={_CATALOG_LIMIT}&account_only=1",
                    self.archive_token,
                    self._on_qq_catalog_polled,
                )
            else:
                self._qq_catalog_ticks -= 1
            if self.settings and self._active_title == ARCHIVED_GROUP_CHAT:
                self._http(f"http://127.0.0.1:{self.settings['port']}/health", self.settings["token"], self._on_bridge_health)
            if self.archive_online and not self.archive_source_online:
                self._http(f"{self.archive_base}/health", self.archive_token, self._on_archive_health)
        elif self.archive_db_path.is_file():
            self._schedule_qq_local_poll()
        elif self.settings:
            self.polling = True
            self.request("", self.refreshed)

    def _poll_moect_worker(self, include_snapshot: bool = False):
        try:
            convs = self.moect.list_conversations(
                _CATALOG_LIMIT,
                include_hidden=True,
                include_snapshot_tables=include_snapshot,
            )
        except Exception:
            convs = []
        if not self._stopping:
            self._moect_signal.convs_ready.emit(convs)

    def _load_qq_store_cls(self):
        if self._qq_store_checked:
            return self._qq_store_cls
        self._qq_store_checked = True
        store_file = self.archive_root / "store.py"
        model_file = self.archive_root / "model.py"
        if not store_file.is_file() or not model_file.is_file():
            return None
        saved_model = sys.modules.get("model")
        try:
            mspec = importlib.util.spec_from_file_location("_qq_archive_model", model_file)
            mmod = importlib.util.module_from_spec(mspec)
            mspec.loader.exec_module(mmod)
            sys.modules["model"] = mmod
            sspec = importlib.util.spec_from_file_location("_qq_archive_store", store_file)
            smod = importlib.util.module_from_spec(sspec)
            sspec.loader.exec_module(smod)
            self._qq_store_cls = getattr(smod, "Store", None)
        except Exception:
            self._qq_store_cls = None
        finally:
            if saved_model is None:
                sys.modules.pop("model", None)
            else:
                sys.modules["model"] = saved_model
        return self._qq_store_cls

    def _qq_db_stamp(self):
        try:
            if not self.archive_db_path.is_file():
                return None
            st = self.archive_db_path.stat()
            wal = Path(str(self.archive_db_path) + "-wal")
            wst = wal.stat() if wal.is_file() else None
            return (st.st_mtime_ns, st.st_size, wst.st_mtime_ns if wst else 0, wst.st_size if wst else 0)
        except OSError:
            return None

    def _schedule_qq_local_poll(self):
        if self._qq_local_polling or self._stopping or not self.archive_db_path.is_file():
            return
        stamp = self._qq_db_stamp()
        if stamp is None or stamp == self._qq_local_stamp:
            return
        self._qq_local_polling = True
        self._qq_local_pool.submit(self._poll_qq_local_worker, stamp)

    def _poll_qq_local_worker(self, stamp):
        if self._stopping:
            return
        rows = []
        store_cls = self._load_qq_store_cls()
        acct = self.account or None
        try:
            if store_cls is not None:
                store = store_cls(self.archive_db_path, read_only=True)
                try:
                    top_hot = {
                        (c["kind"], str(c["peer"])): c
                        for c in store.conversations(limit=30, account=acct, with_latest=True)
                    }
                    all_convs = store.conversations(limit=_CATALOG_LIMIT, account=acct, with_latest=False)
                    for c in all_convs:
                        hot = top_hot.get((c["kind"], str(c["peer"])))
                        if hot:
                            c.update(hot)
                    rows = all_convs
                finally:
                    store.close()
            else:
                with contextlib.closing(sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=5)) as db:
                    db.row_factory = sqlite3.Row
                    sql = """SELECT c.*, coalesce(p.remark,'') remark, coalesce(p.nickname,'') nickname,
                             coalesce(nullif(c.title,''), nullif(p.remark,''), p.nickname, c.peer_uin) display_name
                             FROM conversations c LEFT JOIN contacts p ON c.peer=p.uid"""
                    params = []
                    if acct:
                        sql += " WHERE c.account=?"
                        params.append(acct)
                    sql += " ORDER BY c.last_ts DESC LIMIT ?"
                    params.append(_CATALOG_LIMIT)
                    rows = [dict(r) for r in db.execute(sql, params)]
        except Exception:
            rows = []
        if rows:
            self._qq_local_stamp = stamp
        if not self._stopping:
            self._qq_local_signal.convs_ready.emit(rows, True)

    def _emit_merged_titles(self):
        items = sorted(
            self._meta_by_title.items(),
            key=lambda kv: int(kv[1].get("last_ts") or 0),
            reverse=True,
        )
        ordered = [t for t, _ in items[:_RECENT_DROPDOWN_LIMIT]]
        if ARCHIVED_GROUP_CHAT in self._meta_by_title and ARCHIVED_GROUP_CHAT not in ordered:
            ordered.insert(0, ARCHIVED_GROUP_CHAT)
        self.catalog_updated.emit(len(self._meta_by_title))
        if ordered:
            self.conversations_listed.emit(ordered)

    def _on_bridge_health(self, code, data):
        if code == 200:
            try:
                body = json.loads(bytes(data))
                self.online = bool(body.get("source_connected"))
                self.update_send_button()
            except ValueError:
                pass

    def _on_archive_health(self, code, data):
        if code != 200:
            return
        try:
            body = json.loads(bytes(data))
        except ValueError:
            return
        connected = bool(body.get("source_connected"))
        was_connected = self.archive_source_online
        self.archive_source_online = connected
        if connected and not was_connected:
            meta = self._meta_by_title.get(self._active_title, {})
            if meta.get("platform") == "qq":
                self._fetch_conversation_messages(self._active_title, sync_live=True)

    def _ensure_archive_service_running(self):
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or self._stopping or not self.archive_base:
            return
        now = time.monotonic()
        if now - self._last_autostart_at < 30.0:
            return
        py_exe = self.archive_root / ".venv" / "Scripts" / "python.exe"
        arch_script = self.archive_root / "archive.py"
        if not py_exe.is_file() or not arch_script.is_file():
            return
        self._last_autostart_at = now
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        try:
            out_log = (self.archive_root / "service.stdout.log").open("ab")
            err_log = (self.archive_root / "service.stderr.log").open("ab")
            proc = subprocess.Popen(
                [str(py_exe), "-B", "-u", "archive.py", "serve"],
                cwd=str(self.archive_root),
                stdout=out_log,
                stderr=err_log,
                creationflags=flags,
            )
            out_log.close()
            err_log.close()
            with contextlib.suppress(OSError):
                (self.archive_root / "service.pid").write_text(str(proc.pid), encoding="utf-8")
            bridge_script = self.archive_root / "group_bridge.py"
            if self.settings and bridge_script.is_file():
                b_out = (self.archive_root / "group-bridge.stdout.log").open("ab")
                b_err = (self.archive_root / "group-bridge.stderr.log").open("ab")
                subprocess.Popen(
                    [str(py_exe), "-B", "-u", "group_bridge.py"],
                    cwd=str(self.archive_root),
                    stdout=b_out,
                    stderr=b_err,
                    creationflags=flags,
                )
                b_out.close()
                b_err.close()
        except OSError:
            pass

    def _assign_title(self, conv: dict, platform: str = "qq") -> str:
        scope = (platform, conv["kind"], str(conv["peer"]))
        if scope in self._title_by_scope:
            return self._title_by_scope[scope]
        if platform == "qq" and self.settings and conv["kind"] == "group" and str(conv.get("peer_uin")) == str(self.settings["id"]):
            self._title_by_scope[scope] = ARCHIVED_GROUP_CHAT
            return ARCHIVED_GROUP_CHAT
        raw_name = " ".join(str(conv.get("display_name") or conv.get("peer_uin") or conv.get("peer") or "会话").split()).strip()[:36]
        if platform == "wechat":
            suffix = WECHAT_GROUP_SUFFIX if conv["kind"] == "group" else WECHAT_PRIVATE_SUFFIX
        else:
            suffix = ARCHIVED_GROUP_SUFFIX if conv["kind"] == "group" else ARCHIVED_PRIVATE_SUFFIX
        candidate = f"{raw_name}{suffix}"
        if candidate in self._meta_by_title:
            peer_id = str(conv.get("peer_uin") or conv.get("peer") or "")
            tail = peer_id[-4:]
            candidate = f"{raw_name}({tail}){suffix}"
            idx = 2
            while candidate in self._meta_by_title:
                candidate = f"{raw_name}({peer_id[-6:] or idx}){suffix}"
                if candidate in self._meta_by_title:
                    candidate = f"{raw_name}({tail}-{idx}){suffix}"
                idx += 1
        self._title_by_scope[scope] = candidate
        return candidate

    def _on_moect_conversations(self, rows: list):
        self._moect_polling = False
        if not rows:
            return
        self._moect_catalog_loaded = True
        first_boot = not self._moect_bootstrapped
        to_fetch = []
        for conv in rows:
            if not isinstance(conv, dict) or conv.get("kind") not in ("group", "private"):
                continue
            title = self._assign_title(conv, platform="wechat")
            meta = self._meta_by_title.get(title, {})
            meta.update({
                "platform": "wechat",
                "kind": conv["kind"],
                "peer": str(conv["peer"]),
                "peer_uin": str(conv["peer"]),
                "display_name": str(conv.get("display_name") or conv["peer"]),
                "remark": str(conv.get("remark") or meta.get("remark") or ""),
                "nickname": str(conv.get("nickname") or meta.get("nickname") or ""),
                "alias": str(conv.get("alias") or meta.get("alias") or ""),
                "pinyin": str(conv.get("pinyin") or meta.get("pinyin") or ""),
                "summary": str(conv.get("summary") or meta.get("summary") or ""),
                "last_ts": int(conv.get("last_ts") or 0),
                "can_send": False,
            })
            _populate_search_index(title, meta)
            self._meta_by_title[title] = meta
            last_id = conv.get("last_message_id")
            prev_id = self._known_last_id.get(title)
            self._known_last_id[title] = last_id
            from_other = bool(conv.get("from_other"))
            if title == self._active_title and (title not in self._cached_msgs or last_id != prev_id):
                to_fetch.append((title, not first_boot and prev_id is not None and last_id != prev_id and from_other))
            elif not first_boot and last_id is not None and last_id != prev_id and from_other:
                to_fetch.append((title, True))

        self._moect_bootstrapped = True
        self._emit_merged_titles()
        for title, incoming in to_fetch:
            self._fetch_conversation_messages(title, incoming=incoming)

    def _ingest_qq_catalog_only(self, rows: list):
        changed = False
        for conv in rows:
            if not isinstance(conv, dict) or conv.get("kind") not in ("group", "private"):
                continue
            title = self._assign_title(conv, platform="qq")
            can_send = bool(self.settings and title == ARCHIVED_GROUP_CHAT)
            meta = self._meta_by_title.get(title, {})
            meta.update({
                "platform": "qq",
                "kind": conv["kind"],
                "peer": str(conv["peer"]),
                "peer_uin": str(conv.get("peer_uin") or conv["peer"]),
                "display_name": str(conv.get("display_name") or conv.get("peer_uin") or title),
                "remark": str(conv.get("remark") or meta.get("remark") or ""),
                "nickname": str(conv.get("nickname") or meta.get("nickname") or ""),
                "summary": str(conv.get("last_text") or meta.get("summary") or ""),
                "last_ts": int(conv.get("last_ts") or meta.get("last_ts") or 0),
                "can_send": can_send,
            })
            _populate_search_index(title, meta)
            self._meta_by_title[title] = meta
            changed = True
        if changed:
            self._emit_merged_titles()

    def _on_qq_catalog_polled(self, code, data):
        self._qq_catalog_polling = False
        if code != 200:
            self._qq_catalog_ticks = min(self._qq_catalog_ticks, 4)
            return
        try:
            rows = json.loads(bytes(data))
        except ValueError:
            return
        if isinstance(rows, list):
            self._ingest_qq_catalog_only(rows)

    def _on_qq_local_conversations(self, rows: list, _from_local: bool):
        self._qq_local_polling = False
        if not rows:
            return
        self._ingest_qq_rows_with_latest(rows)

    def _ingest_qq_rows_with_latest(self, rows: list):
        to_fetch = []
        first_boot = not self._bootstrapped

        for conv in rows:
            if not isinstance(conv, dict) or conv.get("kind") not in ("group", "private"):
                continue
            title = self._assign_title(conv, platform="qq")
            can_send = bool(self.settings and title == ARCHIVED_GROUP_CHAT)
            meta = self._meta_by_title.get(title, {})
            meta.update({
                "platform": "qq",
                "kind": conv["kind"],
                "peer": str(conv["peer"]),
                "peer_uin": str(conv.get("peer_uin") or conv["peer"]),
                "display_name": str(conv.get("display_name") or conv.get("peer_uin") or title),
                "remark": str(conv.get("remark") or meta.get("remark") or ""),
                "nickname": str(conv.get("nickname") or meta.get("nickname") or ""),
                "summary": str(conv.get("last_text") or meta.get("summary") or ""),
                "last_ts": int(conv.get("last_ts") or 0),
                "can_send": can_send,
            })
            _populate_search_index(title, meta)
            self._meta_by_title[title] = meta

            if "last_message_id" not in conv:
                if title == self._active_title and title not in self._cached_msgs:
                    to_fetch.append((title, False))
                continue

            last_id = conv.get("last_message_id")
            sync_tok = conv.get("sync_token") or last_id
            prev_id = self._known_last_id.get(title)
            prev_tok = self._known_sync_token.get(title)
            self._known_last_id[title] = last_id
            self._known_sync_token[title] = sync_tok
            from_other = str(conv.get("last_sender_uin") or "") not in ("", self.account)
            new_msg = bool(not first_boot and prev_id is not None and last_id is not None and last_id != prev_id)
            tok_changed = sync_tok != prev_tok
            has_pending_img = any(
                img.get("state") == "pending"
                for m in (self._cached_msgs.get(title) or [])[-8:]
                for img in (m.get("images") or [])
            ) if title == self._active_title else False

            if title == self._active_title and (title not in self._cached_msgs or tok_changed or has_pending_img):
                to_fetch.append((title, new_msg and from_other))
            elif new_msg and from_other:
                to_fetch.append((title, True))
            elif not first_boot and tok_changed and title in self._cached_msgs:
                to_fetch.append((title, False))

        self._bootstrapped = True
        self._emit_merged_titles()

        for title, incoming in to_fetch:
            self._fetch_conversation_messages(title, incoming=incoming)

    def _on_conversations_polled(self, code, data):
        self.polling = False
        rows = None
        if code == 200:
            try:
                rows = json.loads(bytes(data))
            except ValueError:
                rows = None
        if not isinstance(rows, list):
            was_online = self.archive_online
            self.archive_online = False
            self.archive_source_online = False
            if was_online:
                self._qq_catalog_ticks = 0
            self._ensure_archive_service_running()
            if self.archive_db_path.is_file():
                self._schedule_qq_local_poll()
                return
            if self.settings:
                self.request("", self.refreshed)
                return
            if not self.moect.configured:
                self.status.setText("归档服务暂不可用，正在重连…")
            return

        was_online = self.archive_online
        if not was_online and not self._qq_catalog_polling:
            self._qq_catalog_ticks = 0
        self.archive_online = True
        self._ingest_qq_rows_with_latest(rows)
        if not was_online:
            self._http(f"{self.archive_base}/health", self.archive_token, self._on_archive_health)

    def _normalize_qq_rows(self, raw_rows: list) -> list[dict]:
        normalized = []
        for row in reversed(raw_rows):
            revoked = bool(row.get("revoked"))
            normalized.append({
                "id": row["id"],
                "ts": row["ts"],
                "mine": str(row.get("sender_uin") or "") == self.account,
                "sender": str(row.get("display_sender") or row.get("sender_name") or row.get("sender_uin") or "对方"),
                "text": "[已撤回]" if revoked else str(row.get("text") or ""),
                "rich_text": "[已撤回]" if revoked else str(row.get("rich_text") or row.get("text") or ""),
                "images": [] if revoked else list(row.get("images") or []),
            })
        return normalized

    def _apply_fetched_qq_messages(self, title: str, normalized: list[dict], incoming: bool):
        meta = self._meta_by_title.get(title)
        if not meta:
            return
        old = self._cached_msgs.get(title)
        self._cached_msgs[title] = normalized
        self._schedule_image_ocr(title, normalized[-12:])
        if title == self._active_title:
            self.render_messages(normalized, meta)
        if old != normalized:
            rows = self.transcript_for(title)
            self.conversation_synced.emit(title, rows, incoming)
            if title == ARCHIVED_GROUP_CHAT:
                self.snapshot_changed.emit()

    def _fetch_qq_local_msgs_worker(self, title: str, kind: str, peer: str, incoming: bool):
        if self._stopping:
            return
        normalized = None
        store_cls = self._load_qq_store_cls()
        acct = self.account or None
        try:
            if store_cls is not None:
                store = store_cls(self.archive_db_path, read_only=True)
                try:
                    res = store.messages(kind=kind, peer=peer, limit=45, account=acct)
                    raw_rows = res.get("messages", []) if isinstance(res, dict) else list(res or [])
                    normalized = self._normalize_qq_rows(raw_rows)
                finally:
                    store.close()
            else:
                with contextlib.closing(sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=5)) as db:
                    db.row_factory = sqlite3.Row
                    sql = """SELECT m.id, m.ts, m.sender_uin, m.sender_name, m.text, m.revoked,
                             coalesce(nullif(m.sender_name,''), nullif(p.remark,''), p.nickname, m.sender_uin) display_sender
                             FROM messages m LEFT JOIN contacts p ON p.uid=m.sender
                             WHERE m.kind=? AND m.peer=?"""
                    params = [kind, peer]
                    if acct:
                        sql += " AND m.account=?"
                        params.append(acct)
                    sql += " ORDER BY m.ts DESC, m.id DESC LIMIT 45"
                    raw_rows = [dict(r) for r in db.execute(sql, params)]
                    normalized = self._normalize_qq_rows(raw_rows)
        except Exception:
            normalized = None
        if not self._stopping:
            self._qq_local_signal.msgs_ready.emit(title, normalized, incoming)

    def _on_qq_local_messages(self, title: str, normalized, incoming: bool):
        self._fetching_titles.discard(title)
        if normalized is None:
            if title == self._active_title and title not in self._cached_msgs:
                self.status.setText("读取本地 QQ 归档暂忙，稍后重试…")
            self.load_failed.emit(title, "读取本地 QQ 归档失败")
            return
        self._apply_fetched_qq_messages(title, normalized, incoming)

    def _fetch_conversation_messages(self, title: str, incoming: bool = False, sync_live: bool = False):
        if title in self._fetching_titles:
            return
        meta = self._meta_by_title.get(title)
        if not meta:
            return
        if meta.get("platform") == "wechat":
            self._fetching_titles.add(title)
            self._moect_pool.submit(self._fetch_moect_msgs_worker, title, meta["peer"], incoming)
            return
        if not self.archive_base or (not self.archive_online and self.archive_db_path.is_file()):
            if self.archive_db_path.is_file():
                self._fetching_titles.add(title)
                self._qq_local_pool.submit(self._fetch_qq_local_msgs_worker, title, meta["kind"], meta["peer"], incoming)
            else:
                self.load_failed.emit(title, "未检测到可用的 QQ 归档数据")
            return
        self._fetching_titles.add(title)
        kind = meta["kind"]
        peer = QUrl.toPercentEncoding(meta["peer"]).data().decode("ascii")
        extra = "&sync_live=1" if sync_live else ""
        url = f"{self.archive_base}/api/messages?kind={kind}&peer={peer}&account_only=1&limit=45{extra}"

        def done(code, data):
            if code != 200:
                if self.archive_db_path.is_file():
                    self._qq_local_pool.submit(self._fetch_qq_local_msgs_worker, title, meta["kind"], meta["peer"], incoming)
                else:
                    self._fetching_titles.discard(title)
                    self.load_failed.emit(title, "QQ 归档服务暂不可用")
                return
            self._fetching_titles.discard(title)
            try:
                raw_rows = json.loads(bytes(data))
            except ValueError:
                self.load_failed.emit(title, "QQ 归档返回格式异常")
                return
            if not isinstance(raw_rows, list):
                self.load_failed.emit(title, "QQ 归档返回数据异常")
                return
            normalized = self._normalize_qq_rows(raw_rows)
            self._apply_fetched_qq_messages(title, normalized, incoming)

        self._http(url, self.archive_token, done)

    def _fetch_moect_msgs_worker(self, title: str, peer: str, incoming: bool):
        if self._stopping:
            return
        try:
            msgs = self.moect.read_messages(peer, 45, raise_on_error=True)
        except Exception:
            msgs = None
        if not self._stopping:
            self._moect_signal.msgs_ready.emit(title, msgs, incoming)

    def _on_moect_messages(self, title: str, normalized, incoming: bool):
        self._fetching_titles.discard(title)
        if normalized is None:
            if title == self._active_title and title not in self._cached_msgs:
                self.status.setText("读取微信消息暂忙，稍后自动重试…")
            self.load_failed.emit(title, "读取微信消息暂忙，请稍后重试")
            return
        meta = self._meta_by_title.get(title)
        if not meta:
            return
        old = self._cached_msgs.get(title)
        self._cached_msgs[title] = normalized
        if title == self._active_title:
            self.render_messages(normalized, meta)
        if old != normalized:
            rows = self.transcript_for(title)
            self.conversation_synced.emit(title, rows, incoming)

    def _schedule_image_ocr(self, title: str, recent_messages: list):
        candidates = []
        for msg in recent_messages:
            for img in msg.get("images") or []:
                aid = img.get("id")
                rel = img.get("relative_path")
                if (aid and rel and img.get("state") == "saved" and not img.get("is_sticker")
                        and aid not in self._ocr_cache and aid not in self._ocr_pending):
                    path = (self.archive_root / rel).resolve()
                    if path.is_file():
                        candidates.append((aid, path))
        for aid, path in candidates[-4:]:
            self._ocr_pending.add(aid)
            self._ocr_pool.submit(self._run_ocr_worker, title, aid, path)

    def _run_ocr_worker(self, title: str, aid: int, path: Path):
        text = ""
        try:
            from PIL import Image
            import numpy as np
            if self._ocr_engine is None:
                from rapidocr_onnxruntime import RapidOCR
                self._ocr_engine = RapidOCR(intra_op_num_threads=2, det_limit_type="max", det_limit_side_len=1600)
            with Image.open(path) as im:
                arr = np.asarray(im.convert("RGB"))
            res, _ = self._ocr_engine(arr, use_cls=False)
            if res:
                lines = [str(item[1]).strip() for item in res if len(item) >= 2 and str(item[1]).strip()]
                text = " / ".join(lines)[:160]
        except Exception:
            text = ""
        self._ocr_cache[aid] = text
        if len(self._ocr_cache) > 500:
            oldest = next(iter(self._ocr_cache))
            self._ocr_cache.pop(oldest, None)
        self._ocr_pending.discard(aid)
        if text:
            self._ocr_signal.finished.emit(title)

    def _on_ocr_done(self, title: str):
        if title in self._cached_msgs:
            rows = self.transcript_for(title)
            self.conversation_synced.emit(title, rows, False)
            if title == ARCHIVED_GROUP_CHAT:
                self.snapshot_changed.emit()

    def refreshed(self, code, data):
        """Fallback path when only group_bridge is running without main archive server."""
        self.polling = False
        snapshot = None
        if code == 200:
            try:
                snapshot = json.loads(bytes(data))
            except ValueError:
                pass
        if not isinstance(snapshot, dict) or snapshot.get("id") != str(self.settings["id"]):
            self.online = False
            self.status.setText("归档服务暂不可用，正在重连…")
            self.update_send_button()
            return
        self.online = snapshot["source_connected"]
        self.update_send_button()
        msgs = snapshot["messages"]
        prev = self._cached_msgs.get(ARCHIVED_GROUP_CHAT)
        self._cached_msgs[ARCHIVED_GROUP_CHAT] = msgs
        meta = self._meta_by_title.get(ARCHIVED_GROUP_CHAT, {"display_name": snapshot["name"], "kind": "group", "can_send": True})
        if self._active_title == ARCHIVED_GROUP_CHAT:
            self.render_messages(msgs, meta)
        if msgs != prev:
            prev_last_id = prev[-1].get("id") if prev else None
            curr_last_id = msgs[-1].get("id") if msgs else None
            incoming = bool(prev is not None and msgs and curr_last_id != prev_last_id and not msgs[-1].get("mine"))
            self._schedule_image_ocr(ARCHIVED_GROUP_CHAT, msgs[-12:])
            self.conversation_synced.emit(ARCHIVED_GROUP_CHAT, self.transcript_for(ARCHIVED_GROUP_CHAT), incoming)
            self.snapshot_changed.emit()

    def _format_row_text(self, message: dict) -> str:
        raw = message.get("rich_text") or message.get("text") or ""
        if raw == "[已撤回]":
            return ""
        allowed_ids = {
            int(img["id"])
            for img in (message.get("images") or [])
            if isinstance(img, dict) and str(img.get("id", "")).isdigit()
        }

        def repl(match):
            aid = int(match.group(1))
            if aid not in allowed_ids:
                return match.group(0)
            ocr_text = self._ocr_cache.get(aid, "")
            return f"[图片文字: {ocr_text}]" if ocr_text else "[图片]"

        body = _IMAGE_TAG_RE.sub(repl, raw)
        return " ".join(body.splitlines()).strip()

    def transcript_for(self, title: str) -> list:
        meta = self._meta_by_title.get(title, {})
        is_group = meta.get("kind", "group") == "group"
        source = self._cached_msgs.get(title)
        if source is None and title == self._active_title:
            source = self.messages
        rows = []
        for message in source or []:
            body = self._format_row_text(message)
            if body:
                mine = bool(message.get("mine"))
                name = " ".join(str(message.get("sender") or "").splitlines()).strip()
                rows.append(("me" if mine else "her", body, (None if mine or not is_group else name)))
        return rows

    def transcript(self):
        return self.transcript_for(self._active_title)

    def render_messages(self, messages, meta=None):
        meta = meta or self._meta_by_title.get(self._active_title, {"display_name": self._active_title, "kind": "group"})
        scroll = self.history.verticalScrollBar()
        old_pos = scroll.value()
        follow = self.messages is None or scroll.maximum() - old_pos <= 24
        self.messages = messages
        platform_label = "微信" if meta.get("platform") == "wechat" else "QQ"
        kind_label = "群聊" if meta.get("kind") == "group" else "私聊"
        if meta.get("platform") == "wechat":
            conn_label = "Moect 实时库同步" if self.moect.db_storage else "Moect 本地快照"
        else:
            conn_label = ("QQ 发送通道在线" if (meta.get("can_send") and self.online)
                          else "实时归档同步中" if self.archive_online else "查看本地归档")
        self.status.setText(f"{meta.get('display_name', '')} ({platform_label}{kind_label})  ·  {conn_label}  ·  最近 {len(messages)} 条")
        self.send_box.setVisible(bool(meta.get("can_send") and self.settings))
        self.update_send_button()

        blocks = []
        for message in messages:
            author = "我" if message["mine"] else message["sender"]
            stamp = datetime.fromtimestamp(message["ts"]).strftime("%m-%d %H:%M:%S")
            display_raw = _IMAGE_TAG_RE.sub("[图片]", message.get("rich_text") or message.get("text") or "")
            body = html.escape(display_raw).replace("\n", "<br>")
            media = " ".join(self.image_link(image) for image in message.get("images") or [])
            blocks.append(
                f'<p style="margin:6px 8px 8px"><b>{html.escape(author)}</b>'
                f' <span style="color:#68776f">{stamp}</span><br>{body} {media}</p>'
            )
        self.history.setHtml("".join(blocks))
        scroll.setValue(scroll.maximum() if follow else old_pos)

    @staticmethod
    def image_link(image):
        if image.get("state") == "saved":
            label = "查看表情" if image.get("is_sticker") else (
                "查看预览图" if image.get("variant") in ("preview", "thumbnail") else "查看图片"
            )
            return f'<a href="qq-image:{int(image["id"])}">{label}</a>'
        label = "图片缺失" if image.get("state") == "missing" else "图片处理中"
        return f'<span style="color:#68776f">{label}</span>'

    def open_image(self, url):
        image_id = url.path()
        if url.scheme() == "qq-image" and image_id.isascii() and image_id.isdigit():
            if self.archive_online and self.archive_base:
                self._http(f"{self.archive_base}/images/{image_id}", self.archive_token, self.show_image)
                return
            if self.archive_db_path.is_file():
                try:
                    with contextlib.closing(sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=3)) as db:
                        row = db.execute("SELECT relative_path FROM attachments WHERE id=? AND state='saved'", (int(image_id),)).fetchone()
                    if row and row[0]:
                        path = (self.archive_root / row[0]).resolve()
                        base = (self.archive_root / "data" / "images").resolve()
                        if base in path.parents and path.is_file():
                            self.show_image(200, path.read_bytes())
                            return
                except OSError:
                    pass
                except sqlite3.Error:
                    pass
            if self.archive_base:
                self._http(f"{self.archive_base}/images/{image_id}", self.archive_token, self.show_image)
            elif self.settings:
                self.request(f"/images/{image_id}", self.show_image)

    def show_image(self, code, data):
        pixmap = QPixmap()
        if code != 200 or not pixmap.loadFromData(data):
            self.feedback.setText("图片暂时无法打开。")
            return
        if self.preview is None:
            self.preview = QDialog(self)
            self.preview.setWindowTitle("QQ 聊天图片")
            self.preview_image = QLabel()
            self.preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(self.preview_image)
            layout = QVBoxLayout(self.preview)
            layout.addWidget(scroll)
        area = self.preview.screen().availableGeometry()
        self.preview.resize(min(900, area.width() - 72), min(700, area.height() - 72))
        if pixmap.width() > area.width() - 100 or pixmap.height() > area.height() - 140:
            pixmap = pixmap.scaled(area.width() - 100, area.height() - 140,
                                   Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
        self.preview_image.setPixmap(pixmap)
        self.preview.show()
        self.preview.raise_()

    def update_send_button(self):
        self.send_button.setEnabled(self.online and not self.sending and bool(self.editor.toPlainText().strip()))

    def can_direct_send(self, title: str | None = None) -> bool:
        target = title or self._active_title
        meta = self._meta_by_title.get(target, {})
        return bool(meta.get("can_send") and self.settings)

    def fill_draft(self, text):
        if self.sending:
            return False
        draft = self.editor.toPlainText()
        if draft.strip() and draft != text:
            replace = QMessageBox.question(self, "替换群消息草稿", "用这条建议替换输入框里的文字？",
                                           QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                           QMessageBox.StandardButton.No)
            if replace != QMessageBox.StandardButton.Yes:
                return False
        self.editor.setPlainText(text)
        self.editor.setFocus()
        return True

    def confirm_send(self):
        if not self.send_button.isEnabled() or not self.settings:
            return
        text = self.editor.toPlainText()
        if len(text) > 2000:
            self.feedback.setText("单条消息最多 2000 字。")
            return
        group = self.settings
        confirm = QMessageBox(self)
        confirm.setWindowTitle("确认发送群消息")
        confirm.setIcon(QMessageBox.Icon.Question)
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(f"用当前登录的 QQ 账号发送到「{group['name']}」？")
        confirm.setInformativeText(text if len(text) <= 240 else text[:240] + "…")
        send = confirm.addButton("确认发送", QMessageBox.ButtonRole.AcceptRole)
        cancel = confirm.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.exec()
        if confirm.clickedButton() != send:
            return
        self.sending = True
        self.editor.setReadOnly(True)
        self.update_send_button()
        self.feedback.setText("等待 QQ 确认…")
        self.request("/send", self.sent, {"group_id": str(group["id"]), "text": text})

    def sent(self, code, data):
        self.sending = False
        self.editor.setReadOnly(False)
        result = {}
        if code == 200:
            try:
                result = json.loads(bytes(data))
            except ValueError:
                pass
        if isinstance(result, dict) and result.get("message_id") is not None:
            self.editor.clear()
            self.feedback.setText("QQ 已确认发送。")
            self.refresh()
        elif code == 503:
            self.feedback.setText("QQ 在发送前已离线，草稿已保留。")
        elif code in (400, 401, 403, 404):
            self.feedback.setText("归档未接受发送请求，草稿已保留。")
        else:
            self.feedback.setText("发送结果未确认，草稿已保留。请先在 QQ 群内核对。")
        self.update_send_button()

