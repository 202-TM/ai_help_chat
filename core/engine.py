# -*- coding: utf-8 -*-
"""整条链的唯一入口：对话 → 判断 → 带着判断起草 3 条 → 排序 → 结构化结果。

判断和起草共用当前配置的起草模型（OpenAI / Anthropic 兼容接口）：
先用同一把 key 回答判断问题，再带着判断起草候选。只配一把 API key 也能用。
平台无关。SSE 消费者、悬浮窗、命令行 demo 都只调 analyze()。
"""
from __future__ import annotations

try:
    from .draft import draft_candidates
    from .fast_strategy import fast_analyze
    from .errors import ModelError, _api_key
    from .judge import judge
    from .privacy import redact_messages, redact_text
    from .providers import LLM_ENV, get_draft
    from .questions import JUDGE_QUESTIONS, build_rank_question, build_state, guidance_text
except ImportError:
    from draft import draft_candidates
    from fast_strategy import fast_analyze
    from errors import ModelError, _api_key
    from judge import judge
    from privacy import redact_messages, redact_text
    from providers import LLM_ENV, get_draft
    from questions import JUDGE_QUESTIONS, build_rank_question, build_state, guidance_text

_REPLY_IDX = {"reply_a": 0, "reply_b": 1, "reply_c": 2}


def _add_usage(total: dict, one: dict | None) -> None:
    """多次判断调用的 usage 相加；非数字字段后来的盖掉前面的。"""
    for k, v in (one or {}).items():
        total[k] = total.get(k, 0) + v if isinstance(v, (int, float)) else v


def _judge_llm(state: dict, questions: dict, spec, base_url: str | None,
               model: str | None, timeout: float, api_key: str | None = None) -> dict:
    """用起草 API 做判断；key 缺失会抛 ModelError，由调用方决定是否继续。"""
    key = api_key if api_key is not None else _api_key(LLM_ENV)
    return judge(state, questions, spec.api_type, base_url or spec.base, key,
                 model, timeout)


