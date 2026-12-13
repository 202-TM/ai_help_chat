from concurrent.futures import ThreadPoolExecutor
import asyncio
import contextlib
import hmac
import json
import logging
import secrets
import socket
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web

import assistant
from importer import seed_contacts, seed_conversations
from media import Media
from model import normalize_event
from scope import event_in_scope, selected_scope, scope_time_allowed
from store import Store

LOG = logging.getLogger('archive')
READ_ACTIONS = {
    'get_login_info', 'get_status', 'get_version_info', 'get_friend_list',
    'get_group_list', 'get_image', 'get_friend_msg_history', 'get_group_msg_history',
}


def _is_placeholder(value: str) -> bool:
    s = str(value or '').strip()
    if not s or len(s) < 4:
        return True
    upper = s.upper()
    return upper.startswith('CHANGE_ME') or upper.startswith('YOUR_') or '<' in s or '>' in s


def _local_ipv4() -> set[str]:
    """本机在局域网里的 IPv4，用于 lan_access 时放行 Host 校验。"""
    addresses: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = str(info[4][0])
            if address and not address.startswith('127.'):
                addresses.add(address)
    except OSError:
        pass
    try:
        # 主机名解析不一定覆盖当前上网网卡；用一个不发包的 UDP connect 取主地址。
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(('8.8.8.8', 80))
            address = str(probe.getsockname()[0])
            if address and not address.startswith('127.'):
                addresses.add(address)
        finally:
            probe.close()
    except OSError:
        pass
    return addresses


def _host_entry(value, port: int) -> str:
    """把配置里的 host 归一成 request.host 的 `name:port` 形式。"""
    text = str(value or '').strip().lower()
    if '://' in text:
        text = text.split('://', 1)[1]
    text = text.split('/', 1)[0]
    if not text:
        return ''
    if ':' not in text:
        text = f'{text}:{port}'
    return text


def validate_archive_config(config: dict):
    if not isinstance(config, dict):
        raise ValueError('Archive config must be a JSON object')
    account = str(config.get('account') or '').strip()
    if not account or account.upper().startswith(('CHANGE_ME', 'YOUR_')):
        raise ValueError('Archive config requires a valid non-placeholder account')
    port = int(config.get('port') or 0)
    if not (1 <= port <= 65535):
        raise ValueError('Archive config requires a valid TCP port')
    source_token = str(config.get('source_token') or '').strip()
    ui_token = str(config.get('ui_token') or '').strip()
    if _is_placeholder(source_token) or _is_placeholder(ui_token):
        raise ValueError('Archive config requires non-empty, non-placeholder source_token and ui_token')
    if hmac.compare_digest(source_token, ui_token):
        raise ValueError('source_token and ui_token must be distinct')


