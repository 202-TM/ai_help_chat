# -*- coding: utf-8 -*-
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_audit_fixes_rescan_dpapi_url_policy_and_window_badges(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from app.qq_group import QQGroupPane
    from app import settings, shared_state
    from core.window_feed import choose_qq_window
    from services.qq_chat_archive import assistant

    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "cfg.json"))

    # 1. C-01: QQGroupPane.rescan_wechat_source() must not crash with AttributeError
    moect_root = tmp_path / "moect"
    pane = QQGroupPane(archive_config=tmp_path / "absent.json", moect_root=moect_root)
    try:
        assert pane.rescan_wechat_source() is False
        arch = moect_root / "archives" / "wx_demo"
        (arch / "snapshot_001" / "message").mkdir(parents=True)
        (arch / "keys.json").write_text("{}", encoding="utf-8")
        assert pane.rescan_wechat_source() is True
    finally:
        pane.shutdown()

    # 2. C-02: assistant.save_key encrypts on disk (no plaintext key in assistant.json) & blocks non-HTTPS/private URLs
    arc_root = tmp_path / "archive_svc"
    raw_secret = "sk-synthetic-secret-99887766"
    status = assistant.save_key(arc_root, raw_secret, model="deepseek-chat", base_url="https://api.deepseek.com/")
    assert status["has_key"] is True
    disk_raw = (arc_root / "data" / "assistant.json").read_text(encoding="utf-8")
    assert raw_secret not in disk_raw
    assert "key_dpapi" in json.loads(disk_raw)
    assert assistant.load_state(arc_root)["key"] == raw_secret

    monkeypatch.setenv("AI_HELP_CHAT_SHARED_STATE", str(arc_root / "data" / "assistant.json"))
    shared_state._CACHE.clear()
    assert shared_state.key_for_provider("deepseek") == raw_secret

    for bad_url in (
        "http://api.deepseek.com",
        "https://127.0.0.1/v1",
        "https://localhost:8080/v1",
        "https://192.168.1.10/v1",
        "https://169.254.169.254/latest",
    ):
        with pytest.raises(ValueError):
            assistant.validate_base_url(bad_url)

    # Redaction + owner perspective ("我") in assistant.generate
    rows = [
        {"ts": 1700000010, "sender": "u_peer", "sender_uin": "20002", "display_sender": "测试联系人乙", "text": "我的号码 13800138000"},
        {"ts": 1700000020, "sender": "u_owner", "sender_uin": "10001", "display_sender": "本人昵称", "text": "收到"},
    ]
    seen_prompt = {}

    def fake_chat(_state, sys_prompt, usr_prompt):
        seen_prompt["sys"] = sys_prompt
        seen_prompt["usr"] = usr_prompt
        return '{"candidates":["好嘞","没问题","收到"]}'

    assistant.save_scope(arc_root, {
        "kind": "private", "peer": "u_peer", "name": "测试联系人乙",
        "date_from": "2023-11-14", "date_to": "2023-11-16", "relation": "测试联系人乙是同组同学",
    })

    class DummyStore:
        def messages(self, **_kw):
            return rows

    cands = assistant.generate(DummyStore(), {"account": "10001", "owner_uid": "u_owner"}, arc_root, chat_fn=fake_chat)
    assert len(cands) == 3
    assert "13800138000" not in seen_prompt["usr"]
    assert "测试联系人乙" not in seen_prompt["usr"]
    assert "] 我: 收到" in seen_prompt["usr"]

    # 3. M-04: QQ standalone group window with member count / unread suffix matches cleanly
    grp_meta = {"platform": "qq", "account": "10001", "kind": "group", "peer": "556677", "display_name": "算法讨论组"}
    win_with_count = {"hwnd": 101, "pid": 202, "exe": "QQ.exe", "title": "算法讨论组 (42)", "minimized": False}
    assert choose_qq_window(grp_meta, [grp_meta], [win_with_count]) == win_with_count


