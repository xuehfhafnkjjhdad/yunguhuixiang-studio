# -*- coding: utf-8 -*-
"""统一配置层：工作目录 / 模型通道 / 云端密钥。

存储：pipeline/config.json（本地明文，界面显示时打码）。
优先级：环境变量 > config.json > 内置默认（保持既有 env 用法兼容）。

config.json 不入库（.gitignore 已排除），避免密钥泄露。
"""
import json
import os
from typing import Any, Dict, Optional

_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("PODCAST_CONFIG_PATH") or os.path.join(
    _DIR, "config.json")

# 内置默认：工作目录放在用户目录下，避免混进代码仓库
_DEFAULT_WORKSPACE = os.path.join(os.path.expanduser("~"),
                                  "KongGuHuiXiang_Workspace")

_DEFAULT: Dict[str, Any] = {
    "workspace_dir": _DEFAULT_WORKSPACE,
    "llm_channel": "local",          # local | cloud
    "cloud_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "cloud_model": "qwen-plus",
    "cloud_api_key": "",
    "local_model_dir": r"D:\ai-tts\tmp\hf_models\qwen2.5-7b",
    "local_model_label": "Qwen2.5-7B",
    # 主题资料检索（按主题真正搜索网络资料）
    "search_provider": "none",   # none | bocha | bing
    "search_api_key": "",
    "search_count": 5,
    # 复杂度自动路由：自由描述（风格/语气/要求）且已配云端 Key 时自动切云端
    "auto_route": True,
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
    # 工作目录自动创建
    try:
        os.makedirs(cfg["workspace_dir"], exist_ok=True)
    except OSError:
        pass
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def mask_key(key: str) -> str:
    """密钥打码：保留前后各 4 位，中间星号。"""
    k = str(key or "")
    if not k:
        return ""
    if len(k) <= 8:
        return "*" * len(k)
    return k[:4] + "*" * (len(k) - 8) + k[-4:]


def public_view() -> Dict[str, Any]:
    """给前端的安全视图：密钥打码，附带派生信息。"""
    cfg = load()
    out = dict(cfg)
    out["cloud_api_key"] = mask_key(cfg.get("cloud_api_key"))
    out["cloud_api_key_set"] = bool(cfg.get("cloud_api_key"))
    out["search_api_key"] = mask_key(cfg.get("search_api_key"))
    out["search_api_key_set"] = bool(cfg.get("search_api_key"))
    out["channel_label"] = model_label()
    return out


def model_label() -> str:
    """当前生效的模型徽标文案。"""
    cfg = load()
    if cfg.get("llm_channel") == "cloud":
        return "☁ 云端 · " + str(cfg.get("cloud_model") or "qwen-plus")
    return "🧠 本地 · " + str(cfg.get("local_model_label") or "Qwen")


def test_connection(channel: Optional[str] = None,
                    base_url: Optional[str] = None,
                    model: Optional[str] = None,
                    api_key: Optional[str] = None) -> Dict[str, Any]:
    """连通性测试：本地查模型目录，云端试调一次 chat。

    返回 {ok, channel, detail}
    """
    cfg = load()
    chan = (channel or cfg.get("llm_channel") or "local").lower()
    if chan == "local":
        d = cfg.get("local_model_dir") or ""
        ready = bool(d) and os.path.isfile(os.path.join(d, "config.json"))
        return {"ok": ready, "channel": "local",
                "detail": ("模型目录就绪：" + d) if ready
                else ("模型目录缺失或不完整：" + str(d))}
    url = (base_url or cfg.get("cloud_base_url") or "").rstrip("/")
    mdl = model or cfg.get("cloud_model") or ""
    key = api_key or cfg.get("cloud_api_key") or ""
    if not key:
        return {"ok": False, "channel": "cloud", "detail": "未填写 API Key"}
    import requests
    try:
        r = requests.post(
            url + "/chat/completions",
            headers={"Authorization": "Bearer " + key,
                     "Content-Type": "application/json"},
            data=json.dumps({"model": mdl, "max_tokens": 4,
                             "messages": [{"role": "user",
                                           "content": "hi"}]}),
            timeout=20)
        if r.status_code == 200:
            return {"ok": True, "channel": "cloud",
                    "detail": f"连接成功：{mdl}"}
        return {"ok": False, "channel": "cloud",
                "detail": f"HTTP {r.status_code}：{r.text[:150]}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "channel": "cloud", "detail": f"连接失败：{e}"}