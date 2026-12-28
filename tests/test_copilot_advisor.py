# -*- coding: utf-8 -*-
"""回归测试：多轮参谋对话（core/copilot.py）、联系人长期记忆与纯 PySide6 折叠 UI 集成。"""
from __future__ import annotations

import json
import os
from unittest.mock import Mock

from app import settings
from core import copilot, draft, engine, fast_strategy


def test_copilot_turn_redacts_pii_filters_placeholder_memory_and_respects_group(monkeypatch):
    seen_payloads = []

    def fake_llm(*args, **kwargs):
        seen_payloads.append((args[4], args[5][0]))
        return json.dumps({
            "advisor_reply": "对方语气偏忙，可以简洁说明周六时间。",
            "strategy": "回应",
            "confidence": 0.85,
            "intent": "确认时间",
            "facts": ["对方提到周六"],
            "unknowns": [],
            "candidates": [
                {"text": "周六下午三点行不行", "score": 90},
                {"text": "好呀，周六见", "score": 80},
                {"text": "那我先约周六下午", "score": 72},
            ],
            "memory_candidate": "群成员A 电话 [手机号] 周末不看消息",
        })

    monkeypatch.setattr(copilot, "llm_chat", fake_llm)
    out = copilot.copilot_turn(
        [("her", "周六见，电话 13900139000", "王小明")],
        "普通朋友；" + settings.PURSUIT_HINTS[3],
        "王小明平时周末不看工作消息，13900139000",
        api_key="test-key",
        is_group=True,
        known_names=["王小明"],
    )
    assert len(seen_payloads) == 1
    system_prompt, user_json = seen_payloads[0]
    assert "13900139000" not in user_json
    assert "王小明" not in user_json
    assert "高频捕捉情绪切入点" not in system_prompt
    assert out["memory_candidate"] == ""  # 含脱敏占位符的记忆候选必须被过滤
    assert len(out["candidates"]) == 3


def test_settings_profile_memories_persist_dedup_and_inject_into_context(monkeypatch, tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(settings, "_CONFIG", str(cfg))

    assert settings.add_profile_memory("付豪", "对方不吃辣", profile_key="wechat:fuhao") is True
    assert settings.add_profile_memory("付豪", "对方不吃辣", profile_key="wechat:fuhao") is False
    assert settings.add_profile_memory("付豪", "周末习惯早起", profile_key="wechat:fuhao") is True

    prof = settings.profile_of("付豪", profile_key="wechat:fuhao")
    assert prof["memories"] == ["对方不吃辣", "周末习惯早起"]
    ctx = settings.profile_context("付豪", profile_key="wechat:fuhao")
    assert "长期记忆要点：对方不吃辣 / 周末习惯早起" in ctx

    # 未传 memories 时 save_profile 保留已有记忆
    settings.save_profile("付豪", background="大学同学", profile_key="wechat:fuhao")
    assert settings.profile_of("付豪", profile_key="wechat:fuhao")["memories"] == ["对方不吃辣", "周末习惯早起"]

    settings.clear_profile("付豪", profile_key="wechat:fuhao")
    assert settings.profile_of("付豪", profile_key="wechat:fuhao")["memories"] == []


def test_engine_analyze_passes_redacted_extra_notes_in_both_paths(monkeypatch):
    normal_mock = Mock(return_value=json.dumps(["好的", "没问题", "周六见"]))
    fast_mock = Mock(return_value=json.dumps({
        "strategy": "回应",
        "candidates": [{"text": "好的", "score": 88}, {"text": "没问题", "score": 80}, {"text": "周六见", "score": 72}],
    }))
    monkeypatch.setattr(draft, "chat", normal_mock)
    monkeypatch.setattr(fast_strategy, "llm_chat", fast_mock)
    monkeypatch.setattr(engine, "_judge_llm", lambda *a, **k: {"answers": {}, "usage": {}})

    msgs = [("her", "周末有空吗")]
    notes = ["刚刚线下聊到他周六要赶车，手机 13811112222"]
    engine.analyze(msgs, "普通朋友", api_key="test-key", fast_mode=False, extra_notes=notes)
    engine.analyze(msgs, "普通朋友", api_key="test-key", fast_mode=True, extra_notes=notes)

    normal_user = normal_mock.call_args.args[5][0]
    fast_user = fast_mock.call_args.args[5][0]
    for payload in (normal_user, fast_user):
        assert "周六要赶车" in payload
        assert "13811112222" not in payload


def test_overlay_copilot_drawer_and_memory_confirmation_in_compact_mode(monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from app.overlay import Overlay

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(settings, "_CONFIG", str(cfg))

    qapp = QApplication.instance() or QApplication([])
    sent = []
    ov = Overlay(
        on_fill=lambda _: None,
        on_copilot_send=lambda title, text: sent.append((title, text)),
        archive_config=tmp_path / "no_archive.json",
        moect_root=tmp_path / "no_moect",
    )
    try:
        ov.win.resize(320, 700)
        ov.win.show()
        qapp.processEvents()

        # 默认收起，不挤占首屏
        assert ov.copilotCard.isHidden()
        assert ov.memoryBanner.isHidden()

        ov.set_chat("付豪")
        ov._toggle_copilot_card()
        qapp.processEvents()
        assert not ov.copilotCard.isHidden()

        ov.copilotInput.setText("刚得知他周末加班")
        ov._submit_copilot_message()
        assert sent == [("付豪", "刚得知他周末加班")]

        ov.show_copilot_reply("付豪", "刚得知他周末加班", "那改约下周会更体贴。", "最近周末经常加班")
        qapp.processEvents()
        assert not ov.memoryBanner.isHidden()
        assert "最近周末经常加班" in ov.memoryHintLabel.text()

        # 用户显式确认「存入记忆」后才持久化并隐藏提示条
        ov._confirm_pending_memory()
        qapp.processEvents()
        assert ov.memoryBanner.isHidden()
        assert "最近周末经常加班" in settings.profile_of("付豪", profile_key=ov.profile_key_of("付豪"))["memories"]
        assert "最近周末经常加班" in ov.inlineMemoriesEdit.toPlainText()

        # 320px 紧凑宽度下 4 个关系养成操作按钮不得超出窗口右边界
        win_right = ov.win.width()
        for btn in (ov.autoPersonaBtn, ov.togglePersonaBtn, ov.coachToggleBtn, ov.copilotToggleBtn):
            right = btn.mapTo(ov.win, btn.rect().bottomRight()).x()
            assert right <= win_right, f"{btn.text()} clipped at x={right} > {win_right}"
    finally:
        ov.shutdown()