def test_unified_agent_chat_db_fts5_recall_and_mcp_server(tmp_path):
    from core.chat_db import AgentChatDB
    from tools.chat_db_mcp import handle_mcp_request

    qq_dir = tmp_path / "qq_arch"
    (qq_dir / "data").mkdir(parents=True)
    qq_cfg = qq_dir / "config.json"
    qq_cfg.write_text(json.dumps({"account": "10001", "owner_uid": "u_me"}), encoding="utf-8")
    with closing(sqlite3.connect(qq_dir / "data" / "archive.sqlite3")) as qdb:
        qdb.executescript(
            """
            CREATE TABLE contacts(uid TEXT PRIMARY KEY, uin TEXT, nickname TEXT, remark TEXT);
            CREATE TABLE conversations(account TEXT, kind TEXT, peer TEXT, peer_uin TEXT, title TEXT, count INT, last_ts INT);
            CREATE TABLE messages(id INT PRIMARY KEY, account TEXT, kind TEXT, peer TEXT, sender TEXT, sender_uin TEXT, sender_name TEXT, ts INT, text TEXT, revoked INT, last_seen REAL);
            INSERT INTO contacts VALUES('u_friend', '20002', '球友昵称', '羽毛球搭档');
            INSERT INTO conversations VALUES('10001', 'private', 'u_friend', '20002', '', 40, 1700009000);
            """
        )
        qdb.execute(
            "INSERT INTO messages VALUES(1,'10001','private','u_friend','u_friend','20002','羽毛球搭档',1700000100,'下周三晚上七点在阿尔法球馆三号场打球',0,1700000100.0)"
        )
        for idx in range(2, 35):
            qdb.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (idx, "10001", "private", "u_friend", "u_me" if idx % 2 == 0 else "u_friend",
                 "10001" if idx % 2 == 0 else "20002", "我", 1700000100 + idx * 10, f"日常闲聊第{idx}句", 0, 1700000200.0),
            )
        qdb.commit()

    idx_path = tmp_path / "agent_index.sqlite3"
    with closing(AgentChatDB(idx_path)) as db:
        sync_res = db.sync_qq_archive(qq_cfg)
        assert sync_res["ok"] is True and sync_res["indexed"] == 34
        # Incremental watermark: second sync does 0 redundant writes
        assert db.sync_qq_archive(qq_cfg)["indexed"] == 0

        # Trigram FTS5 search (>=3 chars) + short 2-char search
        hits_fts = db.search_messages("阿尔法球馆")
        assert len(hits_fts) == 1 and "三号场" in hits_fts[0]["text"]
        hits_short = db.search_messages("三号")
        assert len(hits_short) == 1

        conv_id = hits_fts[0]["conv_id"]
        around = db.get_context_around(conv_id, 1700000100, window=2)
        assert len(around) >= 3 and around[0]["ts"] == 1700000100

        # Automatic historical recall surfaces message #1 when recent message mentions "阿尔法球馆"
        recalled = db.recall_relevant_history(conv_id, [("her", "对了上次说的阿尔法球馆是几点来着")])
        assert any("三号场" in r["text"] for r in recalled)

        # Verify JSON-RPC 2.0 MCP server protocol handlers
        init_resp = handle_mcp_request(db, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init_resp["result"]["serverInfo"]["name"] == "ai-help-chat-db"
        tools_resp = handle_mcp_request(db, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        assert {"chat_sync_index", "chat_list_conversations", "chat_get_messages", "chat_search_messages", "chat_get_context_around"} <= tool_names

        call_resp = handle_mcp_request(db, {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "chat_search_messages", "arguments": {"query": "阿尔法球馆"}},
        })
        assert call_resp["result"]["isError"] is False
        parsed = json.loads(call_resp["result"]["content"][0]["text"])
        assert len(parsed["matches"]) == 1


def test_adjustable_context_up_to_500_and_copilot_memory_flow(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QDate
    from app import settings
    from app.overlay import Overlay
    from core import copilot, engine, fast_strategy

    _app = QApplication.instance() or QApplication([])
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(settings, "_CONFIG", str(cfg_file))

    # 1. Context limit scales up to 500 globally and per-session
    settings.save("friends", 220)
    assert settings.context() == 220
    pkey = "qq:10001:private:u_long"
    settings.save_session_reply(pkey, "manual", 320)
    assert settings.session_context(pkey) == 320

    # 2. Verify SQLite local fetch + engine fast_mode pass >60 (e.g., 180) messages without truncating to 45/60
    qq_dir = tmp_path / "qq"
    (qq_dir / "data").mkdir(parents=True)
    qq_cfg = qq_dir / "config.json"
    qq_cfg.write_text(json.dumps({"account": "10001"}), encoding="utf-8")
    with closing(sqlite3.connect(qq_dir / "data" / "archive.sqlite3")) as qdb:
        qdb.executescript(
            """
            CREATE TABLE contacts(uid TEXT PRIMARY KEY, uin TEXT, nickname TEXT, remark TEXT);
            CREATE TABLE conversations(account TEXT, kind TEXT, peer TEXT, peer_uin TEXT, title TEXT, count INT, last_ts INT);
            CREATE TABLE messages(id INT PRIMARY KEY, account TEXT, kind TEXT, peer TEXT, sender TEXT, sender_uin TEXT, sender_name TEXT, ts INT, text TEXT, revoked INT);
            INSERT INTO contacts VALUES('u_long', '30003', '长对话好友', '长对话好友');
            INSERT INTO conversations VALUES('10001', 'private', 'u_long', '30003', '', 180, 1767260000);
            """
        )
        for i in range(1, 181):
            qdb.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,0)",
                (i, "10001", "private", "u_long", "u_long" if i % 2 else "u_me",
                 "30003" if i % 2 else "10001", "长对话好友", 1767225600 + i * 10, f"消息记录_{i}"),
            )
        qdb.commit()

    copilot_calls = []
    ov = Overlay(
        on_fill=lambda _t: None,
        result_of=lambda _t: None,
        on_copilot_send=lambda title, txt: copilot_calls.append((title, txt)),
        archive_config=qq_cfg,
        moect_root=tmp_path / "moect",
    )
    try:
        title = "长对话好友 · QQ 私聊"
        ov.qqGroup._ingest_qq_catalog_only([{
            "account": "10001", "kind": "private", "peer": "u_long", "peer_uin": "30003",
            "display_name": "长对话好友", "remark": "长对话好友", "nickname": "长对话好友", "last_ts": 1767260000,
        }])
        ov.select_chat(title)
        ov.inlineContextBox.setText("180")
        ov._apply_inline_context()
        assert settings.session_context(pkey) == 180
        assert not settings.history_recall_enabled(pkey)
        ov.recallCheck.click()
        assert settings.history_recall_enabled(pkey)
        assert not settings.history_recall_enabled("qq:10002:private:u_long")
        ov.recallCheck.click()
        assert not settings.history_recall_enabled(pkey)
        assert settings.session_context(pkey) == 180

        ov.qqGroup.dateFrom.setDate(QDate(2026, 1, 1))
        ov.qqGroup.dateTo.setDate(QDate(2026, 1, 2))
        ov.qqGroup._range_bounds = (1767225600, 1767312000)
        ov.qqGroup._scope_ready = True
        ov.qqGroup._fetch_qq_local_msgs_worker(title, "private", "u_long", False, {
            "scope": ov.qqGroup._scope_revision, "last": None, "dates": ov.qqGroup._range_bounds, "listen_from": None,
        })
        _app.processEvents()
        rows = ov.qqGroup.transcript_for(title)
        assert len(rows) == 180

        seen_fast = {}

        def fake_fast_llm(_api, _base, _key, _model, _sys, turns, **_kw):
            seen_fast["payload"] = json.loads(turns[0])
            return json.dumps({
                "strategy": "回应",
                "confidence": 0.9,
                "intent": "核对实验安排",
                "facts": ["共有180条上下文"],
                "unknowns": [],
                "candidates": [{"text": "没问题", "score": 90}, {"text": "收到", "score": 80}, {"text": "好嘞", "score": 70}],
            }, ensure_ascii=False)

        monkeypatch.setattr(fast_strategy, "llm_chat", fake_fast_llm)
        res = engine.analyze(
            rows,
            settings.profile_context(title, profile_key=pkey),
            context=180,
            provider="deepseek",
            model="deepseek-chat",
            api_key="sk-test",
            fast_mode=True,
            extra_notes=["昨天线下已经给过实验数据"],
            user_goal="确认时间", user_draft="明天见",
            recalled_history=[{"text": "实验安排 13800138000", "mine": True}],
        )
        assert len(seen_fast["payload"]["transcript"]) == 180
        assert seen_fast["payload"]["user_chat_goal"] == "确认时间"
        assert seen_fast["payload"]["user_draft_to_improve"] == "明天见"
        assert "13800138000" not in seen_fast["payload"]["earlier_related_history"][0]["text"]
        assert "昨天线下已经给过实验数据" in seen_fast["payload"]["user_supplementary_notes"][0]
        ov.show(res)
        assert "90%" in ov.tension.text()

        # 3. Copilot conversational turn + PII redaction + accepting extracted long-term memory
        seen_copilot = {}

        def fake_copilot_llm(_api, _base, _key, _model, _sys, turns, **_kw):
            seen_copilot["raw"] = turns[0]
            seen_copilot["payload"] = json.loads(turns[0])
            return json.dumps({
                "advisor_reply": "明白，既然他是同实验室师兄且周五组会，直接问他要不要先对一下PPT最稳妥。",
                "strategy": "推进",
                "confidence": 0.88,
                "intent": "配合周五组会节奏推进",
                "facts": ["对方是同实验室师兄"],
                "unknowns": [],
                "candidates": [
                    {"text": "师兄，周五组会前咱们要不要先对一下那几页实验图表", "score": 92},
                    {"text": "好嘞师兄，数据我已经跑完了，你看啥时候方便发你过目", "score": 82},
                    {"text": "收到，我先把图表整理好发你", "score": 74},
                ],
                "memory_candidate": "同实验室师兄，周五固定开组会",
            }, ensure_ascii=False)

        monkeypatch.setattr(copilot, "llm_chat", fake_copilot_llm)
        c_out = copilot.copilot_turn(
            rows[-30:],
            settings.profile_context(title, profile_key=pkey),
            "补充一下：他是我同实验室师兄（手机 13900001111），每周五固定开组会",
            current_candidates=res["candidates"],
            provider="deepseek",
            model="deepseek-chat",
            api_key="sk-test",
            known_names=["长对话好友"],
        )
        assert "13900001111" not in seen_copilot["raw"]
        assert "长对话好友" not in seen_copilot["raw"]
        assert "同实验室师兄" in c_out["memory_candidate"]
        assert len(c_out["candidates"]) == 3

        ov.append_copilot_reply(title, c_out["advisor_reply"], c_out["memory_candidate"])
        assert not ov.memoryBanner.isHidden()
        ov._accept_pending_memory()
        prof_after = settings.profile_of(title, profile_key=pkey)
        assert "同实验室师兄，周五固定开组会" in prof_after["memories"]
        assert "同实验室师兄，周五固定开组会" in settings.profile_context(title, profile_key=pkey)
    finally:
        ov.shutdown()
        ov.win.close()


