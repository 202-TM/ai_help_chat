import os
import time
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from app.qq_group import QQGroupPane
from app.ocr import qq_bubble_side
from app.capture import chat_area
from core.window_feed import VisibleMessageTracker, choose_qq_window


META = dict(platform='qq', account='test', kind='private', peer='one', display_name='Friend')
WINDOW = dict(hwnd=123, pid=456, exe='QQ.exe', title='Friend', minimized=False)


def test_binding_requires_exact_unambiguous_qq_identity():
    assert choose_qq_window(META, [META], [WINDOW]) == WINDOW
    for windows in ([{**WINDOW, 'title':'Friend assistant'}], [{**WINDOW,'exe':'Other.exe'}],
                    [{**WINDOW, 'title':'QQ'}], [WINDOW, {**WINDOW, 'hwnd':789}]):
        with pytest.raises(ValueError):
            choose_qq_window(META, [META], windows)
    with pytest.raises(ValueError):
        choose_qq_window(META, [META, {**META, 'peer':'other'}], [WINDOW])


def test_initial_frame_and_duplicates_never_generate_but_appended_reply_does():
    tracker = VisibleMessageTracker()
    before = [('her', 'Friend', 'hello'), ('me', None, 'hi')]
    assert tracker.update(before) == ([], 'baseline')
    assert tracker.update(before)[0] == []
    assert tracker.update(before + [('her', 'Friend', 'new question')])[0] == [('her','Friend','new question')]
    assert tracker.update(before + [('her', 'Friend', 'new question')])[0] == []


def test_history_scroll_and_return_cannot_replay_a_previously_visible_message():
    tracker = VisibleMessageTracker()
    a,b,c = [('her','Friend', text) for text in ('first','second','third')]
    tracker.update([a,b,c])
    assert tracker.update([('her','Friend','older'),a,b])[0] == []
    assert tracker.update([a,b,c])[0] == []
    assert tracker.update([('her','Friend','entirely different screen')])[0] == []
    assert tracker.update([a,b,c])[0] == []


def test_repeated_text_appended_while_anchor_remains_is_counted_once():
    tracker=VisibleMessageTracker()
    row=('her','Friend','OK')
    tracker.update([row])
    assert tracker.update([row,row])[0] == [row]
    assert tracker.update([row,row])[0] == []


def test_custom_skin_side_and_ambiguous_bubble_do_not_misclassify_own_reply():
    frame=np.full((200,800,3),245,dtype=np.uint8)
    background=np.array([255,255,255])
    frame[20:60,75:260]=background
    frame[90:140,420:725]=background
    assert qq_bubble_side(frame, [[90,28],[240,28],[240,48],[90,48]], background) == 'her'
    assert qq_bubble_side(frame, [[440,100],[705,100],[705,120],[440,120]], background) == 'me'
    assert qq_bubble_side(np.full((200,800,3),255,dtype=np.uint8), [[90,28],[240,28],[240,48],[90,48]], background) is None


def test_detached_qq_window_is_not_rejected_for_missing_a_sidebar():
    frame=np.full((900,700,3),245,dtype=np.uint8)
    frame[:90]=230
    frame[650:]=250
    frame[649:651]=210
    area=chat_area(frame,layout='qq')
    assert area is not None
    assert area[0] == 0 and area[2] == 700
    assert area[3] <= 651


def test_window_message_and_scope_changes_keep_context_isolated(monkeypatch,tmp_path):
    app=QApplication.instance() or QApplication([])
    from app import settings
    monkeypatch.setattr(settings, '_CONFIG', str(tmp_path/'settings.json'))
    pane=QQGroupPane(archive_config=tmp_path/'absent.json',moect_root=tmp_path/'moect')
    title='Friend · QQ 私聊'
    pane._meta_by_title[title]=META
    pane._active_title=title
    pane._scope_ready=True
    pane._scope_revision=5
    pane._listen_from=int(time.time())-1
    pane._window_mode=True
    emitted=[]
    pane.conversation_synced.connect(lambda t,rows,new:emitted.append((t,rows,new)))
    row=dict(id='window:test:1',ts=int(time.time()),mine=False,sender='Friend',text='incoming',source='qq_window')
    try:
        pane._on_window_messages(title,4,[row])
        pane._on_window_messages('Other',5,[row])
        assert emitted==[]
        pane._on_window_messages(title,5,[row])
        assert emitted[-1][2] is True
        assert pane.transcript_for(title)[-1][1]=='incoming'
        pane._on_window_messages(title,5,[row])
        assert len(emitted)==1
        sent={**row,'id':'window:test:2','mine':True,'text':'my sent message'}
        pane._on_window_messages(title,5,[sent])
        assert emitted[-1][2] is False
        # A later history refresh must retain live messages already received.
        pane._apply_fetched_qq_messages(title,[],False)
        assert pane.transcript_for(title)[-1][0]=='me'
        # History import completion is not a second real-time notification.
        pane._apply_fetched_qq_messages(title,[{**row,'id':1234,'ts':int(time.time())+1}],True)
        assert emitted[-1][2] is False
        pane._invalidate_range()
        pane._on_window_messages(title,5,[{**row,'id':'window:test:3'}])
        assert pane._window_rows==[]
    finally:
        pane.shutdown()


