# -*- coding: utf-8 -*-
"""落盘任务记录：JSONL 快照，进程重启后仍可查询/重试/取消。

每条记录一次状态变更即追加一行完整快照；读取时按 task_id 取最后一条。
进程重启后遗留的 running 任务自动收敛为 failed(process_interrupted)。
"""
import json
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(_ROOT, "data")
TASKS_PATH = os.environ.get("PODCAST_TASKS_PATH") or os.path.join(
    DATA_DIR, "tasks.jsonl")
_LOCK = threading.RLock()
_MAX_LOG = 40
_CONVERGED = False
# 本进程标识：孤儿收敛只处理「不是本进程创建」的 running 记录，
# 避免把刚刚提交、仍在后台线程里跑的任务误判为 process_interrupted
_OWNER = "%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ensure() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def _append(rec: Dict[str, Any]) -> None:
    _ensure()
    with _LOCK:
        with open(TASKS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _read_snapshots() -> List[Dict[str, Any]]:
    if not os.path.isfile(TASKS_PATH):
        return []
    out = []
    with open(TASKS_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def latest() -> Dict[str, Dict[str, Any]]:
    """取每个 task_id 的最新快照，并做一次孤儿任务收敛。"""
    global _CONVERGED
    with _LOCK:
        by_id: Dict[str, Dict[str, Any]] = {}
        for rec in _read_snapshots():
            tid = rec.get("task_id")
            if tid:
                by_id[tid] = rec
        if not _CONVERGED:
            _CONVERGED = True
            for tid, rec in by_id.items():
                if rec.get("status") == "running" and rec.get("owner") != _OWNER:
                    broken = dict(rec)
                    broken["status"] = "failed"
                    broken["reason"] = "process_interrupted"
                    broken["updated_at"] = _now()
                    broken["log"] = list(rec.get("log") or []) + [
                        "[%s] 进程中断，任务已标记失败，可重试" % _now()]
                    broken["log"] = broken["log"][-_MAX_LOG:]
                    _append(broken)
                    by_id[tid] = broken
        return by_id


def create(task_id: str, script_text: str, params: Optional[Dict[str, Any]] = None,
           label: str = "") -> Dict[str, Any]:
    rec = {
        "task_id": task_id,
        "status": "running",
        "stage": "submitted",
        "reason": "",
        "result": None,
        "log": ["[%s] 已提交渲染" % _now()],
        "script_text": script_text,
        "params": params or {},
        "owner": _OWNER,
        "label": label or (script_text.splitlines()[0][:60] if script_text else ""),
        "created_at": _now(),
        "updated_at": _now(),
    }
    _append(rec)
    return rec


def update(task_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    cur = latest().get(task_id)
    if not cur:
        return None
    rec = dict(cur)
    rec.update(fields)
    if fields.get("status") in ("running", "done") and "reason" not in fields:
        rec["reason"] = ""
    rec["updated_at"] = _now()
    _append(rec)
    return rec


def append_log(task_id: str, msg: str) -> None:
    cur = latest().get(task_id)
    if not cur:
        return
    log = list(cur.get("log") or [])
    log.append("[%s] %s" % (_now(), msg))
    rec = dict(cur)
    rec["log"] = log[-_MAX_LOG:]
    rec["updated_at"] = _now()
    _append(rec)


def get(task_id: str) -> Optional[Dict[str, Any]]:
    return latest().get(task_id)


def list_tasks(limit: int = 20) -> List[Dict[str, Any]]:
    """按创建时间倒序列出，返回给智能体的精简视图（不含完整台本）。"""
    items = list(latest().values())
    items.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    out = []
    for r in items[:limit]:
        out.append({
            "task_id": r.get("task_id"),
            "status": r.get("status"),
            "stage": r.get("stage"),
            "reason": r.get("reason"),
            "label": r.get("label"),
            "created_at": r.get("created_at"),
            "updated_at": r.get("updated_at"),
            "result": r.get("result"),
            "log_tail": (r.get("log") or [])[-8:],
        })
    return out
