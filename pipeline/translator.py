# -*- coding: utf-8 -*-
"""意图翻译层：把用户自然语言的自由描述 → 模型能执行的结构化参数。

本地 7B 小模型对自由表述理解弱，本层把"理解"这一步从模型挪到代码：
用规则/关键词抽取风格、形式、语气、开场、时长、角色等硬参数，
组装成明确约束写进 prompt——模型照做即可，不需要"懂"你的话。

同时 output `needs_cloud()` 供复杂度路由：自由描述是否超出本地模型能力。
"""
import re
from typing import Any, Dict, List, Optional

# 风格信号词 → 写入 prompt 的约束
_STYLES = {
    "轻松": ["轻松", "放松", "随意", "闲聊", "随便", "好玩"],
    "幽默": ["幽默", "搞笑", "好玩", "段子", "逗", "有趣"],
    "正式": ["正式", "严肃", "官方", "庄重", "严谨"],
    "深度": ["深度", "深入", "专业", "硬核", "学术", "严谨"],
    "温暖": ["温暖", "治愈", "治愈系", "温柔", "舒服"],
    "犀利": ["犀利", "尖锐", "毒舌", "犀利点评", "敢说"],
}
_FORMATS = {
    "对谈": ["对谈", "对话", "双人", "两人", "两个人", "两人聊天", "访谈", "聊天"],
    "独白": ["独白", "单口", "单人", "一个人", "自说自话", "自述"],
    "播报": ["播报", "新闻播报", "念稿", "主持", "主播"],
}
_TONES = {
    "朋友聊天": ["朋友聊天", "像朋友", "像聊天", "哥们", "闺蜜", "唠嗑"],
    "主持人专业": ["主持人", "专业", "播音", "新闻腔"],
    "讲述者娓娓道来": ["娓娓道来", "讲故事", "叙述"],
}
# 自由描述信号：含这些词说明用户有"超出固定流程"的要求
_CLOUD_SIGNALS = [
    "风格", "语气", "口吻", "像", "轻松", "正式", "幽默", "深度", "温柔",
    "犀利", "改", "修改", "要求", "调整", "换", "不要太", "别", "更",
    "感觉", "看起来", "像……一样", "尽量", "尽量别", "记得", "注意",
    "开头", "结尾", "开场", "重点", "突出", "避免", "不要", "让",
]


def _pick(text: str, table: Dict[str, List[str]]) -> Optional[str]:
    for k, words in table.items():
        if any(w in text for w in words):
            return k
    return None


def _minutes(text: str) -> Optional[int]:
    m = re.search(r"(\d+)\s*(?:分钟|min)", text)
    return int(m.group(1)) if m else None


def extract_params(text: str) -> Dict[str, Any]:
    """从自由描述提取结构化参数。

    返回 {"topic", "style", "format", "tone", "minutes", "custom"}。
    未识别到的键为 None/空，调用方只注入有值的约束。
    """
    t = (text or "").strip()
    out: Dict[str, Any] = {"topic": t or None, "style": _pick(t, _STYLES),
                           "format": _pick(t, _FORMATS),
                           "tone": _pick(t, _TONES),
                           "minutes": _minutes(t), "custom": []}
    # 开头/结尾的显性要求
    for kw, label in (("开场", "开场"), ("开头", "开场"), ("结尾", "结尾")):
        m = re.search(rf"{kw}[:：]?\s*(要|别太|别|不要|用|以|简短|自然|正式|轻松)?", t)
        if m and m.group(0).strip(kw).strip():
            seg = re.search(rf"{kw}([^，。；]{1,30})", t)
            if seg:
                out["custom"].append(f"{label}：{seg.group(1).strip()[:30]}")
    return out


def build_brief(params: Dict[str, Any]) -> str:
    """把参数转成写进 prompt 的硬约束块（仅含非空约束）。"""
    lines: List[str] = []
    if params.get("style"):
        lines.append(f"风格：{params['style']}（通篇保持该风格）")
    if params.get("format"):
        lines.append(f"形式：{params['format']}（对话人数/结构按此）")
    if params.get("tone"):
        lines.append(f"语气：{params['tone']}（用该口吻说话，不要书面腔）")
    if params.get("minutes"):
        lines.append(f"时长目标：约 {params['minutes']} 分钟")
    for c in params.get("custom") or []:
        lines.append(c)
    if not lines:
        return ""
    return "用户明确要求（必须严格遵循）：\n" + "\n".join("  - " + l for l in lines)


def needs_cloud(text: str) -> bool:
    """复杂度路由：自由描述是否超出本地 7B 模型能力，建议走云端。

    命中任意"风格/语气/修改/要求/像…一样"类自由描述信号即判需云端；
    纯主题词（如"明朝历史"）仍走本地。
    """
    t = (text or "").strip()
    if len(t) <= 3:
        return False
    return any(s in t for s in _CLOUD_SIGNALS)


def decide_channel(text: str, configured: str) -> str:
    """最终通道决策。configured=配置默认通道（local/cloud）。

    规则：开启 auto_route 且自由描述需云端、且已配置云端 Key → cloud；
    否则 configured（本地小模型只做固定流程）。
    """
    try:
        from . import config as pc
        cfg = pc.load()
        has_key = bool(cfg.get("cloud_api_key"))
        if not cfg.get("auto_route", True):
            return configured
    except Exception:  # noqa: BLE001
        has_key = False
    if needs_cloud(text) and has_key:
        return "cloud"
    return configured