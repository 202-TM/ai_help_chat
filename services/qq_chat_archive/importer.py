"""Resumable QQ Dump snapshot import. Keeps original message protobuf bytes."""
from contextlib import closing
import json
import sqlite3
import time
from pathlib import Path

from model import nt_segments, plain_text, signature, signed_id
from qqdump_adapter import inspect_snapshot, load_decoder, readonly_database
from store import Store

CATALOG_VERSION = 2
CATALOG_SOURCE = 'recent_contact_v3_table'


def seed_contacts(store, config):
    metadata = inspect_snapshot(config['profile_db'], config['message_db'], config['account'])
    profile=Path(config['profile_db']).resolve()
    with closing(readonly_database(profile)) as db:
        for uid,uin,nickname,remark in db.execute('SELECT "1000","1002","20002","20009" FROM profile_info_v6'):
            if uid:
                store.db.execute('INSERT INTO contacts VALUES(?,?,?,?) ON CONFLICT(uid) DO UPDATE SET uin=excluded.uin,nickname=excluded.nickname,remark=excluded.remark',
                    (str(uid),str(uin) if uin else None,nickname or '',remark or ''))
    config['owner_uid'] = metadata['owner_uid']
    store.set_state('owner_uid',config.get('owner_uid',config['account']))
    store.commit()


