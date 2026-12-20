# -*- coding: utf-8 -*-
"""自动选题 Agent：主题方向 → 候选选题 → 筛选定稿。

三智能体分工中的 plan_agent（抄 AnyPod 思路）。
所有函数接受 chat_fn 注入（默认 llm.chat），便于离线测试与换模型。

兜底约定：LLM 失败时降级为「用户方向本身作为唯一候选」，
保证一键流水线（run.py）永远能往下走。
"""
import json
import re
from typing import Any, Callable, Dict, List, Optional

from . import llm

ChatFn = Callable[..., str]

# 每个候选选题的字段：title 标题 / angle 切入角度 / hook 开场钩子 /
# why 值得聊的原因 / heat 预估热度 0~10
_CANDIDATE_KEYS = ("title", "angle", "hook", "why", "heat")


def _strip_fence(text: str) -> str:
    """剥掉 LLM 顺手加的 ```json 围栏。"""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    return m.group(1).strip() if m else text.strip()


def _parse_json(text: str) -> Any:
    return json.loads(_strip_fence(text))


def _fallback_candidates(direction: str) -> List[Dict[str, Any]]:
    """LLM 失败兜底：方向本身即选题。"""
    return [{
        "title": str(direction).strip() or "随便聊聊",
        "angle": "从听众最关心的日常困惑切入",
        "hook": "你有没有想过——",
        "why": "用户指定方向，稳妥不跑题",
        "heat": 5,
    }]


def generate_candidates(direction: str,
                        n: int = 5,
                        chat_fn: Optional[ChatFn] = None,
                        material: Optional[str] = None) -> List[Dict[str, Any]]:
    """围绕主题方向生成 n 个候选选题（JSON 数组）。失败返回兜底候选。

    material：可选的原始资料（如热榜列表文本，参考 Twocast 的 FrontPage
    输入类型——资料 → 选题两段式，prompt 参考其 gen_outline.md）。
    """
    fn = chat_fn or llm.chat
    mat_block = f"\n当前热点资料（选题要优先从中取材、贴着真实事件聊）：\n{material}\n" \
        if material else ""
    prompt = (
        f"你是一档中文播客的选题策划。围绕主题方向「{direction}」，"
        f"给出 {n} 个具体、可直接开聊的候选选题。\n"
        f"{mat_block}"
        "要求：每个选题从不同角度切入，优先有争议性或反常识的角度；"
        "贴近普通听众的日常生活。\n"
        '只输出 JSON 数组，每项形如 {"title": "...", "angle": "...", '
        '"hook": "...", "why": "...", "heat": 0到10的整数}，不要其他文字。'
    )
    try:
        data = _parse_json(fn(
            [{"role": "user", "content": prompt}],
            temperature=0.9, max_tokens=2000, json_mode=True))
        items = data if isinstance(data, list) else data.get("candidates") or []
        out = []
        for it in items[:n]:
            if not isinstance(it, dict) or not str(it.get("title") or "").strip():
                continue
            out.append({k: it.get(k) for k in _CANDIDATE_KEYS})
        if out:
            return out
    except (llm.LLMError, ValueError):
        pass
    return _fallback_candidates(direction)


def pick_topic(candidates: List[Dict[str, Any]],
               chat_fn: Optional[ChatFn] = None) -> Dict[str, Any]:
    """从候选中筛出 1 个。LLM 失败时按 heat 降级为本地评分。"""
    if not candidates:
        raise ValueError("候选列表为空")
    if len(candidates) == 1:
        return candidates[0]
    fn = chat_fn or llm.chat
    brief = "\n".join(
        f"{i + 1}. {c.get('title')}（角度：{c.get('angle')}，"
        f"热度预估：{c.get('heat')}）" for i, c in enumerate(candidates))
    prompt = (
        "以下是一档中文播客的候选选题。选出最值得做的一期："
        "标准是 ①听众代入感强 ②有聊头（能自然展开 5 分钟对话）③不落俗套。\n"
        f"{brief}\n"
        '只输出 JSON：{"picked": 序号数字, "reason": "一句话理由"}，不要其他文字。'
    )
    try:
        data = _parse_json(fn(
            [{"role": "user", "content": prompt}],
            temperature=0.3, max_tokens=300, json_mode=True))
        if isinstance(data, dict):
            idx = int(data.get("picked")) - 1
            if 0 <= idx < len(candidates):
                return candidates[idx]
    except (llm.LLMError, ValueError, TypeError, KeyError):
        pass
    # 本地兜底：heat 最高者
    return max(candidates,
               key=lambda c: c.get("heat") if isinstance(c.get("heat"), (int, float)) else 0)


def run(direction: str, n: int = 5,
        chat_fn: Optional[ChatFn] = None,
        material: Optional[str] = None) -> Dict[str, Any]:
    """选题阶段入口：方向 → 定稿选题（附候选列表）。"""
    candidates = generate_candidates(direction, n=n, chat_fn=chat_fn,
                                     material=material)
    topic = pick_topic(candidates, chat_fn=chat_fn)
    return {"topic": topic, "candidates": candidates}