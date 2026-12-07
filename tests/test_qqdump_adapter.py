from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

SERVICE = Path(__file__).resolve().parents[1] / 'services' / 'qq_chat_archive'
sys.path.insert(0, str(SERVICE))

from importer import import_snapshot, reconcile_snapshot
from model import normalize_event
from qqdump_adapter import configure_snapshot, inspect_snapshot, prepare_snapshot
from store import Store


def varint(value):
    output = bytearray()
    while value > 127:
        output.append((value & 127) | 128)
        value >>= 7
    output.append(value)
    return bytes(output)


def message_bytes(value):
    encoded = value.encode('utf-8')
    segment = varint(45002 << 3) + b'\x01' + varint((45101 << 3) | 2) + varint(len(encoded)) + encoded
    return varint((40800 << 3) | 2) + varint(len(segment)) + segment


@pytest.fixture
def snapshots(tmp_path):
    profile, messages = tmp_path / 'profile_info.db', tmp_path / 'nt_msg.db'
    with closing(sqlite3.connect(profile)) as database:
        database.executescript('''
            CREATE TABLE profile_info_v6([1000] TEXT,[1002] INTEGER,[20002] TEXT,[20009] TEXT);
            INSERT INTO profile_info_v6 VALUES('u_me',101,'Self',''),('u_friend',202,'Friend','Example');
            CREATE TABLE category_list_v2([1000] TEXT);
            INSERT INTO category_list_v2 VALUES('u_me');
        ''')
        database.commit()
    with closing(sqlite3.connect(messages)) as database:
        for table in ('c2c_msg_table', 'group_msg_table'):
            database.execute(f'''CREATE TABLE {table}([40001] INTEGER,[40003] INTEGER,[40005] INTEGER,
                [40020] TEXT,[40021] TEXT,[40050] INTEGER,[40800] BLOB,[40900] BLOB)''')
        database.executemany('INSERT INTO c2c_msg_table VALUES(?,?,?,?,?,?,?,?)', [
            (501,0,1,'u_friend','u_friend',1700000000,message_bytes('测试接入消息'),None),
            (502,0,2,'u_me','u_friend',1700000001,message_bytes('测试回复消息'),None),
        ])
        database.execute('INSERT INTO group_msg_table VALUES(?,?,?,?,?,?,?,?)',
                         (601,3,0,'u_friend','303',1700000002,message_bytes('测试群消息'),None))
        database.commit()
    return profile, messages


def test_snapshot_owner_and_schema(snapshots):
    assert inspect_snapshot(*snapshots) == {'account':'101','owner_uid':'u_me','tables':['private','group']}
    with pytest.raises(ValueError, match='owner'):
        inspect_snapshot(*snapshots, account='202')


def test_encrypted_source_is_rejected_before_configuring(snapshots, tmp_path):
    encrypted = tmp_path / 'encrypted.db'
    encrypted.write_bytes(b'encrypted-database')
    with pytest.raises(ValueError, match='encrypted'):
        inspect_snapshot(snapshots[0], encrypted, '101')


def test_profile_only_cannot_be_mistaken_for_message_database(snapshots):
    with pytest.raises(ValueError, match='message table'):
        inspect_snapshot(snapshots[0], snapshots[0], '101')


@pytest.fixture
def checkout():
    value = os.environ.get('QQDUMP_TEST_CHECKOUT')
    if not value:
        pytest.skip('Set QQDUMP_TEST_CHECKOUT to run integration with the real QQ Dump decoder')
    return Path(value)


def test_real_qqdump_configure_resume_and_readonly_import(snapshots, tmp_path, checkout):
    before = [hashlib.sha256(path.read_bytes()).hexdigest() for path in snapshots]
    root = tmp_path / 'archive'
    configure_snapshot(root, checkout, *snapshots)
    config_path = root / 'config.json'
    config = json.loads(config_path.read_text('utf-8'))
    assert config['account'] == '101'
    assert config['ui_token'] != config['source_token']
    assert import_snapshot(root, config, limit=1)['processed'] == 1
    assert import_snapshot(root, config)['processed_this_run'] == 2
    assert import_snapshot(root, config)['processed_this_run'] == 0
    with closing(sqlite3.connect(root / 'data/archive.sqlite3')) as database:
        assert database.execute('SELECT count(*) FROM messages').fetchone()[0] == 3
        assert database.execute("SELECT text FROM messages WHERE native_id='501'").fetchone()[0] == '测试接入消息'
        assert database.execute("SELECT sender_uin FROM messages WHERE native_id='502'").fetchone()[0] == '101'
        assert database.execute("SELECT seq FROM messages WHERE native_id='601'").fetchone()[0] == '3'
    assert [hashlib.sha256(path.read_bytes()).hexdigest() for path in snapshots] == before
    old_config = config_path.read_bytes()
    with pytest.raises(ValueError, match='owner'):
        configure_snapshot(root, checkout, *snapshots, account='202')
    assert config_path.read_bytes() == old_config


