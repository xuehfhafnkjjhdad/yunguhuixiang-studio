# -*- coding: utf-8 -*-
"""空谷回响 · MCP Server（Model Context Protocol）

主架构：WorkBuddy 当大脑（搜索/选题/写稿），本服务只暴露语音层能力：
    engine_status / synthesize_podcast / get_synthesis_task / list_artifacts

任务记录落盘在 pipeline/data/tasks.jsonl，进程重启后仍可查、可重试、可取消。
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

离线兜底：设置 PODCAST_MCP_OFFLINE=1 可额外注册本地选题/写稿工具。
"""
import os
import tempfile
import threading
import uuid
from typing import Any, Dict, List

from mcp.server.fastmcp import FastMCP

from . import config, schema, tasks

mcp = FastMCP("konggu-pipeline")


def _version() -> str:
    try:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "VERSION")
        return open(p, "r", encoding="utf-8").read().strip()
    except OSError:
        return "unknown"


def _classify_failure(msg: str) -> str:
    """失败原因分类，供一键重试与排查。"""
    m = msg.lower()
    if any(k in m for k in ("cuda", "out of memory", "vram", "显存")):
        return "vram_overflow"
    if any(k in m for k in ("未就绪", "模型缺失", "未安装", "权重缺失")):
        return "engine_unavailable"
    if any(k in m for k in ("connection", "refused", "timeout", "7860", "offline")):
        return "tts_offline"
    if "合成失败" in msg or "预听" in msg or "qwen3" in m:
        return "preview_failed"
    if any(k in m for k in ("不能为空", "超过单句上限", "需要 --design", "不合法", "不支持", "不在 voices")):
        return "invalid_request"
    if any(k in m for k in ("台本", "script", "分组", "validate", "角色")):
        return "invalid_script"
    return "render_timeout_or_unknown"


def _submit_preview(text: str, engine: str = "", voice: str = "",
                    voice_design: str = "") -> Dict[str, Any]:
    """提交「单句预听」后台任务（走 pipeline.tts_adapter 统一适配接口）。

    qwen3：自然语言描述设计音色并预听；indextts2：用清单音色预听同一接口。
    """
    from . import tts_adapter
    eng = (engine or "").strip().lower() or (
        tts_adapter.ENGINE_QWEN3 if voice_design else tts_adapter.ENGINE_INDEXTTS2)
    tid = uuid.uuid4().hex[:10]
    params = {"kind": "preview", "engine": eng,
              "voice": voice or "", "voice_design": voice_design or ""}
    tasks.create(tid, text, params=params, label="预听：" + text[:30])

    def _run():
        try:
            res = tts_adapter.preview_line(
                text=text, engine=eng, voice=(voice or None),
                design=(voice_design or None),
                progress=lambda s: tasks.append_log(tid, s))
            if (tasks.get(tid) or {}).get("status") != "cancelled":
                tasks.update(tid, status="done", stage="done", reason="",
                             result={"preview": res})
                tasks.append_log(tid, "✅ 预听完成")
        except Exception as e:  # noqa: BLE001
            if (tasks.get(tid) or {}).get("status") != "cancelled":
                msg = str(e)
                tasks.update(tid, status="failed", stage="failed",
                             reason=_classify_failure(msg),
                             result={"error": msg, "reason": _classify_failure(msg)})
                tasks.append_log(tid, "❌ 失败：" + msg)

    threading.Thread(target=_run, daemon=True).start()
    return {"task_id": tid, "status": "running", "kind": "preview", "engine": eng,
            "hint": "用 get_synthesis_task(task_id) 查询进度，结果在 result.preview"}


