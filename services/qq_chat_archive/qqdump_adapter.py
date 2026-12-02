"""Prepare and validate local QQ Dump snapshots for the archive."""
from contextlib import closing
import importlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile


MESSAGE_COLUMNS = {'40001', '40020', '40021', '40050', '40800', '40900'}


def readonly_database(path):
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f'Database not found: {source}')
    with source.open('rb') as stream:
        if stream.read(16) != b'SQLite format 3\0':
            raise ValueError('An encrypted QQ database was supplied; use prepare before configure/import.')
    return sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=5)


def inspect_snapshot(profile_db, message_db, account=None):
    with closing(readonly_database(profile_db)) as database:
        columns = {row[1] for row in database.execute('PRAGMA table_info(profile_info_v6)')}
        if not {'1000', '1002', '20002', '20009'} <= columns:
            raise ValueError('Unsupported QQ Dump profile database schema')
        tables = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        owner = None
        if 'category_list_v2' in tables:
            owner = database.execute('''SELECT p.[1000],p.[1002] FROM category_list_v2 c
                JOIN profile_info_v6 p ON p.[1000]=c.[1000] LIMIT 1''').fetchone()
    owner_account = str(owner[1] or '') if owner else ''
    selected = str(account or owner_account).strip()
    if not selected.isascii() or not selected.isdecimal():
        raise ValueError('Supply --account with the QQ number belonging to this snapshot')
    if owner_account and owner_account != selected:
        raise ValueError('Selected account does not match the snapshot owner')
    with closing(readonly_database(message_db)) as database:
        found = []
        for kind, table, sequence in (('private', 'c2c_msg_table', '40005'), ('group', 'group_msg_table', '40003')):
            columns = {row[1] for row in database.execute(f'PRAGMA table_info({table})')}
            if not columns:
                continue
            if not (MESSAGE_COLUMNS | {sequence}) <= columns:
                raise ValueError(f'Unsupported QQ Dump message schema: {table}')
            found.append(kind)
        if not found:
            raise ValueError('Snapshot has no supported private or group message table')
    return {'account': selected, 'owner_uid': str(owner[0]) if owner else selected, 'tables': found}


def load_decoder(qqdump_dir):
    root = Path(qqdump_dir).expanduser().resolve()
    decoder_dir = root / 'legacy-cli' / 'cli'
    if not (decoder_dir / 'legacy_protobuf.py').is_file() or not (root / 'lib' / 'wire.py').is_file():
        raise ValueError('QQ Dump checkout must contain legacy-cli/cli/legacy_protobuf.py and lib/wire.py')
    previous = list(sys.path)
    try:
        sys.path[:0] = [str(root), str(decoder_dir)]
        for name, expected in (('legacy_protobuf', decoder_dir / 'legacy_protobuf.py'), ('lib.wire', root / 'lib' / 'wire.py')):
            loaded = sys.modules.get(name)
            if loaded is not None and Path(loaded.__file__).resolve() != expected:
                raise ValueError('A different QQ Dump decoder is already loaded; restart the importer')
        return importlib.import_module('legacy_protobuf').decode_classic_message
    finally:
        sys.path[:] = previous


def configure_snapshot(root, qqdump_dir, profile_db, message_db, account=None, media_roots=()):
    root = Path(root).resolve()
    decoder = load_decoder(qqdump_dir)
    if not callable(decoder):
        raise ValueError('QQ Dump decoder is unavailable')
    metadata = inspect_snapshot(profile_db, message_db, account)
    config_path = root / 'config.json'
    config = json.loads(config_path.read_text('utf-8-sig')) if config_path.exists() else {}
    if not isinstance(config, dict):
        raise ValueError('Existing archive configuration is not a JSON object')
    if config.get('account') and str(config['account']) != metadata['account']:
        raise ValueError('Existing archive configuration belongs to another account')
    archive_path = root / 'data' / 'archive.sqlite3'
    if archive_path.is_file():
        with closing(readonly_database(archive_path)) as database:
            accounts = {str(row[0]) for row in database.execute('SELECT DISTINCT account FROM conversations')}
        if accounts - {metadata['account']}:
            raise ValueError('Existing archive database belongs to another account; use a separate archive directory')
    config.update(account=metadata['account'], owner_uid=metadata['owner_uid'],
                  capture_mode='selected',
                  qqdump_dir=str(Path(qqdump_dir).resolve()), profile_db=str(Path(profile_db).resolve()),
                  message_db=str(Path(message_db).resolve()))
    for key, value in {'port': 6296, 'source_token': secrets.token_urlsafe(32),
                       'ui_token': secrets.token_urlsafe(32), 'max_image_bytes': 67108864,
                       'backfill_conversations': 20, 'backfill_pages': 3}.items():
        config.setdefault(key, value)
    if media_roots:
        config['media_roots'] = [str(Path(path).resolve()) for path in media_roots]
    else:
        config.setdefault('media_roots', [])
    root.mkdir(parents=True, exist_ok=True)
    if config_path.exists():
        backups = root / 'backups'
        backups.mkdir(exist_ok=True)
        shutil.copy2(config_path, backups / ('config-' + secrets.token_hex(8) + '.json'))
    (root / 'data').mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=root / 'data', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(config, stream, ensure_ascii=False, indent=2)
    try:
        os.replace(temporary, config_path)
    finally:
        temporary.unlink(missing_ok=True)
    return metadata


