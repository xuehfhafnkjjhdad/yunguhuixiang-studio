# -*- coding: utf-8 -*-
"""一键流水线编排：主题方向 → 选题 → 写稿 → 导入 → 渲染 → 导出成片。

只做编排，不重写合成逻辑：全部通过 indextts2-studio 既有 REST 接口
（默认 http://127.0.0.1:7860/api/v1，start_server.bat 启动）。

用法：
    python -m pipeline.run "AI 会不会取代播客主播"
    python -m pipeline.run "咖啡文化" --minutes 8 --fmt wav --dry-run
"""
import argparse
import json
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional

import requests

from . import llm, listsource, topic, writer

_DEFAULT_BASE = "http://127.0.0.1:7860/api/v1"

# 导入层「播客 / 访谈」预设参数（lf_import.py），写稿侧约束已对齐
_PODCAST_CLS = "script"
_PODCAST_OPTS = {"group_by": "role", "merge_same_role": False, "max_chars": 110}

_RUNNING = ("running", "")


class PipelineError(RuntimeError):
    """流水线编排失败。"""


# ---------------------------------------------------------------------------
# HTTP 层（模块级函数，便于测试注入）
# ---------------------------------------------------------------------------

def _post(base_url: str, path: str, payload: Dict[str, Any],
          timeout: int = 300) -> Dict[str, Any]:
    try:
        r = requests.post(base_url.rstrip("/") + path,
                          data=json.dumps(payload, ensure_ascii=False),
                          headers={"Content-Type": "application/json"},
                          timeout=timeout)
    except requests.RequestException as e:
        raise PipelineError(f"无法连接 TTS 服务 {base_url}{path}：{e}。"
                            "请先运行 start_server.bat") from e
    if r.status_code >= 400:
        raise PipelineError(f"{path} HTTP {r.status_code}：{r.text[:300]}")
    return r.json()


def _get(base_url: str, path: str, timeout: int = 60) -> Dict[str, Any]:
    try:
        r = requests.get(base_url.rstrip("/") + path, timeout=timeout)
    except requests.RequestException as e:
        raise PipelineError(f"无法连接 TTS 服务 {base_url}{path}：{e}") from e
    if r.status_code >= 400:
        raise PipelineError(f"{path} HTTP {r.status_code}：{r.text[:300]}")
    return r.json()


# ---------------------------------------------------------------------------
# 渲染轮询
# ---------------------------------------------------------------------------

def _unload_tts_model(base_url: str, log=None) -> None:
    """卸载 TTS 模型腾出显存给本地 LLM（错峰使用 12GB 卡）。

    静默失败不影响流程（服务没加载模型/不支持该端点都算正常）。
    TTS 渲染时会自动懒加载回来。
    """
    try:
        import requests as _rq
        r = _rq.post(base_url.rstrip("/") + "/model/unload", timeout=15)
        if r.ok and log:
            log("   （已请 TTS 模型下卡，LLM 独占显存）")
    except Exception:  # noqa: BLE001
        pass


def _render_finished(job: Dict[str, Any]) -> bool:
    """state 离开 running 且 done 达到 total（或明确终止态）视为结束。"""
    state = str(job.get("state") or "").lower()
    if state not in _RUNNING:
        return True
    done, total = int(job.get("done") or 0), int(job.get("total") or 0)
    return total > 0 and done >= total


def _wait_render(base_url: str, sid: str, poll: float,
                 timeout: float, on_progress: Optional[Callable] = None):
    t0 = time.time()
    last = ""
    while True:
        resp = _get(base_url, f"/lf/scripts/{sid}/render")
        # 状态嵌套在 render 键下（longform_api.lf_render_status）；None 表示无进行中任务
        job = resp.get("render") or {}
        msg = (f"渲染中 {job.get('done')}/{job.get('total')} "
               f"({(job.get('line_progress') or 0) * 100:.0f}%) "
               f"ETA {f'{eta}s' if (eta := job.get('eta')) is not None else '-'}")
        if msg != last and on_progress:
            on_progress(msg)
            last = msg
        if job:
            if _render_finished(job):
                errs = job.get("errors") or []
                if errs:
                    raise PipelineError(f"渲染出现错误：{errs[-1]}")
                if job.get("done") != job.get("total"):
                    raise PipelineError(
                        f"渲染提前结束（state={job.get('state')}，"
                        f"{job.get('done')}/{job.get('total')}）：{job.get('message')}")
                # 「用完即关」：音频已生成，TTS 模型立即下卡（导出/质检不再需要它）
                _unload_tts_model(base_url, on_progress)
                return job
        else:
            # 无进行中任务：看行渲染状态兜底（job 对象完成即被清理）
            statuses = resp.get("statuses") or {}
            done_n = sum(1 for v in statuses.values()
                         if v in ("done", "ok", "finished", True))
            total_n = len(statuses) or 1
            if done_n >= total_n and total_n > 1:
                return {"done": done_n, "total": total_n, "state": "done"}
        if time.time() - t0 > timeout:
            raise PipelineError(f"渲染超时（>{timeout:.0f}s）：{msg}")
        time.sleep(poll)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _file_title(path: str) -> str:
    """台本文件名 → 台本标题（去掉扩展名，限 40 字）。"""
    import os
    return (os.path.splitext(os.path.basename(path))[0] or "离线台本")[:40]


