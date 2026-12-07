import ctypes
from types import SimpleNamespace

import pytest

from core.fill_target import composer_point, fill_control, paste_once


AREA=(180,70,700,700)
SIZE=(800,1000)
BOUNDS=(-800,20,0,1020)


class Native:
    def __init__(self):
        self.events=[];self.text='draft ';self.clipboard='';self.pastes=0
        self.focus=True;self.blocked=False;self.position=BOUNDS
    def identity(self,hwnd):return 17,'Synthetic conversation'
    def restore(self,hwnd):self.events.append('restore')
    def activate(self,hwnd):self.events.append('activate')
    def wait_modifiers_released(self):self.events.append('keys-released')
    def bounds(self,hwnd):self.events.append('bounds');return self.position
    def dpi(self,hwnd):return 144
    def cursor(self):return 10,20
    def click_composer(self,hwnd,point):
        self.events.append('click')
        if self.blocked:raise RuntimeError('covered')
    def require_focus(self,hwnd):
        if not self.focus:raise RuntimeError('focus lost')
    def edit_text(self,hwnd):return self.text
    def set_clipboard(self,text):self.clipboard=text;self.events.append('clipboard')
    def paste_keys(self):
        self.events.append('paste');self.pastes+=1
        if self.text is not None:self.text+=self.clipboard
    def restore_cursor(self,old,point):self.events.append('restore-cursor')


class ControlEditor:
    def __init__(self, text='draft ', writable=True, focus=True, point=(30, 40)):
        self.text=text;self.writable=writable;self.has_focus=focus;self.point_value=point
        self.writes=0;self.focuses=0;self.reads=0
    def locate(self):return {'text':self.text,'writable':self.writable}
    def read(self):self.reads+=1;return self.text
    def write(self,before,expected):
        self.writes+=1
        if self.text!=before:raise RuntimeError('draft changed')
        self.text=expected
    def focus(self):self.focuses+=1;return self.has_focus
    def focused(self):return self.has_focus
    def point(self):return self.point_value


class ControlNative(Native):
    def __init__(self):
        super().__init__();self.identity_value=(17,'Synthetic conversation');self.on_paste=None;self.on_click=None
    def identity(self,hwnd):return self.identity_value
    def restore(self,hwnd):self.events.append('restore')
    def activate(self,hwnd):self.events.append('activate')
    def wait_modifiers_released(self):self.events.append('keys-released')
    def cursor(self):return (10,20)
    def click_composer(self,hwnd,point):
        self.events.append(('click',point))
        if self.on_click:self.on_click()
        else:self.focus=True
    def require_focus(self,hwnd):
        if not self.focus:raise RuntimeError('focus lost')
    def set_clipboard(self,text):self.clipboard=text;self.events.append('clipboard')
    def paste_keys(self):
        self.events.append('paste');self.pastes+=1
        if self.on_paste:self.on_paste(self.clipboard)
    def caret_end(self):self.events.append('caret-end')
    def restore_cursor(self,old,point):self.events.append('restore-cursor')


def test_control_setvalue_appends_without_mouse_or_keyboard_and_suppresses_duplicate():
    native=ControlNative();editor=ControlEditor()
    result=fill_control(native,editor,1,'reply',expected_pid=17,
                        expected_title='Synthetic conversation')
    assert result.confirmed and result.method=='value'
    assert editor.text=='draft reply' and editor.writes==1
    assert native.pastes==0 and not any(isinstance(event,tuple) for event in native.events)
    result=fill_control(native,editor,1,'reply')
    assert result.confirmed and result.already_present and editor.writes==1


@pytest.mark.parametrize('draft',['draft reply','draft reply\n','draft reply\r\n','draft reply\r'])
def test_duplicate_suppression_ignores_windows_line_endings(draft):
    native=ControlNative();editor=ControlEditor(text=draft)
    result=fill_control(native,editor,1,'reply')
    assert result.confirmed and result.already_present and editor.writes==0


def test_control_focus_paste_preserves_draft_and_clicks_only_fresh_control_point():
    native=ControlNative();editor=ControlEditor(writable=False,focus=False,point=(33,44))
    native.on_paste=lambda text:setattr(editor,'text',editor.text+text)
    native.on_click=lambda:setattr(editor,'has_focus',True)
    result=fill_control(native,editor,1,'reply',expected_pid=17,
                        expected_title='Synthetic conversation')
    assert result.confirmed and result.method=='paste'
    assert editor.text=='draft reply' and native.pastes==1
    assert ('click',(33,44)) in native.events
    assert native.events.count('paste')==1


