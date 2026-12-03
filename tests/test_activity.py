# -*- coding: utf-8 -*-
from app import activity


def test_redact_removes_tokens_and_keys():
    text = activity.redact("failed token=abc123 Authorization: Bearer xyz sk-1234567890")
    assert "abc123" not in text
    assert "xyz" not in text
    assert "sk-1234567890" not in text


def test_log_keeps_a_bounded_snapshot():
    bus = activity.ActivityBus()
    for index in range(activity.MAX_ENTRIES + 5):
        bus.log("读取", f"step {index}")
    entries = bus.snapshot()
    assert len(entries) == activity.MAX_ENTRIES
    assert entries[-1]["text"] == f"step {activity.MAX_ENTRIES + 4}"


def test_empty_log_has_no_latest():
    bus = activity.ActivityBus()
    assert bus.latest() is None
    assert bus.snapshot() == []
