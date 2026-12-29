# -*- coding: utf-8 -*-
"""客观质检（QA）与回归基线（ADR F1~F4 / 改造清单第 7 条）。

验收分层（F2）：机器只判客观项，主观听感一律人工盲听。
三项核心指标 + 一项附加完整性：

1) 漏读率   —— faster-whisper 回听成片，按行与台本比对相似率（沿用 --verify 算法）；
               漏读率 = 疑似漏读/错读行数 ÷ 台本总行数
2) 时长偏差 —— 成片实际时长 vs 参考时长；回归时有基线用基线（容差 ±10%），
               无基线时用「可读字数 ÷ 语速 + 每行开销」估算（容差放宽到 ±25%）
3) 静音异常 —— 20ms 帧 RMS 低于 -45 dBFS 记为静音；检查片头/片尾/内部长静音与静音占比
4) 导出完整性（F2 附带项）—— 音频可解码、格式/采样率/声道、文件非空、SRT 条数与台本对齐

回归基线（F1/F4）：
- 固定样例：experiments/baseline/regression_script.json（10 句 / 2 角色 / 固定语速）
- 一键回归：python -m pipeline.run --regression [--label 批次名] [--set-baseline]
  成片与报告落盘到 <输出成品>/experiments/baseline/<批次>/（不碰正式期 episodes/）
- 首次运行（或 --set-baseline）把本次结果连同引擎、音色、参数存档为 baseline.json，
  之后换引擎/换音色都拿它当尺子；主观盲听评分手工填在 human_score 里。
"""
import hashlib
import json
import os
import re
import shutil
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from . import asr

SCHEMA = "qa-report/v1"
BASELINE_SCHEMA = "baseline/v1"

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_DIR = os.path.join(_ROOT, "experiments", "baseline")
SCRIPT_PATH = os.path.join(BASELINE_DIR, "regression_script.json")
BASELINE_PATH = os.path.join(BASELINE_DIR, "baseline.json")

# ---- 漏读率 ----
ASR_MATCH_THRESHOLD = 0.55     # 行相似率低于此值记为「疑似漏读/错读」（与原 --verify 一致）
MISSING_OK_MAX = 0.0           # 0 行问题 = 正常
MISSING_WARN_MAX = 0.15        # ≤15% 行疑似问题 = 警告；>15% = 不合格

# ---- 时长偏差 ----
DUR_OK_PCT_BASELINE = 10.0     # 对比基线：±10% 正常
DUR_WARN_PCT_BASELINE = 25.0   # ±25% 警告，超出不合格
DUR_OK_PCT_ESTIMATE = 25.0     # 对比估算：估算本身有误差，容差放宽
DUR_WARN_PCT_ESTIMATE = 45.0
SPEAK_RATE_CPS = 4.0           # 可读字数/秒（由 EP001 实测 347 字 / 94.38s 校准）
PER_LINE_OVERHEAD_SEC = 0.45   # 每行停顿/换组开销（秒）

# ---- 静音异常 ----
SILENCE_DBFS = -45.0           # 帧 RMS 低于该值视为静音
SILENCE_FRAME_MS = 20          # 分析帧长
SILENCE_MIN_SEC = 0.35         # 短于此的静音不计入片段
LEADING_WARN_SEC = 2.0         # 片头静音阈值
TRAILING_WARN_SEC = 3.0        # 片尾静音阈值
INTERNAL_WARN_SEC = 2.5        # 内部单段长静音阈值（正常句间停顿 ~0.5~1.0s）
INTERNAL_FAIL_SEC = 5.0        # 内部单段超长静音 = 不合格
SILENCE_RATIO_WARN = 0.40      # 静音总占比阈值
SILENCE_RATIO_FAIL = 0.60

_RANK = {"ok": 0, "warn": 1, "fail": 2}
_SPEAK_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _r(x: Any, n: int = 2) -> Optional[float]:
    try:
        return round(float(x), n)
    except (TypeError, ValueError):
        return None


def _speakable_chars(text: str) -> int:
    """可读字数：去掉标点/空白，只留汉字、字母、数字。"""
    return len(_SPEAK_RE.sub("", str(text or "")))


def estimate_expected_seconds(lines: List[Dict[str, Any]], gap: float = 0.5) -> float:
    """无基线时按时长估算参考值（误差约 ±15%，仅作粗尺子）。

    公式：可读字数 ÷ 4.0 字/秒 + 0.45 秒 × 行数 + (gap - 0.5) × (行数 - 1)
    校准来源：EP001 实测 347 可读字 / 20 行 / 94.38s，估算 95.75s（+1.5%）。
    """
    n = len(lines)
    if n == 0:
        return 0.0
    speak = sum(_speakable_chars(l.get("text")) for l in lines)
    est = (speak / SPEAK_RATE_CPS + PER_LINE_OVERHEAD_SEC * n
           + max(0.0, float(gap) - 0.5) * max(0, n - 1))
    return round(est, 2)


