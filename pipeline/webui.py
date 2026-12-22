# -*- coding: utf-8 -*-
"""聊天式控制台后端（端口 7862）——分步审核工作流。

交互模式（默认分步）：
    给主题/点热点 → 生成 5 个候选话题【暂停等你挑】
    → 你选一个或自己给一个 → 写稿【暂停给你审】
    → 你说 OK 或给修改意见（按意见重写）→ 确认后配音渲染 → 成片+质检
快捷指令「⚡ 全自动出片」走原一键模式（run() 一把梭）。

POST /api/chat            {"text": ...}            → 启动任务
POST /api/task/{id}/pick  {"pick": n} / {"custom": "..."}  → 定选题
POST /api/task/{id}/review {"ok": true} / {"feedback": "..."} → 审台本
GET  /api/task/{id}                                → 状态/日志/挂起内容
GET  /                                             → 聊天 UI

启动：.venv/Scripts/python.exe -m pipeline.webui
（环境变量：PODCAST_LLM_CHANNEL=local 本地模型；ASR_PASSWORD 质检鉴权）
"""
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import requests
from fastapi import Body, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from . import asr, listsource, llm_local, topic, writer
from .run import _get, _post, _unload_tts_model, _wait_render

app = FastAPI(title="云谷回响 · 聊天控制台")

# 云谷回响主控台/聊天页挂在 7860，需跨域调用本服务的任务 API。
# 仅放行本机来源，不对外开放。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:7860", "http://localhost:7860"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)
_DIR = os.path.dirname(os.path.abspath(__file__))
# 融合后：老版 pipeline/chat.html 与新版 web/chat.html 统一为同一个页面。
# 根路径 / 与 /chat 都返回 web/chat.html，保留旧书签兼容性。
_HTML = os.path.normpath(os.path.join(_DIR, "..", "web", "chat.html"))
_TTS_BASE = "http://127.0.0.1:7860/api/v1"
_LF_EXPORT_DIR = os.path.normpath(os.path.join(_DIR, "..", "longform",
                                               "scripts"))

_TASKS: Dict[str, Dict[str, Any]] = {}
_LOCK = threading.Lock()
_MIN = 3  # 分步模式默认成片时长（分钟）


def _new_task(text: str, intent: Dict[str, Any],
              minutes: Optional[int] = None) -> str:
    tid = uuid.uuid4().hex[:10]
    intent = dict(intent)
    intent["_text"] = text  # 原始指令（供意图翻译层与路由使用）
    # 时长：显式传入 > 从描述提取（如"5分钟"）> 默认 3 分钟
    if not minutes:
        try:
            from . import translator as _T
            minutes = _T.extract_params(text).get("minutes")
        except Exception:  # noqa: BLE001
            minutes = None
    minutes = int(minutes) if minutes else _MIN
    minutes = max(1, min(minutes, 30))  # 限制 1~30 分钟
    with _LOCK:
        _TASKS[tid] = {"status": "running", "stage": "start",
                       "log": [f"收到指令：{text}"], "pending": None,
                       "result": None, "started": time.time(),
                       "finished": None, "intent": intent,
                       "minutes": minutes}
    return tid


def _log(tid: str, msg: str) -> None:
    with _LOCK:
        if tid in _TASKS:
            _TASKS[tid]["log"].append(msg)


def _set_stage(tid: str, stage: str) -> None:
    """只更新阶段标记，不改 status/pending。供进度条实时反映当前环节。"""
    with _LOCK:
        t = _TASKS.get(tid)
        if t:
            t["stage"] = stage


def _current_channel() -> str:
    """当前配置的 LLM 通道（local/cloud），供复杂度路由决策。"""
    try:
        from . import config as pc
        return pc.load().get("llm_channel") or "local"
    except Exception:  # noqa: BLE001
        return "local"


def _pause(tid: str, stage: str, pending: Any, hint: str) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t:
            t["status"] = "paused"
            t["stage"] = stage
            t["pending"] = pending
            t["log"].append(f"⏸ {hint}")
            t["finished"] = time.time()


def _resume(tid: str) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t:
            t["status"] = "running"
            t["pending"] = None
            t["finished"] = None


