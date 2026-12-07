import os
from types import SimpleNamespace

import pytest

from core.live_context import merge_messages, message_identity, has_new_incoming


def test_shared_ids_do_not_sort_equal_second_messages_by_their_hash():
    question=dict(id='shared:z',ts=100,mine=False,text='question')
    reply=dict(id='shared:a',ts=100,mine=True,text='reply')
    assert merge_messages([[question,reply]])==[question,reply]


def test_native_and_shared_round_trip_deduplicate_without_losing_native_metadata():
    profile='qq:account:private:friend'
    native=dict(id=1,ts=100,mine=False,text='question',images=['native attachment'])
    shared=dict(native,id=message_identity(native,profile),images=[])
    rows=merge_messages([[native],[shared]],profile=profile)
    assert rows==[native]
    assert merge_messages([[shared],[native]],profile=profile)==[native]
    assert not has_new_incoming([shared],[native],99,profile=profile)
    different=dict(native,id=2)
    assert has_new_incoming([shared],[native,different],99,profile=profile)
    assert len(merge_messages([[native],[shared]],profile='qq:other:private:friend'))==2


@pytest.mark.parametrize('configured',[False,True])
def test_startup_never_captures_a_window_before_explicit_user_action(monkeypatch,configured):
    import main
    calls=[]
    event=SimpleNamespace(clear=lambda:calls.append('clear'),set=lambda:pytest.fail('Unselected capture enabled'))
    monkeypatch.setattr(main,'capture_on',event,raising=False)
    monkeypatch.setattr(main,'ov',SimpleNamespace(qqGroup=SimpleNamespace(configured=configured),set_capture=lambda *args:calls.append(args)),raising=False)
    monkeypatch.setattr(main,'spawn_worker',lambda:pytest.fail('Unselected content reader spawned'))
    main.initialize_capture()
    assert calls[0]=='clear'
    assert calls[1][0] is False


@pytest.mark.parametrize('api',['openai','anthropic'])
def test_sdk_error_redacts_the_explicit_key_even_when_not_in_environment(monkeypatch,api):
    from core import llm
    from core.errors import ModelError
    for env in ('LLM_API_KEY','DEEPSEEK_API_KEY'):monkeypatch.delenv(env,raising=False)
    private='synthetic-explicit-origin-bound-credential'
    class Fault(Exception):status_code=400
    def fail(**kwargs):raise Fault('API error echoed '+private)
    if api=='openai':
        import openai
        monkeypatch.setattr(openai,'OpenAI',fail)
    else:
        import anthropic
        monkeypatch.setattr(anthropic,'Anthropic',fail)
    with pytest.raises(ModelError) as error:llm.chat(api,'https://example.invalid',private,'synthetic','system',['user'])
    assert private not in str(error.value)
    assert '[REDACTED]' in str(error.value)
    with pytest.raises(ModelError) as error:llm.list_models(api,'https://example.invalid',private)
    assert private not in str(error.value)


def test_qt_native_round_trip_stays_single_after_archive_refresh(tmp_path,monkeypatch):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtWidgets import QApplication
    from app.qq_group import QQGroupPane
    from app import settings
    from services.qq_chat_archive.scope import date_bounds
    application=QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings,'_CONFIG',str(tmp_path/'config.json'))
    pane=QQGroupPane(archive_config=tmp_path/'none.json',moect_root=tmp_path/'none')
    title='Synthetic friend';pane._meta_by_title[title]=dict(platform='qq',account='test',kind='private',peer='friend',display_name=title)
    pane.set_active_chat(title)
    try:
        pane._range_bounds=date_bounds('2026-01-01','2026-01-02');pane._scope_ready=True
        pane.dateFrom.setDate(__import__('PySide6.QtCore',fromlist=['QDate']).QDate(2026,1,1))
        pane.dateTo.setDate(__import__('PySide6.QtCore',fromlist=['QDate']).QDate(2026,1,2))
        pane._range_bounds=date_bounds('2026-01-01','2026-01-02');pane._scope_ready=True
        rows=[dict(id=i,ts=1767272400,mine=i==2,sender='Synthetic',text='question' if i==1 else 'reply') for i in (1,2)]
        pane._cached_msgs[title]=rows
        packet=pane.transfer_packet()
        pane.apply_transfer(packet,pane.profile_key_for(title))
        pane._apply_fetched_qq_messages(title,rows,False)
        assert [row[1] for row in pane.transcript_for(title)]==['question','reply']
    finally:pane.shutdown();pane.deleteLater();application.processEvents()