# ---------------------------------------------------------------------------
# 音频读取与静音分析
# ---------------------------------------------------------------------------

def analyze_audio(audio_path: str) -> Dict[str, Any]:
    """读取音频并做静音分段统计；任何异常都收敛成 readable=False，不抛错。"""
    out: Dict[str, Any] = {"readable": False, "file": os.path.basename(audio_path or ""),
                           "error": ""}
    try:
        if not audio_path or not os.path.isfile(audio_path):
            out["error"] = "音频文件不存在：%s" % audio_path
            return out
        import numpy as np
        import soundfile as sf
        info = sf.info(audio_path)
        data, sr = sf.read(audio_path, dtype="float32", always_2d=True)
        if data.size == 0 or sr <= 0:
            out["error"] = "音频为空或采样率非法"
            return out
        mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
        dur = len(mono) / float(sr)
        peak = float(np.max(np.abs(mono))) if len(mono) else 0.0
        out.update({
            "readable": True,
            "format": str(info.format or ""),
            "subtype": str(info.subtype or ""),
            "sample_rate": int(sr),
            "channels": int(info.channels),
            "duration_sec": _r(dur, 3),
            "size_bytes": int(os.path.getsize(audio_path)),
            "peak": _r(peak, 3),
        })

        # ---- 静音检测：20ms 帧 RMS（dBFS） ----
        frame = max(1, int(round(sr * SILENCE_FRAME_MS / 1000.0)))
        n = len(mono) // frame
        if n <= 0:
            out["silence"] = {"level": "skipped", "reason": "音频过短，无法分帧"}
            return out
        frames = mono[:n * frame].reshape(n, frame)
        rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-12)
        db = 20.0 * np.log10(rms + 1e-12)
        silent = db < SILENCE_DBFS
        runs: List[Tuple[int, int]] = []
        i = 0
        while i < n:
            if silent[i]:
                j = i
                while j < n and silent[j]:
                    j += 1
                runs.append((i, j))
                i = j
            else:
                i += 1
        step = SILENCE_FRAME_MS / 1000.0
        lead = 0.0
        trail = 0.0
        internal: List[Dict[str, float]] = []
        for i0, j0 in runs:
            start = i0 * step
            end = min(dur, j0 * step)
            d = end - start
            if d < SILENCE_MIN_SEC:
                continue
            if start <= step + 1e-6:
                lead = max(lead, d)
            elif end >= dur - step - 1e-6:
                trail = max(trail, d)
            else:
                internal.append({"start_sec": _r(start), "dur_sec": _r(d)})
        internal_total = sum(x["dur_sec"] for x in internal)
        total_sil = lead + trail + internal_total
        ratio = total_sil / dur if dur > 0 else 0.0
        longest = max((x["dur_sec"] for x in internal), default=0.0)

        anomalies: List[str] = []
        severe = False
        if lead >= LEADING_WARN_SEC:
            anomalies.append("片头静音 %.2fs（阈值 %.1fs）" % (lead, LEADING_WARN_SEC))
        if trail >= TRAILING_WARN_SEC:
            anomalies.append("片尾静音 %.2fs（阈值 %.1fs）" % (trail, TRAILING_WARN_SEC))
        long_ones = [x for x in internal if x["dur_sec"] >= INTERNAL_WARN_SEC]
        for x in long_ones:
            anomalies.append("内部长静音 %.2fs（起始 %.2fs，阈值 %.1fs）"
                             % (x["dur_sec"], x["start_sec"], INTERNAL_WARN_SEC))
            if x["dur_sec"] >= INTERNAL_FAIL_SEC:
                severe = True
        if ratio > SILENCE_RATIO_WARN:
            anomalies.append("静音占比 %.1f%%（阈值 %.0f%%）"
                             % (ratio * 100, SILENCE_RATIO_WARN * 100))
        if ratio > SILENCE_RATIO_FAIL:
            severe = True
        level = "fail" if severe else ("warn" if anomalies else "ok")
        out["silence"] = {
            "level": level,
            "threshold_dbfs": SILENCE_DBFS,
            "frame_ms": SILENCE_FRAME_MS,
            "min_segment_sec": SILENCE_MIN_SEC,
            "leading_sec": _r(lead),
            "trailing_sec": _r(trail),
            "internal_count": len(internal),
            "internal_total_sec": _r(internal_total),
            "longest_internal_sec": _r(longest),
            "silence_total_sec": _r(total_sil),
            "silence_ratio": _r(ratio, 4),
            "anomalies": anomalies,
            "internal_silences": internal[:60],
        }
    except Exception as e:  # noqa: BLE001
        out["readable"] = False
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return out


# ---------------------------------------------------------------------------
# 各项检查
# ---------------------------------------------------------------------------

