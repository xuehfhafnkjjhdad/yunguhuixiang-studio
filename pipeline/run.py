# -*- coding: utf-8 -*-
"""一键流水线编排：台本来源 → 导入 → 渲染 → 导出成片。

只做编排，不重写合成逻辑：全部通过 indextts2-studio 既有 REST 接口
（默认 http://127.0.0.1:7860/api/v1，start_server.bat 启动）。

三种台本来源：
    1. JSON 台本契约 v1（主链路，WorkBuddy 生成）：--script-json 文件 / script_json 参数
    2. 主题方向（离线兜底）：位置参数 direction，本地 LLM 选题写稿
    3. 「名字：台词」文本（离线兜底）：--script-file

用法：
    python -m pipeline.run --script-json examples/script_contract_sample.json
    python -m pipeline.run --script-json examples/script_contract_sample.json --review
    python -m pipeline.run --script-json examples/script_contract_sample.json --dry-run
    python -m pipeline.run --script-json examples/script_contract_sample.json --verify
    python -m pipeline.run --regression            # 固定台本一键回归 + 客观质检 + 基线存档
"""
import argparse
import json
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional

import requests

from . import listsource, schema as script_schema, topic, writer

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
    return (os.path.splitext(os.path.basename(path))[0] or "离线台本")[:40]


def _script_from_norm(norm: Dict[str, Any]) -> Dict[str, Any]:
    """规范化 JSON 台本 -> 流水线内部统一的 script 字典（含纯文本台本）。"""
    return {"title": norm["title"],
            "text": script_schema.to_plain_text(norm),
            "lines": [{"speaker": l["speaker"], "text": l["text"]}
                      for l in norm["lines"]],
            "chars": norm["stats"]["chars"], "issues": []}


# ---------------------------------------------------------------------------
# 审阅闸门（ADR A7/A8）：--review 时生成 Markdown 并自动打开，确认后才继续
# ---------------------------------------------------------------------------

def _safe_name(name: str) -> str:
    bad = '\\/:*?"<>|\r\n\t'
    s = "".join("_" if c in bad else c for c in str(name or "")).strip()
    return s[:40] or "script"


def _open_review_file(path: str) -> bool:
    """用系统默认程序打开审阅稿；无桌面环境/被禁用时返回 False（不抛错）。"""
    if os.environ.get("PODCAST_NO_OPEN") == "1":
        return False
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            import webbrowser
            webbrowser.open("file://" + path)
        return True
    except Exception:  # noqa: BLE001
        return False


def _wait_review_confirm(path: str) -> bool:
    """等待人工确认：回车继续，输入 n 取消；非交互（EOF）视为未通过。"""
    try:
        ans = input("审阅 Markdown 后按回车继续出片；输入 n 取消：").strip().lower()
    except EOFError:
        return False
    return ans not in ("n", "no", "q", "quit", "取消", "不")