def _done(tid: str, result: Dict[str, Any]) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t:
            t["status"] = "done"
            t["stage"] = "done"
            t["result"] = result
            t["finished"] = time.time()


def _fail(tid: str, err: str) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t:
            t["status"] = "failed"
            t["stage"] = "failed"
            t["result"] = {"error": err}
            t["finished"] = time.time()


def _thread(tid: str, fn, *args) -> None:
    def _run():
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            _fail(tid, str(e))
    threading.Thread(target=_run, daemon=True).start()


# ---------------------------------------------------------------------------
# 意图解析
# ---------------------------------------------------------------------------

def parse_intent(text: str) -> Dict[str, Any]:
    """聊天文本 → 意图 + 模式（step 分步 / auto 全自动）。

    热点判定规则（修复「搜索明朝历史却抓热点」）：
    - 只有「整句就是热点指令」才算 hot（如"搜索今日热点新闻"）；
    - 热点词后面若跟了实质主题（如"搜索今日热点新闻，做一期播客明朝历史"），
      一律按该主题走 topic，绝不误判成热点。
    """
    t = (text or "").strip()
    low = t.lower()
    auto = "全自动" in t or "一键" in t or "auto" in low
    mode = "auto" if auto else "step"
    hot_prefix = (
        r"^\s*(?:帮我|请)?\s*(?:搜索|搜一下|搜|看看|看|抓取|抓)?\s*"
        r"(?:今日|今天|当前|最新)?\s*(?:的)?\s*"
        r"(?:热点|新闻|热榜|热搜)(?:新闻|资讯)?\s*[，,。]?\s*")
    # 1) 整句就是热点指令（尾部只允许"做一期播客/全自动出片"之类空壳）
    m_full = re.match(hot_prefix + r"(?:做一期播客|做一期节目|做一期|出片|全自动出片|"
                      r"全自动|节目|播客)?\s*$", t)
    if m_full:
        return {"intent": "hot", "mode": mode, "direction": ""}
    # 2) 以热点词开头、但后面跟了实质主题 → 取剩余部分作为主题
    m_pre = re.match(hot_prefix, t)
    if m_pre and len(t) > m_pre.end():
        rest = t[m_pre.end():].strip(" ，。：:！!的")
        rest = re.sub(r"^(?:做一期播客|做一期节目|做一期|全自动出片|出片|全自动)"
                      r"\s*[，,。：:]?\s*", "", rest).strip(" ，。：:！!的")
        # rest 若只是无实质内容的词（选题/话题/新闻…），视作纯热点指令
        if rest and not re.fullmatch(r"(?:播客|节目|音频|选题|话题|新闻|资讯)", rest):
            theme = re.sub(r"(?:播客|节目|音频)$", "", rest).strip(" ，。的")
            return {"intent": "topic", "mode": mode, "direction": theme or rest}
    # 3) 兜底：热点词只有在「不带实质主题」时才算热点
    #    （修复"搜索明朝历史热点话题"被误判——含"热点"但主体是明朝历史）
    hot_words = ("热点", "热榜", "热搜", "新闻")
    has_hot = any(w in low for w in hot_words)
    if has_hot:
        core = re.sub(
            r"搜索|搜一下|搜|看看|看|抓取|抓|今日|今天|当前|最新|热点话题|热点|热榜|"
            r"热搜|新闻|资讯|话题|选题|做一期|播客|节目|全自动|出片|帮我|请|的"
            r"|[，,。：:！!\s]", "", low)
        if len(core) <= 3:
            return {"intent": "hot", "mode": mode, "direction": ""}
        # 有实质主题 → 落到下面的 topic 分支，主题会剥掉热点/话题等尾巴
    if any(k in low for k in ("状态", "进度")):
        return {"intent": "status", "mode": "step"}
    if any(k in low for k in ("质检", "检查", "回听")):
        return {"intent": "verify", "mode": "step"}
    lines = [l for l in t.splitlines()
             if re.match(r"^\s*[^：:\n]{1,20}\s*[：:]", l)]
    if len(lines) >= 2:
        return {"intent": "script", "mode": "step", "script_text": t}
    theme = re.sub(
        r"^\s*(?:帮我|请)?(?:搜索|搜一下|搜)?(?:做|制作|生成|来|录制)?(?:一?期|一个|一期)?"
        r"(?:关于|聊聊|谈谈)?(?:的)?", "", t).strip(" ，。：:！!的")
    theme = re.sub(r"(?:播客|节目|音频|热点话题|热点|话题)$", "", theme).strip(" ，。的")
    return {"intent": "topic", "mode": mode,
            "direction": theme or "AI 与生活"}


