import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import settings
from app.overlay import Overlay
from app.qq_group import QQGroupPane
from app.wechat_moect import (
    MoectReader,
    _wal_checksum,
    compute_sqlcipher_page_mac,
    decrypt_sqlcipher_page,
    derive_sqlcipher_mac_key,
    parse_wal_incremental,
    parse_wechat_content,
)
from core import engine, fast_strategy


def _encrypt_sqlcipher_page(plain_page: bytes, pgno: int, raw_key: bytes, salt: bytes, iv: bytes) -> bytes:
    algo = algorithms.AES(raw_key)
    mac_key = derive_sqlcipher_mac_key(raw_key, salt)
    if pgno == 1:
        body_in = plain_page[16 : 4096 - 80]
        enc = Cipher(algo, modes.CBC(iv)).encryptor().update(body_in)
        prefix = salt + enc + iv
    else:
        body_in = plain_page[: 4096 - 80]
        enc = Cipher(algo, modes.CBC(iv)).encryptor().update(body_in)
        prefix = enc + iv
    mac = compute_sqlcipher_page_mac(prefix + b"\x00" * 64, pgno, mac_key)
    return prefix + mac


def test_wechat_moect_sqlcipher_hmac_wal_multishard_and_cache_cleanup(tmp_path):
    wxid, body = parse_wechat_content(1, "注意:\n明天八点答辩", is_group=True)
    assert wxid is None
    assert body == "注意:\n明天八点答辩"

    plain_db = tmp_path / "plain_sess.db"
    with contextlib.closing(sqlite3.connect(plain_db)) as db:
        db.execute("PRAGMA page_size=4096")
        db.execute("CREATE TABLE _init(x)")
        db.execute("DROP TABLE _init")
        db.commit()
    hdr_buf = bytearray(plain_db.read_bytes())
    hdr_buf[20] = 80
    plain_db.write_bytes(hdr_buf)
    with contextlib.closing(sqlite3.connect(plain_db)) as db:
        db.execute("VACUUM")
        db.execute("""CREATE TABLE SessionTable(
            username TEXT, unread_count INT, summary TEXT, last_timestamp INT,
            last_msg_locald_id INT, last_msg_sender TEXT, last_sender_display_name TEXT, is_hidden INT)""")
        db.execute("INSERT INTO SessionTable VALUES('wxid_friend', 0, 'old', 1700000001, 1, 'wxid_me_1', '本人昵称', 0)")
        db.commit()

    raw_plain = bytearray(plain_db.read_bytes())
    raw_key = bytes.fromhex("11" * 32)
    salt = bytes.fromhex("22" * 16)
    npages = len(raw_plain) // 4096

    arch = tmp_path / "archives" / "acc1"
    snap = arch / "snapshot_001"
    (snap / "message").mkdir(parents=True)
    storage = tmp_path / "wxid_me_1" / "db_storage"
    (storage / "session").mkdir(parents=True)
    (storage / "message").mkdir(parents=True)
    (arch / "keys.json").write_text(json.dumps({
        "_db_storage": str(storage),
        "session\\session.db": {"enc_key": raw_key.hex(), "salt": salt.hex()},
        "message\\message_0.db": {"enc_key": "", "salt": ""},
        "message\\message_1.db": {"enc_key": "", "salt": ""},
    }), encoding="utf-8")

    # Build multi-shard message_0.db (older history) + message_1.db (recent 50 msgs + a newly created conversation)
    tname_friend = "Msg_" + hashlib.md5(b"wxid_friend").hexdigest()
    tname_new = "Msg_" + hashlib.md5(b"wxid_brand_new").hexdigest()
    with contextlib.closing(sqlite3.connect(snap / "message" / "message_0.db")) as m0:
        m0.execute("CREATE TABLE Name2Id(user_name TEXT)")
        m0.execute("INSERT INTO Name2Id VALUES('wxid_me_1')")
        m0.execute("INSERT INTO Name2Id VALUES('wxid_friend')")
        m0.execute(f"""CREATE TABLE "{tname_friend}"(
            local_id INTEGER PRIMARY KEY, local_type INT, sort_seq INT, real_sender_id INT,
            create_time INT, status INT, WCDB_CT_message_content INT, message_content BLOB)""")
        m0.execute(f'INSERT INTO "{tname_friend}" VALUES(1, 1, 10, 2, 1690000000, 3, 0, ?)', ("第一条老分片消息".encode("utf-8"),))
        m0.commit()

    with contextlib.closing(sqlite3.connect(snap / "message" / "message_1.db")) as m1:
        m1.execute("CREATE TABLE Name2Id(user_name TEXT)")
        m1.execute("INSERT INTO Name2Id VALUES('wxid_me_1')")
        m1.execute("INSERT INTO Name2Id VALUES('wxid_friend')")
        m1.execute(f"""CREATE TABLE "{tname_friend}"(
            local_id INTEGER PRIMARY KEY, local_type INT, sort_seq INT, real_sender_id INT,
            create_time INT, status INT, WCDB_CT_message_content INT, message_content BLOB)""")
        for idx in range(1, 51):
            m1.execute(
                f'INSERT INTO "{tname_friend}" VALUES(?, 1, ?, ?, ?, 3, 0, ?)',
                (idx, 100 + idx, 1 if idx % 2 == 0 else 2, 1700000000 + idx, f"新分片消息_{idx}".encode("utf-8")),
            )
        m1.commit()

    enc_sess = storage / "session" / "session.db"
    enc_blob = bytearray()
    for p in range(1, npages + 1):
        enc_blob.extend(_encrypt_sqlcipher_page(bytes(raw_plain[(p - 1) * 4096 : p * 4096]), p, raw_key, salt, bytes([p]) * 16))
    enc_sess.write_bytes(enc_blob)

    # Tampered ciphertext must fail SQLCipher4 HMAC verification (P1-1)
    tampered = bytearray(enc_blob[:4096])
    tampered[24] ^= 0x55
    with pytest.raises(ValueError, match="HMAC"):
        decrypt_sqlcipher_page(bytes(tampered), 1, algorithms.AES(raw_key), mac_key=derive_sqlcipher_mac_key(raw_key, salt))

    reader = MoectReader(tmp_path)
    cache_dir = None
    try:
        convs1 = reader.list_conversations(5)
        cache_dir = reader.cache_dir
        assert cache_dir is not None and cache_dir.is_dir()
        assert len(convs1) == 1
        assert convs1[0]["display_name"] == "wxid_friend"

        # Initial 45-row read hits message_1.db only, yet build_relationship_dossier MUST still span message_0.db + message_1.db (P1-5)
        recent_45 = reader.read_messages("wxid_friend", 45)
        assert len(recent_45) == 45
        dossier = reader.build_relationship_dossier("wxid_friend", title="好友 · 微信私聊")
        assert dossier["total_messages"] == 51
        assert any("第一条老分片消息" in s for s in dossier["samples"])

        # Newly created conversation table added after initial _shard_meta scan must still be found in newest_shard (P1-5)
        with contextlib.closing(sqlite3.connect(snap / "message" / "message_1.db")) as m1:
            m1.execute("INSERT INTO Name2Id VALUES('wxid_brand_new')")
            m1.execute(f"""CREATE TABLE "{tname_new}"(
                local_id INTEGER PRIMARY KEY, local_type INT, sort_seq INT, real_sender_id INT,
                create_time INT, status INT, WCDB_CT_message_content INT, message_content BLOB)""")
            m1.execute(f'INSERT INTO "{tname_new}" VALUES(1, 1, 500, 3, 1700009999, 3, 0, ?)', ("刚建表的新会话消息".encode("utf-8"),))
            m1.commit()
        new_msgs = reader.read_messages("wxid_brand_new", 10)
        assert len(new_msgs) == 1 and new_msgs[0]["text"] == "刚建表的新会话消息"

        with contextlib.closing(sqlite3.connect(plain_db)) as db:
            db.execute("UPDATE SessionTable SET summary='wal_msg', last_timestamp=1700000099, last_msg_locald_id=9, last_msg_sender='wxid_friend', last_sender_display_name='好友备注'")
            db.commit()
        updated_plain = plain_db.read_bytes()
        new_npages = len(updated_plain) // 4096

        ws1, ws2 = 0xAABBCCDD, 0x11223344
        wal_hdr_24 = struct.pack(">IIIIII", 0x377F0682, 3007000, 4096, 1, ws1, ws2)
        s0, s1 = _wal_checksum(wal_hdr_24, "<", 0, 0)
        wal_buf = bytearray(wal_hdr_24 + struct.pack(">II", s0, s1))
        for p in range(1, new_npages + 1):
            ep = _encrypt_sqlcipher_page(updated_plain[(p - 1) * 4096 : p * 4096], p, raw_key, salt, bytes([p + 40]) * 16)
            dbsz = new_npages if p == new_npages else 0
            fhdr_8 = struct.pack(">II", p, dbsz)
            s0, s1 = _wal_checksum(fhdr_8, "<", s0, s1)
            s0, s1 = _wal_checksum(ep, "<", s0, s1)
            wal_buf.extend(fhdr_8 + struct.pack(">IIII", ws1, ws2, s0, s1) + ep)

        st1, _, _, reset1 = parse_wal_incremental(bytes(wal_buf), None)
        assert not reset1
        _, delta2, _, reset2 = parse_wal_incremental(bytes(wal_buf), st1)
        assert not reset2 and delta2 == {}

        Path(str(enc_sess) + "-wal").write_bytes(wal_buf)
        convs2 = reader.list_conversations(5)
        assert convs2[0]["summary"] == "wal_msg"
        assert convs2[0]["display_name"] == "好友备注"
    finally:
        reader.close()

    # Even when snapshot_001 exists, close() MUST unconditionally wipe transient plaintext cache dir (P1-4)
    assert cache_dir is not None and not cache_dir.exists()