def check_missing(audio_path: str, lines: List[Dict[str, Any]],
                  base_url: Optional[str] = None,
                  run_asr: bool = True) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """漏读率：faster-whisper 回听 → 逐行相似率比对。返回 (check, asr_info)。"""
    total = len(lines)
    check: Dict[str, Any] = {
        "level": "skipped", "value": None, "missing_rate_pct": None,
        "lines_total": total, "lines_ok": total, "lines_weak": 0,
        "threshold": ASR_MATCH_THRESHOLD, "weak": [], "reason": "",
    }
    info: Dict[str, Any] = {"requested": bool(run_asr), "ok": False, "error": ""}
    if not run_asr:
        check["reason"] = "未启用 ASR"
        info["error"] = check["reason"]
        return check, info
    try:
        st = asr.status(base_url)
        if not st.get("ok") or not st.get("whisper_model"):
            reason = "ASR 服务不可用或缺少 whisper 模型（status=%s）" % (
                st.get("error") or st)
            check["reason"] = reason
            info["error"] = reason
            return check, info
        tr = asr.transcribe(audio_path, language="zh", fmt="txt", base_url=base_url)
        full_norm = asr._norm(tr.get("text"))
        info.update({"ok": True, "duration": tr.get("duration"),
                     "segments": len(tr.get("segments") or []),
                     "transcript_chars": len(full_norm),
                     "transcript": (tr.get("text") or "")[:4000]})
    except Exception as e:  # noqa: BLE001
        reason = "ASR 转写失败：%s" % e
        check["reason"] = reason
        info["error"] = reason
        return check, info

    weak: List[Dict[str, Any]] = []
    for i, line in enumerate(lines, start=1):
        ratio = asr._match_ratio(asr._norm(line.get("text")), full_norm)
        if ratio < ASR_MATCH_THRESHOLD:
            weak.append({"index": i, "speaker": line.get("speaker"),
                         "text": (line.get("text") or "")[:60],
                         "ratio": round(ratio, 2)})
    ok_n = total - len(weak)
    rate = (len(weak) / total) if total else 0.0
    if rate <= MISSING_OK_MAX:
        level = "ok"
    elif rate <= MISSING_WARN_MAX:
        level = "warn"
    else:
        level = "fail"
    check.update({"level": level, "value": _r(rate, 4),
                  "missing_rate_pct": _r(rate * 100, 1),
                  "lines_ok": ok_n, "lines_weak": len(weak), "weak": weak})
    return check, info