# ---------------------------------------------------------------------------
# 分步阶段（每段跑完 pause 等审核）
# ---------------------------------------------------------------------------

def _stage_topic(tid: str, intent: Dict[str, Any]) -> None:
    _set_stage(tid, "topic")
    _log(tid, "① 生成候选话题…（请 TTS 下卡，LLM 独占显存）")
    _unload_tts_model(_TTS_BASE)
    material = None
    direction = intent.get("direction") or ""
    if intent["intent"] == "hot":
        material = listsource.run("hn")
        _log(tid, f"   已抓取 HN 热榜，{len(material.splitlines())} 行资料")
        direction = direction or "当前科技与社会热点"
    elif direction:
        # 主题模式：若配置了搜索源，按主题真正检索网络资料（无配置/无 Key 自动跳过）
        from . import websearch
        mat = websearch.search_material(direction)
        if mat:
            material = mat
            _log(tid, f"   已按主题检索网络资料，{len(mat.splitlines())} 行")
    candidates = topic.generate_candidates(direction, n=5, material=material)
    rec = topic.pick_topic(candidates)
    _log(tid, f"   生成 {len(candidates)} 个候选，推荐：《{rec.get('title')}》")
    _pause(tid, "topic_pick",
           {"candidates": candidates,
            "recommended_title": rec.get("title"),
            "direction": direction},
           "候选话题已生成——请选一个（点卡片或直接输入你的话题）")


def _stage_write(tid: str, feedback: Optional[str] = None) -> None:
    _set_stage(tid, "write")
    from . import llm as _llm, translator as _T
    with _LOCK:
        chosen = _TASKS[tid]["topic"]
        intent = _TASKS[tid].get("intent") or {}
        user_text = str(intent.get("_text") or intent.get("direction")
                        or chosen.get("title") or "")
    # 意图翻译层：把用户自由描述转成模型能执行的硬约束
    brief = _T.build_brief(_T.extract_params(user_text))
    # 复杂度自动路由：自由描述且已配云端 Key → 切云端保证理解力
    channel = _T.decide_channel(user_text or feedback,
                                _current_channel())
    if channel == "cloud":
        _log(tid, "   （含自由描述，自动切云端模型以保证理解力）")
    chat_fn = (lambda m, **kw: _llm.chat(m, channel=channel, **kw))
    if feedback:
        _log(tid, f"② 按意见重写台本（意见：{feedback[:40]}…）…")
    else:
        _log(tid, f"② 围绕《{chosen.get('title')}》写台本…")
    with _LOCK:
        mins = _TASKS[tid].get("minutes", _MIN)
    _log(tid, f"   目标时长约 {mins} 分钟")
    script = writer.write_script(chosen, minutes=mins,
                                 feedback=feedback, brief=brief,
                                 chat_fn=chat_fn)
    _log(tid, f"   《{script['title']}》{len(script['lines'])} 行 / "
              f"{script['chars']} 字（约 {script['chars'] // 260} 分钟）")
    _pause(tid, "script_review",
           {"script": script},
           "台本已生成——请审核（OK 继续配音 / 给修改意见我重写）")


