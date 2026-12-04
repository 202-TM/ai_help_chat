"""Shared assistant state and reply drafting for the PC and LAN web clients."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


for _base in (Path(__file__).resolve().parent, Path(__file__).resolve().parents[2]):
    if (_base / 'core' / 'personas.py').is_file():
        sys.path.insert(0, str(_base))
        break
from core import personas  # noqa: E402


STATE_NAME = 'assistant.json'
DEFAULT_MODEL = 'deepseek-chat'
DEFAULT_BASE_URL = 'https://api.deepseek.com'
MIN_KEY_LENGTH = 8
MAX_MESSAGES = 40
BEIJING = timezone(timedelta(hours=8))


def _state_path(root) -> Path:
    data = Path(root) / 'data'
    data.mkdir(parents=True, exist_ok=True)
    return data / STATE_NAME


def load_state(root) -> dict:
    path = _state_path(root)
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def save_state(root, state: dict) -> None:
    path = _state_path(root)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _day_ts(value: str, *, end: bool) -> int | None:
    text = str(value or '').strip()
    if not text:
        return None
    day = datetime.strptime(text, '%Y-%m-%d').replace(tzinfo=BEIJING)
    return int((day + (timedelta(days=1) if end else timedelta())).timestamp())


def normalize_scope(payload: dict) -> dict:
    kind = str(payload.get('kind') or '').strip().lower()
    if kind not in ('private', 'group'):
        raise ValueError('kind must be private or group')
    peer = str(payload.get('peer') or '').strip()
    if not peer:
        raise ValueError('peer is required')
    scope = {
        'platform': str(payload.get('platform') or 'qq').strip(),
        'account': str(payload.get('account') or '').strip(),
        'kind': kind,
        'peer': peer[:80],
        'name': str(payload.get('name') or '').strip()[:80],
        'date_from': str(payload.get('date_from') or '').strip(),
        'date_to': str(payload.get('date_to') or '').strip(),
        'persona': personas.normalize(payload.get('persona')),
        'relation': str(payload.get('relation') or '').strip()[:400],
    }
    start = _day_ts(scope['date_from'], end=False)
    end = _day_ts(scope['date_to'], end=True)
    if start and end and start >= end:
        raise ValueError('date_from must not be later than date_to')
    scope['start_ts'] = start
    scope['end_ts'] = end
    return scope


def public_status(root) -> dict:
    state = load_state(root)
    return {
        'has_key': bool(str(state.get('key') or '').strip()),
        'model': str(state.get('model') or DEFAULT_MODEL),
        'base_url': str(state.get('base_url') or DEFAULT_BASE_URL),
        'scope': state.get('scope') or {},
        'default_persona': personas.DEFAULT_PERSONA,
        'personas': personas.catalog()['personas'],
    }


def save_key(root, key: str, model: str | None = None, base_url: str | None = None) -> dict:
    value = str(key or '').strip()
    if len(value) < MIN_KEY_LENGTH:
        raise ValueError('key is too short')
    state = load_state(root)
    state['key'] = value
    state['model'] = str(model or state.get('model') or DEFAULT_MODEL).strip()[:80]
    state['base_url'] = str(base_url or state.get('base_url') or DEFAULT_BASE_URL).strip()[:200]
    save_state(root, state)
    return public_status(root)


def save_scope(root, payload: dict) -> dict:
    scope = normalize_scope(payload)
    state = load_state(root)
    state['scope'] = scope
    save_state(root, state)
    return public_status(root)


def _transcript(rows: list, limit: int = MAX_MESSAGES) -> str:
    ordered = sorted(rows, key=lambda row: int(row.get('ts') or 0))[-limit:]
    lines = []
    for row in ordered:
        stamp = datetime.fromtimestamp(int(row.get('ts') or 0), BEIJING).strftime('%m-%d %H:%M')
        who = str(row.get('display_sender') or row.get('sender_name') or row.get('sender_uin') or '对方')
        text = str(row.get('text') or '').strip().replace('\n', ' ')
        if not text:
            continue
        lines.append(f'[{stamp}] {who}: {text[:300]}')
    return '\n'.join(lines)


def build_prompt(rows: list, scope: dict) -> tuple[str, str]:
    persona = personas.get(scope.get('persona'))
    system = (
        '你在帮用户起草聊天回复。只输出 JSON：{"candidates":["...","...","..."]}，'
        '不要输出解释、Markdown 或代码块。每条候选是一条可以直接发送的中文消息，'
        '长度 15-80 字，角度或长短要有差异。人格只改变语气，'
        '不改变事实、承诺或安全边界。'
    )
    relation = str(scope.get('relation') or '').strip()
    user = (
        f'关系/背景：{relation or "未提供"}\n'
        f'表达人格：{persona.label}。{persona.instruction}\n\n'
        f'最近聊天记录（最后一条最新）：\n{_transcript(rows)}\n\n'
        '请起草 3 条不同长度和角度的回复。'
    )
    return system, user


def chat(state: dict, system: str, user: str, timeout: int = 60) -> str:
    key = str(state.get('key') or '').strip()
    if not key:
        raise ValueError('assistant key is not configured')
    url = str(state.get('base_url') or DEFAULT_BASE_URL).rstrip('/') + '/chat/completions'
    body = json.dumps({
        'model': str(state.get('model') or DEFAULT_MODEL),
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user},
        ],
        'temperature': 0.8,
        'max_tokens': 700,
    }).encode('utf-8')
    request = urllib.request.Request(
        url,
        data=body,
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode('utf-8'))
    return str(data['choices'][0]['message']['content'])


def parse_candidates(text: str) -> list[str]:
    raw = str(text or '').strip()
    raw = re.sub(r'^```(?:json)?|```$', '', raw, flags=re.MULTILINE).strip()
    try:
        data = json.loads(raw)
        values = data.get('candidates') if isinstance(data, dict) else data
    except ValueError:
        values = None
    if not isinstance(values, list):
        values = [line.strip(' -0123456789.、') for line in raw.splitlines()]
    result = []
    for value in values:
        text_value = str(value or '').strip()
        if text_value and text_value not in result:
            result.append(text_value[:200])
    return result[:3]


def fetch_rows(store, config, state: dict) -> tuple[list, dict]:
    scope = state.get('scope') or {}
    if not scope.get('kind') or not scope.get('peer'):
        raise ValueError('select a conversation and date range first')
    rows = store.messages(
        kind=scope['kind'],
        peer=scope['peer'],
        limit=MAX_MESSAGES,
        account=str(config.get('account') or ''),
        after_ts=scope.get('start_ts'),
        end_ts=scope.get('end_ts'),
    )
    rows = [row for row in rows if not row.get('revoked')]
    if not rows:
        raise ValueError('no messages in the selected range')
    return rows, scope


def generate(store, config, root, *, chat_fn=None) -> list[str]:
    state = load_state(root)
    rows, scope = fetch_rows(store, config, state)
    system, user = build_prompt(rows, scope)
    content = (chat_fn or chat)(state, system, user)
    candidates = parse_candidates(content)
    if not candidates:
        raise ValueError('model returned no candidates')
    return candidates