def run(direction: str = "",
        minutes: int = 5,
        hosts: Optional[List[Dict[str, str]]] = None,
        base_url: Optional[str] = None,
        export_fmt: str = "mp3",
        gap: float = 0.5,
        poll: float = 3.0,
        render_timeout: float = 3600.0,
        dry_run: bool = False,
        chat_fn: Optional[Callable[..., str]] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        script_file: Optional[str] = None,
        list_source: Optional[str] = None,
        verify: bool = False,
        ) -> Dict[str, Any]:
    """输入主题方向（或 script_file 台本文件），产出播客成片。

    script_file 模式（离线/兜底）：跳过选题与写稿，直接用现成台本
    「名字：台词」文本出片。用途：①没有 LLM Key 时联调渲染链路；
    ②现场预案——LLM 断网时用预置台本兜底（P2-12）。
    dry_run=True 时执行到台本提交为止，不渲染不导出（快速联调/演示预览）。
    """
    base = (base_url or __import__("os").environ.get("PODCAST_TTS_BASE")
            or _DEFAULT_BASE).rstrip("/")
    log = on_progress or (lambda s: print(s, flush=True))
    hosts = hosts or writer.DEFAULT_HOSTS

    if script_file:
        with open(script_file, "r", encoding="utf-8") as f:
            text = f.read()
        # 离线模式允许台本自带任意角色名：从「名字：台词」前缀提取名单
        import re
        found = sorted(set(re.findall(
            r"^\s*([^：:\n]{1,20})\s*[：:]", text, re.M)))
        names = found or [h["name"] for h in hosts]
        v = writer.validate_script(text, names + ["旁白"], min_lines=1)
        if not v["ok"]:
            raise PipelineError(
                f"台本文件不合格（{len(v['lines'])} 行）：{'；'.join(v['issues'][:5])}"
                "。要求每行「名字：台词」。")
        script = {"title": _file_title(script_file), "text": text,
                  "lines": v["lines"], "chars": v["chars"], "issues": v["issues"]}
        sel = {"topic": {"title": script["title"], "angle": "", "hook": ""},
               "candidates": []}
        picked = sel["topic"]
        log(f"离线模式：台本《{script['title']}》 {len(script['lines'])} 行 / "
            f"{script['chars']} 字（角色：{'、'.join(names)}）")
    else:
        # ① 自动选题（LLM 失败自动兜底；可选列表源资料：热榜 → 选题两段式）
        log("① 自动选题…")
        _unload_tts_model(base, log)   # 本地 LLM 阶段先腾出显存（TTS 渲染时再懒加载）
        material = None
        if list_source:
            try:
                material = listsource.run(list_source)
                log(f"   已抓取列表源 {list_source}，共 {len(material.splitlines())} 行资料")
            except Exception as e:  # noqa: BLE001
                # 热榜抓取失败不阻断流水线：降级为普通选题
                log(f"   ⚠ 列表源 {list_source} 抓取失败（{e}），降级为普通选题")
            direction = direction or "当前科技与社会热点"
        elif direction:
            # 主题模式：若配置了搜索源，按主题检索网络资料（无配置自动跳过）
            try:
                from . import websearch
                mat = websearch.search_material(direction)
                if mat:
                    material = mat
                    log(f"   已按主题检索网络资料，{len(mat.splitlines())} 行")
            except Exception:  # noqa: BLE001
                pass
        sel = topic.run(direction, chat_fn=chat_fn, material=material)
        picked = sel["topic"]
        log(f"   定稿：《{picked.get('title')}》")

        # ② 写稿（两次机会，不合格抛错）
        log("② 生成对谈台本…")
        script = writer.write_script(picked, hosts=hosts, minutes=minutes,
                                     chat_fn=chat_fn)
        log(f"   《{script['title']}》 {len(script['lines'])} 行 / {script['chars']} 字")

    # ③ 导入 longform（token → plan → commit → sid）
    log("③ 提交长篇工作台…")
    imp = _post(base, "/lf/import/text",
                {"text": script["text"], "filename": script["title"] + ".txt"})
    plan = _post(base, "/lf/import/plan",
                 {"token": imp["token"], "cls": _PODCAST_CLS,
                  "opts": _PODCAST_OPTS})
    groups = plan.get("groups") or []
    if not groups:
        raise PipelineError("导入识别出 0 个分组，检查台本格式")
    commit = _post(base, "/lf/import/commit",
                   {"groups": groups, "title": script["title"],
                    "cls": _PODCAST_CLS})
    sid = commit.get("sid") or commit.get("script_id") or commit.get("id")
    if not sid:
        raise PipelineError(f"commit 未返回台本 id：{str(commit)[:300]}")
    log(f"   台本已建立 sid={sid}，{len(groups)} 个角色分组")

    if dry_run:
        return {"topic": picked, "candidates": sel["candidates"],
                "script": script, "sid": sid, "groups": groups,
                "dry_run": True}

    # ④ 渲染（断点续跑由服务端负责；先释放本地 LLM 显存，避免与 TTS 抢 12GB）
    log("④ 按角色批量配音…")
    from . import llm_local
    llm_local.unload()
    _post(base, f"/lf/scripts/{sid}/render", {"mode": "all"})
    _wait_render(base, sid, poll, render_timeout, on_progress=log)
    log("   渲染完成")

    # ⑤ 导出成片（端点参数名是 format，不是 fmt）
    log("⑤ 混音导出…")
    out = _post(base, f"/lf/scripts/{sid}/export",
                {"format": export_fmt, "gap": gap, "channels": 1,
                 "quality": "high"})
    log(f"   成片：{out.get('file')}（{out.get('duration', 0):.1f}s，"
        f"{out.get('size', 0) / 1048576:.1f}MB）")

    # ⑥ 可选：成片质检（AI 配音完自己听一遍，检查漏读）
    result = {"topic": picked, "candidates": sel["candidates"],
              "script": script, "sid": sid, "groups": groups,
              "export": out, "dry_run": False}
    if verify:
        from . import asr
        audio = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..",
            "longform", "scripts", str(sid), "export", out.get("file") or ""))
        log("⑥ 成片质检（faster-whisper 回听比对）…")
        try:
            rep = asr.verify_episode(audio, script["lines"])
        except asr.ASRError as e:
            rep = {"ok": False, "skipped": True, "reason": str(e)}
        if rep.get("skipped"):
            log(f"   ⚠ 质检跳过：{rep.get('reason')}")
        elif rep.get("ok"):
            log(f"   质检：{rep['lines_ok']}/{rep['lines_total']} 行正常"
                f"，疑似问题 {rep['lines_weak']} 行")
            for mrow in rep["missing"][:5]:
                log(f"   - 第{mrow['index']}行 [{mrow['speaker']}] "
                    f"相似率{mrow['ratio']}：{mrow['text']}")
        # 「用完即关」：质检完成后让 ASR 服务卸载 whisper（下次用时再加载）
        asr.unload()
        result["verify"] = rep

    # ⑦ 产物落盘到用户指定的工作目录（成片 + SRT + 质检报告）
    try:
        from . import workspace as _ws
        exp_dir = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..",
            "longform", "scripts", str(sid), "export"))
        mp3 = os.path.join(exp_dir, out.get("file") or "")
        srt_name = out.get("srt")
        srt = os.path.join(exp_dir, srt_name) if srt_name else None
        wsd = _ws.save_artifacts(mp3, srt, title=script["title"], sid=str(sid),
                                 report=result.get("verify"))
        result["workspace"] = wsd
        log(f"   已存入工作目录：{wsd['dir']}")
    except Exception as e:  # noqa: BLE001
        log(f"   ⚠ 产物落盘失败（不影响成片）：{e}")
    return result


