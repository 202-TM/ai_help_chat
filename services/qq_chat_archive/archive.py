"""QQ Chat Archive v0.1: local service, snapshot importer and media indexer."""
import argparse
import json
import logging
from pathlib import Path

ROOT=Path(__file__).resolve().parent


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['serve','import','index','stats','reconcile-snapshot'])
    parser.add_argument('--table',choices=['private','group'])
    parser.add_argument('--limit',type=int)
    args=parser.parse_args()
    config=json.loads((ROOT/'config.json').read_text(encoding='utf-8-sig'))
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(name)s %(message)s')
    if args.command=='serve':
        from aiohttp import web
        from server import make_app
        web.run_app(make_app(ROOT,config),host='127.0.0.1',port=config['port'],access_log=None)
    elif args.command=='import':
        import msvcrt
        from importer import import_snapshot
        lock_path = ROOT / 'data' / 'import.lock'
        lock_path.parent.mkdir(exist_ok=True)
        with lock_path.open('a+b') as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                parser.exit(1, 'Another history import is already running.\n')
            import_snapshot(ROOT,config,args.table,args.limit)
            if args.limit is None:
                from importer import reconcile_snapshot
                print(json.dumps({'snapshot_reconcile':reconcile_snapshot(ROOT,config)}))
    elif args.command=='reconcile-snapshot':
        from importer import reconcile_snapshot
        print(json.dumps(reconcile_snapshot(ROOT,config)))
    elif args.command=='index':
        from media import Media
        print(json.dumps({'indexed':Media(ROOT,ROOT/'data'/'archive.sqlite3',config).index()}))
    else:
        from store import Store
        store=Store(ROOT/'data'/'archive.sqlite3', read_only=True)
        try:print(json.dumps(store.stats(),ensure_ascii=False,indent=2))
        finally:store.close()


if __name__=='__main__':main()
