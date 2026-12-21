# -*- coding: utf-8 -*-
"""主题资料检索：为「按主题搜资料」提供搜索能力（E 方案）。

支持多家搜索 API（国内可达，需各自 Key）：
- bocha（博查 Web Search，国内首选，面向 LLM）
- bing（Bing Web Search v7）
- none（默认：不检索，仅用 LLM 自身知识）

配置在 pipeline/config.json：search_provider / search_api_key / search_count。
检索结果转成「资料文本」喂给 topic.generate_candidates(material=...)，
与热榜入口完全同一套两段式逻辑（资料 → 候选 → 定稿）。
"""
import json
import os
from typing import Any, Dict, List, Optional

import requests

BOCHA_URL = "https://api.bochaai.com/v1/web-search"
BING_URL = "https://api.bing.microsoft.com/v7.0/search"
_TIMEOUT = 20


class WebSearchError(RuntimeError):
    """搜索失败（网络 / 鉴权 / 响应异常）。"""


def _cfg() -> Dict[str, Any]:
    try:
        from . import config as pc
        return pc.load()
    except Exception:  # noqa: BLE001
        return {}


def _norm(items: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    out = []
    for it in items:
        title = str(it.get("name") or it.get("title") or "").strip()
        snippet = str(it.get("summary") or it.get("snippet") or "").strip()
        url = str(it.get("url") or "").strip()
        if title or snippet:
            out.append({"title": title, "snippet": snippet[:400], "url": url})
    return out


def _search_bocha(query: str, n: int, key: str) -> List[Dict[str, str]]:
    r = requests.post(
        BOCHA_URL,
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"},
        data=json.dumps({"query": query, "count": n, "summary": True}),
        timeout=_TIMEOUT)
    if r.status_code != 200:
        raise WebSearchError(f"博查 HTTP {r.status_code}：{r.text[:150]}")
    data = r.json()
    pages = (((data or {}).get("data") or {}).get("webPages") or {})
    return _norm(pages.get("value") or [])


def _search_bing(query: str, n: int, key: str) -> List[Dict[str, str]]:
    r = requests.get(
        BING_URL,
        headers={"Ocp-Apim-Subscription-Key": key},
        params={"q": query, "count": n, "mkt": "zh-CN"},
        timeout=_TIMEOUT)
    if r.status_code != 200:
        raise WebSearchError(f"必应 HTTP {r.status_code}：{r.text[:150]}")
    pages = ((r.json() or {}).get("webPages") or {})
    return _norm(pages.get("value") or [])


def search(topic: str, n: Optional[int] = None,
           provider: Optional[str] = None,
           api_key: Optional[str] = None) -> List[Dict[str, str]]:
    """按主题检索网络资料。无配置/无 Key 返回空列表（调用方降级用主题本身）。

    返回 [{title, snippet, url}]；Provider 出错抛 WebSearchError。
    """
    cfg = _cfg()
    prov = (provider or cfg.get("search_provider") or "none").lower()
    key = api_key or cfg.get("search_api_key") or ""
    cnt = int(n or cfg.get("search_count") or 5)
    if prov == "none" or not prov:
        return []
    if not key:
        raise WebSearchError(f"搜索源 {prov} 未配置 API Key")
    if prov == "bocha":
        return _search_bocha(topic, cnt, key)
    if prov == "bing":
        return _search_bing(topic, cnt, key)
    raise WebSearchError(f"未知搜索源：{prov}")


def to_material(topic: str, results: List[Dict[str, str]]) -> str:
    """检索结果 → 资料文本（与热榜 material 同格式，供选题 LLM 使用）。"""
    if not results:
        return ""
    lines = [f"「{topic}」网络检索资料："]
    for i, r in enumerate(results, 1):
        line = f"{i}. {r['title']}：{r['snippet']}"
        if r.get("url"):
            line += f"（{r['url']}）"
        lines.append(line)
    return "\n".join(lines)


def search_material(topic: str, n: Optional[int] = None) -> str:
    """一步到位：检索并转资料文本。失败或无结果返回空串（降级不影响出片）。"""
    try:
        res = search(topic, n=n)
        return to_material(topic, res)
    except WebSearchError:
        return ""
    except Exception:  # noqa: BLE001
        return ""