def check_duration(actual_sec: float, lines: List[Dict[str, Any]],
                   gap: float = 0.5,
                   baseline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """时长偏差：有基线对比基线，无基线对比字数估算。"""
    check: Dict[str, Any] = {"level": "skipped", "actual_sec": _r(actual_sec, 2)}
    if actual_sec is None or actual_sec <= 0:
        check["reason"] = "无有效音频时长"
        return check
    ref_sec = None
    if baseline and baseline.get("duration_sec"):
        ref_sec = float(baseline["duration_sec"])
    if ref_sec and ref_sec > 0:
        source = "baseline"
        ok_pct, warn_pct = DUR_OK_PCT_BASELINE, DUR_WARN_PCT_BASELINE
        expected = ref_sec
        ref_label = str(baseline.get("label") or "基线")
        formula = "对比基线存档时长"
    else:
        source = "estimate"
        ok_pct, warn_pct = DUR_OK_PCT_ESTIMATE, DUR_WARN_PCT_ESTIMATE
        expected = estimate_expected_seconds(lines, gap=gap)
        ref_label = "字数估算"
        formula = "可读字数÷%.1f + 每行%.2fs（粗估，误差约±15%%）" % (
            SPEAK_RATE_CPS, PER_LINE_OVERHEAD_SEC)
    dev = (actual_sec - expected) / expected * 100.0 if expected > 0 else 0.0
    adev = abs(dev)
    if adev <= ok_pct:
        level = "ok"
    elif adev <= warn_pct:
        level = "warn"
    else:
        level = "fail"
    check.update({
        "level": level, "actual_sec": _r(actual_sec, 2),
        "expected_sec": _r(expected, 2), "deviation_pct": _r(dev, 1),
        "direction": "偏长" if dev > 0 else ("偏短" if dev < 0 else "一致"),
        "reference": source, "reference_label": ref_label,
        "reference_duration_sec": _r(expected, 2),
        "tolerance_ok_pct": ok_pct, "tolerance_warn_pct": warn_pct,
        "formula": formula,
    })
    return check


def check_export(audio: Dict[str, Any], srt_path: Optional[str],
                 lines_total: int) -> Dict[str, Any]:
    """导出完整性：音频可解码、非空、格式已知；SRT 条数与台本对齐。"""
    issues: List[str] = []
    hard: List[str] = []      # 致命问题 -> fail；其余 -> warn
    info: Dict[str, Any] = {"level": "ok", "issues": issues,
                            "srt": False, "srt_cues": None,
                            "format": audio.get("format"),
                            "subtype": audio.get("subtype"),
                            "sample_rate": audio.get("sample_rate"),
                            "channels": audio.get("channels"),
                            "size_bytes": audio.get("size_bytes")}
    if not audio.get("readable"):
        issues.append("音频不可解码：%s" % (audio.get("error") or "未知错误"))
        info["level"] = "fail"
        return info
    if not audio.get("size_bytes"):
        issues.append("音频文件大小为 0")
        hard.append("size")
    if not audio.get("duration_sec"):
        issues.append("音频时长为 0")
        hard.append("duration")
    if int(audio.get("channels") or 0) < 1:
        issues.append("声道数非法")
        hard.append("channels")
    if int(audio.get("sample_rate") or 0) < 8000:
        issues.append("采样率过低：%s" % audio.get("sample_rate"))
        hard.append("rate")
    if srt_path is None:
        issues.append("未随片导出 SRT 字幕")
    elif not os.path.isfile(srt_path):
        issues.append("SRT 文件不存在：%s" % os.path.basename(srt_path))
    else:
        try:
            with open(srt_path, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read()
            cues = len(re.findall(r"^\s*\d+\s*\n\s*\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->",
                                  txt, re.M))
            info["srt"] = True
            info["srt_cues"] = cues
            if cues <= 0:
                issues.append("SRT 没有可用时间轴条目")
            elif lines_total and cues != lines_total:
                issues.append("SRT 条数 %d 与台本行数 %d 不一致" % (cues, lines_total))
        except OSError as e:
            issues.append("SRT 不可读：%s" % e)
    info["level"] = "fail" if hard else ("warn" if issues else "ok")
    return info


def _overall(checks: Dict[str, Any]) -> str:
    levels = [str((c or {}).get("level") or "skipped") for c in checks.values()]
    if not levels or all(lv == "skipped" for lv in levels):
        return "skipped"
    if "fail" in levels:
        return "fail"
    if "warn" in levels or "skipped" in levels:
        return "warn"
    return "ok"


def _make_summary(checks: Dict[str, Any], overall: str) -> str:
    parts: List[str] = []
    mr = checks["missing_rate"]
    if mr.get("level") == "skipped":
        parts.append("漏读率 跳过（%s）" % (mr.get("reason") or "ASR 不可用"))
    else:
        parts.append("漏读率 %.1f%%（%d/%d 行）"
                     % (mr.get("missing_rate_pct") or 0.0,
                        mr.get("lines_weak") or 0, mr.get("lines_total") or 0))
    dd = checks["duration_deviation"]
    if dd.get("level") == "skipped":
        parts.append("时长偏差 跳过（%s）" % dd.get("reason"))
    else:
        parts.append("时长偏差 %+.1f%%（实测 %.1fs / %s %.1fs）" % (
            dd.get("deviation_pct") or 0.0, dd.get("actual_sec") or 0.0,
            "基线" if dd.get("reference") == "baseline" else "估算",
            dd.get("reference_duration_sec") or 0.0))
    si = checks["silence"]
    if si.get("level") == "skipped":
        parts.append("静音 跳过（%s）" % si.get("reason"))
    else:
        n_an = len(si.get("anomalies") or [])
        parts.append("静音异常 %d 处（最长内部静音 %.2fs）"
                     % (n_an, si.get("longest_internal_sec") or 0.0))
    ex = checks["export_integrity"]
    parts.append("导出%s" % ("完整" if ex.get("level") == "ok"
                            else "、".join(ex.get("issues") or []) or ex.get("level")))
    return " · ".join(parts) + " · 总评 " + str(overall).upper()


# ---------------------------------------------------------------------------
# 总入口：客观质检报告
# ---------------------------------------------------------------------------

def evaluate(audio_path: str,
             script_lines: List[Dict[str, Any]],
             srt_path: Optional[str] = None,
             gap: float = 0.5,
             baseline: Optional[Dict[str, Any]] = None,
             title: str = "",
             asr_base_url: Optional[str] = None,
             run_asr: bool = True) -> Dict[str, Any]:
    """生成客观质检报告（schema=qa-report/v1）。

    baseline={"duration_sec": 66.2, "label": "v1"} 时对比基线时长；否则用字数估算。
    返回字典同时保留旧 --verify 字段（ok / duration / lines_total / lines_ok /
    lines_weak / missing），兼容既有 report.json 消费方。
    """
    audio = analyze_audio(audio_path)
    actual = audio.get("duration_sec") if audio.get("readable") else None
    silence = (audio.get("silence") if audio.get("readable") else
               {"level": "skipped", "reason": audio.get("error") or "音频不可读"})
    export = check_export(audio, srt_path, len(script_lines))
    duration = check_duration(actual, script_lines, gap=gap, baseline=baseline)

    if audio.get("readable"):
        missing, asr_info = check_missing(audio_path, script_lines,
                                          base_url=asr_base_url, run_asr=run_asr)
    else:
        missing = {"level": "skipped", "value": None, "missing_rate_pct": None,
                   "lines_total": len(script_lines), "lines_ok": len(script_lines),
                   "lines_weak": 0, "threshold": ASR_MATCH_THRESHOLD,
                   "weak": [], "reason": "音频不可读，跳过 ASR"}
        asr_info = {"requested": bool(run_asr), "ok": False, "error": "音频不可读"}

    checks = {
        "missing_rate": missing,
        "duration_deviation": duration,
        "silence": silence,
        "export_integrity": export,
    }
    overall = _overall(checks)
    skipped = [k for k, v in checks.items() if (v or {}).get("level") == "skipped"]
    weak = missing.get("weak") or []
    rep: Dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "title": title,
        "audio": {k: audio.get(k) for k in (
            "file", "readable", "format", "subtype", "sample_rate", "channels",
            "duration_sec", "size_bytes", "peak", "error")},
        "asr": {k: asr_info.get(k) for k in (
            "requested", "ok", "error", "duration", "segments",
            "transcript_chars", "transcript")},
        "checks": checks,
        "overall": overall,
        "skipped": skipped,
        "summary": "",
        # ---- 兼容旧 --verify 字段 ----
        "ok": bool(asr_info.get("ok")),
        "duration": actual if actual is not None else asr_info.get("duration"),
        "lines_total": missing.get("lines_total", len(script_lines)),
        "lines_ok": missing.get("lines_ok", len(script_lines)),
        "lines_weak": missing.get("lines_weak", 0),
        "missing": weak,
    }
    if baseline and baseline.get("duration_sec"):
        rep["baseline_ref"] = {"label": baseline.get("label"),
                               "duration_sec": baseline.get("duration_sec")}
    rep["summary"] = _make_summary(checks, overall)
    return rep


def format_lines(rep: Dict[str, Any]) -> List[str]:
    """报告 -> 终端可读的若干行（供 run.py 日志输出）。"""
    c = rep.get("checks") or {}
    out = [rep.get("summary") or ""]
    mr = c.get("missing_rate") or {}
    for w in mr.get("weak") or []:
        out.append("   - 疑似漏读 第%s行 [%s] 相似率 %s：%s" % (
            w.get("index"), w.get("speaker"), w.get("ratio"), w.get("text")))
    if mr.get("level") == "skipped" and mr.get("reason"):
        out.append("   - 漏读率未检查：%s" % mr.get("reason"))
    si = c.get("silence") or {}
    for a in si.get("anomalies") or []:
        out.append("   - 静音异常：%s" % a)
    ex = c.get("export_integrity") or {}
    for i in ex.get("issues") or []:
        out.append("   - 导出问题：%s" % i)
    return out


# ---------------------------------------------------------------------------
# 回归基线：固定台本一键回归 + 存档
# ---------------------------------------------------------------------------

def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_label(name: str) -> str:
    bad = '\\/:*?"<>|\r\n\t '
    s = "".join("_" if c in bad else c for c in str(name or "")).strip("_")
    return s[:50] or "run"


def experiments_baseline_root() -> str:
    """回归产物根目录：<输出成品>/experiments/baseline（由 config.workspace_dir 推导）。"""
    try:
        from . import config as _cfg
        ws = str(_cfg.load().get("workspace_dir") or "").rstrip("\\/")
    except Exception:  # noqa: BLE001
        ws = ""
    parent = os.path.dirname(ws) if ws else os.path.join(os.path.dirname(_ROOT), "输出成品")
    return os.path.join(parent, "experiments", "baseline")


def load_baseline() -> Optional[Dict[str, Any]]:
    try:
        with open(BASELINE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and (data.get("reference") or {}).get("duration_sec"):
            return data
    except (OSError, ValueError):
        pass
    return None


def _shrink(obj: Any, depth: int = 0) -> Any:
    if depth > 3:
        return str(obj)[:80]
    if isinstance(obj, dict):
        return {str(k): _shrink(v, depth + 1) for k, v in list(obj.items())[:24]}
    if isinstance(obj, (list, tuple)):
        return [_shrink(x, depth + 1) for x in list(obj)[:16]]
    if isinstance(obj, str):
        return obj[:200]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj)[:80]


def snapshot_engine(base_url: str, timeout: int = 5) -> Dict[str, Any]:
    """抓取 TTS 服务 /api/v1/status 作为引擎快照（不可达也记录，不抛错）。"""
    base = base_url.rstrip("/")
    url = (base if base.endswith("/api/v1") else base + "/api/v1") + "/status"
    try:
        r = requests.get(url, timeout=timeout)
        return {"reachable": r.status_code == 200, "http_status": r.status_code,
                "url": url, "status": _shrink(r.json()) if r.status_code == 200 else None}
    except Exception as e:  # noqa: BLE001
        return {"reachable": False, "url": url, "error": "%s: %s" % (type(e).__name__, e)}


def snapshot_voices(script: Dict[str, Any]) -> Dict[str, Any]:
    """按规范化台本记录每个角色绑定的音色与参考音频来源（换音色后能追溯）。"""
    from . import schema
    manifest, _err = schema._load_manifest()
    idx = schema._voice_index(manifest)
    out: Dict[str, Any] = {}
    for sp, c in (script.get("characters") or {}).items():
        v = idx.get(c.get("voice") or "") or {}
        out[sp] = {"voice": c.get("voice"), "ref": c.get("ref"),
                   "file": v.get("file"), "status": v.get("status"),
                   "source": v.get("source")}
    return out


def metrics_digest(rep: Dict[str, Any]) -> Dict[str, Any]:
    """从完整报告中抽取一行式关键指标，便于基线对比。"""
    c = rep.get("checks") or {}
    mr, dd = c.get("missing_rate") or {}, c.get("duration_deviation") or {}
    si, ex = c.get("silence") or {}, c.get("export_integrity") or {}
    return {
        "overall": rep.get("overall"),
        "missing_rate_pct": mr.get("missing_rate_pct"),
        "missing_level": mr.get("level"),
        "lines_weak": mr.get("lines_weak"),
        "lines_total": mr.get("lines_total"),
        "duration_sec": dd.get("actual_sec"),
        "duration_deviation_pct": dd.get("deviation_pct"),
        "duration_ref": dd.get("reference"),
        "longest_internal_silence_sec": si.get("longest_internal_sec"),
        "silence_ratio": si.get("silence_ratio"),
        "silence_anomalies": len(si.get("anomalies") or []),
        "silence_level": si.get("level"),
        "export_level": ex.get("level"),
    }


def _score_line(v: Any) -> str:
    return "-" if v is None else str(v)


def render_markdown(meta: Dict[str, Any], rep: Dict[str, Any]) -> str:
    """回归批次的可读报告（Markdown）。"""
    c = rep.get("checks") or {}
    mr, dd = c.get("missing_rate") or {}, c.get("duration_deviation") or {}
    si, ex = c.get("silence") or {}, c.get("export_integrity") or {}
    hs = meta.get("human_score") or {}
    eng = meta.get("engine") or {}
    md: List[str] = []
    md.append("# 回归基线报告 · %s" % meta.get("label"))
    md.append("")
    md.append("> 生成于 %s · 台本 `%s`（%d 句 / %d 字，sha256 `%s…`）" % (
        meta.get("created_at"), meta.get("script_file"),
        meta.get("script_lines") or 0, meta.get("script_chars") or 0,
        str(meta.get("script_sha256") or "")[:12]))
    md.append("> 参数：格式 %s · gap %ss · 语速与情绪固定为角色默认（不随选题/热点变化）" % (
        (meta.get("params") or {}).get("export_fmt"),
        (meta.get("params") or {}).get("gap_sec")))
    md.append("> 引擎快照：%s" % ("可达" if eng.get("reachable") else "不可达")
              + " · " + str(eng.get("url") or ""))
    md.append("> 总评：**%s** —— %s" % (str(rep.get("overall")).upper(),
                                       rep.get("summary") or ""))
    md.append("")
    md.append("## 一、客观指标（机器判定）")
    md.append("")
    md.append("| 指标 | 结果 | 判定 | 说明 |")
    md.append("|---|---|---|---|")
    if mr.get("level") == "skipped":
        md.append("| 漏读率 | 跳过 | skipped | %s |" % (mr.get("reason") or ""))
    else:
        md.append("| 漏读率 | %.1f%%（%d/%d 行疑似） | %s | 行相似率阈值 %.2f，≤15%% 警告、0 行正常 |" % (
            mr.get("missing_rate_pct") or 0.0, mr.get("lines_weak") or 0,
            mr.get("lines_total") or 0, mr.get("level"), ASR_MATCH_THRESHOLD))
    if dd.get("level") == "skipped":
        md.append("| 时长偏差 | 跳过 | skipped | %s |" % (dd.get("reason") or ""))
    else:
        md.append("| 时长偏差 | %+.1f%%（实测 %.2fs / %s %.2fs） | %s | 参考：%s；正常容差 ±%s%% |" % (
            dd.get("deviation_pct") or 0.0, dd.get("actual_sec") or 0.0,
            "基线" if dd.get("reference") == "baseline" else "估算",
            dd.get("reference_duration_sec") or 0.0, dd.get("level"),
            dd.get("reference_label") or "", dd.get("tolerance_ok_pct")))
    if si.get("level") == "skipped":
        md.append("| 静音异常 | 跳过 | skipped | %s |" % (si.get("reason") or ""))
    else:
        md.append("| 静音异常 | %d 处 | %s | 最长内部静音 %.2fs · 片头 %.2fs · 片尾 %.2fs · 静音占比 %.1f%% |" % (
            len(si.get("anomalies") or []), si.get("level"),
            si.get("longest_internal_sec") or 0.0, si.get("leading_sec") or 0.0,
            si.get("trailing_sec") or 0.0, (si.get("silence_ratio") or 0.0) * 100))
    md.append("| 导出完整性 | %s | %s | %s · %sHz · %s声道 · %s 字节 · SRT %s 条 |" % (
        "完整" if ex.get("level") == "ok" else "有问题", ex.get("level"),
        ex.get("format") or "-", ex.get("sample_rate") or "-",
        ex.get("channels") or "-", ex.get("size_bytes") or "-",
        ex.get("srt_cues") if ex.get("srt_cues") is not None else "无"))
    md.append("")
    weak = mr.get("weak") or []
    if weak:
        md.append("### 疑似漏读/错读行")
        md.append("")
        for w in weak:
            md.append("- 第%s行 [%s] 相似率 %s：%s" % (
                w.get("index"), w.get("speaker"), w.get("ratio"), w.get("text")))
        md.append("")
    if si.get("anomalies"):
        md.append("### 静音异常明细")
        md.append("")
        for a in si.get("anomalies") or []:
            md.append("- %s" % a)
        md.append("")
    if ex.get("issues"):
        md.append("### 导出问题")
        md.append("")
        for i in ex.get("issues") or []:
            md.append("- %s" % i)
        md.append("")
    md.append("## 二、人工盲听对照（机器不评主观项，换引擎/换音色时手工填写）")
    md.append("")
    md.append("| 评审人 | 日期 | 自然度 | 清晰度 | 节奏 | 整体 | 备注 |")
    md.append("|---|---|---|---|---|---|---|")
    scores = hs.get("scores") or {}
    md.append("| %s | %s | %s | %s | %s | %s | %s |" % (
        _score_line(hs.get("reviewer")), _score_line(hs.get("date")),
        _score_line(scores.get("自然度")), _score_line(scores.get("清晰度")),
        _score_line(scores.get("节奏")), _score_line(scores.get("整体")),
        _score_line(hs.get("notes"))))
    md.append("")
    md.append("## 三、存档信息")
    md.append("")
    md.append("- 批次：`%s` · sid：`%s`" % (meta.get("label"), meta.get("sid")))
    md.append("- 成片目录：`%s`" % (meta.get("artifact_dir") or ""))
    md.append("- 报告 JSON：`%s`" % (meta.get("report_path") or ""))
    md.append("- 角色音色：%s" % "；".join(
        "%s→%s（%s）" % (sp, (v or {}).get("voice"), (v or {}).get("file"))
        for sp, v in (meta.get("voices") or {}).items()))
    return "\n".join(md).strip() + "\n"


def _archive_baseline(meta: Dict[str, Any]) -> Dict[str, Any]:
    old = load_baseline()
    os.makedirs(BASELINE_DIR, exist_ok=True)
    entry = dict(meta)
    entry["schema"] = BASELINE_SCHEMA
    entry["human_score"] = {
        "reviewer": None, "date": None,
        "scores": {"自然度": None, "清晰度": None, "节奏": None, "整体": None},
        "notes": "人工盲听填写；机器只判客观项（漏读率/时长偏差/静音异常/导出完整性）",
    }
    if old:
        try:
            shutil.copy2(BASELINE_PATH, os.path.join(BASELINE_DIR, "baseline_prev.json"))
        except OSError:
            pass
        hist = list(old.get("history") or [])
        hist.append({"label": old.get("label"), "created_at": old.get("created_at"),
                     "script_sha256": old.get("script_sha256"),
                     "metrics": old.get("metrics"),
                     "artifact_dir": old.get("artifact_dir")})
        entry["history"] = hist[-10:]
    with open(BASELINE_PATH, "w", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False, indent=2)
    return {"updated": True, "action": "updated" if old else "created",
            "path": BASELINE_PATH, "duration_sec": (entry.get("reference") or {}).get("duration_sec")}


def run_regression(label: Optional[str] = None,
                   set_baseline: bool = False,
                   base_url: Optional[str] = None,
                   export_fmt: str = "mp3",
                   gap: float = 0.5,
                   verify: bool = True,
                   on_progress=None) -> Dict[str, Any]:
    """一键回归：固定台本 → 真实渲染 → 客观质检 → 落盘 experiments/baseline/<批次>。

    - 首次运行自动把结果存档为 baseline.json；之后默认只对比不改基线；
      set_baseline=True 手动更新基线（旧基线备份为 baseline_prev.json）。
    - 基线存档里的台本哈希与当前 regression_script.json 不一致时忽略旧基线，
      需 --set-baseline 重建。
    """
    from . import run as pipe_run, schema
    log = on_progress or (lambda s: print(s, flush=True))
    if not os.path.isfile(SCRIPT_PATH):
        raise FileNotFoundError("缺少固定回归台本：%s" % SCRIPT_PATH)
    norm = schema.normalize(SCRIPT_PATH)
    if not norm["ok"]:
        raise ValueError("回归台本不合格：" + "；".join(norm["errors"][:5]))
    script = norm["script"]
    script_sha = _sha256_file(SCRIPT_PATH)

    baseline = load_baseline()
    base_ref: Optional[Dict[str, Any]] = None
    baseline_status = "none"
    notes: List[str] = []
    if baseline:
        if baseline.get("script_sha256") == script_sha:
            base_ref = {"duration_sec": (baseline.get("reference") or {}).get("duration_sec"),
                        "label": baseline.get("label")}
            baseline_status = "used"
            b_gap = float((baseline.get("params") or {}).get("gap_sec", 0.5))
            if abs(b_gap - float(gap)) > 1e-6:
                baseline_status = "used_param_diff"
                notes.append("本次 gap=%.2fs 与基线存档 gap=%.2fs 不同，时长偏差包含参数差异"
                             % (gap, b_gap))
                log("   ⚠ " + notes[-1])
        else:
            baseline_status = "script_changed"
            notes.append("基线存档的台本哈希与当前 regression_script.json 不一致，"
                         "本次不对比旧时长基线；确认新台本后加 --set-baseline 重建基线")
            log("   ⚠ " + notes[-1])

    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_label = _safe_label(label) if label else ("run_" + stamp)
    root = experiments_baseline_root()
    run_dir = os.path.join(root, run_label)
    if os.path.exists(run_dir):
        run_label = run_label + "_" + time.strftime("%H%M%S")
        run_dir = os.path.join(root, run_label)
    os.makedirs(run_dir, exist_ok=True)
    log("══ 回归基线 ══ 批次 %s → %s" % (run_label, run_dir))

    res = pipe_run.run(script_json=SCRIPT_PATH, export_fmt=export_fmt, gap=gap,
                       verify=verify, workspace_dir=run_dir,
                       verify_baseline=base_ref, on_progress=log)
    rep = res.get("verify") or {}
    art_dir = (res.get("workspace") or {}).get("dir") or run_dir
    actual = rep.get("duration") or (rep.get("audio") or {}).get("duration_sec")

    meta: Dict[str, Any] = {
        "schema": BASELINE_SCHEMA,
        "label": run_label,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "script_file": os.path.relpath(SCRIPT_PATH, _ROOT).replace("\\", "/"),
        "script_sha256": script_sha,
        "script_lines": script["stats"]["lines"],
        "script_chars": script["stats"]["chars"],
        "params": {"export_fmt": export_fmt, "gap_sec": gap,
                   "speed": "fixed(default)", "emotion": "fixed(default)"},
        "engine": snapshot_engine(base_url or os.environ.get("PODCAST_TTS_BASE")
                                  or "http://127.0.0.1:7860"),
        "voices": snapshot_voices(script),
        "reference": {"duration_sec": actual,
                      "lines_total": rep.get("lines_total")},
        "metrics": metrics_digest(rep),
        "sid": res.get("sid"),
        "artifact_dir": art_dir,
        "report_path": os.path.join(run_dir, "regression_report.json"),
        "baseline_compare": baseline_status,
        "notes": notes,
    }
    full = dict(meta)
    full["human_score"] = {
        "reviewer": None, "date": None,
        "scores": {"自然度": None, "清晰度": None, "节奏": None, "整体": None},
        "notes": "人工盲听填写",
    }
    full["report"] = rep
    with open(os.path.join(run_dir, "regression_report.json"), "w", encoding="utf-8") as f:
        json.dump(full, f, ensure_ascii=False, indent=2)
    md_path = os.path.join(run_dir, "regression_report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(render_markdown(full, rep))

    # ---- 基线存档：缺失自动建；--set-baseline 手动更新；其余只对比 ----
    binfo: Dict[str, Any] = {"status": baseline_status, "updated": False,
                             "path": BASELINE_PATH}
    if not rep or rep.get("overall") == "skipped":
        notes.append("质检未产出有效报告，不写入基线存档")
        log("   ⚠ " + notes[-1])
    elif not baseline or set_baseline:
        entry = dict(meta)
        binfo.update(_archive_baseline(entry))
        binfo["status"] = "created" if not baseline else "updated"
        log("   基线已存档：%s（参考时长 %.2fs）" % (
            BASELINE_PATH, (entry.get("reference") or {}).get("duration_sec") or 0.0))
    else:
        log("   未改动基线存档（对比现有 baseline.json；如需更新用 --set-baseline）")

    return {
        "label": run_label,
        "run_dir": run_dir,
        "artifact_dir": art_dir,
        "sid": res.get("sid"),
        "report_path": os.path.join(run_dir, "regression_report.json"),
        "markdown_path": md_path,
        "overall": rep.get("overall"),
        "summary": rep.get("summary"),
        "metrics": meta["metrics"],
        "baseline": binfo,
        "notes": notes,
    }
