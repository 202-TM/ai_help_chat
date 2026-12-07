"""Bounded durable context for selected conversations; no model credentials."""
from contextlib import closing
from pathlib import Path
import sqlite3
import threading


class SessionStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=3)
        db.execute('CREATE TABLE IF NOT EXISTS context(profile TEXT,id TEXT,ts INTEGER,mine INTEGER,sender TEXT,body TEXT,PRIMARY KEY(profile,id))')
        db.execute('CREATE TABLE IF NOT EXISTS scopes(profile TEXT PRIMARY KEY,start INTEGER,end INTEGER,live INTEGER)')
        db.row_factory = sqlite3.Row
        return db

    def append(self, profile, rows):
        if not profile:
            raise ValueError('缺少会话身份')
        with self.lock, closing(self._connect()) as db, db:
            for row in rows:
                db.execute('INSERT OR IGNORE INTO context VALUES(?,?,?,?,?,?)',
                           (profile, str(row['id']), int(row['ts']), int(bool(row['mine'])),
                            str(row.get('sender', ''))[:120], str(row.get('text', ''))[:4000]))
            db.execute('DELETE FROM context WHERE profile=? AND id NOT IN (SELECT id FROM context WHERE profile=? ORDER BY ts DESC,rowid DESC LIMIT 500)', (profile, profile))

    def messages(self, profile, *, history=None, live_from=None, limit=500):
        with self.lock, closing(self._connect()) as db, db:
            conditions, args = ['profile=?'], [profile]
            windows = []
            if history:
                windows.append('(ts>=? AND ts<?)')
                args.extend(history)
            if live_from is not None:
                windows.append('(ts>=?)')
                args.append(live_from)
            if windows:
                conditions.append('(' + ' OR '.join(windows) + ')')
            args.append(max(1, min(500, limit)))
            rows = db.execute('SELECT * FROM context WHERE ' + ' AND '.join(conditions) + ' ORDER BY ts DESC,rowid DESC LIMIT ?', args).fetchall()
            return [dict(id=row['id'], ts=row['ts'], mine=bool(row['mine']), sender=row['sender'], text=row['body']) for row in reversed(rows)]

    def remember_scope(self, profile, bounds, live_from):
        with self.lock, closing(self._connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO scopes VALUES(?,?,?,?)', (profile, *bounds, live_from))

    def scope(self, profile):
        with self.lock, closing(self._connect()) as db:
            row = db.execute('SELECT start,end,live FROM scopes WHERE profile=?', (profile,)).fetchone()
            return (row['start'], row['end'], row['live']) if row else None

    def live_start(self, profile, bounds):
        with self.lock, closing(self._connect()) as db, db:
            row = db.execute('SELECT live FROM scopes WHERE profile=? AND start=? AND end=?', (profile, *bounds)).fetchone()
            return row['live'] if row else None