def _stage_render(tid: str) -> None:
    with _LOCK:
        script = _TASKS[tid]["script"]
    _set_stage(tid, "render")
    _log(tid, "③ 配音渲染（LLM 下卡，TTS 懒加载）…")
    llm_local.unload()
    imp = _post(_TTS_BASE, "/lf/import/text",
                {"text": script["text"],
                 "filename": script["title"] + ".txt"})
    plan = _post(_TTS_BASE, "/lf/import/plan",
                 {"token": imp["token"], "cls": "script",
                  "opts": {"group_by": "role", "merge_same_role": False,
                           "max_chars": 110}})
    groups = plan.get("groups") or []
    commit = _post(_TTS_BASE, "/lf/import/commit",
                   {"groups": groups, "title": script["title"],
                    "cls": "script"})
    sid = commit.get("sid") or commit.get("script_id") or commit.get("id")
    if not sid:
        raise RuntimeError(f"commit 未返回台本 id：{str(commit)[:200]}")
    _log(tid, f"   台本 sid={sid}，{len(groups)} 个角色分组")
    _post(_TTS_BASE, f"/lf/scripts/{sid}/render", {"mode": "all"})

    def _prog(msg: str) -> None:
        _log(tid, "   " + msg)

    _wait_render(_TTS_BASE, sid, 3, 3600, _prog)
    _set_stage(tid, "export")
    _log(tid, "④ 混音导出…")
    out = _post(_TTS_BASE, f"/lf/scripts/{sid}/export",
                {"format": "mp3", "gap": 0.5, "channels": 1,
                 "quality": "high"})
    _log(tid, f"   成片：{out.get('file')}（{out.get('duration', 0):.1f}s，"
              f"{out.get('size', 0) / 1048576:.1f}MB）")
    result = {"sid": sid, "title": script["title"],
              "export": out, "verify": None}
    audio = os.path.normpath(os.path.join(
        _DIR, "..", "longform", "scripts", str(sid), "export",
        out.get("file") or ""))
    _set_stage(tid, "verify")
    _log(tid, "⑤ 质检回听…")
    try:
        rep = asr.verify_episode(audio, script["lines"])
    except asr.ASRError as e:
        rep = {"ok": False, "skipped": True, "reason": str(e)}
    if rep.get("skipped"):
        _log(tid, f"   ⚠ 质检跳过：{rep.get('reason')}")
    elif rep.get("ok"):
        _log(tid, f"   质检：{rep['lines_ok']}/{rep['lines_total']} 行正常，"
                  f"疑似问题 {rep['lines_weak']} 行")
    asr.unload()
    result["verify"] = rep
    # 产物落盘到工作目录
    try:
        from . import workspace as _ws
        exp_dir = os.path.normpath(os.path.join(
            _DIR, "..", "longform", "scripts", str(sid), "export"))
        mp3 = os.path.join(exp_dir, out.get("file") or "")
        srt_name = out.get("srt")
        srt = os.path.join(exp_dir, srt_name) if srt_name else None
        wsd = _ws.save_artifacts(mp3, srt, title=script["title"],
                                 sid=str(sid), report=rep)
        result["workspace"] = wsd
        _log(tid, f"   已存入工作目录：{wsd['dir']}")
    except Exception as e:  # noqa: BLE001
        _log(tid, f"   ⚠ 产物落盘失败（不影响成片）：{e}")
    _log(tid, "✅ 全部完成")
    _done(tid, result)


def _exec_auto(tid: str, intent: Dict[str, Any]) -> None:
    """全自动模式：调 run() 一把梭（原行为）。"""
    from . import run as pipe_run
    def _auto_progress(s: str) -> None:
        _log(tid, s)
        # 依据 run() 的日志推断阶段，供进度条实时刷新
        if "自动选题" in s or "列表源" in s:
            _set_stage(tid, "topic")
        elif "写" in s and "台本" in s:
            _set_stage(tid, "write")
        elif "提交长篇" in s or "批量配音" in s or "渲染" in s:
            _set_stage(tid, "render")
        elif "混音导出" in s:
            _set_stage(tid, "export")
        elif "成片质检" in s or "质检" in s:
            _set_stage(tid, "verify")

    from . import llm, skill
    kwargs: Dict[str, Any] = {"minutes": 3, "verify": True,
                              "export_fmt": "mp3",
                              "chat_fn": skill.wrap_chat(llm.chat),
                              "on_progress": _auto_progress}
    if intent["intent"] == "hot":
        kwargs.update(direction="", list_source="hn")
    elif intent["intent"] == "script":
        sf = os.path.join(_DIR, "_chat_script.txt")
        with open(sf, "w", encoding="utf-8") as f:
            f.write(intent["script_text"])
        kwargs.update(script_file=sf)
    else:
        kwargs.update(direction=intent.get("direction") or "AI 与生活")
    result = pipe_run.run(**kwargs)
    _log(tid, "✅ 全部完成")
    _done(tid, {"sid": result["sid"], "title": result["script"]["title"],
                "export": result.get("export"),
                "verify": result.get("verify"),
                "workspace": result.get("workspace")})


