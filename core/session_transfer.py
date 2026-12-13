"""Versioned, key-free conversation interchange used by both standalone clients."""
from __future__ import annotations

from datetime import date
import json

SCHEMA = 'ai-help-chat/session-v1'
MAX_ROWS = 500


def normalize_packet(value):
    if not isinstance(value, dict) or value.get('schema') != SCHEMA:
        raise ValueError('不支持的会话格式')
    source = value.get('session')
    if not isinstance(source, dict):
        raise ValueError('缺少会话设置')
    start, end = str(source.get('date_from', '')), str(source.get('date_to', ''))
    if date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError('开始日期不能晚于结束日期')
    raw = value.get('messages', [])
    if not isinstance(raw, list) or len(raw) > MAX_ROWS:
        raise ValueError('单次最多共享 500 条消息')
    from core.personas import normalize
    session = {key: str(source.get(key, ''))[:limit] for key, limit in
               (('name', 120), ('platform', 16), ('profile', 240), ('relation', 400), ('style', 200))}
    if session['platform'] not in ('qq', 'wechat'):
        raise ValueError('请选择 QQ 或微信会话')
    session.update(date_from=start, date_to=end, context=max(3, min(500, int(source.get('context', 10)))),
                   persona=normalize(source.get('persona')), auto=source.get('auto') is True)
    session['context_from'] = max(0, min(4102444799, int(source.get('context_from') or 0)))
    messages, seen = [], set()
    for row in raw:
        if not isinstance(row, dict) or type(row.get('mine')) is not bool:
            raise ValueError('消息必须明确标记本人或对方')
        identity = str(row.get('id', ''))[:200]
        ts = int(row.get('ts', 0))
        text = str(row.get('text', '')).strip()
        if not identity or not 0 < ts < 4102444800 or not text or len(text) > 4000:
            raise ValueError('消息标识、时间或正文不完整')
        if identity in seen:
            continue
        seen.add(identity)
        messages.append(dict(id=identity, ts=ts, mine=row['mine'], text=text,
                             sender=str(row.get('sender', ''))[:120]))
    result = dict(schema=SCHEMA, session=session, messages=sorted(messages, key=lambda row: row['ts']))
    if len(json.dumps(result, ensure_ascii=False).encode()) > 600000:
        raise ValueError('共享内容过大，请缩小日期范围后重试（正文合计最多约 600 KB）')
    return result
