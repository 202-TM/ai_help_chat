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
