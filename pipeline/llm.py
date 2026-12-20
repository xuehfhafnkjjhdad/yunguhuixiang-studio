# -*- coding: utf-8 -*-
"""LLM 网关：OpenAI 兼容 chat/completions 调用层。

设计约定（2026-12-19 拍板）：
- 云端 API 为默认通道（本地硬件跑不动 LLM）；
- 本地 Ollama（http://127.0.0.1:11434/v1，OpenAI 兼容）作为可选通道，
  通过配置切换，不作为依赖项；
- 密钥一律走环境变量或 llm_config.json，绝不硬编码。

配置优先级：函数参数 > 环境变量 > pipeline/llm_config.json > 内置默认。

环境变量：
    PODCAST_LLM_CHANNEL  cloud | local（默认 cloud）
    PODCAST_LLM_BASE_URL 覆盖云端 base_url
    PODCAST_LLM_API_KEY  覆盖云端 api_key
    PODCAST_LLM_MODEL    覆盖云端模型名
"""
import json
import os
import time
from typing import Any, Dict, List, Optional

import requests

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

# 本地 Ollama 的 OpenAI 兼容端点（可选通道）
_LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"
_LOCAL_DEFAULT_MODEL = "qwen2.5:7b"

# 云端默认值仅是占位，实际以 env / llm_config.json 为准
_CLOUD_FALLBACK_BASE_URL = "https://api.openai.com/v1"
_CLOUD_FALLBACK_MODEL = "gpt-4o-mini"

# 与本文件同目录的 llm_config.json（可选，不入库密钥则留空 api_key）
_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "llm_config.json")

_DEFAULT_TIMEOUT = 120  # 写稿长文本生成给足超时
_DEFAULT_RETRIES = 2


class LLMError(RuntimeError):
    """LLM 调用失败（网络 / 鉴权 / 响应格式）。"""


def _load_config_file() -> Dict[str, Any]:
    """读 llm_config.json；缺失或损坏一律返回空 dict，不阻塞流水线。"""
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_config(channel: Optional[str] = None) -> Dict[str, str]:
    """按优先级解析出当前通道的 base_url / api_key / model。

    优先级：环境变量 > 统一配置 pipeline/config.json > llm_config.json > 默认。
    返回 dict 键：channel, base_url, api_key, model。
    """
    cfg = _load_config_file()
    try:
        from . import config as _pc
        ucfg = _pc.load()
    except Exception:  # noqa: BLE001
        ucfg = {}
    env = os.environ

    chan = (channel or env.get("PODCAST_LLM_CHANNEL")
            or ucfg.get("llm_channel")
            or cfg.get("channel") or "cloud").strip().lower()
    if chan not in ("cloud", "local"):
        raise LLMError(f"未知通道：{chan}（仅支持 cloud / local）")

    if chan == "local":
        return {
            "channel": "local",
            "base_url": (cfg.get("local_base_url") or _LOCAL_BASE_URL).rstrip("/"),
            "api_key": cfg.get("local_api_key") or "ollama",  # Ollama 不校验，占位即可
            "model": (ucfg.get("local_model_label") or cfg.get("local_model")
                      or _LOCAL_DEFAULT_MODEL),
        }

    base_url = (env.get("PODCAST_LLM_BASE_URL") or ucfg.get("cloud_base_url")
                or cfg.get("base_url") or _CLOUD_FALLBACK_BASE_URL).rstrip("/")
    api_key = (env.get("PODCAST_LLM_API_KEY") or ucfg.get("cloud_api_key")
               or cfg.get("api_key") or "")
    model = (env.get("PODCAST_LLM_MODEL") or ucfg.get("cloud_model")
             or cfg.get("model") or _CLOUD_FALLBACK_MODEL)
    if not api_key:
        raise LLMError(
            "云端通道缺少 API Key：请在页面「⚙ 设置」填写并保存，"
            "或设置环境变量 PODCAST_LLM_API_KEY")
    return {"channel": "cloud", "base_url": base_url,
            "api_key": api_key, "model": model}


# ---------------------------------------------------------------------------
# 调用
# ---------------------------------------------------------------------------

def chat(messages: List[Dict[str, str]],
         model: Optional[str] = None,
         temperature: float = 0.8,
         max_tokens: int = 4096,
         json_mode: bool = False,
         timeout: int = _DEFAULT_TIMEOUT,
         retries: int = _DEFAULT_RETRIES,
         channel: Optional[str] = None) -> str:
    """同步调用 chat/completions，返回助手回复文本。

    local 通道优先走进程内 transformers 推理（llm_local，零外部依赖）；
    若 llm_config.json 显式配置了 local_base_url（如 Ollama），则走 API。
    json_mode=True 时附加 {"type": "json_object"} 响应格式
    （不支持的模型会忽略该字段，由调用方自行兜底解析）。
    失败按 2s/4s 退避重试 retries 次，最终抛 LLMError。
    """
    cfg = resolve_config(channel)
    if cfg["channel"] == "local":
        from . import llm_local
        if not _load_config_file().get("local_base_url"):
            try:
                return llm_local.chat_local(
                    messages, temperature=temperature, max_tokens=max_tokens,
                    json_mode=json_mode)
            except llm_local.LocalLLMError as e:
                raise LLMError(str(e)) from e
    url = cfg["base_url"] + "/chat/completions"
    body: Dict[str, Any] = {
        "model": model or cfg["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            resp = requests.post(url, headers=headers,
                                 data=json.dumps(body, ensure_ascii=False),
                                 timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                content = (data.get("choices") or [{}])[0].get(
                    "message", {}).get("content", "")
                if not content:
                    raise LLMError(f"响应缺少 content：{str(data)[:300]}")
                return content
            # 4xx 是请求本身的问题，重试无意义
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                raise LLMError(f"HTTP {resp.status_code}：{resp.text[:300]}")
            last_err = LLMError(
                f"HTTP {resp.status_code}：{resp.text[:300]}")
        except (requests.RequestException, ValueError) as e:
            last_err = e
        if attempt < retries:
            time.sleep(2 ** (attempt + 1))  # 2s / 4s
    raise LLMError(f"LLM 调用失败（已重试 {retries} 次）：{last_err}")