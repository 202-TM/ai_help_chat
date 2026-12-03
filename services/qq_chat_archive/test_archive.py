import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_ARCHIVE_DIR = str(Path(__file__).resolve().parent)
if _ARCHIVE_DIR not in sys.path:
    sys.path.insert(0, _ARCHIVE_DIR)

try:
    import aiohttp
    from aiohttp import web
except ModuleNotFoundError as exc:
    raise unittest.SkipTest(
        "aiohttp not installed in current env; install services/qq_chat_archive/requirements.txt"
    ) from exc

from PIL import Image

from group_bridge import GroupBridge, make_bridge
from media import Media
from model import normalize_event
from server import make_app
from store import Store


ACCOUNT='10001'


def event(mid='123',post='message',**extra):
    return {'post_type':post,'self_id':10001,'message_type':'private','user_id':20002,
        'sender':{'user_id':20002},'message_id':mid,'message_seq':77,'time':1700000000,
        'message':[{'type':'text','data':{'text':'测试聊天内容'}}],**extra}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.store=Store(self.root/'archive.sqlite3')
    def tearDown(self):self.store.close();self.tmp.cleanup()

    def test_replayed_event_and_history_are_one_message(self):
        m=normalize_event(event(),'snowluma',ACCOUNT,{})
        first=self.store.upsert(m)
        self.assertEqual(first,self.store.upsert(m))
        history={**m,'source':'qqdump','protocol_id':'','native_id':'9223372036854775800','raw_nt':b'original protobuf'}
        self.assertEqual(first,self.store.upsert(history))
        self.assertEqual(first,self.store.upsert(history))
        self.assertEqual(first,self.store.upsert(m))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM messages').fetchone()[0],1)
        r=self.store.db.execute('SELECT has_dump,has_live,raw_nt,native_id FROM messages').fetchone()
        self.assertEqual(tuple(r),(1,1,b'original protobuf','9223372036854775800'))

    def test_repair_preserves_both_sources_and_the_saved_image(self):
        segments=[{'type':'text','data':{'text':'测试修复重叠'}},
                  {'type':'image','data':{'file':'image.png'}}]
        live=normalize_event(event(message=segments),'snowluma',ACCOUNT,{})
        history={**live, 'source':'qqdump', 'protocol_id':'', 'seq':'99',
                 'native_id':'1234567', 'raw_nt':b'historical data'}
        old_id=self.store.upsert(history)
        live_id=self.store.upsert(live)
        self.assertNotEqual(old_id,live_id)
        self.store.db.execute("UPDATE attachments SET state='saved',sha256='sample' WHERE message_id=?",(live_id,))
        old=self.store.db.execute('SELECT * FROM messages WHERE id=?',(old_id,)).fetchone()
        new=self.store.db.execute('SELECT * FROM messages WHERE id=?',(live_id,)).fetchone()
        self.store.merge_snapshot_copy(old,new)
        # Second merge call with stale pre-read rows must be idempotent and never decrement count to 0
        self.assertFalse(self.store.merge_snapshot_copy(old,new))
        self.assertEqual(self.store.upsert(live),old_id)
        self.assertEqual(self.store.conversations()[0]['count'],1)
        self.assertEqual(len(self.store.messages(query='修复重叠')),1)
        self.assertEqual(self.store.db.execute("SELECT message_id FROM attachments WHERE state='saved'").fetchone()[0],old_id)
        self.assertEqual(self.store.db.execute('SELECT raw_nt,has_dump,has_live FROM messages').fetchone()[:],(b'historical data',1,1))

    def test_short_id_collision_does_not_erase_other_message(self):
        first=normalize_event(event(),'napcat',ACCOUNT,{})
        other=normalize_event(event(time=1700000001,message=[{'type':'text','data':{'text':'另一条消息'}}]),'napcat',ACCOUNT,{})
        self.assertNotEqual(self.store.upsert(first),self.store.upsert(other))

    def test_self_sent_message_has_correct_conversation(self):
        m=normalize_event(event(post='message_sent',user_id=10001,sender={'user_id':10001},target_id=20002),'snowluma',ACCOUNT,{})
        self.assertEqual((m['peer'],m['sender']),('20002','10001'))

    def test_recall_is_a_state_change(self):
        self.store.upsert(normalize_event(event(),'snowluma',ACCOUNT,{}))
        self.assertTrue(self.store.recall('snowluma',{'notice_type':'friend_recall','user_id':20002,'message_id':'123'},ACCOUNT))
        self.assertEqual(self.store.db.execute('SELECT revoked,text FROM messages').fetchone()['revoked'],1)

    def test_journal_survives_restart_before_normalization(self):
        self.store.journal('snowluma',event())
        self.store.close();self.store=Store(self.root/'archive.sqlite3')
        self.assertEqual(self.store.db.execute('SELECT processed FROM raw_events').fetchone()[0],0)
        self.store.journal('snowluma',event())
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM raw_events').fetchone()[0],1)

    def test_chinese_substring_search_and_time_pagination(self):
        self.store.upsert(normalize_event(event(),'snowluma',ACCOUNT,{}))
        self.store.upsert(normalize_event(event(mid='124',time=1699999900),'snowluma',ACCOUNT,{}))
        self.assertEqual(len(self.store.messages(query='聊天内容')),2)
        rows=self.store.messages(limit=1)
        cursor=f'{rows[0]["ts"]}:{rows[0]["id"]}'
        self.assertEqual(len(self.store.messages(before=cursor)),1)

    def test_rich_text_resolves_reply_mentions_and_stickers(self):
        self.store.db.execute("INSERT INTO contacts VALUES('u20002','20002','甲昵称','甲备注')")
        m1 = normalize_event(event('501', message_type='group', group_id=30003,
                                   sender={'user_id': 20002, 'card': '测试成员甲'},
                                   message=[{'type': 'text', 'data': {'text': '今天会议几点开始'}}]),
                             'snowluma', ACCOUNT, {'20002': 'u20002'})
        self.store.upsert(m1)
        m2 = normalize_event(event('502', time=1700000002, message_type='group', group_id=30003,
                                   sender={'user_id': 20003, 'card': '测试成员乙'},
                                   message=[{'type': 'reply', 'data': {'id': '501'}},
                                            {'type': 'at', 'data': {'qq': '20002'}},
                                            {'type': 'text', 'data': {'text': '下午三点准时'}},
                                            {'type': 'image', 'data': {'sub_type': 1, 'summary': '[动画表情]'}}]),
                             'snowluma', ACCOUNT, {})
        self.store.upsert(m2)
        self.store.commit()
        msgs = self.store.messages(kind='group', peer='30003', account=ACCOUNT)
        latest = msgs[0]
        self.assertIn('[回复 测试成员甲「今天会议几点开始」]', latest['rich_text'])
        self.assertIn('@测试成员甲', latest['rich_text'])
        self.assertIn('[表情包]', latest['rich_text'])
        self.assertIn('测试成员甲', latest['known_names'])
        self.assertIn('测试成员乙', latest['known_names'])
        convs = self.store.conversations(limit=5, account=ACCOUNT, with_latest=True)
        self.assertEqual(convs[0]['last_sender'], '测试成员乙')

    def test_reply_leaves_unresolved_when_only_future_id_matches(self):
        m_reply = normalize_event(
            event('600', time=1700000100, message_type='group', group_id=30003,
                  message=[{'type': 'reply', 'data': {'id': '999'}}, {'type': 'text', 'data': {'text': '早于被引用的回复'}}]),
            'snowluma', ACCOUNT, {},
        )
        self.store.upsert(m_reply)
        m_future = normalize_event(
            event('999', time=1700000500, message_type='group', group_id=30003,
                  message=[{'type': 'text', 'data': {'text': '未来的消息内容'}}]),
            'backup_src', ACCOUNT, {},
        )
        self.store.upsert(m_future)
        self.store.commit()
        rows = self.store.messages(kind='group', peer='30003', account=ACCOUNT, limit=10)
        reply_row = [r for r in rows if r['ts'] == 1700000100][0]
        self.assertNotIn('未来的消息内容', reply_row['rich_text'])
        self.assertIn('[引用]', reply_row['rich_text'])


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.cache=self.root/'cache';self.cache.mkdir()
        self.store=Store(self.root/'archive.sqlite3');self.store.close()
        self.media=Media(self.root,self.root/'archive.sqlite3',{'media_roots':[str(self.cache)]})
        self.image=self.cache/'image.png';Image.new('RGB',(40,30),(27,91,150)).save(self.image)
    def tearDown(self):self.tmp.cleanup()

    def test_original_bytes_survive_cache_deletion(self):
        original=self.image.read_bytes();md5=hashlib.md5(original).hexdigest()
        result=self.media.copy_cached({'path':str(self.image),'md5':md5})
        self.image.unlink()
        self.assertEqual((self.root/result['relative_path']).read_bytes(),original)
        self.assertEqual(result['variant'],'original')
        self.assertEqual(result['sha256'],hashlib.sha256(original).hexdigest())

    def test_preview_is_not_mislabelled_original(self):
        result=self.media.copy_cached({'path':str(self.image),'md5':'f'*32})
        self.assertEqual(result['variant'],'preview')

    def test_untrusted_local_path_is_rejected(self):
        outside=self.root/'outside.png';outside.write_bytes(self.image.read_bytes())
        self.assertIsNone(self.media.copy_cached({'path':str(outside)}))

    def test_html_response_cannot_be_saved_as_image(self):
        bad=self.cache/'bad.jpg';bad.write_text('<html>not an image</html>')
        self.assertIsNone(self.media.copy_cached({'path':str(bad)}))


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        (self.root/'static').mkdir();(self.root/'static'/'index.html').write_text('<html>Archive</html>')
        config={'account':ACCOUNT,'port':6296,'capture_mode':'all','source_token':'test-source','ui_token':'test-ui','media_roots':[str(self.root/'cache')],
            'profile_db':str(self.root/'absent.db'),'backfill_conversations':0,
            'jev_group':{'id':'30003','name':'示例群聊','token':'test-group','source_token':'test-bridge-source','port':6296}}
        self.app=make_app(self.root,config)
        self.runner=web.AppRunner(self.app);await self.runner.setup()
        site=web.TCPSite(self.runner,'127.0.0.1',0);await site.start()
        self.url='http://127.0.0.1:'+str(site._server.sockets[0].getsockname()[1])
        self.group_runner=web.AppRunner(make_bridge(self.root,config));await self.group_runner.setup()
        group_site=web.TCPSite(self.group_runner,'127.0.0.1',0);await group_site.start()
        self.group_url='http://127.0.0.1:'+str(group_site._server.sockets[0].getsockname()[1])
        self.client=aiohttp.ClientSession(headers={'Host':'127.0.0.1:6296'})
    async def asyncTearDown(self):
        await self.client.close();await self.group_runner.cleanup();await self.runner.cleanup();self.tmp.cleanup()

    async def test_archive_api_requires_authentication(self):
        async with self.client.get(self.url+'/api/messages') as r:self.assertEqual(r.status,401)
        async with self.client.get(self.url+'/api/messages',headers={'Authorization':'Bearer test-ui'}) as r:self.assertEqual(r.status,200)
        # ?token= redirect must move token to URL fragment and never set a host-wide cookie
        async with self.client.get(self.url+'/?token=test-ui', allow_redirects=False) as r:
            self.assertEqual(r.status, 302)
            self.assertEqual(r.headers.get('Location'), '/#token=test-ui')
            self.assertIsNone(r.headers.get('Set-Cookie'))

    async def test_assistant_endpoints_share_state(self):
        headers={'Authorization':'Bearer test-ui','Content-Type':'application/json'}
        async with self.client.get(self.url+'/api/assistant/status', headers=headers) as r:
            self.assertEqual(r.status, 200)
            data = await r.json()
            self.assertFalse(data['has_key'])
            self.assertTrue(data['personas'])
        async with self.client.post(self.url+'/api/assistant/key',
                json={'key':'sk-test-123456789'}, headers=headers) as r:
            self.assertEqual(r.status, 200)
            self.assertTrue((await r.json())['has_key'])
        async with self.client.post(self.url+'/api/assistant/scope',
                json={'kind':'private','peer':'20002','persona':'warm'}, headers=headers) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual((await r.json())['scope']['persona'], 'warm')
        async with self.client.post(self.url+'/api/assistant/generate', headers=headers) as r:
            self.assertEqual(r.status, 400)

    async def test_static_assets_are_public(self):
        async with self.client.get(self.url+'/static/index.html') as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(await r.text(), '<html>Archive</html>')
        async with self.client.get(self.url+'/static/missing.js') as r:
            self.assertEqual(r.status, 404)

    async def test_configured_and_lan_hosts_are_opt_in(self):
        baseline={'account':ACCOUNT,'port':6296,'capture_mode':'all','source_token':'test-source',
            'ui_token':'test-ui','media_roots':[str(self.root/'cache')],
            'profile_db':str(self.root/'absent.db'),'backfill_conversations':0,
            'jev_group':{'id':'30003','name':'示例群聊','token':'test-group',
                'source_token':'test-bridge-source','port':6296}}

        async def request_hosts(config, cases):
            app=make_app(self.root, config)
            runner=web.AppRunner(app)
            await runner.setup()
            site=web.TCPSite(runner,'127.0.0.1',0)
            await site.start()
            port=site._server.sockets[0].getsockname()[1]
            try:
                async with aiohttp.ClientSession() as client:
                    statuses=[]
                    for host, path in cases:
                        async with client.get(f'http://127.0.0.1:{port}{path}',
                            headers={'Host':host,'Authorization':'Bearer test-ui'}) as response:
                            statuses.append(response.status)
                    return statuses
            finally:
                await runner.cleanup()

        # 显式允许列表：可带 scheme / 不带端口，统一归一为 host:port。
        statuses=await request_hosts(dict(baseline, allowed_hosts=['http://192.168.1.50:6296']), [
            ('192.168.1.50:6296', '/'),
            ('192.168.1.50:6296', '/api/status'),
            ('evil.example:6296', '/'),
            ('evil.example:6296', '/static/index.html'),
        ])
        self.assertEqual(statuses, [200, 200, 403, 403])

        statuses=await request_hosts(dict(baseline, allowed_hosts=['192.168.1.50']), [
            ('192.168.1.50:6296', '/'),
        ])
        self.assertEqual(statuses, [200])

        # lan_access 只放行本机实际局域网地址，仍需 token 访问 API。
        with patch('server._local_ipv4', return_value={'10.0.0.5'}):
            statuses=await request_hosts(dict(baseline, lan_access=True), [
                ('10.0.0.5:6296', '/'),
                ('10.0.0.6:6296', '/'),
            ])
        self.assertEqual(statuses, [200, 403])

    async def test_invalid_or_placeholder_config_is_rejected(self):
        from server import validate_archive_config
        from group_bridge import validate_bridge_config
        with self.assertRaises(ValueError):
            validate_archive_config({'account': ACCOUNT, 'port': 6296, 'source_token': '', 'ui_token': 'test-ui'})
        with self.assertRaises(ValueError):
            validate_archive_config({'account': ACCOUNT, 'port': 6296, 'source_token': 'CHANGE_ME_RANDOM_SOURCE_TOKEN', 'ui_token': 'test-ui'})
        with self.assertRaises(ValueError):
            validate_archive_config({'account': ACCOUNT, 'port': 6296, 'source_token': 'same-tok', 'ui_token': 'same-tok'})
        with self.assertRaises(ValueError):
            validate_bridge_config({'account': ACCOUNT, 'ui_token': 'same-tok', 'jev_group': {'id': '30003', 'port': 6297, 'token': 'same-tok', 'source_token': 'other-tok'}})

    async def test_real_websocket_frame_is_journaled_and_normalized(self):
        async with self.client.ws_connect(self.url+'/onebot/snowluma',headers={'Authorization':'Bearer test-source','X-Self-ID':ACCOUNT}) as ws:
            await ws.send_json(event())
            for _ in range(30):
                if self.app['archive'].store.db.execute('SELECT count(*) FROM messages').fetchone()[0]:break
                await asyncio.sleep(.05)
            self.assertEqual(self.app['archive'].store.db.execute('SELECT count(*) FROM messages').fetchone()[0],1)
            self.assertEqual(self.app['archive'].store.db.execute('SELECT processed FROM raw_events').fetchone()[0],1)

    async def test_collector_cannot_call_send_actions(self):
        with self.assertRaises(ValueError):await self.app['archive'].rpc('send_private_msg',{'user_id':20002})

    async def test_jev_group_send_is_explicit_and_limited_to_configured_group(self):
        endpoint = self.group_url + '/api/jev-group'
        headers = {'Authorization':'Bearer test-group'}
        payload = {'group_id':'30003','text':'hello [CQ:at,qq=all]'}
        async with self.client.post(endpoint+'/send', json=payload,
                                    headers={'Authorization':'Bearer test-ui'}) as response:
            self.assertEqual(response.status,401)
        async with self.client.post(endpoint+'/send', json=payload, headers={**headers,'Origin':self.url}) as response:
            self.assertEqual(response.status,403)
        async with self.client.post(endpoint+'/send', json={**payload,'group_id':'30004'}, headers=headers) as response:
            self.assertEqual(response.status,400)
        async with self.client.post(endpoint+'/send', json=payload, headers=headers) as response:
            self.assertEqual(response.status,503)

        source_headers = {'Authorization':'Bearer test-bridge-source','X-Self-ID':ACCOUNT}
        async with self.client.ws_connect(self.group_url+'/source', headers=source_headers) as socket:
            async def answer_send():
                command = await socket.receive_json(timeout=1)
                self.assertEqual(command['action'],'send_group_msg')
                self.assertEqual(command['params'],{'group_id':30003,'message':[
                    {'type':'text','data':{'text':payload['text']}}]})
                await socket.send_json({'echo':command['echo'],'status':'ok','retcode':0,'data':{'message_id':-123}})

            answer = asyncio.create_task(answer_send())
            try:
                async with self.client.post(endpoint+'/send', json=payload, headers=headers, timeout=2) as response:
                    self.assertEqual(response.status,200)
                    self.assertEqual(await response.json(),{'message_id':'-123'})
            finally:
                await answer

    async def test_jev_group_context_only_contains_target_messages(self):
        archive = self.app['archive']
        for packet in [event('1',message_type='group',group_id=30003),
                       event('2',message_type='group',group_id=30004),
                       event('3',post='message_sent',message_type='group',group_id=30003,sender={'user_id':int(ACCOUNT)})]:
            archive.store.upsert(normalize_event(packet,'snowluma',ACCOUNT,{}))
        archive.store.commit()
        headers = {'Authorization':'Bearer test-group'}
        async with self.client.get(self.group_url+'/api/jev-group', headers=headers) as response:
            self.assertEqual(response.status,200)
            data = await response.json()
        self.assertEqual(data['id'],'30003')
        self.assertEqual([message['mine'] for message in data['messages']],[False,True])
        async with self.client.get(self.url+'/api/messages', headers=headers) as response:
            self.assertEqual(response.status,401)

    async def test_jev_group_image_is_served_only_for_visible_target_messages(self):
        archive = self.app['archive']
        path = self.root/'data'/'images'/'fixture.png'
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (2, 3), 'green').save(path)
        attachment_ids = []
        for group_id in (30003, 30004):
            packet = event(str(group_id), message_type='group', group_id=group_id,
                           message=[{'type':'image','data':{}}])
            message_id = archive.store.upsert(normalize_event(packet, 'snowluma', ACCOUNT, {}))
            archive.store.db.execute("UPDATE attachments SET state='saved',relative_path=? WHERE message_id=?",
                                     ('data/images/fixture.png', message_id))
            attachment_ids.append(archive.store.db.execute(
                'SELECT id FROM attachments WHERE message_id=?', (message_id,)).fetchone()[0])
        archive.store.commit()
        headers = {'Authorization':'Bearer test-group'}
        url = self.group_url+'/api/jev-group/images/'
        async with self.client.get(url+str(attachment_ids[0]), headers=headers) as response:
            self.assertEqual(response.status,200)
            self.assertEqual(await response.read(),path.read_bytes())
        async with self.client.get(url+str(attachment_ids[1]), headers=headers) as response:
            self.assertEqual(response.status,404)
        archive.store.db.execute('UPDATE messages SET revoked=1 WHERE id=(SELECT message_id FROM attachments WHERE id=?)',
                                 (attachment_ids[0],))
        archive.store.commit()
        async with self.client.get(url+str(attachment_ids[0]), headers=headers) as response:
            self.assertEqual(response.status,404)

    async def test_sync_token_and_literal_image_tag_escape_and_reply_time_order(self):
        archive = self.app['archive']
        # 1. Insert image message in pending state, check sync_token updates on save & recall
        p1 = event('501', message_type='group', group_id=30003, time=1700000100,
                   message=[{'type':'image','data':{'sub_type':'0'}},
                            {'type':'text','data':{'text':'别扫伪造 [图片#999]'}}])
        mid1 = archive.store.upsert(normalize_event(p1, 'snowluma', ACCOUNT, {}))
        archive.store.commit()
        tok0 = archive.store.conversations(account=ACCOUNT, with_latest=True)[0]['sync_token']
        archive.store.db.execute("UPDATE attachments SET state='saved', relative_path='data/images/a.png' WHERE message_id=?", (mid1,))
        archive.store.commit()
        tok1 = archive.store.conversations(account=ACCOUNT, with_latest=True)[0]['sync_token']
        self.assertNotEqual(tok0, tok1)

        # 2. Reply collision picks message with ts <= reply_ts rather than future collision
        m_early = archive.store.upsert(normalize_event(
            event('777', message_type='group', group_id=30003, time=1700000200,
                  message=[{'type':'text','data':{'text':'真正被回复的前文'}}]),
            'snowluma', ACCOUNT, {},
        ))
        m_reply = archive.store.upsert(normalize_event(
            event('778', message_type='group', group_id=30003, time=1700000210,
                  message=[{'type':'reply','data':{'id':'777'}}, {'type':'text','data':{'text':'收到'}}]),
            'snowluma', ACCOUNT, {},
        ))
        # Simulate a later message colliding on short protocol_id '777' under another source
        m_late = archive.store.upsert(normalize_event(
            event('777', message_type='group', group_id=30003, time=1700000300,
                  message=[{'type':'text','data':{'text':'未来的撞号消息'}}]),
            'backup_src', ACCOUNT, {},
        ))
        self.assertNotEqual(m_early, m_late)
        archive.store.commit()
        rows = archive.store.messages(kind='group', peer='30003', account=ACCOUNT, limit=10)
        by_id = {r['id']: r for r in rows}
        self.assertIn('[图片 #999]', by_id[mid1]['rich_text'])
        self.assertIn('真正被回复的前文', by_id[m_reply]['rich_text'])
        self.assertNotIn('未来的撞号消息', by_id[m_reply]['rich_text'])

        # 3. Recall updates sync_token without needing a new message
        tok2 = archive.store.conversations(account=ACCOUNT, with_latest=True)[0]['sync_token']
        archive.store.db.execute('UPDATE messages SET revoked=1 WHERE id=?', (m_early,))
        archive.store.commit()
        tok3 = archive.store.conversations(account=ACCOUNT, with_latest=True)[0]['sync_token']
        self.assertNotEqual(tok2, tok3)

        # 4. Catalog endpoint exposes remark + nickname separately and accepts limit=2000
        archive.store.db.execute(
            "INSERT OR REPLACE INTO contacts(uid,uin,nickname,remark) VALUES('u_friend_88','880011','示例昵称','示例备注')"
        )
        archive.store.db.execute(
            "INSERT OR REPLACE INTO conversations(account,kind,peer,peer_uin,title,count,last_ts) VALUES(?,'private','u_friend_88','880011','',3,1700000999)",
            (ACCOUNT,),
        )
        archive.store.commit()
        headers = {'Authorization': 'Bearer test-ui'}
        async with self.client.get(self.url + '/api/conversations?limit=2000&account_only=1', headers=headers) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
        matched = [c for c in body if c['peer'] == 'u_friend_88']
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]['display_name'], '示例备注')
        self.assertEqual(matched[0]['remark'], '示例备注')
        self.assertEqual(matched[0]['nickname'], '示例昵称')


