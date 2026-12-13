"""Durable local journal, normalized archive and resumable cursors."""
import contextlib
import hashlib
import json
import sqlite3
import time
from pathlib import Path

from model import dumps, image_segments


def check_sqlite_wal_safe():
    """Reject SQLite versions affected by the official multi-writer WAL-reset corruption bug."""
    ver = sqlite3.sqlite_version_info
    if (3, 50, 0) <= ver < (3, 50, 7) or (3, 51, 0) <= ver < (3, 51, 3):
        raise RuntimeError(
            f"SQLite {sqlite3.sqlite_version} is affected by the WAL-reset corruption bug; "
            "upgrade the Python/SQLite runtime to >= 3.50.7 or >= 3.51.3 before opening archive in write mode."
        )


class Store:
    def __init__(self, path, *, read_only=False, initialize=True):
        self.path = Path(path).resolve()
        self.read_only = bool(read_only)
        self._conv_has_source = None
        if self.read_only:
            self.db = sqlite3.connect(
                self.path.as_uri() + '?mode=ro',
                uri=True,
                timeout=5,
                check_same_thread=False,
                isolation_level=None,
            )
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA busy_timeout=5000')
            return
        check_sqlite_wal_safe()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA busy_timeout=5000')
        if not initialize:
            return
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS messages(
          id INTEGER PRIMARY KEY, msgkey TEXT UNIQUE NOT NULL,
          account TEXT NOT NULL, kind TEXT NOT NULL, peer TEXT NOT NULL, peer_uin TEXT NOT NULL,
          sender TEXT NOT NULL, sender_uin TEXT NOT NULL, sender_name TEXT NOT NULL DEFAULT '',
          native_id TEXT, seq TEXT, ts INTEGER NOT NULL, text TEXT NOT NULL, segments TEXT NOT NULL,
          sig TEXT NOT NULL, raw_nt BLOB, raw_extra BLOB,
          has_dump INTEGER NOT NULL DEFAULT 0, has_live INTEGER NOT NULL DEFAULT 0,
          revoked INTEGER NOT NULL DEFAULT 0, first_seen REAL NOT NULL, last_seen REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS msg_session ON messages(account,kind,peer,ts DESC,id DESC);
        CREATE INDEX IF NOT EXISTS msg_recent ON messages(ts DESC,id DESC);
        CREATE INDEX IF NOT EXISTS msg_conversation_recent ON messages(kind,peer,ts DESC,id DESC);
        CREATE INDEX IF NOT EXISTS msg_bridge ON messages(account,kind,peer,seq,ts,sender);
        CREATE TABLE IF NOT EXISTS aliases(
          source TEXT, protocol_id TEXT, account TEXT, kind TEXT, peer TEXT, ts INTEGER,
          message_id INTEGER NOT NULL REFERENCES messages(id),
          UNIQUE(source,protocol_id,account,kind,peer,ts,message_id));
        CREATE INDEX IF NOT EXISTS alias_lookup ON aliases(source,account,protocol_id);
        CREATE TABLE IF NOT EXISTS attachments(
          id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES messages(id), ordinal INTEGER NOT NULL,
          metadata TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
          retry_at REAL NOT NULL DEFAULT 0, sha256 TEXT, relative_path TEXT, size INTEGER,
          width INTEGER,height INTEGER,variant TEXT,error TEXT,updated REAL NOT NULL,
          priority INTEGER NOT NULL DEFAULT 0,
          UNIQUE(message_id,ordinal));
        CREATE INDEX IF NOT EXISTS attachment_queue ON attachments(state,retry_at,id);
        CREATE TABLE IF NOT EXISTS raw_events(
          id INTEGER PRIMARY KEY, source TEXT NOT NULL, payload_hash TEXT NOT NULL,
          payload TEXT NOT NULL, received REAL NOT NULL, processed INTEGER NOT NULL DEFAULT 0,error TEXT,
          UNIQUE(source,payload_hash));
        CREATE INDEX IF NOT EXISTS raw_pending ON raw_events(processed,id);
        CREATE TABLE IF NOT EXISTS conversations(
          account TEXT,kind TEXT,peer TEXT,peer_uin TEXT,title TEXT NOT NULL DEFAULT '',
          count INTEGER NOT NULL DEFAULT 0,last_ts INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(account,kind,peer));
        CREATE TABLE IF NOT EXISTS contacts(uid TEXT PRIMARY KEY,uin TEXT,nickname TEXT,remark TEXT);
        CREATE INDEX IF NOT EXISTS contact_uin ON contacts(uin);
        CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS cache_files(name TEXT NOT NULL,path TEXT PRIMARY KEY,variant TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS cache_name ON cache_files(name);
        CREATE TABLE IF NOT EXISTS image_objects(md5 TEXT PRIMARY KEY,metadata TEXT NOT NULL);
        CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(text,content='messages',content_rowid='id',tokenize='trigram');
        CREATE TRIGGER IF NOT EXISTS msg_search_insert AFTER INSERT ON messages BEGIN
          INSERT INTO search(rowid,text) VALUES(new.id,new.text);
        END;
        CREATE TRIGGER IF NOT EXISTS msg_search_update AFTER UPDATE OF text ON messages WHEN old.text!=new.text BEGIN
          INSERT INTO search(search,rowid,text) VALUES('delete',old.id,old.text);
          INSERT INTO search(rowid,text) VALUES(new.id,new.text);
        END;
        CREATE TRIGGER IF NOT EXISTS msg_search_delete AFTER DELETE ON messages BEGIN
          INSERT INTO search(search,rowid,text) VALUES('delete',old.id,old.text);
        END;
        ''')
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(attachments)')}
        if 'priority' not in columns:
            self.db.execute('ALTER TABLE attachments ADD COLUMN priority INTEGER NOT NULL DEFAULT 0')
        self.db.execute("CREATE INDEX IF NOT EXISTS attachment_schedule ON attachments(priority DESC,id) WHERE state IN ('pending','retry')")
        self.db.commit()

    @contextlib.contextmanager
    def _snapshot(self):
        if self.read_only and not self.db.in_transaction:
            self.db.execute('BEGIN DEFERRED')
            try:
                yield
            finally:
                with contextlib.suppress(sqlite3.Error):
                    self.db.execute('ROLLBACK')
        else:
            yield

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.close()

    def get_state(self, key, default=None):
        row = self.db.execute('SELECT value FROM state WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_state(self, key, value):
        self.db.execute('INSERT INTO state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, dumps(value)))

    def mappings(self):
        return {r['uin']: r['uid'] for r in self.db.execute('SELECT uid,uin FROM contacts WHERE uin IS NOT NULL')}

    def journal(self, source, event, *, commit=True):
        payload = dumps(event)
        hashed = hashlib.sha256(payload.encode()).hexdigest()
        # An event without a message id cannot safely be deduplicated by content.
        if event.get('post_type') in ('message', 'message_sent') and event.get('message_id') is None:
            hashed += ':' + str(time.time_ns())
        cur = self.db.execute(
            'INSERT OR IGNORE INTO raw_events(source,payload_hash,payload,received) VALUES(?,?,?,?)',
            (source, hashed, payload, time.time()),
        )
        if commit:
            self.db.commit()  # Receipt is durable before parsing, fetching media or yielding back to WS.
        return cur.lastrowid if cur.rowcount else 0

    def upsert(self, m):
        stamp = time.time()
        scope = [m['account'], m['kind'], m['peer']]
        identity = ['native', m['native_id']] if m.get('native_id') is not None else [m['source'], m.get('protocol_id'), m['sender'], m['ts'], m['sig']]
        key = hashlib.sha256(dumps(scope + identity).encode()).hexdigest()
        row = self.db.execute('SELECT id,raw_nt,segments,has_dump,has_live FROM messages WHERE msgkey=?', (key,)).fetchone()
        if row is None and m.get('seq'):
            candidates = self.db.execute(
                '''SELECT id,raw_nt,segments,has_dump,has_live FROM messages
                   WHERE account=? AND kind=? AND peer=? AND seq=? AND ts=? AND (sender=? OR sender_uin=?) LIMIT 2''',
                (*scope, m['seq'], m['ts'], m['sender'], m['sender_uin']),
            ).fetchall()
            if len(candidates) == 1 and ((m['source'] == 'qqdump' and not candidates[0]['has_dump']) or (m['source'] != 'qqdump' and candidates[0]['has_dump'])):
                row = candidates[0]
        from_dump = int(m['source'] == 'qqdump')
        segments = dumps(m['segments'])
        if row:
            mid = row['id']
            if from_dump:
                self.db.execute(
                    '''UPDATE messages SET msgkey=?,native_id=coalesce(native_id,?),raw_nt=coalesce(raw_nt,?),raw_extra=coalesce(raw_extra,?),has_dump=1,last_seen=? WHERE id=?''',
                    (key, m.get('native_id'), m.get('raw_nt'), m.get('raw_extra'), stamp, mid),
                )
            else:
                self.db.execute(
                    "UPDATE messages SET has_live=1,last_seen=?,segments=?,text=?,sender_name=CASE WHEN ?!='' THEN ? ELSE sender_name END WHERE id=?",
                    (stamp, segments, m['text'], m.get('sender_name', ''), m.get('sender_name', ''), mid),
                )
        else:
            cur = self.db.execute(
                '''INSERT INTO messages(msgkey,account,kind,peer,peer_uin,sender,sender_uin,sender_name,native_id,seq,ts,text,segments,sig,raw_nt,raw_extra,has_dump,has_live,first_seen,last_seen)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (key, *scope, m['peer_uin'], m['sender'], m['sender_uin'], m.get('sender_name', ''), m.get('native_id'), m.get('seq'), m['ts'], m['text'], segments, m['sig'], m.get('raw_nt'), m.get('raw_extra'), from_dump, 1 - from_dump, stamp, stamp),
            )
            mid = cur.lastrowid
            self.db.execute(
                '''INSERT INTO conversations(account,kind,peer,peer_uin,title,count,last_ts) VALUES(?,?,?,?,?,1,?)
                   ON CONFLICT(account,kind,peer) DO UPDATE SET count=count+1,last_ts=max(last_ts,excluded.last_ts),
                   title=CASE WHEN excluded.title!='' THEN excluded.title ELSE title END''',
                (*scope, m['peer_uin'], m.get('conversation_name', ''), m['ts']),
            )
        if m.get('protocol_id'):
            self.db.execute('INSERT OR IGNORE INTO aliases VALUES(?,?,?,?,?,?,?)', (m['source'], m['protocol_id'], *scope, m['ts'], mid))
        for ordinal, metadata in enumerate(image_segments(m['segments'])):
            old = self.db.execute('SELECT id,metadata,state FROM attachments WHERE message_id=? AND ordinal=?', (mid, ordinal)).fetchone()
            if old:
                previous = json.loads(old['metadata'])
                merged = {**previous, **{k: v for k, v in metadata.items() if v not in (None, '')}}
                if merged != previous:
                    self.db.execute(
                        '''UPDATE attachments SET metadata=?,state=CASE WHEN state='saved' THEN state ELSE 'pending' END,
                           retry_at=0,updated=? WHERE id=?''',
                        (dumps(merged), stamp, old['id']),
                    )
                if not from_dump:
                    self.db.execute('UPDATE attachments SET priority=1 WHERE id=?', (old['id'],))
            else:
                self.db.execute(
                    'INSERT INTO attachments(message_id,ordinal,metadata,updated,priority) VALUES(?,?,?,?,?)',
                    (mid, ordinal, dumps(metadata), stamp, 1 - from_dump),
                )
        return mid

    def merge_snapshot_copy(self, historical, live):
        """Fold a verified overlap into the historical row idempotently inside a write transaction."""
        old_id, live_id = historical['id'], live['id']
        if old_id == live_id:
            return False
        with self.db:
            hist_cur = self.db.execute('SELECT * FROM messages WHERE id=? AND has_dump=1', (old_id,)).fetchone()
            live_cur = self.db.execute('SELECT * FROM messages WHERE id=? AND has_dump=0', (live_id,)).fetchone()
            if hist_cur is None or live_cur is None:
                return False
            self.db.execute(
                '''UPDATE messages SET has_live=1,seq=?,sender=?,sender_uin=?,sender_name=?,
                   text=?,segments=?,sig=?,revoked=max(revoked,?),first_seen=min(first_seen,?),
                   last_seen=max(last_seen,?) WHERE id=?''',
                (live_cur['seq'], live_cur['sender'], live_cur['sender_uin'], live_cur['sender_name'], live_cur['text'],
                 live_cur['segments'], live_cur['sig'], live_cur['revoked'], live_cur['first_seen'], live_cur['last_seen'], old_id),
            )
            self.db.execute(
                '''INSERT OR IGNORE INTO aliases(source,protocol_id,account,kind,peer,ts,message_id)
                   SELECT source,protocol_id,account,kind,peer,ts,? FROM aliases WHERE message_id=?''',
                (old_id, live_id),
            )
            self.db.execute('DELETE FROM aliases WHERE message_id=?', (live_id,))
            ordinal = self.db.execute('SELECT coalesce(max(ordinal),-1) FROM attachments WHERE message_id=?', (old_id,)).fetchone()[0] + 1
            for attachment in self.db.execute('SELECT * FROM attachments WHERE message_id=? ORDER BY ordinal', (live_id,)).fetchall():
                previous = self.db.execute(
                    'SELECT * FROM attachments WHERE message_id=? AND ordinal=?',
                    (old_id, attachment['ordinal']),
                ).fetchone()
                if previous is None:
                    self.db.execute('UPDATE attachments SET message_id=? WHERE id=?', (old_id, attachment['id']))
                elif previous['sha256'] and previous['sha256'] == attachment['sha256']:
                    self.db.execute('DELETE FROM attachments WHERE id=?', (attachment['id'],))
                else:
                    self.db.execute('UPDATE attachments SET message_id=?,ordinal=? WHERE id=?', (old_id, ordinal, attachment['id']))
                    ordinal += 1
            deleted = self.db.execute('DELETE FROM messages WHERE id=?', (live_id,)).rowcount
            if deleted == 1:
                self.db.execute(
                    'UPDATE conversations SET count=max(count-1,0) WHERE account=? AND kind=? AND peer=?',
                    (hist_cur['account'], hist_cur['kind'], hist_cur['peer']),
                )
            return deleted == 1

    def recall(self, source, event, account):
        kind = 'group' if event.get('notice_type') == 'group_recall' else 'private'
        peer_uin = str(event.get('group_id') if kind == 'group' else event.get('user_id') or '')
        peer = self.mappings().get(peer_uin, peer_uin) if kind == 'private' else peer_uin
        ids = self.db.execute(
            '''SELECT DISTINCT message_id FROM aliases WHERE source=? AND account=? AND protocol_id=? AND kind=? AND peer=?''',
            (source, account, str(event.get('message_id', '')), kind, peer),
        ).fetchall()
        if len(ids) == 1:
            self.db.execute('UPDATE messages SET revoked=1,last_seen=? WHERE id=?', (time.time(), ids[0][0]))
            return True
        return False

    def stats(self):
        with self._snapshot():
            rows = self.db.execute('SELECT kind,sum(count) n FROM conversations GROUP BY kind').fetchall()
            counts = {r['kind']: r['n'] for r in rows}
            return {
                'messages': counts,
                'images': {r[0]: r[1] for r in self.db.execute('SELECT state,count(*) FROM attachments GROUP BY state')},
                'pending_events': self.db.execute('SELECT count(*) FROM raw_events WHERE processed=0').fetchone()[0],
                'unresolved_recalls': self.db.execute('SELECT count(*) FROM raw_events WHERE processed=2').fetchone()[0],
                'import': self.get_state('import_progress', {}),
                'cache_index': self.get_state('cache_index', {}),
            }

    def conversations(self, limit=150, account=None, with_latest=False, source=None):
        with self._snapshot():
            if self._conv_has_source is None:
                self._conv_has_source = 'source' in {
                    row[1] for row in self.db.execute('PRAGMA table_info(conversations)')
                }
            has_source = self._conv_has_source
            sql = '''SELECT c.*, coalesce(p.remark,'') remark, coalesce(p.nickname,'') nickname,
                coalesce(nullif(c.title,''),nullif(p.remark,''),p.nickname,c.peer_uin) display_name
                FROM conversations c LEFT JOIN contacts p ON c.peer=p.uid'''
            params = []
            where = []
            if account:
                where.append('c.account=?')
                params.append(str(account))
            if source and has_source:
                where.append("coalesce(c.source,'qq')=?")
                params.append(str(source))
            if where:
                sql += ' WHERE ' + ' AND '.join(where)
            sql += ' ORDER BY c.last_ts DESC LIMIT ?'
            params.append(limit)
            convs = [dict(r) for r in self.db.execute(sql, params)]
            if not has_source:
                for c in convs:
                    c['source'] = 'qq'
                if source:
                    convs = [c for c in convs if c['source'] == source]
            if with_latest:
                for c in convs:
                    last = self.db.execute(
                        '''SELECT m.id,m.sender_uin,m.sender_name,m.ts,m.text,m.revoked,
                        coalesce(nullif(m.sender_name,''),nullif(p.remark,''),p.nickname,m.sender_uin) display_sender
                        FROM messages m INDEXED BY msg_session LEFT JOIN contacts p ON p.uid=m.sender
                        WHERE m.account=? AND m.kind=? AND m.peer=? ORDER BY m.ts DESC,m.id DESC LIMIT 1''',
                        (c['account'], c['kind'], c['peer']),
                    ).fetchone()
                    if last:
                        c['last_message_id'] = last['id']
                        c['last_sender_uin'] = last['sender_uin']
                        c['last_sender'] = last['display_sender']
                        c['last_text'] = '[已撤回]' if last['revoked'] else last['text']
                        recent = self.db.execute(
                            '''SELECT m.id, m.revoked,
                               (SELECT count(*) FROM attachments a WHERE a.message_id=m.id AND a.state='saved') saved_imgs
                               FROM messages m INDEXED BY msg_session
                               WHERE m.account=? AND m.kind=? AND m.peer=?
                               ORDER BY m.ts DESC, m.id DESC LIMIT 45''',
                            (c['account'], c['kind'], c['peer']),
                        ).fetchall()
                        rev_bits = ''.join('1' if r['revoked'] else '0' for r in recent)
                        saved_sum = sum(int(r['saved_imgs'] or 0) for r in recent)
                        c['sync_token'] = f"{last['id']}:{rev_bits}:{saved_sum}"
            return convs

    def _enrich_messages(self, rows):
        if not rows:
            return rows
        sticker_subtypes = {'1', '2', '3', '7', '13'}
        msg_ids = [m['id'] for m in rows]
        marks = ','.join('?' for _ in msg_ids)
        by_msg = {mid: [] for mid in msg_ids}
        for r in self.db.execute(
            f'SELECT message_id,id,state,relative_path,width,height,variant,error,metadata FROM attachments WHERE message_id IN ({marks}) ORDER BY message_id,ordinal',
            msg_ids,
        ):
            item = dict(r)
            meta_raw = item.pop('metadata', '{}')
            try:
                meta = json.loads(meta_raw) if meta_raw else {}
            except ValueError:
                meta = {}
            summary = str(meta.get('summary') or '')
            item['is_sticker'] = str(meta.get('sub_type', '')) in sticker_subtypes or '表情' in summary
            item['summary'] = summary
            by_msg[item.pop('message_id')].append(item)

        uin_names = {}
        reply_keys = set()
        parsed_segments = {}
        scopes = set()
        accounts = set()
        for m in rows:
            acc = str(m.get('account', '') or '')
            if acc:
                accounts.add(acc)
            scopes.add((acc, m['kind'], m['peer']))
            if m['sender_uin'] and m['display_sender']:
                uin_names.setdefault(str(m['sender_uin']), m['display_sender'])
            raw_seg = m.pop('segments', '[]')
            try:
                segs = json.loads(raw_seg) if isinstance(raw_seg, str) else (raw_seg or [])
            except ValueError:
                segs = []
            parsed_segments[m['id']] = segs
            for seg in segs:
                if not isinstance(seg, dict):
                    continue
                typ, d = seg.get('type'), seg.get('data') or {}
                if typ == 'at':
                    qq = str(d.get('qq') or '')
                    if qq and qq != 'all' and qq not in uin_names and d.get('name'):
                        uin_names[qq] = str(d['name'])
                elif typ == 'reply':
                    rid = str(d.get('id') or '')
                    if rid:
                        reply_keys.add((acc, m['kind'], m['peer'], rid))

        missing_uins = {
            str((seg.get('data') or {}).get('qq') or '')
            for segs in parsed_segments.values()
            for seg in segs if isinstance(seg, dict) and seg.get('type') == 'at'
        } - set(uin_names) - {'', 'all'}
        if missing_uins:
            umarks = ','.join('?' for _ in missing_uins)
            for r in self.db.execute(
                f"SELECT uin,coalesce(nullif(remark,''),nullif(nickname,''),uin) name FROM contacts WHERE uin IN ({umarks})",
                tuple(missing_uins),
            ):
                uin_names[str(r['uin'])] = r['name']
            still_missing = missing_uins - set(uin_names)
            if still_missing:
                for acc, kind, peer in scopes:
                    if not still_missing or not acc:
                        continue
                    for r in self.db.execute(
                        '''SELECT sender_uin, sender_name FROM messages INDEXED BY msg_session
                           WHERE account=? AND kind=? AND peer=? ORDER BY ts DESC, id DESC LIMIT 200''',
                        (acc, kind, peer),
                    ):
                        su, sn = str(r['sender_uin'] or ''), str(r['sender_name'] or '')
                        if su in still_missing and sn:
                            uin_names[su] = sn
                            still_missing.discard(su)
                if still_missing and len(accounts) == 1:
                    only_acc = next(iter(accounts))
                    for r in self.db.execute(
                        'SELECT account, sender_uin, sender_name FROM messages INDEXED BY msg_recent ORDER BY ts DESC, id DESC LIMIT 400'
                    ):
                        if str(r['account'] or '') != only_acc:
                            continue
                        su, sn = str(r['sender_uin'] or ''), str(r['sender_name'] or '')
                        if su in still_missing and sn:
                            uin_names[su] = sn
                            still_missing.discard(su)
                            if not still_missing:
                                break

        reply_candidates = {}
        if reply_keys:
            by_scope = {}
            for acc, kind, peer, rid in reply_keys:
                by_scope.setdefault((acc, kind, peer), []).append(rid)
            for (acc, kind, peer), rids in by_scope.items():
                rmarks = ','.join('?' for _ in rids)
                sql = f'''SELECT a.protocol_id,m.ts,m.id,m.text,m.revoked,
                    coalesce(nullif(m.sender_name,''),nullif(p.remark,''),p.nickname,m.sender_uin) display_sender
                    FROM aliases a JOIN messages m ON m.id=a.message_id
                    LEFT JOIN contacts p ON p.uid=m.sender
                    WHERE a.protocol_id IN ({rmarks}) AND a.kind=? AND a.peer=?'''
                qparams = [*rids, kind, peer]
                if acc:
                    sql += ' AND a.account=?'
                    qparams.append(acc)
                sql += ' ORDER BY m.ts ASC, m.id ASC'
                for r in self.db.execute(sql, qparams):
                    snippet = '[已撤回]' if r['revoked'] else ' '.join(str(r['text'] or '').split())[:42]
                    key = (acc, kind, peer, str(r['protocol_id']))
                    reply_candidates.setdefault(key, []).append((int(r['ts'] or 0), r['display_sender'], snippet))

        labels = {
            'image': '图片', 'record': '语音', 'video': '视频', 'file': '文件',
            'face': '表情', 'reply': '引用', 'forward': '合并转发',
            'json': '卡片', 'notice': '系统消息', 'unknown': '未解析消息',
        }
        for m in rows:
            m['images'] = by_msg.get(m['id'], [])
            known_names = []
            disp = str(m.get('display_sender') or '').strip()
            if disp:
                known_names.append(disp)
            if m['revoked']:
                m['rich_text'] = '[已撤回]'
                m['known_names'] = known_names
                continue
            segs = parsed_segments.get(m['id']) or []
            if not segs:
                m['rich_text'] = str(m['text'] or '').replace('[图片#', '[图片 #')
                m['known_names'] = known_names
                continue
            parts = []
            img_idx = 0
            m_ts = int(m.get('ts') or 0)
            acc = str(m.get('account', '') or '')
            for seg in segs:
                if not isinstance(seg, dict):
                    continue
                typ, d = seg.get('type'), seg.get('data') or {}
                if typ == 'text':
                    parts.append(str(d.get('text', '')).replace('[图片#', '[图片 #'))
                elif typ == 'at':
                    qq = str(d.get('qq') or '')
                    if qq == 'all':
                        parts.append('@全体成员 ')
                    else:
                        at_name = uin_names.get(qq, str(d.get('name') or qq)).strip()
                        if at_name and at_name not in known_names:
                            known_names.append(at_name)
                        parts.append('@' + at_name + ' ')
                elif typ == 'reply':
                    rid = str(d.get('id') or '')
                    cands = reply_candidates.get((acc, m['kind'], m['peer'], rid)) or []
                    ref = None
                    for cand_ts, cand_sender, cand_snip in cands:
                        if cand_ts <= m_ts:
                            ref = (cand_sender, cand_snip)
                    if ref:
                        ref_author = str(ref[0] or '').strip()
                        if ref_author and ref_author not in known_names:
                            known_names.append(ref_author)
                        parts.append(f'[回复 {ref[0]}「{ref[1]}」] ')
                    elif d.get('text'):
                        parts.append(f'[回复「{str(d["text"])[:42]}」] ')
                    else:
                        parts.append('[引用] ')
                elif typ == 'image':
                    att = m['images'][img_idx] if img_idx < len(m['images']) else None
                    img_idx += 1
                    summary = str(d.get('summary') or (att or {}).get('summary') or '').strip('[] ')
                    is_sticker = (
                        (att and att.get('is_sticker'))
                        or str(d.get('sub_type', '')) in sticker_subtypes
                        or '表情' in summary
                    )
                    if is_sticker:
                        parts.append(f'[表情包:{summary}]' if summary and summary not in ('动画表情', '表情') else '[表情包]')
                    else:
                        parts.append(f'[图片#{att["id"]}]' if att else '[图片]')
                elif typ == 'markdown':
                    parts.append(str(d.get('content') or '[Markdown]'))
                elif typ in ('json', 'forward', 'notice', 'face'):
                    detail = str(d.get('text') or d.get('prompt') or d.get('title') or '').strip()
                    tag = labels.get(typ, typ)
                    parts.append(f'[{tag}:{detail[:60]}]' if detail else f'[{tag}]')
                else:
                    parts.append('[' + labels.get(typ, typ or '消息') + ']')
            m['rich_text'] = ''.join(parts).strip() or m['text']
            m['known_names'] = known_names
        return rows

    def messages(self, kind=None, peer=None, query='', before=None, limit=60, account=None, after_ts=None, end_ts=None):
        with self._snapshot():
            limit = min(max(limit, 1), 1000)
            params = []
            where = []
            if account:
                where.append('m.account=?')
                params.append(account)
            if kind:
                where.append('m.kind=?')
                params.append(kind)
            if peer:
                where.append('m.peer=?')
                params.append(peer)
            if after_ts is not None:
                where.append('m.ts>=?')
                params.append(int(after_ts))
            if end_ts is not None:
                where.append('m.ts<?')
                params.append(int(end_ts))
            if before:
                ts, mid = map(int, before.split(':'))
                where.append('(m.ts,m.id)<(?,?)')
                params.extend([ts, mid])
            index = 'msg_conversation_recent' if kind and peer else 'msg_recent'
            if account and kind and peer:
                index = 'msg_session'
            source = f'messages m INDEXED BY {index}'
            recent_matches = None
            if len(query) >= 3:
                where_sql = ' WHERE ' + ' AND '.join(where) if where else ''
                recent_matches = self.db.execute(
                    f'''SELECT id FROM (
                        SELECT m.id,m.text,m.ts FROM {source}{where_sql}
                        ORDER BY m.ts DESC,m.id DESC LIMIT 4096)
                        WHERE instr(lower(text),lower(?))>0 ORDER BY ts DESC,id DESC LIMIT ?''',
                    (*params, query, limit),
                ).fetchall()
            if recent_matches is not None and len(recent_matches) == limit:
                source = 'messages m'
                where = ['m.id IN (' + ','.join('?' for _ in recent_matches) + ')']
                params = [row[0] for row in recent_matches]
            elif query:
                if len(query) >= 3:
                    source = 'search JOIN messages m ON m.id=search.rowid'
                    where.append('search MATCH ?')
                    params.append('"' + query.replace('"', '""') + '"')
                    where.append('instr(lower(m.text),lower(?))>0')
                    params.append(query)
                else:
                    where.append('instr(m.text,?)>0')
                    params.append(query)
            sql = '''SELECT m.id,m.account,m.kind,m.peer,m.peer_uin,m.sender_uin,m.sender_name,m.ts,m.text,m.segments,m.revoked,m.has_dump,m.has_live,
                coalesce(nullif(m.sender_name,''),nullif(p.remark,''),p.nickname,m.sender_uin) display_sender
                FROM ''' + source + ' LEFT JOIN contacts p ON p.uid=m.sender'
            if where:
                sql += ' WHERE ' + ' AND '.join(where)
            sql += ' ORDER BY m.ts DESC,m.id DESC LIMIT ?'
            params.append(limit)
            out = [dict(r) for r in self.db.execute(sql, params)]
            return self._enrich_messages(out)