def test_scoped_import_only_reads_selected_peer_and_date_range(snapshots, tmp_path, checkout):
    root = tmp_path / 'archive'
    configure_snapshot(root, checkout, *snapshots)
    config = json.loads((root / 'config.json').read_text('utf-8'))
    first = import_snapshot(root, config, 'private', None, 'u_friend',
                            1700000000, 1700000001)
    assert first['processed_this_run'] == 1
    second = import_snapshot(root, config, 'private', None, 'u_friend',
                             1700000001, 1700000002)
    assert second['processed_this_run'] == 1
    with closing(sqlite3.connect(root / 'data/archive.sqlite3')) as database:
        rows = database.execute(
            'SELECT native_id, kind, peer FROM messages ORDER BY native_id').fetchall()
    assert rows == [('501', 'private', 'u_friend'), ('502', 'private', 'u_friend')]


def test_failed_decryption_preserves_config_and_redacts_credentials(snapshots, tmp_path, monkeypatch):
    root = tmp_path / 'archive'
    root.mkdir()
    old_config = b'{"account":"101","ui_token":"existing"}'
    (root / 'config.json').write_bytes(old_config)
    source = tmp_path / 'Tencent Files' / '101' / 'nt_qq' / 'nt_db'
    source.mkdir(parents=True)
    for path in snapshots:
        shutil.copy2(path, source / path.name)
    records = [{'uin':'101','keys':[{'pattern':'*.db','key':'sensitive-test-key','hmac_algorithm':'HMAC_SHA1'}]}]
    outputs = iter([SimpleNamespace(returncode=0, stdout=json.dumps(records)),
                    SimpleNamespace(returncode=1, stderr=b'unsupported page sensitive-test-key')])
    monkeypatch.setattr(shutil, 'which', lambda *args, **kwargs: 'sqlcipher')
    monkeypatch.setattr(subprocess, 'run', lambda *args, **kwargs: next(outputs))
    with pytest.raises(RuntimeError) as error:
        prepare_snapshot(root, tmp_path / 'checkout', sys.executable, source.parents[2], '101')
    assert 'sensitive-test-key' not in str(error.value)
    assert 'unsupported page' in str(error.value)
    assert (root / 'config.json').read_bytes() == old_config
    assert not list((root / 'data' / 'qqdump' / '101').glob('snapshot-*'))


def test_reconcile_uses_native_message_id_not_sqlite_rowid(snapshots, tmp_path, checkout):
    root = tmp_path / 'archive'
    configure_snapshot(root, checkout, *snapshots)
    config = json.loads((root / 'config.json').read_text('utf-8'))
    import_snapshot(root, config)
    with closing(Store(root / 'data' / 'archive.sqlite3')) as store:
        store.db.execute("UPDATE messages SET seq='old-mapping' WHERE native_id='501'")
        event = {'self_id':101,'post_type':'message','message_type':'private','user_id':202,
                 'message_seq':1,'message_id':'live-1','time':1700000000,
                 'message':[{'type':'text','data':{'text':'测试接入消息'}}]}
        store.upsert(normalize_event(event, 'snowluma', '101', {'202':'u_friend'}))
        store.commit()
        assert store.db.execute('SELECT count(*) FROM messages').fetchone()[0] == 4
    assert reconcile_snapshot(root, config)['merged'] == 1
    with closing(Store(root / 'data' / 'archive.sqlite3', read_only=True)) as store:
        assert store.db.execute('SELECT count(*) FROM messages').fetchone()[0] == 3


def test_cli_configure_and_import_from_other_directory(snapshots, tmp_path, checkout):
    root = tmp_path / 'archive'
    cli = [sys.executable, '-B', '-X', 'utf8', str(SERVICE / 'archive.py')]
    configured = subprocess.run([*cli, 'configure', '--archive-root', str(root), '--qqdump-dir', str(checkout),
                                 '--profile-db', str(snapshots[0]), '--message-db', str(snapshots[1])],
                                cwd=tmp_path, capture_output=True, text=True, encoding='utf-8', check=True)
    assert json.loads(configured.stdout)['configured'] is True
    subprocess.run([*cli, 'import', '--all-conversations', '--archive-root', str(root)], cwd=tmp_path,
                   capture_output=True, text=True, encoding='utf-8', check=True)
    with closing(sqlite3.connect(root / 'data/archive.sqlite3')) as database:
        assert database.execute('SELECT count(*) FROM messages').fetchone()[0] == 3
