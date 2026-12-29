# -*- coding: utf-8 -*-
"""JSON 台本契约 v1：校验 + 规范化 + Markdown 审阅稿 + longform 薄适配。

契约（WorkBuddy 大脑 -> 本地语音层，见 ADR A5/A6/A7/A8）::

    {
      "schema_version": 1,
      "title": "节目标题",
      "topic": "可选：主题 / 切入角度",
      "characters": {
        "阿澈": {"voice": "阿澈", "emotion": "平静", "speed": 1.0},
        "小谷": {"voice": "小谷"}
      },
      "lines": [
        {"speaker": "阿澈", "text": "台词（1~110 字）"},
        {"speaker": "小谷", "text": "……", "emotion": "兴奋", "speed": 1.1}
      ]
    }

约定：
- 角色默认音色 / 情绪 / 语速写在 characters；lines 只在「例外」时标 emotion / speed。
- emotion -> longform ``emo_mode=3`` + ``emo_text``（情感文本模式，只对该行生效）。
- speed 0.7~1.5：IndexTTS2 长篇工作台没有行级变速参数，本层用「句间停顿」近似
  （``pause = 200ms / speed``，夹取到 80~600ms），并在 notes 里标注「非引擎级变速」。
- 薄适配层把 JSON 序列化成 ``/lf/import/commit`` 的 groups（按 角色 x 例外情绪 分组，
  每组 params 带 ref / emo / pause，段级 i 保序），不改 longform 内部导入逻辑。
"""
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1
MAX_TEXT_CHARS = 110          # 对齐 longform 导入预设 max_chars
MAX_SPEAKER_CHARS = 12        # 对齐 lf_import.SPEAKER_RE
MAX_TITLE_CHARS = 60
MAX_EMOTION_CHARS = 40
MIN_LINES = 1
MAX_LINES = 2000
SPEED_MIN, SPEED_MAX = 0.7, 1.5
BASE_PAUSE_MS = 200
PAUSE_MIN, PAUSE_MAX = 80, 600

_SPEAKER_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9_·\- ]{1,%d}$" % MAX_SPEAKER_CHARS)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# 读入与校验
# ---------------------------------------------------------------------------

