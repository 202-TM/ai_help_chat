# -*- coding: utf-8 -*-
"""Unified local SQLite + FTS5 (trigram) chat database for Agent & Advisor queries.

Consolidates QQ Archive (`archive.sqlite3`), WeChat Moect (`MoectReader`), and
runtime live messages into a single indexed query layer with:
- Incremental watermark sync
- Trigram FTS5 full-text index + 1-2 char substring fallback for Chinese/English
- Surrounding-context window lookup (`get_context_around`)
- Automatic historical memory recall (`recall_relevant_history`) for reply drafting
"""
from __future__ import annotations

from contextlib import closing
import contextlib
from datetime import date, datetime, time as dtime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import urllib.request

CN_TZ = timezone(timedelta(hours=8))
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")


def _clean_ctrl(val: str) -> str:
    return _CTRL_CHARS_RE.sub("", str(val or "")).strip()


def _resolve_default_qq_cfg() -> Path:
    env_cfg = os.environ.get("AI_HELP_CHAT_QQ_ARCHIVE_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg)
    bundled = Path(__file__).resolve().parents[1] / "services" / "qq_chat_archive" / "config.json"
    return bundled if bundled.is_file() else (Path.home() / "Apps" / "QQ-Chat-Archive" / "config.json")


def _request_qq_live_peer_sync(cfg: dict, targets: list[tuple[str, str]], *, timeout: float = 4.0) -> int:
    """Ask local loopback QQ-Chat-Archive daemon to pull live OneBot history for specific peers."""
    try:
        port = int(cfg.get("port") or 0)
    except (TypeError, ValueError):
        return 0
    ui_token = str(cfg.get("ui_token") or "").strip()
    if not (1 <= port <= 65535) or len(ui_token) < 8 or ui_token.upper().startswith(("CHANGE_ME", "YOUR_")):
        return 0
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{port}/api/sync-peer"
    headers = {"Authorization": f"Bearer {ui_token}", "Content-Type": "application/json"}
    synced = 0
    seen: set[tuple[str, str]] = set()
    for kind, peer in targets:
        k = str(kind or "").strip()
        p = str(peer or "").strip()
        if k not in ("private", "group") or not p or (k, p) in seen:
            continue
        seen.add((k, p))
        req = urllib.request.Request(
            url,
            data=json.dumps({"kind": k, "peer": p}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(payload, dict) and payload.get("ok"):
                    synced += 1
        except (OSError, ValueError):
            break
    return synced
_STOPWORDS = frozenset({
    "哈哈哈", "哈哈", "好的", "好嘞", "收到", "谢谢", "没事", "可以", "行吧", "知道",
    "怎么", "什么", "这个", "那个", "现在", "今天", "明天", "昨天", "一下", "我们",
    "你们", "他们", "还是", "就是", "不是", "没有", "已经", "如果", "因为", "所以",
    "表情包", "动画表情", "图片", "语音", "视频", "引用", "系统消息",
})
_CLAUSE_SPLIT_RE = re.compile(r"[的了是在有和与把被让给对就都也还又去到说看问想那这什怎几哪吗呢吧啊呀哦噢，。！？、：；,.!?:;()（）【】「」\"'\s]+")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{3,24}")


def _extract_salient_terms(text: str) -> list[str]:
    terms: list[str] = []
    for tok in _ASCII_TOKEN_RE.findall(text):
        low = tok.lower()
        if low not in _STOPWORDS and low not in terms:
            terms.append(tok)
    for seg in _CLAUSE_SPLIT_RE.split(text):
        cjk = "".join(ch for ch in seg if "\u4e00" <= ch <= "\u9fff")
        if 2 <= len(cjk) <= 8 and cjk not in _STOPWORDS and cjk not in terms:
            terms.append(cjk)
        elif len(cjk) > 8:
            for width in (4, 3):
                for idx in range(0, len(cjk) - width + 1, 2):
                    gram = cjk[idx : idx + width]
                    if gram not in _STOPWORDS and gram not in terms:
                        terms.append(gram)
    terms.sort(key=len, reverse=True)
    return terms[:8]


def default_index_path() -> Path:
    explicit = os.environ.get("AI_HELP_CHAT_INDEX_DB", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    try:
        from app import settings
        cfg_parent = Path(settings._CONFIG).resolve().parent
        return cfg_parent / "data" / "agent_chat_index.sqlite3"
    except Exception:
        root = (
            Path(sys.executable).resolve().parent
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1]
        )
        return root / "data" / "agent_chat_index.sqlite3"


def make_conv_id(platform: str, account: str, kind: str, peer: str) -> str:
    return f"{platform}:{account or 'default'}:{kind}:{peer}"


def iso_cn(ts: int | None) -> str | None:
    return datetime.fromtimestamp(int(ts), CN_TZ).isoformat() if ts else None


def parse_date_bounds(date_from: str | None = None, date_to: str | None = None) -> tuple[int | None, int | None]:
    def _parse_one(val: str | None, is_end: bool) -> int | None:
        if not val:
            return None
        s = str(val).strip()
        if not s:
            return None
        d = datetime.now(CN_TZ).date() if s.lower() == "today" else date.fromisoformat(s)
        dt = datetime.combine(d, dtime.min, CN_TZ)
        if is_end:
            dt += timedelta(days=1)
        return int(dt.timestamp())

    start_ts = _parse_one(date_from, False)
    end_ts = _parse_one(date_to, True)
    if start_ts is not None and end_ts is not None and start_ts >= end_ts:
        raise ValueError("开始日期不能晚于结束日期")
    return start_ts, end_ts


class AgentChatDB:
    """Thread-safe SQLite + FTS5 unified chat history index."""

    def __init__(self, db_path: str | Path | None = None):
        self.path = Path(db_path) if db_path else default_index_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._fts_enabled = False
        self._fts_trigram = False
        default_p = default_index_path()
        try:
            is_default_db = self.path.resolve() == default_p.resolve()
        except OSError:
            is_default_db = False
        self._qq_archive_cfg: Path | None = _resolve_default_qq_cfg() if is_default_db else None
        self._db = sqlite3.connect(str(self.path), timeout=15, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._db.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                PRAGMA busy_timeout=5000;

                CREATE TABLE IF NOT EXISTS conversations (
                    conv_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    account TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    peer TEXT NOT NULL,
                    peer_uin TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    remark TEXT NOT NULL DEFAULT '',
                    nickname TEXT NOT NULL DEFAULT '',
                    last_summary TEXT NOT NULL DEFAULT '',
                    last_ts INTEGER NOT NULL DEFAULT 0,
                    msg_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_conv_plat_ts ON conversations(platform, last_ts DESC);

                CREATE TABLE IF NOT EXISTS messages (
                    uid TEXT PRIMARY KEY,
                    conv_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    account TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    peer TEXT NOT NULL,
                    ts INTEGER NOT NULL,
                    mine INTEGER NOT NULL DEFAULT 0,
                    sender TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_msg_conv_ts ON messages(conv_id, ts DESC);
                CREATE INDEX IF NOT EXISTS idx_msg_ts ON messages(ts DESC);

                CREATE TABLE IF NOT EXISTS watermarks (
                    source_key TEXT PRIMARY KEY,
                    cursor_val TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            for tokenizer, is_tri in (("trigram", True), ("unicode61", False)):
                try:
                    self._db.executescript(
                        f"""
                        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                            text,
                            sender,
                            conv_id UNINDEXED,
                            content='messages',
                            content_rowid='rowid',
                            tokenize='{tokenizer}'
                        );
                        CREATE TRIGGER IF NOT EXISTS trg_msg_ai AFTER INSERT ON messages BEGIN
                            INSERT INTO messages_fts(rowid, text, sender, conv_id)
                            VALUES (new.rowid, new.text, new.sender, new.conv_id);
                        END;
                        CREATE TRIGGER IF NOT EXISTS trg_msg_ad AFTER DELETE ON messages BEGIN
                            INSERT INTO messages_fts(messages_fts, rowid, text, sender, conv_id)
                            VALUES ('delete', old.rowid, old.text, old.sender, old.conv_id);
                        END;
                        CREATE TRIGGER IF NOT EXISTS trg_msg_au AFTER UPDATE ON messages BEGIN
                            INSERT INTO messages_fts(messages_fts, rowid, text, sender, conv_id)
                            VALUES ('delete', old.rowid, old.text, old.sender, old.conv_id);
                            INSERT INTO messages_fts(rowid, text, sender, conv_id)
                            VALUES (new.rowid, new.text, new.sender, new.conv_id);
                        END;
                        """
                    )
                    self._fts_enabled = True
                    self._fts_trigram = is_tri
                    break
                except sqlite3.OperationalError:
                    continue
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(conversations)").fetchall()}
            if "last_summary" not in cols:
                self._db.execute("ALTER TABLE conversations ADD COLUMN last_summary TEXT NOT NULL DEFAULT ''")
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _read_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def upsert_conversations(self, platform: str, account: str, rows: list[dict]) -> int:
        if not rows:
            return 0
        now = time.time()
        acct = str(account or "default")
        staged = []
        for r in rows:
            kind = str(r.get("kind") or "private")
            peer = str(r.get("peer") or "").strip()
            if not peer:
                continue
            row_acct = str(r.get("account") or acct)
            conv_id = make_conv_id(platform, row_acct, kind, peer)
            summary = " ".join(_clean_ctrl(r.get("summary") or "").split())[:160]
            staged.append((
                conv_id,
                platform,
                row_acct,
                kind,
                peer,
                str(r.get("peer_uin") or peer),
                _clean_ctrl(r.get("display_name") or r.get("title") or peer) or peer,
                _clean_ctrl(r.get("remark") or ""),
                _clean_ctrl(r.get("nickname") or ""),
                summary,
                int(r.get("last_ts") or 0),
                int(r.get("count") or 0),
                now,
            ))
        if not staged:
            return 0
        with self._lock:
            self._db.executemany(
                """
                INSERT INTO conversations(
                    conv_id, platform, account, kind, peer, peer_uin,
                    display_name, remark, nickname, last_summary, last_ts, msg_count, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(conv_id) DO UPDATE SET
                    peer_uin=excluded.peer_uin,
                    display_name=CASE WHEN excluded.display_name!='' THEN excluded.display_name ELSE conversations.display_name END,
                    remark=CASE WHEN excluded.remark!='' THEN excluded.remark ELSE conversations.remark END,
                    nickname=CASE WHEN excluded.nickname!='' THEN excluded.nickname ELSE conversations.nickname END,
                    last_summary=CASE
                        WHEN excluded.last_summary!='' AND excluded.last_ts>=conversations.last_ts THEN excluded.last_summary
                        WHEN conversations.last_summary='' THEN excluded.last_summary
                        ELSE conversations.last_summary
                    END,
                    last_ts=MAX(conversations.last_ts, excluded.last_ts),
                    msg_count=MAX(conversations.msg_count, excluded.msg_count),
                    updated_at=excluded.updated_at
                """,
                staged,
            )
            self._db.commit()
        return len(staged)

    def ingest_messages(self, meta: dict, rows: list[dict]) -> int:
        """Upsert normalized messages (`id`, `ts`, `mine`, `sender`, `text`/`rich_text`, `revoked`) for one chat."""
        if not meta or not rows:
            return 0
        platform = str(meta.get("platform") or "qq")
        account = str(meta.get("account") or "default")
        kind = str(meta.get("kind") or "private")
        peer = str(meta.get("peer") or "").strip()
        if not peer:
            return 0
        conv_id = make_conv_id(platform, account, kind, peer)
        now = time.time()
        msg_params = []
        max_ts = int(meta.get("last_ts") or 0)
        newest_pair: tuple[int, str] = (-1, "")
        for m in rows:
            mid = str(m.get("id") or "").strip()
            ts = int(m.get("ts") or 0)
            body = str(m.get("rich_text") or m.get("text") or "").strip()
            revoked = 1 if m.get("revoked") else 0
            if not mid or ts <= 0 or (not body and not revoked):
                continue
            if ts > max_ts:
                max_ts = ts
            uid = f"{conv_id}:{mid}"
            mine = 1 if m.get("mine") else 0
            sender = "我" if mine else str(m.get("sender") or meta.get("display_name") or "对方").strip()
            if not revoked and ts >= newest_pair[0]:
                newest_pair = (ts, f"{sender}: {' '.join(body.split())[:120]}")
            msg_params.append((uid, conv_id, platform, account, kind, peer, ts, mine, sender, body, revoked))
        if not msg_params:
            return 0
        latest_summary = newest_pair[1] or " ".join(str(meta.get("summary") or "").split())[:160]
        with self._lock:
            self._db.execute(
                """
                INSERT INTO conversations(
                    conv_id, platform, account, kind, peer, peer_uin,
                    display_name, remark, nickname, last_summary, last_ts, msg_count, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(conv_id) DO UPDATE SET
                    display_name=CASE WHEN excluded.display_name!='' THEN excluded.display_name ELSE conversations.display_name END,
                    last_summary=CASE WHEN excluded.last_summary!='' AND excluded.last_ts>=conversations.last_ts THEN excluded.last_summary ELSE conversations.last_summary END,
                    last_ts=MAX(conversations.last_ts, excluded.last_ts),
                    updated_at=excluded.updated_at
                """,
                (
                    conv_id, platform, account, kind, peer,
                    str(meta.get("peer_uin") or peer),
                    str(meta.get("display_name") or peer),
                    str(meta.get("remark") or ""),
                    str(meta.get("nickname") or ""),
                    latest_summary,
                    max_ts, len(msg_params), now,
                ),
            )
            self._db.executemany(
                """
                INSERT INTO messages(uid, conv_id, platform, account, kind, peer, ts, mine, sender, text, revoked)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(uid) DO UPDATE SET
                    text=excluded.text,
                    sender=excluded.sender,
                    revoked=excluded.revoked
                WHERE messages.text!=excluded.text OR messages.revoked!=excluded.revoked
                """,
                msg_params,
            )
            cnt = self._db.execute("SELECT count(*) FROM messages WHERE conv_id=? AND revoked=0", (conv_id,)).fetchone()[0]
            self._db.execute("UPDATE conversations SET msg_count=?, last_ts=MAX(last_ts, ?) WHERE conv_id=?", (cnt, max_ts, conv_id))
            self._db.commit()
        return len(msg_params)

    def sync_qq_archive(
        self,
        archive_config_path: str | Path | None = None,
        *,
        batch_limit: int = 25000,
        qq_peers: list[str] | None = None,
        sync_live: bool = False,
    ) -> dict:
        """Incrementally index conversations & messages from QQ `archive.sqlite3`."""
        cfg_path = Path(archive_config_path) if archive_config_path else (self._qq_archive_cfg or _resolve_default_qq_cfg())
        if not cfg_path.is_file():
            return {"ok": False, "reason": "qq_config_not_found", "indexed": 0}
        self._qq_archive_cfg = cfg_path
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {"ok": False, "reason": "qq_config_invalid", "indexed": 0}
        account = str(cfg.get("account") or "").strip()
        owner_uid = str(cfg.get("owner_uid") or "").strip()
        db_file = cfg_path.resolve().parent / "data" / "archive.sqlite3"
        if not account or not db_file.is_file():
            return {"ok": False, "reason": "qq_db_not_found", "indexed": 0}

        live_targets: list[tuple[str, str]] = []
        requested_peers = [str(p).strip() for p in (qq_peers or []) if str(p).strip()]
        if sync_live:
            with closing(sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5)) as qdb:
                qdb.row_factory = sqlite3.Row
                for p in requested_peers:
                    matched = qdb.execute(
                        "SELECT kind, coalesce(nullif(peer_uin,''), peer) target FROM conversations "
                        "WHERE account=? AND (peer=? OR peer_uin=?) ORDER BY last_ts DESC",
                        (account, p, p),
                    ).fetchall()
                    if matched:
                        for mr in matched:
                            live_targets.append((str(mr["kind"]), str(mr["target"])))
                    else:
                        live_targets.append(("private", p))
                        if p.isdigit():
                            live_targets.append(("group", p))
                if sync_live and not requested_peers:
                    cutoff_live = int(time.time()) - 86400
                    recent_priv = qdb.execute(
                        "SELECT kind, coalesce(nullif(peer_uin,''), peer) target FROM conversations "
                        "WHERE account=? AND kind='private' AND last_ts>=? ORDER BY last_ts DESC LIMIT 3",
                        (account, cutoff_live),
                    ).fetchall()
                    for mr in recent_priv:
                        live_targets.append((str(mr["kind"]), str(mr["target"])))
            if live_targets:
                _request_qq_live_peer_sync(cfg, live_targets, timeout=2.5)

        wm_key = f"qq:{account}:{db_file}"
        if requested_peers:
            wm_key += ":" + json.dumps(sorted(set(requested_peers)))
        with self._lock:
            wm_row = self._db.execute("SELECT cursor_val FROM watermarks WHERE source_key=?", (wm_key,)).fetchone()
        cursor = json.loads(wm_row[0]) if wm_row else {"last_id": 0, "last_seen": 0.0}
        last_id = int(cursor.get("last_id") or 0)
        last_seen = float(cursor.get("last_seen") or 0.0)

        with closing(sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5)) as qdb:
            qdb.row_factory = sqlite3.Row
            contact_cols = {r[1] for r in qdb.execute("PRAGMA table_info(contacts)").fetchall()}
            msg_cols = {r[1] for r in qdb.execute("PRAGMA table_info(messages)").fetchall()}
            has_contact_uin = "uin" in contact_cols
            has_last_seen = "last_seen" in msg_cols
            lseen_expr = "m.last_seen" if has_last_seen else "0.0 AS last_seen"
            sender_join = "LEFT JOIN contacts p ON p.uid=m.sender"
            if has_contact_uin:
                sender_expr = (
                    "coalesce(nullif(m.sender_name,''), nullif(p.remark,''), nullif(p.nickname,''), "
                    "(SELECT coalesce(nullif(pu.remark,''), nullif(pu.nickname,'')) FROM contacts pu WHERE pu.uin=m.sender_uin LIMIT 1), "
                    "m.sender_uin)"
                )
            else:
                sender_expr = "coalesce(nullif(m.sender_name,''), nullif(p.remark,''), nullif(p.nickname,''), m.sender_uin)"

            conv_rows = [
                dict(r)
                for r in qdb.execute(
                    """
                    SELECT c.account, c.kind, c.peer, c.peer_uin, c.count, c.last_ts,
                           coalesce(p.remark,'') remark, coalesce(p.nickname,'') nickname,
                           coalesce(nullif(c.title,''), nullif(p.remark,''), nullif(p.nickname,''), c.peer_uin) display_name
                    FROM conversations c LEFT JOIN contacts p ON p.uid=c.peer
                    WHERE c.account=?
                    """,
                    (account,),
                )
            ]
            scope_sql = ""
            scope_params = []
            if requested_peers:
                targets = set(requested_peers)
                conv_rows = [r for r in conv_rows if str(r["peer"]) in targets or str(r["peer_uin"]) in targets]
                if not conv_rows:
                    return {"ok": True, "conversations": 0, "indexed": 0}
                scope_params = [v for r in conv_rows for v in (r["kind"], r["peer"])]
                scope_sql = " AND (m.kind, m.peer) IN (" + ",".join("(?,?)" for _ in conv_rows) + ")"
            if last_id == 0:
                if scope_sql:
                    # Start with the latest matching rows even for a rarely contacted peer.
                    boundary = qdb.execute(
                        "SELECT m.id FROM messages m WHERE m.account=?" + scope_sql +
                        " ORDER BY m.id DESC LIMIT 1 OFFSET ?", (account, *scope_params, batch_limit),
                    ).fetchone()
                    start_id = boundary[0] if boundary else 0
                else:
                    max_id = int(qdb.execute("SELECT coalesce(MAX(id), 0) FROM messages").fetchone()[0] or 0)
                    start_id = max(0, max_id - batch_limit)
            else:
                start_id = last_id
            # Use `+m.account=?` so SQLite uses INTEGER PRIMARY KEY (m.id>?) instead of building a temp B-tree on multi-million-row archives
            msg_rows = list(qdb.execute(
                f"""
                SELECT m.id, m.kind, m.peer, m.sender, m.sender_uin, m.ts, m.text, m.revoked, {lseen_expr},
                       {sender_expr} display_sender
                FROM messages m {sender_join}
                WHERE m.id>? AND +m.account=?{scope_sql}
                ORDER BY m.id ASC LIMIT ?
                """,
                (start_id, account, *scope_params, batch_limit),
            ).fetchall())
            if last_seen > 0 and has_last_seen:
                # Bound m.id > rev_floor so SQLite uses PRIMARY KEY range scan instead of scanning millions of historical rows
                rev_floor = max(0, start_id - max(batch_limit, 25000))
                rev_rows = qdb.execute(
                    f"""
                    SELECT m.id, m.kind, m.peer, m.sender, m.sender_uin, m.ts, m.text, m.revoked, m.last_seen,
                           {sender_expr} display_sender
                    FROM messages m {sender_join}
                    WHERE m.id>? AND m.id<=? AND m.revoked=1 AND m.last_seen>? AND +m.account=?{scope_sql}
                    LIMIT 500
                    """,
                    (rev_floor, start_id, last_seen, account, *scope_params),
                ).fetchall()
                msg_rows.extend(rev_rows)

        self.upsert_conversations("qq", account, conv_rows)
        if not msg_rows:
            return {"ok": True, "conversations": len(conv_rows), "indexed": 0}

        staged = []
        touched_convs = set()
        new_last_id = last_id
        new_last_seen = last_seen
        for r in msg_rows:
            mid = int(r["id"])
            if mid > new_last_id:
                new_last_id = mid
            lseen = float(r["last_seen"] or 0.0)
            if lseen > new_last_seen:
                new_last_seen = lseen
            kind = str(r["kind"])
            peer = str(r["peer"])
            conv_id = make_conv_id("qq", account, kind, peer)
            touched_convs.add(conv_id)
            sender_raw = str(r["sender"] or "")
            sender_uin = str(r["sender_uin"] or "")
            mine = 1 if ((owner_uid and sender_raw == owner_uid) or sender_uin == account or sender_raw == account) else 0
            sender = "我" if mine else (_clean_ctrl(r["display_sender"]) or sender_uin or "对方")
            body = "[已撤回]" if r["revoked"] else str(r["text"] or "").strip()
            if not body and not r["revoked"]:
                continue
            staged.append((f"{conv_id}:{mid}", conv_id, "qq", account, kind, peer, int(r["ts"] or 0), mine, sender, body, int(r["revoked"] or 0)))

        with self._lock:
            if staged:
                self._db.executemany(
                    """
                    INSERT INTO messages(uid, conv_id, platform, account, kind, peer, ts, mine, sender, text, revoked)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(uid) DO UPDATE SET
                        text=excluded.text,
                        sender=excluded.sender,
                        revoked=excluded.revoked
                    """,
                    staged,
                )
                for cid in touched_convs:
                    cnt, m_ts = self._db.execute(
                        "SELECT count(*), coalesce(MAX(ts), 0) FROM messages WHERE conv_id=? AND revoked=0",
                        (cid,),
                    ).fetchone()
                    latest_row = self._db.execute(
                        "SELECT sender, text FROM messages WHERE conv_id=? AND revoked=0 ORDER BY ts DESC, rowid DESC LIMIT 1",
                        (cid,),
                    ).fetchone()
                    latest_sum = (
                        f"{latest_row['sender']}: {' '.join(_clean_ctrl(latest_row['text']).split())[:120]}"
                        if latest_row
                        else ""
                    )
                    self._db.execute(
                        """
                        UPDATE conversations SET
                            msg_count=MAX(msg_count, ?),
                            last_ts=MAX(last_ts, ?),
                            last_summary=CASE WHEN ?!='' THEN ? ELSE last_summary END
                        WHERE conv_id=?
                        """,
                        (cnt, m_ts, latest_sum, latest_sum, cid),
                    )
            self._db.execute(
                """
                INSERT INTO watermarks(source_key, cursor_val, updated_at) VALUES (?,?,?)
                ON CONFLICT(source_key) DO UPDATE SET cursor_val=excluded.cursor_val, updated_at=excluded.updated_at
                """,
                (wm_key, json.dumps({"last_id": new_last_id, "last_seen": new_last_seen}), time.time()),
            )
            self._db.commit()
        return {"ok": True, "conversations": len(conv_rows), "indexed": len(staged)}

    def _ensure_qq_conv_fresh_and_backfilled(self, conv_id: str, *, min_rows: int = 100, sync_live: bool = False) -> None:
        """Pull live OneBot messages for a QQ conversation and backfill older rows from archive.sqlite3 on demand."""
        cfg_path = self._qq_archive_cfg
        if not cfg_path or not cfg_path.is_file() or not conv_id.startswith("qq:"):
            return
        parts = conv_id.split(":", 3)
        if len(parts) != 4:
            return
        _, account, kind, peer = parts
        if sync_live:
            self.sync_qq_archive(cfg_path, qq_peers=[peer], sync_live=True)
        with closing(self._read_conn()) as conn:
            indexed_cnt = conn.execute(
                "SELECT count(*) FROM messages WHERE conv_id=? AND revoked=0",
                (conv_id,),
            ).fetchone()[0]
        if indexed_cnt >= min_rows:
            return
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        if str(cfg.get("account") or "").strip() != account:
            return
        owner_uid = str(cfg.get("owner_uid") or "").strip()
        db_file = cfg_path.resolve().parent / "data" / "archive.sqlite3"
        if not db_file.is_file():
            return
        fetch_lim = max(200, min(1000, int(min_rows)))
        with closing(sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5)) as qdb:
            qdb.row_factory = sqlite3.Row
            contact_cols = {r[1] for r in qdb.execute("PRAGMA table_info(contacts)").fetchall()}
            sender_join = "LEFT JOIN contacts p ON p.uid=m.sender"
            if "uin" in contact_cols:
                sender_expr = (
                    "coalesce(nullif(m.sender_name,''), nullif(p.remark,''), nullif(p.nickname,''), "
                    "(SELECT coalesce(nullif(pu.remark,''), nullif(pu.nickname,'')) FROM contacts pu WHERE pu.uin=m.sender_uin LIMIT 1), "
                    "m.sender_uin)"
                )
            else:
                sender_expr = "coalesce(nullif(m.sender_name,''), nullif(p.remark,''), nullif(p.nickname,''), m.sender_uin)"
            rows = qdb.execute(
                f"""
                SELECT m.id, m.ts, m.sender, m.sender_uin, m.text, m.revoked,
                       {sender_expr} display_sender
                FROM messages m {sender_join}
                WHERE m.account=? AND m.kind=? AND m.peer=?
                ORDER BY m.ts DESC, m.id DESC LIMIT ?
                """,
                (account, kind, peer, fetch_lim),
            ).fetchall()
        if not rows:
            return
        staged = []
        for r in rows:
            mid = int(r["id"])
            sender_raw = str(r["sender"] or "")
            sender_uin = str(r["sender_uin"] or "")
            mine = 1 if ((owner_uid and sender_raw == owner_uid) or sender_uin == account or sender_raw == account) else 0
            sender = "我" if mine else (_clean_ctrl(r["display_sender"]) or sender_uin or "对方")
            body = "[已撤回]" if r["revoked"] else str(r["text"] or "").strip()
            if not body and not r["revoked"]:
                continue
            staged.append((f"{conv_id}:{mid}", conv_id, "qq", account, kind, peer, int(r["ts"] or 0), mine, sender, body, int(r["revoked"] or 0)))
        if not staged:
            return
        with self._lock:
            self._db.executemany(
                """
                INSERT INTO messages(uid, conv_id, platform, account, kind, peer, ts, mine, sender, text, revoked)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(uid) DO UPDATE SET
                    text=excluded.text,
                    sender=excluded.sender,
                    revoked=excluded.revoked
                """,
                staged,
            )
            self._db.commit()

    def _merge_legacy_wechat_account(self, canonical_acct: str, legacy_acct: str) -> None:
        """Consolidate rows previously indexed under `archive_dir.name` into canonical `account_prefix`."""
        if not canonical_acct or not legacy_acct or canonical_acct == legacy_acct:
            return
        old_prefix = f"wechat:{legacy_acct}:"
        new_prefix = f"wechat:{canonical_acct}:"
        with self._lock:
            has_old = self._db.execute(
                "SELECT 1 FROM conversations WHERE platform='wechat' AND account=? LIMIT 1",
                (legacy_acct,),
            ).fetchone()
            if not has_old:
                has_old = self._db.execute(
                    "SELECT 1 FROM messages WHERE platform='wechat' AND account=? LIMIT 1",
                    (legacy_acct,),
                ).fetchone()
            if not has_old:
                return
            plen = len(old_prefix) + 1
            self._db.execute(
                """
                INSERT INTO conversations(
                    conv_id, platform, account, kind, peer, peer_uin,
                    display_name, remark, nickname, last_summary, last_ts, msg_count, updated_at
                )
                SELECT ? || substr(conv_id, ?), platform, ?, kind, peer, peer_uin,
                       display_name, remark, nickname, last_summary, last_ts, msg_count, updated_at
                FROM conversations
                WHERE platform='wechat' AND account=?
                ON CONFLICT(conv_id) DO UPDATE SET
                    display_name=CASE WHEN conversations.display_name='' THEN excluded.display_name ELSE conversations.display_name END,
                    remark=CASE WHEN conversations.remark='' THEN excluded.remark ELSE conversations.remark END,
                    nickname=CASE WHEN conversations.nickname='' THEN excluded.nickname ELSE conversations.nickname END,
                    last_summary=CASE WHEN conversations.last_summary='' THEN excluded.last_summary ELSE conversations.last_summary END,
                    last_ts=MAX(conversations.last_ts, excluded.last_ts),
                    msg_count=MAX(conversations.msg_count, excluded.msg_count)
                """,
                (new_prefix, plen, canonical_acct, legacy_acct),
            )
            self._db.execute(
                """
                INSERT OR IGNORE INTO messages(uid, conv_id, platform, account, kind, peer, ts, mine, sender, text, revoked)
                SELECT ? || substr(uid, ?), ? || substr(conv_id, ?), platform, ?, kind, peer, ts, mine, sender, text, revoked
                FROM messages
                WHERE platform='wechat' AND account=?
                """,
                (new_prefix, plen, new_prefix, plen, canonical_acct, legacy_acct),
            )
            self._db.execute("DELETE FROM messages WHERE platform='wechat' AND account=?", (legacy_acct,))
            self._db.execute("DELETE FROM conversations WHERE platform='wechat' AND account=?", (legacy_acct,))
            self._db.execute("DELETE FROM watermarks WHERE source_key LIKE ?", (f"wechat:{legacy_acct}:%",))
            self._db.execute(
                """
                UPDATE conversations SET
                    msg_count=(SELECT count(*) FROM messages m WHERE m.conv_id=conversations.conv_id AND m.revoked=0),
                    last_ts=MAX(last_ts, COALESCE((SELECT MAX(ts) FROM messages m WHERE m.conv_id=conversations.conv_id), 0))
                WHERE platform='wechat' AND account=?
                """,
                (canonical_acct,),
            )
            self._db.commit()

    def sync_wechat_moect(
        self,
        moect_reader=None,
        *,
        moect_root: str | Path | None = None,
        max_convs: int = 25,
        per_conv_limit: int = 200,
        peers: list[str] | None = None,
    ) -> dict:
        """Incrementally index WeChat conversations and recent history via MoectReader."""
        owns_reader = moect_reader is None
        reader = moect_reader
        if reader is None:
            from app.wechat_moect import MoectReader
            reader = MoectReader(moect_root)
        try:
            if not reader.configured:
                return {"ok": False, "reason": "wechat_not_configured", "indexed": 0}
            legacy_acct = reader.archive_dir.name if getattr(reader, "archive_dir", None) else ""
            account = str(getattr(reader, "account_prefix", "") or legacy_acct or "default")
            if legacy_acct and legacy_acct != account:
                self._merge_legacy_wechat_account(account, legacy_acct)
            convs = reader.list_conversations(2000, include_snapshot_tables=True)
            for c in convs:
                c["account"] = account
            peer_filter = {str(p).strip() for p in (peers or []) if str(p).strip()}
            if peer_filter:
                by_peer = {str(c.get("peer") or ""): c for c in convs}
                target_convs = [
                    by_peer.get(p) or {"peer": p, "kind": "group" if p.endswith("@chatroom") else "private", "account": account}
                    for p in peer_filter
                ]
            else:
                target_convs = convs[:max(0, int(max_convs))]
            self.upsert_conversations("wechat", account, target_convs if peer_filter else convs)
            total_msgs = 0
            for conv in target_convs:
                peer = str(conv.get("peer") or "").strip()
                kind = str(conv.get("kind") or ("group" if peer.endswith("@chatroom") else "private"))
                last_ts = int(conv.get("last_ts") or 0)
                if not peer:
                    continue
                wm_key = f"wechat:{account}:{peer}"
                with self._lock:
                    wm = self._db.execute("SELECT cursor_val FROM watermarks WHERE source_key=?", (wm_key,)).fetchone()
                    existing_cnt = self._db.execute(
                        "SELECT msg_count FROM conversations WHERE conv_id=?",
                        (make_conv_id("wechat", account, kind, peer),),
                    ).fetchone()
                has_msgs = bool(existing_cnt and int(existing_cnt[0] or 0) > 0)
                prev_ts = int(wm[0]) if (wm and str(wm[0]).isdigit()) else -1
                if not peer_filter and has_msgs and prev_ts >= 0 and last_ts > 0 and last_ts <= prev_ts:
                    continue
                rows = reader.read_messages(peer, per_conv_limit)
                if rows:
                    total_msgs += self.ingest_messages(
                        {**conv, "platform": "wechat", "account": account, "kind": kind, "peer": peer},
                        rows,
                    )
                    newest = max(int(r.get("ts") or 0) for r in rows)
                    with self._lock:
                        self._db.execute(
                            """
                            INSERT INTO watermarks(source_key, cursor_val, updated_at) VALUES (?,?,?)
                            ON CONFLICT(source_key) DO UPDATE SET cursor_val=excluded.cursor_val, updated_at=excluded.updated_at
                            """,
                            (wm_key, str(max(last_ts, newest)), time.time()),
                        )
                        self._db.commit()
            return {"ok": True, "conversations": len(convs), "indexed": total_msgs}
        finally:
            if owns_reader and reader is not None:
                reader.close()

    def sync_all(
        self,
        *,
        archive_config_path: str | Path | None = None,
        moect_root: str | Path | None = None,
        max_wechat_convs: int = 25,
        platform: str = "all",
        wechat_peers: list[str] | None = None,
        qq_peers: list[str] | None = None,
        sync_live: bool = False,
    ) -> dict:
        if platform not in ("qq", "wechat", "all"):
            raise ValueError("未知平台")
        for selected in (qq_peers, wechat_peers):
            if selected is not None and (not isinstance(selected, list) or not selected or
                                         any(not isinstance(p, str) or not p.strip() for p in selected)):
                raise ValueError("请提供有效的会话标识")
        if platform == "all" and bool(qq_peers) != bool(wechat_peers):
            platform = "qq" if qq_peers else "wechat"
        if (platform == "qq" and wechat_peers) or (platform == "wechat" and qq_peers):
            raise ValueError("会话与平台不匹配")
        qq_res = (
            self.sync_qq_archive(archive_config_path, qq_peers=qq_peers, sync_live=sync_live)
            if platform in ("all", "qq")
            else {"ok": True, "skipped": True, "indexed": 0}
        )
        wx_res = (
            self.sync_wechat_moect(moect_root=moect_root, max_convs=max_wechat_convs, peers=wechat_peers)
            if platform in ("all", "wechat")
            else {"ok": True, "skipped": True, "indexed": 0}
        )
        return {"qq": qq_res, "wechat": wx_res, "stats": self.stats()}

    def list_conversations(
        self,
        query: str = "",
        *,
        platform: str = "all",
        kind: str = "all",
        limit: int = 30,
    ) -> list[dict]:
        lim = max(1, min(500, int(limit)))
        q = str(query or "").strip().lower()
        where = []
        params: list = []
        if platform in ("qq", "wechat"):
            where.append("platform=?")
            params.append(platform)
        if kind in ("private", "group"):
            where.append("kind=?")
            params.append(kind)
        if q:
            where.append(
                "(instr(lower(display_name),?)>0 OR instr(lower(remark),?)>0 "
                "OR instr(lower(nickname),?)>0 OR instr(lower(peer),?)>0 OR instr(lower(peer_uin),?)>0)"
            )
            params.extend([q] * 5)
        sql = """
            SELECT c.*,
                   CASE
                       WHEN c.last_summary!='' THEN c.last_summary
                       ELSE COALESCE(
                           (SELECT m.sender || ': ' || substr(m.text, 1, 120)
                            FROM messages m
                            WHERE m.conv_id=c.conv_id AND m.revoked=0
                            ORDER BY m.ts DESC LIMIT 1),
                           ''
                       )
                   END AS resolved_summary
            FROM conversations c
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY c.last_ts DESC LIMIT ?"
        params.append(lim)
        with closing(self._read_conn()) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "conv_id": r["conv_id"],
                "platform": r["platform"],
                "account": r["account"],
                "kind": r["kind"],
                "peer": r["peer"],
                "peer_uin": r["peer_uin"],
                "display_name": r["display_name"],
                "remark": r["remark"],
                "nickname": r["nickname"],
                "summary": r["resolved_summary"],
                "msg_count": r["msg_count"],
                "last_ts": r["last_ts"],
                "last_message_time": iso_cn(r["last_ts"]),
            }
            for r in rows
        ]

    def resolve_conv_id(
        self,
        conv_id: str | None = None,
        *,
        platform: str | None = None,
        peer: str | None = None,
        kind: str | None = None,
    ) -> str | None:
        if conv_id:
            return str(conv_id).strip()
        if not peer:
            return None
        where = ["(peer=? OR peer_uin=?)"]
        params: list = [str(peer), str(peer)]
        if platform in ("qq", "wechat"):
            where.append("platform=?")
            params.append(platform)
        if kind in ("private", "group"):
            where.append("kind=?")
            params.append(kind)
        sql = "SELECT conv_id FROM conversations WHERE " + " AND ".join(where) + " LIMIT 2"
        with closing(self._read_conn()) as conn:
            rows = conn.execute(sql, params).fetchall()
        if len(rows) > 1:
            raise ValueError("匹配到多个会话，请指定 conv_id")
        return str(rows[0]["conv_id"]) if rows else None

    def get_messages(
        self,
        conv_id: str | None = None,
        *,
        platform: str | None = None,
        peer: str | None = None,
        kind: str | None = None,
        query: str = "",
        date_from: str | None = None,
        date_to: str | None = None,
        before_ts: int | None = None,
        limit: int = 100,
        sync_live: bool = False,
    ) -> dict:
        lim = max(1, min(1000, int(limit)))
        cid = self.resolve_conv_id(conv_id, platform=platform, peer=peer, kind=kind)
        if not cid and platform in (None, "qq") and peer and self._qq_archive_cfg:
            self.sync_qq_archive(self._qq_archive_cfg, qq_peers=[str(peer)], sync_live=sync_live)
            cid = self.resolve_conv_id(conv_id, platform=platform, peer=peer, kind=kind)
        if not cid:
            raise ValueError("未找到匹配的会话，请先调用会话列表确认 conv_id 或 peer")
        if cid.startswith("qq:") and self._qq_archive_cfg:
            self._ensure_qq_conv_fresh_and_backfilled(cid, min_rows=lim, sync_live=sync_live)
        start_ts, end_ts = parse_date_bounds(date_from, date_to)
        where = ["conv_id=?", "revoked=0"]
        params: list = [cid]
        if start_ts is not None:
            where.append("ts>=?")
            params.append(start_ts)
        if end_ts is not None:
            where.append("ts<?")
            params.append(end_ts)
        if before_ts is not None:
            where.append("ts<?")
            params.append(int(before_ts))
        q = str(query or "").strip()
        if q:
            where.append("instr(lower(text), lower(?))>0")
            params.append(q)
        sql = f"SELECT uid, ts, mine, sender, text FROM messages WHERE {' AND '.join(where)} ORDER BY ts DESC, rowid DESC LIMIT ?"
        params.append(lim + 1)
        with closing(self._read_conn()) as conn:
            rows = conn.execute(sql, params).fetchall()
        has_more = len(rows) > lim
        sliced = list(reversed(rows[:lim]))
        return {
            "conv_id": cid,
            "has_more": has_more,
            "count": len(sliced),
            "messages": [
                {
                    "uid": r["uid"],
                    "ts": r["ts"],
                    "time": iso_cn(r["ts"]),
                    "mine": bool(r["mine"]),
                    "sender": r["sender"],
                    "text": r["text"],
                }
                for r in sliced
            ],
        }

    def search_messages(
        self,
        query: str,
        *,
        platform: str = "all",
        conv_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 30,
    ) -> list[dict]:
        q = str(query or "").strip()
        if not q:
            raise ValueError("搜索关键词不能为空")
        lim = max(1, min(200, int(limit)))
        start_ts, end_ts = parse_date_bounds(date_from, date_to)
        where = ["m.revoked=0"]
        params: list = []
        use_fts = self._fts_enabled and (
            (self._fts_trigram and len(q) >= 3) or (not self._fts_trigram and q.isascii() and len(q) >= 3)
        )
        if use_fts:
            fts_escaped = '"' + q.replace('"', '""') + '"'
            join_sql = "FROM messages_fts f JOIN messages m ON m.rowid=f.rowid LEFT JOIN conversations c ON c.conv_id=m.conv_id"
            where.insert(0, "messages_fts MATCH ?")
            params.append(fts_escaped)
        else:
            join_sql = "FROM messages m LEFT JOIN conversations c ON c.conv_id=m.conv_id"
            where.append("(instr(lower(m.text), lower(?))>0 OR instr(lower(m.sender), lower(?))>0)")
            params.extend([q, q])

        if platform in ("qq", "wechat"):
            where.append("m.platform=?")
            params.append(platform)
        if conv_id:
            where.append("m.conv_id=?")
            params.append(conv_id)
        if start_ts is not None:
            where.append("m.ts>=?")
            params.append(start_ts)
        if end_ts is not None:
            where.append("m.ts<?")
            params.append(end_ts)

        sql = (
            "SELECT m.uid, m.conv_id, m.platform, m.kind, m.peer, m.ts, m.mine, m.sender, m.text, "
            "coalesce(c.display_name, m.peer) chat_name "
            f"{join_sql} WHERE {' AND '.join(where)} ORDER BY m.ts DESC, m.rowid DESC LIMIT ?"
        )
        params.append(lim)
        with closing(self._read_conn()) as conn:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                # Fallback to substring scan if FTS syntax rejects special characters
                fallback_where = [w for w in where if "MATCH" not in w]
                fallback_where.append("(instr(lower(m.text), lower(?))>0 OR instr(lower(m.sender), lower(?))>0)")
                fb_params = [*params[1:-1], q, q, lim]
                rows = conn.execute(
                    "SELECT m.uid, m.conv_id, m.platform, m.kind, m.peer, m.ts, m.mine, m.sender, m.text, "
                    f"coalesce(c.display_name, m.peer) chat_name FROM messages m LEFT JOIN conversations c ON c.conv_id=m.conv_id "
                    f"WHERE {' AND '.join(fallback_where)} ORDER BY m.ts DESC, m.rowid DESC LIMIT ?",
                    fb_params,
                ).fetchall()
        return [
            {
                "uid": r["uid"],
                "conv_id": r["conv_id"],
                "chat_name": r["chat_name"],
                "platform": r["platform"],
                "kind": r["kind"],
                "peer": r["peer"],
                "ts": r["ts"],
                "time": iso_cn(r["ts"]),
                "mine": bool(r["mine"]),
                "sender": r["sender"],
                "text": r["text"],
            }
            for r in rows
        ]

    def get_context_around(
        self,
        conv_id: str,
        center_ts: int,
        *,
        window: int = 10,
    ) -> list[dict]:
        win = max(1, min(100, int(window)))
        ts = int(center_ts)
        with closing(self._read_conn()) as conn:
            before = conn.execute(
                "SELECT uid, ts, mine, sender, text FROM messages WHERE conv_id=? AND revoked=0 AND ts<=? ORDER BY ts DESC, rowid DESC LIMIT ?",
                (conv_id, ts, win + 1),
            ).fetchall()
            after = conn.execute(
                "SELECT uid, ts, mine, sender, text FROM messages WHERE conv_id=? AND revoked=0 AND ts>? ORDER BY ts ASC, rowid ASC LIMIT ?",
                (conv_id, ts, win),
            ).fetchall()
        combined = list(reversed(before)) + list(after)
        return [
            {
                "uid": r["uid"],
                "ts": r["ts"],
                "time": iso_cn(r["ts"]),
                "mine": bool(r["mine"]),
                "sender": r["sender"],
                "text": r["text"],
            }
            for r in combined
        ]

    def recall_relevant_history(
        self,
        conv_id: str | None,
        recent_messages: list,
        *,
        before_ts: int | None = None,
        limit: int = 6,
    ) -> list[dict]:
        """Automatically retrieve older relevant messages from the same chat outside the active window."""
        if not conv_id or not recent_messages:
            return []
        tail_texts = []
        for item in recent_messages[-5:]:
            txt = item.get("text") if isinstance(item, dict) else (item[1] if len(item) >= 2 else "")
            if txt:
                tail_texts.append(str(txt))
        joined = " ".join(tail_texts)
        candidates = _extract_salient_terms(joined)
        if not candidates:
            return []

        with closing(self._read_conn()) as conn:
            if before_ts is None:
                # Exclude the most recent 25 rows already present in the immediate context window
                cutoff_row = conn.execute(
                    "SELECT ts FROM messages WHERE conv_id=? AND revoked=0 ORDER BY ts DESC, rowid DESC LIMIT 1 OFFSET 25",
                    (conv_id,),
                ).fetchone()
                if not cutoff_row:
                    return []
                cutoff = int(cutoff_row[0]) + 1
            else:
                cutoff = int(before_ts)

            hits_by_uid: dict[str, dict] = {}
            for kw in candidates:
                rows = conn.execute(
                    "SELECT uid, ts, mine, sender, text FROM messages "
                    "WHERE conv_id=? AND revoked=0 AND ts<? AND instr(lower(text), lower(?))>0 "
                    "ORDER BY ts DESC LIMIT ?",
                    (conv_id, cutoff, kw, limit),
                ).fetchall()
                for r in rows:
                    uid = str(r["uid"])
                    if uid not in hits_by_uid:
                        hits_by_uid[uid] = {
                            "uid": uid,
                            "ts": int(r["ts"]),
                            "date": datetime.fromtimestamp(int(r["ts"]), CN_TZ).strftime("%Y-%m-%d %H:%M"),
                            "mine": bool(r["mine"]),
                            "sender": str(r["sender"]),
                            "text": str(r["text"])[:240],
                            "matched": kw,
                        }
                    if len(hits_by_uid) >= limit:
                        break
                if len(hits_by_uid) >= limit:
                    break
        return sorted(hits_by_uid.values(), key=lambda x: x["ts"])

    def stats(self) -> dict:
        with closing(self._read_conn()) as conn:
            by_plat = {
                r["platform"]: {"conversations": r["convs"], "messages": r["msgs"]}
                for r in conn.execute(
                    "SELECT platform, count(*) convs, coalesce(sum(msg_count), 0) msgs FROM conversations GROUP BY platform"
                )
            }
            total_msgs = conn.execute("SELECT count(*) FROM messages WHERE revoked=0").fetchone()[0]
        return {
            "db_path": str(self.path),
            "fts_enabled": self._fts_enabled,
            "fts_trigram": self._fts_trigram,
            "total_messages": total_msgs,
            "platforms": by_plat,
        }


_SHARED_DB: AgentChatDB | None = None
_SHARED_LOCK = threading.Lock()


def shared_chat_db() -> AgentChatDB:
    global _SHARED_DB
    target = default_index_path()
    with _SHARED_LOCK:
        if _SHARED_DB is None or _SHARED_DB.path != target:
            if _SHARED_DB is not None:
                with contextlib.suppress(Exception):
                    _SHARED_DB.close()
            _SHARED_DB = AgentChatDB(target)
        return _SHARED_DB
