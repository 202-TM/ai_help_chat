import json

import pytest

import assistant


def test_save_key_never_returns_secret(tmp_path):
    status = assistant.save_key(tmp_path, "sk-test-123456789")
    assert status["has_key"] is True
    assert "sk-test-123456789" not in json.dumps(status)
    assert assistant.load_state(tmp_path)["key"] == "sk-test-123456789"


def test_save_key_rejects_short_value(tmp_path):
    with pytest.raises(ValueError):
        assistant.save_key(tmp_path, "short")


def test_scope_validation(tmp_path):
    with pytest.raises(ValueError):
        assistant.normalize_scope({"kind": "other", "peer": "1"})
    with pytest.raises(ValueError):
        assistant.normalize_scope({"kind": "private", "peer": ""})
    with pytest.raises(ValueError):
        assistant.normalize_scope({
            "kind": "private", "peer": "1", "date_from": "2026-02-02", "date_to": "2026-02-01",
        })


def test_scope_round_trip_and_inclusive_end(tmp_path):
    status = assistant.save_scope(tmp_path, {
        "kind": "private",
        "peer": "10001",
        "name": "张三",
        "date_from": "2026-01-01",
        "date_to": "2026-01-02",
        "persona": "warm",
        "relation": "同事",
    })
    scope = status["scope"]
    assert scope["persona"] == "warm"
    assert scope["end_ts"] - scope["start_ts"] == 2 * 86400


def test_prompt_carries_persona_and_transcript():
    rows = [{"ts": 1700000000, "display_sender": "张三", "text": "在吗"}]
    system, user = assistant.build_prompt(rows, {"persona": "witty", "relation": "同事"})
    assert "candidates" in system
    assert "幽默吐槽" in user
    assert "张三: 在吗" in user
    assert "同事" in user


def test_parse_candidates_accepts_json_and_fences():
    assert assistant.parse_candidates('{"candidates":["a","b","c"]}') == ["a", "b", "c"]
    assert assistant.parse_candidates('```json\n{"candidates":["a","b"]}\n```') == ["a", "b"]


def test_parse_candidates_falls_back_to_lines():
    assert assistant.parse_candidates('1. 你好\n2. 在吗') == ["你好", "在吗"]


class _Store:
    def __init__(self, rows):
        self.rows = rows
        self.kwargs = None

    def messages(self, **kwargs):
        self.kwargs = kwargs
        return self.rows


def test_generate_uses_saved_scope(tmp_path):
    assistant.save_key(tmp_path, "sk-test-123456789")
    assistant.save_scope(tmp_path, {
        "kind": "private", "peer": "10001", "date_from": "2026-01-01", "date_to": "2026-01-02",
        "persona": "natural",
    })
    store = _Store([{"ts": 1700000000, "display_sender": "张三", "text": "在吗"}])
    result = assistant.generate(
        store, {"account": "10001"}, tmp_path,
        chat_fn=lambda state, system, user: '{"candidates":["在","怎么了","刚看到"]}',
    )
    assert result == ["在", "怎么了", "刚看到"]
    assert store.kwargs["kind"] == "private"
    assert store.kwargs["peer"] == "10001"
    assert store.kwargs["account"] == "10001"


def test_generate_requires_scope(tmp_path):
    assistant.save_key(tmp_path, "sk-test-123456789")
    with pytest.raises(ValueError):
        assistant.generate(_Store([]), {"account": "1"}, tmp_path)


def test_generate_rejects_empty_range(tmp_path):
    assistant.save_key(tmp_path, "sk-test-123456789")
    assistant.save_scope(tmp_path, {"kind": "private", "peer": "10001"})
    with pytest.raises(ValueError):
        assistant.generate(_Store([]), {"account": "1"}, tmp_path)
