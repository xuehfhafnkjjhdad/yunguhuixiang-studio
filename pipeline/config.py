# -*- coding: utf-8 -*-
"""统一配置层：工作目录 / 音色清单 / 语音服务地址。

存储：pipeline/config.json（只放非敏感项，不入库；密钥一律走环境变量或系统凭据）。
优先级：环境变量 > config.json > 内置默认。
主链路不依赖任何文本模型或检索 API Key；离线兜底模块自行读 llm_config.json / 环境变量。
"""
import json
import os
from typing import Any, Dict

_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_DIR)
CONFIG_PATH = os.environ.get("PODCAST_CONFIG_PATH") or os.path.join(
    _DIR, "config.json")

# 工作目录默认指向正式期目录（episodes/），不碰 C 盘
_DEFAULT_WORKSPACE = os.environ.get("PODCAST_WORKSPACE_DIR") or os.path.join(
    _ROOT, "输出成品", "episodes")

_DEFAULT: Dict[str, Any] = {
    "workspace_dir": _DEFAULT_WORKSPACE,
    "voices_manifest": os.path.normpath(os.path.join(_ROOT, "voices", "manifest.json")),
    "tts_base_url": "http://127.0.0.1:7860",
    "asr_base_url": "http://127.0.0.1:7861",
    "default_characters": ["阿澈", "小谷", "旁白"],
    # 预听结果落盘目录（experiments 区，不进正式期 episodes/）
    "preview_dir": os.path.normpath(os.path.join(
        _ROOT, "..", "输出成品", "experiments", "voice_previews")),
    # 第二引擎 Qwen3-TTS VoiceDesign：独立 venv + 独立模型目录，按需子进程加载
    "qwen3tts": {
        "python": r"D:\ai-tts\qwen3tts\.venv\Scripts\python.exe",
        "worker": r"D:\ai-tts\qwen3tts\qwen3_worker.py",
        "model_dir": r"D:\ai-tts\qwen3tts\models\Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        "device": "cuda:0",
        "dtype": "bfloat16",
        "attn": "sdpa",
        "timeout_sec": 600,
    },
}


def load() -> Dict[str, Any]:
    """读配置（合并默认，缺失键自动补齐）。"""
    cfg = dict(_DEFAULT)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if v is not None})
    except (OSError, ValueError):
        pass
    return cfg


def save(update: Dict[str, Any]) -> Dict[str, Any]:
    """合并保存配置（只接受已知键，忽略未知字段）。"""
    cfg = load()
    for k in _DEFAULT:
        if isinstance(update, dict) and k in update:
            cfg[k] = update[k]
    try:
        os.makedirs(cfg["workspace_dir"], exist_ok=True)
    except OSError:
        pass
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def public_view() -> Dict[str, Any]:
    """给前端的安全视图：本配置已不含任何敏感字段。"""
    return dict(load())
