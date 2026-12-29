# -*- coding: utf-8 -*-
"""统一 TTS 引擎适配接口（ADR D1 / D2）。

两个引擎、一套调用方式：

  ┌──────────────┬────────────────────────────────────┬──────────────────────────────┐
  │ engine       │ 能力                               │ 说明                         │
  ├──────────────┼────────────────────────────────────┼──────────────────────────────┤
  │ indextts2    │ render_longform / preview_line     │ 主力：长篇工作台渲染导出     │
  │ qwen3        │ voice_design / preview_line        │ 第二引擎：自然语言造音色+预听│
  └──────────────┴────────────────────────────────────┴──────────────────────────────┘

- 渲染主干仍走 IndexTTS2（`render_episode()` 透传 `pipeline.run.run`），本模块不改它；
- Qwen3-TTS（VoiceDesign 1.7B）第一版**只做「音色设计 + 单句预听」**（ADR D2）。
  它跑在独立 venv（D:\\ai-tts\\qwen3tts\\.venv）里的一次性子进程中：调用前先请
  IndexTTS2 下卡，合成完进程退出显存立即释放（12GB 卡错峰使用）；
- 两个引擎都实现 `preview_line()`，所以同一句台词可以用同一接口分别预听做盲听对比；
- 预听结果落 `输出成品/experiments/voice_previews/<时间>_<引擎>_<标签>/`：
  `preview.wav` + `meta.json`（schema `voice-preview/v1`）；
- `--save-as 音色名` 可把满意的设计音色固化：wav 复制进 `voices/` 与 `examples/`
  （longform 的 `e:` 引用目录），并向 `voices/manifest.json` 追加一条 status=candidate
  的记录；之后跑 `python -m pipeline.setup_voices` 同步到 TTS 预设与人物库。

CLI：
    python -m pipeline.tts_adapter status
    python -m pipeline.tts_adapter list
    python -m pipeline.tts_adapter preview --engine qwen3 \
        --design "三十岁左右的温暖女声，语速偏慢，带一点笑意" \
        --text "晚上好，这里是空谷回响，今天想和你聊一聊慢下来的力量。"
    python -m pipeline.tts_adapter preview --engine qwen3 --design "..." --text "..." \
        --save-as 慢声暖阳 --roles 主播 --emotions 平静,讲述
    python -m pipeline.tts_adapter preview --engine indextts2 --voice 阿澈 --text "..."
"""
import argparse
import abc
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import config, schema

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ENGINE_INDEXTTS2 = "indextts2"
ENGINE_QWEN3 = "qwen3"

CAP_RENDER = "render_longform"
CAP_PREVIEW = "preview_line"
CAP_DESIGN = "voice_design"

PREVIEW_SCHEMA = "voice-preview/v1"
WORKER_MARKER = "@@QWEN3_RESULT@@"

_NAME_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9][\u4e00-\u9fa5A-Za-z0-9_\-]{0,11}$")

_ALIASES = {
    "indextts2": ENGINE_INDEXTTS2, "indextts": ENGINE_INDEXTTS2,
    "indextts2-studio": ENGINE_INDEXTTS2, "index": ENGINE_INDEXTTS2,
    "qwen3": ENGINE_QWEN3, "qwen3-tts": ENGINE_QWEN3, "qwen": ENGINE_QWEN3,
    "qwen3-tts-12hz-1.7b-voicedesign": ENGINE_QWEN3,
}


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------

class TTSError(RuntimeError):
    """适配层通用错误。"""


class UnsupportedCapability(TTSError):
    """引擎不支持该能力（例如让 qwen3 做长篇渲染）。"""


class EngineUnavailable(TTSError):
    """引擎未就绪 / 服务离线。"""


class InvalidRequest(TTSError):
    """调用参数不合格。"""


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class PreviewResult:
    """统一预听结果（两个引擎返回同一结构）。"""
    schema: str = PREVIEW_SCHEMA
    engine: str = ""
    engine_label: str = ""
    text: str = ""
    language: str = ""
    voice: str = ""
    voice_design: str = ""
    emotion: str = ""
    audio_path: str = ""
    meta_path: str = ""
    duration_sec: float = 0.0
    sample_rate: int = 0
    elapsed_sec: float = 0.0
    created_at: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# 公共小工具
# ---------------------------------------------------------------------------

