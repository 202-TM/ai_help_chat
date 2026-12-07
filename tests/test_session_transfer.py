import copy
import json
import os
import time
import urllib.error
import urllib.request

import pytest

from app.lan_exchange import Exchange, decode, encode
from app.session_store import SessionStore
from core.session_transfer import normalize_packet


def packet():
    return dict(schema='ai-help-chat/session-v1', session=dict(name='Synthetic friend', platform='qq', profile='qq:1:private:2',
        date_from='2026-01-01', date_to='2026-01-02', context=12, persona='warm', relation='colleague', style='short', auto=True),
        messages=[dict(id='1', ts=1767272400, mine=False, sender='Synthetic', text='hello')])


def test_packet_drops_credentials_and_invalidates_ambiguous_rows():
    raw=packet();raw['api_key']='secret';raw['session']['api_key']='secret';raw['messages'][0]['token']='secret'
    assert 'secret' not in json.dumps(normalize_packet(raw))
    raw['messages'][0]['mine']='false'
    with pytest.raises(ValueError): normalize_packet(raw)
    raw=packet();raw['session']['date_from']='2027-01-01'
    with pytest.raises(ValueError): normalize_packet(raw)
    raw=packet();raw['messages']*=501
    with pytest.raises(ValueError): normalize_packet(raw)


def test_durable_context_is_bounded_isolated_and_restores_live_interval(tmp_path):
    path=tmp_path/'contexts.sqlite3';store=SessionStore(path)
    rows=[dict(id=str(i),ts=i+1,mine=False,sender='test',text='body') for i in range(520)]
    store.append('first',rows);store.append('second',[dict(rows[0],text='other')]);store.remember_scope('first',(25,30),500)
    restarted=SessionStore(path)
    assert len(restarted.messages('first'))==500
    assert restarted.messages('second')[0]['text']=='other'
    assert restarted.live_start('first',(25,30))==500
    assert restarted.scope('first')==(25,30,500)
    assert restarted.live_start('first',(26,30)) is None
    restored=restarted.messages('first',history=(25,30),live_from=500)
    assert all(25<=r['ts']<30 or r['ts']>=500 for r in restored)
    assert len(restored)==26
    store.append('first',[dict(rows[-1],text='duplicate')])
    assert len(store.messages('first'))==500


def test_real_encrypted_http_exchange_rejects_tamper_replay_and_expiry():
    exchange=Exchange(packet(),host='127.0.0.1')
    url=f'http://127.0.0.1:{exchange.server.server_port}/exchange'
    def post(body):
        with urllib.request.urlopen(urllib.request.Request(url,body,{'Content-Type':'application/json'}),timeout=3) as result:
            value=decode(exchange.key,result.read(),'response')[0]
            assert value.pop('request_nonce')==json.loads(body)['nonce']
            return value
    try:
        request=encode(exchange.key,dict(action='pull'),'request')
        assert post(request)['packet']==normalize_packet(packet())
        assert exchange.connected
        with pytest.raises(urllib.error.HTTPError) as error: post(request)
        assert error.value.code==403
        with pytest.raises(urllib.error.HTTPError): post(encode(b'x'*32,dict(action='pull'),'request'))
        response=post(encode(exchange.key,dict(action='push',packet=packet()),'request'))
        assert response==dict(ok=True,pending=True)
        assert exchange.pending==normalize_packet(packet())  # Not applied to any database.
        assert not post(encode(exchange.key,dict(action='push',packet=packet()),'request'))['ok']
        exchange.expires=time.monotonic()-1
        with pytest.raises(urllib.error.HTTPError): post(encode(exchange.key,dict(action='pull'),'request'))
    finally: exchange.close()


