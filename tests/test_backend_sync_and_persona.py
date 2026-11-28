import contextlib
import json
import os
from pathlib import Path
import sqlite3
import struct
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import settings
from app.overlay import Overlay
from app.qq_group import QQGroupPane
from app.wechat_moect import MoectReader, _wal_checksum, parse_wal_incremental, parse_wechat_content
from core import engine, fast_strategy


def _encrypt_sqlcipher_page(plain_page: bytes, pgno: int, raw_key: bytes, salt: bytes, iv: bytes) -> bytes:
    algo = algorithms.AES(raw_key)
    if pgno == 1:
        body_in = plain_page[16 : 4096 - 80]
        enc = Cipher(algo, modes.CBC(iv)).encryptor().update(body_in)
        return salt + enc + iv + b"\x00" * 64
    body_in = plain_page[: 4096 - 80]
    enc = Cipher(algo, modes.CBC(iv)).encryptor().update(body_in)
    return enc + iv + b"\x00" * 64


def test_wechat_moect_sqlcipher_wal_and_chinese_colon_guard(tmp_path):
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
    storage = tmp_path / "wxid_me_1" / "db_storage"
    (storage / "session").mkdir(parents=True)
    arch.mkdir(parents=True)
    (arch / "keys.json").write_text(json.dumps({
        "_db_storage": str(storage),
        "session\\session.db": {"enc_key": raw_key.hex(), "salt": salt.hex()},
    }), encoding="utf-8")

    enc_sess = storage / "session" / "session.db"
    enc_blob = bytearray()
    for p in range(1, npages + 1):
        enc_blob.extend(_encrypt_sqlcipher_page(bytes(raw_plain[(p - 1) * 4096 : p * 4096]), p, raw_key, salt, bytes([p]) * 16))
    enc_sess.write_bytes(enc_blob)

    reader = MoectReader(tmp_path)
    try:
        convs1 = reader.list_conversations(5)
        assert len(convs1) == 1
        assert convs1[0]["display_name"] == "wxid_friend"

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


def test_three_way_scene_routing_and_pii_redaction_in_fast_mode(monkeypatch):
    seen = {}

    def fake_llm_chat(api_type, base_url, api_key, model, system, user_turns, **kwargs):
        seen["system"] = system
        seen["payload"] = json.loads(user_turns[0])
        return json.dumps({
            "strategy": "礼貌周全",
            "confidence": 0.85,
            "intent": "询问实验进度",
            "facts": ["导师询问实验进展"],
            "unknowns": [],
            "candidates": [
                {"text": "老师好，数据今晚整理完发您", "score": 90},
                {"text": "正在跑最后一组实验，稍后汇报", "score": 80},
                {"text": "收到老师，马上核对", "score": 72},
            ],
        }, ensure_ascii=False)

    monkeypatch.setattr(fast_strategy, "llm_chat", fake_llm_chat)
    out = engine.analyze(
        [("her", "把手机号 13800138000 登记一下并汇报进度")],
        "双方真实关系：老师 / 导师 / 上级前辈（非恋爱攻略场景）",
        provider="deepseek",
        model="deepseek-flash",
        api_key="sk-test",
        redact_sensitive=True,
        fast_mode=True,
        is_group=False,
    )
    assert "绝非恋爱攻略对象" in seen["system"]
    assert "13800138000" not in json.dumps(seen["payload"], ensure_ascii=False)
    assert len(out["candidates"]) == 3
    assert out["strategy_decision"]["strategy"] == "礼貌周全"


def test_catalog_search_and_inline_persona_and_auto_relationship_summary(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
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
        db.execute("INSERT INTO messages VALUES(1,'10001','private','u_mentor','u_mentor','889900','张导师',1700000400,'周报写完了吗',0)")
        db.execute("INSERT INTO messages VALUES(2,'10001','private','u_mentor','u_me','10001','我',1700000500,'老师马上发您邮箱',0)")
        db.commit()

    qq_cfg = tmp_path / "qq_cfg.json"
    qq_cfg.write_text(json.dumps({"account": "10001"}), encoding="utf-8")

    app_cfg = tmp_path / "app_cfg.json"
    app_cfg.write_text(json.dumps({"relationship": "romantic partners"}), encoding="utf-8")
    monkeypatch.setattr(settings, "_CONFIG", str(app_cfg))

    # Even if legacy global config said 'romantic partners', archived private chats default to non-romantic!
    title = "张导师 · QQ 私聊"
    assert not fast_strategy.is_romantic_context(settings.profile_context(title))

    pane = QQGroupPane(archive_config=qq_cfg)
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

    monkeypatch.setattr(
        fast_strategy,
        "llm_chat",
        lambda *a, **k: '```json\n{"relation":"老师 / 导师 / 上级前辈","background":"科研导师，主要沟通论文与周报","my_tone":"称呼老师，使用敬语您"}\n```',
    )
    inferred = fast_strategy.summarize_relationship(
        dossier,
        relation_choices=settings.RELATION_TYPES,
        provider="deepseek",
        model="deepseek-flash",
        key="sk-test",
    )
    assert inferred["relation"] == "老师 / 导师 / 上级前辈"

    ov = Overlay(on_fill=lambda _t: None, result_of=lambda _t: None)
    try:
        ov.qqGroup._meta_by_title[title] = {
            "platform": "qq", "kind": "private", "peer": "u_mentor", "peer_uin": "889900",
            "display_name": "张导师", "remark": "张导师", "nickname": "张教授昵称",
            "last_ts": 1700000500,
        }
        ov.searchEdit.setText("889900")
        assert ov.searchCard.isVisible()
        assert ov._activate_selected_search_item(analyze_now=False)
        assert ov.current_chat() == title
        assert not ov.followCheck.isChecked()
        assert "非攻略" in ov.personaBadge.text()

        ov._toggle_persona_card()
        ov.inlineRelationBox.setCurrentIndex(list(settings.RELATION_TYPES).index("老师 / 导师 / 上级前辈"))
        ov.inlineBackgroundEdit.setPlainText("科研导师")
        ov.inlineToneEdit.setText("礼貌简明")
        ov._save_inline_persona()
        assert "老师 / 导师" in ov.personaBadge.text()
        assert not fast_strategy.is_romantic_context(settings.profile_context(title))

        settings.save_profile(title, background="正在追求中", relation="暧昧 / 追求对象（攻略模式）")
        assert fast_strategy.is_romantic_context(settings.profile_context(title))
    finally:
        ov.shutdown()
        ov.win.close()