def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _safe_tag(text: str, limit: int = 14) -> str:
    s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", "", str(text or ""))[:limit]
    return s or "preview"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _wav_info(path: str) -> Tuple[float, int]:
    """(duration_sec, sample_rate)，优先 soundfile，失败回退 0。"""
    try:
        import soundfile as sf
        info = sf.info(path)
        return round(float(info.duration), 2), int(info.samplerate)
    except Exception:  # noqa: BLE001
        return 0.0, 0


def _default_preview_dir() -> str:
    cfg = config.load()
    d = cfg.get("preview_dir") or os.path.normpath(os.path.join(
        _ROOT, "..", "输出成品", "experiments", "voice_previews"))
    return d


def _new_preview_dir(engine_id: str, tag: str) -> str:
    base = _default_preview_dir()
    stem = time.strftime("%Y%m%d_%H%M%S") + "_" + engine_id + "_" + _safe_tag(tag)
    d = os.path.join(base, stem)
    n = 2
    while os.path.exists(d):
        d = os.path.join(base, "%s_%d" % (stem, n))
        n += 1
    os.makedirs(d, exist_ok=False)
    return d


def _emit_stdout(text: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    print(text, flush=True)


def _manifest_path() -> str:
    return (config.load().get("voices_manifest")
            or os.path.join(_ROOT, "voices", "manifest.json"))


def _load_manifest(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise TTSError("音色清单格式不正确：%s" % path)
    return data


def _manifest_entry(name: str) -> Dict[str, Any]:
    try:
        data = _load_manifest(_manifest_path())
    except (OSError, ValueError, TTSError):
        return {}
    for v in data.get("voices") or []:
        if isinstance(v, dict) and str(v.get("name") or "").strip() == name:
            return v
    return {}


# ---------------------------------------------------------------------------
# 引擎基类
# ---------------------------------------------------------------------------

class TTSEngine(abc.ABC):
    id: str = ""
    label: str = ""
    role: str = ""
    capabilities: Tuple[str, ...] = ()

    def supports(self, cap: str) -> bool:
        return cap in self.capabilities

    @abc.abstractmethod
    def probe(self) -> Dict[str, Any]:
        """轻量探测：不加载模型、不触发重计算。"""

    def info(self) -> Dict[str, Any]:
        return {"id": self.id, "label": self.label, "role": self.role,
                "capabilities": list(self.capabilities), "status": self.probe()}

    def preview_line(self, text: str, **kwargs: Any) -> Dict[str, Any]:
        raise UnsupportedCapability(
            "引擎「%s」不支持单句预听（能力：%s）" % (self.id, "/".join(self.capabilities)))

    def render_episode(self, **kwargs: Any) -> Dict[str, Any]:
        raise UnsupportedCapability(
            "引擎「%s」不支持长篇渲染（能力：%s）；渲染主干走 indextts2"
            % (self.id, "/".join(self.capabilities)))


# ---------------------------------------------------------------------------
# 引擎一：IndexTTS2（主力，长篇工作台 REST）
# ---------------------------------------------------------------------------

class IndexTTS2Engine(TTSEngine):
    id = ENGINE_INDEXTTS2
    label = "IndexTTS2 长篇工作台"
    role = "主力渲染（多轨/时间轴/导出）+ 单句预听"
    capabilities = (CAP_RENDER, CAP_PREVIEW)

    def _base_url(self) -> str:
        cfg = config.load()
        return (os.environ.get("PODCAST_TTS_BASE")
                or cfg.get("tts_base_url") or "http://127.0.0.1:7860").rstrip("/")

    def probe(self) -> Dict[str, Any]:
        import requests
        base = self._base_url()
        out: Dict[str, Any] = {"online": False, "base_url": base}
        try:
            r = requests.get(base + "/api/v1/status", timeout=2.5)
            out["online"] = r.status_code == 200
            out["http_status"] = r.status_code
        except Exception as e:  # noqa: BLE001
            out["error"] = type(e).__name__
        return out

    def render_episode(self, script_json: Any = None, **kwargs: Any) -> Dict[str, Any]:
        """长篇渲染：原样透传 pipeline.run.run（含 --verify / --review 等全部能力）。"""
        from . import run as pipe_run
        return pipe_run.run(script_json=script_json, **kwargs)

    def preview_line(self, text: str, voice: Optional[str] = None,
                     emotion: Optional[str] = None,
                     language: Optional[str] = None,
                     out_dir: Optional[str] = None,
                     timeout: float = 600.0,
                     progress: Optional[Any] = None,
                     **_: Any) -> Dict[str, Any]:
        """单句预听：走同一套 JSON 契约薄适配 → 建单句台本 → 渲染 → 导出 wav。

        需要 7860 服务在线；渲染完成后 `_wait_render` 会自动请模型下卡。
        """
        text = (text or "").strip()
        if not text:
            raise InvalidRequest("预听台词不能为空")
        if len(text) > schema.MAX_TEXT_CHARS:
            raise InvalidRequest("预听台词 %d 字，超过单句上限 %d 字"
                                 % (len(text), schema.MAX_TEXT_CHARS))
        cfg = config.load()
        log = progress or (lambda s: None)
        if not voice:
            voice = (cfg.get("default_characters") or ["阿澈"])[0]
        voice = str(voice).strip()
        if not _NAME_RE.match(voice):
            raise InvalidRequest("音色/角色名不合法：%r（1~12 字中文/字母/数字/_/-）" % voice)

        contract: Dict[str, Any] = {
            "schema_version": schema.SCHEMA_VERSION,
            "title": "预听_" + voice,
            "characters": {voice: {"voice": voice}},
            "lines": [{"speaker": voice, "text": text}],
        }
        if emotion:
            contract["characters"][voice]["emotion"] = str(emotion).strip()
        norm = schema.normalize(contract)
        if not norm["ok"]:
            raise InvalidRequest("预听参数不合格：" + "；".join(norm["errors"]))
        ad = schema.to_longform_groups(norm["script"])

        from . import run as pipe_run
        base = self._base_url() + "/api/v1"
        t0 = time.time()
        log("① 提交单句台本…")
        try:
            commit = pipe_run._post(base, "/lf/import/commit", {
                "groups": ad["groups"], "title": "预听_" + voice,
                "cls": pipe_run._PODCAST_CLS})
        except pipe_run.PipelineError as e:
            raise EngineUnavailable(str(e)) from e
        sid = commit.get("sid") or commit.get("script_id") or commit.get("id")
        if not sid:
            raise TTSError("commit 未返回台本 id：%s" % str(commit)[:200])
        log("② 渲染中（IndexTTS2 按需懒加载模型）…")
        pipe_run._post(base, "/lf/scripts/%s/render" % sid, {"mode": "all"})

        def _prog(msg: str) -> None:
            if "TTS 模型下卡" in msg:
                msg = "   （IndexTTS2 模型已下卡，释放显存）"
            if progress:
                progress(msg)

        pipe_run._wait_render(base, sid, 1.5, timeout, on_progress=_prog)
        log("③ 导出 wav…")
        out = pipe_run._post(base, "/lf/scripts/%s/export" % sid, {
            "format": "wav", "gap": 0.3, "channels": 1, "quality": "high"})
        src = os.path.normpath(os.path.join(
            _ROOT, "longform", "scripts", str(sid), "export",
            out.get("file") or ""))
        if not os.path.isfile(src):
            raise TTSError("导出文件不存在：%s" % src)

        d = out_dir or _new_preview_dir(self.id, voice)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, "preview.wav")
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copy2(src, dst)
        dur, sr = _wav_info(dst)
        created = _now()
        res = PreviewResult(
            engine=self.id, engine_label=self.label, text=text,
            language=language or "Chinese", voice=voice,
            voice_design="", emotion=str(emotion or ""),
            audio_path=dst, duration_sec=dur, sample_rate=sr,
            elapsed_sec=round(time.time() - t0, 2), created_at=created,
            extra={"sid": str(sid), "srt": out.get("srt"),
                   "export_format": "wav", "gap": 0.3,
                   "notes": list(ad["notes"]), "warnings": list(ad["warnings"])})
        meta_path = os.path.join(d, "meta.json")
        meta = res.to_dict()
        meta["audio_file"] = "preview.wav"
        meta["sha256"] = _sha256(dst)
        res.meta_path = meta_path
        meta["meta_path"] = meta_path
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return res.to_dict()


# ---------------------------------------------------------------------------
# 引擎二：Qwen3-TTS VoiceDesign（第二引擎，独立 venv 子进程）
# ---------------------------------------------------------------------------

class Qwen3Engine(TTSEngine):
    id = ENGINE_QWEN3
    label = "Qwen3-TTS VoiceDesign (12Hz-1.7B)"
    role = "第二引擎 · 自然语言设计音色 + 单句预听（不参与长篇渲染）"
    capabilities = (CAP_DESIGN, CAP_PREVIEW)

    def _conf(self) -> Dict[str, Any]:
        return dict(config.load().get("qwen3tts") or {})

    def probe(self) -> Dict[str, Any]:
        c = self._conf()
        model_dir = c.get("model_dir") or ""
        py = c.get("python") or ""
        worker = c.get("worker") or ""
        main_w = os.path.join(model_dir, "model.safetensors")
        tok_w = os.path.join(model_dir, "speech_tokenizer", "model.safetensors")
        missing: List[str] = []
        if not (py and os.path.isfile(py)):
            missing.append("独立 venv Python 不存在：%s" % (py or "（未配置）"))
        if not (worker and os.path.isfile(worker)):
            missing.append("worker 脚本不存在：%s" % (worker or "（未配置）"))
        if not os.path.isfile(main_w):
            missing.append("主权重缺失：%s" % main_w)
        if not os.path.isfile(tok_w):
            missing.append("speech_tokenizer 权重缺失：%s" % tok_w)
        return {
            "ready": not missing,
            "installed": bool(py and os.path.isfile(py)) and bool(worker and os.path.isfile(worker)),
            "model_ready": os.path.isfile(main_w) and os.path.isfile(tok_w),
            "model_dir": model_dir,
            "python": py,
            "device": c.get("device") or "cuda:0",
            "dtype": c.get("dtype") or "bfloat16",
            "missing": missing,
            "note": "按需子进程加载（约需 5GB 显存），合成完进程退出即释放；"
                    "调用前会先请 IndexTTS2 下卡",
        }

    def _release_main_engine(self, log) -> None:
        """给 Qwen3 腾显存：请 IndexTTS2 下卡（服务不在线/未加载都算正常）。"""
        import requests
        base = IndexTTS2Engine()._base_url()
        try:
            r = requests.post(base + "/api/v1/model/unload", timeout=15)
            if r.ok:
                log("   （已请 IndexTTS2 模型下卡，腾出显存给 Qwen3-TTS）")
        except Exception:  # noqa: BLE001
            pass

    def preview_line(self, text: str, voice: Optional[str] = None,
                     design: Optional[str] = None,
                     emotion: Optional[str] = None,
                     language: Optional[str] = None,
                     out_dir: Optional[str] = None,
                     seed: Optional[int] = None,
                     timeout: Optional[float] = None,
                     progress: Optional[Any] = None,
                     **_: Any) -> Dict[str, Any]:
        """自然语言描述 → 生成候选音色并合成这一句（单句预听）。

        design：音色/风格自然语言描述（如「三十岁左右的温暖女声，语速偏慢，带一点笑意」）；
        voice ：已固化进 manifest 的 VoiceDesign 音色名（读它的 design 字段复用描述）。
        """
        text = (text or "").strip()
        if not text:
            raise InvalidRequest("预听台词不能为空")
        if len(text) > schema.MAX_TEXT_CHARS:
            raise InvalidRequest("预听台词 %d 字，超过单句上限 %d 字"
                                 % (len(text), schema.MAX_TEXT_CHARS))
        log = progress or (lambda s: None)
        instruct = str(design or "").strip()
        used_voice = ""
        if not instruct:
            if not voice:
                raise InvalidRequest(
                    "qwen3 引擎需要 --design 自然语言音色描述（或 --voice 指定已保存的设计音色）")
            entry = _manifest_entry(str(voice).strip())
            if not entry:
                raise InvalidRequest("音色「%s」不在 voices/manifest.json 中" % voice)
            instruct = str(entry.get("design") or "").strip()
            if not instruct:
                raise UnsupportedCapability(
                    "音色「%s」不是 Qwen3 VoiceDesign 生成的（清单里没有 design 描述）；"
                    "可改用 --engine indextts2 预听，或直接用 --design 描述新音色" % voice)
            used_voice = str(voice).strip()
        language = (language or "Chinese").strip()

        st = self.probe()
        if not st["ready"]:
            raise EngineUnavailable("Qwen3-TTS 未就绪：" + "；".join(st["missing"]))
        c = self._conf()

        t0 = time.time()
        self._release_main_engine(log)
        d = out_dir or _new_preview_dir(self.id, instruct)
        os.makedirs(d, exist_ok=True)
        wav_path = os.path.join(d, "preview.wav")

        cmd = [
            c["python"], c["worker"],
            "--model-dir", c["model_dir"],
            "--text", text,
            "--instruct", instruct,
            "--language", language,
            "--out", wav_path,
            "--device", c.get("device") or "cuda:0",
            "--dtype", c.get("dtype") or "bfloat16",
            "--attn", c.get("attn") or "sdpa",
        ]
        if seed is not None:
            cmd += ["--seed", str(int(seed))]

        env = os.environ.copy()
        env.update({
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        # 临时目录留在 D 盘（C 盘紧张）
        tmp_dir = os.path.join(os.path.dirname(_ROOT), "tmp")
        if os.path.isdir(tmp_dir) and not env.get("PODCAST_KEEP_TEMP"):
            env["TMP"] = env["TEMP"] = env["TMPDIR"] = tmp_dir

        log("① 启动 Qwen3-TTS 子进程（独立 venv，加载约需 20~60 秒）…")
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace",
                timeout=float(timeout or c.get("timeout_sec") or 600),
                env=env, cwd=os.path.dirname(c["worker"]))
        except subprocess.TimeoutExpired as e:
            raise TTSError("Qwen3-TTS 预听超时（>%ss）" % (timeout or c.get("timeout_sec") or 600)) from e
        except OSError as e:
            raise EngineUnavailable("无法启动 Qwen3-TTS 子进程：%s" % e) from e

        payload: Dict[str, Any] = {}
        for line in (proc.stdout or "").splitlines():
            if line.startswith(WORKER_MARKER):
                try:
                    payload = json.loads(line[len(WORKER_MARKER):].strip())
                except ValueError:
                    payload = {}
        if proc.returncode != 0 or not payload.get("ok"):
            err = payload.get("error") if payload else ""
            if not err:
                err = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-600:]
            stage = payload.get("stage") if payload else ""
            raise TTSError("Qwen3-TTS 合成失败%s：%s"
                           % (("（阶段 %s）" % stage) if stage else "", err))
        if not os.path.isfile(wav_path):
            raise TTSError("Qwen3-TTS 返回成功但未找到音频：%s" % wav_path)

        dur, sr = _wav_info(wav_path)
        created = _now()
        res = PreviewResult(
            engine=self.id, engine_label=self.label, text=text,
            language=language, voice=used_voice, voice_design=instruct,
            emotion=str(emotion or ""), audio_path=wav_path,
            duration_sec=dur, sample_rate=sr,
            elapsed_sec=round(time.time() - t0, 2), created_at=created,
            extra={"load_sec": payload.get("load_sec"),
                   "gen_sec": payload.get("gen_sec"),
                   "peak_vram_gb": payload.get("peak_vram_gb"),
                   "seed": payload.get("seed"),
                   "params": payload.get("params") or {},
                   "torch": payload.get("torch"),
                   "model_dir": payload.get("model_dir")})
        meta_path = os.path.join(d, "meta.json")
        meta = res.to_dict()
        meta["audio_file"] = "preview.wav"
        meta["sha256"] = _sha256(wav_path)
        res.meta_path = meta_path
        meta["meta_path"] = meta_path
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return res.to_dict()


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------

_ENGINES: Dict[str, TTSEngine] = {}


def _register(eng: TTSEngine) -> None:
    _ENGINES[eng.id] = eng


_register(IndexTTS2Engine())
_register(Qwen3Engine())


def get_engine(name: str) -> TTSEngine:
    key = _ALIASES.get(str(name or "").strip().lower())
    if not key or key not in _ENGINES:
        raise TTSError("未知引擎：%r（可选：%s）" % (name, "、".join(_ENGINES.keys())))
    return _ENGINES[key]


def list_engines() -> List[Dict[str, Any]]:
    return [e.info() for e in _ENGINES.values()]


def all_status() -> Dict[str, Any]:
    return {"engines": list_engines(),
            "default_render_engine": ENGINE_INDEXTTS2,
            "default_preview_engine": ENGINE_QWEN3}


# ---------------------------------------------------------------------------
# 统一对外函数
# ---------------------------------------------------------------------------

def preview_line(text: str, engine: Optional[str] = None,
                 voice: Optional[str] = None, design: Optional[str] = None,
                 emotion: Optional[str] = None, language: Optional[str] = None,
                 out_dir: Optional[str] = None, seed: Optional[int] = None,
                 save_as: Optional[str] = None,
                 roles: Optional[List[str]] = None,
                 emotions: Optional[List[str]] = None,
                 progress: Optional[Any] = None) -> Dict[str, Any]:
    """统一单句预听入口：按引擎分派到对应适配器；save_as 时固化进音色清单。"""
    eng = get_engine(engine or (ENGINE_QWEN3 if design else ENGINE_INDEXTTS2))
    if not eng.supports(CAP_PREVIEW):
        raise UnsupportedCapability("引擎「%s」不支持单句预听" % eng.id)
    res = eng.preview_line(text=text, voice=voice, design=design,
                           emotion=emotion, language=language, out_dir=out_dir,
                           seed=seed, progress=progress)
    if save_as:
        prom = promote_voice(save_as, res["audio_path"],
                             design=res.get("voice_design") or "",
                             text=res.get("text") or "",
                             language=res.get("language") or "",
                             roles=roles, emotions=emotions,
                             source_engine=res.get("engine") or "",
                             preview_meta=res.get("meta_path") or "")
        res["saved_as"] = prom["name"]
        res["promotion"] = prom
    return res


def render_episode(script_json: Any = None, engine: str = ENGINE_INDEXTTS2,
                   **kwargs: Any) -> Dict[str, Any]:
    """统一长篇渲染入口：第一版只由 IndexTTS2 承担（原样透传 run.run）。"""
    eng = get_engine(engine)
    if not eng.supports(CAP_RENDER):
        raise UnsupportedCapability(
            "引擎「%s」第一版不参与长篇渲染（ADR D2）；渲染请用 indextts2" % eng.id)
    return eng.render_episode(script_json=script_json, **kwargs)


# ---------------------------------------------------------------------------
# 音色固化：预听 wav -> voices/ + examples/ + manifest（status=candidate）
# ---------------------------------------------------------------------------

def promote_voice(name: str, wav_path: str, design: str = "",
                  text: str = "", language: str = "",
                  roles: Optional[List[str]] = None,
                  emotions: Optional[List[str]] = None,
                  source_engine: str = ENGINE_QWEN3,
                  preview_meta: str = "",
                  manifest_path: Optional[str] = None,
                  examples_dir: Optional[str] = None) -> Dict[str, Any]:
    """把预听音频固化为候选音色：复制 wav 到 voices/ 与 examples/，追加 manifest。

    - voices/<name>.wav：音色库文件（setup_voices.py 同步预设/人物库用）；
    - examples/<name>.wav：longform 的 `e:` 参考引用目录，JSON 契约据此解析 ref；
    - manifest 追加 status=candidate 条目，design 字段记录原始描述，便于同描述复现；
    - 不改已有条目，不自动同步服务端（需 7860 在线后跑 setup_voices）。
    """
    nm = str(name or "").strip()
    if not _NAME_RE.match(nm):
        raise InvalidRequest(
            "音色名不合法：%r（1~12 字，中文/字母/数字开头，可含 _ 和 -，不能有空格/标点）" % name)
    if not os.path.isfile(wav_path):
        raise InvalidRequest("预听音频不存在：%s" % wav_path)
    mpath = manifest_path or _manifest_path()
    try:
        manifest = _load_manifest(mpath)
    except (OSError, ValueError) as e:
        raise TTSError("音色清单不可读（%s）：%s" % (mpath, e)) from e
    voices = manifest.get("voices")
    if not isinstance(voices, list):
        raise TTSError("音色清单缺少 voices 数组：%s" % mpath)
    if any(str(v.get("name") or "").strip() == nm for v in voices):
        raise InvalidRequest("音色「%s」已存在于清单中，请换一个名字" % nm)

    vdir = os.path.dirname(os.path.abspath(mpath))
    edir = (examples_dir or os.environ.get("PODCAST_EXAMPLES_DIR")
            or os.path.join(_ROOT, "examples"))
    dst_voice = os.path.join(vdir, nm + ".wav")
    dst_example = os.path.join(edir, nm + ".wav")
    if os.path.exists(dst_voice):
        raise InvalidRequest("voices/ 下已有同名文件：%s" % dst_voice)
    if os.path.exists(dst_example):
        raise InvalidRequest("examples/ 下已有同名文件：%s" % dst_example)
    os.makedirs(vdir, exist_ok=True)
    shutil.copy2(wav_path, dst_voice)
    example_copied = False
    if os.path.isdir(edir):
        shutil.copy2(wav_path, dst_example)
        example_copied = True

    entry: Dict[str, Any] = {
        "name": nm,
        "file": nm + ".wav",
        "roles": [str(x) for x in (roles or [])],
        "emotions": [str(x) for x in (emotions or [])],
        "source": ("Qwen3-TTS VoiceDesign（自然语言描述生成）"
                   if source_engine == ENGINE_QWEN3 else str(source_engine)),
        "license": ("Apache-2.0（Qwen3-TTS 模型输出；人工盲听选定后再定稿）"
                    if source_engine == ENGINE_QWEN3 else ""),
        "status": "candidate",
        "design": design,
        "sample_text": text,
        "language": language,
        "created_at": _now(),
    }
    if source_engine == ENGINE_QWEN3:
        entry["voice_design_model"] = "Qwen3-TTS-12Hz-1.7B-VoiceDesign"
    if preview_meta:
        entry["preview_meta"] = preview_meta
    voices.append(entry)

    tmp_path = mpath + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, mpath)
    return {
        "name": nm,
        "voice_file": dst_voice,
        "example_file": dst_example if example_copied else "",
        "longform_ref": ("e:" + nm + ".wav") if example_copied else "",
        "status": "candidate",
        "manifest": mpath,
        "next_step": "运行 `python -m pipeline.setup_voices`（需 7860 在线）把候选音色同步为 TTS 预设与人物库；"
                     "盲听胜出后把 manifest 里的 status 改为 ready 并在 characters 里引用它",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli() -> int:
    ap = argparse.ArgumentParser(
        prog="python -m pipeline.tts_adapter",
        description="空谷回响 · 统一 TTS 引擎适配层（IndexTTS2 主力渲染 / Qwen3-TTS 音色设计+预听）")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("list", help="列出引擎与能力")
    sub.add_parser("status", help="探测各引擎就绪状态")

    p = sub.add_parser("preview", help="单句预听（qwen3 需 --design；indextts2 需 --voice）")
    p.add_argument("--engine", default=None, choices=["qwen3", "indextts2"],
                   help="引擎（默认：给了 --design 用 qwen3，否则 indextts2）")
    p.add_argument("--text", required=True, help="要预听的台词（1~110 字）")
    p.add_argument("--design", default=None, help="qwen3：自然语言音色/风格描述")
    p.add_argument("--voice", default=None,
                   help="音色名：indextts2 用清单里的音色；qwen3 用已固化设计音色的 design 描述")
    p.add_argument("--emotion", default=None, help="情绪（可选）")
    p.add_argument("--language", default=None, help="语言（qwen3 默认 Chinese）")
    p.add_argument("--seed", type=int, default=None, help="qwen3 随机种子（复现同一次采样）")
    p.add_argument("--out-dir", default=None, help="输出目录（默认 experiments/voice_previews/…）")
    p.add_argument("--save-as", default=None, help="固化音色名：写入 voices/ + examples/ + manifest(candidate)")
    p.add_argument("--roles", default="", help="配合 --save-as：角色标签，逗号分隔")
    p.add_argument("--emotions", default="", help="配合 --save-as：情绪标签，逗号分隔")

    a = ap.parse_args()
    try:
        if a.cmd in ("list", "status", None):
            data = list_engines() if a.cmd == "list" else all_status()
            _emit_stdout(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        if a.cmd == "preview":
            roles = [x.strip() for x in (a.roles or "").split(",") if x.strip()]
            emos = [x.strip() for x in (a.emotions or "").split(",") if x.strip()]
            res = preview_line(
                a.text, engine=a.engine, voice=a.voice, design=a.design,
                emotion=a.emotion, language=a.language, out_dir=a.out_dir,
                seed=a.seed, save_as=a.save_as, roles=roles, emotions=emos,
                progress=lambda s: print(s, file=sys.stderr, flush=True))
            _emit_stdout(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except TTSError as e:
        _emit_stdout(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