def seed_conversations(store, config):
    """只播种会话目录所需的最小元数据，不读取任何消息正文。

    快照用户第一次打开应用时，`conversations` 还是空的，界面没有可选会话，
    也就无法触发“按会话 + 日期拉取”。这里只从最近联系人表取 peer 和类型，
    条数与最后时间统一写 0；正文列 `40800` 和消息表完全不碰。
    """
    message = Path(config['message_db']).resolve()
    profile = Path(config['profile_db']).resolve()
    fingerprint = ':'.join(str(value) for value in (
        message, message.stat().st_size, message.stat().st_mtime_ns,
        profile, profile.stat().st_size, profile.stat().st_mtime_ns,
    ))
    state = store.get_state('conversation_catalog', {})
    if (
        state.get('version') == CATALOG_VERSION
        and state.get('source') == CATALOG_SOURCE
        and state.get('fingerprint') == fingerprint
        and state.get('complete')
    ):
        return int(state.get('count') or 0)
    uin_by_uid = {str(row['uid']): str(row['uin']) for row in store.db.execute(
        'SELECT uid,uin FROM contacts WHERE uin IS NOT NULL')}
    account = str(config['account'])
    seeded = 0
    store.db.execute('DELETE FROM conversations WHERE account=?', (account,))
    with closing(readonly_database(message)) as db:
        try:
            rows = db.execute(
                'SELECT DISTINCT "40021" AS peer, "40055" AS chat_type '
                'FROM recent_contact_v3_table '
                'WHERE "40021" IS NOT NULL AND "40021"!=\'\''
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for peer_value, chat_type in rows:
            kind = {'1': 'private', '2': 'group'}.get(str(chat_type or '').strip())
            peer = str(peer_value or '').strip()
            if not kind or not peer:
                continue
            peer_uin = uin_by_uid.get(peer, peer) if kind == 'private' else peer
            store.db.execute(
                '''INSERT INTO conversations(account,kind,peer,peer_uin,title,count,last_ts)
                   VALUES(?,?,?,?,'',0,0)
                   ON CONFLICT(account,kind,peer) DO UPDATE SET
                   peer_uin=excluded.peer_uin,count=0,last_ts=0''',
                (account, kind, peer, peer_uin),
            )
            seeded += 1
    store.set_state('conversation_catalog', {
        'version': CATALOG_VERSION,
        'source': CATALOG_SOURCE,
        'fingerprint': fingerprint,
        'count': seeded,
        'complete': True,
        'at': time.time(),
    })
    store.commit()
    return seeded


def import_snapshot(root,config,table_filter=None,limit=None,peer_filter=None,after_ts=None,end_ts=None):
    if limit is not None and limit < 1:
        raise ValueError('Import limit must be positive')
    if peer_filter is not None and (table_filter not in ('private', 'group') or not str(peer_filter).strip()):
        raise ValueError('A selected conversation requires both table and peer')
    if after_ts is not None and end_ts is not None and int(after_ts) >= int(end_ts):
        raise ValueError('Invalid conversation date range')
    metadata = inspect_snapshot(config['profile_db'], config['message_db'], config['account'])
    decode_classic_message = load_decoder(config['qqdump_dir'])
    path=Path(config['message_db']).resolve()
    store=Store(Path(root)/'data'/'archive.sqlite3')
    db = None
    try:
        seed_contacts(store,config)
        uin_by_uid = {row['uid']: row['uin'] for row in store.db.execute(
            'SELECT uid,uin FROM contacts WHERE uin IS NOT NULL')}
        fingerprint=f'{path}:{path.stat().st_size}:{path.stat().st_mtime_ns}'
        account=config['account']
        selected_peers = [str(peer_filter).strip()] if peer_filter is not None else []
        if selected_peers and table_filter == 'private':
            selected_peers.extend(row['uid'] for row in store.db.execute(
                'SELECT uid FROM contacts WHERE uin=?', (selected_peers[0],)))
        selected_peers = list(dict.fromkeys(selected_peers))
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
        db.row_factory=sqlite3.Row
        processed=0;errors=0;started=time.time()
        for kind,table in [('private','c2c_msg_table'),('group','group_msg_table')]:
            if kind not in metadata['tables']:continue
            if table_filter and table_filter!=kind:continue
            state_key='import_cursor:'+str(config['account'])+':'+kind
            if peer_filter is not None:
                state_key += ':peer:' + str(peer_filter).strip()
            state_key += ':dates:' + str(after_ts) + ':' + str(end_ts)
            state=store.get_state(state_key,{})
            if state.get('fingerprint')==fingerprint and state.get('complete') and limit is None:continue
            last=state.get('rowid') if state.get('fingerprint')==fingerprint else None
            conditions = ['"40021" IN (' + ','.join('?' for _ in selected_peers) + ')'] if selected_peers else []
            parameters = list(selected_peers)
            if after_ts is not None:
                conditions.append('"40050">=?')
                parameters.append(int(after_ts))
            if end_ts is not None:
                conditions.append('"40050"<?')
                parameters.append(int(end_ts))
            where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
            total=db.execute(f'SELECT count(*) FROM {table}' + where, parameters).fetchone()[0]
            done=state.get('count',0) if last is not None else 0
            while True:
                if last is None:
                    rows=db.execute(f'SELECT rowid AS archive_rowid,* FROM {table}' + where + ' ORDER BY rowid LIMIT 1000', parameters).fetchall()
                else:
                    conjunction = ' AND ' if where else ' WHERE '
                    rows=db.execute(f'SELECT rowid AS archive_rowid,* FROM {table}' + where + conjunction + 'rowid>? ORDER BY rowid LIMIT 1000', [*parameters, last]).fetchall()
                if not rows:break
                for r in rows:
                    raw=r['40800']
                    try:segments=nt_segments(decode_classic_message(raw)) if isinstance(raw,bytes) and raw else []
                    except (ValueError,TypeError,KeyError):
                        errors+=1;segments=[{'type':'unknown','data':{'reason':'protobuf_parse_failed'}}]
                    peer=str(r['40021'] or '')
                    sender=str(r['40020'] or '')
                    # UID columns are canonical. UIN columns are only accepted when corroborated by profile data.
                    peer_uin=uin_by_uid.get(peer,peer)
                    sender_uin=uin_by_uid.get(sender,sender)
                    sequence = r['40005'] if kind == 'private' else r['40003']
                    seq = str(sequence) if sequence else None
                    m=dict(account=account,kind=kind,peer=peer,peer_uin=peer_uin,sender=sender,sender_uin=sender_uin,
                        native_id=signed_id(r['40001']),seq=seq,ts=int(r['40050'] or 0),protocol_id='',source='qqdump',
                        segments=segments,text=plain_text(segments),sig=signature(segments),raw_nt=raw,raw_extra=r['40900'])
                    store.upsert(m)
                    last=r['archive_rowid'];done+=1;processed+=1
                    if limit and processed>=limit:break
                cursor={'fingerprint':fingerprint,'rowid':last,'count':done,'complete':False}
                store.set_state(state_key,cursor)
                progress={'state':'running','kind':kind,'processed':done,'total':total,'parse_errors':errors,
                    'elapsed_seconds':round(time.time()-started),'updated':time.time()}
                store.set_state('import_progress',progress);store.commit()
                if done%10000<1000:print(json.dumps(progress),flush=True)
                if limit and processed>=limit:
                    return {'processed':processed,'parse_errors':errors,'limited':True}
            store.set_state(state_key,{'fingerprint':fingerprint,'rowid':last,'count':done,'complete':True})
            store.commit()
        db.close()
        result={'state':'complete','processed_this_run':processed,'parse_errors':errors,'elapsed_seconds':round(time.time()-started),'updated':time.time()}
        store.set_state('import_progress',result);store.commit()
        print(json.dumps(result),flush=True)
        return result
    except BaseException:
        store.db.rollback()
        raise
    finally:
        if db is not None:
            db.close()
        store.close()


def reconcile_snapshot(root, config):
    """Repair overlaps imported before the private sequence field was mapped."""
    store = Store(Path(root) / 'data' / 'archive.sqlite3')
    source_path = Path(config['message_db']).resolve()
    source = sqlite3.connect(source_path.as_uri() + '?mode=ro', uri=True)
    tables = {'private': ('c2c_msg_table', '40005'), 'group': ('group_msg_table', '40003')}
    try:
        candidates = store.db.execute('''SELECT DISTINCT a.message_id AS id FROM aliases a
            JOIN messages m ON m.id=a.message_id WHERE m.has_live=1 AND m.has_dump=0
            AND m.seq IS NOT NULL AND m.account=?''', (config['account'],)).fetchall()
        merged = 0
        for key in candidates:
            live = store.db.execute('SELECT * FROM messages WHERE id=?', (key['id'],)).fetchone()
            if live is None:
                continue
            table, column = tables[live['kind']]
            history = store.db.execute('''SELECT * FROM messages INDEXED BY msg_conversation_recent
                WHERE account=? AND kind=? AND peer=? AND ts=? AND has_dump=1 AND text=?''',
                (live['account'], live['kind'], live['peer'], live['ts'], live['text'])).fetchall()
            matches = []
            for entry in history:
                raw = source.execute(f'SELECT "{column}" FROM {table} WHERE "40001"=?', (int(entry['native_id']),)).fetchone()
                if raw and str(raw[0]) == live['seq']:
                    matches.append(entry)
            if len(matches) != 1:
                continue
            historical = matches[0]
            if historical['has_live'] and (historical['sender_uin'] != live['sender_uin'] or historical['seq'] != live['seq']):
                continue
            store.merge_snapshot_copy(historical, live)
            store.commit()
            merged += 1
        result = {'examined': len(candidates), 'merged': merged, 'at': time.time()}
        store.set_state('snapshot_reconcile', result)
        store.commit()
        return result
    finally:
        source.close()
        store.close()
