# -*- coding: utf-8 -*-
"""列表页输入源：热榜 → 选题资料（P1-6，参考 Twocast 的 FrontPage 输入类型）。

Twocast 的 FrontPage worker 未开源，本模块用 Hacker News 官方 API
（hacker-news.firebaseio.com，无鉴权、无爬虫）实现等价数据源，
并输出「资料文本」喂给 topic.candidates_from_material（两段式：
资料 → 选题，prompt 参考其 resources/prompts/gen_outline.md）。

后续可按同样的接口扩展更多列表源（V2EX / 微博热搜等）。
"""
import concurrent.futures as _fut
from typing import Any, Callable, Dict, List, Optional

import requests

HN_TOP = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM = "https://hacker-news.firebaseio.com/v0/item/{}.json"
_TIMEOUT = 15


def fetch_hn(n: int = 10,
             timeout: int = _TIMEOUT,
             session: Optional[requests.Session] = None) -> List[Dict[str, Any]]:
    """抓 HN 当前热榜前 n 条。返回 [{rank,title,url,score,comments,by}]。

    网络失败抛 requests.RequestException（由调用方决定降级策略）。
    """
    s = session or requests
    ids = s.get(HN_TOP, timeout=timeout).json()[:n]
    out: List[Dict[str, Any]] = []
    with _fut.ThreadPoolExecutor(max_workers=min(8, len(ids) or 1)) as ex:
        futs = {ex.submit(s.get, HN_ITEM.format(i), timeout=timeout): i for i in ids}
        for fut, i in futs.items():
            try:
                item = fut.result().json() or {}
            except requests.RequestException:
                continue
            if not item.get("title"):
                continue
            out.append({
                "rank": len(out) + 1,
                "title": str(item["title"]),
                "url": item.get("url") or "",
                "score": int(item.get("score") or 0),
                "comments": int(item.get("descendants") or 0),
                "by": item.get("by") or "",
            })
    return out


def to_material(items: List[Dict[str, Any]]) -> str:
    """列表条目 → 资料文本（喂给选题 LLM 的「上面的资料」）。"""
    lines = []
    for it in items:
        extra = []
        if it.get("score"):
            extra.append(f"{it['score']} 分")
        if it.get("comments"):
            extra.append(f"{it['comments']} 条讨论")
        suffix = f"（{'、'.join(extra)}）" if extra else ""
        lines.append(f"{it['rank']}. {it['title']}{suffix}")
    return "Hacker News 当前热榜：\n" + "\n".join(lines)


def run(source: str = "hn", n: int = 10) -> str:
    """列表源入口：source=hn → 资料文本。统一后续扩展其他热榜。"""
    if source != "hn":
        raise ValueError(f"暂不支持列表源：{source}（目前支持 hn）")
    return to_material(fetch_hn(n=n))