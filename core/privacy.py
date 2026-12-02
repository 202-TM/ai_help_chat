# -*- coding: utf-8 -*-
"""发送给模型前的本地脱敏。

这是规则过滤，不是完整匿名化：手机号、邮箱、身份证、银行卡、座机、群号和已知群成员昵称会被
替换为占位符，地址等自由文本仍可能保留。调用方默认开启，用户可在设置里关闭。
"""
from __future__ import annotations

import re
from typing import Iterable

_EMAIL = re.compile(
    r"(?<![\w.+-])[\w.!#$%&'*+/=?^`{|}~-]+@"
    r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
    re.I,
)
_ID_CARD = re.compile(
    r"(?<![0-9A-Za-z])[1-9]\d{5}(?:18|19|20)\d{2}"
    r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])"
)
_MOBILE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_LANDLINE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?0\d{2,3}[- ]?\d{7,8}(?!\d)")
_BANK_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")
_SECRET = re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{20,}\b")
_TAGGED_ID = re.compile(
    r"((?:QQ群|群号|群聊|QQ号|企鹅号|微信号)\s*[：:#(（]?\s*)[1-9]\d{5,11}(?!\d)",
    re.I,
)
_AT_UIN = re.compile(r"@([1-9]\d{5,11})(?!\d)")
_WXID = re.compile(r"\bwxid_[A-Za-z0-9_-]{6,32}\b")
_CHATROOM_ID = re.compile(r"\b\d{6,16}@chatroom\b")


def redact_text(text: str, *, name_map: dict[str, str] | None = None) -> str:
    """按固定顺序替换常见敏感信息；不依赖网络或第三方服务。"""
    value = str(text or "")
    if name_map:
        value = _replace_known_names(value, name_map)
    value = _EMAIL.sub("[邮箱]", value)
    value = _ID_CARD.sub("[身份证号]", value)
    value = _MOBILE.sub("[手机号]", value)
    value = _LANDLINE.sub("[电话号码]", value)
    value = _BANK_CARD.sub("[银行卡号]", value)
    value = _SECRET.sub("[密钥]", value)
    value = _CHATROOM_ID.sub("[群聊ID]", value)
    value = _WXID.sub("[账号ID]", value)
    value = _TAGGED_ID.sub(r"\1[群号/账号]", value)
    value = _AT_UIN.sub("@[成员账号]", value)
    return value


