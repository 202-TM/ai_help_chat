"""Conversation and inclusive Beijing calendar-date boundaries."""
from datetime import date, datetime, time, timedelta, timezone
import time as clock

CN = timezone(timedelta(hours=8))


def date_bounds(start_date, end_date):
    first = date.fromisoformat(str(start_date))
    last = date.fromisoformat(str(end_date))
    if first > last:
        raise ValueError('Start date must not be later than end date')
    return (int(datetime.combine(first, time.min, CN).timestamp()),
            int(datetime.combine(last + timedelta(days=1), time.min, CN).timestamp()))


def selected_scope(payload, account):
    if not isinstance(payload, dict):
        raise ValueError('Invalid conversation selection')
    kind, peer = str(payload.get('kind') or ''), str(payload.get('peer') or '').strip()
    if kind not in ('private', 'group') or not peer or len(peer) > 200:
        raise ValueError('Select one contact or group')
    if payload.get('account') and str(payload['account']) != str(account):
        raise ValueError('Account mismatch')
    start, end = date_bounds(payload.get('date_from'), payload.get('date_to'))
    scope = {'account': str(account), 'kind': kind, 'peer': peer,
             'peer_uin': str(payload.get('peer_uin') or peer), 'start_ts': start, 'end_ts': end}
    if payload.get('listen') is True:
        scope['listen_from'] = int(clock.time())
    return scope


def scope_time_allowed(scope, timestamp):
    return bool(scope and (scope['start_ts'] <= timestamp < scope['end_ts'] or
                (scope.get('listen_from') is not None and scope['listen_from'] <= timestamp <= int(clock.time()) + 5)))


def event_in_scope(event, scope, account, contacts=None):
    if not scope or str(event.get('self_id', account)) != str(account):
        return False
    kind = event.get('message_type') or ('group' if event.get('group_id') else 'private')
    sender = str((event.get('sender') or {}).get('user_id') or event.get('user_id') or '')
    peer = str(event.get('group_id') if kind == 'group' else
               (event.get('target_id') if sender == str(account) else event.get('user_id')) or '')
    peers = {scope['peer'], scope.get('peer_uin', scope['peer'])}
    if kind != scope['kind'] or (peer not in peers and (contacts or {}).get(peer) not in peers):
        return False
    try:
        timestamp = int(event.get('time') or 0)
    except (TypeError, ValueError):
        return False
    return scope_time_allowed(scope, timestamp)