def test_wechat_card_unpacking_decompress_visibility_and_account_consolidation(tmp_path):
    from contextlib import closing
    from app.wechat_moect import _DECOMPRESS_ERR, _ZSTD_MISSING_ERR, parse_wechat_content
    from core.chat_db import AgentChatDB

    # 1. Decompression / missing-zstandard errors on type=49 must NEVER be disguised as '[卡片消息]'
    _, err_body = parse_wechat_content((57 << 32) | 49, _ZSTD_MISSING_ERR, is_group=False)
    assert err_body == _ZSTD_MISSING_ERR
    _, err_body2 = parse_wechat_content((57 << 32) | 49, _DECOMPRESS_ERR, is_group=False)
    assert err_body2 == _DECOMPRESS_ERR

    # 2. WeChat 4.x merged forward with embedded <?xml?> inside <msg> unpacks <recorditem>
    merged_xml = (
        '<msg><?xml version="1.0"?>\n<appmsg><title>群聊的聊天记录</title><type>19</type>'
        '<recorditem>&lt;recordinfo&gt;&lt;datalist&gt;'
        '&lt;dataitem&gt;&lt;sourcename&gt;甲&lt;/sourcename&gt;&lt;datadesc&gt;第一条论点&lt;/datadesc&gt;&lt;/dataitem&gt;'
        '&lt;dataitem&gt;&lt;sourcename&gt;乙&lt;/sourcename&gt;&lt;datadesc&gt;第二条反驳&lt;/datadesc&gt;&lt;/dataitem&gt;'
        '&lt;/datalist&gt;&lt;/recordinfo&gt;</recorditem></appmsg></msg>'
    )
    _, merged_out = parse_wechat_content((19 << 32) | 49, merged_xml, is_group=False)
    assert "[合并转发: 群聊的聊天记录]" in merged_out
    assert "甲: 第一条论点" in merged_out
    assert "乙: 第二条反驳" in merged_out

    # 3. WeChat Channels (sub=51) extracts finderFeed instead of placeholder title
    finder_xml = (
        '<msg><appmsg><title>当前版本不支持展示该内容，请升级至最新版本。</title><type>51</type>'
        '<finderFeed><nickname>科普作者</nickname><desc>建构主义与可证伪性</desc></finderFeed></appmsg></msg>'
    )
    _, finder_out = parse_wechat_content((51 << 32) | 49, finder_xml, is_group=False)
    assert finder_out == "[视频号: @科普作者: 建构主义与可证伪性]"

    # 4. Split-brain WeChat account rows (legacy archive hash vs canonical account_prefix) consolidate cleanly
    with closing(AgentChatDB(tmp_path / "idx.sqlite3")) as db:
        db.ingest_messages(
            {"platform": "wechat", "account": "53084d2db", "kind": "private", "peer": "wxid_peer1", "display_name": "好友A"},
            [{"id": "m1", "ts": 1700000100, "mine": False, "sender": "好友A", "text": "旧账号前缀下的历史消息"}],
        )
        db.upsert_conversations("wechat", "wxid_owner_8c88", [{
            "account": "wxid_owner_8c88", "kind": "private", "peer": "wxid_peer1",
            "display_name": "好友A", "summary": "最新摘要预览", "last_ts": 1700000200,
        }])
        db._merge_legacy_wechat_account("wxid_owner_8c88", "53084d2db")
        convs = db.list_conversations("好友A", platform="wechat")
        assert len(convs) == 1
        assert convs[0]["conv_id"] == "wechat:wxid_owner_8c88:private:wxid_peer1"
        assert convs[0]["msg_count"] == 1
        assert convs[0]["summary"] == "最新摘要预览"
        msgs = db.get_messages(platform="wechat", peer="wxid_peer1")
        assert len(msgs["messages"]) == 1
        assert "旧账号前缀" in msgs["messages"][0]["text"]


