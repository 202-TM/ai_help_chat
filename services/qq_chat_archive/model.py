"""Message normalization. Source identifiers are strings, never floating point."""
import base64
import hashlib
import json
import re


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=lambda x: {'base64': base64.b64encode(x).decode()} if isinstance(x, bytes) else str(x))


def text(value):
    if isinstance(value, list):
        value = value[0] if value else ''
    return value.decode('utf-8', 'replace') if isinstance(value, bytes) else str(value or '')


def signed_id(value):
    """QQ's SQLite int64 and raw uint64 represent the same bit pattern."""
    n = int(value)
    return str(n - (1 << 64) if n >= (1 << 63) else n)


def signature(segments):
    parts = []
    for seg in segments:
        typ, d = seg.get('type'), seg.get('data', {})
        if typ == 'text':
            parts.append(['text', str(d.get('text', ''))])
        elif typ == 'image':
            parts.append(['image', str(d.get('md5', '')).lower()])
        elif typ not in ('reply', 'at'):
            parts.append([typ])
    return hashlib.sha256(dumps(parts).encode()).hexdigest()


def plain_text(segments):
    parts = []
    labels = {'image': '图片', 'record': '语音', 'video': '视频', 'file': '文件', 'face': '表情', 'reply': '引用', 'forward': '合并转发', 'json': '卡片', 'notice': '系统消息', 'unknown': '未解析消息'}
    for seg in segments:
        typ, d = seg.get('type'), seg.get('data', {})
        if typ == 'text': parts.append(str(d.get('text', '')))
        elif typ == 'at': parts.append('@' + str(d.get('qq', '')))
        else: parts.append('[' + labels.get(typ, typ or '消息') + ']')
    return ''.join(parts)


def image_segments(segments):
    for seg in segments:
        if not isinstance(seg, dict): continue
        if seg.get('type') == 'image': yield seg.get('data', {})
        d = seg.get('data', {})
        for key in ('content', 'message'):
            if isinstance(d.get(key), list): yield from image_segments(d[key])


def normalize_event(event, source, account, contacts):
    if str(event.get('self_id', account)) != account: raise ValueError('account mismatch')
    if event.get('post_type') not in ('message', 'message_sent'): return None
    kind = event.get('message_type')
    if kind not in ('private', 'group'): return None
    sender = str((event.get('sender') or {}).get('user_id') or event.get('user_id') or '')
    peer = str(event.get('group_id') if kind == 'group' else (event.get('target_id') if sender == account else event.get('user_id')) or '')
    if not peer: raise ValueError('missing conversation')
    segments = event.get('message', [])
    if isinstance(segments, str): segments = [{'type': 'text', 'data': {'text': segments}}]
    if not isinstance(segments, list): raise ValueError('invalid message segments')
    raw = event.get('raw') or {}
    native = signed_id(raw['msgId']) if raw.get('msgId') is not None else None
    # NapCat message_seq is a short hash; real_seq is the authoritative sequence.
    seq = str(event.get('real_seq', '') if source == 'napcat' else event.get('message_seq', ''))
    uid = contacts.get(peer, peer) if kind == 'private' else peer
    sender_uid = contacts.get(sender, sender)
    return dict(account=account, kind=kind, peer=uid, peer_uin=peer, sender=sender_uid, sender_uin=sender,
                native_id=native, seq=seq if seq not in ('', '0', 'None') else None,
                ts=int(event.get('time') or 0), protocol_id=str(event.get('message_id', '')),
                source=source, segments=segments, text=plain_text(segments), sig=signature(segments),
                raw_nt=None, raw_extra=None, sender_name=str((event.get('sender') or {}).get('card') or (event.get('sender') or {}).get('nickname') or ''),
                conversation_name=str(event.get('group_name') or ''))


def nt_segments(decoded):
    segments = decoded.get('40800', [])
    if isinstance(segments, dict): segments = [segments]
    out = []
    types = {3: 'file', 4: 'record', 5: 'video', 6: 'face', 7: 'reply', 8: 'notice', 9: 'notice', 10: 'json', 11: 'face'}
    for seg in segments:
        typ = seg.get('45002')
        if typ == 1: out.append({'type': 'text', 'data': {'text': text(seg.get('45101'))}})
        elif typ == 2:
            md5 = seg.get('45406', b'')
            if isinstance(md5, bytes) and len(md5) == 16: md5 = md5.hex()
            else: md5 = text(seg.get('45424'))
            out.append({'type': 'image', 'data': {'file': text(seg.get('45402')), 'path': text(seg.get('45403')),
                'md5': md5, 'url': text(seg.get('45804')), 'preview_url': text(seg.get('45803')),
                'thumb_url': text(seg.get('45802')), 'width': seg.get('45411'), 'height': seg.get('45412')}})
        else:
            out.append({'type': types.get(typ, 'unknown'), 'data': {'nt_type': typ,
                'text': text(seg.get('48701') or seg.get('47901') or seg.get('45923'))}})
    return out