def _submit(script_text: str = "", fmt: str = "mp3",
            verify: bool = False,
            script_json: Any = None) -> Dict[str, Any]:
    """提交渲染任务并启动后台线程；返回 task_id。

    script_json 不为 None 时走 JSON 契约 v1（校验前置，失败直接返回 rejected，
    不创建任务）；否则按「名字：台词」文本走离线路径。
    """
    norm: Dict[str, Any] = {}
    if script_json is not None:
        norm = schema.normalize(script_json)
        if not norm["ok"]:
            return {"status": "rejected", "reason": "invalid_script",
                    "errors": norm["errors"], "warnings": norm["warnings"],
                    "hint": "修正 JSON 台本后重新提交；契约见 synthesize_podcast 说明"}
        script_text = schema.to_plain_text(norm["script"])
    if not (script_text or "").strip():
        return {"status": "rejected", "reason": "invalid_script",
                "errors": ["台本为空：请传 script_json（推荐）或 script_text"],
                "warnings": []}

    tid = uuid.uuid4().hex[:10]
    params: Dict[str, Any] = {"fmt": fmt, "verify": verify}
    if script_json is not None:
        params["script_json"] = norm["script"]
        params["warnings"] = norm["warnings"]
    tasks.create(tid, script_text, params=params)
    sf = None
    if script_json is None:
        sf = os.path.join(tempfile.gettempdir(), "kghx_mcp_%s.txt" % tid)
        with open(sf, "w", encoding="utf-8") as f:
            f.write(script_text)

    def _run():
        try:
            from . import run as pipe_run
            kw: Dict[str, Any] = dict(export_fmt=fmt, verify=verify,
                                      on_progress=lambda s: tasks.append_log(tid, s))
            if params.get("script_json"):
                kw["script_json"] = params["script_json"]
            else:
                kw["script_file"] = sf
            res = pipe_run.run(**kw)
            if (tasks.get(tid) or {}).get("status") != "cancelled":
                c = res.get("contract") or {}
                tasks.update(tid, status="done", stage="done", reason="",
                             result={
                                 "sid": res.get("sid"),
                                 "mp3": (res.get("export") or {}).get("file"),
                                 "title": (res.get("script") or {}).get("title"),
                                 "workspace": (res.get("workspace") or {}).get("dir"),
                                 "verify": res.get("verify"),
                                 "contract_notes": c.get("notes") or [],
                                 "contract_warnings": c.get("warnings") or []})
                tasks.append_log(tid, "✅ 完成")
        except Exception as e:  # noqa: BLE001
            if (tasks.get(tid) or {}).get("status") != "cancelled":
                msg = str(e)
                tasks.update(tid, status="failed", stage="failed",
                             reason=_classify_failure(msg),
                             result={"error": msg, "reason": _classify_failure(msg)})
                tasks.append_log(tid, "❌ 失败：" + msg)
        finally:
            if sf:
                try:
                    os.remove(sf)
                except OSError:
                    pass

    threading.Thread(target=_run, daemon=True).start()
    out = {"task_id": tid, "status": "running",
           "hint": "用 get_synthesis_task(task_id) 查询进度"}
    if script_json is not None:
        out["title"] = norm["script"]["title"]
        out["lines"] = norm["script"]["stats"]["lines"]
        out["contract_warnings"] = norm["warnings"]
    return out


@mcp.tool()
def engine_status() -> Dict[str, Any]:
    """查询空谷回响语音层状态：版本、各引擎就绪情况、工作目录与音色清单。

    engines 列出统一适配层的两个引擎：
    - indextts2：主力渲染（render_longform + preview_line），看 online；
    - qwen3    ：Qwen3-TTS VoiceDesign 第二引擎（voice_design + preview_line），看 ready；
                 只做自然语言造音色与单句预听，不参与长篇渲染。
    """
    import requests
    from . import tts_adapter
    cfg = config.load()
    def _alive(url: str) -> bool:
        try:
            return requests.get(url, timeout=3).status_code == 200
        except Exception:  # noqa: BLE001
            return False
    engines = []
    for e in tts_adapter.list_engines():
        st = e.get("status") or {}
        engines.append({
            "id": e["id"], "label": e["label"], "role": e["role"],
            "capabilities": e["capabilities"],
            "ready": bool(st.get("online") or st.get("ready")),
            "detail": st,
        })
    return {
        "version": _version(),
        "tts_online": _alive(cfg.get("tts_base_url", "http://127.0.0.1:7860")),
        "asr_online": _alive(cfg.get("asr_base_url", "http://127.0.0.1:7861")),
        "workspace_dir": cfg.get("workspace_dir"),
        "voices_manifest": cfg.get("voices_manifest"),
        "preview_dir": cfg.get("preview_dir"),
        "engines": engines,
        "offline_tools_enabled": os.environ.get("PODCAST_MCP_OFFLINE") == "1",
    }


