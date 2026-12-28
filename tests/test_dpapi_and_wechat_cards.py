# -*- coding: utf-8 -*-
"""回归测试：Windows DPAPI 密钥保护、归档助手 SSRF/脱敏防护，以及微信合并转发/视频号卡片解析。"""
from __future__ import annotations

import json
import os
import pytest

from app.wechat_moect import parse_wechat_content
from core import dpapi
from services.qq_chat_archive import assistant


@pytest.mark.skipif(os.name != "nt", reason="DPAPI requires Windows")
def test_dpapi_roundtrip_and_assistant_key_not_plaintext(tmp_path):
    secret = "demo-archive-key-987654321"
    enc = dpapi.protect_secret(secret)
    assert enc and secret not in enc
    assert dpapi.unprotect_secret(enc) == secret

    status = assistant.save_key(tmp_path, secret, model="deepseek-chat", base_url="https://api.deepseek.com")
    assert status["has_key"] is True
    raw_disk = json.loads((tmp_path / "data" / assistant.STATE_NAME).read_text(encoding="utf-8"))
    assert "key" not in raw_disk
    assert raw_disk.get("key_dpapi") and secret not in raw_disk["key_dpapi"]

    loaded = assistant.load_state(tmp_path)
    assert loaded["key"] == secret


@pytest.mark.parametrize("bad_url", [
    "http://api.deepseek.com",
    "https://localhost/v1",
    "https://127.0.0.1/v1",
    "https://192.168.1.20/v1",
    "https://10.0.0.5/v1",
    "https://user:pass@api.deepseek.com",
    "https://api.deepseek.com?token=1",
])
def test_assistant_validate_base_url_blocks_ssrf_and_insecure_urls(bad_url):
    with pytest.raises(ValueError):
        assistant.validate_base_url(bad_url)


def test_assistant_validate_base_url_accepts_public_https():
    assert assistant.validate_base_url("https://api.deepseek.com/") == "https://api.deepseek.com"


def test_assistant_build_prompt_redacts_phone_and_contact_name():
    rows = [
        {"ts": 1700000100, "mine": False, "sender_name": "张伟", "text": "张伟说打我电话 13800138000"},
        {"ts": 1700000200, "mine": True, "sender_name": "我", "text": "好的收到"},
    ]
    scope = {"name": "张伟", "persona": "natural", "relation": "同事张伟"}
    _sys, user = assistant.build_prompt(rows, scope, redact=True)
    assert "13800138000" not in user
    assert "张伟" not in user


def test_wechat_moect_parses_merged_forward_and_finder_feed():
    merged_xml = """<msg><appmsg><title>群聊的聊天记录</title><type>19</type><recorditem><![CDATA[
    <recordinfo><datalist>
      <dataitem><sourcename>小陈</sourcename><datadesc>周六下午两点集合</datadesc></dataitem>
      <dataitem><sourcename>小林</sourcename><datatype>2</datatype></dataitem>
    </datalist></recordinfo>
    ]]></recorditem></appmsg></msg>"""
    _, parsed = parse_wechat_content(49, merged_xml, is_group=False)
    assert "合并转发: 群聊的聊天记录" in parsed
    assert "小陈: 周六下午两点集合" in parsed
    assert "小林: [图片]" in parsed

    finder_xml = """<msg><appmsg><type>51</type><finderFeed>
      <nickname>科普君</nickname><desc>三分钟看懂光学原理</desc>
    </finderFeed></appmsg></msg>"""
    _, parsed_finder = parse_wechat_content(49, finder_xml, is_group=False)
    assert parsed_finder == "[视频号: @科普君: 三分钟看懂光学原理]"

    share_xml = """<msg><appmsg><type>5</type><title>周末展览攻略</title>
      <des>含交通和预约贴士</des><sourcedisplayname>公众号</sourcedisplayname>
    </appmsg></msg>"""
    _, parsed_share = parse_wechat_content(49, share_xml, is_group=False)
    assert "分享·公众号: 周末展览攻略 — 含交通和预约贴士" in parsed_share