def _exec_verify(tid: str) -> None:
    _log(tid, "查找最新成片…")
    cands: List[str] = []
    for d in os.listdir(_LF_EXPORT_DIR):
        edir = os.path.join(_LF_EXPORT_DIR, d, "export")
        if os.path.isdir(edir):
            for f in os.listdir(edir):
                if f.endswith(".mp3"):
                    cands.append(os.path.join(edir, f))
    if not cands:
        _fail(tid, "还没渲染过任何成片")
        return
    audio = max(cands, key=os.path.getmtime)
    _log(tid, f"回听 {os.path.basename(audio)} …")
    sid = os.path.basename(os.path.dirname(os.path.dirname(audio)))
    raw = _get(_TTS_BASE, f"/lf/scripts/{sid}/raw").get("text") or ""
    lines = [{"speaker": f"行{i}", "text": s}
             for i, s in enumerate(
                 [x for x in raw.splitlines() if x.strip()], 1)]
    rep = asr.verify_episode(audio, lines)
    asr.unload()
    _log(tid, f"质检：{rep.get('lines_ok')}/{rep.get('lines_total')} 行正常，"
              f"疑似问题 {rep.get('lines_weak')} 行")
    _done(tid, rep)


def _exec_status(tid: str) -> None:
    with _LOCK:
        items = sorted(_TASKS.values(), key=lambda x: x["started"],
                       reverse=True)[:3]
        status = [{"intent": t["intent"].get("intent"),
                   "stage": t["stage"], "status": t["status"],
                   "started": time.strftime(
                       "%H:%M:%S", time.localtime(t["started"]))}
                  for t in items]
    _done(tid, {"status_list": status, "text":
                "\n".join(f"[{s['started']}] {s['intent']} → "
                          f"{s['status']}/{s['stage']}" for s in status)
                or "还没有任务"})


def _start(tid: str, intent: Dict[str, Any]) -> None:
    def _run():
        try:
            kind = intent["intent"]
            mode = intent.get("mode", "step")
            if kind == "status":
                return _exec_status(tid)
            if kind == "verify":
                return _exec_verify(tid)
            if mode == "auto":
                return _exec_auto(tid, intent)
            if intent.get("intent") == "script":
                # 台本即用户审核过的内容：直接渲染
                _log(tid, "离线台本模式：直接渲染出片…")
                return _exec_auto(tid, intent)
            _stage_topic(tid, intent)  # 分步模式第一步
        except Exception as e:  # noqa: BLE001
            _fail(tid, str(e))
    threading.Thread(target=_run, daemon=True).start()


# ---------------------------------------------------------------------------
# 分步审核端点
# ---------------------------------------------------------------------------

def _get_task(tid: str) -> Dict[str, Any]:
    with _LOCK:
        t = _TASKS.get(tid)
        if not t:
            raise KeyError(tid)
        return t


@app.post("/api/chat")
def chat(payload: Dict[str, Any] = Body(default=None)):
    text = str((payload or {}).get("text") or "").strip()
    if not text:
        return JSONResponse({"ok": False, "error": "请输入内容"},
                            status_code=400)
    intent = parse_intent(text)
    mins = (payload or {}).get("minutes")
    tid = _new_task(text, intent, minutes=mins)
    _start(tid, intent)
    return {"ok": True, "task_id": tid, "intent": intent.get("intent"),
            "mode": intent.get("mode", "step"),
            "minutes": _TASKS[tid].get("minutes")}


