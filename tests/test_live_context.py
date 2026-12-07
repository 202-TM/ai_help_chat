import time
from types import SimpleNamespace

from core.live_context import context_windows, merge_messages, has_new_incoming
from services.qq_chat_archive.scope import selected_scope, event_in_scope
from app import settings


def test_separate_history_and_live_intervals_exclude_the_unselected_gap():
    assert context_windows((10, 20), 100, now=110) == [(10, 20), (100, 111)]
    assert context_windows((10, 20), None, now=110) == [(10, 20)]


def test_initial_history_duplicate_edit_and_own_message_do_not_trigger():
    old = [{'id': 1, 'ts': 99, 'mine': False, 'text': 'old'}]
    incoming = {'id': 2, 'ts': 101, 'mine': False, 'text': 'new'}
    assert not has_new_incoming(None, old, 100)
    assert not has_new_incoming(old, [{**old[0], 'text': 'edited'}], 100)
    assert has_new_incoming(old, old + [incoming], 100)
    assert not has_new_incoming(old + [incoming], old + [incoming], 100)
    assert not has_new_incoming(old, old + [{**incoming, 'mine': True}], 100)
    assert not has_new_incoming(old, old + [incoming], None)


def test_overlapping_history_and_live_messages_deduplicate_by_identity():
    row = {'id': 1, 'ts': 100}
    assert merge_messages([[row], [row, {'id': 2, 'ts': 101}]]) == [row, {'id': 2, 'ts': 101}]


def test_messages_in_the_same_second_keep_numeric_message_order():
    earlier = {'id': 9, 'ts': 100, 'mine': False}
    later = {'id': 10, 'ts': 100, 'mine': True}
    assert merge_messages([[later, earlier]]) == [earlier, later]
    assert not has_new_incoming([], merge_messages([[later, earlier]]), 99)


def test_archive_listening_accepts_future_reply_without_widening_history():
    payload = {'kind': 'private', 'peer': '2', 'date_from': '2020-01-01', 'date_to': '2020-01-02', 'listen': True}
    scope = selected_scope(payload, '1')
    assert scope['end_ts'] < scope['listen_from']
    event = {'self_id': '1', 'message_type': 'private', 'user_id': '2', 'time': int(time.time())}
    assert event_in_scope(event, scope, '1')
    assert not event_in_scope({**event, 'user_id': '3'}, scope, '1')
    assert not event_in_scope({**event, 'time': scope['end_ts'] + 10}, scope, '1')
    paused = selected_scope({**payload, 'listen': False}, '1')
    assert not event_in_scope(event, paused, '1')


def test_auto_mode_is_per_identity_and_survives_global_settings_save(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, '_CONFIG', str(tmp_path / 'config.json'))
    monkeypatch.setattr(settings, '_set_key', lambda *a: None)
    settings.save_session_reply('qq:a:private:2', 'auto')
    settings.save_session_reply('wechat:a:private:2', 'manual')
    settings.save(auto_analyze_on=True)
    assert settings.session_auto('qq:a:private:2')
    assert not settings.session_auto('wechat:a:private:2')
    assert settings.session_auto('qq:other:private:2')  # inherits, not another account's override


def test_polling_does_not_recurse_on_a_last_id_outside_selected_dates():
    from app.qq_group import QQGroupPane
    calls = []
    owner = SimpleNamespace(
        _fetching_titles={'friend'}, _fetched_last_id={}, _dirty_refetch={},
        _stopping=False, _known_last_id={'friend':999}, _active_title='friend',
        _fetch_conversation_messages=lambda *a, **kw: calls.append(a),
    )
    QQGroupPane._finish_fetch_and_drain_dirty(owner, 'friend', 2)
    assert calls == []
    assert owner._fetched_last_id['friend'] == 2