def test_existing_draft_moves_caret_to_end_before_paste():
    native=ControlNative();editor=ControlEditor(writable=False,focus=False,point=(33,44))
    native.on_paste=lambda text:setattr(editor,'text',editor.text+text)
    native.on_click=lambda:setattr(editor,'has_focus',True)
    result=fill_control(native,editor,1,'reply')
    assert result.confirmed and result.method=='paste'
    assert editor.text=='draft reply'
    assert 'caret-end' in native.events
    click=next(i for i,event in enumerate(native.events)
               if isinstance(event,tuple) and event[0]=='click')
    assert click<native.events.index('caret-end')<native.events.index('paste')


def test_control_draft_change_after_focus_stops_before_paste():
    native=ControlNative();editor=ControlEditor(writable=False,focus=True)
    def focus():
        editor.text='user typed'
        return True
    editor.focus=focus
    with pytest.raises(RuntimeError,match='草稿刚刚变化'):
        fill_control(native,editor,1,'reply')
    assert native.pastes==0 and editor.text=='user typed'


def test_control_readback_mismatch_dispatches_exactly_one_paste():
    native=ControlNative();editor=ControlEditor(writable=False,focus=True)
    with pytest.raises(RuntimeError,match='读回未匹配'):
        fill_control(native,editor,1,'reply')
    assert native.pastes==1 and editor.text=='draft '


@pytest.mark.parametrize('failure', ['write','unreadable','focus','identity','guard'])
def test_control_uncertain_or_failed_write_never_dispatches_paste_again(failure):
    native=ControlNative();editor=ControlEditor(writable=failure not in ('unreadable','focus'),focus=False)
    if failure=='unreadable':
        editor.locate=lambda:{'text':None,'writable':False}
    if failure=='write':
        def uncertain_write(before,expected):
            editor.writes+=1
            editor.text=expected
            raise RuntimeError('write acknowledgment lost')
        editor.write=uncertain_write
    if failure=='focus':native.on_click=lambda:None
    with pytest.raises(RuntimeError):
        fill_control(native,editor,1,'reply',expected_pid=99 if failure=='identity' else 17,
                     guard=lambda:failure!='guard')
    assert native.pastes==0
    assert editor.writes==(1 if failure=='write' else 0)


def _candidate(**changes):
    item={'type':50004,'name':'','class':'','enabled':True,'password':False,'offscreen':False}
    item.update(changes)
    return item


def test_editor_selection_requires_explicit_composer_semantics():
    from app.uia_composer import choose_editor
    generic=_candidate(name='搜索')
    composer=_candidate(**{'class':'qq-msg-editor'},rect=(10,90,400,140))
    assert choose_editor([generic,composer],'qq','Target chat') is composer
    with pytest.raises(RuntimeError,match='未找到'):
        choose_editor([generic],'qq','Target chat')
    assert choose_editor([generic],'synthetic','Synthetic') is generic


def test_editor_selection_rejects_ambiguous_or_unusable_controls():
    from app.uia_composer import choose_editor
    one=_candidate(**{'class':'qq-msg-editor'},rect=(10,90,400,140))
    two=_candidate(**{'class':'RichEditComponent'},rect=(10,150,400,200))
    with pytest.raises(RuntimeError,match='多个'):
        choose_editor([one,two],'qq','Target chat')
    for failure in ('enabled','password','offscreen'):
        item=_candidate(**{'class':'qq-msg-editor'},rect=(10,90,400,140))
        item[failure]=failure!='enabled'
        with pytest.raises(RuntimeError,match='未找到'):
            choose_editor([item],'qq','Target chat')


def test_editor_selection_accepts_only_an_exact_labelled_chat_input():
    from app.uia_composer import chat_name, choose_editor
    assert chat_name('Target chat（3人）')=='Target chat'
    item=_candidate(name='Target chat（3人）')
    assert choose_editor([item],'qq','Target chat') is item
    with pytest.raises(RuntimeError,match='未找到'):
        choose_editor([_candidate(name='Target chat search')],'qq','Target chat')


def test_uia_timeout_is_bounded_and_context_terminates_the_child():
    from app.uia_composer import UIAComposer
    class Connection:
        def __init__(self):self.sent=[];self.closed=False
        def send(self,message):self.sent.append(message)
        def poll(self,timeout):return False
        def recv(self):raise AssertionError('timeout must not read a reply')
        def close(self):self.closed=True
    class Process:
        def __init__(self):self.alive=True;self.terminated=False;self.closed=False
        def is_alive(self):return self.alive
        def join(self,timeout):pass
        def terminate(self):self.alive=False;self.terminated=True
        def close(self):self.closed=True
    composer=UIAComposer.__new__(UIAComposer)
    composer.connection=Connection();composer.process=Process();composer.timeout=.01
    with pytest.raises(RuntimeError,match='超时'):
        composer.call('read')
    composer.__exit__(None,None,None)
    assert composer.process.terminated and composer.process.closed
    assert composer.connection.closed


