# -*- coding: utf-8 -*-
"""ASR 集成：成片质检（P1-8）。

调用独立 ASR 服务（asr/asr_server.py，faster-whisper 高精度转写，
默认 http://127.0.0.1:7861）：
- transcribe()：音频文件 → 文本 / SRT
- verify_episode()：渲染完成的成片转写回来，与台本逐行比对，
  输出漏读/疑似错读行清单 —— 「AI 配音完，AI 自己听一遍质检」。

质检是可选增强：ASR 服务不可达时返回 skipped，不阻断流水线。
"""
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional

import requests

_DEFAULT_BASE = "http://127.0.0.1:7861"
_TIMEOUT = 600  # whisper 转写长音频较慢

_PUNCT_RE = re.compile(r"[，。！？、；：\"“”‘’（）,.!?;:()\[\]{}<>\s·…—－\-]+")


class ASRError(RuntimeError):
    """ASR 服务调用失败（连接 / 转写）。"""


def _norm(text: str) -> str:
    """比对前规范化：去标点/空白、小写、全角转半角。"""
    t = unicodedata.normalize("NFKC", str(text or ""))
    return _PUNCT_RE.sub("", t).lower()


def _auth() -> Optional[tuple]:
    """ASR 服务 Basic Auth（与 asr_server.py 的 guest/ASR_PASSWORD 对应）。

    密码只从环境变量读，不硬编码；未设置则不带鉴权（本机免密部署）。
    """
    pwd = os.environ.get("ASR_PASSWORD")
    return ("guest", pwd) if pwd else None


def status(base_url: Optional[str] = None) -> Dict[str, Any]:
    """查询 ASR 服务状态；不可达返回 {ok: False}。"""
    base = (base_url or os.environ.get("PODCAST_ASR_BASE")
            or _DEFAULT_BASE).rstrip("/")
    try:
        return requests.get(base + "/api/status", timeout=5,
                            auth=_auth()).json()
    except requests.RequestException as e:
        return {"ok": False, "error": str(e)}


def transcribe(audio_path: str, language: str = "zh",
               fmt: str = "txt",
               base_url: Optional[str] = None) -> Dict[str, Any]:
    """上传音频文件做高精度转写。返回 {ok, text, segments, duration, srt?}。"""
    base = (base_url or os.environ.get("PODCAST_ASR_BASE")
            or _DEFAULT_BASE).rstrip("/")
    with open(audio_path, "rb") as f:
        try:
            r = requests.post(
                base + "/api/transcribe",
                files={"file": (os.path.basename(audio_path), f)},
                data={"language": language, "format": fmt},
                timeout=_TIMEOUT, auth=_auth())
        except requests.RequestException as e:
            raise ASRError(
                f"无法连接 ASR 服务 {base}：{e}。"
                "请先在 asr 目录运行 asr_server.py（端口 7861）"
                "（公网鉴权时另需设置 ASR_PASSWORD）") from e
    data = r.json()
    if not data.get("ok"):
        raise ASRError(f"转写失败：{data.get('error')}")
    return data


def _match_ratio(line_norm: str, full_norm: str) -> float:
    """行文本在转写全文中的匹配度：最长匹配块占比（0~1）。"""
    if not line_norm:
        return 1.0
    m = difflib_best_ratio(line_norm, full_norm)
    return m


def difflib_best_ratio(line_norm: str, full_norm: str) -> float:
    """用滑窗找转写全文里与该行最接近的片段，返回相似率。"""
    import difflib
    n = len(line_norm)
    if n == 0:
        return 1.0
    # 行长 1.5 倍为窗口步进扫描，容忍转写时的添字漏字
    best = 0.0
    win = max(8, int(n * 1.4))
    step = max(4, int(n * 0.4))
    for i in range(0, max(1, len(full_norm) - win // 2), step):
        seg = full_norm[i:i + win]
        r = difflib.SequenceMatcher(None, line_norm, seg).ratio()
        if r > best:
            best = r
            if best > 0.92:
                break
    return best


def unload(base_url: Optional[str] = None) -> None:
    """让 ASR 服务卸载已加载模型（「用完即关」，释放显存/内存）。静默失败。"""
    base = (base_url or os.environ.get("PODCAST_ASR_BASE")
            or _DEFAULT_BASE).rstrip("/")
    try:
        requests.post(base + "/api/unload", timeout=15, auth=_auth())
    except requests.RequestException:
        pass


def verify_episode(audio_path: str, script_lines: List[Dict[str, str]],
                   threshold: float = 0.55,
                   base_url: Optional[str] = None) -> Dict[str, Any]:
    """成片质检：转写成片 → 与台本行逐行比对。

    返回 {ok, skipped?, duration, lines_total, lines_ok, lines_weak,
          missing: [{index, speaker, text, ratio}], wer_note}
    ASR 服务不可达 → {"ok": False, "skipped": True, "reason": ...}
    """
    st = status(base_url)
    if not st.get("ok") or not st.get("whisper_model"):
        return {"ok": False, "skipped": True,
                "reason": f"ASR 服务不可用（status={st}），跳过质检"}

    tr = transcribe(audio_path, language="zh", fmt="txt",
                    base_url=base_url)
    full_norm = _norm(tr.get("text"))
    missing: List[Dict[str, Any]] = []
    ok_count = 0
    for i, line in enumerate(script_lines, 1):
        ratio = _match_ratio(_norm(line.get("text")), full_norm)
        if ratio >= threshold:
            ok_count += 1
        else:
            missing.append({"index": i,
                            "speaker": line.get("speaker"),
                            "text": (line.get("text") or "")[:40],
                            "ratio": round(ratio, 2)})
    return {"ok": True, "duration": tr.get("duration"),
            "lines_total": len(script_lines), "lines_ok": ok_count,
            "lines_weak": len(missing), "missing": missing}