def test_three_way_scene_routing_and_full_outbound_pii_redaction(monkeypatch):
    # Negation-safe romantic detection
    assert not fast_strategy.is_romantic_context("双方不是恋人，只是普通校友")
    assert not fast_strategy.is_romantic_context("普通朋友，非暧昧")
    assert not fast_strategy.is_romantic_context("non-romantic colleagues")
    assert fast_strategy.is_romantic_context("双方关系：暧昧 / 追求对象（攻略模式）")

    seen = {}

    def fake_llm_chat(api_type, base_url, api_key, model, system, user_turns, **kwargs):
        seen["system"] = system
        seen["raw_turn"] = user_turns[0]
        seen["payload"] = json.loads(user_turns[0])
        return json.dumps({
            "strategy": "回应",
            "confidence": 0.85,
            "intent": "群里确认集合安排",
            "facts": ["成员在核对集合时间"],
            "unknowns": [],
            "candidates": [
                {"text": "收到，我八点准时到", "score": 90},
                {"text": "好嘞马上出发", "score": 80},
                {"text": "等我五分钟", "score": 72},
            ],
        }, ensure_ascii=False)

    monkeypatch.setattr(fast_strategy, "llm_chat", fake_llm_chat)
    out = engine.analyze(
        [
            ("her", "把手机号 13800138000 发到 QQ群 98765432，或者加 wxid_secret_abc99", "王建国"),
            ("her", "[回复 王建国「收到」] @王建国 @李晓明 今晚集合", "陈志远", ["王建国", "李晓明"]),
        ],
        "微信群聊，群友日常交流",
        provider="deepseek",
        model="deepseek-chat",
        api_key="sk-test",
        reply_to="王建国",
        redact_sensitive=True,
        fast_mode=True,
        is_group=True,
        known_names=["王建国", "李晓明", "陈志远"],
    )
    assert "多人聊天群" in seen["system"]
    for leaked in ("13800138000", "98765432", "wxid_secret_abc99", "王建国", "李晓明", "陈志远"):
        assert leaked not in seen["raw_turn"]
    assert "群成员A" in seen["raw_turn"]
    assert out["reply_to"] == "王建国"
    assert len(out["candidates"]) == 3


