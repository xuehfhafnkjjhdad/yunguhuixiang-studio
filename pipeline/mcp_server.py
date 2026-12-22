# -*- coding: utf-8 -*-
"""云谷回响 · MCP Server（Model Context Protocol）

把产品能力暴露给智能体办公软件（Claude Code / Codex / Cursor 等支持 MCP 的客户端）：
    选题搜索 → 生成框架 → 写台本 → 交给软件渲染出音频播客。

传输：stdio（由 MCP 客户端以命令方式启动）
启动：.venv/Scripts/python.exe -m pipeline.mcp_server

客户端配置示例（mcpServers）：
    {
      "mcpServers": {
        "konggu-pipeline": {
          "command": "D:\\\\ai-tts\\\\indextts2-studio\\\\.venv\\\\Scripts\\\\python.exe",
          "args": ["-m", "pipeline.mcp_server"],
          "cwd": "D:\\\\ai-tts\\\\indextts2-studio"
        }
      }
    }
"""
import os
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import FastMCP

from . import config, topic, translator, websearch, writer

mcp = FastMCP("konggu-pipeline")

# 合成任务表（后台渲染，避免工具调用长时间阻塞）
_TASKS: Dict[str, Dict[str, Any]] = {}
_LOCK = threading.Lock()


def _ts() -> str:
    return time.strftime("%H:%M:%S")


@mcp.tool()
def engine_status() -> Dict[str, Any]:
    """查询云谷回响引擎状态：模型通道、工作目录、搜索源、TTS 服务是否在线。"""
    import requests
    cfg = config.load()
    tts_ok = False
    try:
        tts_ok = requests.get("http://127.0.0.1:7860/", timeout=3).status_code == 200
    except Exception:  # noqa: BLE001
        tts_ok = False
    return {
        "model_channel": cfg.get("llm_channel"),
        "model_label": config.model_label(),
        "workspace_dir": cfg.get("workspace_dir"),
        "search_provider": cfg.get("search_provider"),
        "tts_online": tts_ok,
        "cloud_key_set": cfg.get("cloud_api_key_set"),
    }


@mcp.tool()
def search_topics(direction: str, count: int = 5, minutes: int = 3,
                  use_web_search: bool = True) -> Dict[str, Any]:
    """围绕主题方向搜索/生成候选选题（供智能体挑选）。

    direction: 主题方向，如"大睡理论"。
    use_web_search: 是否联网检索该主题资料（需已配置搜索源）。
    返回 {candidates:[{title,angle,hook,...}], material_used: bool}
    """
    material = None
    if use_web_search:
        material = websearch.search_material(direction)
    cands = topic.generate_candidates(direction, n=count, material=material)
    return {"direction": direction, "material_used": bool(material),
            "candidates": cands}


@mcp.tool()
def make_outline(topic_title: str, minutes: int = 3, style: str = "",
                 angle: str = "") -> Dict[str, Any]:
    """为选定选题生成播客框架大纲（分段要点），供写稿或人工审阅。

    返回 {title, outline(分点文本)}
    """
    from . import llm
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
    """根据选题生成分角色对谈台本（「名字：台词」格式，可直接配音）。

    style: 风格要求，如"轻松幽默、朋友聊天"。
    feedback: 修改意见（重新生成时用）。
    返回 {title, text, lines, chars}
    """
    params = translator.extract_params(style) if style else {}
    brief = translator.build_brief(params) if params else (
        f"用户明确要求（必须严格遵循）：\n  - 风格：{style}" if style else "")
    topic_obj = {"title": topic_title, "angle": "", "hook": ""}
    script = writer.write_script(topic_obj, minutes=minutes,
                                 brief=brief or None,
                                 feedback=feedback or None)
    return {"title": script["title"], "text": script["text"],
            "lines": len(script["lines"]), "chars": script["chars"]}


@mcp.tool()
def synthesize_podcast(script_text: str, fmt: str = "mp3",
                       verify: bool = True) -> Dict[str, Any]:
    """把台本（「名字：台词」文本）交给软件渲染成音频播客（后台执行）。

    需要 TTS 服务（7860）在线。立即返回 task_id，用 get_synthesis_task 查询进度。
    """
    tid = uuid.uuid4().hex[:10]
    sf = os.path.join(tempfile.gettempdir(), f"kghx_mcp_{tid}.txt")
    with open(sf, "w", encoding="utf-8") as f:
        f.write(script_text)
    with _LOCK:
        _TASKS[tid] = {"status": "running", "log": [f"[{_ts()}] 已提交渲染"],
                       "result": None}

    def _run():
        try:
            from . import run as pipe_run
            res = pipe_run.run(script_file=sf, export_fmt=fmt, verify=verify,
                               on_progress=lambda s: _log(tid, s))
            _log(tid, "✅ 完成")
            with _LOCK:
                _TASKS[tid]["status"] = "done"
                _TASKS[tid]["result"] = {
                    "sid": res.get("sid"),
                    "mp3": (res.get("export") or {}).get("file"),
                    "workspace": (res.get("workspace") or {}).get("dir"),
                    "verify": res.get("verify")}
        except Exception as e:  # noqa: BLE001
            _log(tid, f"❌ 失败：{e}")
            with _LOCK:
                _TASKS[tid]["status"] = "failed"
                _TASKS[tid]["result"] = {"error": str(e)}
        finally:
            try:
                os.remove(sf)
            except OSError:
                pass
    threading.Thread(target=_run, daemon=True).start()
    return {"task_id": tid, "status": "running",
            "hint": "用 get_synthesis_task(task_id) 查询进度"}


def _log(tid: str, msg: str) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t:
            t["log"].append(f"[{_ts()}] {msg}")


@mcp.tool()
def get_synthesis_task(task_id: str) -> Dict[str, Any]:
    """查询渲染任务进度与结果（成片路径、质检、落盘目录）。"""
    with _LOCK:
        t = _TASKS.get(task_id)
        if not t:
            return {"error": "任务不存在"}
        return {"task_id": task_id, "status": t["status"],
                "log_tail": t["log"][-8:], "result": t["result"]}


@mcp.tool()
def list_artifacts(limit: int = 10) -> Dict[str, Any]:
    """列出工作目录里最近的播客产物（每期一个文件夹）。"""
    ws = config.load().get("workspace_dir") or ""
    items: List[Dict[str, Any]] = []
    if ws and os.path.isdir(ws):
        dirs = sorted((d for d in os.listdir(ws)
                       if os.path.isdir(os.path.join(ws, d))),
                      key=lambda d: os.path.getmtime(os.path.join(ws, d)),
                      reverse=True)[:limit]
        for d in dirs:
            items.append({"name": d, "path": os.path.join(ws, d),
                          "files": os.listdir(os.path.join(ws, d))})
    return {"workspace_dir": ws, "items": items}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()