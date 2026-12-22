# -*- coding: utf-8 -*-
"""云谷回响 · 通用 HTTP 客户端（零依赖，任何智能体/脚本直接调用）。

通过本机 HTTP 接口（7862）驱动播客流水线，适配任意能"执行命令 / 发 HTTP"
的智能体办公软件（豆包、WorkBuddy、Tara、Codex、Claude Code…）。

先决条件：控制台服务在线（7862），出音频还需 TTS 服务在线（7860）。

用法（在任意目录执行，用任意 Python 3.8+）：
    python -m pipeline.kghx_client status                          # 查状态
    python -m pipeline.kghx_client topics "大睡理论"                # 拿候选选题（打印后任务暂停）
    python -m pipeline.kghx_client pick <task_id> 1                # 选第 1 个候选 → 生成台本
    python -m pipeline.kghx_client go   <task_id>                  # 确认台本 → 渲染出片
    python -m pipeline.kghx_client run  "大睡理论" --minutes 5      # 全自动一把梭（选题→写稿→出片→质检）

环境变量：
    KGHX_API  控制台地址，默认 http://127.0.0.1:7862
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("KGHX_API", "http://127.0.0.1:7862").rstrip("/")


def _http(method, path, body=None, timeout=30):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _wait(task_id, want_stage=None, timeout=1800, quiet=False):
    """轮询任务，直到到达指定环节（paused）或结束（done/failed）。"""
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        d = _http("GET", f"/api/task/{task_id}")
        log = (d.get("log") or [""])[-1]
        if not quiet and log != last:
            print("  ·", log)
            last = log
        st = d.get("status")
        if want_stage and d.get("stage") == want_stage and st == "paused":
            return d
        if st in ("done", "failed"):
            return d
        time.sleep(3)
    raise TimeoutError(f"等待超时（task={task_id}）")


def cmd_status(_a):
    try:
        cfg = _http("GET", "/api/../api/config") if False else None
    except Exception:  # noqa: BLE001
        cfg = None
    # 控制台在线 + TTS 在线
    try:
        import urllib.request as u
        tts = u.urlopen("http://127.0.0.1:7860/", timeout=3).status == 200
    except Exception:  # noqa: BLE001
        tts = False
    print(json.dumps({"console": "online", "tts_online": tts,
                      "api": API}, ensure_ascii=False, indent=2))


def cmd_topics(a):
    r = _http("POST", "/api/chat", {"text": a.text, "minutes": a.minutes})
    tid = r["task_id"]
    print(f"任务已创建 task_id={tid}，intent={r.get('intent')}，时长={r.get('minutes')}分钟")
    d = _wait(tid, want_stage="topic_pick", quiet=not a.verbose)
    cands = (d.get("pending") or {}).get("candidates") or []
    print(f"\n=== 候选选题（{len(cands)} 个）===")
    for i, c in enumerate(cands, 1):
        print(f"{i}. {c.get('title')}")
        if c.get("angle"):
            print(f"   切入：{c['angle']}")
    print(f"\n下一步：python -m pipeline.kghx_client pick {tid} <序号>   （选定的候选会生成台本）")
    if a.json:
        print(json.dumps({"task_id": tid, "candidates": cands},
                         ensure_ascii=False))


def cmd_pick(a):
    r = _http("POST", f"/api/task/{a.task_id}/pick", {"pick": a.index})
    if not r.get("ok"):
        print("失败：", r.get("error"))
        return
    print(f"已选定：《{r['chosen']['title']}》，生成台本中…")
    d = _wait(a.task_id, want_stage="script_review", quiet=False)
    s = (d.get("pending") or {}).get("script") or {}
    if not s:
        print("未拿到台本：", (d.get("result") or {}).get("error"))
        return
    print(f"\n=== 台本《{s.get('title')}》 {s.get('chars')} 字 ===")
    print(s.get("text", "")[:1200])
    print(f"\n下一步：python -m pipeline.kghx_client go {a.task_id}   （确认后渲染出片）")
    print("若需修改：调用 /api/task/{id}/review 传 feedback，或直接在软件界面审核。")


def cmd_go(a):
    r = _http("POST", f"/api/task/{a.task_id}/review", {"ok": True})
    if not r.get("ok"):
        print("失败：", r.get("error"))
        return
    print("已确认台本，渲染出片中（约几分钟）…")
    d = _wait(a.task_id, timeout=1800)
    res = d.get("result") or {}
    if d.get("status") == "done":
        print("\n✅ 完成！")
        ex = res.get("export") or {}
        print("  成片:", ex.get("file"), f"({ex.get('duration', 0):.0f}s)")
        print("  落盘:", (res.get("workspace") or {}).get("dir"))
        v = res.get("verify") or {}
        if v.get("ok"):
            print(f"  质检: {v.get('lines_ok')}/{v.get('lines_total')} 行正常")
    else:
        print("❌ 失败：", res.get("error"))


def cmd_run(a):
    # 全自动：文本加"全自动"触发 auto 模式
    text = a.text if ("全自动" in a.text or "一键" in a.text) else "全自动出片：" + a.text
    r = _http("POST", "/api/chat", {"text": text, "minutes": a.minutes})
    tid = r["task_id"]
    print(f"全自动任务 task_id={tid}（时长 {r.get('minutes')} 分钟），执行中…")
    d = _wait(tid, timeout=1800, quiet=False)
    res = d.get("result") or {}
    if d.get("status") == "done":
        ex = res.get("export") or {}
        print("\n✅ 完成！")
        print("  台本:", res.get("title"))
        print("  成片:", ex.get("file"), f"({ex.get('duration', 0):.0f}s)")
        print("  落盘:", (res.get("workspace") or {}).get("dir"))
        v = res.get("verify") or {}
        if v.get("ok"):
            print(f"  质检: {v.get('lines_ok')}/{v.get('lines_total')} 行正常")
    else:
        print("❌ 失败：", res.get("error"))


def main():
    p = argparse.ArgumentParser(description="云谷回响通用客户端（选题/写稿/出片）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", help="查服务状态")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("topics", help="拿候选选题")
    sp.add_argument("text")
    sp.add_argument("--minutes", type=int, default=3)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--verbose", action="store_true")
    sp.set_defaults(func=cmd_topics)

    sp = sub.add_parser("pick", help="选定候选并生成台本")
    sp.add_argument("task_id")
    sp.add_argument("index", type=int)
    sp.set_defaults(func=cmd_pick)

    sp = sub.add_parser("go", help="确认台本并渲染出片")
    sp.add_argument("task_id")
    sp.set_defaults(func=cmd_go)

    sp = sub.add_parser("run", help="全自动一把梭（选题→写稿→出片→质检）")
    sp.add_argument("text")
    sp.add_argument("--minutes", type=int, default=3)
    sp.set_defaults(func=cmd_run)

    a = p.parse_args()
    try:
        a.func(a)
    except urllib.error.URLError as e:
        print(f"无法连接控制台 {API}：{e}。请先启动控制台服务（7862）。")
        sys.exit(1)
    except TimeoutError as e:
        print(e)
        sys.exit(1)


if __name__ == "__main__":
    main()