def _cli() -> None:
    ap = argparse.ArgumentParser(description="云谷回响 · 一键播客流水线")
    ap.add_argument("direction", nargs="?", default="",
                    help="主题方向，如「AI 会不会取代播客主播」")
    ap.add_argument("--script-file", default=None,
                    help="离线模式：现成台本文件（「名字：台词」格式），"
                         "跳过选题写稿，无 LLM 也可出片")
    ap.add_argument("--list", dest="list_source", default=None,
                    help="列表源（如 hn）：抓热榜作为选题资料，主题方向可留空")
    ap.add_argument("--verify", action="store_true",
                    help="成片质检：faster-whisper 回听成片并与台本比对漏读（需 ASR 服务）")
    ap.add_argument("--minutes", type=int, default=5, help="目标时长（分钟）")
    ap.add_argument("--base", default=None, help="TTS 服务地址，默认 7860")
    ap.add_argument("--fmt", default="mp3", choices=["mp3", "wav", "flac", "ogg"])
    ap.add_argument("--gap", type=float, default=0.5, help="句间停顿秒数")
    ap.add_argument("--dry-run", action="store_true",
                    help="只选题+写稿+建台本，不渲染")
    a = ap.parse_args()
    if not a.direction and not a.script_file and not a.list_source:
        ap.error("请提供主题方向、--list 列表源，或用 --script-file 指定离线台本")
    result = run(a.direction, minutes=a.minutes, base_url=a.base,
                 export_fmt=a.fmt, gap=a.gap, dry_run=a.dry_run,
                 script_file=a.script_file, list_source=a.list_source,
                 verify=a.verify)
    print(json.dumps({"sid": result["sid"],
                      "title": result["script"]["title"],
                      "export": result.get("export")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(_cli())