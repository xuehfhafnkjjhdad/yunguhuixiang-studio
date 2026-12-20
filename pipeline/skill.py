# -*- coding: utf-8 -*-
"""产品 Skill 加载：把 skills/konggu-pipeline/SKILL.md 注入本地模型系统提示。

C2：自主模式下，本地模型按 Skill 规范拆解任务（选题→写稿→配音→导出→质检），
不依赖云端 API。Skill 文档同时供外部 agent（Claude Code / Codex 等）读取。
"""
import os
from typing import Optional

_DIR = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.normpath(os.path.join(_DIR, "..", "skills", "konggu-pipeline",
                                       "SKILL.md"))

# 注入给模型的核心指令（精简自 SKILL.md，控制上下文长度）
_SYSTEM = (
    "你是云谷回响播客制作助手，遵循产品技能规范完成任务。\n"
    "标准流程：选题 → 写稿 → 配音 → 导出 → 质检 → 落盘工作目录。\n"
    "台本格式：每行「名字：台词」，单句不超过 110 字，口语化，旁白用「旁白：」。\n"
    "质量要求：口语自然、有钩子开场、结尾回收主题；避免书面语与身份词。\n"
)


def skill_text(max_chars: int = 4000) -> str:
    """读取 SKILL.md 正文（去掉 frontmatter），供注入或调试。"""
    try:
        with open(_SKILL, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return ""
    if text.startswith("---"):
        parts = text.split("---", 2)
        text = parts[2] if len(parts) >= 3 else text
    return text.strip()[:max_chars]


def system_prompt(extra: Optional[str] = None) -> str:
    """返回注入本地模型的系统提示。"""
    p = _SYSTEM
    if extra:
        p += "\n" + extra
    return p


def wrap_chat(fn, extra: Optional[str] = None):
    """包装 chat 函数：自动在消息前注入 system 提示（保持原签名）。

    用于自主模式下让本地模型按 Skill 规范产出。
    """
    sys_msg = {"role": "system", "content": system_prompt(extra)}

    def _wrapped(messages, **kw):
        return fn([sys_msg] + list(messages), **kw)
    return _wrapped