class Archive:
    def __init__(self, root, config):
        validate_archive_config(config)
        self.root = Path(root).resolve()
        self.config = config
        config.setdefault('qqdump_dir', str(Path.home() / '.codex' / 'tools' / 'qq-dump'))
        self.db_path = self.root / 'data' / 'archive.sqlite3'
        self.store = Store(self.db_path)
        if (Path(config.get('profile_db', '')).is_file()
                and Path(config.get('message_db', '')).is_file()):
            try:
                seed_contacts(self.store, config)
                seed_conversations(self.store, config)
            except (OSError, ValueError, sqlite3.Error) as exc:
                LOG.warning('Snapshot catalog seeding skipped: %s', type(exc).__name__)
        self.contacts = self.store.mappings()
        self.selected_only = config.get('capture_mode', 'selected') != 'all'
        self.selection = None
        self._selection_revisions = {}
        if self.selected_only:
            self.store.set_state('selected_scope', None)
            self.store.commit()
        self.media = Media(self.root, self.db_path, config)
        self.connection = None
        self._ws_connecting = False
        self._conn_pending = {}
        self.source = None
        self.last_frame = None
        self.tasks = []
        self.backfill_task = None
        self.group_names = {}
        self.reconcile_cutoff = self.store.get_state('last_connection_seen', time.time())
        self._live_sync_at = {}
        self._live_sync_inflight = {}
        self._read_local = threading.local()
        self._read_stores = []
        self._read_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='archive-ro')
        self._import_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='archive-import')
        self._import_task = None

    @property
    def pending(self):
        return self._conn_pending

    def event_allowed(self, event):
        return not self.selected_only or event_in_scope(event, self.selection, self.config['account'], self.contacts)

    async def selection_api(self, request):
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError('Invalid selection')
            scope = None if payload.get('clear') is True else selected_scope(payload, self.config['account'])
            client = str(payload.get('client_id') or '')[:80]
            revision = int(payload.get('revision', 0))
            # Same revision is an idempotent retry: the previous response may have
            # been lost after the service already applied it. Only strictly older
            # revisions are stale.
            if client and revision < self._selection_revisions.get(client, -1):
                raise web.HTTPConflict(text='stale selection')
            if client and revision == self._selection_revisions.get(client):
                # An acknowledgement retry must not reset the live listening cursor.
                return web.json_response({'ok': True})
        except (ValueError, TypeError, OverflowError):
            raise web.HTTPBadRequest(text='invalid selection or date range')
        self.selection = scope
        if client:
            self._selection_revisions[client] = revision
            if len(self._selection_revisions) > 32:
                self._selection_revisions.pop(next(iter(self._selection_revisions)))
        self._live_sync_at.clear()
        self.store.set_state('selected_scope', scope)
        self.store.commit()
        return web.json_response({'ok': True})

    def _scoped_import_sync(self, kind, peer, start_ts, end_ts):
        from importer import import_snapshot
        return import_snapshot(self.root, self.config, kind, None, peer, start_ts, end_ts)

    async def _run_scoped_import(self, key):
        kind, peer, start_ts, end_ts = key
        try:
            result = await asyncio.get_running_loop().run_in_executor(
                self._import_pool, self._scoped_import_sync, kind, peer, start_ts, end_ts)
            state = {'ok': True, 'key': list(key), 'result': result, 'at': time.time()}
        except Exception as exc:
            LOG.warning('Scoped snapshot import failed: %s', type(exc).__name__)
            state = {'ok': False, 'key': list(key), 'reason': type(exc).__name__, 'at': time.time()}
        if not self.store.get_state('import_progress', {}):
            self.store.set_state('import_progress', {
                'state': 'complete',
                'processed_this_run': 0,
                'total': 0,
            })
        self.store.set_state('last_scoped_import', state)
        self.store.commit()
        self._import_task = None

    async def import_selection_api(self, request):
        if not self.selected_only:
            raise web.HTTPBadRequest(text='selection mode is disabled')
        scope = self.selection
        if not scope:
            raise web.HTTPForbidden(text='select a conversation and date range first')
        profile_db = Path(self.config.get('profile_db', ''))
        message_db = Path(self.config.get('message_db', ''))
        if not profile_db.is_file() or not message_db.is_file():
            return web.json_response({'ok': False, 'reason': 'snapshot_not_configured'})
        if self._import_task is not None and not self._import_task.done():
            return web.json_response({'ok': True, 'state': 'already_importing'})
        key = (scope['kind'], scope['peer'], scope['start_ts'], scope['end_ts'])
        self._import_task = asyncio.create_task(self._run_scoped_import(key))
        return web.json_response({'ok': True, 'state': 'started'})

    async def import_status_api(self, request):
        importing = bool(self._import_task and not self._import_task.done())
        return web.json_response({
            'ok': True,
            'importing': importing,
            'last': self.store.get_state('last_scoped_import'),
            'progress': self.store.get_state('import_progress', {}),
        })

    async def rpc(self, action, params=None):
        if action not in READ_ACTIONS:
            raise ValueError('action_not_read_only')
        ws = self.connection
        pending_map = self._conn_pending
        if ws is None or ws.closed:
            raise RuntimeError('source_not_connected')
        echo = secrets.token_hex(12)
        future = asyncio.get_running_loop().create_future()
        pending_map[echo] = future
        try:
            await ws.send_json({'action': action, 'params': params or {}, 'echo': echo})
            result = await asyncio.wait_for(future, 35)
            if result.get('status') != 'ok' or result.get('retcode', 0) != 0:
                raise RuntimeError('source_action_failed')
            return result.get('data')
        finally:
            pending_map.pop(echo, None)

    async def websocket(self, request):
        source = request.match_info['source']
        if source not in ('snowluma', 'napcat'):
            raise web.HTTPNotFound()
        token = request.headers.get('Authorization', '').removeprefix('Bearer ')
        if not token or not hmac.compare_digest(token, self.config['source_token']):
            raise web.HTTPUnauthorized()
        if request.headers.get('X-Self-ID') != str(self.config['account']):
            raise web.HTTPForbidden()
        if self._ws_connecting or (self.connection is not None and not self.connection.closed):
            raise web.HTTPConflict()
        self._ws_connecting = True
        conn_pending = {}
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=16 * 1024 * 1024)
        try:
            await ws.prepare(request)
            self.reconcile_cutoff = self.store.get_state(
                'last_disconnect',
                self.store.get_state('last_connection_seen', time.time()),
            )
            self.connection = ws
            self._conn_pending = conn_pending
            self.source = source
            self.last_frame = time.time()
        finally:
            self._ws_connecting = False
        LOG.info('Source connected: %s', source)
        self.start_backfill()
        try:
            async for packet in ws:
                if packet.type != aiohttp.WSMsgType.TEXT:
                    continue
                self.last_frame = time.time()
                try:
                    event = json.loads(packet.data)
                    if not isinstance(event, dict):
                        continue
                    echo = str(event.get('echo', ''))
                    if echo in conn_pending:
                        future = conn_pending[echo]
                        if not future.done():
                            future.set_result(event)
                        continue
                    if str(event.get('self_id', '')) != str(self.config['account']):
                        continue
                    try:
                        self.store.set_state('last_connection_seen', self.last_frame)
                        if event.get('post_type') in ('message', 'message_sent', 'notice'):
                            if self.event_allowed(event):
                                self.store.journal(source, event)
                        else:
                            self.store.commit()
                    except sqlite3.OperationalError:
                        self.store.db.rollback()
                        LOG.warning('Transient SQLite lock while journaling live frame')
                except (ValueError, TypeError):
                    LOG.warning('Rejected malformed source frame')
        finally:
            if self.connection is ws:
                self.connection = None
                self._conn_pending = {}
            with contextlib.suppress(sqlite3.Error):
                self.store.set_state('last_disconnect', time.time())
                self.store.commit()
            for future in list(conn_pending.values()):
                if not future.done():
                    future.set_exception(RuntimeError('source_disconnected'))
            LOG.info('Source disconnected')
        return ws

    async def _drain_raw_batch(self):
        try:
            rows = self.store.db.execute('SELECT * FROM raw_events WHERE processed=0 ORDER BY id LIMIT 150').fetchall()
        except sqlite3.OperationalError:
            return 0
        if not rows:
            return 0
        processed_count = 0
        touched = False
        for row in rows:
            try:
                self.store.db.execute('SAVEPOINT sp_raw_row')
                event = json.loads(row['payload'])
                if not self.event_allowed(event):
                    self.store.db.execute('UPDATE raw_events SET processed=1 WHERE id=?', (row['id'],))
                    self.store.db.execute('RELEASE SAVEPOINT sp_raw_row')
                    touched = True
                    processed_count += 1
                    continue
                if event.get('notice_type') in ('group_recall', 'friend_recall'):
                    done = self.store.recall(row['source'], event, self.config['account'])
                    status = 1 if done else 2
                else:
                    if event.get('message_type') == 'group' and not event.get('group_name'):
                        event['group_name'] = self.group_names.get(str(event.get('group_id')), '')
                    m = normalize_event(event, row['source'], self.config['account'], self.contacts)
                    if m:
                        if not event.get('message_id'):
                            m['protocol_id'] = 'raw-event-' + str(row['id'])
                        self.store.upsert(m)
                    status = 1
                self.store.db.execute('UPDATE raw_events SET processed=?,error=NULL WHERE id=?', (status, row['id']))
                self.store.db.execute('RELEASE SAVEPOINT sp_raw_row')
                processed_count += 1
                touched = True
            except sqlite3.OperationalError:
                # Transient lock contention: roll back current savepoint and commit already-staged rows if possible.
                with contextlib.suppress(sqlite3.Error):
                    self.store.db.execute('ROLLBACK TO SAVEPOINT sp_raw_row')
                    self.store.db.execute('RELEASE SAVEPOINT sp_raw_row')
                break
            except Exception as e:
                with contextlib.suppress(sqlite3.Error):
                    self.store.db.execute('ROLLBACK TO SAVEPOINT sp_raw_row')
                    self.store.db.execute('RELEASE SAVEPOINT sp_raw_row')
                    self.store.db.execute('UPDATE raw_events SET processed=-1,error=? WHERE id=?', (type(e).__name__, row['id']))
                    touched = True
                LOG.exception('Event normalization failed for journal row %s', row['id'])
        if touched:
            try:
                self.store.commit()
            except sqlite3.OperationalError:
                with contextlib.suppress(sqlite3.Error):
                    self.store.db.rollback()
                return 0
        return processed_count

    async def raw_worker(self):
        while True:
            try:
                count = await self._drain_raw_batch()
                if not count:
                    await asyncio.sleep(0.2)
                else:
                    await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception('Unexpected error in raw_worker')
                await asyncio.sleep(0.5)

    def _media_scope(self):
        scope = self.selection
        if not scope:
            return ' AND 0', []
        intervals = '(m.ts>=? AND m.ts<?)'
        args = [str(self.config['account']), scope['kind'], scope['peer'], scope['start_ts'], scope['end_ts']]
        if scope.get('listen_from') is not None:
            intervals += ' OR (m.ts>=? AND m.ts<?)'
            args.extend((scope['listen_from'], int(time.time()) + 6))
        return ' AND m.account=? AND m.kind=? AND m.peer=? AND (' + intervals + ')', args

    async def image_worker(self):
        while True:
            try:
                scope_sql, scope_params = '', []
                if self.selected_only:
                    if not self.selection:
                        await asyncio.sleep(1)
                        continue
                    scope_sql, scope_params = self._media_scope()
                row = self.store.db.execute(
                    '''SELECT a.*,m.has_live FROM attachments a INDEXED BY attachment_schedule JOIN messages m ON m.id=a.message_id
                       WHERE a.state IN ('pending','retry') AND a.retry_at<=?''' + scope_sql +
                    ' ORDER BY a.priority DESC,a.id LIMIT 1',
                    (time.time(), *scope_params),
                ).fetchone()
                if row is None:
                    await asyncio.sleep(1)
                    continue
                self.store.db.execute("UPDATE attachments SET state='processing',attempts=attempts+1 WHERE id=?", (row['id'],))
                self.store.commit()
                try:
                    result = await self.media.fetch(self.http, json.loads(row['metadata']), self.rpc, historical=not row['has_live'])
                    if result:
                        self.store.db.execute(
                            '''UPDATE attachments SET state='saved',sha256=?,relative_path=?,size=?,width=?,height=?,variant=?,error=NULL,updated=? WHERE id=?''',
                            (result['sha256'], result['relative_path'], result['size'], result['width'], result['height'], result['variant'], time.time(), row['id']),
                        )
                    else:
                        self.store.db.execute("UPDATE attachments SET state='missing',error='cache_not_available',updated=? WHERE id=?", (time.time(), row['id']))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    attempts = row['attempts'] + 1
                    self.store.db.execute(
                        'UPDATE attachments SET state=?,error=?,retry_at=?,updated=? WHERE id=?',
                        ('retry' if attempts < 6 else 'missing', type(e).__name__, time.time() + min(3600, 30 * 2 ** attempts), time.time(), row['id']),
                    )
                    LOG.warning('Image fetch deferred: attachment=%s error=%s', row['id'], type(e).__name__)
                self.store.commit()
            except asyncio.CancelledError:
                raise
            except sqlite3.OperationalError:
                with contextlib.suppress(sqlite3.Error):
                    self.store.db.rollback()
                await asyncio.sleep(0.5)
            except Exception:
                LOG.exception('Unexpected error in image_worker')
                await asyncio.sleep(1.0)

    def start_backfill(self):
        if self.backfill_task is None or self.backfill_task.done():
            self.backfill_task = asyncio.create_task(self.backfill())

    async def backfill(self):
        if self.selected_only:
            return
        await asyncio.sleep(2)
        try:
            groups = await self.rpc('get_group_list')
            if isinstance(groups, list):
                self.group_names = {str(r['group_id']): str(r.get('group_name') or '') for r in groups if r.get('group_id')}
                for gid, name in self.group_names.items():
                    self.store.db.execute(
                        "UPDATE conversations SET title=? WHERE account=? AND kind='group' AND peer_uin=?",
                        (name, str(self.config['account']), gid),
                    )
                self.store.commit()
        except (RuntimeError, TimeoutError, sqlite3.Error):
            pass
        conversations = self.store.conversations(self.config.get('backfill_conversations', 20), account=str(self.config['account']))
        cutoff_global = self.reconcile_cutoff
        result = {'state': 'running', 'sessions': 0, 'events': 0, 'gaps': 0, 'errors': 0, 'started': time.time()}
        with contextlib.suppress(sqlite3.Error):
            self.store.set_state('reconcile', result)
            self.store.commit()
        for conv in conversations:
            if not str(conv['peer_uin'] or '').isdigit():
                continue
            cutoff = min(conv['last_ts'], cutoff_global) - 120
            action = 'get_group_msg_history' if conv['kind'] == 'group' else 'get_friend_msg_history'
            anchor = None
            seen = set()
            complete = False
            try:
                for _ in range(self.config.get('backfill_pages', 5)):
                    params = {'group_id' if conv['kind'] == 'group' else 'user_id': conv['peer_uin'], 'count': 30}
                    if self.source == 'napcat':
                        params.update(message_seq=anchor or '0', reverse_order=False)
                    else:
                        params.update(message_id=int(anchor or 0), reverse_order=True)
                    data = await self.rpc(action, params)
                    events = data.get('messages', []) if isinstance(data, dict) else []
                    if not events:
                        complete = True
                        break
                    page_added = 0
                    for raw in events:
                        event = dict(raw)
                        event['self_id'] = self.config['account']
                        sender = str((event.get('sender') or {}).get('user_id') or event.get('user_id'))
                        event['post_type'] = 'message_sent' if sender == str(self.config['account']) else 'message'
                        event['message_type'] = conv['kind']
                        if conv['kind'] == 'group':
                            event['group_id'] = conv['peer_uin']
                        elif sender == str(self.config['account']):
                            event['target_id'] = conv['peer_uin']
                        if self.store.journal(self.source, event, commit=False):
                            result['events'] += 1
                            page_added += 1
                    if page_added:
                        self.store.commit()
                    oldest = min(events, key=lambda x: int(x.get('time') or 0))
                    if page_added == 0 or int(oldest.get('time') or 0) <= cutoff:
                        complete = True
                        break
                    next_anchor = str(oldest.get('message_id') or '')
                    if not next_anchor or next_anchor in seen:
                        break
                    seen.add(next_anchor)
                    anchor = next_anchor
                    await asyncio.sleep(0.15)
                if not complete:
                    result['gaps'] += 1
            except (RuntimeError, TimeoutError, ValueError, TypeError, sqlite3.Error):
                result['errors'] += 1
            result['sessions'] += 1
            with contextlib.suppress(sqlite3.Error):
                self.store.set_state('reconcile', result.copy())
                self.store.commit()
            await asyncio.sleep(0.2)
        result.update(state='complete', finished=time.time())
        self.reconcile_cutoff = result['finished']
        with contextlib.suppress(sqlite3.Error):
            self.store.set_state('reconcile', result)
            self.store.commit()
        LOG.info('History reconciliation finished: sessions=%s events=%s gaps=%s errors=%s', result['sessions'], result['events'], result['gaps'], result['errors'])

    async def maintenance(self):
        while True:
            try:
                await asyncio.sleep(300)
                for row in self.store.db.execute('SELECT * FROM raw_events WHERE processed=2 LIMIT 1000').fetchall():
                    event = json.loads(row['payload'])
                    if self.event_allowed(event) and self.store.recall(row['source'], event, self.config['account']):
                        self.store.db.execute('UPDATE raw_events SET processed=1 WHERE id=?', (row['id'],))
                self.store.commit()
                with contextlib.suppress(sqlite3.Error):
                    self.store.db.execute('PRAGMA wal_checkpoint(PASSIVE)')
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception('Unexpected error in maintenance')

    async def read(self, method, *args, **kwargs):
        def run():
            store = getattr(self._read_local, 'store', None)
            if store is None:
                store = Store(self.db_path, read_only=True)
                self._read_local.store = store
                self._read_stores.append(store)
            return getattr(store, method)(*args, **kwargs)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._read_pool, run)

    async def health(self, request):
        return web.json_response({
            'ok': True,
            'service': 'QQ Chat Archive',
            'version': '0.1.1',
            'sqlite_version': sqlite3.sqlite_version,
            'source_connected': self.connection is not None and not self.connection.closed,
        })

    async def status(self, request):
        result = await self.read('stats')
        result.update(
            account=self.config['account'],
            source=self.source,
            source_connected=self.connection is not None and not self.connection.closed,
            last_frame=self.last_frame,
            reconcile=self.store.get_state('reconcile', {}),
        )
        return web.json_response(result)

    async def assistant_status(self, request):
        return web.json_response(assistant.public_status(self.root))

    async def assistant_key_api(self, request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('Invalid payload')
            result = assistant.save_key(
                self.root,
                str(body.get('key') or ''),
                body.get('model'),
                body.get('base_url'),
            )
        except (ValueError, OSError) as exc:
            raise web.HTTPBadRequest(text=str(exc))
        return web.json_response(result)

    async def assistant_scope_api(self, request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('Invalid payload')
            result = assistant.save_scope(self.root, {**body, 'platform': 'qq', 'account': str(self.config['account'])})
        except (ValueError, OSError) as exc:
            raise web.HTTPBadRequest(text=str(exc))
        return web.json_response(result)

    async def assistant_generate_api(self, request):
        try:
            state = assistant.load_state(self.root)
            rows, scope = assistant.fetch_rows(self.store, self.config, state)
            system, user = assistant.build_prompt(
                rows, scope, redact=True,
                owner_account=str(self.config.get('account') or ''),
                owner_uid=str(self.config.get('owner_uid') or ''),
            )
            loop = asyncio.get_running_loop()
            content = await loop.run_in_executor(None, assistant.chat, state, system, user)
            candidates = assistant.parse_candidates(content)
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc))
        except Exception as exc:
            LOG.warning('assistant generation failed: %s', type(exc).__name__)
            raise web.HTTPBadGateway(text='model request failed')
        if not candidates:
            raise web.HTTPBadRequest(text='model returned no candidates')
        return web.json_response({'candidates': candidates})

    async def conversations_api(self, request):
        try:
            limit = min(max(int(request.query.get('limit', 500)), 1), 2000)
        except ValueError:
            limit = 500
        with_latest = request.query.get('with_latest') in ('1', 'true')
        if self.selected_only:
            with_latest = False
        account = str(self.config['account']) if request.query.get('account_only', '1') in ('1', 'true') else None
        source = str(request.query.get('source') or '').strip().lower()
        if source not in ('qq', 'wechat'):
            source = None
        return web.json_response(await self.read('conversations', limit, account, with_latest, source))

    async def _do_sync_peer(self, kind: str, peer: str) -> dict:
        peer_uin = str(peer)
        acc = str(self.config['account'])
        if not peer_uin.isdigit():
            row = self.store.db.execute(
                'SELECT peer_uin FROM conversations WHERE account=? AND kind=? AND peer=? LIMIT 1',
                (acc, kind, peer_uin),
            ).fetchone()
            if row and str(row[0] or '').isdigit():
                peer_uin = str(row[0])
            else:
                row2 = self.store.db.execute('SELECT uin FROM contacts WHERE uid=? LIMIT 1', (peer_uin,)).fetchone()
                if row2 and str(row2[0] or '').isdigit():
                    peer_uin = str(row2[0])
        if not peer_uin.isdigit():
            return {'ok': False, 'reason': 'unresolvable_peer', 'added': 0, 'drained': True}
        action = 'get_group_msg_history' if kind == 'group' else 'get_friend_msg_history'
        params = {'group_id' if kind == 'group' else 'user_id': peer_uin, 'count': 30}
        if self.source == 'napcat':
            params.update(message_seq='0', reverse_order=False)
        else:
            params.update(message_id=0, reverse_order=True)
        try:
            data = await asyncio.wait_for(self.rpc(action, params), timeout=5.0)
            events = data.get('messages', []) if isinstance(data, dict) else []
            added = 0
            max_raw_id = 0
            for raw in events:
                event = dict(raw)
                event['self_id'] = acc
                sender = str((event.get('sender') or {}).get('user_id') or event.get('user_id'))
                event['post_type'] = 'message_sent' if sender == acc else 'message'
                event['message_type'] = kind
                if kind == 'group':
                    event['group_id'] = peer_uin
                elif sender == acc:
                    event['target_id'] = peer_uin
                if not self.event_allowed(event):
                    continue
                rid = self.store.journal(self.source or 'snowluma', event, commit=False)
                if rid:
                    added += 1
                    if rid > max_raw_id:
                        max_raw_id = rid
            if added:
                self.store.commit()
            drained = True
            if max_raw_id:
                for _ in range(25):
                    await self._drain_raw_batch()
                    rem = self.store.db.execute(
                        'SELECT count(*) FROM raw_events WHERE id<=? AND processed=0',
                        (max_raw_id,),
                    ).fetchone()[0]
                    if rem == 0:
                        break
                else:
                    drained = False
            self._live_sync_at[(kind, str(peer))] = time.monotonic()
            return {'ok': True, 'added': added, 'drained': drained}
        except Exception as exc:
            return {'ok': False, 'reason': type(exc).__name__, 'added': 0, 'drained': False}

    async def sync_peer_once(self, kind, peer):
        if self.selected_only and (not self.selection or kind != self.selection['kind'] or str(peer) != self.selection['peer']):
            return {'ok': False, 'reason': 'conversation_not_selected', 'added': 0, 'drained': False}
        if kind not in ('group', 'private') or not peer:
            return {'ok': False, 'reason': 'invalid_peer', 'added': 0, 'drained': False}
        if self.connection is None or self.connection.closed:
            return {'ok': False, 'reason': 'source_disconnected', 'added': 0, 'drained': False}
        key = (kind, str(peer))
        inflight = self._live_sync_inflight.get(key)
        if inflight is not None and not inflight.done():
            return await inflight
        now = time.monotonic()
        if now - self._live_sync_at.get(key, -999.0) < 6.0:
            return {'ok': True, 'added': 0, 'drained': True, 'throttled': True}
        task = asyncio.create_task(self._do_sync_peer(kind, str(peer)))
        self._live_sync_inflight[key] = task
        try:
            return await task
        finally:
            if self._live_sync_inflight.get(key) is task:
                self._live_sync_inflight.pop(key, None)

    async def sync_peer_api(self, request):
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text='invalid json')
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text='invalid payload')
        res = await self.sync_peer_once(str(body.get('kind') or ''), str(body.get('peer') or ''))
        return web.json_response(res)

    async def messages_api(self, request):
        try:
            kind = request.query.get('kind')
            peer = request.query.get('peer')
            scope = self.selection if self.selected_only else None
            if self.selected_only and (not scope or kind != scope['kind'] or peer != scope['peer']):
                raise web.HTTPForbidden(text='select a conversation and date range first')
            if request.query.get('sync_live') in ('1', 'true') and kind and peer:
                await self.sync_peer_once(kind, peer)
            account = str(self.config['account']) if request.query.get('account_only', '1') in ('1', 'true') else None
            after_ts = int(request.query['after_ts']) if 'after_ts' in request.query else None
            end_ts = int(request.query['end_ts']) if 'end_ts' in request.query else None
            if scope:
                account = str(self.config['account'])
                if request.query.get('live') == '1':
                    if scope.get('listen_from') is None:
                        raise web.HTTPForbidden(text='listening is paused')
                    after_ts = max(scope['listen_from'], after_ts or scope['listen_from'])
                    end_ts = min(int(time.time()) + 1, end_ts or int(time.time()) + 1)
                else:
                    after_ts = max(scope['start_ts'], after_ts) if after_ts is not None else scope['start_ts']
                    end_ts = min(scope['end_ts'], end_ts) if end_ts is not None else scope['end_ts']
            result = await self.read(
                'messages',
                kind=kind,
                peer=peer,
                query=request.query.get('q', '')[:300],
                before=request.query.get('before'),
                limit=int(request.query.get('limit', 60)),
                account=account,
                after_ts=after_ts,
                end_ts=end_ts,
            )
        except (ValueError, sqlite3.Error):
            raise web.HTTPBadRequest(text='invalid search request')
        return web.json_response(result)

    async def image_api(self, request):
        try:
            aid = int(request.match_info['id'])
        except ValueError:
            raise web.HTTPNotFound()
        row = self.store.db.execute(
            """SELECT a.relative_path,m.kind,m.peer,m.ts FROM attachments a JOIN messages m ON m.id=a.message_id
               WHERE a.id=? AND a.state='saved' AND m.revoked=0 AND m.account=?""",
            (aid, str(self.config['account'])),
        ).fetchone()
        if not row or not row[0]:
            raise web.HTTPNotFound()
        if self.selected_only and (not self.selection or row[1] != self.selection['kind'] or row[2] != self.selection['peer']
                                   or not scope_time_allowed(self.selection, row[3])):
            raise web.HTTPNotFound()
        path = (self.root / row[0]).resolve()
        base = self.root / 'data' / 'images'
        if base not in path.parents or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=3600'})

    async def retry_images(self, request):
        if self.selected_only:
            scope = self.selection
            if not scope:
                raise web.HTTPForbidden(text='select a conversation and date range first')
            scope_sql, scope_params = self._media_scope()
            self.store.db.execute(
                """UPDATE attachments SET state='pending',attempts=0,retry_at=0
                   WHERE state IN ('missing','retry') AND message_id IN (
                       SELECT m.id FROM messages m WHERE 1=1""" + scope_sql + ')',
                scope_params,
            )
        else:
            self.store.db.execute("UPDATE attachments SET state='pending',attempts=0,retry_at=0 WHERE state IN ('missing','retry')")
        self.store.commit()
        return web.json_response({'ok': True})

    async def reconcile_api(self, request):
        self.start_backfill()
        return web.json_response({'ok': True})

    async def index_page(self, request):
        response = web.FileResponse(self.root / 'static' / 'index.html')
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    async def startup(self, app):
        self.http = aiohttp.ClientSession(trust_env=False)
        self.store.db.execute("UPDATE attachments SET state='pending' WHERE state='processing'")
        self.store.commit()
        self.tasks = [asyncio.create_task(self.raw_worker()), asyncio.create_task(self.maintenance())]
        self.tasks.extend(asyncio.create_task(self.image_worker()) for _ in range(2))

    async def cleanup(self, app):
        if self.backfill_task:
            self.backfill_task.cancel()
        if self._import_task:
            self._import_task.cancel()
            await asyncio.gather(self._import_task, return_exceptions=True)
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, *([self.backfill_task] if self.backfill_task else []), return_exceptions=True)
        if self.connection:
            await self.connection.close()
        await self.http.close()
        self._read_pool.shutdown(wait=True)
        self._import_pool.shutdown(wait=False)
        for s in self._read_stores:
            with contextlib.suppress(Exception):
                s.close()
        self.store.close()


