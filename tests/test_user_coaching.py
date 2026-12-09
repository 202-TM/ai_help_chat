# -*- coding: utf-8 -*-
"""Tests for user-level chat goal, draft improvement, and dialogue coaching."""
from __future__ import annotations

import json
from unittest.mock import patch

from core.draft import _parse_coaching_response, draft_candidates
from core.engine import analyze
from core.fast_strategy import fast_analyze


def test_parse_coaching_response_object_and_fallback():
    raw = json.dumps({
        "candidates": ["周末我刚好有事，下周再约吧。", "这周不太方便，下周我请客", "行呀下周见"],
        "rewrite_tip": "把生硬的“别拖了”换成给具体替代时间，减少压迫感",
        "dialogue_guide": "对方如果顺着接下周，就顺势敲定具体时间点",
    }, ensure_ascii=False)
    cands, coaching = _parse_coaching_response(raw)
    assert cands == ["周末我刚好有事，下周再约吧", "这周不太方便，下周我请客", "行呀下周见"]
    assert "替代时间" in coaching["rewrite_tip"]
    assert "敲定具体时间点" in coaching["dialogue_guide"]

    # Falls back cleanly if a model only returns a JSON array.
    cands2, coaching2 = _parse_coaching_response('["行", "好的", "晚点聊"]')
    assert cands2 == ["行", "好的", "晚点聊"]
    assert coaching2 == {}


def test_draft_candidates_injects_goal_and_draft_and_populates_coaching():
    captured = {}

    def fake_chat(api_type, base, key, model, system, turns, **kwargs):
        captured["system"] = system
        captured["user"] = turns[0]
        return json.dumps({
            "candidates": ["这周六我家里有点事实在走不开，周一我早点来把这块补上", "周六不太方便，我今晚先多推一部分行吗", "周六有安排了，下周加班我来顶"],
            "rewrite_tip": "去掉“别找我”的对立语气，改成说明原因并给出替代方案",
            "dialogue_guide": "如果对方继续追问，简短坚持周六不可用并把焦点拉回周一交付",
        }, ensure_ascii=False)

    coaching = {}
    with patch("core.draft.chat", side_effect=fake_chat):
        cands = draft_candidates(
            [("her", "周六能来加个班吗"), ("me", "我看下")],
            "同事",
            api_key="test-key",
            user_goal="委婉拒绝周六加班但不伤和气",
            user_draft="周六我有事不去，别找我",
            coaching_out=coaching,
        )
    assert len(cands) == 3
    assert "委婉拒绝周六加班但不伤和气" in captured["user"]
    assert "周六我有事不去，别找我" in captured["user"]
    assert "rewrite_tip" in captured["system"]
    assert "dialogue_guide" in captured["system"]
    assert coaching["goal"] == "委婉拒绝周六加班但不伤和气"
    assert coaching["draft"] == "周六我有事不去，别找我"
    assert "替代方案" in coaching["rewrite_tip"]
    assert "周一交付" in coaching["dialogue_guide"]


def test_analyze_redacts_sensitive_info_in_goal_and_draft():
    seen = {}

    def fake_draft(messages, relationship, **kwargs):
        seen["user_goal"] = kwargs.get("user_goal", "")
        seen["user_draft"] = kwargs.get("user_draft", "")
        out = kwargs.get("coaching_out")
        if out is not None:
            out.update({
                "goal": seen["user_goal"],
                "rewrite_tip": "语气更柔和些",
                "dialogue_guide": "顺着对方回复确认时间",
            })
        return ["好的我晚点联系你", "没问题", "回头说"]

    with patch("core.engine._judge_llm", return_value={"answers": {}, "usage": {}}), \
         patch("core.engine.draft_candidates", side_effect=fake_draft):
        res = analyze(
            [("her", "把联系方式发我")],
            "朋友",
            api_key="test-key",
            redact_sensitive=True,
            user_goal="委婉推迟给 13812345678 这个号",
            user_draft="别催了，我邮箱 test@example.com 晚点发你",
        )
    assert "13812345678" not in seen["user_goal"]
    assert "test@example.com" not in seen["user_draft"]
    assert res["coaching"]["rewrite_tip"] == "语气更柔和些"
    assert res["coaching"]["dialogue_guide"] == "顺着对方回复确认时间"


def test_fast_analyze_supports_user_goal_and_draft_coaching():
    captured = {}

    def fake_llm(api_type, base, key, model, system, turns, **kwargs):
        captured["system"] = system
        captured["payload"] = json.loads(turns[0])
        return json.dumps({
            "strategy": "表态",
            "confidence": 0.86,
            "intent": "对方在确认周末安排",
            "facts": ["对方问周末有没有空"],
            "unknowns": [],
            "rewrite_tip": "把催促感降下来，给一个轻松选项",
            "dialogue_guide": "如果对方说有空，直接报两个时间点二选一",
            "candidates": [
                {"text": "周日下午我有空，要不要一起喝杯咖啡", "score": 92},
                {"text": "周末有空的，你想去哪逛", "score": 84},
                {"text": "周日行呀", "score": 76},
            ],
        }, ensure_ascii=False)

    with patch("core.fast_strategy.llm_chat", side_effect=fake_llm):
        res = fast_analyze(
            [("her", "你这周末有空吗")],
            "普通朋友",
            api_key="test-key",
            user_goal="自然约她周末喝咖啡",
            user_draft="你有空的话周日出来喝咖啡吧",
        )
    assert captured["payload"]["user_chat_goal"] == "自然约她周末喝咖啡"
    assert captured["payload"]["user_draft_to_improve"] == "你有空的话周日出来喝咖啡吧"
    assert res["coaching"]["rewrite_tip"] == "把催促感降下来，给一个轻松选项"
    assert res["coaching"]["dialogue_guide"] == "如果对方说有空，直接报两个时间点二选一"
    assert res["goutou"]["next_step"] == "如果对方说有空，直接报两个时间点二选一"
    assert len(res["candidates"]) == 3
