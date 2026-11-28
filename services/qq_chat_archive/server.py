from concurrent.futures import ThreadPoolExecutor
import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from importer import seed_contacts
from media import Media
from model import dumps,normalize_event
from store import Store

LOG=logging.getLogger('archive')
READ_ACTIONS={'get_login_info','get_status','get_version_info','get_friend_list','get_group_list','get_image','get_friend_msg_history','get_group_msg_history'}


class Archive:
    def __init__(self,root,config):
        self.root=Path(root).resolve();self.config=config
        self.db_path=self.root/'data'/'archive.sqlite3'
        self.store=Store(self.db_path)
        if Path(config.get('profile_db','')).is_file():seed_contacts(self.store,config)
        self.contacts=self.store.mappings()
        self.media=Media(self.root,self.db_path,config)
        self.connection=None;self.source=None;self.last_frame=None
        self.pending={};self.tasks=[];self.backfill_task=None
        self.group_names={}
        self.reconcile_cutoff=self.store.get_state('last_connection_seen',time.time())
        self._live_sync_at={}
        self._read_local=threading.local()
        self._read_stores=[]
        self._read_pool=ThreadPoolExecutor(max_workers=2, thread_name_prefix='archive-ro')

    async def rpc(self,action,params=None):
        if action not in READ_ACTIONS:raise ValueError('action_not_read_only')
        if self.connection is None or self.connection.closed:raise RuntimeError('source_not_connected')
        echo=secrets.token_hex(12)
        future=asyncio.get_running_loop().create_future();self.pending[echo]=future
        try:
            await self.connection.send_json({'action':action,'params':params or {},'echo':echo})
            result=await asyncio.wait_for(future,35)
            if result.get('status')!='ok' or result.get('retcode',0)!=0:raise RuntimeError('source_action_failed')
            return result.get('data')
        finally:self.pending.pop(echo,None)

    async def websocket(self,request):
        source=request.match_info['source']
        if source not in ('snowluma','napcat'):raise web.HTTPNotFound()
        token=request.headers.get('Authorization','').removeprefix('Bearer ')
        if not hmac.compare_digest(token,self.config['source_token']):raise web.HTTPUnauthorized()
        if request.headers.get('X-Self-ID')!=self.config['account']:raise web.HTTPForbidden()
        if self.connection is not None and not self.connection.closed:raise web.HTTPConflict()
        ws=web.WebSocketResponse(heartbeat=30,max_msg_size=16*1024*1024)
        await ws.prepare(request)
        self.reconcile_cutoff=self.store.get_state('last_disconnect',self.store.get_state('last_connection_seen',time.time()))
        self.connection=ws;self.source=source;self.last_frame=time.time()
        LOG.info('Source connected: %s',source)
        self.start_backfill()
        try:
            async for packet in ws:
                if packet.type!=aiohttp.WSMsgType.TEXT:continue
                self.last_frame=time.time()
                try:
                    event=json.loads(packet.data)
                    if not isinstance(event,dict):continue
                    echo=str(event.get('echo',''))
                    if echo in self.pending:
                        future=self.pending[echo]
                        if not future.done():future.set_result(event)
                        continue
                    if str(event.get('self_id',''))!=self.config['account']:continue
                    self.store.set_state('last_connection_seen',self.last_frame)
                    if event.get('post_type') in ('message','message_sent','notice'):
                        self.store.journal(source,event)
                    else:self.store.commit()
                except (ValueError,TypeError):LOG.warning('Rejected malformed source frame')
        finally:
            if self.connection is ws:self.connection=None
            self.store.set_state('last_disconnect',time.time());self.store.commit()
            for future in list(self.pending.values()):
                if not future.done():future.set_exception(RuntimeError('source_disconnected'))
            LOG.info('Source disconnected')
        return ws

    async def _drain_raw_batch(self):
        rows=self.store.db.execute('SELECT * FROM raw_events WHERE processed=0 ORDER BY id LIMIT 100').fetchall()
        for row in rows:
            try:
                event=json.loads(row['payload'])
                if event.get('notice_type') in ('group_recall','friend_recall'):
                    done=self.store.recall(row['source'],event,self.config['account'])
                    status=1 if done else 2
                else:
                    if event.get('message_type')=='group' and not event.get('group_name'):
                        event['group_name']=self.group_names.get(str(event.get('group_id')),'')
                    m=normalize_event(event,row['source'],self.config['account'],self.contacts)
                    if m:
                        if not event.get('message_id'):m['protocol_id']='raw-event-'+str(row['id'])
                        self.store.upsert(m)
                    status=1
                self.store.db.execute('UPDATE raw_events SET processed=?,error=NULL WHERE id=?',(status,row['id']))
                self.store.commit()
            except Exception as e:
                self.store.db.rollback()
                self.store.db.execute('UPDATE raw_events SET processed=-1,error=? WHERE id=?',(type(e).__name__,row['id']))
                self.store.commit();LOG.exception('Event normalization failed for journal row %s',row['id'])
        return len(rows)

    async def raw_worker(self):
        while True:
            count=await self._drain_raw_batch()
            if not count:await asyncio.sleep(.2)
            else:await asyncio.sleep(0)

    async def image_worker(self):
        while True:
            row=self.store.db.execute('''SELECT a.*,m.has_live FROM attachments a INDEXED BY attachment_schedule JOIN messages m ON m.id=a.message_id
                WHERE a.state IN ('pending','retry') AND a.retry_at<=? ORDER BY a.priority DESC,a.id LIMIT 1''',(time.time(),)).fetchone()
            if row is None:
                await asyncio.sleep(1);continue
            self.store.db.execute("UPDATE attachments SET state='processing',attempts=attempts+1 WHERE id=?",(row['id'],));self.store.commit()
            try:
                result=await self.media.fetch(self.http,json.loads(row['metadata']),self.rpc,historical=not row['has_live'])
                if result:
                    self.store.db.execute('''UPDATE attachments SET state='saved',sha256=?,relative_path=?,size=?,width=?,height=?,variant=?,error=NULL,updated=? WHERE id=?''',
                        (result['sha256'],result['relative_path'],result['size'],result['width'],result['height'],result['variant'],time.time(),row['id']))
                else:
                    self.store.db.execute("UPDATE attachments SET state='missing',error='cache_not_available',updated=? WHERE id=?",(time.time(),row['id']))
            except asyncio.CancelledError:raise
            except Exception as e:
                attempts=row['attempts']+1
                self.store.db.execute('UPDATE attachments SET state=?,error=?,retry_at=?,updated=? WHERE id=?',
                    ('retry' if attempts<6 else 'missing',type(e).__name__,time.time()+min(3600,30*2**attempts),time.time(),row['id']))
                LOG.warning('Image fetch deferred: attachment=%s error=%s',row['id'],type(e).__name__)
            self.store.commit()

    def start_backfill(self):
        if self.backfill_task is None or self.backfill_task.done():
            self.backfill_task=asyncio.create_task(self.backfill())

    async def backfill(self):
        await asyncio.sleep(2)
        try:
            groups=await self.rpc('get_group_list')
            if isinstance(groups,list):
                self.group_names={str(r['group_id']):str(r.get('group_name') or '') for r in groups if r.get('group_id')}
                for gid,name in self.group_names.items():
                    self.store.db.execute("UPDATE conversations SET title=? WHERE kind='group' AND peer_uin=?",(name,gid))
                self.store.commit()
        except (RuntimeError,TimeoutError):pass
        conversations=self.store.conversations(self.config.get('backfill_conversations',20))
        cutoff_global=self.reconcile_cutoff
        result={'state':'running','sessions':0,'events':0,'gaps':0,'errors':0,'started':time.time()}
        self.store.set_state('reconcile',result);self.store.commit()
        for conv in conversations:
            if not conv['peer_uin'].isdigit():continue
            cutoff=min(conv['last_ts'],cutoff_global)-120
            action='get_group_msg_history' if conv['kind']=='group' else 'get_friend_msg_history'
            anchor=None;seen=set();complete=False
            try:
                for _ in range(self.config.get('backfill_pages',5)):
                    params={'group_id' if conv['kind']=='group' else 'user_id':conv['peer_uin'], 'count':30}
                    if self.source=='napcat':
                        params.update(message_seq=anchor or '0',reverse_order=False)
                    else:params.update(message_id=int(anchor or 0),reverse_order=True)
                    data=await self.rpc(action,params)
                    events=data.get('messages',[]) if isinstance(data,dict) else []
                    if not events:complete=True;break
                    for raw in events:
                        event=dict(raw);event['self_id']=self.config['account']
                        sender=str((event.get('sender') or {}).get('user_id') or event.get('user_id'))
                        event['post_type']='message_sent' if sender==self.config['account'] else 'message'
                        event['message_type']=conv['kind']
                        if conv['kind']=='group':event['group_id']=conv['peer_uin']
                        elif sender==self.config['account']:event['target_id']=conv['peer_uin']
                        self.store.journal(self.source,event);result['events']+=1
                    oldest=min(events,key=lambda x:int(x.get('time') or 0))
                    if int(oldest.get('time') or 0)<=cutoff:complete=True;break
                    next_anchor=str(oldest.get('message_id') or '')
                    if not next_anchor or next_anchor in seen:break
                    seen.add(next_anchor);anchor=next_anchor
                    await asyncio.sleep(.15)
                if not complete:result['gaps']+=1
            except (RuntimeError,TimeoutError,ValueError,TypeError):result['errors']+=1
            result['sessions']+=1
            self.store.set_state('reconcile',result.copy());self.store.commit()
            await asyncio.sleep(.2)
        result.update(state='complete',finished=time.time())
        self.reconcile_cutoff=result['finished']
        self.store.set_state('reconcile',result);self.store.commit()
        LOG.info('History reconciliation finished: sessions=%s events=%s gaps=%s errors=%s',result['sessions'],result['events'],result['gaps'],result['errors'])

    async def maintenance(self):
        while True:
            await asyncio.sleep(300)
            for row in self.store.db.execute('SELECT * FROM raw_events WHERE processed=2 LIMIT 1000').fetchall():
                if self.store.recall(row['source'],json.loads(row['payload']),self.config['account']):
                    self.store.db.execute('UPDATE raw_events SET processed=1 WHERE id=?',(row['id'],))
            self.store.commit()
            with contextlib.suppress(sqlite3.Error):
                self.store.db.execute('PRAGMA wal_checkpoint(PASSIVE)')

    async def read(self,method,*args,**kwargs):
        def run():
            store=getattr(self._read_local,'store',None)
            if store is None:
                store=Store(self.db_path, read_only=True)
                self._read_local.store=store
                self._read_stores.append(store)
            return getattr(store,method)(*args,**kwargs)
        loop=asyncio.get_running_loop()
        return await loop.run_in_executor(self._read_pool, run)

    async def health(self,request):
        return web.json_response({'ok':True,'service':'QQ Chat Archive','version':'0.1.0',
            'source_connected':self.connection is not None and not self.connection.closed})

    async def status(self,request):
        result=await self.read('stats')
        result.update(account=self.config['account'],source=self.source,
            source_connected=self.connection is not None and not self.connection.closed,last_frame=self.last_frame,
            reconcile=self.store.get_state('reconcile',{}))
        return web.json_response(result)

    async def conversations_api(self,request):
        try:
            limit=min(max(int(request.query.get('limit',500)),1),2000)
        except ValueError:
            limit=500
        with_latest=request.query.get('with_latest') in ('1','true')
        account=self.config['account'] if request.query.get('account_only') in ('1','true') else None
        return web.json_response(await self.read('conversations',limit,account,with_latest))

    async def sync_peer_once(self,kind,peer):
        if kind not in ('group','private') or not peer:return False
        if self.connection is None or self.connection.closed:return False
        now=time.monotonic()
        key=(kind,str(peer))
        if now-self._live_sync_at.get(key,-999.0)<8.0:return False
        peer_uin=str(peer)
        if not peer_uin.isdigit():
            row=self.store.db.execute('SELECT peer_uin FROM conversations WHERE kind=? AND peer=? LIMIT 1',(kind,peer_uin)).fetchone()
            if row and str(row[0] or '').isdigit():peer_uin=str(row[0])
            else:
                row2=self.store.db.execute('SELECT uin FROM contacts WHERE uid=? LIMIT 1',(peer_uin,)).fetchone()
                if row2 and str(row2[0] or '').isdigit():peer_uin=str(row2[0])
        if not peer_uin.isdigit():return False
        self._live_sync_at[key]=now
        action='get_group_msg_history' if kind=='group' else 'get_friend_msg_history'
        params={'group_id' if kind=='group' else 'user_id':peer_uin,'count':30}
        if self.source=='napcat':params.update(message_seq='0',reverse_order=False)
        else:params.update(message_id=0,reverse_order=True)
        try:
            data=await asyncio.wait_for(self.rpc(action,params),timeout=3.0)
            events=data.get('messages',[]) if isinstance(data,dict) else []
            added=0
            for raw in events:
                event=dict(raw);event['self_id']=self.config['account']
                sender=str((event.get('sender') or {}).get('user_id') or event.get('user_id'))
                event['post_type']='message_sent' if sender==self.config['account'] else 'message'
                event['message_type']=kind
                if kind=='group':event['group_id']=peer_uin
                elif sender==self.config['account']:event['target_id']=peer_uin
                added+=self.store.journal(self.source or 'snowluma',event)
            if added:
                await self._drain_raw_batch()
            return bool(added)
        except Exception:
            return False

    async def messages_api(self,request):
        try:
            kind=request.query.get('kind')
            peer=request.query.get('peer')
            if request.query.get('sync_live') in ('1','true') and kind and peer:
                await self.sync_peer_once(kind,peer)
            account=self.config['account'] if request.query.get('account_only') in ('1','true') else None
            result=await self.read('messages',kind=kind,peer=peer,
                query=request.query.get('q','')[:300],before=request.query.get('before'),
                limit=int(request.query.get('limit',60)),account=account)
        except (ValueError,sqlite3.Error):raise web.HTTPBadRequest(text='invalid search request')
        return web.json_response(result)

    async def image_api(self,request):
        try:aid=int(request.match_info['id'])
        except ValueError:raise web.HTTPNotFound()
        row=self.store.db.execute("SELECT relative_path FROM attachments WHERE id=? AND state='saved'",(aid,)).fetchone()
        if not row or not row[0]:raise web.HTTPNotFound()
        path=(self.root/row[0]).resolve();base=self.root/'data'/'images'
        if base not in path.parents or not path.is_file():raise web.HTTPNotFound()
        return web.FileResponse(path,headers={'X-Content-Type-Options':'nosniff','Cache-Control':'private, max-age=3600'})

    async def retry_images(self,request):
        self.store.db.execute("UPDATE attachments SET state='pending',attempts=0,retry_at=0 WHERE state IN ('missing','retry')")
        self.store.commit();return web.json_response({'ok':True})

    async def reconcile_api(self,request):
        self.start_backfill();return web.json_response({'ok':True})

    async def index_page(self,request):
        response=web.FileResponse(self.root/'static'/'index.html')
        response.headers['Content-Security-Policy']="default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        response.headers['X-Content-Type-Options']='nosniff'
        return response

    async def startup(self,app):
        self.http=aiohttp.ClientSession(trust_env=False)
        self.store.db.execute("UPDATE attachments SET state='pending' WHERE state='processing'");self.store.commit()
        self.tasks=[asyncio.create_task(self.raw_worker()),asyncio.create_task(self.maintenance())]
        self.tasks.extend(asyncio.create_task(self.image_worker()) for _ in range(2))

    async def cleanup(self,app):
        if self.backfill_task:self.backfill_task.cancel()
        for t in self.tasks:t.cancel()
        await asyncio.gather(*self.tasks,*([self.backfill_task] if self.backfill_task else []),return_exceptions=True)
        if self.connection:await self.connection.close()
        await self.http.close()
        self._read_pool.shutdown(wait=True)
        for s in self._read_stores:
            with contextlib.suppress(Exception):s.close()
        self.store.close()