def test_qq_on_demand_backfill_and_uin_resolution(tmp_path):
    from core.chat_db import AgentChatDB

    qq_dir = tmp_path / "qq_backfill"
    (qq_dir / "data").mkdir(parents=True)
    qq_cfg = qq_dir / "config.json"
    qq_cfg.write_text(json.dumps({"account": "10001"}), encoding="utf-8")
    with closing(sqlite3.connect(qq_dir / "data" / "archive.sqlite3")) as qdb:
        qdb.executescript(
            """
            CREATE TABLE contacts(uid TEXT PRIMARY KEY, uin TEXT, nickname TEXT, remark TEXT);
            CREATE TABLE conversations(account TEXT, kind TEXT, peer TEXT, peer_uin TEXT, title TEXT, count INT, last_ts INT);
            CREATE TABLE messages(id INT PRIMARY KEY, account TEXT, kind TEXT, peer TEXT, sender TEXT, sender_uin TEXT, sender_name TEXT, ts INT, text TEXT, revoked INT, last_seen REAL);
            INSERT INTO contacts VALUES('u_old', '20003', '测试同学乙', '');
            INSERT INTO conversations VALUES('10001', 'private', 'u_old', '20003', '', 1, 1700000010);
            INSERT INTO conversations VALUES('10001', 'group', '999', '999', '活跃群', 10, 1700000900);
            INSERT INTO messages VALUES(1, '10001', 'private', 'u_old', '20003', '20003', '', 1700000010, '超早期未进热窗口消息', 0, 1700000010.0);
            """
        )
        for idx in range(2, 12):
            qdb.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,0,1700000500.0)",
                (idx, "10001", "group", "999", "u_other", "888", "群友", 1700000100 + idx, f"群消息{idx}"),
            )
        qdb.commit()

    with closing(AgentChatDB(tmp_path / "idx_backfill.sqlite3")) as db:
        db.sync_qq_archive(qq_cfg, batch_limit=5)
        res = db.get_messages(platform="qq", peer="20003", sync_live=False)
        assert res["count"] == 1
        assert res["messages"][0]["text"] == "超早期未进热窗口消息"
        assert res["messages"][0]["sender"] == "测试同学乙"

    with closing(AgentChatDB(tmp_path / "scoped.sqlite3")) as db:
        result = db.sync_qq_archive(qq_cfg, qq_peers=["20003"], batch_limit=5)
        assert result["indexed"] == 1
        assert [r["peer"] for r in db.list_conversations()] == ["u_old"]
        assert db.resolve_conv_id(platform="wechat", peer="u_old") is None
        assert db.resolve_conv_id(kind="group", peer="u_old") is None
        assert db.sync_qq_archive(qq_cfg, qq_peers=["20003"])["indexed"] == 0
        assert db.sync_qq_archive(qq_cfg, batch_limit=5)["indexed"] == 5

        assert db.sync_all(qq_peers=["20003"])["wechat"]["skipped"]
        with pytest.raises(ValueError):
            db.sync_all(qq_peers=[" "])
        with pytest.raises(ValueError):
            db.sync_all(platform="wechat", qq_peers=["20003"])
