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
    """容错 JSON 解析：剥围栏、抽取 [...] 段、修尾逗号/单引号。"""
    s = _strip_fence(text)
    try:
        return json.loads(s)
    except ValueError:
        pass
    # 抽取第一个 [ ... ] 数组段
    m = re.search(r"\[.*\]", s, re.S)
    if m:
        seg = m.group(0)
        seg = re.sub(r",\s*([\]}])", r"\1", seg)      # 去尾逗号
        seg = seg.replace("'", '"')                  # 单引号→双引号
        try:
            return json.loads(seg)
        except ValueError:
            pass
    raise ValueError("无法解析为 JSON")


def _parse_titles(text: str, limit: int = 8) -> List[str]:
    """从「每行一个标题」文本里解析标题（去编号/符号/引号/空白噪声）。"""
    out = []
    for raw in _strip_fence(text).splitlines():
        s = raw.strip()
        if not s:
            continue
        # 去掉 "1. " "1、" "- " "· " 等前缀
        s = re.sub(r"^\s*(?:[-*·•]|\d+[.、)）])\s*", "", s)
        # 去掉包裹引号、括号备注
        s = s.strip(" \t\"'“”‘’「」【】")
        s = re.sub(r"[（(].*?[)）]\s*$", "", s).strip()
        if 4 <= len(s) <= 60:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _fallback_candidates(direction: str) -> List[Dict[str, Any]]:
    """LLM 失败兜底：围绕方向生成多个角度变体，保证用户仍有选择。"""
    d = str(direction).strip() or "随便聊聊"
    angles = [
        (f"{d}：它到底是什么", "从概念与来龙去脉讲清", "你真的了解它吗？"),
        (f"{d}的冷知识", "反转常识的趣味细节", "有些事可能和你想的不一样——"),
        (f"{d}与我们的日常", "把话题落到听众自己的生活", "这件事其实离我们很近——"),
        (f"{d}的争议在哪", "挑一个值得讨论的争议点", "关于它，大家吵得不可开交——"),
    ]
    return [{"title": t, "angle": a, "hook": h,
             "why": "兜底候选（LLM 选题未达预期）", "heat": 5}
            for t, a, h in angles]


def _build_prompt(direction: str, n: int, material: Optional[str]) -> str:
    mat_block = (f"\n当前热点资料（选题要优先从中取材、贴着真实事件聊）：\n"
                 f"{material}\n" if material else "")
    return (
        f"你是一档中文播客的选题策划。围绕主题方向「{direction}」，"
        f"给出 {n} 个具体、可直接开聊的候选选题。\n"
        f"{mat_block}"
        "要求：每个选题从不同角度切入，优先有争议性或反常识的角度；"
        "贴近普通听众的日常生活。\n"
        f"输出格式：每行一个选题标题，正好 {n} 行，不要编号、不要解释、不要空行。"
    )


def generate_candidates(direction: str,
                        n: int = 5,
                        chat_fn: Optional[ChatFn] = None,
                        material: Optional[str] = None) -> List[Dict[str, Any]]:
    """围绕主题方向生成 n 个候选选题。

    本地小模型 JSON 不稳，这里用「每行一个标题」的行格式（更稳），
    解析失败自动重试一次；仍失败则用多角度兜底候选（保证有得选）。
    material：可选原始资料（热榜/检索文本，资料→选题两段式）。
    """
    fn = chat_fn or llm.chat
    prompt = _build_prompt(direction, n, material)
    for attempt in range(2):
        try:
            text = fn([{"role": "user", "content": prompt}],
                      temperature=0.7 if attempt == 0 else 0.5,
                      max_tokens=1200)
            titles = _parse_titles(text, limit=n)
            if len(titles) >= 3:
                return [{"title": t, "angle": "", "hook": "", "why": "",
                         "heat": 6} for t in titles[:n]]
            # 行格式不足 3 个，再试 JSON 兜底解析
            try:
                data = _parse_json(text)
                items = data if isinstance(data, list) else (
                    data.get("candidates") or [])
                out = []
                for it in items[:n]:
                    if isinstance(it, dict) and str(it.get("title") or "").strip():
                        out.append({k: it.get(k) for k in _CANDIDATE_KEYS})
                if len(out) >= 3:
                    return out
            except (ValueError, AttributeError):
                pass
        except llm.LLMError:
            pass
    # 两次都失败 → 多角度兜底（不是只给 1 个）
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