def analyze(messages: list, relationship: str, model: str | None = None,
            timeout: float = 30, context: int = 10, provider: str = "deepseek",
            base_url: str | None = None, reply_to: str | None = None, style: str = "",
            thinking: bool = False, api_key: str | None = None,
            redact_sensitive: bool = True, *, fast_mode: bool = False,
            is_group: bool | None = None,
            known_names: list[str] | None = None,
            user_goal: str = "", user_draft: str = "",
            recalled_history: list[dict] | None = None,
            extra_notes: list[str] | None = None) -> dict:
    """messages: [(from, text)] from ∈ {her, me}，最新一条在最后；
    群聊里可以带第三项 name（说这句话的人），单聊不带。

    provider / model / base_url: 起草 API（core.providers.DRAFT_PROVIDERS）。
    api_key: 设置层确认过来源/地址归属的起草 key；None 时源码工具才从环境变量取。
    redact_sensitive: 发送给模型前是否本地替换手机号、邮箱、证件/卡号和群昵称。
    reply_to: 群聊里指定回复给谁；None = 正常回复。
    style: 用户自己描述的说话风格，只影响起草。
    thinking: 起草时是否开思考模式，只影响起草，默认关。

    返回 {candidates, best_index, best_reply, scores, answers, usage, reply_to}。
    """
    spec = get_draft(provider)
    model = str(model or spec.default or "").strip()
    if not model:
        raise ModelError(f"{spec.name} 需要先选择模型")
    name_map: dict[str, str] = {}
    model_reply_to = reply_to
    model_goal = str(user_goal or "").strip()[:300]
    model_draft = str(user_draft or "").strip()[:400]
    if redact_sensitive:
        messages, model_reply_to = redact_messages(messages, reply_to, known_names=known_names, name_map_out=name_map)
        relationship = redact_text(relationship, name_map=name_map)
        style = redact_text(style, name_map=name_map)
        if model_goal:
            model_goal = redact_text(model_goal, name_map=name_map)
        if model_draft:
            model_draft = redact_text(model_draft, name_map=name_map)
        if recalled_history:
            recalled_history = [
                {
                    **r,
                    "sender": "me" if r.get("mine") else redact_text(str(r.get("sender") or "对方"), name_map=name_map),
                    "text": redact_text(str(r.get("text") or ""), name_map=name_map),
                }
                for r in recalled_history
            ]
        if extra_notes:
            extra_notes = [redact_text(str(n), name_map=name_map) for n in extra_notes]
    else:
        # Normalize any 4-tuple (who, text, sender, known_names) down to 2/3-tuple
        messages = [
            (m[:3] if (not isinstance(m, dict) and len(m) >= 3 and m[2]) else (m[:2] if not isinstance(m, dict) else m))
            for m in messages
        ]
    if fast_mode:
        is_grp = bool(is_group) if is_group is not None else bool(
            reply_to
            or "群" in str(relationship or "")
            or any((m.get("name") if isinstance(m, dict) else (m[2] if len(m) > 2 else None)) for m in messages)
        )
        res = fast_analyze(
            messages,
            relationship,
            provider=provider,
            model=model,
            base_url=base_url,
            api_key=api_key,
            keep=context,
            reply_to=model_reply_to,
            style=style,
            thinking=thinking,
            is_group=is_grp,
            timeout=timeout,
            user_goal=model_goal,
            user_draft=model_draft,
            recalled_history=recalled_history,
            extra_notes=extra_notes,
        )
        res["reply_to"] = reply_to
        return res
    state = build_state(messages, relationship, keep=context, reply_to=model_reply_to)
    usage: dict = {}
    answers: dict = {}
    judged = False
    try:
        first = _judge_llm(state, dict(JUDGE_QUESTIONS), spec, base_url, model, timeout,
                           api_key=api_key)
        answers = first.get("answers") or {}
        _add_usage(usage, first.get("usage"))
        judged = True
    except ModelError:
        pass

    coaching: dict = {}
    draft_kwargs = dict(
        provider=provider, model=model,
        base_url=base_url, timeout=timeout, keep=context,
        reply_to=model_reply_to, style=style, thinking=thinking,
        guidance=guidance_text(answers) if judged else None,
        api_key=api_key,
    )
    if model_goal or model_draft:
        draft_kwargs["user_goal"] = model_goal
        draft_kwargs["user_draft"] = model_draft
        draft_kwargs["coaching_out"] = coaching
    candidates = draft_candidates(messages, relationship, **draft_kwargs)
    if not candidates:  # 注入过滤可以把起草结果全扔掉
        raise ModelError("起草结果没有可用候选回复")

    if len(candidates) >= 2:
        rank_cands = [redact_text(c, name_map=name_map) for c in candidates] if redact_sensitive else candidates
        questions = build_rank_question(rank_cands)
        try:
            second = _judge_llm(state, questions, spec, base_url, model, timeout,
                                api_key=api_key)
            answers = {**answers, **(second.get("answers") or {})}
            _add_usage(usage, second.get("usage"))
        except ModelError:
            second = {}  # 排不上序就按第一条推荐

    best_key = (answers.get("best_reply") or {}).get("choice")
    best_index = _REPLY_IDX.get(best_key, 0)
    if best_index >= len(candidates):
        best_index = 0

    probabilities = (answers.get("best_reply") or {}).get("probabilities") or {}
    scores = [0.0, 0.0, 0.0]
    for key, idx in _REPLY_IDX.items():
        try:
            scores[idx] = float(probabilities.get(key, 0.0))
        except (TypeError, ValueError):
            scores[idx] = 0.0

    out = {
        "candidates": candidates,
        "best_index": best_index,
        "best_reply": candidates[best_index],
        "scores": scores,
        "answers": answers,
        "usage": usage,
        "reply_to": reply_to,
    }
    if coaching:
        out["coaching"] = coaching
    return out


if __name__ == "__main__":
    # 候选被过滤光时要抛 ModelError。
    from unittest.mock import patch

    env = {"LLM_API_KEY": "k"}
    with patch.dict("os.environ", env, clear=False), \
         patch("__main__._judge_llm", return_value={"answers": {}, "usage": {}}), \
         patch("__main__.draft_candidates", return_value=[]):
        try:
            analyze([("her", "hello")], "friends")
            raise SystemExit("应当抛错")
        except ModelError as e:
            assert "没有可用候选" in str(e)

    with patch.dict("os.environ", env, clear=False), \
         patch("__main__._judge_llm", return_value={"answers": {}, "usage": {}}), \
         patch("__main__.draft_candidates", return_value=["甲", "乙", "丙"]):
        out = analyze([("her", "hello")], "friends")
    assert out["best_reply"] == "甲" and len(out["candidates"]) == 3
    print("engine ok")