@mcp.tool()
def synthesize_podcast(script_text: str = "", script_json: Any = "",
                       fmt: str = "mp3", verify: bool = False,
                       preview_text: str = "", engine: str = "",
                       voice: str = "", voice_design: str = "") -> Dict[str, Any]:
    """把台本交给本地语音层渲染成播客，或做单句预听（后台执行），立即返回 task_id。

    模式 A · 成片渲染（默认，主力引擎 IndexTTS2）——传 script_json 或 script_text：
    1) script_json：JSON 台本契约 v1（JSON 字符串或对象）。校验前置，合格才建任务：
       {
         "schema_version": 1,
         "title": "节目标题",
         "characters": {"阿澈": {"voice": "阿澈", "emotion": "平静"},
                        "小谷": {"voice": "小谷"}},
         "lines": [
           {"speaker": "阿澈", "text": "台词，每句 1~110 字"},
           {"speaker": "小谷", "text": "……", "emotion": "兴奋", "speed": 1.1}
         ]
       }
       - characters：角色默认音色/情绪，voice 取自音色清单（voices/manifest.json）；
         角色名与音色同名时可省略 characters（阿澈/小谷/旁白）。
       - lines[].emotion：可选「例外情绪」（情感文本模式，只作用于这一句）。
       - lines[].speed：可选 0.7~1.5；longform 无行内变速，用句间停顿近似并在结果里注明。
    2) script_text：旧的「名字：台词」多行文本（离线兜底）。
    verify=True：出片后追加客观质检（漏读率/时长偏差/静音异常/导出完整性，见 qa-report/v1），
    报告随任务 result["verify"] 返回并写入产物目录 report.json；ASR 离线时自动跳过漏读率不阻断出片。

    模式 B · 单句预听——传 preview_text（1~110 字）：
    - voice_design="三十岁左右的温暖女声，语速偏慢，带一点笑意" → 走 qwen3 引擎
      （Qwen3-TTS VoiceDesign：自然语言描述生成候选音色并预听，约 30~90 秒）；
    - voice="阿澈"（engine 默认 indextts2）→ 用现有音色预听同一句，便于对比；
    - 可选 engine="qwen3"|"indextts2" 显式指定。结果在任务 result.preview
      （audio_path / duration_sec / voice_design / meta_path），落 experiments/voice_previews/。

    渲染成片需要 TTS 服务（7860）在线；qwen3 预听只需本机已装第二引擎（见 engine_status）。
    返回 status=rejected 时不会建任务，按 errors 修正后重试。
    """
    if (preview_text or "").strip():
        return _submit_preview(preview_text.strip(), engine=engine,
                               voice=voice, voice_design=voice_design)
    sj = script_json
    if isinstance(sj, str) and not sj.strip():
        sj = None
    if sj is None and not (script_text or "").strip():
        return {"status": "rejected", "reason": "invalid_script",
                "errors": ["script_json 与 script_text 不能都为空"], "warnings": []}
    return _submit(script_text=script_text, fmt=fmt, verify=verify, script_json=sj)


@mcp.tool()
def get_synthesis_task(task_id: str = "", action: str = "status",
                       limit: int = 20) -> Dict[str, Any]:
    """查询/列出/重试/取消渲染任务（含单句预听任务；预听结果在 result.preview）。

    action=status（默认）：task_id 为空时列出最近任务；否则查单个任务详情。
    action=retry：对 failed/cancelled 任务一键重试，返回新 task_id（预听任务按原引擎/音色/描述重试）。
    action=cancel：标记任务为已取消。
    """
    act = (action or "status").lower()
    if act == "list" or (act == "status" and not task_id):
        return {"tasks": tasks.list_tasks(limit=limit)}
    rec = tasks.get(task_id)
    if not rec:
        return {"error": "任务不存在：" + task_id}
    if act == "retry":
        if rec.get("status") not in ("failed", "cancelled"):
            return {"error": "仅失败或已取消的任务可重试，当前状态：" +
                    str(rec.get("status"))}
        params = rec.get("params") or {}
        if params.get("kind") == "preview":
            return _submit_preview(rec.get("script_text") or "",
                                   engine=params.get("engine", ""),
                                   voice=params.get("voice", ""),
                                   voice_design=params.get("voice_design", ""))
        return _submit(rec.get("script_text") or "",
                       fmt=params.get("fmt", "mp3"),
                       verify=bool(params.get("verify", False)),
                       script_json=params.get("script_json"))
    if act == "cancel":
        tasks.update(task_id, status="cancelled", stage="cancelled",
                     reason="user_cancelled")
        tasks.append_log(task_id, "已取消")
        return {"task_id": task_id, "status": "cancelled"}
    if act == "status":
        return {
            "task_id": task_id,
            "status": rec.get("status"),
            "stage": rec.get("stage"),
            "reason": rec.get("reason"),
            "log_tail": (rec.get("log") or [])[-8:],
            "result": rec.get("result"),
        }
    return {"error": "不支持的 action：" + action}


@mcp.tool()
def list_artifacts(limit: int = 10) -> Dict[str, Any]:
    """列出正式期目录里最近的播客产物（每期一个 EPxxx_ 文件夹）。"""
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
    if os.environ.get("PODCAST_MCP_OFFLINE") == "1":
        from . import mcp_offline_tools
        mcp_offline_tools.register_offline_tools(mcp)
    mcp.run()


if __name__ == "__main__":
    main()
