from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / ".agents/skills/ai-help-chat-query/scripts/query.py"


class ChatHistoryQueryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {**os.environ, "AI_HELP_CHAT_QQ_ARCHIVE_CONFIG": str(self.root / "config.json"),
                    "AI_HELP_CHAT_MOECT_ROOT": str(self.root), "AI_HELP_CHAT_WECHAT_ACCOUNT": ""}

    def query(self, *args):
        raw = subprocess.check_output([sys.executable, "-B", "-X", "utf8", str(CLI), *args],
                                      env=self.env, cwd=self.root)
        return json.loads(raw)

    def test_qq_filters_owner_date_and_revocations(self):
        (self.root / "config.json").write_text('{"account":"101"}', encoding="utf8")
        (self.root / "data").mkdir()
        with closing(sqlite3.connect(self.root / "data/archive.sqlite3")) as db:
            db.executescript("""
                CREATE TABLE contacts(uid, remark, nickname);
                CREATE TABLE messages(id, account, kind, peer, ts, sender_name, sender, sender_uin, revoked, text);
                INSERT INTO messages VALUES
                  (1,'101','group','p',1704038400,'a','a','1',0,'match'),
                  (2,'202','group','p',1704038401,'a','a','1',0,'match other owner'),
                  (3,'101','group','p',1704038402,'a','a','1',1,'match withdrawn'),
                  (4,'101','group','p',1704038399,'a','a','1',0,'match prior day');
            """)
        rows = self.query("qq","messages","--peer","p","--kind","group","--date","2024-01-01",
                          "--contains","match")["messages"]
        self.assertEqual([r["text"] for r in rows], ["match"])

    def test_wechat_query_uses_repository_reader_from_another_working_directory(self):
        archive = self.root / "archives/example"
        messages = archive / "snapshot_001/message"
        messages.mkdir(parents=True)
        (archive / "keys.json").write_text("{}", encoding="utf8")
        table = "Msg_" + hashlib.md5(b"example").hexdigest()
        with closing(sqlite3.connect(messages / "message_0.db")) as db:
            db.executescript(f"""
                CREATE TABLE {table}(local_id, local_type, sort_seq, real_sender_id, create_time,
                                     status, WCDB_CT_message_content, message_content);
                INSERT INTO {table} VALUES(1,1,1,1,1704038400,2,0,'fixture message');
            """)
        result = self.query("wechat","messages","--peer","example","--kind","private","--contains","fixture")
        self.assertEqual(result["messages"][0]["text"], "fixture message")
        self.assertFalse(result["scan_may_be_incomplete"])

    def test_qq_resolves_numeric_uin_peer_and_contact_uin_sender(self):
        (self.root / "config.json").write_text('{"account":"101"}', encoding="utf8")
        (self.root / "data").mkdir()
        with closing(sqlite3.connect(self.root / "data/archive.sqlite3")) as db:
            db.executescript("""
                CREATE TABLE contacts(uid, uin, remark, nickname);
                CREATE TABLE conversations(account, kind, peer, peer_uin, title, count, last_ts);
                CREATE TABLE messages(id, account, kind, peer, peer_uin, ts, sender_name, sender, sender_uin, revoked, text);
                INSERT INTO contacts VALUES('u_cat', '20003', '', '测试昵称');
                INSERT INTO contacts VALUES('u_me_old', '101', '', '我旧号');
                INSERT INTO contacts VALUES('u_me', '101', '', '我新号');
                INSERT INTO conversations VALUES('101', 'private', 'u_cat', '20003', '', 2, 1704038500);
                INSERT INTO messages VALUES
                  (1,'101','private','u_cat','20003',1704038400,'我','u_me','101',0,'请问活动怎么安排'),
                  (2,'101','private','u_cat','20003',1704038500,'','20003','20003',0,'周六下午三点参加活动');
            """)
        chats = self.query("qq", "chats", "--name", "20003")["chats"]
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["peer_uin"], "20003")
        msgs = self.query("qq", "messages", "--kind", "private", "--peer", "20003")["messages"]
        self.assertEqual([m["text"] for m in msgs], ["请问活动怎么安排", "周六下午三点参加活动"])
        self.assertEqual(msgs[1]["sender"], "测试昵称")
