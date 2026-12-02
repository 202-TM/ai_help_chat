"""QQ Chat Archive v0.1: local service, snapshot importer and media indexer."""
import argparse
import contextlib
import json
import logging
import os
from pathlib import Path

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
    parser.add_argument('command', choices=['serve', 'import', 'index', 'stats', 'reconcile-snapshot'])
    parser.add_argument('--table', choices=['private', 'group'])
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    config = json.loads((ROOT / 'config.json').read_text(encoding='utf-8-sig'))
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    if args.command == 'serve':
        from aiohttp import web
        from server import make_app
        web.run_app(make_app(ROOT, config), host='127.0.0.1', port=config['port'], access_log=None)
    elif args.command == 'import':
        from importer import import_snapshot, reconcile_snapshot
        with _maintenance_lock(ROOT):
            import_snapshot(ROOT, config, args.table, args.limit)
            if args.limit is None:
                print(json.dumps({'snapshot_reconcile': reconcile_snapshot(ROOT, config)}))
    elif args.command == 'reconcile-snapshot':
        from importer import reconcile_snapshot
        with _maintenance_lock(ROOT):
            print(json.dumps(reconcile_snapshot(ROOT, config)))
    elif args.command == 'index':
        from media import Media
        print(json.dumps({'indexed': Media(ROOT, ROOT / 'data' / 'archive.sqlite3', config).index()}))
    else:
        from store import Store
        store = Store(ROOT / 'data' / 'archive.sqlite3', read_only=True)
        try:
            print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
        finally:
            store.close()


if __name__ == '__main__':
    main()