def test_history_action_uses_provider_catalog_and_reports_missing_names():
    def provider(name, platform):
        assert platform == 'qq'
        if name != 'Synthetic friend':
            raise ValueError('电脑端没有找到这个联系人的历史')
        return packet()
    exchange=Exchange(packet(),host='127.0.0.1',provider=provider,
        catalog=lambda:[dict(name='Synthetic friend',platform='qq',kind='private')],
        pair_ttl=60,session_ttl=600)
    url=f'http://127.0.0.1:{exchange.server.server_port}/exchange'
    def post(body):
        with urllib.request.urlopen(urllib.request.Request(url,body,{'Content-Type':'application/json'}),timeout=3) as result:
            value=decode(exchange.key,result.read(),'response')[0]
            assert value.pop('request_nonce')==json.loads(body)['nonce']
            return value
    try:
        history=post(encode(exchange.key,dict(action='history',name='Synthetic friend',platform='qq'),'request'))
        assert history['ok'] and history['packet']==normalize_packet(packet())
        listing=post(encode(exchange.key,dict(action='list'),'request'))
        assert listing==dict(ok=True,sessions=[dict(name='Synthetic friend',platform='qq',kind='private')])
        missing=post(encode(exchange.key,dict(action='history',name='Missing',platform='qq'),'request'))
        assert not missing['ok'] and '没有找到' in missing['error']
    finally: exchange.close()


def test_qt_import_requires_same_target_pauses_generation_and_keeps_scope(tmp_path,monkeypatch):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtWidgets import QApplication
    from app import settings
    from app.qq_group import QQGroupPane
    application=QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings,'_CONFIG',str(tmp_path/'config.json'))
    pane=QQGroupPane(archive_config=tmp_path/'archive.json',moect_root=tmp_path/'missing')
    title=pane._assign_title(dict(kind='private',peer='2',account='1',display_name='Synthetic friend'),'qq')
    pane._meta_by_title[title]=dict(kind='private',peer='2',account='1',display_name='Synthetic friend',platform='qq')
    pane.set_active_chat(title);target=pane.profile_key_for(title)
    events=[];pane.conversation_synced.connect(lambda t,r,i:events.append((t,r,i)))
    raw=packet();raw['session']['context_from']=1767400000
    raw['session']['relation']='r'*400;raw['session']['style']='s'*200
    raw['messages'].append(dict(id='2',ts=1767500000,mine=False,text='live beyond historical end'))
    try:
        with pytest.raises(ValueError):pane.apply_transfer(raw,'different-target')
        assert pane._session_store.messages(target)==[]
        pane.apply_transfer(raw,target)
        assert not pane.listenCheck.isChecked()
        assert not settings.session_auto(target)
        assert settings.session_context(target)==12
        assert settings.profile_of(title,profile_key=target)['persona']=='warm'
        assert len(pane.transcript_for(title))==2
        assert all(not event[2] for event in events)
        pane.apply_transfer(raw,target)
        assert len(pane._session_store.messages(target))==2
        pane.apply_transfer(pane.transfer_packet(),target)
        assert len(pane._session_store.messages(target))==2  # Round-trip also stays idempotent.
        exported=pane.transfer_packet()
        assert exported['session']['context_from']==1767400000
        assert exported['session']['relation']=='r'*400
        assert exported['session']['style']=='s'*200
        assert len(exported['messages'])==2
        other=copy.deepcopy(raw);other['session']['platform']='wechat'
        with pytest.raises(ValueError):pane.apply_transfer(other,target)
        assert len(pane._session_store.messages(target))==2
        assert pane.history_catalog()[0]['name']=='Synthetic friend'
        assert len(pane.history_packet('Synthetic friend(2\u6761\u65b0\u6d88\u606f)','qq')['messages'])==2
        with pytest.raises(ValueError): pane.history_packet('Missing friend','qq')
    finally: pane.shutdown();pane.deleteLater();application.processEvents()


def test_cipher_vector_matches_android():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    assert AESGCM(bytes(32)).encrypt(bytes(12), b'{"action":"pull"}', b'request').hex()=='b585215e390904002574e7a3cf9ff13a0fa814dd6efea1c74a02b464bb748c893d'