def test_catalog_search_persona_cas_and_outbound_summary_redaction(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    qapp = QApplication.instance() or QApplication([])

    db_dir = tmp_path / "data"
    db_dir.mkdir(parents=True)
    db_file = db_dir / "archive.sqlite3"
    with contextlib.closing(sqlite3.connect(db_file)) as db:
        db.execute("CREATE TABLE contacts(uid TEXT PRIMARY KEY, uin TEXT, nickname TEXT, remark TEXT)")
        db.execute("CREATE TABLE conversations(account TEXT, kind TEXT, peer TEXT, peer_uin TEXT, title TEXT, count INT, last_ts INT)")
        db.execute("CREATE TABLE messages(id INT PRIMARY KEY, account TEXT, kind TEXT, peer TEXT, sender TEXT, sender_uin TEXT, sender_name TEXT, ts INT, text TEXT, revoked INT)")
        db.execute("INSERT INTO contacts VALUES('u_mentor','889900','张教授昵称','张导师')")
        db.execute("INSERT INTO conversations VALUES('10001','private','u_mentor','889900','',2,1700000500)")
        db.execute("INSERT INTO messages VALUES(1,'10001','private','u_mentor','u_mentor','889900','张导师',1700000400,'周报写完了吗，电话 13912345678',0)")
        db.execute("INSERT INTO messages VALUES(2,'10001','private','u_mentor','u_me','10001','我',1700000500,'张导师好，马上发您邮箱',0)")
        db.commit()

    qq_cfg = tmp_path / "qq_cfg.json"
    qq_cfg.write_text(json.dumps({"account": "10001"}), encoding="utf-8")
    moect_dir = tmp_path / "moect_isolated"

    app_cfg = tmp_path / "app_cfg.json"
    app_cfg.write_text(json.dumps({"relationship": "romantic partners"}), encoding="utf-8")
    monkeypatch.setattr(settings, "_CONFIG", str(app_cfg))

    title = "张导师 · QQ 私聊"
    assert not fast_strategy.is_romantic_context(settings.profile_context(title))

    pane = QQGroupPane(archive_config=qq_cfg, moect_root=moect_dir)
    try:
        pane._poll_qq_local_worker(pane._qq_db_stamp())
        qapp.processEvents()
        hits = pane.search_conversations("张教授昵称")
        assert hits and hits[0]["peer_uin"] == "889900"
        dossier = pane.build_relationship_dossier(title)
        assert dossier["total_messages"] == 2
        assert dossier["my_messages"] == 1
    finally:
        pane.shutdown()

    outbound_summary_turns = []

    def capture_summary_llm(*args, **kwargs):
        # args: (api_type, base_url, key, model, system, user_turns)
        outbound_summary_turns.append(args[5][0])
        return '```json\n{"relation":"老师 / 导师 / 上级前辈","background":"科研导师，主要沟通论文与周报","my_tone":"称呼老师，使用敬语您"}\n```'

    monkeypatch.setattr(fast_strategy, "llm_chat", capture_summary_llm)
    inferred = fast_strategy.summarize_relationship(
        dossier,
        relation_choices=settings.RELATION_TYPES,
        provider="deepseek",
        model="deepseek-chat",
        key="sk-test",
    )
    assert inferred["relation"] == "老师 / 导师 / 上级前辈"
    assert inferred["relation_valid"] is True
    # Outbound relationship summary payload MUST redact real name, nickname, remark, and mobile number by default (P0-1)
    assert len(outbound_summary_turns) == 1
    for secret_tok in ("张导师", "张教授昵称", "13912345678"):
        assert secret_tok not in outbound_summary_turns[0]

    # Same-name contacts isolated by profile_key & expected_rev CAS prevents stale overwrite (P1-14, P1-17)
    pk1 = "qq:10001:private:u_same_1"
    pk2 = "qq:10001:private:u_same_2"
    assert settings.save_profile("同名同学 · QQ 私聊", "一班班长", relation="同学 / 普通朋友", profile_key=pk1)
    assert settings.save_profile("同名同学 · QQ 私聊", "羽毛球球友", relation="铁哥们 / 闺蜜 / 室友", profile_key=pk2)
    assert settings.profile_of("同名同学 · QQ 私聊", profile_key=pk1)["background"] == "一班班长"
    assert settings.profile_of("同名同学 · QQ 私聊", profile_key=pk2)["background"] == "羽毛球球友"

    old_rev = settings.profile_rev("同名同学 · QQ 私聊", profile_key=pk1)
    assert settings.save_profile("同名同学 · QQ 私聊", "刚手动更新的说明", profile_key=pk1)
    assert settings.save_profile("同名同学 · QQ 私聊", "过期的AI覆盖", profile_key=pk1, expected_rev=old_rev) is False
    assert settings.profile_of("同名同学 · QQ 私聊", profile_key=pk1)["background"] == "刚手动更新的说明"

    fill_calls = []
    ov = Overlay(
        on_fill=lambda t: fill_calls.append(t),
        result_of=lambda _t: None,
        archive_config=qq_cfg,
        moect_root=moect_dir,
    )
    try:
        ov.qqGroup._ingest_qq_catalog_only([
            {"account": "10001", "kind": "private", "peer": "u_mentor", "peer_uin": "889900", "display_name": "张导师", "remark": "张导师", "nickname": "张教授昵称", "last_ts": 1700000500},
            {"account": "10001", "kind": "private", "peer": "u_assist", "peer_uin": "889901", "display_name": "张导师助理", "remark": "张导师助理", "nickname": "助理", "last_ts": 1700000600},
        ])
        ov.searchEdit.setText("张导师")
        assert ov.searchCard.isVisible() and ov.searchList.count() == 2
        assert ov.chatBox.count() == 2
        ov.platformFilter.setCurrentIndex(2)
        assert ov.searchList.count() == 1 and not ov.searchList.item(0).flags() & Qt.ItemIsEnabled
        assert ov.chatBox.count() == 0
        ov.platformFilter.setCurrentIndex(1)
        assert ov.searchList.count() == 2
        assert ov.chatBox.count() == 2
        ov.platformFilter.setCurrentIndex(0)
        assert ov.searchList.count() == 2
        assert ov.chatBox.count() == 2
        # Move selection to row 1 and verify catalog refresh preserves row 1 instead of snapping back to row 0 (P1-19)
        ov.searchList.setCurrentRow(1)
        ov._on_catalog_updated(2)
        assert ov.searchList.currentRow() == 1
        ov.searchList.setCurrentRow(0)
        assert ov._activate_selected_search_item(analyze_now=False)
        assert ov.current_chat() == title
        assert not ov.followCheck.isChecked()
        assert "非攻略" in ov.personaBadge.text()

        # Filling on an unbound archived chat must ONLY copy to clipboard and NEVER call blind HWND on_fill (P1-18)
        ov.show({"candidates": ["收到老师，马上发您"], "best_index": 0, "scores": [1.0]})
        ov._fill(0)
        assert fill_calls == []
        assert qapp.clipboard().text() == "收到老师，马上发您"

        ov._toggle_persona_card()
        ov.inlineRelationBox.setCurrentIndex(list(settings.RELATION_TYPES).index("老师 / 导师 / 上级前辈"))
        ov.inlineBackgroundEdit.setPlainText("科研导师")
        ov.inlineToneEdit.setText("礼貌简明")
        ov._save_inline_persona()
        assert "老师 / 导师" in ov.personaBadge.text()
        assert not fast_strategy.is_romantic_context(settings.profile_context(title))

        # Group profile_context with redact_sensitive=True must NOT expose raw group title (P0-2)
        grp_title = "秘密课题组群 · 微信群聊"
        assert "秘密课题组群" not in settings.profile_context(grp_title, redact_title=True)

        settings.save_profile(title, background="正在追求中", relation="暧昧 / 追求对象（攻略模式）")
        assert fast_strategy.is_romantic_context(settings.profile_context(title))

        # Corrupt config.json must raise ValueError instead of silently wiping user data (P1-20)
        app_cfg.write_text("{corrupt-json", encoding="utf-8")
        with pytest.raises(ValueError):
            settings.save_profile(title, background="不应覆盖损坏文件")
        assert app_cfg.read_text(encoding="utf-8") == "{corrupt-json"
    finally:
        ov.shutdown()
        ov.win.close()
