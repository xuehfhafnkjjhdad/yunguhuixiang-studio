# -*- coding: utf-8 -*-
"""离线兜底 MCP 工具（默认不加载）。

仅在设置环境变量 PODCAST_MCP_OFFLINE=1 时由 mcp_server 注册。
主架构下选题/写稿/检索由 WorkBuddy 承担，本模块只作断网应急。
"""
from typing import Any, Dict

from mcp.server.fastmcp import FastMCP

from . import llm, topic, translator, websearch, writer


def register_offline_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def search_topics(direction: str, count: int = 5, minutes: int = 3,
                      use_web_search: bool = True) -> Dict[str, Any]:
        """[离线兜底] 围绕主题方向生成本地候选选题。"""
        material = None
        if use_web_search:
            material = websearch.search_material(direction)
        cands = topic.generate_candidates(direction, n=count, material=material)
        return {"direction": direction, "material_used": bool(material),
                "candidates": cands}

    @mcp.tool()
    def make_outline(topic_title: str, minutes: int = 3, style: str = "",
                     angle: str = "") -> Dict[str, Any]:
        """[离线兜底] 为选题生成播客框架大纲。"""
        brief = f"风格要求：{style}。" if style else ""
        prompt = (
            f"请为播客选题《{topic_title}》设计一个约 {minutes} 分钟的框架大纲。"
            f"{('切入角度：' + angle + '。') if angle else ''}{brief}\n"
            "要求：包含开场钩子、3-5 个核心分段（每段一句话要点）、结尾升华；"
            "每行一条，简洁清晰，不要展开成台词。"
        )
        text = llm.chat([{"role": "user", "content": prompt}],
                        temperature=0.8, max_tokens=1200)
        return {"title": topic_title, "outline": text.strip()}

    @mcp.tool()
    def write_script(topic_title: str, minutes: int = 3, style: str = "",
                     feedback: str = "") -> Dict[str, Any]:
        """[离线兜底] 根据选题生成分角色对谈台本（「名字：台词」格式）。"""
        params = translator.extract_params(style) if style else {}
        brief = translator.build_brief(params) if params else (
            f"用户明确要求（必须严格遵循）：\n  - 风格：{style}" if style else "")
        topic_obj = {"title": topic_title, "angle": "", "hook": ""}
        script = writer.write_script(topic_obj, minutes=minutes,
                                     brief=brief or None,
                                     feedback=feedback or None)
        return {"title": script["title"], "text": script["text"],
                "lines": len(script["lines"]), "chars": script["chars"]}
