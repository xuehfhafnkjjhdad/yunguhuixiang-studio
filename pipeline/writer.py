# -*- coding: utf-8 -*-
"""写稿 Agent：定稿选题 → 分角色对谈台本。

三智能体分工中的 writing_agent。
输出对齐 longform「播客 / 访谈」导入预设：
- 每行「名字：台词」行内前缀（lf_import.SPEAKER_RE 可识别，名字 ≤20 字）
- 单句 ≤110 字（预设 max_chars=110）
- 旁白 / 动作提示用「旁白：…」，其中括号内容会被剥成备注不朗读
"""
import re
from typing import Any, Callable, Dict, List, Optional

from . import llm

ChatFn = Callable[..., str]

# 双主持默认人设；名字会进 longform 人物库并绑定音色
DEFAULT_HOSTS = [
    {"name": "阿澈", "persona": "男主持，好奇心重，爱举生活里的例子，负责追问与抬杠"},
    {"name": "小谷", "persona": "女主持，知识面广，负责给结论、讲故事、圆场"},
]

_MAX_LINE_CHARS = 110   # 对齐导入预设
_MIN_LINES = 8          # 低于此行数视为废稿，触发重试
_MIN_MINUTES_LINES = 4  # 每分钟约 4 行（每行 ~100 字 ≈ 25 秒）


def _strip_fence(text: str) -> str:
    """剥掉 LLM 顺手加的 ``` 围栏与前后杂质。"""
    m = re.search(r"```[a-zA-Z]*\s*(.*?)```", text, re.S)
    return m.group(1).strip() if m else text.strip()


def _script_line_re(names: List[str]) -> "re.Pattern[str]":
    """「名字：台词」行匹配（名字来自角色表，含全角冒号）。"""
    alt = "|".join(re.escape(n) for n in names)
    return re.compile(rf"^\s*({alt})\s*[：:]\s*(.+?)\s*$")


def validate_script(script_text: str, names: List[str],
                    min_lines: Optional[int] = None) -> Dict[str, Any]:
    """校验台本格式并统计。返回 {ok, lines, issues, chars}。

    lines: [{"speaker", "text"}] 按出现顺序；不合规范行计入 issues。
    「旁白」是合法角色（转场/提示用），自动加入名单。
    min_lines：最少行数要求，默认 _MIN_LINES（LLM 写稿用）；
    离线台本传入更小值，行数不设卡。
    """
    line_re = _script_line_re(list(names) + ["旁白"])
    lines: List[Dict[str, str]] = []
    issues: List[str] = []
    for raw in str(script_text).splitlines():
        s = raw.strip()
        if not s:
            continue
        m = line_re.match(s)
        if not m:
            issues.append(f"无法归属角色：{s[:40]}")
            continue
        speaker, text = m.group(1), m.group(2)
        if len(text) > _MAX_LINE_CHARS:
            issues.append(f"{speaker} 的一句超 {len(text)} 字（上限 {_MAX_LINE_CHARS}）")
        lines.append({"speaker": speaker, "text": text})
    chars = sum(len(l["text"]) for l in lines)
    min_n = _MIN_LINES if min_lines is None else min_lines
    ok = (len(lines) >= min_n
          and not any("无法归属" in i for i in issues))
    return {"ok": ok, "lines": lines, "issues": issues, "chars": chars}


