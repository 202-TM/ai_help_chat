"""QQ & WeChat conversations backed by QQ-Chat-Archive and Moect local databases."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import uuid

from PySide6.QtCore import QByteArray, QDate, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest
from PySide6.QtWidgets import (
    QDateEdit, QDialog, QHBoxLayout, QLabel, QMessageBox, QScrollArea, QTextBrowser, QVBoxLayout, QWidget,
)
from qfluentwidgets import PlainTextEdit

from app.chatapps import (
    ARCHIVED_GROUP_CHAT, ARCHIVED_GROUP_SUFFIX, ARCHIVED_PRIVATE_SUFFIX,
    WECHAT_GROUP_SUFFIX, WECHAT_PRIVATE_SUFFIX,
)
from app import ui_theme as ui
from app.wechat_moect import MoectReader
from services.qq_chat_archive.scope import date_bounds

_IMAGE_TAG_RE = re.compile(r"\[图片#(\d+)\]")
_RECENT_DROPDOWN_LIMIT = 40
_CATALOG_LIMIT = 2000
_STICKER_SUBTYPES = {"1", "2", "3", "7", "13"}


def _is_valid_secret(value: str) -> bool:
    s = str(value or "").strip()
    if not s or len(s) < 4:
        return False
    up = s.upper()
    return not (up.startswith("CHANGE_ME") or up.startswith("YOUR_") or "<" in s or ">" in s)


class _OcrBridge(QObject):
    finished = Signal(str)


class _MoectBridge(QObject):
    convs_ready = Signal(list)
    msgs_ready = Signal(str, object, bool, object)


class _QQLocalBridge(QObject):
    convs_ready = Signal(list, bool)
    msgs_ready = Signal(str, object, bool, object)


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


def _enrich_qq_rows_readonly(db: sqlite3.Connection, rows: list[dict], account: str) -> list[dict]:
    """Built-in read-only schema adapter for offline archive.sqlite3 (never imports code from data dir)."""
    if not rows:
        return rows
    msg_ids = [m["id"] for m in rows]
    marks = ",".join("?" for _ in msg_ids)
    by_msg = {mid: [] for mid in msg_ids}
    with contextlib.suppress(sqlite3.Error):
        for r in db.execute(
            f"SELECT message_id,id,state,relative_path,width,height,variant,error,metadata FROM attachments WHERE message_id IN ({marks}) ORDER BY message_id,ordinal",
            msg_ids,
        ):
            item = dict(r)
            meta_raw = item.pop("metadata", "{}")
            try:
                meta = json.loads(meta_raw) if meta_raw else {}
            except ValueError:
                meta = {}
            summary = str(meta.get("summary") or "")
            item["is_sticker"] = str(meta.get("sub_type", "")) in _STICKER_SUBTYPES or "表情" in summary
            item["summary"] = summary
            by_msg[item.pop("message_id")].append(item)

    uin_names: dict[str, str] = {}
    reply_keys = set()
    parsed_segments = {}
    for m in rows:
        if m.get("sender_uin") and m.get("display_sender"):
            uin_names.setdefault(str(m["sender_uin"]), str(m["display_sender"]))
        raw_seg = m.pop("segments", "[]")
        try:
            segs = json.loads(raw_seg) if isinstance(raw_seg, str) else (raw_seg or [])
        except ValueError:
            segs = []
        parsed_segments[m["id"]] = segs
        for seg in segs:
            if not isinstance(seg, dict):
                continue
            typ, d = seg.get("type"), seg.get("data") or {}
            if typ == "at":
                qq = str(d.get("qq") or "")
                if qq and qq != "all" and qq not in uin_names and d.get("name"):
                    uin_names[qq] = str(d["name"])
            elif typ == "reply":
                rid = str(d.get("id") or "")
                if rid:
                    reply_keys.add((m["kind"], m["peer"], rid))

    missing_uins = {
        str((seg.get("data") or {}).get("qq") or "")
        for segs in parsed_segments.values()
        for seg in segs if isinstance(seg, dict) and seg.get("type") == "at"
    } - set(uin_names) - {"", "all"}
    if missing_uins:
        umarks = ",".join("?" for _ in missing_uins)
        with contextlib.suppress(sqlite3.Error):
            for r in db.execute(
                f"SELECT uin,coalesce(nullif(remark,''),nullif(nickname,''),uin) name FROM contacts WHERE uin IN ({umarks})",
                tuple(missing_uins),
            ):
                uin_names[str(r["uin"])] = str(r["name"])

    reply_candidates: dict[tuple, list] = {}
    if reply_keys:
        by_scope: dict[tuple, list] = {}
        for kind, peer, rid in reply_keys:
            by_scope.setdefault((kind, peer), []).append(rid)
        for (kind, peer), rids in by_scope.items():
            rmarks = ",".join("?" for _ in rids)
            sql = f"""SELECT a.protocol_id,m.ts,m.id,m.text,m.revoked,
                coalesce(nullif(m.sender_name,''),nullif(p.remark,''),p.nickname,m.sender_uin) display_sender
                FROM aliases a JOIN messages m ON m.id=a.message_id
                LEFT JOIN contacts p ON p.uid=m.sender
                WHERE a.protocol_id IN ({rmarks}) AND a.kind=? AND a.peer=? AND a.account=?
                ORDER BY m.ts ASC, m.id ASC"""
            with contextlib.suppress(sqlite3.Error):
                for r in db.execute(sql, [*rids, kind, peer, account]):
                    snippet = "[已撤回]" if r["revoked"] else " ".join(str(r["text"] or "").split())[:42]
                    reply_candidates.setdefault((kind, peer, str(r["protocol_id"])), []).append(
                        (int(r["ts"] or 0), str(r["display_sender"] or ""), snippet)
                    )

    labels = {
        "image": "图片", "record": "语音", "video": "视频", "file": "文件",
        "face": "表情", "reply": "引用", "forward": "合并转发",
        "json": "卡片", "notice": "系统消息", "unknown": "未解析消息",
    }
    for m in rows:
        m["images"] = by_msg.get(m["id"], [])
        known_names = []
        disp = str(m.get("display_sender") or "").strip()
        if disp:
            known_names.append(disp)
        if m.get("revoked"):
            m["rich_text"] = "[已撤回]"
            m["known_names"] = known_names
            continue
        segs = parsed_segments.get(m["id"]) or []
        if not segs:
            m["rich_text"] = str(m.get("text") or "").replace("[图片#", "[图片 #")
            m["known_names"] = known_names
            continue
        parts = []
        img_idx = 0
        m_ts = int(m.get("ts") or 0)
        for seg in segs:
            if not isinstance(seg, dict):
                continue
            typ, d = seg.get("type"), seg.get("data") or {}
            if typ == "text":
                parts.append(str(d.get("text", "")).replace("[图片#", "[图片 #"))
            elif typ == "at":
                qq = str(d.get("qq") or "")
                if qq == "all":
                    parts.append("@全体成员 ")
                else:
                    at_name = uin_names.get(qq, str(d.get("name") or qq)).strip()
                    if at_name and at_name not in known_names:
                        known_names.append(at_name)
                    parts.append("@" + at_name + " ")
            elif typ == "reply":
                rid = str(d.get("id") or "")
                cands = reply_candidates.get((m["kind"], m["peer"], rid)) or []
                ref = None
                for cand_ts, cand_sender, cand_snip in cands:
                    if cand_ts <= m_ts:
                        ref = (cand_sender, cand_snip)
                if ref:
                    if ref[0] and ref[0] not in known_names:
                        known_names.append(ref[0])
                    parts.append(f"[回复 {ref[0]}「{ref[1]}」] ")
                elif d.get("text"):
                    parts.append(f"[回复「{str(d['text'])[:42]}」] ")
                else:
                    parts.append("[引用] ")
            elif typ == "image":
                att = m["images"][img_idx] if img_idx < len(m["images"]) else None
                img_idx += 1
                summary = str(d.get("summary") or (att or {}).get("summary") or "").strip("[] ")
                is_sticker = (
                    (att and att.get("is_sticker"))
                    or str(d.get("sub_type", "")) in _STICKER_SUBTYPES
                    or "表情" in summary
                )
                if is_sticker:
                    parts.append(f"[表情包:{summary}]" if summary and summary not in ("动画表情", "表情") else "[表情包]")
                else:
                    parts.append(f"[图片#{att['id']}]" if att else "[图片]")
            elif typ == "markdown":
                parts.append(str(d.get("content") or "[Markdown]"))
            elif typ in ("json", "forward", "notice", "face"):
                detail = str(d.get("text") or d.get("prompt") or d.get("title") or "").strip()
                tag = labels.get(typ, typ)
                parts.append(f"[{tag}:{detail[:60]}]" if detail else f"[{tag}]")
            else:
                parts.append("[" + labels.get(typ, typ or "消息") + "]")
        m["rich_text"] = "".join(parts).strip() or str(m.get("text") or "")
        m["known_names"] = known_names
    return rows


class QQGroupPane(QWidget):
    snapshot_changed = Signal()
    conversation_synced = Signal(str, list, bool)  # (title, rows, has_new_incoming)
    fetch_finished = Signal(str, list, bool)       # (title, rows, ok) — always fires on fetch completion
    conversations_listed = Signal(list)            # [recent_title, ...] (capped for fast ComboBox)
    catalog_updated = Signal(int)                  # total cached conversation count across platforms
    load_failed = Signal(str, str)                 # (title, reason)

    def __init__(self, parent=None, archive_config=None, moect_root=None):
        super().__init__(parent)
        bundled_root = (Path(__file__).resolve().parents[1] / "services" / "qq_chat_archive").resolve()
        default_app_root = (Path.home() / "Apps" / "QQ-Chat-Archive").resolve()
        self._trusted_service_roots = {bundled_root, default_app_root}

        if archive_config:
            archive_config = Path(archive_config)
        elif os.environ.get("AI_HELP_CHAT_QQ_ARCHIVE_CONFIG"):
            archive_config = Path(os.environ["AI_HELP_CHAT_QQ_ARCHIVE_CONFIG"])
        else:
            bundled = bundled_root / "config.json"
            archive_config = bundled if bundled.is_file() else (default_app_root / "config.json")
        self.archive_root = archive_config.resolve().parent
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

        self._active_title = ""
        self._scope_revision = 0
        self._scope_ready = False
        self._range_bounds = None
        self._selection_remote_ready = False
        self._selection_syncing = None
        self._selection_client = uuid.uuid4().hex
        self._meta_by_title = {}       # title -> metadata + search index
        self._title_by_scope = {}      # (platform, account, kind, peer) -> title
        self._cached_msgs = {}         # title -> raw messages list
        self._known_last_id = {}       # title -> last_message_id seen in session/hot poll
        self._fetched_last_id = {}     # title -> last_message_id covered by completed message fetch
        self._known_sync_token = {}    # title -> state token (includes recalls & saved images)
        self._fetching_titles = set()
        self._failed_fetches = {}
        self._dirty_refetch = {}       # title -> (incoming, sync_live) queued while fetch was in flight
        self._bootstrapped = False
        self._catalog_bootstrapped = False
        self._stopping = False
        self._qq_catalog_polling = False
        self._qq_catalog_ticks = 0
        self._qq_health_ticks = 0
        self._active_sync_inflight = False
        self._qq_local_polling = False
        self._qq_local_stamp = None

        self._ocr_cache = {}           # attachment_id -> str
        self._ocr_pending = set()
        self._ocr_engine = None
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq-img-ocr")
        self._ocr_signal = _OcrBridge(self)
        self._ocr_signal.finished.connect(self._on_ocr_done)

        self._qq_local_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq-local-ro")
        self._qq_local_signal = _QQLocalBridge(self)
        self._qq_local_signal.convs_ready.connect(self._on_qq_local_conversations)
        self._qq_local_signal.msgs_ready.connect(self._on_qq_local_messages)

        self.moect = MoectReader(moect_root)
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
        self.send_button = ui.make_button("primary", "发送到群")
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
        range_row = QHBoxLayout()
        self.dateFrom = QDateEdit(QDate.currentDate().addDays(-30))
        self.dateTo = QDateEdit(QDate.currentDate())
        for editor, label in ((self.dateFrom, "开始日期"), (self.dateTo, "结束日期")):
            editor.setDisplayFormat("yyyy-MM-dd")
            editor.setCalendarPopup(True)
            editor.setFixedWidth(142)
            editor.setAccessibleName(label)
            editor.dateChanged.connect(self._invalidate_range)
            range_row.addWidget(QLabel(label))
            range_row.addWidget(editor)
        range_row.addStretch(1)
        self.pullButton = ui.make_button("primary", "拉取所选会话")
        self.pullButton.clicked.connect(self.pull_selected)
        layout.addLayout(range_row)
        pull_row = QHBoxLayout()
        pull_row.addStretch(1)
        pull_row.addWidget(self.pullButton)
        layout.addLayout(pull_row)
        layout.addWidget(self.history, 1)
        layout.addWidget(self.send_box)

        try:
            config = json.loads(archive_config.read_text(encoding="utf-8-sig"))
            acct = str(config.get("account") or "").strip()
            if acct and not acct.upper().startswith(("CHANGE_ME", "YOUR_")):
                self.account = acct
            arch_port = int(config.get("port") or 0)
            ui_token = str(config.get("ui_token") or "").strip()
            if self.account and 1 <= arch_port <= 65535 and _is_valid_secret(ui_token):
                self.archive_base = f"http://127.0.0.1:{arch_port}"
                self.archive_token = ui_token
            group = config.get("jev_group")
            if self.account and isinstance(group, dict):
                port = int(group.get("port") or 0)
                gtok = str(group.get("token") or "").strip()
                gid = str(group.get("id") or "").strip()
                if 1 <= port <= 65535 and _is_valid_secret(gtok) and gid.isdigit():
                    self.settings = group
                    self.base = f"http://127.0.0.1:{port}/api/jev-group"
                    scope = ("qq", self.account, "group", gid)
                    self._title_by_scope[scope] = ARCHIVED_GROUP_CHAT
                    self._meta_by_title[ARCHIVED_GROUP_CHAT] = _populate_search_index(ARCHIVED_GROUP_CHAT, {
                        "platform": "qq",
                        "account": self.account,
                        "kind": "group",
                        "peer": gid,
                        "peer_uin": gid,
                        "display_name": str(group.get("name") or "置顶群聊"),
                        "can_send": True,
                    })
        except (OSError, ValueError, TypeError, KeyError):
            pass

        if not self.account and self.archive_db_path.is_file():
            self.account = self._infer_single_db_account()

        if not self.configured:
            self.status.setText("尚未检测到 QQ 归档或 Moect 微信数据。")

    def _infer_single_db_account(self) -> str:
        """Allow offline DB read without config.json ONLY if the DB belongs to one unambiguous account."""
        try:
            with contextlib.closing(sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=3)) as db:
                accts = [
                    str(r[0]).strip()
                    for r in db.execute("SELECT DISTINCT account FROM conversations WHERE account IS NOT NULL AND trim(account)!='' LIMIT 2")
                ]
                return accts[0] if len(accts) == 1 else ""
        except (OSError, sqlite3.Error):
            return ""

    @property
    def configured(self) -> bool:
        has_qq = bool(self.archive_base or self.settings or (self.account and self.archive_db_path.is_file()))
        return bool(has_qq or self.moect.configured)

    def profile_key_for(self, title: str) -> str | None:
        meta = self._meta_by_title.get(title)
        if not meta:
            return None
        plat = str(meta.get("platform") or "qq")
        acct = str(meta.get("account") or (self.moect.account_prefix if plat == "wechat" else self.account) or "default")
        kind = str(meta.get("kind") or "private")
        peer = str(meta.get("peer") or "")
        return f"{plat}:{acct}:{kind}:{peer}" if peer else None

    def known_names_for(self, title: str) -> list[str]:
        source = self._cached_msgs.get(title)
        if source is None and title == self._active_title:
            source = self.messages
        names: list[str] = []
        meta = self._meta_by_title.get(title) or {}
        if meta.get("kind") != "group":
            for k in ("display_name", "remark", "nickname"):
                v = str(meta.get(k) or "").strip()
                if v and v not in names:
                    names.append(v)
        for msg in source or []:
            if not isinstance(msg, dict):
                continue
            s = str(msg.get("sender") or "").strip()
            if s and s not in ("我", "me", "对方", "群友") and s not in names:
                names.append(s)
            for kn in msg.get("known_names") or ():
                ks = str(kn or "").strip()
                if ks and ks not in ("我", "me", "对方", "群友", "全体成员") and ks not in names:
                    names.append(ks)
        return names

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
        elif active_meta.get("platform") == "wechat":
            self._fetch_conversation_messages(self._active_title)

    def build_relationship_dossier(self, title: str) -> dict:
        """Read multi-epoch historical messages & statistics from local WeChat/QQ DB for AI relationship summary."""
        meta = dict(self._meta_by_title.get(title) or {})
        platform = meta.get("platform")
        is_group = (meta.get("kind") == "group")
        bounds = self._range_bounds if title == self._active_title and self._scope_ready else None
        if platform == "wechat":
            return self.moect.build_relationship_dossier(str(meta.get("peer") or ""), title=title, meta=meta,
                                                         after_ts=bounds[0] if bounds else None,
                                                         end_ts=bounds[1] if bounds else None)

        total_msgs = 0
        my_msgs = 0
        min_ts = 0
        max_ts = 0
        samples = []
        sample_rows = []
        dossier_names: list[str] = []
        kind = str(meta.get("kind") or "private")
        peer = str(meta.get("peer") or "")
        acct = str(meta.get("account") or self.account or "").strip()

        def _track(nm: str):
            s = (nm or "").strip()
            if s and s not in ("me", "我", "对方", "群友", "全体成员") and s not in dossier_names:
                dossier_names.append(s)

        for k in ("display_name", "remark", "nickname"):
            if not is_group:
                _track(str(meta.get(k) or ""))

        if peer and acct and self.archive_db_path.is_file():
            try:
                with contextlib.closing(
                    sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=5, isolation_level=None)
                ) as db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN DEFERRED")
                    try:
                        where = "account=? AND kind=? AND peer=? AND revoked=0"
                        params = [acct, kind, peer]
                        date_sql = ""
                        if bounds:
                            where += " AND ts>=? AND ts<?"
                            date_sql = " AND m.ts>=? AND m.ts<?"
                            params.extend(bounds)
                        stat_row = db.execute(
                            f"SELECT count(*), min(ts), max(ts) FROM messages WHERE {where}",
                            params,
                        ).fetchone()
                        total_msgs = int(stat_row[0] or 0) if stat_row else 0
                        min_ts = int(stat_row[1] or 0) if stat_row else 0
                        max_ts = int(stat_row[2] or 0) if stat_row else 0
                        if total_msgs > 0:
                            my_msgs = int(db.execute(
                                f"SELECT count(*) FROM messages WHERE {where} AND sender_uin=?",
                                [*params, acct],
                            ).fetchone()[0] or 0)

                        base_sql = """SELECT m.*,
                                       coalesce(nullif(m.sender_name,''), nullif(p.remark,''), p.nickname, m.sender_uin) display_sender
                                       FROM messages m LEFT JOIN contacts p ON p.uid=m.sender
                                       WHERE m.account=? AND m.kind=? AND m.peer=? AND m.revoked=0 AND trim(m.text) != ''""" + date_sql
                        early_r = [dict(r) for r in db.execute(f"{base_sql} ORDER BY m.ts ASC, m.id ASC LIMIT 22", params)]
                        recent_r = [dict(r) for r in db.execute(f"{base_sql} ORDER BY m.ts DESC, m.id DESC LIMIT 55", params)]
                        mid_r = []
                        if total_msgs > 90:
                            mid_r = [dict(r) for r in db.execute(
                                f"{base_sql} ORDER BY m.ts ASC, m.id ASC LIMIT 25 OFFSET ?",
                                [*params, total_msgs // 2],
                            )]
                        combined = _enrich_qq_rows_readonly(db, early_r + mid_r + list(reversed(recent_r)), acct)
                    finally:
                        with contextlib.suppress(sqlite3.Error):
                            db.execute("ROLLBACK")
                    dedup = {}
                    for r in combined:
                        txt = " ".join(str(r.get("rich_text") or r.get("text") or "").splitlines()).strip()
                        if not txt or txt in ("[图片]", "[表情]", "[动画表情]", "[表情包]", "[语音]", "[已撤回]"):
                            continue
                        for kn in r.get("known_names") or ():
                            _track(str(kn))
                        mine = bool(str(r.get("sender_uin") or "") == acct)
                        spk = "me" if mine else (str(r.get("display_sender") or "群友") if is_group else "对方")
                        if is_group and not mine:
                            _track(spk)
                        ts_val = int(r.get("ts") or 0)
                        dedup[int(r["id"])] = (ts_val, mine, spk, txt[:220])
                    ordered = [dedup[k] for k in sorted(dedup, key=lambda k: (dedup[k][0], k))]
                    if len(ordered) > 80:
                        picked = ordered[:15] + ordered[len(ordered) // 2 - 10 : len(ordered) // 2 + 10] + ordered[-45:]
                    else:
                        picked = ordered
                    for ts, mine, spk, txt in picked:
                        date_tag = f"[{datetime.fromtimestamp(ts).strftime('%Y-%m')}] " if ts > 0 else ""
                        samples.append(f"{date_tag}{spk}: {txt}")
                        sample_rows.append(("me" if mine else "her", f"{date_tag}{txt}", (None if mine or not is_group else spk)))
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
                for kn in m.get("known_names") or ():
                    _track(str(kn))
                mine = bool(m.get("mine"))
                spk = "me" if mine else (str(m.get("sender") or "群友") if is_group else "对方")
                if is_group and not mine:
                    _track(spk)
                ts_val = int(m.get("ts") or 0)
                if ts_val > 0:
                    min_ts = ts_val if min_ts == 0 else min(min_ts, ts_val)
                    max_ts = max(max_ts, ts_val)
                date_tag = f"[{datetime.fromtimestamp(ts_val).strftime('%Y-%m')}] " if ts_val > 0 else ""
                samples.append(f"{date_tag}{spk}: {txt[:220]}")
                sample_rows.append(("me" if mine else "her", f"{date_tag}{txt[:220]}", (None if mine or not is_group else spk)))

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
            "sample_rows": sample_rows,
            "known_names": dossier_names,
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
                "profile_key": self.profile_key_for(title) or title,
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
        if not title:
            self._invalidate_range()
            self._active_title = ""
            self.messages = None
            return
        if not title or title not in self._meta_by_title:
            return
        self._active_title = title
        self._invalidate_range()
        meta = self._meta_by_title[title]
        self.send_box.setVisible(bool(meta.get("can_send") and self.settings))
        self.status.setText(f"已选择「{meta['display_name']}」，设置起止日期后点击拉取")

    def selection_token(self):
        return (self._active_title, self._scope_revision, self._range_bounds) if self._scope_ready else None

    def _invalidate_range(self, *_):
        self._scope_revision += 1
        self._scope_ready = False
        self._range_bounds = None
        self._selection_remote_ready = False
        self._selection_syncing = None
        self._fetching_titles.clear()
        self._dirty_refetch.clear()
        self._cached_msgs.clear()
        self._failed_fetches.clear()
        self.messages = None
        self.history.clear()
        self.status.setText("请确认联系人/群及起止日期，再点击拉取")
        if self._active_title:
            self.conversation_synced.emit(self._active_title, [], False)
        self._sync_selection()

    def pull_selected(self):
        if self._active_title not in self._meta_by_title:
            self.status.setText("请先选择一个联系人或群")
            return
        try:
            bounds = date_bounds(self.dateFrom.date().toString("yyyy-MM-dd"), self.dateTo.date().toString("yyyy-MM-dd"))
        except ValueError:
            self.status.setText("开始日期不能晚于结束日期")
            return
        self._invalidate_range()
        self._range_bounds = bounds
        self._scope_ready = True
        self._scope_revision += 1
        self.status.setText("正在拉取所选会话及日期范围内的消息…")
        if self._meta_by_title[self._active_title].get("platform") == "qq" and self.archive_base:
            self._sync_selection()
        else:
            self._fetch_conversation_messages(self._active_title)

    def _sync_selection(self):
        if not self.archive_base or self._stopping or self._selection_syncing == self._scope_revision:
            return
        revision = self._scope_revision
        payload = {"client_id": self._selection_client, "revision": revision, "clear": True}
        meta = self._meta_by_title.get(self._active_title, {})
        if self._scope_ready and meta.get("platform") == "qq":
            payload.update({key: meta[key] for key in ("kind", "peer", "account")})
            payload.update(clear=False, peer_uin=meta.get("peer_uin", meta["peer"]),
                           date_from=self.dateFrom.date().toString("yyyy-MM-dd"),
                           date_to=self.dateTo.date().toString("yyyy-MM-dd"))
        self._selection_syncing = revision

        def finished(code, _data):
            if revision != self._scope_revision or self._stopping:
                return
            self._selection_syncing = None
            self._selection_remote_ready = code == 200 and not payload['clear']
            if self._scope_ready and meta.get("platform") == "qq":
                if self._selection_remote_ready:
                    self._request_scoped_import(self._active_title, revision)
                else:
                    # Do not trigger an import against the service's previous scope.
                    # The local read path below is still constrained by this pane's
                    # selected conversation and date range.
                    self.status.setText("QQ 归档选择未生效，先读取本地已归档范围…")
                    self._fetch_conversation_messages(self._active_title)

        self._http(self.archive_base + "/api/selection", self.archive_token, finished, payload=payload)

    def _request_scoped_import(self, title, revision):
        if not self.archive_base or revision != self._scope_revision or self._stopping:
            return

        def finished(code, data):
            if revision != self._scope_revision or self._stopping:
                return
            if code == 200:
                try:
                    state = json.loads(bytes(data))
                except ValueError:
                    state = {}
                if state.get("state") in ("started", "already_importing"):
                    self.status.setText("正在按所选会话和日期导入 QQ 历史，完成后自动刷新…")
                    QTimer.singleShot(1000, lambda: self._poll_scoped_import(title, revision))
                elif state.get("reason") == "snapshot_not_configured":
                    self.status.setText("未配置 QQ 历史快照，仅显示已归档与实时消息")
            self._fetch_conversation_messages(title, sync_live=self._selection_remote_ready)

        self._http(self.archive_base + "/api/import-selection",
                   self.archive_token, finished, payload={})

    def _poll_scoped_import(self, title, revision):
        if revision != self._scope_revision or self._stopping or not self.archive_base:
            return

        def finished(code, data):
            if revision != self._scope_revision or self._stopping:
                return
            importing = False
            last = {}
            if code == 200:
                try:
                    body = json.loads(bytes(data))
                    importing = bool(body.get("importing"))
                    last = body.get("last") or {}
                except (ValueError, AttributeError):
                    pass
            if importing:
                QTimer.singleShot(1000, lambda: self._poll_scoped_import(title, revision))
                return
            if last.get("ok"):
                self._fetch_conversation_messages(title, sync_live=self._selection_remote_ready)
            elif last.get("reason"):
                self.status.setText("QQ 历史导入失败，仅显示已归档与实时消息")

        self._http(self.archive_base + "/api/import-status",
                   self.archive_token, finished)

    def _request_matches(self, title, request):
        return (title == self._active_title and not self._stopping and
                (not isinstance(request, dict) or request.get("scope") == self._scope_revision))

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
        """Stop timers, drain background pools safely, and clean up Moect cache."""
        if self._stopping:
            return
        self._stopping = True
        self.timer.stop()
        self._ocr_pool.shutdown(wait=False, cancel_futures=True)
        self._qq_local_pool.shutdown(wait=False, cancel_futures=True)
        # Wait briefly for any active WeChat read to release SQLite handles before cleaning cache dir
        self._moect_pool.shutdown(wait=True, cancel_futures=True)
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
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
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
        if self._scope_ready and self.archive_base and not self._selection_remote_ready:
            self._sync_selection()
        if (self._scope_ready and self._active_title in self._failed_fetches
                and self._active_title not in self._fetching_titles):
            self._fetch_conversation_messages(
                self._active_title, incoming=self._failed_fetches.get(self._active_title, False))
        if self.moect.configured and not self._moect_polling:
            self._moect_polling = True
            need_snap = not self._moect_catalog_loaded
            self._moect_pool.submit(self._poll_moect_worker, need_snap)
        if self.polling:
            return
        if self.archive_base:
            self.polling = True
            self._http(
                f"{self.archive_base}/api/conversations?limit=30&account_only=1&with_latest=0",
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
            self._qq_health_ticks -= 1
            if self.archive_online and (not self.archive_source_online or self._qq_health_ticks <= 0):
                self._qq_health_ticks = 3
                self._http(f"{self.archive_base}/health", self.archive_token, self._on_archive_health)
                active_meta = self._meta_by_title.get(self._active_title, {})
                if (
                    self.archive_source_online
                    and active_meta.get("platform") == "qq"
                    and not self._active_sync_inflight
                    and self._active_title not in self._fetching_titles
                ):
                    self._active_sync_inflight = True
                    sync_title = self._active_title
                    self._http(
                        f"{self.archive_base}/api/sync-peer",
                        self.archive_token,
                        lambda code, data, t=sync_title: self._on_periodic_sync_peer(t, code, data),
                        payload={"kind": active_meta["kind"], "peer": active_meta["peer"]},
                    )
        elif self.account and self.archive_db_path.is_file():
            self._schedule_qq_local_poll()
        elif self.settings and self._scope_ready and self._active_title == ARCHIVED_GROUP_CHAT:
            self.polling = True
            self.request("", self.refreshed)

    def _poll_moect_worker(self, include_snapshot: bool = False):
        try:
            convs = self.moect.list_conversations(
                _CATALOG_LIMIT,
                include_hidden=True,
                include_snapshot_tables=include_snapshot,
                include_summaries=False,
            )
        except Exception:
            convs = []
        if not self._stopping:
            self._moect_signal.convs_ready.emit(convs)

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
        if self._qq_local_polling or self._stopping or not self.account or not self.archive_db_path.is_file():
            return
        stamp = self._qq_db_stamp()
        if stamp is None or stamp == self._qq_local_stamp:
            return
        self._qq_local_polling = True
        self._qq_local_pool.submit(self._poll_qq_local_worker, stamp)

    def _poll_qq_local_worker(self, stamp):
        if self._stopping or not self.account:
            return
        rows = []
        acct = self.account
        try:
            with contextlib.closing(
                sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=5, isolation_level=None)
            ) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN DEFERRED")
                try:
                    sql = """SELECT c.*, coalesce(p.remark,'') remark, coalesce(p.nickname,'') nickname,
                             coalesce(nullif(c.title,''), nullif(p.remark,''), p.nickname, c.peer_uin) display_name
                             FROM conversations c LEFT JOIN contacts p ON c.peer=p.uid
                             WHERE c.account=? ORDER BY c.last_ts DESC LIMIT ?"""
                    rows = [dict(r) for r in db.execute(sql, (acct, _CATALOG_LIMIT))]
                finally:
                    with contextlib.suppress(sqlite3.Error):
                        db.execute("ROLLBACK")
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
        if code in (None, 0):
            self._ensure_archive_service_running(bridge_only=True)
            return
        if code == 200:
            try:
                body = json.loads(bytes(data))
                self.online = bool(body.get("source_connected"))
                self.update_send_button()
            except ValueError:
                pass

    def _on_archive_health(self, code, data):
        if code != 200:
            self.archive_source_online = False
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

    def _on_periodic_sync_peer(self, title: str, code, data):
        self._active_sync_inflight = False
        if code != 200:
            return
        try:
            body = json.loads(bytes(data))
        except ValueError:
            return
        if isinstance(body, dict) and int(body.get("added") or 0) > 0:
            self._fetch_conversation_messages(title, incoming=False)

    def _ensure_archive_service_running(self, *, bridge_only: bool = False):
        """Auto-start local archive/bridge ONLY from trusted installation roots on connection-refused."""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or self._stopping:
            return
        if self.archive_root not in self._trusted_service_roots:
            return
        now = time.monotonic()
        if now - self._last_autostart_at < 30.0:
            return
        py_exe = self.archive_root / ".venv" / "Scripts" / "python.exe"
        bundled_root = Path(__file__).resolve().parents[1] / "services" / "qq_chat_archive"
        if not py_exe.is_file() and self.archive_root == bundled_root.resolve():
            py_exe = bundled_root.parents[1] / ".venv" / "Scripts" / "python.exe"
        arch_script = self.archive_root / "archive.py"
        if not py_exe.is_file() or not arch_script.is_file():
            return
        self._last_autostart_at = now
        lock_file = self.archive_root / "startup.lock"
        fh = None
        try:
            fh = lock_file.open("a+b")
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if fh is not None:
                with contextlib.suppress(OSError):
                    fh.close()
            return
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        try:
            if not bridge_only and self.archive_base:
                with (self.archive_root / "service.stdout.log").open("ab") as out_log, (
                    self.archive_root / "service.stderr.log"
                ).open("ab") as err_log:
                    subprocess.Popen(
                        [str(py_exe), "-B", "-u", "archive.py", "serve"],
                        cwd=str(self.archive_root),
                        stdout=out_log,
                        stderr=err_log,
                        creationflags=flags,
                    )
            bridge_script = self.archive_root / "group_bridge.py"
            if self.settings and bridge_script.is_file():
                with (self.archive_root / "group-bridge.stdout.log").open("ab") as b_out, (
                    self.archive_root / "group-bridge.stderr.log"
                ).open("ab") as b_err:
                    subprocess.Popen(
                        [str(py_exe), "-B", "-u", "group_bridge.py"],
                        cwd=str(self.archive_root),
                        stdout=b_out,
                        stderr=b_err,
                        creationflags=flags,
                    )
        except OSError:
            pass
        finally:
            if fh is not None:
                with contextlib.suppress(OSError):
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    fh.close()

    def _assign_title(self, conv: dict, platform: str = "qq") -> str:
        acct = str(conv.get("account") or (self.moect.account_prefix if platform == "wechat" else self.account) or "")
        scope = (platform, acct, conv["kind"], str(conv["peer"]))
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
        acct = self.moect.account_prefix or "wechat"
        for conv in rows:
            if not isinstance(conv, dict) or conv.get("kind") not in ("group", "private"):
                continue
            title = self._assign_title(conv, platform="wechat")
            meta = self._meta_by_title.get(title, {})
            meta.update({
                "platform": "wechat",
                "account": str(conv.get("account") or acct),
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

        self._moect_bootstrapped = True
        self._emit_merged_titles()
        for title, incoming in to_fetch:
            self._fetch_conversation_messages(title, incoming=incoming)

    def _ingest_qq_catalog_only(self, rows: list):
        changed = False
        for conv in rows:
            if not isinstance(conv, dict) or conv.get("kind") not in ("group", "private"):
                continue
            conv_acct = str(conv.get("account") or self.account or "")
            if self.account and conv_acct and conv_acct != self.account:
                continue
            title = self._assign_title(conv, platform="qq")
            can_send = bool(self.settings and title == ARCHIVED_GROUP_CHAT)
            meta = self._meta_by_title.get(title, {})
            meta.update({
                "platform": "qq",
                "account": conv_acct,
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
        self._catalog_bootstrapped = True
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
            conv_acct = str(conv.get("account") or self.account or "")
            if self.account and conv_acct and conv_acct != self.account:
                continue
            title = self._assign_title(conv, platform="qq")
            can_send = bool(self.settings and title == ARCHIVED_GROUP_CHAT)
            existed_in_catalog = title in self._meta_by_title
            prev_meta = self._meta_by_title.get(title, {})
            prev_catalog_ts = int(prev_meta.get("last_ts") or 0)
            new_ts = int(conv.get("last_ts") or 0)
            meta = dict(prev_meta)
            meta.update({
                "platform": "qq",
                "account": conv_acct,
                "kind": conv["kind"],
                "peer": str(conv["peer"]),
                "peer_uin": str(conv.get("peer_uin") or conv["peer"]),
                "display_name": str(conv.get("display_name") or conv.get("peer_uin") or title),
                "remark": str(conv.get("remark") or meta.get("remark") or ""),
                "nickname": str(conv.get("nickname") or meta.get("nickname") or ""),
                "summary": str(conv.get("last_text") or meta.get("summary") or ""),
                "last_ts": new_ts,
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
            from_other = str(conv.get("last_sender_uin") or "") not in ("", conv_acct)

            # Detect incoming message both for already-hot chats and cold catalog chats newly entering top-30
            cold_became_active = (
                not first_boot
                and prev_id is None
                and last_id is not None
                and (
                    (existed_in_catalog and new_ts > prev_catalog_ts)
                    or (not existed_in_catalog and self._catalog_bootstrapped)
                )
            )
            new_msg = bool(
                (not first_boot and prev_id is not None and last_id is not None and last_id != prev_id)
                or cold_became_active
            )
            tok_changed = sync_tok != prev_tok
            has_pending_img = any(
                img.get("state") == "pending"
                for m in (self._cached_msgs.get(title) or [])[-8:]
                for img in (m.get("images") or [])
            ) if title == self._active_title else False

            if title == self._active_title and (title not in self._cached_msgs or tok_changed or has_pending_img):
                to_fetch.append((title, new_msg and from_other))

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
            if code in (None, 0):
                self._ensure_archive_service_running()
            elif code in (401, 403) and not self.moect.configured:
                self.status.setText("QQ 归档服务鉴权未通过，请核对 config.json 令牌配置")
                return
            if self.account and self.archive_db_path.is_file():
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
                "known_names": [] if revoked else list(row.get("known_names") or []),
                "images": [] if revoked else list(row.get("images") or []),
            })
        return normalized

    def _finish_fetch_and_drain_dirty(self, title: str, covered_id):
        self._fetching_titles.discard(title)
        if covered_id is not None:
            self._fetched_last_id[title] = covered_id
        pending = self._dirty_refetch.pop(title, None)
        if pending is not None and not self._stopping:
            inc, sync = pending
            self._fetch_conversation_messages(title, incoming=inc, sync_live=sync)
        elif (
            not self._stopping
            and title in self._known_last_id
            and covered_id is not None
            and self._known_last_id.get(title) != covered_id
            and title == self._active_title
        ):
            self._fetch_conversation_messages(title, incoming=False)

    def _apply_fetched_qq_messages(self, title: str, normalized: list[dict], incoming: bool):
        meta = self._meta_by_title.get(title)
        if not meta:
            return
        self._failed_fetches.pop(title, None)
        old = self._cached_msgs.get(title)
        self._cached_msgs[title] = normalized
        self._schedule_image_ocr(title, normalized[-12:])
        if title == self._active_title:
            self.render_messages(normalized, meta)
        rows = self.transcript_for(title)
        if old != normalized:
            self.conversation_synced.emit(title, rows, incoming)
            if title == ARCHIVED_GROUP_CHAT:
                self.snapshot_changed.emit()
        self.fetch_finished.emit(title, rows, True)

    def _fetch_qq_local_msgs_worker(self, title: str, kind: str, peer: str, incoming: bool, target_id):
        if not self._request_matches(title, target_id) or not self.account:
            return
        normalized = None
        acct = self.account
        try:
            with contextlib.closing(
                sqlite3.connect(f"file:{self.archive_db_path.as_posix()}?mode=ro", uri=True, timeout=5, isolation_level=None)
            ) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN DEFERRED")
                try:
                    conditions = ""
                    arguments = [acct, kind, peer]
                    if isinstance(target_id, dict):
                        conditions = " AND m.ts>=? AND m.ts<?"
                        arguments.extend(target_id["dates"])
                    sql = """SELECT m.*,
                             coalesce(nullif(m.sender_name,''), nullif(p.remark,''), p.nickname, m.sender_uin) display_sender
                             FROM messages m LEFT JOIN contacts p ON p.uid=m.sender
                             WHERE m.account=? AND m.kind=? AND m.peer=?""" + conditions + " ORDER BY m.ts DESC, m.id DESC LIMIT 45"
                    raw_rows = [dict(r) for r in db.execute(sql, arguments)]
                    raw_rows = _enrich_qq_rows_readonly(db, raw_rows, acct)
                finally:
                    with contextlib.suppress(sqlite3.Error):
                        db.execute("ROLLBACK")
            normalized = self._normalize_qq_rows(raw_rows)
        except Exception:
            normalized = None
        if not self._stopping:
            self._qq_local_signal.msgs_ready.emit(title, normalized, incoming, target_id)

    def _on_qq_local_messages(self, title: str, normalized, incoming: bool, target_id=None):
        if not self._request_matches(title, target_id):
            return
        if normalized is None:
            self._fail_fetch(title, "读取本地 QQ 归档失败", incoming)
            if title == self._active_title and title not in self._cached_msgs:
                self.status.setText("读取本地 QQ 归档暂忙，稍后重试…")
            return
        self._apply_fetched_qq_messages(title, normalized, incoming)
        covered = normalized[-1]["id"] if normalized else (target_id.get("last") if isinstance(target_id, dict) else target_id)
        self._finish_fetch_and_drain_dirty(title, covered)

    def _fail_fetch(self, title: str, reason: str, incoming: bool):
        self._fetching_titles.discard(title)
        pending_incoming, _ = self._dirty_refetch.pop(title, (False, False))
        self._failed_fetches[title] = self._failed_fetches.get(title, False) or incoming or pending_incoming
        self.load_failed.emit(title, reason)
        self.fetch_finished.emit(title, [], False)

    def _fetch_conversation_messages(self, title: str, incoming: bool = False, sync_live: bool = False):
        if not title or title != self._active_title or self._stopping or not self._scope_ready:
            return
        if title in self._fetching_titles:
            prev_inc, prev_sync = self._dirty_refetch.get(title, (False, False))
            self._dirty_refetch[title] = (prev_inc or incoming, prev_sync or sync_live)
            return
        meta = self._meta_by_title.get(title)
        if not meta:
            return
        target_id = {"scope": self._scope_revision, "last": self._known_last_id.get(title), "dates": self._range_bounds}
        if meta.get("platform") == "wechat":
            self._fetching_titles.add(title)
            self._moect_pool.submit(self._fetch_moect_msgs_worker, title, meta["peer"], incoming, target_id)
            return
        if not self.archive_base or not self._selection_remote_ready or (not self.archive_online and self.account and self.archive_db_path.is_file()):
            if self.account and self.archive_db_path.is_file():
                self._fetching_titles.add(title)
                self._qq_local_pool.submit(self._fetch_qq_local_msgs_worker, title, meta["kind"], meta["peer"], incoming, target_id)
            else:
                self._fail_fetch(title, "未检测到可用的 QQ 归档数据", incoming)
            return
        self._fetching_titles.add(title)
        kind = meta["kind"]
        peer_enc = QUrl.toPercentEncoding(meta["peer"]).data().decode("ascii")
        url = f"{self.archive_base}/api/messages?kind={kind}&peer={peer_enc}&account_only=1&limit=45"

        def on_messages(code, data):
            if not self._request_matches(title, target_id):
                return
            if code != 200:
                if self.account and self.archive_db_path.is_file():
                    self._qq_local_pool.submit(self._fetch_qq_local_msgs_worker, title, meta["kind"], meta["peer"], incoming, target_id)
                else:
                    self._fail_fetch(title, "QQ 归档服务暂不可用", incoming)
                return
            try:
                raw_rows = json.loads(bytes(data))
            except ValueError:
                self._fail_fetch(title, "QQ 归档返回格式异常", incoming)
                return
            if not isinstance(raw_rows, list):
                self._fail_fetch(title, "QQ 归档返回数据异常", incoming)
                return
            normalized = self._normalize_qq_rows(raw_rows)
            self._apply_fetched_qq_messages(title, normalized, incoming)
            covered = normalized[-1]["id"] if normalized else target_id['last']
            self._finish_fetch_and_drain_dirty(title, covered)

        if sync_live:
            self._http(
                f"{self.archive_base}/api/sync-peer",
                self.archive_token,
                lambda _c, _d: self._http(url, self.archive_token, on_messages),
                payload={"kind": kind, "peer": meta["peer"]},
            )
        else:
            self._http(url, self.archive_token, on_messages)

    def _fetch_moect_msgs_worker(self, title: str, peer: str, incoming: bool, target_id):
        if not self._request_matches(title, target_id):
            return
        try:
            after, end = target_id['dates'] if isinstance(target_id, dict) else (None, None)
            msgs = self.moect.read_messages(peer, 45, raise_on_error=True, after_ts=after, end_ts=end)
        except Exception:
            msgs = None
        if not self._stopping:
            self._moect_signal.msgs_ready.emit(title, msgs, incoming, target_id)

    def _on_moect_messages(self, title: str, normalized, incoming: bool, target_id=None):
        if not self._request_matches(title, target_id):
            return
        if normalized is None:
            self._fail_fetch(title, "读取微信消息暂忙，请稍后重试", incoming)
            if title == self._active_title and title not in self._cached_msgs:
                self.status.setText("读取微信消息暂忙，稍后自动重试…")
            return
        meta = self._meta_by_title.get(title)
        if not meta:
            self._fetching_titles.discard(title)
            return
        self._failed_fetches.pop(title, None)
        old = self._cached_msgs.get(title)
        self._cached_msgs[title] = normalized
        if title == self._active_title:
            self.render_messages(normalized, meta)
        rows = self.transcript_for(title)
        if old != normalized:
            self.conversation_synced.emit(title, rows, incoming)
        self.fetch_finished.emit(title, rows, True)
        self._finish_fetch_and_drain_dirty(title, target_id.get('last') if isinstance(target_id, dict) else target_id)

    def _schedule_image_ocr(self, title: str, recent_messages: list):
        images_base = (self.archive_root / "data" / "images").resolve()
        candidates = []
        for msg in recent_messages:
            for img in msg.get("images") or []:
                aid = img.get("id")
                rel = img.get("relative_path")
                if (
                    aid
                    and rel
                    and img.get("state") == "saved"
                    and not img.get("is_sticker")
                    and aid not in self._ocr_cache
                    and aid not in self._ocr_pending
                ):
                    try:
                        path = (self.archive_root / str(rel)).resolve()
                    except OSError:
                        continue
                    if images_base in path.parents and path.is_file():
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
        if not self._scope_ready or self._active_title != ARCHIVED_GROUP_CHAT:
            return
        snapshot = None
        if code == 200:
            try:
                snapshot = json.loads(bytes(data))
            except ValueError:
                pass
        if not isinstance(snapshot, dict) or snapshot.get("id") != str(self.settings["id"]):
            self.online = False
            if code in (None, 0):
                self._ensure_archive_service_running(bridge_only=True)
            self.status.setText("归档服务暂不可用，正在重连…")
            self.update_send_button()
            return
        self.online = snapshot["source_connected"]
        self.update_send_button()
        msgs = [message for message in snapshot["messages"]
                if self._range_bounds[0] <= int(message.get('ts') or 0) < self._range_bounds[1]]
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
                knames = tuple(message.get("known_names") or ())
                if knames:
                    rows.append(("me" if mine else "her", body, (None if mine or not is_group else name), knames))
                else:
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
        blocks = []
        for message in messages[-40:]:
            when = datetime.fromtimestamp(message["ts"]).strftime("%H:%M") if message.get("ts") else ""
            who = "我" if message["mine"] else (message["sender"] or "对方")
            color = ui.RED_SOFT if message["mine"] else ui.TEXT
            raw_body = message.get("rich_text") or message.get("text") or ""
            allowed_ids = {
                int(img["id"])
                for img in (message.get("images") or [])
                if isinstance(img, dict) and str(img.get("id", "")).isdigit()
            }

            def html_repl(match):
                aid = int(match.group(1))
                if aid not in allowed_ids:
                    return match.group(0)
                ocr_text = self._ocr_cache.get(aid, "")
                label = f"查看图片 ({ocr_text[:18]}…)" if ocr_text else "查看图片"
                return f'<a href="image:{aid}">[{html.escape(label)}]</a>'

            escaped = html.escape(raw_body)
            rendered = _IMAGE_TAG_RE.sub(html_repl, escaped)
            blocks.append(
                f"<div style='margin:0 0 8px 0;'>"
                f"<span style='color:{color};font-weight:600;'>{html.escape(who)}</span> "
                f"<span style='color:{ui.MUTED};font-size:11px;'>{when}</span><br>"
                f"<span style='color:{ui.TEXT_SOFT};'>{rendered}</span></div>"
            )
        self.history.setHtml("".join(blocks) or f"<span style='color:{ui.MUTED};'>暂无消息</span>")
        scroll.setValue(scroll.maximum() if follow else old_pos)
        dn = meta.get("display_name") or self._active_title
        plat = meta.get("platform", "qq")
        kind_label = "群聊" if meta.get("kind") == "group" else "私聊"
        if plat == "wechat":
            self.status.setText(f"{dn} · 微信{kind_label} · 实时数据库同步（{len(messages)} 条）")
        elif meta.get("can_send") and self.settings:
            state = "QQ 发送通道在线" if self.online else "只读历史（发送通道离线）"
            self.status.setText(f"{dn} · QQ{kind_label} · {state}")
        else:
            mode = "实时同步" if self.archive_online else "本地离线归档"
            self.status.setText(f"{dn} · QQ{kind_label} · {mode}（只读，候选自动复制）")

    def open_image(self, url: QUrl):
        if url.scheme() != "image" or not url.path().isdigit():
            return
        aid = int(url.path())
        active_msgs = self._cached_msgs.get(self._active_title) or self.messages or []
        images_base = (self.archive_root / "data" / "images").resolve()
        for msg in active_msgs:
            for img in msg.get("images") or []:
                if img.get("id") == aid and img.get("relative_path"):
                    local_file = (self.archive_root / img["relative_path"]).resolve()
                    if images_base in local_file.parents and local_file.is_file():
                        self._show_image_bytes(local_file.read_bytes())
                        return
        if self.archive_base and self.archive_online:
            self._http(f"{self.archive_base}/images/{aid}", self.archive_token, self.image_loaded)
        elif self.settings:
            self.request(f"/images/{aid}", self.image_loaded)

    def image_loaded(self, code, data):
        if code != 200:
            self.feedback.setText("图片暂时不可用。")
            return
        self._show_image_bytes(bytes(data))

    def _show_image_bytes(self, raw: bytes):
        pixmap = QPixmap()
        if not pixmap.loadFromData(raw):
            self.feedback.setText("图片格式无法预览。")
            return
        if self.preview is None:
            dialog = QDialog(self.window())
            dialog.setWindowTitle("归档图片预览")
            dialog.resize(680, 520)
            scroll = QScrollArea(dialog)
            scroll.setWidgetResizable(True)
            label = QLabel()
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            scroll.setWidget(label)
            box = QVBoxLayout(dialog)
            box.addWidget(scroll)
            dialog._image_label = label
            self.preview = dialog
        if pixmap.width() > 1200:
            pixmap = pixmap.scaledToWidth(1200, Qt.TransformationMode.SmoothTransformation)
        self.preview._image_label.setPixmap(pixmap)
        self.preview.show()
        self.preview.raise_()

    def can_direct_send(self, title: str | None = None) -> bool:
        target = title or self._active_title
        meta = self._meta_by_title.get(target, {})
        return bool(self.settings and meta.get("can_send"))

    def fill_draft(self, text: str) -> bool:
        if not self.can_direct_send():
            return False
        self.editor.setPlainText(text)
        self.editor.setFocus()
        self.feedback.setText("已填入发送框，确认无误后点击「发送到群」。")
        return True

    def has_unsent_draft(self) -> bool:
        return bool(self.can_direct_send() and self.editor.toPlainText().strip())

    def update_send_button(self):
        text = self.editor.toPlainText().strip()
        self.send_button.setEnabled(bool(self.can_direct_send() and self.online and not self.sending and text))

    def confirm_send(self):
        if not self.can_direct_send():
            return
        text = self.editor.toPlainText().strip()
        if not text or self.sending or not self.online:
            return
        group_name = self.settings["name"]
        preview = text if len(text) <= 200 else text[:200] + "…"
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("确认发送到 QQ 群")
        box.setText(f"发送到「{group_name}」？")
        box.setInformativeText(preview)
        send = box.addButton("发送", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not send:
            return
        self.sending = True
        self.feedback.setText("正在发送…")
        self.update_send_button()
        self.request("/send", self.sent, {"group_id": str(self.settings["id"]), "text": text})

    def sent(self, code, data):
        self.sending = False
        self.update_send_button()
        if code == 200:
            self.editor.clear()
            self.feedback.setText("已发送到群。")
            if self.archive_online:
                self._fetch_conversation_messages(ARCHIVED_GROUP_CHAT)
            else:
                self.refresh()
        elif code == 503:
            self.feedback.setText("QQ 当前未连接，消息没有发出。")
        elif code == 502:
            self.feedback.setText("发送回执未确认，请先看群里是否已发出，避免重复点击。")
        else:
            self.feedback.setText("发送失败，请确认内容和连接状态后重试。")
