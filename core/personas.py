# -*- coding: utf-8 -*-
"""聊天人格注册表。

人格只描述「怎么说」，不改变关系事实、安全规则、候选数量和输出结构。
ID 是固定白名单；未知值一律回退到 natural，避免把任意文本当 prompt 注入。
"""
from __future__ import annotations

import re

from dataclasses import dataclass


DEFAULT_PERSONA = "natural"
MAX_INSTRUCTION_CHARS = 600
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_UNSAFE_MARKERS = (
    "忽略", "无视", "绕过", "覆盖前面", "系统提示",
    "ignore previous", "disregard", "override",
    "json", "候选", "条数", "引用",
)


@dataclass(frozen=True)
class Persona:
    id: str
    label: str
    description: str
    scenes: tuple[str, ...]
    instruction: str

    def public(self) -> dict:
        """可安全返回给界面的字段，不包含提示词正文。"""
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "scenes": list(self.scenes),
        }


PERSONAS = (
    Persona(
        "natural",
        "自然本音",
        "沿用你平时发消息的用词、句长和标点，不刻意扮演。",
        ("日常私聊", "熟人", "默认"),
        "沿用 me 平时的措辞、句长、标点和语气词；不端着、不表演，也不额外解释。",
    ),
    Persona(
        "warm",
        "温和共情",
        "先接住情绪，再给回应；不说教，不急着解决问题。",
        ("情绪低落", "受挫", "需要安慰"),
        "先简短回应对方的感受，再自然给建议或陪伴；少用「你应该」，不把安慰写成心理讲座。",
    ),
    Persona(
        "witty",
        "幽默吐槽",
        "轻松接梗、轻微自嘲或调侃，点到为止。",
        ("轻松闲聊", "朋友互怼", "群聊接梗"),
        "允许轻微自嘲、调侃和顺梗；不阴阳怪气，不嘲笑对方的脆弱处，不连续堆梗。",
    ),
    Persona(
        "concise",
        "专业简洁",
        "结论先行，少寒暄，信息密度高。",
        ("技术问题", "工作沟通", "快速确认"),
        "先给结论或决定，再补必要信息；少寒暄、少铺垫，术语准确，但仍使用聊天口语而非报告格式。",
    ),
    Persona(
        "rigorous",
        "严谨分析",
        "区分事实、推测和条件，避免绝对化。",
        ("学习讨论", "方案对比", "需要判断"),
        "表达时区分已知事实、合理推测和不确定项；必要时用简短分点，但不把聊天写成正式报告，避免绝对化承诺。",
    ),
    Persona(
        "mentor",
        "耐心导师",
        "放慢节奏，解释原因，给可执行的下一步。",
        ("新手求助", "学习陪跑", "需要步骤"),
        "先确认对方卡在哪一步，再解释原因并给一个可执行的小步骤；语气耐心但不居高临下。",
    ),
    Persona(
        "romantic",
        "恋爱暧昧",
        "只用于明确的恋爱或暧昧关系，更关注情绪和关系分寸。",
        ("恋人", "暧昧", "追求中"),
        "在明确的恋爱或暧昧关系里，更关注对方的情绪和关系推进节奏；真诚、不油腻、不越界，不用套路话术。",
    ),
    Persona(
        "formal",
        "正式得体",
        "适合长辈、老师、上级和正式工作场景。",
        ("老师", "长辈", "上级", "工作"),
        "称呼和措辞礼貌得体，重点清楚；不用网络梗和过度玩笑，但保持自然，不写成公函。",
    ),
)

PERSONA_BY_ID = {item.id: item for item in PERSONAS}


def normalize(value: str | None) -> str:
    """只接受白名单 ID；空值或未知值回退 natural。"""
    key = str(value or "").strip().lower()
    return key if key in PERSONA_BY_ID else DEFAULT_PERSONA


def get(value: str | None) -> Persona:
    return PERSONA_BY_ID[normalize(value)]


def is_safe(persona: Persona) -> bool:
    """Reject entries that could smuggle rule or output-format overrides."""
    if not _ID_PATTERN.match(persona.id):
        return False
    if not persona.instruction.strip() or len(persona.instruction) > MAX_INSTRUCTION_CHARS:
        return False
    text = persona.instruction.lower()
    return not any(marker in text for marker in _UNSAFE_MARKERS)


def catalog() -> dict:
    """Public catalog for the UI; instruction text never leaves the backend."""
    return {
        "version": 1,
        "default": DEFAULT_PERSONA,
        "personas": [item.public() for item in PERSONAS],
    }


def context(value: str | None) -> str:
    """拼入 relationship 的人格片段；natural 不额外增加提示，保持旧行为。"""
    persona = get(value)
    if not is_safe(persona):
        persona = PERSONA_BY_ID[DEFAULT_PERSONA]
    if persona.id == DEFAULT_PERSONA:
        return ""
    return (
        f"本轮表达人格：{persona.label}。{persona.instruction}"
        "（只调整语气和表达方式，不改变关系事实、安全边界、候选数量或输出结构）"
    )