def make_app(root,config):
    archive=Archive(root,config)
    allowed_hosts={f'127.0.0.1:{config["port"]}',f'localhost:{config["port"]}'}
    @web.middleware
    async def auth(request,handler):
        if request.host not in allowed_hosts:raise web.HTTPForbidden()
        if request.path.startswith('/onebot/') or request.path=='/health':return await handler(request)
        token=request.query.get('token')
        if token and hmac.compare_digest(token,config['ui_token']):
            response=web.HTTPFound('/')
            response.set_cookie('archive_session',config['ui_token'],httponly=True,samesite='Strict',path='/')
            return response
        cookie=request.cookies.get('archive_session','')
        bearer=request.headers.get('Authorization','').removeprefix('Bearer ')
        if not (hmac.compare_digest(cookie,config['ui_token']) or hmac.compare_digest(bearer,config['ui_token'])):raise web.HTTPUnauthorized()
        if request.method not in ('GET','HEAD'):
            origin=request.headers.get('Origin')
            if origin and origin not in {'http://'+host for host in allowed_hosts}:raise web.HTTPForbidden()
        return await handler(request)
    app=web.Application(middlewares=[auth],client_max_size=1024*1024)
    app['archive']=archive
    app.router.add_get('/health',archive.health)
    app.router.add_get('/onebot/{source}',archive.websocket)
    app.router.add_get('/',archive.index_page)
    app.router.add_get('/api/status',archive.status)
    app.router.add_get('/api/conversations',archive.conversations_api)
    app.router.add_get('/api/messages',archive.messages_api)
    app.router.add_get('/images/{id}',archive.image_api)
    app.router.add_post('/api/retry-images',archive.retry_images)
    app.router.add_post('/api/reconcile',archive.reconcile_api)
    app.router.add_static('/static/',Path(root)/'static',show_index=False)
    app.on_startup.append(archive.startup);app.on_cleanup.append(archive.cleanup)
    return app