def _coerce_input(data: Any) -> Tuple[Optional[Any], List[str]]:
    """dict / JSON 字符串 / .json 文件路径 -> 原始对象。"""
    errs: List[str] = []
    if isinstance(data, dict):
        return data, errs
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8-sig", errors="replace")
    if isinstance(data, str):
        s = data.strip()
        if not s:
            return None, ["台本内容为空"]
        if not s.startswith("{") and len(s) < 600 and os.path.isfile(s):
            try:
                with open(s, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
            except (OSError, ValueError) as e:
                return None, ["读取 JSON 台本文件失败：%s" % e]
        else:
            try:
                data = json.loads(s)
            except ValueError as e:
                return None, ["JSON 解析失败：%s" % e]
    if not isinstance(data, dict):
        return None, ["JSON 台本顶层必须是对象 {...}"]
    return data, errs


def _load_manifest(manifest_path: Optional[str] = None) -> Tuple[Dict[str, Any], str]:
    """返回 (manifest, 错误信息)。缺失不抛错，由调用方降级。"""
    path = manifest_path or os.environ.get("PODCAST_VOICES_MANIFEST") or ""
    if not path:
        try:
            from . import config as _cfg
            path = _cfg.load().get("voices_manifest") or ""
        except Exception:  # noqa: BLE001
            path = ""
    if not path:
        path = os.path.join(_ROOT, "voices", "manifest.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}, "音色清单格式不正确：%s" % path
        return data, ""
    except (OSError, ValueError) as e:
        return {}, "音色清单不可读（%s）：%s" % (path, e)


def _voice_index(manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    for v in manifest.get("voices") or []:
        if isinstance(v, dict) and v.get("name"):
            idx[str(v["name"]).strip()] = v
    return idx


def _ref_for_entry(entry: Dict[str, Any], project_dir: str = _ROOT) -> str:
    """manifest 音色条目 -> longform resolve_ref 能解析的引用（e: / p: / refs id）。"""
    explicit = str(entry.get("longform_ref") or entry.get("ref") or "").strip()
    if explicit:
        return explicit
    fn = str(entry.get("file") or "").strip()
    if not fn:
        return ""
    if os.path.isfile(os.path.join(project_dir, "examples", fn)):
        return "e:" + fn
    if os.path.isfile(os.path.join(project_dir, "prompts", fn)):
        return "p:" + fn
    return ""


def _pick_voice(speaker: str, char_cfg: Dict[str, Any],
                voice_idx: Dict[str, Dict[str, Any]],
                default_chars: Dict[str, str]) -> str:
    """角色 -> 音色名：显式 voice > 同名音色 > manifest 默认角色映射。"""
    v = str(char_cfg.get("voice") or "").strip()
    if v:
        return v
    if speaker in voice_idx:
        return speaker
    for role, vn in (default_chars or {}).items():
        if speaker == role or speaker == vn:
            return str(vn or "")
    return ""


def _parse_speed(val: Any, where: str, errors: List[str]) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        sp = float(val)
    except (TypeError, ValueError):
        errors.append("%s 的 speed 不是数字：%r" % (where, val))
        return None
    if sp != sp:  # NaN
        errors.append("%s 的 speed 非法" % where)
        return None
    if not (SPEED_MIN <= sp <= SPEED_MAX):
        errors.append("%s 的 speed=%s 超出范围（%s~%s）"
                      % (where, val, SPEED_MIN, SPEED_MAX))
        return None
    return round(sp, 2)


def _parse_emotion(val: Any, where: str, errors: List[str]) -> str:
    if val is None:
        return ""
    if not isinstance(val, str):
        errors.append("%s 的 emotion 必须是字符串（如 \"兴奋\"）" % where)
        return ""
    emo = val.strip()
    if len(emo) > MAX_EMOTION_CHARS:
        errors.append("%s 的 emotion 超过 %d 字：%s…"
                      % (where, MAX_EMOTION_CHARS, emo[:16]))
        return ""
    if "\n" in emo or "\r" in emo:
        errors.append("%s 的 emotion 不能含换行" % where)
        return ""
    return emo


def normalize(data: Any, manifest_path: Optional[str] = None) -> Dict[str, Any]:
    """校验并规范化 JSON 台本。

    返回 {"ok", "errors", "warnings", "script"}；script 为规范化结果（ok=False 时也可能
    带部分结果，但不应用于渲染）。
    """
    errors: List[str] = []
    warnings: List[str] = []
    raw, errs = _coerce_input(data)
    errors.extend(errs)
    if raw is None:
        return {"ok": False, "errors": errors, "warnings": warnings, "script": None}

    known_top = {"schema_version", "title", "topic", "characters", "lines"}
    for k in raw:
        if k not in known_top:
            warnings.append("未知顶层字段已忽略：%s" % k)

    ver = raw.get("schema_version", SCHEMA_VERSION)
    if isinstance(ver, bool) or not isinstance(ver, int) or ver != SCHEMA_VERSION:
        errors.append("不支持的 schema_version=%r（当前只支持 %d）"
                      % (ver, SCHEMA_VERSION))

    title = str(raw.get("title") or "").strip()
    if not title:
        title = "未命名播客"
        warnings.append("未填 title，已用「未命名播客」")
    elif len(title) > MAX_TITLE_CHARS:
        warnings.append("title 超过 %d 字，已截断" % MAX_TITLE_CHARS)
        title = title[:MAX_TITLE_CHARS]
    topic = str(raw.get("topic") or "").strip()

    manifest, merr = _load_manifest(manifest_path)
    voice_idx = _voice_index(manifest)
    if merr:
        warnings.append(merr + "；角色音色改为依赖服务端人物库自动匹配")
    default_chars = manifest.get("default_characters") or {}

    # ---- characters ----
    raw_chars = raw.get("characters")
    if raw_chars is None:
        raw_chars = {}
    if not isinstance(raw_chars, dict):
        errors.append("characters 必须是对象：{\"角色名\": {\"voice\": ...}}")
        raw_chars = {}

    characters: Dict[str, Dict[str, Any]] = {}
    for name, cfg in raw_chars.items():
        nm = str(name or "").strip()
        if not _SPEAKER_RE.match(nm):
            errors.append("characters 中的角色名不合法（1~%d 字，中文/字母/数字/·-_ 空格）：%r"
                          % (MAX_SPEAKER_CHARS, name))
            continue
        if cfg is None:
            cfg = {}
        if isinstance(cfg, str):
            cfg = {"voice": cfg}
        if not isinstance(cfg, dict):
            errors.append("角色「%s」的配置必须是对象或音色名字符串" % nm)
            continue
        for k in cfg:
            if k not in ("voice", "emotion", "speed", "ref", "role"):
                warnings.append("角色「%s」的未知字段已忽略：%s" % (nm, k))
        voice = str(cfg.get("voice") or "").strip()
        emotion = _parse_emotion(cfg.get("emotion"), "角色「%s」" % nm, errors)
        speed = _parse_speed(cfg.get("speed"), "角色「%s」" % nm, errors)
        ref = str(cfg.get("ref") or "").strip()
        characters[nm] = {"voice": voice, "emotion": emotion,
                          "speed": speed, "ref": ref}

    # ---- lines ----
    raw_lines = raw.get("lines")
    if not isinstance(raw_lines, list):
        errors.append("lines 必须是数组：[{\"speaker\": ..., \"text\": ...}]")
        raw_lines = []
    if len(raw_lines) < MIN_LINES:
        errors.append("lines 至少要有 %d 句" % MIN_LINES)
    if len(raw_lines) > MAX_LINES:
        errors.append("lines 超过上限 %d 句" % MAX_LINES)

    lines: List[Dict[str, Any]] = []
    speakers_seen: List[str] = []
    for i, item in enumerate(raw_lines, start=1):
        where = "第 %d 句" % i
        if not isinstance(item, dict):
            errors.append("%s 必须是对象 {\"speaker\", \"text\"}" % where)
            continue
        for k in item:
            if k not in ("speaker", "text", "emotion", "speed"):
                warnings.append("%s 的未知字段已忽略：%s" % (where, k))
        sp = str(item.get("speaker") or "").strip()
        tx = str(item.get("text") or "").strip()
        if not sp:
            errors.append("%s 缺少 speaker" % where)
            continue
        if not _SPEAKER_RE.match(sp):
            errors.append("%s 的 speaker 不合法（1~%d 字，不能含冒号/标点）：%r"
                          % (where, MAX_SPEAKER_CHARS, sp))
            continue
        if not tx:
            errors.append("%s（%s）台词为空" % (where, sp))
            continue
        if len(tx) > MAX_TEXT_CHARS:
            errors.append("%s（%s）台词 %d 字，超过上限 %d 字（longform 会截断导致漏字）"
                          % (where, sp, len(tx), MAX_TEXT_CHARS))
            continue
        emo = _parse_emotion(item.get("emotion"), where, errors)
        speed = _parse_speed(item.get("speed"), where, errors)
        if sp not in speakers_seen:
            speakers_seen.append(sp)
        lines.append({"speaker": sp, "text": tx, "emotion": emo, "speed": speed})

    # ---- 角色音色解析（speaker 必须能落到某个音色） ----
    resolved_chars: Dict[str, Dict[str, Any]] = {}
    for sp in speakers_seen:
        cfg = characters.get(sp)
        if cfg is None:
            # 未声明：允许同名音色 / manifest 默认角色映射
            cfg = {"voice": "", "emotion": "", "speed": None, "ref": ""}
        voice = _pick_voice(sp, cfg, voice_idx, default_chars)
        if not voice:
            if merr:
                warnings.append("角色「%s」未解析到音色（音色清单不可读），将依赖服务端人物库" % sp)
            else:
                errors.append(
                    "角色「%s」未解析到音色：请在 characters 里写 {\"voice\": \"音色名\"}；"
                    "可选音色：%s" % (sp, "、".join(voice_idx.keys()) or "（清单为空）"))
            voice = ""
        elif voice not in voice_idx:
            if merr:
                warnings.append("角色「%s」的音色「%s」不在可读音色清单里" % (sp, voice))
            else:
                errors.append(
                    "角色「%s」的音色「%s」不在 voices/manifest.json 中；可选音色：%s"
                    % (sp, voice, "、".join(voice_idx.keys()) or "（清单为空）"))
                voice = ""
        ref = cfg.get("ref") or ""
        if not ref and voice and voice in voice_idx:
            ref = _ref_for_entry(voice_idx[voice])
            if not ref:
                warnings.append("音色「%s」的参考音频不在 examples/ 或 prompts/ 下，"
                                "无法显式绑定 longform ref" % voice)
        resolved_chars[sp] = {
            "voice": voice,
            "emotion": cfg.get("emotion") or "",
            "speed": cfg.get("speed"),
            "ref": ref,
        }

    # 未在 lines 里出现的角色也保留（校验过 voice 即可）
    for nm, cfg in characters.items():
        if nm in resolved_chars:
            continue
        voice = _pick_voice(nm, cfg, voice_idx, default_chars)
        if voice and voice not in voice_idx and not merr:
            errors.append("角色「%s」的音色「%s」不在 voices/manifest.json 中；可选音色：%s"
                          % (nm, voice, "、".join(voice_idx.keys()) or "（清单为空）"))
            continue
        ref = cfg.get("ref") or ""
        if not ref and voice and voice in voice_idx:
            ref = _ref_for_entry(voice_idx[voice])
        resolved_chars[nm] = {"voice": voice, "emotion": cfg.get("emotion") or "",
                              "speed": cfg.get("speed"), "ref": ref}

    script = {
        "schema_version": SCHEMA_VERSION,
        "title": title,
        "topic": topic,
        "characters": resolved_chars,
        "lines": lines,
        "stats": {
            "lines": len(lines),
            "chars": sum(len(l["text"]) for l in lines),
            "speakers": speakers_seen,
        },
    }
    ok = not errors and bool(lines)
    return {"ok": ok, "errors": errors, "warnings": warnings, "script": script}


# ---------------------------------------------------------------------------
# 序列化：纯文本 / Markdown 审阅稿
# ---------------------------------------------------------------------------

def to_plain_text(script: Dict[str, Any]) -> str:
    """规范台本 -> 「名字：台词」文本（给质检、任务标签、旧接口复用）。"""
    return "\n".join("%s：%s" % (l["speaker"], l["text"]) for l in script["lines"])


def from_plain_lines(title: str, lines: List[Dict[str, str]]) -> Dict[str, Any]:
    """旧「名字：台词」路径的最小规范化结构（供 --review 统一生成 Markdown）。"""
    speakers: List[str] = []
    out = []
    for l in lines:
        sp, tx = str(l.get("speaker") or ""), str(l.get("text") or "")
        if sp not in speakers:
            speakers.append(sp)
        out.append({"speaker": sp, "text": tx, "emotion": "", "speed": None})
    chars = {sp: {"voice": sp, "emotion": "", "speed": None, "ref": ""} for sp in speakers}
    return {"schema_version": SCHEMA_VERSION, "title": title or "未命名播客",
            "topic": "", "characters": chars, "lines": out,
            "stats": {"lines": len(out), "chars": sum(len(l["text"]) for l in out),
                      "speakers": speakers}}


def to_markdown(script: Dict[str, Any], notes: Optional[List[str]] = None) -> str:
    """生成供人工审阅的 Markdown（--review 时自动打开）。"""
    st = script.get("stats") or {}
    lines = script.get("lines") or []
    chars = script.get("characters") or {}
    md: List[str] = []
    md.append("# 台本审阅 · %s" % script.get("title", "未命名播客"))
    md.append("")
    md.append("> 契约 v%d · 生成于 %s · %d 行 / %d 字 · 角色：%s" % (
        SCHEMA_VERSION, time.strftime("%Y-%m-%d %H:%M:%S"),
        st.get("lines", len(lines)), st.get("chars", 0),
        "、".join(st.get("speakers") or [])))
    md.append(">")
    md.append("> 确认无误后回到终端按回车继续；输入 n 取消出片。")
    md.append("> 要改内容请改 JSON 台本后重新提交（本文件只用于审阅，不会回写）。")
    if script.get("topic"):
        md.append(">")
        md.append("> 主题：%s" % script["topic"])
    md.append("")
    md.append("## 角色与音色")
    md.append("")
    md.append("| 角色 | 音色 | 参考音频 | 默认情绪 | 默认语速 |")
    md.append("|---|---|---|---|---|")
    for sp in (st.get("speakers") or list(chars.keys())):
        c = chars.get(sp) or {}
        md.append("| %s | %s | %s | %s | %s |" % (
            sp, c.get("voice") or "-", c.get("ref") or "-",
            c.get("emotion") or "-",
            ("%sx" % c["speed"]) if c.get("speed") else "-"))
    if notes:
        md.append("")
        md.append("## 提示")
        md.append("")
        for n in notes:
            md.append("- %s" % n)
    md.append("")
    md.append("## 台词")
    md.append("")
    for i, l in enumerate(lines, start=1):
        c = chars.get(l["speaker"]) or {}
        tags = []
        emo = l.get("emotion") or ""
        if emo:
            tags.append("情绪：%s" % emo)
        sp = l.get("speed")
        if sp:
            tags.append("语速：%sx" % sp)
        head = "**%02d · %s**" % (i, l["speaker"])
        if tags:
            head += "  `%s`" % "　".join(tags)
        md.append(head + "  ")
        md.append(l["text"])
        md.append("")
    return "\n".join(md).rstrip() + "\n"


# ---------------------------------------------------------------------------
# 薄适配层：JSON 台本 -> longform /lf/import/commit 的 groups
# ---------------------------------------------------------------------------

def _pause_for_speed(speed: float) -> int:
    """语速倍率 -> 句间停顿（毫秒）近似；非引擎级变速。"""
    return max(PAUSE_MIN, min(PAUSE_MAX, int(round(BASE_PAUSE_MS / float(speed)))))


def to_longform_groups(script: Dict[str, Any]) -> Dict[str, Any]:
    """把规范化 JSON 台本序列化成 longform 的 groups 结构。

    返回 {"groups", "notes", "warnings"}：
      groups: [{"name", "params": {...}, "segments": [{"text", "i", "pause"?}]}]
      - 按 (角色, 例外情绪) 分组；同角色无例外情绪的行归入一组「角色名」。
      - params.ref  = 音色在 longform 里能解析的引用（e:xxx / p:xxx / refs id）
      - params.emo_mode=3 + emo_text  = 该组的情绪（角色默认或例外情绪）
      - params.pause / segments[].pause = speed 的停顿近似
      - segments[].i = 全局行号，保证 commit 后台词按原顺序排列
    """
    chars = script.get("characters") or {}
    lines = script.get("lines") or []
    notes: List[str] = []
    warnings: List[str] = []
    speed_used = False

    # 1) 按 (speaker, 有效情绪) 归组，保持首次出现顺序
    group_order: List[Tuple[str, str]] = []
    buckets: Dict[Tuple[str, str], List[Tuple[int, Dict[str, Any]]]] = {}
    for idx, l in enumerate(lines):
        sp = l["speaker"]
        c = chars.get(sp) or {}
        emo = (l.get("emotion") or "").strip() or (c.get("emotion") or "").strip()
        key = (sp, emo)
        if key not in buckets:
            buckets[key] = []
            group_order.append(key)
        buckets[key].append((idx, l))

    # 2) 组名：每个角色最先出现的组用角色名（能对上人物库）；同角色的其余情绪组
    #    用「角色·情绪」并去重
    used_names: set = set()
    first_used: set = set()
    groups: List[Dict[str, Any]] = []
    for sp, emo in group_order:
        c = chars.get(sp) or {}
        if sp not in first_used and sp not in used_names:
            base = sp
            first_used.add(sp)
        else:
            base = "%s·%s" % (sp, emo[:6] if emo else "默认")
        gname = base[:40]
        n = 2
        while gname in used_names:
            suffix = "·%d" % n
            gname = (base[:40 - len(suffix)] + suffix)
            n += 1
        used_names.add(gname)

        params: Dict[str, Any] = {}
        if c.get("ref"):
            params["ref"] = c["ref"]
        elif c.get("voice"):
            warnings.append("角色「%s」的音色「%s」未解析到参考音频 ref，"
                            "渲染时将依赖服务端人物库" % (sp, c["voice"]))
        else:
            warnings.append("角色「%s」没有可用音色，渲染可能失败" % sp)
        if emo:
            params["emo_mode"] = 3
            params["emo_text"] = emo
            params["emo_weight"] = 0.65
        if c.get("speed"):
            params["pause"] = _pause_for_speed(c["speed"])
            speed_used = True

        segs: List[Dict[str, Any]] = []
        for idx, l in buckets[(sp, emo)]:
            seg: Dict[str, Any] = {"text": l["text"], "i": idx}
            if l.get("speed"):
                seg["pause"] = _pause_for_speed(l["speed"])
                speed_used = True
            segs.append(seg)
        groups.append({"name": gname, "params": params, "segments": segs})

    if speed_used:
        notes.append("speed 已通过句间停顿近似（pause = 200ms ÷ speed，夹取 80~600ms）；"
                     "IndexTTS2 长篇工作台无引擎级行内变速参数")
    emo_lines = sum(1 for l in lines if l.get("emotion"))
    if emo_lines:
        notes.append("%d 句例外情绪已走 longform 情感文本模式（emo_mode=3）" % emo_lines)
    return {"groups": groups, "notes": notes, "warnings": warnings}
