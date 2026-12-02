"""QQ Chat Archive v0.1: local service, snapshot importer and media indexer."""
import argparse
import contextlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent


@contextlib.contextmanager
def _maintenance_lock(root: Path):
    lock_path = root / 'data' / 'import.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as lock:
        lock.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise SystemExit('Another history import or snapshot reconciliation is already running.') from exc
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SystemExit('Another history import or snapshot reconciliation is already running.') from exc
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['serve', 'import', 'index', 'stats', 'reconcile-snapshot', 'configure', 'prepare'])
    parser.add_argument('--table', choices=['private', 'group'])
    parser.add_argument('--limit', type=int)
    parser.add_argument('--peer', help='Selected contact UID/QQ number or group number; use with --table')
    parser.add_argument('--date-from', help='Inclusive start date, Beijing time, YYYY-MM-DD')
    parser.add_argument('--date-to', help='Inclusive end date, Beijing time, YYYY-MM-DD')
    parser.add_argument('--all-conversations', action='store_true', help='Explicit legacy bulk history import')
    parser.add_argument('--archive-root', type=Path, default=ROOT)
    parser.add_argument('--qqdump-dir', type=Path, default=Path.home() / '.codex' / 'tools' / 'qq-dump')
    parser.add_argument('--qqdump-python', default=sys.executable)
    parser.add_argument('--qq-data-root', type=Path)
    parser.add_argument('--account')
    parser.add_argument('--profile-db', type=Path)
    parser.add_argument('--message-db', type=Path)
    parser.add_argument('--media-root', type=Path, action='append', default=[])
    parser.add_argument('--sqlcipher-dir', type=Path)
    args = parser.parse_args()
    root = args.archive_root.resolve()
    if args.command in ('configure', 'prepare'):
        from qqdump_adapter import configure_snapshot, prepare_snapshot
        try:
            with _maintenance_lock(root):
                if args.command == 'configure':
                    if not args.profile_db or not args.message_db:
                        parser.error('configure requires --profile-db and --message-db')
                    metadata = configure_snapshot(root, args.qqdump_dir, args.profile_db, args.message_db,
                                                  args.account, args.media_root)
                else:
                    if not args.qq_data_root or not args.account:
                        parser.error('prepare requires --qq-data-root and --account')
                    metadata = prepare_snapshot(root, args.qqdump_dir, args.qqdump_python,
                                                args.qq_data_root, args.account, args.sqlcipher_dir)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            parser.exit(1, f'QQ Dump setup failed: {exc}\n')
        print(json.dumps({'configured': True, 'tables': metadata['tables'], 'next': 'archive.py import'}))
        return
    config_path = root / 'config.json'
    if not config_path.is_file():
        parser.error('Archive config is missing; run configure or prepare first')
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    if args.command == 'serve':
        from aiohttp import web
        from server import make_app
        host = '0.0.0.0' if config.get('lan_access') else '127.0.0.1'
        web.run_app(make_app(root, config), host=host, port=config['port'], access_log=None)
    elif args.command == 'import':
        from importer import import_snapshot, reconcile_snapshot
        if not args.all_conversations and (not args.table or not args.peer):
            parser.error('Select one conversation with --table private|group --peer UID_OR_NUMBER')
        if not args.all_conversations and (not args.date_from or not args.date_to):
            parser.error('Select a date range with --date-from YYYY-MM-DD --date-to YYYY-MM-DD')
        if args.all_conversations and args.peer:
            parser.error('--all-conversations and --peer cannot be combined')
        from scope import date_bounds
        try:
            bounds = date_bounds(args.date_from, args.date_to) if args.date_from or args.date_to else (None, None)
        except ValueError:
            parser.error('Invalid inclusive Beijing date range')
        with _maintenance_lock(root):
            import_snapshot(root, config, args.table, args.limit, args.peer, *bounds)
            if args.limit is None and args.peer is None:
                print(json.dumps({'snapshot_reconcile': reconcile_snapshot(root, config)}))
    elif args.command == 'reconcile-snapshot':
        from importer import reconcile_snapshot
        with _maintenance_lock(root):
            print(json.dumps(reconcile_snapshot(root, config)))
    elif args.command == 'index':
        from media import Media
        print(json.dumps({'indexed': Media(root, root / 'data' / 'archive.sqlite3', config).index()}))
    else:
        from store import Store
        store = Store(root / 'data' / 'archive.sqlite3', read_only=True)
        try:
            print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
        finally:
            store.close()


if __name__ == '__main__':
    main()