class ScopeTests(unittest.TestCase):
    def test_date_bounds_include_the_whole_end_day(self):
        from datetime import datetime, timedelta, timezone
        from scope import date_bounds
        start, end = date_bounds('2026-01-01', '2026-01-02')
        cn = timezone(timedelta(hours=8))
        self.assertEqual(start, int(datetime(2026, 1, 1, tzinfo=cn).timestamp()))
        self.assertEqual(end, int(datetime(2026, 1, 3, tzinfo=cn).timestamp()))

    def test_date_bounds_reject_reversed_range(self):
        from scope import date_bounds
        with self.assertRaises(ValueError):
            date_bounds('2026-01-02', '2026-01-01')

    def test_event_scope_rejects_other_people_and_dates(self):
        from scope import event_in_scope
        scope = {'account': ACCOUNT, 'kind': 'private', 'peer': '20002',
                 'peer_uin': '20002', 'start_ts': 1700000000, 'end_ts': 1700086400}
        self.assertTrue(event_in_scope(event(), scope, ACCOUNT))
        self.assertFalse(event_in_scope(event(time=1699999999), scope, ACCOUNT))
        self.assertFalse(event_in_scope(event(time=1700086400), scope, ACCOUNT))
        self.assertFalse(event_in_scope(event(user_id=20003, sender={'user_id': 20003}), scope, ACCOUNT))
        self.assertFalse(event_in_scope(event(message_type='group', group_id=30003), scope, ACCOUNT))
        self.assertFalse(event_in_scope(event(), None, ACCOUNT))
        recall = {'post_type': 'notice', 'notice_type': 'friend_recall',
                  'self_id': 10001, 'user_id': 20002, 'time': 1700200000,
                  'message_id': '1'}
        self.assertFalse(event_in_scope(recall, scope, ACCOUNT))
        self.assertTrue(event_in_scope({**recall, 'time': 1700000000}, scope, ACCOUNT))


class SelectedServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'static').mkdir()
        (self.root / 'static' / 'index.html').write_text('<html>Archive</html>')
        config = {'account': ACCOUNT, 'port': 6296, 'capture_mode': 'selected',
                  'source_token': 'test-source', 'ui_token': 'test-ui',
                  'media_roots': [str(self.root / 'cache')],
                  'profile_db': str(self.root / 'absent.db'), 'backfill_conversations': 20}
        self.app = make_app(self.root, config)
        self.archive = self.app['archive']
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        self.url = 'http://127.0.0.1:' + str(site._server.sockets[0].getsockname()[1])
        self.client = aiohttp.ClientSession(headers={'Host': '127.0.0.1:6296'})
        self.headers = {'Authorization': 'Bearer test-ui'}

    async def asyncTearDown(self):
        await self.client.close()
        await self.runner.cleanup()
        self.tmp.cleanup()

    async def select(self, kind='private', peer='20002', date_from='2023-11-15',
                     date_to='2023-11-15', **extra):
        payload = {'kind': kind, 'peer': peer, 'peer_uin': extra.pop('peer_uin', peer),
                   'date_from': date_from, 'date_to': date_to, **extra}
        async with self.client.post(self.url + '/api/selection', json=payload,
                                    headers=self.headers) as response:
            return response.status

    async def test_messages_require_an_explicit_selection(self):
        async with self.client.get(self.url + '/api/messages?kind=private&peer=20002',
                                   headers=self.headers) as response:
            self.assertEqual(response.status, 403)
        self.assertEqual(await self.select(), 200)
        async with self.client.get(self.url + '/api/messages?kind=private&peer=20002',
                                   headers=self.headers) as response:
            self.assertEqual(response.status, 200)

    async def test_same_revision_retry_is_idempotent(self):
        payload = {
            'client_id': 'retry-client', 'revision': 7,
            'kind': 'private', 'peer': '20002', 'peer_uin': '20002',
            'date_from': '2023-11-15', 'date_to': '2023-11-15',
        }
        for expected in (200, 200):
            async with self.client.post(self.url + '/api/selection', json=payload,
                                        headers=self.headers) as response:
                self.assertEqual(response.status, expected)
        async with self.client.post(self.url + '/api/selection',
                                    json={**payload, 'revision': 6},
                                    headers=self.headers) as response:
            self.assertEqual(response.status, 409)

    async def test_messages_are_limited_to_selected_peer_and_dates(self):
        for timestamp, peer, text in (
            (1700000000, 20002, 'in range'),
            (1700200000, 20002, 'after range'),
            (1700000000, 20003, 'other peer'),
        ):
            packet = event(str(timestamp) + str(peer), time=timestamp, user_id=peer,
                           sender={'user_id': peer},
                           message=[{'type': 'text', 'data': {'text': text}}])
            self.archive.store.upsert(normalize_event(packet, 'snowluma', ACCOUNT, {}))
        group = event('g1', message_type='group', group_id=30003,
                      message=[{'type': 'text', 'data': {'text': 'other group'}}])
        self.archive.store.upsert(normalize_event(group, 'snowluma', ACCOUNT, {}))
        self.archive.store.commit()

        self.assertEqual(await self.select(), 200)
        async with self.client.get(self.url + '/api/messages?kind=private&peer=20002',
                                   headers=self.headers) as response:
            self.assertEqual(response.status, 200)
            rows = await response.json()
        self.assertEqual([row['text'] for row in rows], ['in range'])

        async with self.client.get(self.url + '/api/messages?kind=private&peer=20003',
                                   headers=self.headers) as response:
            self.assertEqual(response.status, 403)
        async with self.client.get(self.url + '/api/messages?kind=group&peer=30003',
                                   headers=self.headers) as response:
            self.assertEqual(response.status, 403)

    async def test_live_events_outside_selection_are_dropped(self):
        self.assertEqual(await self.select(), 200)
        ws_url = self.url + '/onebot/snowluma'
        headers = {'Authorization': 'Bearer test-source', 'X-Self-ID': ACCOUNT}
        async with self.client.ws_connect(ws_url, headers=headers) as socket:
            await socket.send_json(event('a', time=1700000000, user_id=20003,
                                         sender={'user_id': 20003},
                                         message=[{'type': 'text', 'data': {'text': 'other'}}]))
            await socket.send_json(event('b', time=1700200000,
                                         message=[{'type': 'text', 'data': {'text': 'late'}}]))
            await socket.send_json(event('c', time=1700000000,
                                         message=[{'type': 'text', 'data': {'text': 'kept'}}]))
            for _ in range(60):
                count = self.archive.store.db.execute(
                    'SELECT count(*) FROM messages').fetchone()[0]
                if count:
                    break
                await asyncio.sleep(.05)
        rows = self.archive.store.messages()
        self.assertEqual([row['text'] for row in rows], ['kept'])
        payloads = [row[0] for row in self.archive.store.db.execute(
            'SELECT payload FROM raw_events').fetchall()]
        self.assertEqual(len(payloads), 1)
        self.assertNotIn('other', payloads[0])
        self.assertNotIn('late', payloads[0])

    async def test_images_are_limited_to_selected_peer_and_dates(self):
        fixture = self.root / 'data' / 'images' / 'fixture.png'
        fixture.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (2, 3), 'green').save(fixture)
        attachment_ids = []
        for timestamp, peer in ((1700000000, 20002), (1700200000, 20002),
                                (1700000000, 20003)):
            packet = event(str(timestamp) + str(peer), time=timestamp, user_id=peer,
                           sender={'user_id': peer},
                           message=[{'type': 'image', 'data': {}}])
            message_id = self.archive.store.upsert(
                normalize_event(packet, 'snowluma', ACCOUNT, {}))
            self.archive.store.db.execute(
                "UPDATE attachments SET state='saved',relative_path=? WHERE message_id=?",
                ('data/images/fixture.png', message_id))
            attachment_ids.append(self.archive.store.db.execute(
                'SELECT id FROM attachments WHERE message_id=?',
                (message_id,)).fetchone()[0])
        self.archive.store.commit()

        self.assertEqual(await self.select(), 200)
        for attachment_id, expected in zip(attachment_ids, (200, 404, 404)):
            async with self.client.get(self.url + '/images/' + str(attachment_id),
                                       headers=self.headers) as response:
                self.assertEqual(response.status, expected)
    async def test_retry_images_is_limited_to_selection(self):
        attachment_ids = []
        for timestamp, peer in ((1700000000, 20002), (1700200000, 20002),
                                (1700000000, 20003)):
            packet = event(str(timestamp) + str(peer), time=timestamp, user_id=peer,
                           sender={'user_id': peer},
                           message=[{'type': 'image', 'data': {}}])
            message_id = self.archive.store.upsert(
                normalize_event(packet, 'snowluma', ACCOUNT, {}))
            self.archive.store.db.execute(
                "UPDATE attachments SET state='missing' WHERE message_id=?", (message_id,))
            attachment_ids.append(self.archive.store.db.execute(
                'SELECT id FROM attachments WHERE message_id=?',
                (message_id,)).fetchone()[0])
        self.archive.store.commit()

        async with self.client.post(self.url + '/api/retry-images',
                                    headers=self.headers) as response:
            self.assertEqual(response.status, 403)
        self.assertEqual(await self.select(), 200)
        async with self.client.post(self.url + '/api/retry-images',
                                    headers=self.headers) as response:
            self.assertEqual(response.status, 200)
        states = [self.archive.store.db.execute(
            'SELECT state FROM attachments WHERE id=?', (aid,)).fetchone()[0]
            for aid in attachment_ids]
        self.assertEqual(states, ['pending', 'missing', 'missing'])

    async def test_image_worker_never_fetches_outside_selection(self):
        cache = self.root / 'cache'
        cache.mkdir()
        fixture = cache / 'fixture.png'
        Image.new('RGB', (2, 3), 'green').save(fixture)
        attachment_ids = []
        for timestamp, peer in ((1700000000, 20002), (1700200000, 20002),
                                (1700000000, 20003)):
            packet = event(str(timestamp) + str(peer), time=timestamp, user_id=peer,
                           sender={'user_id': peer},
                           message=[{'type': 'image', 'data': {'file': str(fixture)}}])
            message_id = self.archive.store.upsert(
                normalize_event(packet, 'snowluma', ACCOUNT, {}))
            attachment_ids.append(self.archive.store.db.execute(
                'SELECT id FROM attachments WHERE message_id=?',
                (message_id,)).fetchone()[0])
        self.archive.store.commit()
        self.assertEqual(await self.select(), 200)

        worker = asyncio.create_task(self.archive.image_worker())
        try:
            for _ in range(100):
                state = self.archive.store.db.execute(
                    'SELECT state FROM attachments WHERE id=?',
                    (attachment_ids[0],)).fetchone()[0]
                if state == 'saved':
                    break
                await asyncio.sleep(.02)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        states = [self.archive.store.db.execute(
            'SELECT state FROM attachments WHERE id=?', (aid,)).fetchone()[0]
            for aid in attachment_ids]
        self.assertEqual(states, ['saved', 'pending', 'pending'])

    async def test_stale_selection_revision_is_rejected(self):
        self.assertEqual(await self.select(revision=2, client_id='client'), 200)
        # The response can be lost after the service applied the same revision.
        # Retrying it must be idempotent, not permanently rejected.
        self.assertEqual(await self.select(revision=2, client_id='client'), 200)
        self.assertEqual(await self.select(revision=1, client_id='client'), 409)
        self.assertEqual(await self.select(revision=3, client_id='client'), 200)
        async with self.client.post(self.url + '/api/selection',
                                    json={'clear': True, 'revision': 4,
                                          'client_id': 'client'},
                                    headers=self.headers) as response:
            self.assertEqual(response.status, 200)

    async def test_sync_peer_cannot_capture_an_unselected_conversation(self):
        self.assertEqual(await self.select(), 200)
        async with self.client.post(self.url + '/api/sync-peer',
                                    json={'kind': 'private', 'peer': '20003'},
                                    headers=self.headers) as response:
            self.assertEqual(response.status, 200)
            body = await response.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['reason'], 'conversation_not_selected')

    async def test_scoped_import_is_not_started_without_a_snapshot(self):
        self.assertEqual(await self.select(), 200)
        async with self.client.post(self.url + '/api/import-selection',
                                    headers=self.headers) as response:
            self.assertEqual(response.status, 200)
            body = await response.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['reason'], 'snapshot_not_configured')

    async def test_scoped_import_uses_the_selected_peer_and_dates(self):
        from unittest.mock import patch
        from scope import date_bounds
        profile = self.root / 'profile.db'
        message = self.root / 'message.db'
        profile.write_bytes(b'snapshot')
        message.write_bytes(b'snapshot')
        self.archive.config['profile_db'] = str(profile)
        self.archive.config['message_db'] = str(message)
        calls = []

        def fake_import(root, config, table, limit, peer, after_ts, end_ts):
            calls.append((table, limit, peer, after_ts, end_ts))
            return {'state': 'complete', 'processed_this_run': 0}

        with patch('importer.import_snapshot', fake_import):
            self.assertEqual(await self.select(), 200)
            async with self.client.post(self.url + '/api/import-selection',
                                        headers=self.headers) as response:
                self.assertEqual(response.status, 200)
                body = await response.json()
            self.assertEqual(body, {'ok': True, 'state': 'started'})
            for _ in range(100):
                if self.archive.store.get_state('last_scoped_import'):
                    break
                await asyncio.sleep(.02)
        self.assertEqual(calls, [('private', None, '20002',
                                  *date_bounds('2023-11-15', '2023-11-15'))])
        state = self.archive.store.get_state('last_scoped_import')
        self.assertTrue(state['ok'])
        self.assertEqual(state['key'], ['private', '20002',
                                        *date_bounds('2023-11-15', '2023-11-15')])
        async with self.client.get(self.url + '/api/import-status',
                                   headers=self.headers) as response:
            self.assertEqual(response.status, 200)
            status = await response.json()
        self.assertFalse(status['importing'])
        self.assertTrue(status['last']['ok'])

    async def test_selected_mode_never_runs_a_full_backfill(self):
        await self.archive.backfill()
        self.assertIsNone(self.archive.store.get_state('reconcile'))


class GroupBridgeSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'data').mkdir()
        store = Store(self.root / 'data' / 'archive.sqlite3')
        self.attachment_ids = []
        for timestamp in (1700000000, 1700200000):
            packet = event(str(timestamp), message_type='group', group_id=30003,
                           time=timestamp, message=[{'type': 'image', 'data': {}}])
            message_id = store.upsert(normalize_event(packet, 'snowluma', ACCOUNT, {}))
            store.db.execute(
                "UPDATE attachments SET state='saved',relative_path=? WHERE message_id=?",
                ('data/images/fixture.png', message_id))
            self.attachment_ids.append(store.db.execute(
                'SELECT id FROM attachments WHERE message_id=?', (message_id,)).fetchone()[0])
        store.set_state('selected_scope', {
            'account': ACCOUNT, 'kind': 'group', 'peer': '30003', 'peer_uin': '30003',
            'start_ts': 1700000000, 'end_ts': 1700086400,
        })
        store.commit()
        store.close()
        self.bridge = GroupBridge(self.root, {
            'account': ACCOUNT, 'capture_mode': 'selected', 'ui_token': 'test-ui',
            'jev_group': {'id': '30003', 'name': '示例群聊', 'port': 6297,
                          'token': 'test-group', 'source_token': 'test-bridge-source'},
        })

    def tearDown(self):
        for store in self.bridge._read_stores:
            store.close()
        self.tmp.cleanup()

    def test_group_bridge_image_respects_selected_date_range(self):
        self.assertIsNotNone(self.bridge.image_path(self.attachment_ids[0]))
        self.assertIsNone(self.bridge.image_path(self.attachment_ids[1]))


if __name__=='__main__':unittest.main()