def test_point_is_inside_composer_and_not_toolbar_or_send_row_on_negative_monitor():
    x,y=composer_point(AREA,SIZE,BOUNDS,144)
    assert -620 < x < -100
    assert 20+700+60 < y < 1020-90


@pytest.mark.parametrize('area,size,bounds',[
    ((180,70,700,700),SIZE,(-800,20,100,1020)),
    ((180,70,700,950),SIZE,BOUNDS),
    ((180,70,900,700),SIZE,BOUNDS),
])
def test_stale_or_invalid_geometry_never_guesses_a_click(area,size,bounds):
    with pytest.raises(RuntimeError):composer_point(area,size,bounds,144)


def test_restore_precedes_geometry_and_draft_is_preserved_with_exactly_one_paste():
    native=Native()
    result=paste_once(native,1,AREA,'reply',frame_size=SIZE,expected_pid=17,expected_title='Synthetic conversation')
    assert result.confirmed and not result.already_present
    assert native.text=='draft reply' and native.pastes==1
    assert native.events.index('restore')<native.events.index('bounds')
    assert native.events.index('paste')<native.events.index('restore-cursor')
    result=paste_once(native,1,AREA,'reply',frame_size=SIZE)
    assert result.already_present and native.pastes==1


@pytest.mark.parametrize('failure',['focus','covered','identity','guard'])
def test_failed_identity_focus_or_occlusion_never_sends_keys(failure):
    native=Native();native.focus=failure!='focus';native.blocked=failure=='covered'
    with pytest.raises(RuntimeError):
        paste_once(native,1,AREA,'reply',frame_size=SIZE,expected_pid=99 if failure=='identity' else 17,
                   guard=lambda:failure!='guard')
    assert native.pastes==0 and native.text=='draft '


def test_opaque_qq_style_editor_does_not_claim_verification_or_retry_paste():
    native=Native();native.text=None
    result=paste_once(native,1,AREA,'reply',frame_size=SIZE)
    assert not result.confirmed and native.pastes==1


def test_keyboard_packets_never_include_enter_and_partial_dispatch_is_not_retried(monkeypatch):
    from app import fill
    assert ctypes.sizeof(fill.INPUT)==(40 if ctypes.sizeof(ctypes.c_void_p)==8 else 28)
    batches=[]
    def send(packets):
        batches.append([(p.ki.wVk,p.ki.dwFlags) for p in packets]);return len(packets)
    monkeypatch.setattr(fill,'_send',send)
    fill.WindowsPaste().paste_keys()
    assert batches==[[(17,0),(35,0),(35,2),(17,2),(17,0),(86,0),(86,2),(17,2)]]
    def partial(packets):
        batches.append([(p.ki.wVk,p.ki.dwFlags) for p in packets]);return 7
    monkeypatch.setattr(fill,'_send',partial)
    with pytest.raises(RuntimeError):fill.WindowsPaste().paste_keys()
    assert batches[-1]==[(17,2)]
    assert all(vk!=13 for batch in batches for vk,_ in batch)


def test_main_rejects_candidate_when_pending_capture_updates_the_conversation(monkeypatch):
    import main
    monkeypatch.setattr(main,'chats',{})
    monkeypatch.setattr(main,'ov',SimpleNamespace(current_chat=lambda:'Synthetic'),raising=False)
    def new_frame():main.chat_of('Synthetic')['rev']+=1
    monkeypatch.setattr(main,'drain',new_frame)
    monkeypatch.setattr(main,'fill',lambda *args,**kwargs:pytest.fail('Old candidate must not be pasted'))
    with pytest.raises(RuntimeError):main.fill_reply('reply')


def test_overlay_hides_its_topmost_window_and_restores_without_activation():
    from app.overlay import Overlay
    from core.fill_target import FillResult
    states=[]
    class Window:
        visible=True
        attribute=False
        def isVisible(self):return self.visible
        def hide(self):self.visible=False
        def show(self):
            assert self.attribute is True
            self.visible=True
        def testAttribute(self,attr):return self.attribute
        def setAttribute(self,attr,value):self.attribute=value
    win=Window();clipboard=[]
    def paste(text):
        assert not win.visible
        return FillResult(confirmed=True)
    owner=SimpleNamespace(_busy=False,_current=True,_shown='Synthetic',cands=['reply'],win=win,
        app=SimpleNamespace(clipboard=lambda:SimpleNamespace(setText=clipboard.append),processEvents=lambda:None),
        on_fill=paste,set_status=lambda *args:states.append(args),log=lambda *args:None)
    Overlay._fill(owner,0)
    assert win.visible and not win.attribute and not owner._filling
    assert clipboard==['reply']
    assert states[-1][1]=='success'
    Overlay._fill(owner,0)
    assert '未重复填入' in states[-1][0]