def _review_gate(script: Dict[str, Any], norm: Optional[Dict[str, Any]],
                 log: Callable[[str], None]) -> Dict[str, Any]:
    """写审阅 Markdown → 自动打开 → 等待确认；返回 {path, approved, opened}。"""
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "reviews")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(
        d, time.strftime("%Y%m%d_%H%M%S") + "_" + _safe_name(script["title"]) + ".md")
    doc = script_schema.to_markdown(norm or script_schema.from_plain_lines(
        script["title"], script["lines"]))
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    opened = _open_review_file(path)
    log(f"   审阅稿：{path}")
    log("   已自动打开审阅稿，等待确认（回车继续 / n 取消）…" if opened
        else "   未能自动打开审阅稿，请手动查看该文件后回终端确认…")
    approved = _wait_review_confirm(path)
    log("   审阅通过，继续出片" if approved else "   审阅未通过，已取消出片")
    return {"path": path, "approved": bool(approved), "opened": bool(opened)}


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
        script_json: Optional[Any] = None,
        review: bool = False,
        workspace_dir: Optional[str] = None,
        verify_baseline: Optional[Dict[str, Any]] = None,
        ) -> Dict[str, Any]:
    """输入 JSON 台本 / 主题方向 / 文本台本，产出播客成片。

    script_json（主链路）：JSON 台本契约 v1（dict / JSON 字符串 / .json 路径），
    校验前置后由薄适配层序列化成 longform groups 直接 commit 建台本。
    script_file（离线/兜底）：直接用现成「名字：台词」文本出片。
    review=True：提交长篇前生成 Markdown 审阅稿并自动打开，人工确认后才继续。
    dry_run=True：执行到台本提交为止，不渲染不导出。
    verify=True：出片后跑客观质检（漏读率 / 时长偏差 / 静音异常 / 导出完整性，
    见 pipeline/qa.py）；verify_baseline 传入时时长偏差对比该基线时长。
    workspace_dir：临时覆盖落盘目录（回归基线用，避免写进正式期 episodes/）。
    """
    base = (base_url or os.environ.get("PODCAST_TTS_BASE")
            or _DEFAULT_BASE).rstrip("/")
    log = on_progress or (lambda s: print(s, flush=True))
    hosts = hosts or writer.DEFAULT_HOSTS
    if script_json is not None and script_file:
        raise PipelineError("script_json 与 script_file 只能二选一")

    contract_notes: List[str] = []
    contract_warnings: List[str] = []
    norm_script: Optional[Dict[str, Any]] = None
    review_info: Optional[Dict[str, Any]] = None

    if script_json is not None:
        # ⓪ JSON 台本契约：校验前置 → 规范化
        norm = script_schema.normalize(script_json)
        contract_warnings.extend(norm["warnings"])
        if not norm["ok"]:
            raise PipelineError("JSON 台本不合格：" + "；".join(norm["errors"][:8]))
        norm_script = norm["script"]
        for w in contract_warnings:
            log(f"   ⚠ {w}")
        script = _script_from_norm(norm_script)
        sel = {"topic": {"title": script["title"],
                         "angle": norm_script.get("topic") or "", "hook": ""},
               "candidates": []}
        picked = sel["topic"]
        log(f"JSON 台本：《{script['title']}》 {len(script['lines'])} 行 / "
            f"{script['chars']} 字（角色：{'、'.join(norm_script['stats']['speakers'])}）")
    elif script_file:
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

    # ②.5 可选：人工审阅闸门（默认关闭，--review 打开）
    if review:
        review_info = _review_gate(script, norm_script, log)
        if not review_info["approved"]:
            return {"topic": picked, "candidates": sel["candidates"],
                    "script": script, "sid": None, "groups": [],
                    "review": review_info, "review_rejected": True,
                    "dry_run": bool(dry_run)}

    # ③ 导入 longform
    log("③ 提交长篇工作台…")
    if norm_script is not None:
        # JSON 契约薄适配层：按 角色 x 例外情绪 生成 groups，直接 commit
        ad = script_schema.to_longform_groups(norm_script)
        contract_notes.extend(ad["notes"])
        contract_warnings.extend(ad["warnings"])
        for n in ad["notes"]:
            log(f"   {n}")
        for w in ad["warnings"]:
            log(f"   ⚠ {w}")
        groups = ad["groups"]
        commit = _post(base, "/lf/import/commit",
                       {"groups": groups, "title": script["title"],
                        "cls": _PODCAST_CLS})
        sid = commit.get("sid") or commit.get("script_id") or commit.get("id")
        if not sid:
            raise PipelineError(f"commit 未返回台本 id：{str(commit)[:300]}")
        log(f"   台本已建立 sid={sid}，{len(groups)} 个角色分组（JSON 契约薄适配）")
    else:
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

    contract_info = None
    if norm_script is not None:
        contract_info = {"schema_version": script_schema.SCHEMA_VERSION,
                         "characters": norm_script["characters"],
                         "notes": contract_notes,
                         "warnings": contract_warnings}

    if dry_run:
        out = {"topic": picked, "candidates": sel["candidates"],
               "script": script, "sid": sid, "groups": groups,
               "dry_run": True}
        if contract_info:
            out["contract"] = contract_info
        if review_info:
            out["review"] = review_info
        return out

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

    # ⑥ 可选：成片质检（客观项：漏读率 / 时长偏差 / 静音异常 / 导出完整性）
    result = {"topic": picked, "candidates": sel["candidates"],
              "script": script, "sid": sid, "groups": groups,
              "export": out, "dry_run": False}
    if contract_info:
        result["contract"] = contract_info
    if review_info:
        result["review"] = review_info
    exp_dir = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..",
        "longform", "scripts", str(sid), "export"))
    mp3 = os.path.join(exp_dir, out.get("file") or "")
    srt_name = out.get("srt")
    srt = os.path.join(exp_dir, srt_name) if srt_name else None
    if verify:
        from . import asr, qa
        log("⑥ 客观质检（漏读率 / 时长偏差 / 静音异常 / 导出完整性）…")
        rep = qa.evaluate(mp3, script["lines"], srt_path=srt, gap=gap,
                          baseline=verify_baseline, title=script["title"])
        for ln in qa.format_lines(rep):
            log("   " + ln)
        # 「用完即关」：质检完成后让 ASR 服务卸载 whisper（下次用时再加载）
        try:
            asr.unload()
        except Exception:  # noqa: BLE001
            pass
        result["verify"] = rep

    # ⑦ 产物落盘到用户指定的工作目录（成片 + SRT + 质检报告）
    try:
        from . import workspace as _ws
        wsd = _ws.save_artifacts(mp3, srt, title=script["title"], sid=str(sid),
                                 report=result.get("verify"),
                                 workspace_dir=workspace_dir)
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
                    help="离线兜底：现成台本文件（「名字：台词」格式），"
                         "跳过选题写稿，无 LLM 也可出片")
    ap.add_argument("--script-json", default=None,
                    help="JSON 台本契约 v1 文件路径（主链路，WorkBuddy 生成）")
    ap.add_argument("--review", action="store_true",
                    help="台本审阅开关：生成 Markdown 并自动打开，确认后才继续出片")
    ap.add_argument("--list", dest="list_source", default=None,
                    help="列表源（如 hn）：抓热榜作为选题资料，主题方向可留空")
    ap.add_argument("--verify", action="store_true",
                    help="客观质检：漏读率（faster-whisper 回听）+ 时长偏差 + 静音异常 + 导出完整性")
    ap.add_argument("--regression", action="store_true",
                    help="一键回归：固定 10 句基线台本出片 + 客观质检，落盘 experiments/baseline/")
    ap.add_argument("--label", default=None, help="回归批次名（默认 run_时间戳）")
    ap.add_argument("--set-baseline", action="store_true",
                    help="回归后把本次结果存档/更新为基线（baseline.json）")
    ap.add_argument("--minutes", type=int, default=5, help="目标时长（分钟）")
    ap.add_argument("--base", default=None, help="TTS 服务地址，默认 7860")
    ap.add_argument("--fmt", default="mp3", choices=["mp3", "wav", "flac", "ogg"])
    ap.add_argument("--gap", type=float, default=0.5, help="句间停顿秒数")
    ap.add_argument("--dry-run", action="store_true",
                    help="只选题+写稿+建台本，不渲染")
    a = ap.parse_args()
    if a.regression:
        from . import qa
        summary = qa.run_regression(label=a.label, set_baseline=a.set_baseline,
                                    base_url=a.base, export_fmt=a.fmt, gap=a.gap)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary.get("overall") in ("ok", "warn") else 2
    if not a.direction and not a.script_file and not a.script_json and not a.list_source:
        ap.error("请提供主题方向、--list 列表源，或用 --script-json / --script-file 指定台本")
    if a.script_file and a.script_json:
        ap.error("--script-file 与 --script-json 只能二选一")
    result = run(a.direction, minutes=a.minutes, base_url=a.base,
                 export_fmt=a.fmt, gap=a.gap, dry_run=a.dry_run,
                 script_file=a.script_file,
                 script_json=(a.script_json if a.script_json else None),
                 list_source=a.list_source, verify=a.verify, review=a.review)
    if result.get("review_rejected"):
        print(json.dumps({"cancelled": True, "reason": "review_rejected",
                          "review": result.get("review")},
                         ensure_ascii=False, indent=2))
        return
    print(json.dumps({"sid": result["sid"],
                      "title": result["script"]["title"],
                      "export": result.get("export")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(_cli())