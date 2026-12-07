from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from app import settings
from app.qq_group import QQGroupPane
from app.wechat_moect import MoectReader


def test_snapshot_only_messages_are_discoverable_without_session_database(tmp_path):
    archive = tmp_path / "archives" / "example"
    message_dir = archive / "snapshot_001" / "message"
    message_dir.mkdir(parents=True)
    (archive / "keys.json").write_text("{}", encoding="utf-8")
    peer = "example_peer"
    table = "Msg_" + hashlib.md5(peer.encode()).hexdigest()
    with closing(sqlite3.connect(message_dir / "message_0.db")) as database:
        database.execute("CREATE TABLE Name2Id(user_name TEXT)")
        database.execute("INSERT INTO Name2Id VALUES(?)", (peer,))
        database.execute(f'CREATE TABLE "{table}"(local_id INTEGER)')
        database.commit()
    with closing(MoectReader(tmp_path)) as reader:
        assert reader.configured
        conversations = reader.list_conversations(include_snapshot_tables=True)
        assert [conversation["peer"] for conversation in conversations] == [peer]


def test_active_wechat_fetch_is_retried_after_transient_failure(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        conversation = {
            "account": "example", "kind": "private", "peer": "peer",
            "display_name": "Example", "last_message_id": "10:1",
            "last_ts": 10, "from_other": True,
        }
        pane._on_moect_conversations([conversation])
        title = next(iter(pane._meta_by_title))
        pane._active_title = title
        pane._scope_ready = True
        pane._range_bounds = (0, 100)
        pane._cached_msgs[title] = [{"id": "old", "text": "old message"}]
        pane._on_moect_messages(title, None, True, "10:1")
        requests = []
        monkeypatch.setattr(pane, "_fetch_conversation_messages", lambda title, **kwargs: requests.append((title, kwargs)))
        monkeypatch.setattr(MoectReader, "configured", property(lambda reader: True))
        monkeypatch.setattr(pane._moect_pool, "submit", lambda *args: None)
        pane.refresh()
        assert requests == [(title, {"incoming": True})]
        requests.clear()
        pane._fetching_titles.add(title)
        pane.refresh()
        assert requests == []
        pane._fetching_titles.discard(title)
        pane._on_moect_messages(title, [], False, "10:1")
        requests.clear()
        pane.refresh()
        assert requests == []
        assert title not in pane._failed_fetches
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_active_offline_qq_fetch_retries_without_another_database_write(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    (tmp_path / "config.json").write_text(json.dumps({"account": "101"}), encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "archive.sqlite3").touch()
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        conversation = {
            "account": "101", "kind": "private", "peer": "peer", "peer_uin": "202",
            "display_name": "Example", "last_message_id": 2, "last_ts": 10,
            "last_sender_uin": "202", "sync_token": "2:0",
        }
        pane._ingest_qq_rows_with_latest([conversation])
        title = next(iter(pane._meta_by_title))
        pane._active_title = title
        pane._scope_ready = True
        pane._range_bounds = (0, 100)
        pane._cached_msgs[title] = [{"id": 1, "text": "old message"}]
        pane._on_qq_local_messages(title, None, True, 2)
        stamp = pane._qq_db_stamp()
        pane._qq_local_stamp = stamp
        requests = []
        monkeypatch.setattr(pane, "_fetch_conversation_messages", lambda title, **kwargs: requests.append((title, kwargs)))
        pane.refresh()
        assert requests == [(title, {"incoming": True})]
        requests.clear()
        pane._fetching_titles.add(title)
        pane.refresh()
        assert requests == []
        pane._fetching_titles.discard(title)
        pane._on_qq_local_messages(title, [], False, 2)
        requests.clear()
        pane.refresh()
        assert requests == []
        assert title not in pane._failed_fetches
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_selecting_a_conversation_does_not_read_messages_before_pull(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        pane._on_moect_conversations([{
            "account": "example", "kind": "private", "peer": "peer",
            "display_name": "Example", "last_message_id": "10:1",
            "last_ts": 10, "from_other": True,
        }])
        title = next(iter(pane._meta_by_title))
        calls = []
        monkeypatch.setattr(pane, "_fetch_conversation_messages",
                            lambda title, **kwargs: calls.append((title, kwargs)))
        pane.set_active_chat(title)
        assert calls == []
        assert pane.messages is None
        pane.pull_selected()
        assert calls == [(title, {})]
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_selected_conversation_range_uses_latest_available_message(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "settings.json"))
    monkeypatch.setattr(settings, "range_days", lambda: 2)
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        title = "Example"
        latest = datetime(2026, 12, 3, 13, 27, tzinfo=timezone(timedelta(hours=8)))
        pane._meta_by_title[title] = {
            "platform": "qq", "account": "example", "kind": "private", "peer": "peer",
            "display_name": title, "last_ts": int(latest.timestamp()),
        }
        pane.set_active_chat(title)
        assert pane.dateFrom.date() == QDate(2026, 12, 2)
        assert pane.dateTo.date() == QDate(2026, 12, 3)
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_restored_empty_range_moves_to_latest_available_message(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "settings.json"))
    monkeypatch.setattr(settings, "range_days", lambda: 2)
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        title = "Example"
        latest = datetime(2026, 12, 3, 13, 27, tzinfo=timezone(timedelta(hours=8)))
        pane._meta_by_title[title] = {
            "platform": "qq", "account": "example", "kind": "private", "peer": "peer",
            "display_name": title, "last_ts": int(latest.timestamp()),
        }
        pane._active_title = title
        pane.dateFrom.setDate(QDate(2026, 12, 5))
        pane.dateTo.setDate(QDate(2026, 12, 6))
        assert pane.align_restored_range(title)
        assert pane.dateFrom.date() == QDate(2026, 12, 2)
        assert pane.dateTo.date() == QDate(2026, 12, 3)
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_history_sync_reads_local_archive_without_prior_pull(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, "_CONFIG", str(tmp_path / "settings.json"))
    (tmp_path / "config.json").write_text(json.dumps({"account": "101"}), encoding="utf-8")
    (tmp_path / "data").mkdir()
    with closing(sqlite3.connect(tmp_path / "data" / "archive.sqlite3")) as database:
        database.execute(
            "CREATE TABLE messages(id INTEGER PRIMARY KEY, account TEXT, kind TEXT, peer TEXT, "
            "sender TEXT, sender_uin TEXT, sender_name TEXT, ts INTEGER, text TEXT, "
            "revoked INTEGER, segments TEXT)"
        )
        database.execute(
            "INSERT INTO messages VALUES(1,?,?,?,?,?,?,?,?,?,?)",
            ("101", "private", "friend", "friend", "202", "Friend", 1796270549,
             "archive message", 0, "[]"),
        )
        database.commit()
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        title = "Example"
        pane._meta_by_title[title] = {
            "platform": "qq", "account": "101", "kind": "private", "peer": "friend",
            "display_name": title, "last_ts": 1796270549,
        }
        packet = pane.history_packet(title, "qq")
        assert [row["text"] for row in packet["messages"]] == ["archive message"]
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_catalog_polling_does_not_read_message_summaries(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        seen = {}

        def fake_list(self, limit=25, **kwargs):
            seen.update(kwargs)
            return []

        monkeypatch.setattr(MoectReader, "list_conversations", fake_list)
        pane._poll_moect_worker()
        assert seen["include_summaries"] is False
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_wechat_read_messages_respects_selected_date_range(tmp_path):
    from services.qq_chat_archive.scope import date_bounds

    root = tmp_path / "moect"
    archive = root / "archives" / "wxid_owner"
    shard = archive / "snapshot_001" / "message"
    shard.mkdir(parents=True)
    (archive / "keys.json").write_text("{}", encoding="utf-8")
    peer = "wxid_friend"
    table = "Msg_" + hashlib.md5(peer.encode()).hexdigest()
    with closing(sqlite3.connect(shard / "message_0.db")) as database:
        database.execute("CREATE TABLE Name2Id(user_name TEXT)")
        database.executemany("INSERT INTO Name2Id(rowid,user_name) VALUES(?,?)",
                             [(1, "wxid_owner"), (2, peer)])
        database.execute(
            f'''CREATE TABLE "{table}"(
                local_id INTEGER, local_type INTEGER, sort_seq INTEGER,
                real_sender_id INTEGER, create_time INTEGER, status INTEGER,
                WCDB_CT_message_content INTEGER, message_content BLOB)''')
        database.executemany(
            f'INSERT INTO "{table}" VALUES(?,?,?,?,?,?,?,?)',
            [(1, 1, 1, 2, 1700000000, 0, 0, "inside range".encode()),
             (2, 1, 2, 2, 1700200000, 0, 0, "outside range".encode()),
             (3, 1, 3, 1, 1700000100, 2, 0, "my message".encode())])
        database.commit()

    reader = MoectReader(root)
    try:
        assert reader.configured
        start, end = date_bounds("2023-11-15", "2023-11-15")
        messages = reader.read_messages(peer, 45, after_ts=start, end_ts=end)
        assert [message["text"] for message in messages] == ["inside range", "my message"]
        assert [message["mine"] for message in messages] == [False, True]
    finally:
        reader.close()


def test_changing_scope_clears_cache_and_rejects_stale_response(tmp_path):
    application = QApplication.instance() or QApplication([])
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        pane._on_moect_conversations([{
            "account": "example", "kind": "private", "peer": "peer",
            "display_name": "Example", "last_message_id": "10:1",
            "last_ts": 10, "from_other": True,
        }])
        title = next(iter(pane._meta_by_title))
        pane._active_title = title
        pane._scope_ready = True
        pane._range_bounds = (0, 100)
        pane._cached_msgs[title] = [{"id": "old", "text": "old"}]
        pane._scope_revision = 5
        stale_request = {"scope": 4, "last": None, "dates": (0, 100)}
        pane._on_moect_messages(title, [{"id": "stale", "text": "stale"}],
                                False, stale_request)
        assert [row["id"] for row in pane._cached_msgs[title]] == ["old"]
        pane._invalidate_range()
        assert pane._scope_ready is False
        assert pane._range_bounds is None
        assert pane._cached_msgs == {}
        assert pane.selection_token() is None
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()


def test_failed_selection_does_not_import_the_previous_scope(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    pane = QQGroupPane(archive_config=tmp_path / "config.json", moect_root=tmp_path / "moect")
    try:
        pane._ingest_qq_rows_with_latest([{
            "account": "101", "kind": "private", "peer": "peer", "peer_uin": "202",
            "display_name": "Example", "last_message_id": 2, "last_ts": 10,
            "last_sender_uin": "202", "sync_token": "2:0",
        }])
        title = next(iter(pane._meta_by_title))
        pane._active_title = title
        pane._scope_ready = True
        pane._range_bounds = (0, 100)
        pane.archive_base = "http://127.0.0.1:1"
        pane._selection_remote_ready = False

        imports = []
        fetches = []
        monkeypatch.setattr(pane, "_request_scoped_import", lambda *args: imports.append(args))
        monkeypatch.setattr(pane, "_fetch_conversation_messages",
                            lambda title, **kwargs: fetches.append((title, kwargs)))
        monkeypatch.setattr(pane, "_http", lambda *args, **kwargs: args[2](500, b""))

        pane._sync_selection()

        assert imports == []
        assert fetches == [(title, {})]
        assert pane._selection_remote_ready is False
        assert "未生效" in pane.status.text()
    finally:
        pane.shutdown()
        pane.deleteLater()
        application.processEvents()