@app.post("/api/task/{tid}/pick")
def pick(tid: str, payload: Dict[str, Any] = Body(default=None)):
    """定选题：{"pick": 序号(1起)} 或 {"custom": "用户自拟话题"}。"""
    try:
        t = _get_task(tid)
    except KeyError:
        return JSONResponse({"ok": False, "error": "任务不存在"},
                            status_code=404)
    if t["stage"] != "topic_pick" or t["status"] != "paused":
        return JSONResponse({"ok": False, "error": "当前不在选题环节"},
                            status_code=409)
    pend = t["pending"] or {}
    custom = str((payload or {}).get("custom") or "").strip()
    if custom:
        chosen = {"title": custom, "angle": "用户自拟话题",
                  "hook": "", "why": "用户直接指定", "heat": 10}
        _log(tid, f"✔ 采用你的话题：《{custom}》")
    else:
        try:
            idx = int((payload or {}).get("pick")) - 1
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "pick 需为序号"},
                                status_code=400)
        cands = pend.get("candidates") or []
        if not (0 <= idx < len(cands)):
            return JSONResponse({"ok": False, "error": "序号超出范围"},
                                status_code=400)
        chosen = cands[idx]
        _log(tid, f"✔ 你选了：《{chosen.get('title')}》")
    with _LOCK:
        t["topic"] = chosen
        t["status"] = "running"
        t["pending"] = None
    _thread(tid, _stage_write, tid)
    return {"ok": True, "chosen": chosen}


@app.post("/api/task/{tid}/review")
def review(tid: str, payload: Dict[str, Any] = Body(default=None)):
    """审台本：{"ok": true} 继续；{"feedback": "意见"} 重写。"""
    try:
        t = _get_task(tid)
    except KeyError:
        return JSONResponse({"ok": False, "error": "任务不存在"},
                            status_code=404)
    if t["stage"] != "script_review" or t["status"] != "paused":
        return JSONResponse({"ok": False, "error": "当前不在台本审核环节"},
                            status_code=409)
    payload = payload or {}
    feedback = str(payload.get("feedback") or "").strip()
    if feedback:
        with _LOCK:
            t["status"] = "running"
            t["pending"] = None
        _thread(tid, _stage_write, tid, feedback)
        return {"ok": True, "action": "rewrite"}
    if payload.get("ok"):
        with _LOCK:
            t["script"] = (t["pending"] or {}).get("script")
            t["status"] = "running"
            t["pending"] = None
        _thread(tid, _stage_render, tid)
        return {"ok": True, "action": "render"}
    return JSONResponse({"ok": False, "error": "需要 ok 或 feedback"},
                        status_code=400)


@app.get("/api/task/{tid}")
def task(tid: str):
    try:
        t = _get_task(tid)
    except KeyError:
        return JSONResponse({"ok": False, "error": "任务不存在"},
                            status_code=404)
    return {"ok": True, **t}


@app.get("/")
def index():
    return FileResponse(_HTML)


# 云谷回响：主控台 / 简洁聊天页（静态页面，与本页同端口，API 同源无需跨域）
_WEB_DIR = os.path.normpath(os.path.join(_DIR, "..", "web"))


@app.get("/console", include_in_schema=False)
def console_page():
    """流水线主控台：6 阶段可视化 + 分步审核。"""
    path = os.path.join(_WEB_DIR, "console.html")
    if not os.path.exists(path):
        return JSONResponse({"error": "console.html not found"}, status_code=404)
    return FileResponse(path, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-store"})


@app.get("/chat", include_in_schema=False)
def chat_page():
    """简洁聊天页：极简对话式入口。"""
    path = os.path.join(_WEB_DIR, "chat.html")
    if not os.path.exists(path):
        return JSONResponse({"error": "chat.html not found"}, status_code=404)
    return FileResponse(path, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    import uvicorn

    def _preload():
        if os.environ.get("PODCAST_LLM_CHANNEL", "cloud") != "local":
            return
        try:
            llm_local._load()
        except Exception as e:  # noqa: BLE001
            print(f"[webui] 本地模型预载失败：{e}", flush=True)
    threading.Thread(target=_preload, daemon=True).start()
    print("聊天控制台：http://127.0.0.1:7862")
    uvicorn.run(app, host="127.0.0.1", port=7862, log_level="warning")