def _replace_known_names(text: str, name_map: dict[str, str]) -> str:
    if not text or not name_map:
        return text
    out = text
    # Sort longest-first to avoid partial prefix replacement when two names share a prefix
    for raw, alias in sorted(name_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if not raw:
            continue
        out = out.replace(f"@{raw}", f"@{alias}")
        out = out.replace(f"[回复 {raw}「", f"[回复 {alias}「")
        out = out.replace(f"[回复 {raw}:", f"[回复 {alias}:")
        if len(raw) >= 2:
            out = out.replace(raw, alias)
    return out


def redact_messages(
    messages: list,
    reply_to: str | None = None,
    *,
    known_names: Iterable[str] | None = None,
    name_map_out: dict[str, str] | None = None,
) -> tuple[list, str | None]:
    """脱敏消息正文（含内嵌 `@昵称` 与 `[回复 昵称「...」]`），并把群成员昵称统一映射为「群成员A/B/...」。"""
    names: dict[str, str] = {}
    skip_tokens = {"", "me", "我", "对方", "群友", "全体成员"}

    def name_for(raw: str) -> str:
        s = str(raw or "").strip()
        if not s or s in skip_tokens:
            return s
        if s not in names:
            index = len(names)
            suffix = chr(ord("A") + index) if index < 26 else str(index + 1)
            names[s] = f"群成员{suffix}"
        return names[s]

    # First pass: register all structured speaker names, per-message known_names, caller known_names, and reply_to
    for item in messages:
        if isinstance(item, dict):
            if item.get("name"):
                name_for(str(item["name"]))
            for kn in item.get("known_names") or ():
                name_for(str(kn))
        elif len(item) >= 3:
            if item[2]:
                name_for(str(item[2]))
            if len(item) >= 4 and item[3]:
                for kn in item[3]:
                    name_for(str(kn))

    if known_names:
        for kn in known_names:
            name_for(str(kn))
    mapped_reply = name_for(str(reply_to)) if reply_to else None

    # Second pass: scrub structured names + inline mentions/quotes + PII regexes
    cleaned = []
    for item in messages:
        if isinstance(item, dict):
            row = dict(item)
            row.pop("known_names", None)
            txt = _replace_known_names(str(row.get("text") or ""), names)
            row["text"] = redact_text(txt)
            if row.get("name"):
                row["name"] = name_for(str(row["name"]))
            cleaned.append(row)
            continue
        who, text = item[0], item[1]
        name = item[2] if len(item) > 2 and item[2] else None
        txt = redact_text(_replace_known_names(str(text or ""), names))
        if name:
            cleaned.append((who, txt, name_for(str(name))))
        else:
            cleaned.append((who, txt))

    if name_map_out is not None:
        name_map_out.update(names)
    return cleaned, mapped_reply


def redact_dossier(dossier: dict) -> dict:
    """在关系概括请求出站前移除直接标识（备注/昵称/标题）并对样本和发言人统一脱敏。"""
    if not isinstance(dossier, dict):
        return {}
    is_group = bool(dossier.get("is_group"))
    extra_names = list(dossier.get("known_names") or [])
    for field in ("display_name", "remark", "nickname"):
        val = str(dossier.get(field) or "").strip()
        if val and not is_group:
            extra_names.append(val)

    sample_rows = dossier.get("sample_rows")
    redacted_samples: list[str] = []
    name_map: dict[str, str] = {}
    if isinstance(sample_rows, list) and sample_rows:
        cleaned_rows, _ = redact_messages(sample_rows, known_names=extra_names,
                                          name_map_out=name_map)
        for row in cleaned_rows:
            who = row[0]
            txt = row[1]
            spk = "me" if who == "me" else (row[2] if len(row) > 2 and row[2] else "对方")
            # Keep any leading [YYYY-MM] tag before speaker for readability
            if txt.startswith("[") and "] " in txt[:14]:
                tag, rest = txt.split("] ", 1)
                redacted_samples.append(f"{tag}] {spk}: {rest}")
            else:
                redacted_samples.append(f"{spk}: {txt}")
    else:
        raw_samples = list(dossier.get("samples") or [])
        pseudo_rows = [("her", str(s), None) for s in raw_samples]
        cleaned_rows, _ = redact_messages(pseudo_rows, known_names=extra_names,
                                          name_map_out=name_map)
        redacted_samples = [r[1] for r in cleaned_rows]

    result = {
        **dossier,
        "title": "[已脱敏群聊]" if is_group else "[已脱敏私聊]",
        "display_name": "[已脱敏群聊]" if is_group else "[已脱敏联系人]",
        "remark": "",
        "nickname": "",
        "stats_note": redact_text(str(dossier.get("stats_note") or ""), name_map=name_map),
        "samples": redacted_samples,
    }
    # These fields hold raw identifiers/snippets used only to build redacted_samples.
    result.pop("sample_rows", None)
    result.pop("known_names", None)
    return result


if __name__ == "__main__":
    sample = (
        "手机 13800138000，座机 010-12345678，邮箱 a.b+tag@example.com，"
        "身份证 11010519491231002X，卡号 6222 0212 3456 7890。"
    )
    out = redact_text(sample)
    assert "13800138000" not in out and "[手机号]" in out
    assert "010-12345678" not in out and "[电话号码]" in out
    assert "a.b+tag@example.com" not in out and "[邮箱]" in out
    assert "11010519491231002X" not in out and "[身份证号]" in out
    assert "6222 0212 3456 7890" not in out and "[银行卡号]" in out
    msgs, who = redact_messages([
        {"from": "her", "text": "13800138000", "name": "阿杰"},
        ("her", "[回复 阿杰「早」] @阿杰 a@example.com", "小明", ["阿杰"]),
    ], "阿杰")
    assert msgs[0]["name"] == who == "群成员A"
    assert msgs[1][2] == "群成员B"
    assert "阿杰" not in msgs[1][1] and "群成员A" in msgs[1][1]
    assert "13800138000" not in msgs[0]["text"] and "a@example.com" not in msgs[1][1]
    print("privacy ok")
