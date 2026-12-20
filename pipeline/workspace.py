# -*- coding: utf-8 -*-
"""产物落盘：把成片 / 字幕 / 质检报告统一复制到「工作目录」。

用户可指定工作目录（config.workspace_dir），所有产出集中可见：
    <工作目录>/<日期>_<标题>/  xxx.mp3  xxx.srt  report.json
"""
import json
import os
import shutil
import time
from typing import Any, Dict, Optional

from . import config as cfg


def resolve_workspace() -> str:
    """取工作目录并确保存在。"""
    d = cfg.load().get("workspace_dir") or os.path.expanduser(
        "~/KongGuHuiXiang_Workspace")
    os.makedirs(d, exist_ok=True)
    return d


def _safe(name: str) -> str:
    bad = '\\/:*?"<>|\r\n\t'
    s = "".join("_" if c in bad else c for c in str(name or "")).strip()
    return s[:60] or "episode"


def save_artifacts(mp3_path: str,
                   srt_path: Optional[str] = None,
                   title: str = "",
                   sid: str = "",
                   report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """复制产物进工作目录的子文件夹。

    返回 {"dir": ..., "mp3": ..., "srt": ..., "report": ...}
    """
    ws = resolve_workspace()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    sub = os.path.join(ws, f"{stamp}_{_safe(title)}")
    os.makedirs(sub, exist_ok=True)
    out: Dict[str, Any] = {"dir": sub, "mp3": None, "srt": None,
                           "report": None}
    if mp3_path and os.path.isfile(mp3_path):
        dst = os.path.join(sub, os.path.basename(mp3_path))
        shutil.copy2(mp3_path, dst)
        out["mp3"] = dst
    if srt_path and os.path.isfile(srt_path):
        dst = os.path.join(sub, os.path.basename(srt_path))
        shutil.copy2(srt_path, dst)
        out["srt"] = dst
    meta = {"title": title, "sid": sid, "saved_at": stamp,
            "srt": bool(out["srt"]), "mp3": bool(out["mp3"]),
            "verify": report}
    try:
        with open(os.path.join(sub, "report.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        out["report"] = os.path.join(sub, "report.json")
    except OSError:
        pass
    return out