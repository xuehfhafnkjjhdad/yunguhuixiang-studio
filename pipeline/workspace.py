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


def resolve_workspace(override: Optional[str] = None) -> str:
    """取工作目录并确保存在；override 用于回归等场景临时改落盘位置。"""
    d = override or cfg.load().get("workspace_dir") or os.path.expanduser(
        "~/KongGuHuiXiang_Workspace")
    os.makedirs(d, exist_ok=True)
    return d


def _safe(name: str) -> str:
    bad = '\\/:*?"<>|\r\n\t'
    s = "".join("_" if c in bad else c for c in str(name or "")).strip()
    return s[:60] or "episode"


def _next_episode_no(ws: str) -> int:
    """扫描已有 EPxxx_ 目录，返回下一个期号（从 1 开始）。"""
    import re
    pat = re.compile(r"^EP(\d{3,})_")
    nums = []
    try:
        for name in os.listdir(ws):
            m = pat.match(name)
            if m and os.path.isdir(os.path.join(ws, name)):
                nums.append(int(m.group(1)))
    except OSError:
        pass
    return max(nums, default=0) + 1


def save_artifacts(mp3_path: str,
                   srt_path: Optional[str] = None,
                   title: str = "",
                   sid: str = "",
                   report: Optional[Dict[str, Any]] = None,
                   workspace_dir: Optional[str] = None) -> Dict[str, Any]:
    """复制产物进工作目录的 EPxxx_标题 子文件夹。

    workspace_dir 不传时用 config.workspace_dir（正式期 episodes/）；
    回归基线等实验场景可显式传入 experiments/ 下的目录。
    返回 {"dir": ..., "mp3": ..., "srt": ..., "report": ...}
    """
    ws = resolve_workspace(workspace_dir)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    ep_no = _next_episode_no(ws)
    ep_label = "EP%03d" % ep_no
    sub = os.path.join(ws, f"{ep_label}_{_safe(title)}")
    os.makedirs(sub, exist_ok=True)
    out: Dict[str, Any] = {"dir": sub, "episode": ep_label,
                           "mp3": None, "srt": None, "report": None}
    if mp3_path and os.path.isfile(mp3_path):
        dst = os.path.join(sub, os.path.basename(mp3_path))
        shutil.copy2(mp3_path, dst)
        out["mp3"] = dst
    if srt_path and os.path.isfile(srt_path):
        dst = os.path.join(sub, os.path.basename(srt_path))
        shutil.copy2(srt_path, dst)
        out["srt"] = dst
    meta = {"episode": ep_label, "title": title, "sid": sid,
            "saved_at": stamp, "srt": bool(out["srt"]),
            "mp3": bool(out["mp3"]), "verify": report}
    try:
        with open(os.path.join(sub, "report.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        out["report"] = os.path.join(sub, "report.json")
    except OSError:
        pass
    return out