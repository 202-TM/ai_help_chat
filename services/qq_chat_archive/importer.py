"""Resumable QQ Dump snapshot import. Keeps original message protobuf bytes."""
import json
import sqlite3
import sys
import time
from pathlib import Path

from model import nt_segments, plain_text, signature, signed_id
from store import Store


def seed_contacts(store, config):
    root=Path(config['qqdump_dir'])
    sys.path[:0]=[str(root),str(root/'legacy-cli'/'cli')]
    from api import load_owner
    profile=Path(config['profile_db']).resolve()
    with sqlite3.connect(profile.as_uri()+'?mode=ro',uri=True) as db:
        for uid,uin,nickname,remark in db.execute('SELECT "1000","1002","20002","20009" FROM profile_info_v6'):
            if uid:
                store.db.execute('INSERT INTO contacts VALUES(?,?,?,?) ON CONFLICT(uid) DO UPDATE SET uin=excluded.uin,nickname=excluded.nickname,remark=excluded.remark',
                    (str(uid),str(uin) if uin else None,nickname or '',remark or ''))
    owner=load_owner(str(profile))
    if owner:
        config['owner_uid']=owner.uid
    store.set_state('owner_uid',config.get('owner_uid',config['account']))
    store.commit()


def import_snapshot(root,config,table_filter=None,limit=None):
    path=Path(config['message_db']).resolve()
    store=Store(Path(root)/'data'/'archive.sqlite3')
    try:
        seed_contacts(store,config)
        uin_by_uid = {row['uid']: row['uin'] for row in store.db.execute(
            'SELECT uid,uin FROM contacts WHERE uin IS NOT NULL')}
        from legacy_protobuf import decode_classic_message
        fingerprint=f'{path}:{path.stat().st_size}:{path.stat().st_mtime_ns}'
        account=config['account']
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
        db.row_factory=sqlite3.Row
        processed=0;errors=0;started=time.time()
        for kind,table in [('private','c2c_msg_table'),('group','group_msg_table')]:
            if table_filter and table_filter!=kind:continue
            state_key='import_cursor:'+kind
            state=store.get_state(state_key,{})
            if state.get('fingerprint')==fingerprint and state.get('complete') and limit is None:continue
            last=state.get('rowid') if state.get('fingerprint')==fingerprint else None
            total=db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            done=state.get('count',0) if last is not None else 0
            while True:
                if last is None:
                    rows=db.execute(f'SELECT rowid AS archive_rowid,* FROM {table} ORDER BY rowid LIMIT 1000').fetchall()
                else:
                    rows=db.execute(f'SELECT rowid AS archive_rowid,* FROM {table} WHERE rowid>? ORDER BY rowid LIMIT 1000',(last,)).fetchall()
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
    finally:store.close()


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
                raw = source.execute(f'SELECT "{column}" FROM {table} WHERE rowid=?', (int(entry['native_id']),)).fetchone()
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