def copy_stable_databases(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or source in destination.parents:
        raise ValueError('Snapshot directory must be outside the QQ source database directory')
    paths = [source / (name + suffix) for name in ('profile_info.db', 'nt_msg.db') for suffix in ('', '-wal')]
    for attempt in range(3):
        before = {path: (path.stat().st_size, path.stat().st_mtime_ns) if path.exists() else None for path in paths}
        for name in ('profile_info.db', 'nt_msg.db'):
            if before[source / name] is None:
                raise ValueError(f'QQ source database missing: {name}')
        destination.mkdir(parents=True, exist_ok=True)
        for path, stamp in before.items():
            target = destination / path.name
            if stamp is not None:
                shutil.copy2(path, target)
            else:
                target.unlink(missing_ok=True)
        after = {path: (path.stat().st_size, path.stat().st_mtime_ns) if path.exists() else None for path in paths}
        if before == after:
            return
    raise RuntimeError('QQ databases kept changing during capture; close QQ after acquiring keys, then retry')


def prepare_snapshot(root, qqdump_dir, qqdump_python, data_root, account, sqlcipher_dir=None):
    root, checkout = Path(root).resolve(), Path(qqdump_dir).resolve()
    account = str(account or '')
    if not account.isascii() or not account.isdecimal():
        raise ValueError('prepare requires --account')
    environment = os.environ.copy()
    environment['PYTHONIOENCODING'] = 'utf-8'
    if sqlcipher_dir:
        environment['PATH'] = str(Path(sqlcipher_dir).resolve()) + os.pathsep + environment.get('PATH', '')
    if not shutil.which('sqlcipher', path=environment.get('PATH')):
        raise ValueError('SQLCipher CLI not found; supply --sqlcipher-dir')
    config_path = root / 'config.json'
    if config_path.exists():
        current = json.loads(config_path.read_text('utf-8-sig'))
        if not isinstance(current, dict) or (current.get('account') and str(current['account']) != account):
            raise ValueError('Existing archive configuration belongs to another account or is invalid')
    data = root / 'data' / 'qqdump' / account
    data.mkdir(parents=True, exist_ok=True)
    key_path = data / 'keys.json'
    arguments = [str(qqdump_python), '-B', '-X', 'utf8', str(checkout / 'cli' / 'get_keys.py'),
                 '-r', str(Path(data_root).resolve()), '-a', account]
    if key_path.exists():
        arguments.extend(['-k', str(key_path)])
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, encoding='utf-8', env=environment, timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('QQ Dump key acquisition timed out') from exc
    if result.returncode:
        raise RuntimeError('QQ Dump key acquisition failed; check its Python 3.11+ runtime and QQ login/permissions')
    records = [record for record in json.loads(result.stdout) if str(record.get('uin')) == account]
    if len(records) != 1 or not any(entry.get('key') for entry in records[0].get('keys', [])):
        raise RuntimeError('QQ Dump did not obtain a validated key for the selected account')
    key_path.write_text(json.dumps(records), encoding='utf-8')
    rules = data / 'cipher-rules.txt'
    rules.write_text('\n'.join(f"{entry['pattern']}={entry['key']}:{entry['hmac_algorithm']}"
                              for entry in records[0]['keys'] if entry.get('key')), encoding='utf-8')
    with tempfile.TemporaryDirectory(prefix='ai-help-chat-qqdump-') as staging:
        staging = Path(staging)
        copy_stable_databases(Path(data_root) / account / 'nt_qq' / 'nt_db', staging / 'encrypted')
        try:
            result = subprocess.run([str(qqdump_python), '-B', '-X', 'utf8', str(checkout / 'cli' / 'decrypt_db.py'),
                                     '-d', str(staging / 'encrypted'), '-K', str(rules), '-o', str(staging / 'plain'),
                                     'profile_info.db', 'nt_msg.db'], capture_output=True, env=environment, timeout=600)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('QQ Dump snapshot decryption timed out; archive configuration was retained') from exc
        if result.returncode:
            diagnostic = result.stderr.decode('utf-8', 'replace')
            for entry in records[0]['keys']:
                if entry.get('key'):
                    diagnostic = diagnostic.replace(entry['key'], '[redacted]')
            raise RuntimeError('QQ Dump snapshot decryption failed: ' + diagnostic[-700:])
        inspect_snapshot(staging / 'plain' / 'profile_info.db', staging / 'plain' / 'nt_msg.db', account)
        snapshot = data / ('snapshot-' + secrets.token_hex(8))
        shutil.move(str(staging / 'plain'), snapshot)
    media = Path(data_root) / account / 'nt_qq'
    return configure_snapshot(root, checkout, snapshot / 'profile_info.db', snapshot / 'nt_msg.db', account,
                              [media / 'nt_data', media / 'nt_temp'])