ARCHIVE_KEY = web.AppKey('archive', Archive)


def make_app(root, config):
    archive = Archive(root, config)
    port = config['port']
    allowed_hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
    allowed_hosts |= {
        entry for entry in (_host_entry(host, port) for host in (config.get('allowed_hosts') or [])) if entry
    }
    if config.get('lan_access'):
        # 手机访问时 Host 是电脑的局域网 IP；只在显式开启后放行。
        allowed_hosts |= {f'{ip}:{port}' for ip in _local_ipv4()}
        hostname = socket.gethostname().strip().lower()
        if hostname:
            allowed_hosts.add(f'{hostname}:{port}')
    allowed_origins = {'http://' + host for host in allowed_hosts}
    web_sessions: dict[str, float] = {}
    session_ttl = 12 * 3600

    def _valid_cookie_session(request) -> bool:
        sid = (request.cookies.get('qq_archive_sid') or '').strip()
        if not sid:
            return False
        exp = web_sessions.get(sid)
        if not exp or exp < time.time():
            web_sessions.pop(sid, None)
            return False
        return True

    async def create_web_session(request):
        origin = request.headers.get('Origin')
        if origin and origin not in allowed_origins:
            raise web.HTTPForbidden()
        sid = secrets.token_urlsafe(32)
        now = time.time()
        # Prune expired sessions and cap active sessions
        for k in [k for k, v in web_sessions.items() if v < now]:
            web_sessions.pop(k, None)
        if len(web_sessions) >= 32:
            oldest = min(web_sessions, key=web_sessions.get)
            web_sessions.pop(oldest, None)
        web_sessions[sid] = now + session_ttl
        resp = web.json_response({'ok': True, 'ttl': session_ttl})
        resp.set_cookie(
            'qq_archive_sid', sid,
            httponly=True, samesite='Strict', path='/', max_age=session_ttl,
        )
        return resp

    @web.middleware
    async def auth(request, handler):
        if request.host not in allowed_hosts:
            raise web.HTTPForbidden()
        if request.path.startswith('/onebot/') or request.path == '/health':
            return await handler(request)
        token_q = request.query.get('token', '')
        if token_q and hmac.compare_digest(token_q, config['ui_token']):
            # Redirect legacy ?token= into origin-scoped URL fragment (#token=) without setting host-wide cookies.
            raise web.HTTPFound('/#token=' + quote(token_q, safe=''))
        if request.path == '/' or request.path.startswith('/static/'):
            return await handler(request)
        origin = request.headers.get('Origin')
        if origin and origin not in allowed_origins:
            raise web.HTTPForbidden()
        bearer = request.headers.get('Authorization', '').removeprefix('Bearer ')
        has_bearer = bool(bearer and hmac.compare_digest(bearer, config['ui_token']))
        if not has_bearer:
            if not _valid_cookie_session(request):
                raise web.HTTPUnauthorized()
            # Cookie-authenticated mutating requests must carry a same-origin Origin header.
            if request.method not in ('GET', 'HEAD', 'OPTIONS') and origin not in allowed_origins:
                raise web.HTTPForbidden()
        return await handler(request)

    app = web.Application(middlewares=[auth], client_max_size=1024 * 1024)
    app[ARCHIVE_KEY] = archive
    app['archive'] = archive
    app.router.add_get('/health', archive.health)
    app.router.add_get('/onebot/{source}', archive.websocket)
    app.router.add_get('/', archive.index_page)
    app.router.add_post('/api/auth/session', create_web_session)
    app.router.add_get('/api/status', archive.status)
    app.router.add_get('/api/assistant/status', archive.assistant_status)
    app.router.add_post('/api/assistant/key', archive.assistant_key_api)
    app.router.add_post('/api/assistant/scope', archive.assistant_scope_api)
    app.router.add_post('/api/assistant/generate', archive.assistant_generate_api)
    app.router.add_get('/api/conversations', archive.conversations_api)
    app.router.add_get('/api/messages', archive.messages_api)
    app.router.add_post('/api/selection', archive.selection_api)
    app.router.add_post('/api/import-selection', archive.import_selection_api)
    app.router.add_get('/api/import-status', archive.import_status_api)
    app.router.add_post('/api/sync-peer', archive.sync_peer_api)
    app.router.add_get('/images/{id}', archive.image_api)
    app.router.add_post('/api/retry-images', archive.retry_images)
    app.router.add_post('/api/reconcile', archive.reconcile_api)
    app.router.add_static('/static/', Path(root) / 'static', show_index=False)
    app.on_startup.append(archive.startup)
    app.on_cleanup.append(archive.cleanup)
    return app