def _prompt(topic: Dict[str, Any], hosts: List[Dict[str, Any]],
            minutes: int) -> str:
    names = "、".join(h["name"] for h in hosts)
    persona = "；".join(f"{h['name']}——{h['persona']}" for h in hosts)
    return (
        f"你是中文播客撰稿人。请写一期约 {minutes} 分钟的双人对谈播客台本。\n"
        f"选题：《{topic.get('title')}》；切入角度：{topic.get('angle')}；"
        f"开场钩子：{topic.get('hook')}。\n"
        f"主持人：{persona}。\n\n"
        "硬性格式要求：\n"
        f"1. 只输出台本正文，每行固定「名字：台词」格式，名字只能用：{names}。\n"
        f"2. 每句台词 40~{_MAX_LINE_CHARS} 字（务必写充实、把话说完整，"
        "不要用「对」「是啊」这种极短句子凑行数），一句一行，不要编号、不要小标题。\n"
        "3. 口语化要求（很重要）：\n"
        "   - 短句为主，句子结构松散，多用连接词（就是、其实、然后、对吧）；\n"
        "   - 允许自然重复和自我修正（「我觉得——或者说——」），像真人聊天；\n"
        "   - 台词里不要出现「主持人」「guest」这类身份词，人名只写在行首；\n"
        "   - 长且无口语意义的词（用户名、链接、型号编号）改成人话或删掉。\n"
        "4. 形式：host 负责提问和引导话题，另一人负责深入回答；"
        "允许接话、抢话、反问、轻微跑题再拉回。\n"
        "5. 开场用钩子抓住听众，结尾回收主题并预告下期。需要转场或提示时用「旁白：」行。\n"
        "6. 不要输出任何解释、备注或 markdown。\n"
    )


def write_script(topic: Dict[str, Any],
                 hosts: Optional[List[Dict[str, Any]]] = None,
                 minutes: int = 5,
                 chat_fn: Optional[ChatFn] = None,
                 feedback: Optional[str] = None,
                 brief: Optional[str] = None) -> Dict[str, Any]:
    """写稿入口：选题 → {"title", "text", "lines", "chars", "issues"}。

    feedback：用户审核意见（如"开场太长""多举生活例子"），注入 prompt 重写。
    brief：意图翻译层产出的硬约束块（风格/形式/语气等），让模型直接照做。
    首稿不合格时携带问题重试一次；两次都失败抛 LLMError。
    """
    hosts = hosts or DEFAULT_HOSTS
    fn = chat_fn or llm.chat
    names = [h["name"] for h in hosts]
    max_lines = max(_MIN_LINES, minutes * _MIN_MINUTES_LINES)
    target_chars = minutes * 220        # 目标总字数（每分钟约 220 字）
    prompt = _prompt(topic, hosts, minutes)
    prompt += (f"7. 必须写满**至少 {max_lines} 行**（多写不限），"
               f"总字数**不少于 {target_chars} 字**；行数或字数不足视为不合格。\n")
    if brief:
        prompt += "\n" + brief + "\n"
    if feedback:
        prompt += f"\n用户对上一版台本的修改意见（必须落实）：{feedback}\n"

    text = _strip_fence(fn([{"role": "user", "content": prompt}],
                           temperature=0.85, max_tokens=4096))
    v = validate_script(text, names)
    if not v["ok"]:
        retry_prompt = (prompt
                        + "\n你上一次的输出存在问题："
                        + "；".join(v["issues"][:5])
                        + "\n请严格按格式重写一遍。\n")
        text = _strip_fence(fn([{"role": "user", "content": retry_prompt}],
                               temperature=0.7, max_tokens=4096))
        v = validate_script(text, names)
        if not v["ok"]:
            raise llm.LLMError(
                f"写稿两次不合格：{'；'.join(v['issues'][:5]) or '行数不足'}")

    # 长度补足：本地小模型常写不够长，分轮续写直到接近目标（最多 2 轮）
    for _ in range(2):
        enough_lines = len(v["lines"]) >= max_lines * 0.8
        enough_chars = v["chars"] >= target_chars * 0.8
        if enough_lines and enough_chars:
            break
        last = v["lines"][-1]["text"] if v["lines"] else ""
        cont = (prompt
                + f"\n目前已写 {len(v['lines'])} 行 / {v['chars']} 字，还不够长。"
                f"请紧接着继续往下写，从下一行开始，只输出【新的台词】"
                f"（格式仍是「名字：台词」），不要重复前面内容、不要解释、不要总结。"
                f"前文最后一句是：「{last}」\n")
        more = _strip_fence(fn([{"role": "user", "content": cont}],
                               temperature=0.8, max_tokens=3000))
        text = text + "\n" + more
        v = validate_script(text, names)

    return {"title": str(topic.get("title") or "未命名播客"),
            "text": _strip_fence(text),
            "lines": v["lines"], "chars": v["chars"],
            "issues": v["issues"]}