def test_lost_layout_clears_geometry_instead_of_reusing_the_old_composer(monkeypatch):
    import queue
    import main
    messages=queue.Queue();messages.put(('area',None,None))
    monkeypatch.setattr(main,'q',messages,raising=False)
    monkeypatch.setattr(main,'state',{'area':AREA,'geometry':{'chat':'Synthetic'},'chat':'Synthetic'})
    monkeypatch.setattr(main,'ov',SimpleNamespace(current_chat=lambda:'Synthetic'),raising=False)
    main.drain()
    assert main.state['area'] is None and main.state['geometry'] is None


def test_worker_reports_a_lost_layout_and_resends_geometry_when_it_recovers(monkeypatch):
    import queue
    import numpy as np
    from app import worker
    output=queue.Queue()
    class Capture:
        def __init__(self,*args,**kwargs):self.index=-1
        def alive(self):self.index+=1;return self.index<3
        def settled(self):return np.full((100,100,3),self.index,dtype=np.uint8)
        def wait(self):pass
    class Reader:
        def __init__(self,*args):pass
        def read(self,*args):return []
        def new_lines(self,*args):return []
    monkeypatch.setattr(worker,'Capture',Capture)
    monkeypatch.setattr(worker,'Reader',Reader)
    monkeypatch.setattr(worker,'unminimize',lambda hwnd:None)
    monkeypatch.setattr(worker,'window_identity',lambda hwnd:(17,'Synthetic'))
    monkeypatch.setattr(worker,'read_title',lambda *args:'Synthetic')
    monkeypatch.setattr(worker,'chat_area',lambda frame,**kwargs:None if frame[0,0,0]==1 else (0,10,100,70,255,0))
    monkeypatch.setattr(worker.time,'sleep',lambda seconds:None)
    monkeypatch.setattr(worker.ctypes.windll.user32,'SetProcessDPIAware',lambda:1)
    worker.run(output,1,SimpleNamespace(is_set=lambda:True),SimpleNamespace(is_set=lambda:False),'qq')
    geometry=[message for message in list(output.queue) if message[0]=='area']
    assert len(geometry)==3
    assert geometry[0][2]['chat']=='Synthetic'
    assert geometry[1]==('area',None,None)
    assert geometry[2][2]==geometry[0][2]


def test_qq_nt_custom_composer_class_is_detected_without_selecting_search():
    from app.uia_composer import choose_editor
    search=_candidate(name='鎼滅储', **{'class':'q-search main-search__search-input'})
    wrapper=_candidate(**{'class':'q-scroll-view scroll-view--show-scrollbar msg-input'})
    composer=_candidate(**{'class':'ProseMirror ExEditor-qq-msg-editor is-empty ProseMirror-focused'},rect=(3435,2487,4431,2574))
    assert choose_editor([search,wrapper,composer],'qq','Target chat') is composer


def test_qq_prosemirror_offscreen_flag_is_ignored_only_when_rect_is_live():
    from app.uia_composer import choose_editor
    search=_candidate(name='鎼滅储', **{'class':'q-search main-search__search-input'})
    composer=_candidate(**{'class':'ProseMirror ExEditor-qq-msg-editor'},offscreen=True,
                        rect=(3435,2487,4431,2574))
    assert choose_editor([search,composer],'qq','Target chat') is composer
    dead=_candidate(**{'class':'ProseMirror ExEditor-qq-msg-editor'},offscreen=True,
                    rect=(0,0,0,0))
    with pytest.raises(RuntimeError,match='未找到'):
        choose_editor([dead],'qq','Target chat')


def test_empty_prosemirror_draft_sentinel_is_normalised():
    from app.uia_composer import draft_text
    assert draft_text('\n')=='' and draft_text('\r\n')==''
    assert draft_text('draft')=='draft'
    assert draft_text('line\n')=='line\n'


def test_prosemirror_trailing_break_decoration_is_not_a_composer():
    from app.uia_composer import choose_editor
    search=_candidate(name='搜索', **{'class':'q-search main-search__search-input'})
    composer=_candidate(**{'class':'ProseMirror is-empty ExEditor-qq-msg-editor ProseMirror-focused'},
                        rect=(1265,967,2095,1040))
    # Real QQ NT exposes an inner trailing <br> carrying the same class marker
    # but an empty rectangle. It must never compete with the real editor.
    trailing=_candidate(type=50020,name='\n',**{'class':'ProseMirror-trailingBreak'},rect=(0,0,0,0))
    assert choose_editor([search,trailing,composer],'qq','Target chat') is composer