def test_frame_guard_prevents_even_reading_the_pixel_buffer_of_another_window():
    from app.capture import Capture
    receiver=Capture.__new__(Capture)
    receiver.frame_guard=lambda:False
    receiver.pending=receiver.last='prior frame'
    class Frame:
        @property
        def frame_buffer(self):
            raise AssertionError('Unbound pixels must not be inspected')
    receiver.on_frame_arrived(Frame(),None)
    assert receiver.pending is None and receiver.last is None


def test_selected_window_new_reply_reaches_real_generation_scheduler(monkeypatch,tmp_path):
    """Drive frame policy -> session callback -> debounce -> mocked model, no device/API."""
    import main
    from app import settings
    from collections import deque
    import queue
    app=QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings,'_CONFIG',str(tmp_path/'config.json'))
    title='Friend · QQ 私聊'
    key='qq:test:private:one'
    settings.save_session_reply(key,'auto',6)
    settings.save_profile(title,background='colleague',persona='warm',profile_key=key)
    snapshot=dict(relationship='colleague / warm',context=6,model='dummy',provider='deepseek',
                  base_url='',api_key='synthetic-key',reply_to=None,style='',redact_sensitive=False,
                  thinking=False,provider_name='synthetic provider')
    monkeypatch.setattr(settings,'analysis_snapshot',lambda *a,**kw:snapshot)
    monkeypatch.setattr(main,'chats',{})
    monkeypatch.setattr(main,'pending_auto',{})
    monkeypatch.setattr(main,'last_auto_at',{})
    monkeypatch.setattr(main,'state',{'chat':'','busy':False,'pending_quick_title':None})
    monkeypatch.setattr(main,'results',queue.Queue())
    generated=[]
    monkeypatch.setattr(main,'analyze',lambda rows,*args,**kwargs:generated.append((list(rows),kwargs)) or {'candidates':['synthetic candidate']})
    monkeypatch.setattr(main,'_LLM_POOL',SimpleNamespace(submit=lambda fn,*args:fn(*args)))
    clock=[100.0]
    monkeypatch.setattr(main.time,'monotonic',lambda:clock[0])
    owner=SimpleNamespace(current_chat=lambda:title,profile_key_of=lambda t:key,
        qqGroup=SimpleNamespace(selection_token=lambda:(title,1,(10,20))),
        set_targets=lambda *a:None,auto_follow_enabled=lambda:False,
        set_status=lambda *a:None,set_busy=lambda *a:None,invalidate_replies=lambda:None,
        known_names_of=lambda t:[])
    monkeypatch.setattr(main,'ov',owner,raising=False)
    tracker=VisibleMessageTracker()
    initial=[('her','Friend','existing history')]
    assert tracker.update(initial)[0]==[]
    main.on_archive_synced(title,[('her','existing history',None)],False)
    assert main.pending_auto=={}
    fresh=tracker.update(initial+[('her','Friend','newly received')])[0]
    assert len(fresh)==1
    rows=[('her','existing history',None),('her',fresh[0][2],None)]
    main.on_archive_synced(title,rows,True)
    main._process_pending_auto()
    assert generated==[]
    clock[0]=103
    main._process_pending_auto()
    assert len(generated)==1
    assert generated[0][0][-1][1]=='newly received'
    assert generated[0][1]['context']==6
    assert main.results.get_nowait()[1]['candidates']==['synthetic candidate']
    # Duplicates don't enqueue another request. Own messages cancel pending reply.
    main.chat_of(title)['busy']=False
    main.on_archive_synced(title,rows,False)
    assert main.pending_auto=={}
    main.on_archive_synced(title,rows+[('her','another question',None)],True)
    assert title in main.pending_auto
    main.on_archive_synced(title,rows+[('her','another question',None),('me','actual sent reply',None)],False)
    clock[0]=200
    main._process_pending_auto()
    assert len(generated)==1
