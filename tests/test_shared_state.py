import json

import pytest

from app import settings, shared_state


def _write_state(tmp_path, monkeypatch, payload):
    path = tmp_path / "assistant.json"
    if payload is None:
        path.write_text("{not json", encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("AI_HELP_CHAT_SHARED_STATE", str(path))
    return path


def _fake_settings(monkeypatch, config, env):
    monkeypatch.setattr(settings, "_read", lambda name, default=None: config.get(name, default))
    monkeypatch.setattr(settings, "_read_env", lambda name: env.get(name, ""))


def test_missing_state_is_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_HELP_CHAT_SHARED_STATE", str(tmp_path / "assistant.json"))
    assert shared_state.load() == {}
    assert shared_state.key_for_provider("deepseek") == ""
    assert shared_state.scope_for_profile("qq:1:private:2") == {}


def test_corrupt_state_is_safe(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, None)
    assert shared_state.load() == {}
    assert shared_state.key_for_provider("deepseek") == ""


def test_shared_key_only_for_deepseek_default_endpoint(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {"key": "sk-shared-123456", "base_url": "https://api.deepseek.com/"})

    assert shared_state.key_for_provider("deepseek") == "sk-shared-123456"
    assert shared_state.key_for_provider("deepseek", "https://api.deepseek.com") == "sk-shared-123456"
    assert shared_state.key_for_provider("deepseek", "https://proxy.example/v1") == ""
    assert shared_state.key_for_provider("moonshot") == ""


def test_shared_key_respects_custom_base_url(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {"key": "sk-shared-123456", "base_url": "https://proxy.example/v1"})

    assert shared_state.key_for_provider("deepseek") == ""
    assert shared_state.key_for_provider("deepseek", "https://proxy.example/v1/") == "sk-shared-123456"


def test_short_or_non_string_key_is_ignored(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {"key": "short"})
    assert shared_state.key_for_provider("deepseek") == ""


def test_scope_matches_profile_key(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {
        "scope": {
            "platform": "qq",
            "account": "3594513696",
            "kind": "private",
            "peer": "10001",
            "persona": "warm",
            "relation": "同事",
        },
    })

    assert shared_state.scope_for_profile("qq:3594513696:private:10001")["persona"] == "warm"
    assert shared_state.scope_for_profile("qq:3594513696:group:10001") == {}
    assert shared_state.scope_for_profile("qq:other-account:private:10001") == {}
    assert shared_state.scope_for_profile("wechat:3594513696:private:10001") == {}
    assert shared_state.scope_for_profile("") == {}


def test_pc_key_wins_when_owner_is_set(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {"key": "sk-shared-123456"})
    _fake_settings(monkeypatch, {"key_owner": "deepseek"}, {"LLM_API_KEY": "sk-pc-123456"})
    monkeypatch.setattr(settings, "key_fingerprint", lambda value: "fp")
    monkeypatch.setattr(settings, "_read", lambda name, default=None: {
        "key_owner": "deepseek",
        "key_fingerprint": "fp",
    }.get(name, default))

    assert settings.llm_key_for("deepseek") == "sk-pc-123456"
    assert settings.key_source() == "pc"


def test_pc_falls_back_to_shared_key(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {"key": "sk-shared-123456"})
    _fake_settings(monkeypatch, {}, {})

    assert settings.key_owner() == ""
    assert settings.llm_key_for("deepseek") == "sk-shared-123456"
    assert settings.has_key() is True
    assert settings.key_source() == "shared"


def test_pc_explicit_other_provider_does_not_borrow(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {"key": "sk-shared-123456"})
    _fake_settings(monkeypatch, {"key_owner": "moonshot", "draft_provider": "moonshot"}, {})

    assert settings.llm_key_for("deepseek") == ""
    assert settings.key_source() == ""


def test_profile_defaults_come_from_shared_scope(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {
        "scope": {
            "platform": "qq",
            "account": "1",
            "kind": "private",
            "peer": "10001",
            "persona": "warm",
            "relation": "同事",
        },
    })
    _fake_settings(monkeypatch, {}, {})

    profile = settings.profile_of("张三 · QQ 私聊", profile_key="qq:1:private:10001")
    assert profile["persona"] == "warm"
    assert profile["background"] == "同事"
    assert profile["_shared"] is True
    assert settings.profile_of("别人", profile_key="qq:1:private:10002")["persona"] != "warm"


def test_local_profile_wins_over_shared_scope(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, {
        "scope": {"kind": "private", "peer": "10001", "persona": "warm", "relation": "同事"},
    })
    config = {
        "app_profiles": {
            "by_id": {
                "qq:1:private:10001": {"persona": "formal", "relation": "同事", "rev": 3},
            },
        },
    }
    _fake_settings(monkeypatch, config, {})

    profile = settings.profile_of("张三", profile_key="qq:1:private:10001")
    assert profile["persona"] == "formal"
    assert "_shared" not in profile
